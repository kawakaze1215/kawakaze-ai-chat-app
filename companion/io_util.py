# -*- coding: utf-8 -*-
"""公共纯标准库 IO 底座（Wave 1）。

严守零第三方依赖、零 sqlite3、零网络模块红线（供 space.py 等模块安全复用）：
1. atomic_write_text / atomic_write_json：同目录唯一临时文件 + flush/fsync + os.replace + finally 强制清理；
2. load_json_safe + JsonStorageError：仅 FileNotFoundError 返回默认值，PermissionError/锁冲突指数退避重试，
   损坏 JSON 先保留 .corrupt.<ts> 备份再抛异常，绝不覆盖原档；
3. extract_json_obj：剥离 Markdown 围栏并用 JSONDecoder.raw_decode 非贪婪扫描提取合法 dict；
4. get_rotating_logger：线程安全 UTF-8 轮转日志，防重复挂载 handler。
"""
import hashlib
import json
import logging
import logging.handlers
import os
import re
import secrets
import shutil
import threading
import time
from datetime import datetime

_LOGGER_LOCK = threading.Lock()
_FENCE_STRIP_RE = re.compile(r'```(?:json)?\s*([\s\S]*?)```', re.I)
_CORRUPT_BACKUP_LOCK = threading.Lock()

# 外部不可信文本控制标签清洗正则（#21 / #22：防间接提示词注入）
_CTRL_BLOCK_RE = re.compile(
    r'\[(state_update|send_image|send_svg|inner|img_note)\][\s\S]*?\[/\1\]',
    re.I,
)
_CTRL_SINGLE_TAG_RE = re.compile(
    r'\[/?(?:state_update|send_image|send_svg|inner|img_note|noreply|refuse)\]'
    r'|\[(?:emotion|img):[^\]]*\]'
    r'|</?external_(?:web|obs|kb)_data>',
    re.I,
)


def strip_control_tags(text):
    """剥离外部不可信文本中伪造的控制标签与外部数据定界符（大小写不敏感）。"""
    if not text:
        return ''
    s = str(text)
    s = _CTRL_BLOCK_RE.sub('', s)
    s = _CTRL_SINGLE_TAG_RE.sub('', s)
    return s.strip()


class JsonStorageError(RuntimeError):
    """JSON 持久化读取失败（锁冲突/权限错误/文件内容损坏）时抛出，阻止调用方覆写原档。"""

    def __init__(self, message, path='', cause=None, corrupt_backup=''):
        super().__init__(message)
        self.path = path
        self.cause = cause
        self.corrupt_backup = corrupt_backup


class _SafeRotatingFileHandler(logging.handlers.RotatingFileHandler):
    """延迟打开且每次写入后释放 Windows 文件句柄的轮转日志 Handler（保留父类线程锁与轮转语义）。"""

    def __init__(self, filename, maxBytes=0, backupCount=0, encoding='utf-8'):
        super().__init__(
            filename,
            mode='a',
            maxBytes=maxBytes,
            backupCount=backupCount,
            encoding=encoding,
            delay=True,
        )

    def emit(self, record):
        try:
            super().emit(record)
        finally:
            self.close()


def get_rotating_logger(name, log_path, max_bytes=2 * 1024 * 1024, backup_count=3):
    """获取线程安全 UTF-8 轮转日志器，防止对同一路径重复挂载 handler。"""
    abs_log = os.path.abspath(log_path)
    parent = os.path.dirname(abs_log)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with _LOGGER_LOCK:
        logger = logging.getLogger(name)
        logger.setLevel(logging.INFO)
        logger.propagate = False
        norm_target = os.path.normcase(abs_log)
        for h in logger.handlers:
            base = getattr(h, 'baseFilename', None)
            if base and os.path.normcase(os.path.abspath(base)) == norm_target:
                return logger
        handler = _SafeRotatingFileHandler(
            abs_log,
            maxBytes=max(1024, int(max_bytes)),
            backupCount=max(1, int(backup_count)),
            encoding='utf-8',
        )
        handler.setFormatter(logging.Formatter(
            '%(asctime)s [%(levelname)s] [%(name)s] %(message)s',
            datefmt='%Y-%m-%d %H:%M:%S',
        ))
        logger.addHandler(handler)
        return logger


def get_storage_logger(data_dir=None, name='kawakaze.io_storage'):
    """获取绑定在指定数据目录下的存储错误轮转日志器（按目录区分 logger，避免跨目录串写）。"""
    base = os.path.abspath(data_dir or 'data')
    log_path = os.path.join(base, 'io_storage.log')
    dir_tag = hashlib.sha1(os.path.normcase(base).encode('utf-8')).hexdigest()[:8]
    scoped_name = f'{name}.{dir_tag}'
    try:
        return get_rotating_logger(scoped_name, log_path)
    except Exception:
        return logging.getLogger(scoped_name)


def get_inner_logger(data_dir=None, max_bytes=2 * 1024 * 1024, backup_count=3):
    """获取共享的 inner_log.txt 线程安全轮转日志器（chat / proactive / daemon 统一串行写）。"""
    base = os.path.abspath(data_dir or '.')
    log_path = os.path.join(base, 'inner_log.txt')
    dir_tag = hashlib.sha1(os.path.normcase(base).encode('utf-8')).hexdigest()[:8]
    scoped_name = f'kawakaze.inner_log.{dir_tag}'
    return get_rotating_logger(
        scoped_name,
        log_path,
        max_bytes=max_bytes,
        backup_count=backup_count,
    )


