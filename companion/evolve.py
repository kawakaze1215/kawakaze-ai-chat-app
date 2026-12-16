# -*- coding: utf-8 -*-
"""人格缓慢演化层（关系与习惯札记）。

职责：
- 从长期情景记忆、用户画像与印象档位中，低频、增量地提炼两人的相处定调、称呼、
  被他带偏的小习惯（rubbed_off）、只对他的小破例（soft_exceptions）与相处默契（tacit_rules）；
- 严守核心性格锚点（反洗白黑名单 + 印象水位门控 + 单次条数上限 + 仲裁句不可截断）；
- 严守素材隔离：绝不读取 solitary_snapshots.json、diary.json 或 inner_log.txt；
- 纯标准库 + io_util 原子读写 + RLock 并发保护 + 损坏 JSON 绝不静默覆写 + 完整历史回滚。
"""
import copy
import json
import math
import os
import re
import threading
from datetime import datetime

from . import emotion, io_util, timemark

_TS_FMT = '%Y-%m-%d %H:%M:%S'
_EVOLVE_LOCK = threading.RLock()
_CACHE_LOCK = threading.Lock()
_RENDER_CACHE = {}
_RENDER_CACHE_MAX = 64

_SECTIONS = ('rubbed_off', 'soft_exceptions', 'tacit_rules')
_SECTION_LIMITS = {
    'rubbed_off': 4,
    'soft_exceptions': 3,
    'tacit_rules': 5,
}
_SECTION_PREFIX = {
    'rubbed_off': 'rb',
    'soft_exceptions': 'se',
    'tacit_rules': 'tr',
}
_SECTION_LABELS = {
    'rubbed_off': '被他带偏的小习惯',
    'soft_exceptions': '只对他的小破例',
    'tacit_rules': '相处默契',
}

_MAX_STANCE_LEN = 45
_MAX_NICKNAMES = 2
_MAX_NICKNAME_LEN = 12
_MAX_TEXT_LEN = 35
_MAX_WHY_LEN = 25

_ARBITRATION_LINE = (
    '以上是你和他相处下来慢慢磨出的关系、默契与一点性格微调；'
    '如与上方核心性格、说话质感或边界冲突，一律以核心性格为准，别因此变肉麻或丢了分寸。'
)
_COOLING_NOTE = '（近期关系略微降温，相处与称呼先收半拍、观望为主）'

_TREND_TEXT = {
    'warming': '回暖中',
    'cooling': '略微降温·观望中',
    'steady': '平稳',
}

# 反洗白黑名单：拦截企图磨平江风底色或变成顺从客服模板的条目
_WHITEWASH_RE = re.compile(
    r'永远|无条件|百依百顺|不再拒绝|不再嘴硬|不再损他|变得温柔顺从|尽量满足他一切|客服'
)

# 称呼水位门控正则
_SWEET_NICKNAME_RE = re.compile(
    r'亲爱的|宝贝|宝宝|老公|老婆|心肝|甜心|乖乖|达令|honey|baby',
    re.I,
)
_INTIMATE_NICKNAME_RE = re.compile(
    r'亲爱的|宝贝|宝宝|老公|老婆|心肝|甜心|乖乖|达令|honey|baby|亲亲|笨蛋|傻样|傻子|傻瓜|黏人精|阿呆|小家伙|男票|女票|爱人',
    re.I,
)
# 中等水位（0.40 <= value < 0.60）下拦截强依赖型破例
_STRONG_DEP_RE = re.compile(
    r'离不开|非他不可|黏|粘|撒娇|要挟|哄|偏爱|宠|依赖|舍不得|陪着|待在身边|专属|贴贴|腻|无底线|什么都听|全答应'
)

_PROMPT_TAG_RE = re.compile(
    r'<\s*(/?)\s*(当前关系与习惯札记|当前印象档位|长期画像|过往情景记忆|近期对话片段)[^>]*>'
)


# ---------- 路径与基础工具 ----------

def evolve_path(data_dir):
    return os.path.join(data_dir, 'persona_evolve.json')


def evolve_md_path(data_dir):
    return os.path.join(data_dir, 'persona_evolve.md')


markdown_path = evolve_md_path


def evolve_history_path(data_dir):
    return os.path.join(data_dir, 'persona_evolve_history.jsonl')


history_path = evolve_history_path


def _get_logger(data_dir):
    return io_util.get_storage_logger(data_dir, 'kawakaze.evolve')


def _safe_float(mapping, key, default):
    try:
        v = float((mapping or {}).get(key, default))
        return v if math.isfinite(v) else float(default)
    except (TypeError, ValueError):
        return float(default)


def _clean_text(text, max_len=None):
    s = io_util.strip_control_tags(str(text or ''))
    s = re.sub(r'\s+', ' ', s).strip()
    if max_len is not None and len(s) > max_len:
        s = s[:max_len].strip()
    return s


def _escape_prompt_tags(text):
    if not text:
        return ''
    return _PROMPT_TAG_RE.sub(lambda m: '＜%s%s＞' % (m.group(1), m.group(2)), str(text))


def _default_data():
    return {
        'version': 1,
        'updated_at': '',
        'last_reflect_ts': '',
        'bootstrapped': False,
        'pending_reflect': False,
        'pending_reason': '',
        'relationship': {'stance': '', 'nicknames': []},
        'rubbed_off': [],
        'soft_exceptions': [],
        'tacit_rules': [],
    }


def _normalize_item(item, section, fallback_id, today_str):
    if not isinstance(item, dict):
        return None
    text = _clean_text(item.get('text', ''), _MAX_TEXT_LEN)
    if not text:
        return None
    item_id = _clean_text(item.get('id', ''), 16) or fallback_id
    since = _clean_text(item.get('since', ''), 10) or today_str
    why = _clean_text(item.get('why', ''), _MAX_WHY_LEN)
    return {
        'id': item_id,
        'text': text,
        'since': since,
        'why': why,
    }


