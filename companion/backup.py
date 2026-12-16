"""本地定期滚存热备模块（纯标准库实现）。

将 SQLite 主库（通过原生在线热备 `Connection.backup`）与核心状态 JSON 白名单
快照到 `<data_dir>/backups/YYYY-MM-DD/`，并按配置自动清理过期备份。
绝不拷贝任何密钥文件或大体积媒体/知识库目录。
"""

from datetime import date, datetime
import json
import os
import re
import shutil
import sqlite3
import threading
import uuid

from . import io_util

BACKUPS_SUBDIR = 'backups'
_BACKUP_LOCK = threading.Lock()

# 严格白名单：仅备份核心轻量状态文件，绝不触碰密钥或大体积目录
STATE_FILES = (
    'impression.json',
    'impression_history.jsonl',
    'state_short.json',
    'interests.json',
    'solitary_snapshots.json',
    'sights.json',
    'daily_arc.json',
    'music_taste.json',
    'diary.json',
    'world_state.json',
    'proactive_image_meta.json',
    'persona_evolve.json',
    'persona_evolve.md',
    'persona_evolve_history.jsonl',
)

_DATE_DIR_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')


def _backup_section(conf):
    if isinstance(conf, dict):
        sec = conf.get('backup')
        if isinstance(sec, dict):
            return sec
    return {}


def _positive_int(value, default, minimum=1):
    if isinstance(value, bool):
        return default
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, parsed)


def _resolve_now(now=None):
    if now is None:
        return datetime.now()
    if isinstance(now, datetime):
        return now
    if isinstance(now, date):
        return datetime(now.year, now.month, now.day)
    raise TypeError(f'now must be datetime, date, or None, got {type(now).__name__}')


def _parse_date_dir(name):
    if not _DATE_DIR_RE.match(name):
        return None
    try:
        return date.fromisoformat(name)
    except ValueError:
        return None


def is_enabled(conf):
    """读取 `[backup].on`，默认启用（True）。"""
    return bool(_backup_section(conf).get('on', True))


def interval_days(conf):
    """读取 `[backup].interval_days`，最小 1，默认 7。"""
    return _positive_int(_backup_section(conf).get('interval_days', 7), default=7, minimum=1)


def keep_count(conf):
    """读取 `[backup].keep_count`，最小 1，默认 6。"""
    return _positive_int(_backup_section(conf).get('keep_count', 6), default=6, minimum=1)


def list_backups(data_dir):
    """返回 `<data_dir>/backups/` 下有效日期备份目录，按日期降序排列 `[(date_str, full_path), ...]`。"""
    if not data_dir:
        return []
    backups_root = os.path.join(os.fspath(data_dir), BACKUPS_SUBDIR)
    if not os.path.isdir(backups_root):
        return []

    found = []
    try:
        entries = os.listdir(backups_root)
    except OSError:
        return []

    for name in entries:
        if _parse_date_dir(name) is None:
            continue
        full_path = os.path.join(backups_root, name)
        if os.path.isdir(full_path):
            found.append((name, full_path))

    found.sort(key=lambda item: item[0], reverse=True)
    return found


def needs_backup(data_dir, conf, now=None):
    """判断当前是否需要进行一次新的备份。"""
    if not is_enabled(conf):
        return False

    backups = list_backups(data_dir)
    if not backups:
        return True

    latest_date = _parse_date_dir(backups[0][0])
    if latest_date is None:
        return True

    current_date = _resolve_now(now).date()
    return (current_date - latest_date).days >= interval_days(conf)


def _prune_old_backups(data_dir, keep):
    """仅保留最新的 `keep` 份日期备份目录，删除更早的旧备份。"""
    backups = list_backups(data_dir)
    for _, old_path in backups[keep:]:
        shutil.rmtree(old_path, ignore_errors=True)