def _unique_tmp_path(target_path):
    abs_path = os.path.abspath(target_path)
    parent = os.path.dirname(abs_path) or '.'
    base = os.path.basename(abs_path)
    token = f'{os.getpid()}.{threading.get_ident()}.{secrets.token_hex(4)}'
    return os.path.join(parent, f'.{base}.{token}.tmp')


def atomic_write_text(path, text, encoding='utf-8'):
    """同目录唯一临时文件写入 + flush + fsync + os.replace 原子替换，异常时强制清理 .tmp。"""
    abs_path = os.path.abspath(path)
    parent = os.path.dirname(abs_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp_path = _unique_tmp_path(abs_path)
    try:
        with open(tmp_path, 'w', encoding=encoding) as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, abs_path)
    finally:
        if os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def atomic_write_json(path, obj, indent=2):
    """安全原子写 JSON（UTF-8，保留中文，flush+fsync+replace，绝不残留 .tmp）。"""
    payload = json.dumps(obj, ensure_ascii=False, indent=indent)
    atomic_write_text(path, payload, encoding='utf-8')


def _file_sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _backup_corrupt_file(path):
    """将损坏的 JSON 原件备份为 <path>.corrupt.<时间戳>（若同内容尚未备份）。"""
    abs_path = os.path.abspath(path)
    parent = os.path.dirname(abs_path) or '.'
    base = os.path.basename(abs_path)
    prefix = base + '.corrupt.'
    with _CORRUPT_BACKUP_LOCK:
        try:
            src_hash = _file_sha256(abs_path)
            for fn in os.listdir(parent):
                if fn.startswith(prefix):
                    cand = os.path.join(parent, fn)
                    if os.path.isfile(cand):
                        try:
                            if _file_sha256(cand) == src_hash:
                                return cand
                        except OSError:
                            pass
            ts = datetime.now().strftime('%Y%m%d_%H%M%S')
            dst = os.path.join(parent, f'{base}.corrupt.{ts}')
            if os.path.exists(dst):
                dst = os.path.join(parent, f'{base}.corrupt.{ts}_{secrets.token_hex(2)}')
            shutil.copy2(abs_path, dst)
            return dst
        except OSError:
            return ''


def load_json_safe(
    path,
    default_factory,
    *,
    retries=3,
    retry_delay=0.08,
    expected_type=None,
    logger=None,
):
    """防炸档 JSON 安全读盘。

    规则：
    - 仅 FileNotFoundError 时调用 default_factory() 返回默认值；
    - PermissionError / 临时文件锁 OSError 按 retry_delay 指数退避重试 retries 次，
      仍失败则记录日志并抛出 JsonStorageError（绝不返回默认值）；
    - JSONDecodeError / UnicodeDecodeError / 顶层类型不符时，先将损坏原件备份为
      <path>.corrupt.<时间戳>（若尚未备份），记录日志后抛出 JsonStorageError。
    """
    abs_path = os.path.abspath(path)
    log = logger or get_storage_logger(os.path.dirname(abs_path))
    max_retries = max(0, int(retries))
    base_delay = max(0.0, float(retry_delay))

    for attempt in range(max_retries + 1):
        try:
            with open(abs_path, 'r', encoding='utf-8') as f:
                data = json.load(f)
            if expected_type is not None and not isinstance(data, expected_type):
                bak = _backup_corrupt_file(abs_path)
                msg = (
                    f'JSON 顶层结构非法（期望 {expected_type}，实际 {type(data).__name__}）: '
                    f'{abs_path}（损坏备份: {bak or "无"}）'
                )
                log.error(msg)
                raise JsonStorageError(msg, path=abs_path, corrupt_backup=bak)
            return data
        except FileNotFoundError:
            return default_factory()
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            bak = _backup_corrupt_file(abs_path)
            msg = f'JSON 解析损坏: {abs_path} | cause={exc} | backup={bak or "无"}'
            log.error(msg)
            raise JsonStorageError(msg, path=abs_path, cause=exc, corrupt_backup=bak) from exc
        except (PermissionError, OSError) as exc:
            if attempt < max_retries:
                time.sleep(base_delay * (2 ** attempt))
                continue
            msg = f'JSON 读取被占用或 I/O 失败（重试 {max_retries} 次后放弃）: {abs_path} | cause={exc}'
            log.error(msg)
            raise JsonStorageError(msg, path=abs_path, cause=exc) from exc


def extract_json_obj(text):
    """非贪婪 JSON 对象提取：先剥离 Markdown 代码围栏，再逐 `{` 用 raw_decode 提取首个合法 dict。"""
    if not text:
        return None
    s = str(text)
    candidates = []
    for m in _FENCE_STRIP_RE.finditer(s):
        inner = m.group(1).strip()
        if inner:
            candidates.append(inner)
    candidates.append(s)

    for strict in (True, False):
        decoder = json.JSONDecoder(strict=strict)
        for cand in candidates:
            pos = 0
            n = len(cand)
            while pos < n:
                idx = cand.find('{', pos)
                if idx == -1:
                    break
                try:
                    obj, _ = decoder.raw_decode(cand, idx)
                    if isinstance(obj, dict):
                        return obj
                except json.JSONDecodeError:
                    pass
                pos = idx + 1
    return None