def _normalize_data(raw):
    base = _default_data()
    if not isinstance(raw, dict):
        return base
    today_str = datetime.now().strftime('%Y-%m-%d')
    base['version'] = 1
    base['updated_at'] = _clean_text(raw.get('updated_at', ''), 32)
    base['last_reflect_ts'] = _clean_text(raw.get('last_reflect_ts', ''), 32)
    base['bootstrapped'] = bool(raw.get('bootstrapped', False))
    base['pending_reflect'] = bool(raw.get('pending_reflect', False))
    base['pending_reason'] = _clean_text(raw.get('pending_reason', ''), 80)

    rel = raw.get('relationship') if isinstance(raw.get('relationship'), dict) else {}
    stance = _clean_text(rel.get('stance', ''), _MAX_STANCE_LEN)
    raw_nicks = rel.get('nicknames') if isinstance(rel.get('nicknames'), list) else []
    nicknames = []
    for n in raw_nicks:
        cn = _clean_text(n, _MAX_NICKNAME_LEN)
        if cn and cn not in nicknames:
            nicknames.append(cn)
        if len(nicknames) >= _MAX_NICKNAMES:
            break
    base['relationship'] = {'stance': stance, 'nicknames': nicknames}

    for sec in _SECTIONS:
        raw_items = raw.get(sec) if isinstance(raw.get(sec), list) else []
        limit = _SECTION_LIMITS[sec]
        prefix = _SECTION_PREFIX[sec]
        normed = []
        seen_ids = set()
        idx = 1
        for it in raw_items:
            if len(normed) >= limit:
                break
            while f'{prefix}{idx}' in seen_ids:
                idx += 1
            ni = _normalize_item(it, sec, f'{prefix}{idx}', today_str)
            if ni is None:
                continue
            if ni['id'] in seen_ids:
                ni['id'] = f'{prefix}{idx}'
            seen_ids.add(ni['id'])
            normed.append(ni)
            idx += 1
        base[sec] = normed
    return base


def _next_id(section, items):
    prefix = _SECTION_PREFIX[section]
    max_num = 0
    for it in items:
        iid = str(it.get('id', ''))
        if iid.startswith(prefix):
            tail = iid[len(prefix):]
            if tail.isdigit():
                max_num = max(max_num, int(tail))
    return f'{prefix}{max_num + 1}'


def _invalidate_cache():
    with _CACHE_LOCK:
        _RENDER_CACHE.clear()


# ---------- 存储与 Markdown 镜像 ----------

def is_enabled(conf):
    return bool((conf or {}).get('evolve', {}).get('on', True))


def load_evolve(data_dir):
    """安全读取 persona_evolve.json：文件不存在返回默认结构；损坏则抛出 JsonStorageError 绝不覆写。"""
    path = evolve_path(data_dir)
    raw = io_util.load_json_safe(
        path,
        _default_data,
        expected_type=dict,
        logger=_get_logger(data_dir),
    )
    return _normalize_data(raw)


def render_markdown(data):
    """生成人类可读的 persona_evolve.md 镜像文本。"""
    d = _normalize_data(data)
    rel = d['relationship']
    lines = [
        '# 关系与习惯札记（自动镜像，请以 persona_evolve.json 为准）',
        '',
        f"- 更新时间：{d['updated_at'] or '（尚未更新）'}",
        f"- 上次反思：{d['last_reflect_ts'] or '（尚未反思）'}",
        '',
        '## 关系定调与称呼',
        f"- 关系定调：{rel['stance'] or '（暂未定调）'}",
        f"- 磨合称呼：{' / '.join(rel['nicknames']) if rel['nicknames'] else '（默认用你）'}",
        '',
    ]
    for sec in _SECTIONS:
        lines.append(f"## {_SECTION_LABELS[sec]}")
        items = d[sec]
        if not items:
            lines.append('- （暂无）')
        else:
            for it in items:
                meta = []
                if it.get('since'):
                    meta.append(it['since'])
                if it.get('why'):
                    meta.append(it['why'])
                tail = f"（{' · '.join(meta)}）" if meta else ''
                lines.append(f"- [{it['id']}] {it['text']}{tail}")
        lines.append('')
    return '\n'.join(lines).rstrip() + '\n'


def _save_evolve_unlocked(data_dir, data, write_md=True):
    normed = _normalize_data(data)
    io_util.atomic_write_json(evolve_path(data_dir), normed)
    if write_md:
        io_util.atomic_write_text(evolve_md_path(data_dir), render_markdown(normed))
    _invalidate_cache()
    return normed


def _append_history_unlocked(data_dir, kind, reason, diff, prev_snapshot, extra=None):
    path = evolve_history_path(data_dir)
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    rec = {
        'ts': datetime.now().strftime(_TS_FMT),
        'kind': str(kind or 'reflect'),
        'reason': _clean_text(reason, 80),
        'diff': diff if isinstance(diff, list) else [],
        'prev_snapshot': prev_snapshot,
    }
    if isinstance(extra, dict):
        rec.update(extra)
    with open(path, 'a', encoding='utf-8') as f:
        f.write(json.dumps(rec, ensure_ascii=False) + '\n')
        f.flush()
        os.fsync(f.fileno())


def _read_history_entries_unlocked(data_dir):
    path = evolve_history_path(data_dir)
    if not os.path.exists(path):
        return []
    entries = []
    with open(path, 'r', encoding='utf-8') as f:
        for line in f:
            s = line.strip()
            if not s:
                continue
            try:
                obj = json.loads(s)
                entries.append(obj if isinstance(obj, dict) else None)
            except json.JSONDecodeError:
                entries.append(None)
    return entries


