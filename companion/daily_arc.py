"""当日生活线（2026-11-26 #8 Daily Arc）。

每天起床后（默认 8 点后首次心跳）为她生成 3 段自己的独处小安排
（上午 / 下午 / 晚上），纯本地持久化到 <data_dir>/daily_arc.json：
- 克制、接地气、只写她自己的小事，不涉及用户，不编造共同经历；
- 当日幂等，只生成一次（零重复 API 调用）；
- 按当前时段自动流转状态 pending -> doing -> done；
- 提供 3 个极简文本出口（主对话 / 独处快照 / 主动搭话），失败一律静默降级。
"""
import json
import os
import re
import threading
from datetime import datetime

from . import emotion, interests as interests_mod, io_util

_ARC_LOCK = threading.Lock()
_MAX_KEEP_DAYS = 3

_SLOTS = ('morning', 'afternoon', 'evening')
_SLOT_INDEX = {s: i for i, s in enumerate(_SLOTS)}
_SLOT_LABELS = {
    'morning': '上午',
    'afternoon': '下午',
    'evening': '晚上',
}
_STATUS_TAGS = {
    'done': '（已过）',
    'doing': '（这会儿）',
    'pending': '',
}
_WEEKDAYS = ('周一', '周二', '周三', '周四', '周五', '周六', '周日')
_FENCE_RE = re.compile(r'^\s*```(?:json)?\s*|\s*```\s*$', re.I)

_GEN_PROMPT = '''为她生成今天（{date_str}，{weekday}）的三段独处小安排（上午、下午、晚上各一条）。

参考信息：
- 她最近留意的小兴趣：{interests}
- 她此刻的状态：{mood}

严格要求：
- 只写她自己一个人待着时会做的日常小事（例如翻书、听歌、泡茶、看番、整理东西、逛会儿帖子、午睡、散步等），克制、接地气、不鸡血
- 绝对不能涉及“你”或任何人，严禁编造与他人的约会、聊天或共同经历
- 每条简短自然，不超过 24 个字，不要带时段前缀（如“上午”）
- 严格只输出一个 JSON 对象，不要解释、不要多余文字：
{{"morning":"...","afternoon":"...","evening":"..."}}'''


def _path(data_dir):
    return os.path.join(data_dir, 'daily_arc.json')


def _atomic_write(path, data):
    """原子写 JSON（走公共 io_util，失败自动清理残留 .tmp 文件）。"""
    io_util.atomic_write_json(path, data)


def _clean_text(s, limit):
    text = re.sub(r'\s+', ' ', str(s or '')).strip()
    return text[:limit]


def is_enabled(conf):
    """总开关：读取 conf['daily_arc']['on']，默认 True。"""
    try:
        return bool((conf or {}).get('daily_arc', {}).get('on', True))
    except Exception:
        return True


def wake_hour(conf):
    """最早生成时刻（小时，0~23，默认 8）。"""
    try:
        h = int((conf or {}).get('daily_arc', {}).get('wake_hour', 8))
        return max(0, min(23, h))
    except (TypeError, ValueError):
        return 8


def current_slot(now=None):
    """当前时段：<12 morning，12<=h<18 afternoon，>=18 evening。"""
    now = now or datetime.now()
    h = now.hour
    if h < 12:
        return 'morning'
    if h < 18:
        return 'afternoon'
    return 'evening'


def sync_statuses(arc, now=None):
    """按当前时段推进状态：已过时段置 done，当前时段若 pending 置 doing，
    未来时段保持 pending。就地更新并返回 arc。"""
    if not isinstance(arc, dict):
        return arc
    items = arc.get('items')
    if not isinstance(items, list):
        return arc
    cur_idx = _SLOT_INDEX.get(current_slot(now), 0)
    for it in items:
        if not isinstance(it, dict):
            continue
        idx = _SLOT_INDEX.get(it.get('slot'))
        if idx is None:
            continue
        if idx < cur_idx:
            it['status'] = 'done'
        elif idx == cur_idx:
            if it.get('status') not in ('doing', 'done'):
                it['status'] = 'doing'
        else:
            it['status'] = 'pending'
    return arc


def _normalize_arc(raw, today_str):
    """校验并规范化读出的 JSON；无效或非今日返回 None。"""
    if not isinstance(raw, dict):
        return None
    if str(raw.get('date') or '').strip() != today_str:
        return None
    raw_items = raw.get('items')
    if not isinstance(raw_items, list):
        return None
    by_slot = {}
    for it in raw_items:
        if not isinstance(it, dict):
            continue
        slot = str(it.get('slot') or '').strip()
        if slot not in _SLOT_INDEX or slot in by_slot:
            continue
        plan = _clean_text(it.get('plan'), 24)
        if not plan:
            continue
        status = str(it.get('status') or 'pending').strip()
        if status not in ('pending', 'doing', 'done'):
            status = 'pending'
        note = _clean_text(it.get('note'), 28)
        by_slot[slot] = {
            'slot': slot,
            'plan': plan,
            'status': status,
            'note': note,
        }
    if len(by_slot) != len(_SLOTS):
        return None
    return {
        'date': today_str,
        'items': [by_slot[s] for s in _SLOTS],
    }