def run_backup(db_path, data_dir, conf, now=None):
    """执行一次在线安全热备并自动滚存清理（非阻塞进程内互斥 + 随机后缀临时目录 + 错误轮转日志）。

    返回备份目录路径字符串；已有备份在进行或当日已存在时安全跳过/幂等返回；
    若过程出错则记录轮转日志、清理临时目录并返回 None，绝不抛出未捕获异常。
    """
    if not _BACKUP_LOCK.acquire(blocking=False):
        return None
    tmp_dir = None
    logger = None
    try:
        if not data_dir:
            return None

        data_dir_str = os.fspath(data_dir)
        logger = io_util.get_rotating_logger(
            'kawakaze.backup',
            os.path.join(data_dir_str, 'backup.log'),
        )
        now_dt = _resolve_now(now)
        date_str = now_dt.date().isoformat()

        backups_root = os.path.join(data_dir_str, BACKUPS_SUBDIR)
        os.makedirs(backups_root, exist_ok=True)

        final_dir = os.path.join(backups_root, date_str)
        if os.path.isdir(final_dir):
            return final_dir
        if os.path.exists(final_dir):
            return None

        tmp_dir = os.path.join(
            backups_root,
            f'.tmp_{date_str}_{os.getpid()}_{uuid.uuid4().hex[:8]}',
        )
        os.makedirs(tmp_dir, exist_ok=False)

        backed_up_files = []
        db_size = 0

        # 1. SQLite 原生在线热备（不锁表、不产生半截坏库）
        if db_path:
            db_path_str = os.fspath(db_path)
            if os.path.isfile(db_path_str):
                dst_db_path = os.path.join(tmp_dir, 'memory.db')
                src_conn = None
                dst_conn = None
                try:
                    src_conn = sqlite3.connect(db_path_str, timeout=5.0)
                    dst_conn = sqlite3.connect(dst_db_path)
                    src_conn.backup(dst_conn)
                finally:
                    if dst_conn is not None:
                        dst_conn.close()
                    if src_conn is not None:
                        src_conn.close()
                db_size = os.path.getsize(dst_db_path)
                backed_up_files.append('memory.db')

        # 2. 复制白名单内的核心状态 JSON 文件
        for filename in STATE_FILES:
            src_file = os.path.join(data_dir_str, filename)
            if os.path.isfile(src_file):
                shutil.copy2(src_file, os.path.join(tmp_dir, filename))
                backed_up_files.append(filename)

        # 3. 写入轻量 manifest.json
        manifest = {
            'created_at': now_dt.isoformat(timespec='seconds'),
            'files': backed_up_files,
            'db_size': db_size,
        }
        manifest_path = os.path.join(tmp_dir, 'manifest.json')
        io_util.atomic_write_json(manifest_path, manifest)

        # 4. 原子重命名到位（若并发导致目标已存在则清理临时目录并幂等返回）
        if os.path.exists(final_dir):
            shutil.rmtree(tmp_dir, ignore_errors=True)
            tmp_dir = None
            return final_dir if os.path.isdir(final_dir) else None

        try:
            os.rename(tmp_dir, final_dir)
            tmp_dir = None
        except OSError as exc:
            logger.warning('backup rename failed (%s -> %s): %s', tmp_dir, final_dir, exc)
            shutil.rmtree(tmp_dir, ignore_errors=True)
            tmp_dir = None
            if os.path.isdir(final_dir):
                return final_dir
            return None

        # 5. 自动滚存清理旧备份
        _prune_old_backups(data_dir_str, keep_count(conf))
        return final_dir
    except Exception as exc:
        if logger is not None:
            logger.error('run_backup failed: %s', exc)
        if tmp_dir and os.path.exists(tmp_dir):
            shutil.rmtree(tmp_dir, ignore_errors=True)
        return None
    finally:
        _BACKUP_LOCK.release()


def maybe_backup(db_path, data_dir, conf, now=None):
    """按需触发备份：满足间隔条件则执行热备并返回路径，否则返回 None。"""
    try:
        if not needs_backup(data_dir, conf, now=now):
            return None
        return run_backup(db_path, data_dir, conf, now=now)
    except Exception:
        return None