# ---------- 校验、防洗白与水位门控 ----------

def _contains_whitewash(text):
    return bool(_WHITEWASH_RE.search(text or ''))


def _reject(rejected, op, code, logger=None):
    entry = {'op': op, 'reason': code}
    rejected.append(entry)
    if logger is not None:
        try:
            logger.info('evolve op rejected [%s]: %s', code, json.dumps(op, ensure_ascii=False)[:200])
        except Exception:
            pass


def apply_ops(data, ops, impression, max_ops=2, today=None, logger=None):
    """按增量 ops 协议校验并应用变更（纯内存操作，返回 new_data, applied, rejected）。"""
    cur = _normalize_data(copy.deepcopy(data))
    imp_val = float((impression or {}).get('value', 0.45))
    today_str = today or datetime.now().strftime('%Y-%m-%d')
    cap = max(1, int(max_ops))

    applied = []
    rejected = []

    if not isinstance(ops, list):
        return cur, applied, rejected

    for raw_op in ops:
        if not isinstance(raw_op, dict):
            _reject(rejected, raw_op, 'invalid_op_type', logger)
            continue
        op_name = str(raw_op.get('op') or '').strip()
        if op_name not in ('set_relationship', 'set_nicknames', 'add', 'refine', 'drop'):
            _reject(rejected, raw_op, 'unknown_op', logger)
            continue

        if len(applied) >= cap:
            _reject(rejected, raw_op, 'max_ops_reached', logger)
            continue

        why = _clean_text(raw_op.get('why', ''), _MAX_WHY_LEN)
        if not why:
            _reject(rejected, raw_op, 'empty_why', logger)
            continue

        if op_name == 'set_relationship':
            stance = _clean_text(raw_op.get('stance', ''), _MAX_STANCE_LEN)
            if not stance:
                _reject(rejected, raw_op, 'empty_stance', logger)
                continue
            if _contains_whitewash(stance):
                _reject(rejected, raw_op, 'whitewash_blocked', logger)
                continue
            old_stance = cur['relationship']['stance']
            if stance == old_stance:
                _reject(rejected, raw_op, 'noop_same_stance', logger)
                continue
            cur['relationship']['stance'] = stance
            applied.append({
                'op': 'set_relationship',
                'old': old_stance,
                'stance': stance,
                'why': why,
            })

        elif op_name == 'set_nicknames':
            raw_nicks = raw_op.get('nicknames')
            if not isinstance(raw_nicks, list):
                _reject(rejected, raw_op, 'invalid_nicknames', logger)
                continue
            cleaned = []
            blocked = None
            old_nicks = list(cur['relationship']['nicknames'])
            for item in raw_nicks:
                cn = _clean_text(item, _MAX_NICKNAME_LEN)
                if not cn:
                    continue
                if _contains_whitewash(cn):
                    blocked = 'whitewash_blocked'
                    break
                is_new = cn not in old_nicks
                if is_new:
                    if imp_val < 0.40 and _INTIMATE_NICKNAME_RE.search(cn):
                        blocked = 'water_level_low_nickname'
                        break
                    if imp_val < 0.60 and _SWEET_NICKNAME_RE.search(cn):
                        blocked = 'water_level_sweet_nickname'
                        break
                if cn not in cleaned:
                    cleaned.append(cn)
                if len(cleaned) >= _MAX_NICKNAMES:
                    break
            if blocked:
                _reject(rejected, raw_op, blocked, logger)
                continue
            if cleaned == old_nicks:
                _reject(rejected, raw_op, 'noop_same_nicknames', logger)
                continue
            cur['relationship']['nicknames'] = cleaned
            applied.append({
                'op': 'set_nicknames',
                'old': old_nicks,
                'nicknames': cleaned,
                'why': why,
            })

        elif op_name == 'add':
            sec = str(raw_op.get('section') or '').strip()
            if sec not in _SECTIONS:
                _reject(rejected, raw_op, 'invalid_section', logger)
                continue
            text = _clean_text(raw_op.get('text', ''), _MAX_TEXT_LEN)
            if not text:
                _reject(rejected, raw_op, 'empty_text', logger)
                continue
            if _contains_whitewash(text):
                _reject(rejected, raw_op, 'whitewash_blocked', logger)
                continue
            if sec == 'soft_exceptions':
                if imp_val < 0.40:
                    _reject(rejected, raw_op, 'water_level_low_soft_exception', logger)
                    continue
                if imp_val < 0.60 and _STRONG_DEP_RE.search(text):
                    _reject(rejected, raw_op, 'water_level_mid_strong_dependency', logger)
                    continue
            if len(cur[sec]) >= _SECTION_LIMITS[sec]:
                _reject(rejected, raw_op, 'section_at_capacity', logger)
                continue
            if any(it['text'] == text for it in cur[sec]):
                _reject(rejected, raw_op, 'duplicate_text', logger)
                continue
            new_id = _next_id(sec, cur[sec])
            new_item = {
                'id': new_id,
                'text': text,
                'since': today_str,
                'why': why,
            }
            cur[sec].append(new_item)
            applied.append({
                'op': 'add',
                'section': sec,
                'id': new_id,
                'text': text,
                'why': why,
            })

        elif op_name == 'refine':
            sec = str(raw_op.get('section') or '').strip()
            if sec not in _SECTIONS:
                _reject(rejected, raw_op, 'invalid_section', logger)
                continue
            if sec == 'soft_exceptions' and imp_val < 0.40:
                _reject(rejected, raw_op, 'water_level_low_soft_exception', logger)
                continue
            target_id = _clean_text(raw_op.get('id', ''), 16)
            text = _clean_text(raw_op.get('text', ''), _MAX_TEXT_LEN)
            if not target_id or not text:
                _reject(rejected, raw_op, 'missing_id_or_text', logger)
                continue
            if _contains_whitewash(text):
                _reject(rejected, raw_op, 'whitewash_blocked', logger)
                continue
            if sec == 'soft_exceptions' and imp_val < 0.60 and _STRONG_DEP_RE.search(text):
                _reject(rejected, raw_op, 'water_level_mid_strong_dependency', logger)
                continue
            target = next((it for it in cur[sec] if it['id'] == target_id), None)
            if target is None:
                _reject(rejected, raw_op, 'target_id_not_found', logger)
                continue
            old_text = target['text']
            if old_text == text:
                _reject(rejected, raw_op, 'noop_same_text', logger)
                continue
            target['text'] = text
            target['why'] = why
            applied.append({
                'op': 'refine',
                'section': sec,
                'id': target_id,
                'old_text': old_text,
                'text': text,
                'why': why,
            })

        elif op_name == 'drop':
            sec = str(raw_op.get('section') or '').strip()
            if sec not in _SECTIONS:
                _reject(rejected, raw_op, 'invalid_section', logger)
                continue
            target_id = _clean_text(raw_op.get('id', ''), 16)
            idx = next((i for i, it in enumerate(cur[sec]) if it['id'] == target_id), None)
            if idx is None:
                _reject(rejected, raw_op, 'target_id_not_found', logger)
                continue
            removed = cur[sec].pop(idx)
            applied.append({
                'op': 'drop',
                'section': sec,
                'id': target_id,
                'old_text': removed['text'],
                'why': why,
            })

    return cur, applied, rejected