def _load_days_map(data_dir):
    """读取 daily_arc.json 为 {date_str: normalized_arc}（向下兼容旧单日格式，#75）。"""
    if not data_dir:
        return {}
    try:
        raw = io_util.load_json_safe(
            _path(data_dir),
            dict,
            expected_type=dict,
            logger=io_util.get_storage_logger(data_dir, 'kawakaze.daily_arc'),
        )
    except Exception:
        return {}
    if not isinstance(raw, dict):
        return {}
    days = {}
    raw_days = raw.get('days')
    if isinstance(raw_days, dict):
        for k, v in raw_days.items():
            dk = str(k or '').strip()[:10]
            norm = _normalize_arc(v, dk)
            if norm is not None:
                days[dk] = norm
    top_date = str(raw.get('date') or '').strip()[:10]
    if top_date and top_date not in days:
        norm = _normalize_arc(raw, top_date)
        if norm is not None:
            days[top_date] = norm
    return days


def _save_day_arc(data_dir, arc):
    """保留最近 3 天按日期索引的 daily_arc.json，同时镜像最新日期到顶层以向下兼容（#75）。"""
    if not data_dir or not isinstance(arc, dict):
        return
    dkey = str(arc.get('date') or '').strip()[:10]
    if not dkey:
        return
    with _ARC_LOCK:
        days = _load_days_map(data_dir)
        days[dkey] = arc
        keep_keys = sorted(days.keys(), reverse=True)[:_MAX_KEEP_DAYS]
        trimmed = {k: days[k] for k in keep_keys}
        latest = trimmed[keep_keys[0]]
        payload = {
            'date': latest['date'],
            'items': latest['items'],
            'days': trimmed,
        }
        _atomic_write(_path(data_dir), payload)


def read_for_date(data_dir, date_str):
    """按日期读取生活线（支持次日回溯昨日弧线，兼容旧单日格式，#75）。"""
    if not data_dir or not date_str:
        return None
    dkey = str(date_str).strip()[:10]
    days = _load_days_map(data_dir)
    return days.get(dkey)


def _read_raw_today(data_dir, now=None):
    if not data_dir:
        return None
    now = now or datetime.now()
    today_str = now.strftime('%Y-%m-%d')
    return read_for_date(data_dir, today_str)


def read_today(data_dir, now=None):
    """读取今日有效生活线并同步时段状态（纯只读，无今日数据返回 None）。"""
    arc = _read_raw_today(data_dir, now=now)
    if arc is None:
        return None
    return sync_statuses(arc, now=now)


def _top_interests(data_dir, limit=2):
    """取前 limit 个活跃小兴趣主题。"""
    try:
        arr = interests_mod.load(data_dir)
    except Exception:
        return []
    if not arr:
        return []
    active = []
    fallback = []
    for it in arr:
        if not isinstance(it, dict):
            continue
        topic = _clean_text(it.get('topic'), 20)
        if not topic or it.get('sleeping'):
            continue
        strength = float(it.get('strength', 0.5) or 0.0)
        if strength <= 0:
            continue
        try:
            tier = interests_mod.tier_of(it)
        except Exception:
            tier = 'light'
        if it.get('kind') == 'her' and tier != 'dormant':
            active.append((strength, topic))
        else:
            fallback.append((strength, topic))
    active.sort(key=lambda x: x[0], reverse=True)
    fallback.sort(key=lambda x: x[0], reverse=True)
    picked = [t for _, t in active[:limit]]
    for _, t in fallback:
        if len(picked) >= limit:
            break
        if t not in picked:
            picked.append(t)
    return picked[:limit]


def _parse_plan_json(raw):
    """健壮解析模型输出 JSON（统一调用 io_util.extract_json_obj 非贪婪提取，#93）。"""
    data = io_util.extract_json_obj(raw)
    if not isinstance(data, dict):
        return None
    plans = {}
    for slot in _SLOTS:
        val = _clean_text(data.get(slot), 24)
        if not val:
            return None
        plans[slot] = val
    return plans