# ---------- 手动删除与历史回滚 ----------

def drop_item(data_dir, section, item_id, reason='manual_drop'):
    """手动删除一条札记条目（支持 rubbed_off / soft_exceptions / tacit_rules / nicknames）。"""
    sec = str(section or '').strip()
    if sec not in _SECTIONS and sec != 'nicknames':
        return {'ok': False, 'error': '不支持的分区'}
    with _EVOLVE_LOCK:
        if not os.path.exists(evolve_path(data_dir)):
            return {'ok': False, 'error': '尚无关系与习惯札记'}
        cur = load_evolve(data_dir)
        prev_snapshot = copy.deepcopy(cur)
        target = str(item_id or '').strip()
        diff = []

        if sec == 'nicknames':
            nicks = cur['relationship']['nicknames']
            removed = None
            if target in nicks:
                nicks.remove(target)
                removed = target
            elif target.isdigit() and 0 <= int(target) < len(nicks):
                removed = nicks.pop(int(target))
            elif target.startswith('nk') and target[2:].isdigit():
                idx = int(target[2:]) - 1
                if 0 <= idx < len(nicks):
                    removed = nicks.pop(idx)
            if removed is None:
                return {'ok': False, 'error': '未找到该称呼'}
            diff.append({'op': 'drop', 'section': 'nicknames', 'old_text': removed, 'why': _clean_text(reason, _MAX_WHY_LEN)})
        else:
            idx = next((i for i, it in enumerate(cur[sec]) if it['id'] == target), None)
            if idx is None:
                return {'ok': False, 'error': '未找到对应条目'}
            removed = cur[sec].pop(idx)
            diff.append({'op': 'drop', 'section': sec, 'id': target, 'old_text': removed['text'], 'why': _clean_text(reason, _MAX_WHY_LEN)})

        cur['updated_at'] = datetime.now().strftime(_TS_FMT)
        _append_history_unlocked(data_dir, 'drop', reason or 'manual_drop', diff, prev_snapshot)
        saved = _save_evolve_unlocked(data_dir, cur, write_md=True)
        return {'ok': True, 'changed': True, 'data': saved}


def rollback_last(data_dir):
    """回滚最近一次未回滚的演化变更（连续调用可逐级回退，永不重复回滚同一条历史）。"""
    with _EVOLVE_LOCK:
        entries = _read_history_entries_unlocked(data_dir)
        if not entries:
            return {'ok': False, 'error': '没有可回滚的历史版本'}

        already_rolled = {
            e.get('rolled_back_idx')
            for e in entries
            if isinstance(e, dict)
            and e.get('kind') == 'rollback'
            and isinstance(e.get('rolled_back_idx'), int)
        }

        target_idx = None
        target_entry = None
        for idx in range(len(entries) - 1, -1, -1):
            e = entries[idx]
            if not isinstance(e, dict):
                continue
            if e.get('kind') == 'rollback':
                continue
            if idx in already_rolled:
                continue
            if not isinstance(e.get('prev_snapshot'), dict):
                continue
            target_idx = idx
            target_entry = e
            break

        if target_entry is None:
            return {'ok': False, 'error': '没有可回滚的历史版本'}

        current_before = load_evolve(data_dir) if os.path.exists(evolve_path(data_dir)) else _default_data()
        restored = _normalize_data(copy.deepcopy(target_entry['prev_snapshot']))
        restored['updated_at'] = datetime.now().strftime(_TS_FMT)

        _append_history_unlocked(
            data_dir,
            kind='rollback',
            reason='manual_rollback',
            diff=[{
                'op': 'rollback',
                'target_idx': target_idx,
                'target_ts': target_entry.get('ts', ''),
            }],
            prev_snapshot=current_before,
            extra={'rolled_back_idx': target_idx},
        )
        saved = _save_evolve_unlocked(data_dir, restored, write_md=True)
        return {
            'ok': True,
            'data': saved,
            'restored_from': str(target_entry.get('ts') or ''),
        }


# ---------- 素材采集（严格隔离，绝不读独处快照/日记/内心日志） ----------

def has_enough_history(conn):
    """判断是否有足够历史支撑首次冷启动（有效情景记忆 >= 5 或画像事实 >= 3）。"""
    if conn is None:
        return False
    try:
        epi_cnt = conn.execute(
            'SELECT COUNT(*) FROM episodic_memories WHERE superseded_by IS NULL'
        ).fetchone()[0]
        if epi_cnt >= 5:
            return True
        prof_cnt = conn.execute('SELECT COUNT(*) FROM profile_facts').fetchone()[0]
        return prof_cnt >= 3
    except Exception:
        return False


def collect_materials(conn, data_dir, bootstrap=False):
    """只从 episodic_memories（未取代）、profile_facts、impression.json 采集素材；
    仅 bootstrap=True 时额外读取最多 20 条近期 messages 片段。
    严禁读取 solitary_snapshots.json / diary.json / inner_log.txt。"""
    imp = emotion.read_impression(data_dir)
    imp_label, imp_desc = emotion.tier_of(imp['value'])

    profiles = []
    episodics = []
    recent_messages = []

    if conn is not None:
        try:
            rows = conn.execute(
                'SELECT key, value, confidence FROM profile_facts '
                'ORDER BY confidence DESC, updated_at DESC LIMIT 30'
            ).fetchall()
            for r in rows:
                k = _clean_text(r['key'], 24)
                v = _clean_text(r['value'], 120)
                if k and v:
                    profiles.append(f'{k}：{v}')
        except Exception:
            pass

        try:
            seen_ids = set()
            lim = 20 if bootstrap else 15
            recent_rows = conn.execute(
                'SELECT id, content, ts, importance, feeling FROM episodic_memories '
                'WHERE superseded_by IS NULL ORDER BY ts DESC LIMIT ?',
                (lim,),
            ).fetchall()
            top_rows = conn.execute(
                'SELECT id, content, ts, importance, feeling FROM episodic_memories '
                'WHERE superseded_by IS NULL ORDER BY importance DESC, ts DESC LIMIT ?',
                (lim,),
            ).fetchall()
            for r in list(recent_rows) + list(top_rows):
                rid = r['id']
                if rid in seen_ids:
                    continue
                seen_ids.add(rid)
                content = _clean_text(r['content'], 120)
                if not content:
                    continue
                ts_head = str(r['ts'] or '')[:10]
                feeling = _clean_text(r['feeling'], 40)
                line = f'{ts_head} {content}' if ts_head else content
                if feeling:
                    line += f'（她当时觉得：{feeling}）'
                episodics.append(line)
        except Exception:
            pass

        if bootstrap:
            try:
                mrows = conn.execute(
                    'SELECT role, content, ts FROM messages ORDER BY id DESC LIMIT 20'
                ).fetchall()
                for r in reversed(mrows):
                    who = '他' if r['role'] == 'user' else '她'
                    content = _clean_text(r['content'], 120)
                    if content:
                        recent_messages.append(f"[{str(r['ts'] or '')[:16]}] {who}：{content}")
            except Exception:
                pass

    return {
        'impression': {
            'value': imp['value'],
            'label': imp_label,
            'desc': imp_desc,
            'trend': imp['trend'],
            'trend_text': _TREND_TEXT.get(imp['trend'], '平稳'),
        },
        'profiles': profiles,
        'episodics': episodics,
        'recent_messages': recent_messages,
    }


# ---------- 触发判定 ----------

def mark_pending_reflect(data_dir, reason=''):
    """标记有待触发的增量反思（如印象跨越档位时调用）。"""
    with _EVOLVE_LOCK:
        cur = load_evolve(data_dir)
        cur['pending_reflect'] = True
        cur['pending_reason'] = _clean_text(reason, 80) or 'tier_changed'
        _save_evolve_unlocked(data_dir, cur, write_md=False)


def should_auto_reflect(conn, data_dir, conf, now=None):
    """判定是否应当自动触发反思，返回 (should_run, reason, is_bootstrap)。"""
    if not is_enabled(conf):
        return False, 'disabled', False

    path = evolve_path(data_dir)
    if not os.path.exists(path):
        if has_enough_history(conn):
            return True, 'bootstrap', True
        return False, 'insufficient_history', False

    try:
        data = load_evolve(data_dir)
    except io_util.JsonStorageError:
        return False, 'corrupt_storage', False

    if not data.get('bootstrapped'):
        if has_enough_history(conn):
            return True, 'bootstrap', True
        return False, 'insufficient_history', False

    if data.get('pending_reflect'):
        return True, data.get('pending_reason') or 'tier_changed', False

    interval_days = _safe_float((conf or {}).get('evolve', {}), 'interval_days', 5.0)
    if interval_days <= 0:
        return False, 'interval_disabled', False

    now_dt = timemark.parse_ts(now) if now is not None else datetime.now()
    if now_dt is None:
        now_dt = datetime.now()

    last_ts_str = data.get('last_reflect_ts', '')
    last_dt = timemark.parse_ts(last_ts_str)
    if last_dt is not None:
        elapsed_days = (now_dt - last_dt).total_seconds() / 86400.0
        if elapsed_days < interval_days:
            return False, 'not_due', False

    if conn is None:
        return False, 'no_db', False
    try:
        if last_ts_str:
            row = conn.execute(
                'SELECT 1 FROM messages WHERE ts > ? LIMIT 1',
                (last_ts_str,),
            ).fetchone()
        else:
            row = conn.execute('SELECT 1 FROM messages LIMIT 1').fetchone()
        if row is not None:
            return True, 'scheduled', False
    except Exception:
        return False, 'db_error', False

    return False, 'no_new_messages', False


# ---------- 反思 Prompt 与执行 ----------