def ensure_today(client, conf, data_dir, now=None):
    """确保当日生活线已生成（幂等、失败静默返回 None）。

    - 未启用：直接返回 None（零 API 调用）；
    - 今日已有有效数据：同步状态（必要时落盘）并返回（零 API 调用）；
    - client 为 stub 或早于 wake_hour：返回已有数据（无则 None，零 API 调用）；
    - 否则调用 client.judge（兼容 chat 兜底）生成并原子落盘。
    """
    try:
        if not data_dir or not is_enabled(conf):
            return None
        now = now or datetime.now()
        existing = _read_raw_today(data_dir, now=now)
        if existing is not None:
            before = [it['status'] for it in existing['items']]
            sync_statuses(existing, now=now)
            after = [it['status'] for it in existing['items']]
            if after != before:
                try:
                    _save_day_arc(data_dir, existing)
                except Exception:
                    pass
            return existing
        if client is None or getattr(client, 'name', '') == 'stub':
            return None
        if now.hour < wake_hour(conf):
            return None

        topics = _top_interests(data_dir, limit=2)
        interests_text = '、'.join(topics) if topics else '暂无特别挂念的小兴趣'
        try:
            st = emotion.read_state(data_dir)
            mood = _clean_text(
                st.get('state') or st.get('emotion') or '平静', 24) or '平静'
        except Exception:
            mood = '平静'

        prompt = _GEN_PROMPT.format(
            date_str=now.strftime('%Y-%m-%d'),
            weekday=_WEEKDAYS[now.weekday()],
            interests=interests_text,
            mood=mood,
        )
        if hasattr(client, 'judge') and callable(client.judge):
            raw = client.judge(prompt)
        elif hasattr(client, 'chat') and callable(client.chat):
            raw = client.chat([{'role': 'user', 'content': prompt}])
        else:
            return None

        plans = _parse_plan_json(raw)
        if not plans:
            return None

        arc = {
            'date': now.strftime('%Y-%m-%d'),
            'items': [
                {'slot': s, 'plan': plans[s], 'status': 'pending', 'note': ''}
                for s in _SLOTS
            ],
        }
        sync_statuses(arc, now=now)
        _save_day_arc(data_dir, arc)
        return arc
    except Exception:
        return None


def record_progress(data_dir, note, now=None):
    """记录当前时段的一句极短进展/随感（<=28 字）并原子保存。"""
    try:
        clean = _clean_text(note, 28)
        if not data_dir or not clean:
            return False
        now = now or datetime.now()
        arc = _read_raw_today(data_dir, now=now)
        if arc is None:
            return False
        sync_statuses(arc, now=now)
        slot = current_slot(now)
        for it in arc['items']:
            if it.get('slot') == slot:
                it['note'] = clean
                break
        _save_day_arc(data_dir, arc)
        return True
    except Exception:
        return False


def context_line(data_dir, conf=None, now=None):
    """主对话极简 1 行注入（<=90 字），无今日数据或关闭返回 ''。"""
    try:
        if conf is not None and not is_enabled(conf):
            return ''
        arc = read_today(data_dir, now=now)
        if not arc:
            return ''
        prefix = '今日自己的小安排（被问"你在干嘛"时参考，别报流水账）：'
        items = arc['items']

        def _render(plans):
            segs = []
            for it, plan in zip(items, plans):
                lbl = _SLOT_LABELS.get(it['slot'], '')
                tag = _STATUS_TAGS.get(it.get('status'), '')
                segs.append('%s%s%s' % (lbl, plan, tag))
            return prefix + '；'.join(segs)

        plans = [it['plan'] for it in items]
        line = _render(plans)
        if len(line) <= 90:
            return line

        # 超 90 字时按最长项逐步收敛，保证三个时段与状态标签均完整保留
        while len(line) > 90:
            longest_i = max(range(len(plans)), key=lambda i: len(plans[i]))
            if len(plans[longest_i]) <= 3:
                break
            plans[longest_i] = plans[longest_i][:-2] + '…'
            line = _render(plans)
        return line[:90]
    except Exception:
        return ''


def solitary_hint(data_dir, conf=None, now=None):
    """独处快照轻量提示：返回当前时段的计划描述，无数据返回 ''。"""
    try:
        if conf is not None and not is_enabled(conf):
            return ''
        now = now or datetime.now()
        arc = read_today(data_dir, now=now)
        if not arc:
            return ''
        slot = current_slot(now)
        for it in arc['items']:
            if it.get('slot') == slot and it.get('plan'):
                return '她今天%s原本给自己留的小事：%s。' % (
                    _SLOT_LABELS[slot], it['plan'])
        return ''
    except Exception:
        return ''


def proactive_hint(data_dir, conf=None, now=None):
    """主动搭话轻量素材：当前/刚完成时段的计划（明确标注顺口可带），无数据返回 ''。"""
    try:
        if conf is not None and not is_enabled(conf):
            return ''
        now = now or datetime.now()
        arc = read_today(data_dir, now=now)
        if not arc:
            return ''
        slot = current_slot(now)
        cur_idx = _SLOT_INDEX.get(slot, 0)
        by_slot = {it['slot']: it for it in arc['items']}
        segs = []
        if cur_idx > 0:
            prev_slot = _SLOTS[cur_idx - 1]
            prev_it = by_slot.get(prev_slot)
            if prev_it and prev_it.get('plan'):
                segs.append('%s刚过：%s' % (
                    _SLOT_LABELS[prev_slot], prev_it['plan']))
        cur_it = by_slot.get(slot)
        if cur_it and cur_it.get('plan'):
            segs.append('%s打算：%s' % (_SLOT_LABELS[slot], cur_it['plan']))
        if not segs:
            return ''
        return '她今天自己的小安排（顺口可带，不合适就不用）：%s' % '；'.join(segs)
    except Exception:
        return ''