def _build_reflect_prompt(cur_data, materials, bootstrap, max_ops):
    imp = materials['impression']
    imp_val = imp['value']
    if imp_val < 0.40:
        water_rule = (
            '当前水位较低（生分/客气）：禁止新增亲昵称呼、禁止新增或改写 soft_exceptions；'
            '可以撤掉旧亲昵称呼、在 tacit_rules 写保护边界的相处规则、或把 stance 调整为偏克制观望。'
        )
    elif imp_val < 0.60:
        water_rule = (
            '当前水位中等（熟稔）：允许中性或轻打趣的称呼（禁止“亲爱的/宝贝/宝宝/老公/老婆/心肝”等甜腻称呼），'
            '允许 tacit_rules 和日常小习惯 rubbed_off；禁止在 soft_exceptions 里写强依赖/黏人型破例。'
        )
    else:
        water_rule = '当前水位较高（在意/偏爱）：全部槽位开放，仍须保持江风的清冷分寸与自然护短，绝不变肉麻顺从。'

    if imp.get('trend') == 'cooling':
        water_rule += (
            '\n特别注意：当前关系趋势为【略微降温·观望中】，允许撤掉过甜称呼、'
            '收窄或撤掉过于亲昵的 soft_exceptions，并把 stance 调整为略微收半拍、观望留余地的语气。'
        )

    cur_json = json.dumps({
        'relationship': cur_data['relationship'],
        'rubbed_off': cur_data['rubbed_off'],
        'soft_exceptions': cur_data['soft_exceptions'],
        'tacit_rules': cur_data['tacit_rules'],
    }, ensure_ascii=False, indent=2)

    profiles_txt = '\n'.join(materials['profiles']) or '（暂无）'
    episodics_txt = '\n'.join(materials['episodics']) or '（暂无）'

    msg_block = ''
    if bootstrap and materials.get('recent_messages'):
        msgs_txt = '\n'.join(materials['recent_messages'])
        msg_block = f'\n<近期对话片段>\n{_escape_prompt_tags(msgs_txt)}\n</近期对话片段>\n'

    mode_desc = (
        f'本次是首次冷启动整理：请从过往记忆里提炼初始关系定调、称呼及每个分区 1~3 条最稳的条目（总操作数不超过 {max_ops} 条）。'
        if bootstrap else
        f'本次是低频增量微调：只在有明确长期依据时输出少量变更（总操作数不超过 {max_ops} 条）；若最近没有值得写入长期关系的稳定变化，请直接输出 {{"ops": []}}，宁缺毋滥。'
    )

    return f'''你在为“江风”维护一份缓慢演化的《关系与习惯札记》。只输出合法 JSON，不要输出任何额外解释。

江风核心铁律（不可磨平）：
- 底子清冷务实、不爱听空话、有自主拒绝权；绝不允许变成百依百顺、不再拒绝、不再嘴硬、客服式顺从模板。
- 严禁出现“永远、无条件、百依百顺、不再拒绝、不再嘴硬、不再损他、变得温柔顺从、尽量满足他一切、客服”等措辞。
- 水位与趋势门控：{water_rule}
- {mode_desc}

<当前关系与习惯札记>
{_escape_prompt_tags(cur_json)}
</当前关系与习惯札记>

<当前印象档位>
档位：{imp['label']}（{imp['desc']}）
近期趋势：{imp['trend_text']}
</当前印象档位>

<长期画像>
{_escape_prompt_tags(profiles_txt)}
</长期画像>

<过往情景记忆>
{_escape_prompt_tags(episodics_txt)}
</过往情景记忆>{msg_block}
容量与字数硬上限：
- relationship.stance <= 45 字（一句话定调她此刻把对方当什么样的人）
- relationship.nicknames <= 2 个，每个 <= 12 字（没磨合出自然称呼就留空数组 []）
- rubbed_off（被他带偏的小习惯/口头禅/共同梗）<= 4 条
- soft_exceptions（只对他的小破例/护短方式）<= 3 条
- tacit_rules（两人磨出的相处默契/避雷规矩）<= 5 条
- 每条 text <= 35 字，每个 op 的 why 必填且 <= 25 字（简述依据）
- 分区已满时禁止 add，只能 refine 或 drop。

支持的操作（ops 列表元素）：
- {{"op": "set_relationship", "stance": "...", "why": "..."}}
- {{"op": "set_nicknames", "nicknames": ["..."], "why": "..."}}
- {{"op": "add", "section": "rubbed_off|soft_exceptions|tacit_rules", "text": "...", "why": "..."}}
- {{"op": "refine", "section": "...", "id": "rb1", "text": "...", "why": "..."}}
- {{"op": "drop", "section": "...", "id": "rb1", "why": "..."}}

严格输出 JSON：
{{"ops": [...]}}'''


def run_reflect(conn, client, conf, data_dir, bootstrap=False, force=False, reason='', now=None):
    """执行一次人格缓慢演化反思（冷启动或增量微调）。"""
    if not force and not is_enabled(conf):
        return {'ok': False, 'changed': False, 'error': '人格缓慢演化已关闭'}
    if client is None or getattr(client, 'name', '') == 'stub' or not hasattr(client, '_post'):
        return {'ok': False, 'changed': False, 'error': '请先配置模型 API Key'}

    log = _get_logger(data_dir)
    now_dt = timemark.parse_ts(now) if now is not None else datetime.now()
    if now_dt is None:
        now_dt = datetime.now()
    now_str = now_dt.strftime(_TS_FMT)
    today_str = now_dt.strftime('%Y-%m-%d')

    with _EVOLVE_LOCK:
        try:
            cur_snapshot = load_evolve(data_dir)
        except io_util.JsonStorageError as exc:
            return {'ok': False, 'changed': False, 'error': str(exc)}

    materials = collect_materials(conn, data_dir, bootstrap=bootstrap)
    max_ops = 10 if bootstrap else max(
        1, int(_safe_float((conf or {}).get('evolve', {}), 'max_ops_per_run', 2))
    )
    prompt = _build_reflect_prompt(cur_snapshot, materials, bootstrap=bootstrap, max_ops=max_ops)
    model = getattr(client, 'distill_model', None) or getattr(client, 'chat_model', '')

    try:
        raw = client._post({
            'messages': [{'role': 'user', 'content': prompt}],
            'temperature': 0.2,
            'response_format': {'type': 'json_object'},
            'thinking': {'type': 'disabled'},
        }, model)
    except Exception as exc:
        log.error('evolve reflect LLM call failed: %s', exc)
        return {'ok': False, 'changed': False, 'error': f'反思调用失败：{exc}'}

    obj = io_util.extract_json_obj(raw)
    if not isinstance(obj, dict):
        return {'ok': False, 'changed': False, 'error': '反思返回格式异常'}
    ops = obj.get('ops', [])
    if not isinstance(ops, list):
        return {'ok': False, 'changed': False, 'error': '反思返回的 ops 字段非法'}

    with _EVOLVE_LOCK:
        try:
            latest = load_evolve(data_dir)
        except io_util.JsonStorageError as exc:
            return {'ok': False, 'changed': False, 'error': str(exc)}
        prev_snapshot = copy.deepcopy(latest)
        imp = emotion.read_impression(data_dir)
        new_data, applied, rejected = apply_ops(
            latest,
            ops,
            imp,
            max_ops=max_ops,
            today=today_str,
            logger=log,
        )
        new_data['last_reflect_ts'] = now_str
        new_data['pending_reflect'] = False
        new_data['pending_reason'] = ''
        if bootstrap:
            new_data['bootstrapped'] = True

        changed = bool(applied)
        if changed:
            new_data['updated_at'] = now_str
            _append_history_unlocked(
                data_dir,
                kind='bootstrap' if bootstrap else 'reflect',
                reason=reason or ('bootstrap' if bootstrap else 'reflect'),
                diff=applied,
                prev_snapshot=prev_snapshot,
            )

        need_md = changed or bootstrap or (not os.path.exists(evolve_md_path(data_dir)))
        saved = _save_evolve_unlocked(data_dir, new_data, write_md=need_md)
        return {
            'ok': True,
            'changed': changed,
            'ops_applied': len(applied),
            'applied': applied,
            'skipped_ops': rejected,
            'rejected': rejected,
            'reason': reason or ('bootstrap' if bootstrap else 'reflect'),
            'data': saved,
            'markdown': render_markdown(saved),
        }


# ---------- 单入口 Prompt 渲染（mtime 缓存 + 公平配额 + 不可截断仲裁句） ----------

def _has_any_content(data):
    rel = data.get('relationship') or {}
    if rel.get('stance') or rel.get('nicknames'):
        return True
    return any(bool(data.get(sec)) for sec in _SECTIONS)


def _render_full(data, imp, max_chars):
    rel = data['relationship']
    stance = _clean_text(rel.get('stance', ''), _MAX_STANCE_LEN)
    nicks = [_clean_text(n, _MAX_NICKNAME_LEN) for n in (rel.get('nicknames') or [])]
    nicks = [n for n in nicks if n]

    fixed_lines = []
    rel_parts = []
    if stance:
        rel_parts.append(f'关系定调：{stance}')
    if nicks:
        rel_parts.append(f"磨合称呼：{'、'.join(nicks)}")
    if rel_parts:
        fixed_lines.append('；'.join(rel_parts))
    if imp.get('trend') == 'cooling':
        fixed_lines.append(_COOLING_NOTE)

    used = sum(len(ln) for ln in fixed_lines) + max(0, len(fixed_lines) - 1)
    rem = max(0, max_chars - used)

    # 公平轮转分配剩余预算，防止任一分区独占饿死其他分区
    sec_texts = {}
    for sec in _SECTIONS:
        cleaned_list = []
        for it in (data.get(sec) or []):
            t = _clean_text(it.get('text', ''), _MAX_TEXT_LEN)
            if t:
                cleaned_list.append(t)
        sec_texts[sec] = cleaned_list

    chosen = {sec: [] for sec in _SECTIONS}
    cursors = {sec: 0 for sec in _SECTIONS}
    exhausted = {sec: (len(sec_texts[sec]) == 0) for sec in _SECTIONS}
    has_prior_lines = bool(fixed_lines)

    while rem > 0 and not all(exhausted.values()):
        progressed = False
        for sec in _SECTIONS:
            if exhausted[sec]:
                continue
            idx = cursors[sec]
            if idx >= len(sec_texts[sec]):
                exhausted[sec] = True
                continue
            text = sec_texts[sec][idx]
            label = _SECTION_LABELS[sec]
            if not chosen[sec]:
                nl_cost = 1 if (has_prior_lines or any(chosen.values())) else 0
                prefix = f'- {label}：'
                cost = nl_cost + len(prefix) + len(text)
                if cost <= rem:
                    chosen[sec].append(text)
                    cursors[sec] += 1
                    rem -= cost
                    progressed = True
                else:
                    avail_for_text = rem - nl_cost - len(prefix)
                    if avail_for_text >= 6:
                        chosen[sec].append(text[:avail_for_text - 1] + '…')
                        cursors[sec] += 1
                        rem = 0
                        progressed = True
                    exhausted[sec] = True
            else:
                cost = 1 + len(text)  # '；' + text
                if cost <= rem:
                    chosen[sec].append(text)
                    cursors[sec] += 1
                    rem -= cost
                    progressed = True
                else:
                    exhausted[sec] = True
        if not progressed:
            break

    body_lines = list(fixed_lines)
    for sec in _SECTIONS:
        if chosen[sec]:
            body_lines.append(f"- {_SECTION_LABELS[sec]}：{'；'.join(chosen[sec])}")

    out_lines = ['# 关系与习惯札记']
    out_lines.extend(body_lines)
    out_lines.append(_ARBITRATION_LINE)
    return '\n'.join(out_lines)


def _render_lite(data):
    rel = data['relationship']
    stance = _clean_text(rel.get('stance', ''), _MAX_STANCE_LEN)
    nicks = [_clean_text(n, _MAX_NICKNAME_LEN) for n in (rel.get('nicknames') or [])]
    nicks = [n for n in nicks if n]

    line1 = ''
    if stance and nicks:
        cand = f"关系定调：{stance}；称呼：{'/'.join(nicks)}"
        if len(cand) <= 80:
            line1 = cand
        else:
            line1 = f'关系定调：{stance}'[:80]
    elif stance:
        line1 = f'关系定调：{stance}'[:80]
    elif nicks:
        line1 = f"称呼：{'/'.join(nicks)}"[:80]

    # 从三个分区轮取最多 2 条简短习惯/默契
    brief_items = []
    for sec in ('tacit_rules', 'rubbed_off', 'soft_exceptions'):
        items = data.get(sec) or []
        if items:
            t = _clean_text(items[0].get('text', ''), _MAX_TEXT_LEN)
            if t:
                brief_items.append(t)
        if len(brief_items) >= 2:
            break

    if not brief_items:
        return line1[:80]

    if line1:
        budget = 80 - len(line1) - 1  # 预留 '\n'
    else:
        budget = 80

    prefix = '默契：'
    if budget < len(prefix) + 5:
        return line1[:80]

    chosen = []
    rem = budget - len(prefix)
    for item in brief_items:
        sep = 1 if chosen else 0
        if sep + len(item) <= rem:
            chosen.append(item)
            rem -= (sep + len(item))
        elif not chosen and rem >= 5:
            chosen.append(item[:rem - 1] + '…')
            rem = 0
            break

    if not chosen:
        return line1[:80]

    line2 = prefix + '；'.join(chosen)
    result = f'{line1}\n{line2}' if line1 else line2
    return result[:80]


def render_block(data_dir, conf=None, tier='full'):
    """单入口渲染器（只读、零副作用，绝不触发 LLM 或建文件）。
    tier: 'full' | 'lite' | 'none'。带基于文件 mtime_ns + size 的线程安全缓存。"""
    if tier == 'none' or not data_dir or not is_enabled(conf):
        return ''
    if tier not in ('full', 'lite'):
        return ''

    ev_path = evolve_path(data_dir)
    if not os.path.exists(ev_path):
        return ''

    max_chars = max(80, int(_safe_float((conf or {}).get('evolve', {}), 'max_chars', 300)))

    try:
        abs_ev = os.path.abspath(ev_path)
        ev_st = os.stat(abs_ev)
        imp_path = emotion.impression_path(data_dir)
        if os.path.exists(imp_path):
            imp_st = os.stat(imp_path)
            imp_key = (imp_st.st_mtime_ns, imp_st.st_size)
        else:
            imp_key = (0, 0)
        cache_key = (abs_ev, ev_st.st_mtime_ns, ev_st.st_size, imp_key[0], imp_key[1], tier, max_chars)
    except OSError:
        return ''

    with _CACHE_LOCK:
        cached = _RENDER_CACHE.get(cache_key)
        if cached is not None:
            return cached

    try:
        data = load_evolve(data_dir)
    except io_util.JsonStorageError:
        return ''

    if not _has_any_content(data):
        rendered = ''
    else:
        imp = emotion.read_impression(data_dir)
        if tier == 'full':
            rendered = _render_full(data, imp, max_chars)
        else:
            rendered = _render_lite(data)

    with _CACHE_LOCK:
        if len(_RENDER_CACHE) >= _RENDER_CACHE_MAX:
            _RENDER_CACHE.clear()
        _RENDER_CACHE[cache_key] = rendered
    return rendered


# ---------- 前端面板 API 载荷 ----------

def api_payload(data_dir, conf=None, history_limit=10):
    """返回面板展示所需的只读结构化数据（不暴露印象数值进度条）。"""
    enabled = is_enabled(conf)
    exists = os.path.exists(evolve_path(data_dir)) if data_dir else False
    try:
        data = load_evolve(data_dir) if data_dir else _default_data()
    except io_util.JsonStorageError as exc:
        return {
            'ok': False,
            'enabled': enabled,
            'exists': exists,
            'error': str(exc),
        }

    imp = emotion.read_impression(data_dir) if data_dir else {'label': '熟稔', 'trend': 'steady'}
    trend = imp.get('trend', 'steady')
    lim = max(0, int(history_limit or 0))
    history_summaries = []
    if data_dir and lim > 0:
        with _EVOLVE_LOCK:
            entries = [e for e in _read_history_entries_unlocked(data_dir) if isinstance(e, dict)]
        for e in entries[-lim:]:
            history_summaries.append({
                'ts': str(e.get('ts') or ''),
                'kind': str(e.get('kind') or ''),
                'reason': str(e.get('reason') or ''),
                'diff': e.get('diff') if isinstance(e.get('diff'), list) else [],
            })

    return {
        'ok': True,
        'enabled': enabled,
        'exists': exists,
        'data': data,
        'rendered_full': render_block(data_dir, conf, tier='full') if data_dir else '',
        'impression': {
            'label': imp.get('label', '熟稔'),
            'trend': trend,
            'trend_text': _TREND_TEXT.get(trend, '平稳'),
        },
        'history': history_summaries,
    }
