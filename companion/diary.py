# -*- coding: utf-8 -*-
"""每日日记引擎（2026-11-28）。

每天入夜（默认 23 点后）或次日补写昨天，汇总当天全本地真实素材，
以江风第一人称写一篇克制真实的私密日记，原子持久化到 <data_dir>/diary.json：
- 全本地真实数据（对话、图片、当日生活线、情景记忆、独处情绪余味、次日约定、当前状态），
  严禁编造素材里不存在的对话或事件；
- 严守“过河不带行李”：独处快照仅取 mood / drift，绝不读 thought 原文；
- 按 date 唯一去重、降序排列，默认幂等不重复调用 API；
- 解析与 I/O 失败一律优雅降级，不阻塞主流程。
"""
import json
import os
import re
import tempfile
from collections import Counter
from datetime import datetime, timedelta

from . import daily_arc as daily_arc_mod, emotion, evolve as evolve_mod, io_util, space as space_mod, weather as weather_mod

_TS_FMT = '%Y-%m-%d %H:%M:%S'
_DATE_FMT = '%Y-%m-%d'
_WEEKDAYS = ('周一', '周二', '周三', '周四', '周五', '周六', '周日')
_SLOT_LABELS = {
    'morning': '上午',
    'afternoon': '下午',
    'evening': '晚上',
}

_MAX_IMAGES = 8
_MAX_DIALOGUE_CHARS = 1500
_MAX_SINGLE_MSG_CHARS = 180
_MAX_EPISODIC = 6
_MAX_SOLITARY = 3
_MAX_UPCOMING = 3
_MAX_PERSONA_CHARS = 2400

_IMG_TAG_RE = re.compile(r'\[img:([A-Za-z0-9._-]+)\]')
_FENCE_RE = re.compile(r'^\s*```(?:json)?\s*|\s*```\s*$', re.I)
_INNER_BLOCK_RE = re.compile(r'\[inner\].*?\[/inner\]', re.S | re.I)
_INNER_TAIL_RE = re.compile(r'\[inner\].*$', re.S | re.I)
_IMG_NOTE_BLOCK_RE = re.compile(r'\[img_note\].*?\[/img_note\]', re.S | re.I)
_IMG_NOTE_TAIL_RE = re.compile(r'\[img_note\].*$', re.S | re.I)
_EMOTION_TAG_RE = re.compile(r'\[emotion:[^\]\r\n]*\]', re.I)
_CTRL_TAG_RE = re.compile(r'\[(?:noreply|refuse)\]', re.I)

_EN_EMOTION_MAP = {
    'calm': '平静',
    'neutral': '平静',
    'happy': '开心',
    'joy': '开心',
    'smile': '开心',
    'expect': '期待',
    'excited': '期待',
    'shy': '害羞',
    'blush': '害羞',
    'sad': '伤心',
    'wronged': '委屈',
    'aggrieved': '委屈',
    'angry': '愤怒',
    'mad': '愤怒',
    'speechless': '无语',
    'helpless': '无语',
    'confused': '疑惑',
    'curious': '疑惑',
    'surprised': '惊讶',
    'shocked': '惊讶',
    'moved': '感动',
    'touched': '感动',
    'guilty': '心虚',
}

_SYSTEM_SUFFIX = (
    '\n\n# 当前场景：睡前私密日记\n'
    '现在是一天快结束的时候，你一个人安静地写今天的私人日记。\n'
    '这不是发给他的消息，也不是工作日报或流水账，只写给自己看。'
    '保持你一贯冷壳微暖、克制真实的口吻，不说教、不煽情、不矫情。'
)

_DIARY_PROMPT_WITH_CHAT = '''请根据下面这一天（{date_str}，{weekday}）真实发生过的记录，以“我”的第一人称写一篇江风的私密日记。

<今日真实素材>
{materials}
</今日真实素材>

严格要求：
1. 字数控制在 120~260 字，分成 2~3 个自然小段，自然流畅，不要写成流水账或工作总结。
2. 只能写素材里真实出现过的对话、图片、安排或心境，严禁编造任何未发生过的对话、约会或细节；没提到的事宁可不写。
3. 语气冷壳微暖、克制真实，是写给自己看的私密记录，不要写成给他的留言。
4. 绝对不要出现“永远”二字；禁用一切网感词（如宝子、家人们、绝绝子、yyds、咱就是说、一整个等）。
5. 全文感叹号最多 1 个（能不用就不用）。
6. 严禁输出任何系统标签（如 [emotion:...]、[inner]、[noreply]、[refuse]、[img_note]）。
7. 严格只输出一个 JSON 对象，不要附加解释或多余文字：
{{"title":"3~10字短标题（可空字符串）","mood":"从【平静/开心/期待/害羞/伤心/委屈/愤怒/无语/疑惑/惊讶/感动/心虚】选一个词","content":"第一人称日记正文"}}'''

_DIARY_PROMPT_QUIET_DAY = '''今天（{date_str}，{weekday}）他和“我”完全没有对话。请根据下面仅有的真实本地记录，以“我”的第一人称写一篇简短的私密日记。

<今日真实素材>
{materials}
</今日真实素材>

严格要求：
1. 字数简短，控制在 60~120 字，分成 1~2 个自然小段。
2. 如实写“他今天没怎么来 / 今天没聊上”以及自己安静独处的状态，严禁编造任何今天和他的对话、见面或不存在的事件。
3. 语气冷壳微暖、克制平静，不自怜、不怨妇、不煽情。
4. 绝对不要出现“永远”二字；禁用一切网感词（如宝子、家人们、绝绝子、yyds、咱就是说、一整个等）。
5. 全文感叹号最多 1 个（尽量不用）。
6. 严禁输出任何系统标签（如 [emotion:...]、[inner]、[noreply]、[refuse]、[img_note]）。
7. 严格只输出一个 JSON 对象，不要附加解释或多余文字：
{{"title":"3~10字短标题（可空字符串）","mood":"从【平静/开心/期待/害羞/伤心/委屈/愤怒/无语/疑惑/惊讶/感动/心虚】选一个词","content":"第一人称日记正文"}}'''


# ---------- 配置读取 ----------

def _dconf(conf):
    try:
        d = (conf or {}).get('diary')
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def is_enabled(conf):
    """总开关：读取 conf['diary']['on']，默认 True。"""
    try:
        return bool(_dconf(conf).get('on', True))
    except Exception:
        return True


def write_hour(conf):
    """每日最早自动写日记时刻（小时，0~23，默认 23）。"""
    try:
        h = int(_dconf(conf).get('write_hour', 23))
        return max(0, min(23, h))
    except (TypeError, ValueError):
        return 23


def backfill_yesterday(conf):
    """次日是否允许补写昨天的日记：读取 conf['diary']['backfill_yesterday']，默认 True。"""
    try:
        return bool(_dconf(conf).get('backfill_yesterday', True))
    except Exception:
        return True


# ---------- 通用工具 ----------

def _path(data_dir):
    return os.path.join(data_dir, 'diary.json')


def _atomic_write(path, data):
    """原子写 JSON（UTF-8 无 BOM），走公共 io_util，失败自动清理残留 .tmp 文件。"""
    io_util.atomic_write_json(path, data)


def _parse_date(date_str):
    s = str(date_str or '').strip()[:10]
    if len(s) != 10:
        return None
    try:
        return datetime.strptime(s, _DATE_FMT).date()
    except ValueError:
        return None


def _norm_date(date_str):
    d = _parse_date(date_str)
    return d.strftime(_DATE_FMT) if d else ''


def _weekday_of(date_str):
    d = _parse_date(date_str)
    if d is None:
        return ''
    return _WEEKDAYS[d.weekday()]


def _strip_tags(text):
    """剥离可能残留的系统标签（emotion / inner / img_note / noreply / refuse）。"""
    s = str(text or '')
    s = _INNER_BLOCK_RE.sub('', s)
    s = _INNER_TAIL_RE.sub('', s)
    s = _IMG_NOTE_BLOCK_RE.sub('', s)
    s = _IMG_NOTE_TAIL_RE.sub('', s)
    s = _EMOTION_TAG_RE.sub('', s)
    s = _CTRL_TAG_RE.sub('', s)
    return s


def _normalize_emotion(raw):
    """归一化有效情绪词，非法或空返回 ''。"""
    s = str(raw or '').strip()
    if not s:
        return ''
    if s in emotion.EMOTIONS:
        return s
    mapped = _EN_EMOTION_MAP.get(s.lower())
    if mapped:
        return mapped
    return ''


def _limit_exclamations(text, max_count=1):
    """确保正文感叹号（！/!）总数不超过 max_count，超出部分柔和转为句号。"""
    if max_count < 0:
        max_count = 0
    out = []
    seen = 0
    for ch in text:
        if ch in ('！', '!'):
            if seen < max_count:
                seen += 1
                out.append(ch)
            else:
                if not out or out[-1] not in ('。', '？', '?', '…', '\n'):
                    out.append('。')
        else:
            out.append(ch)
    return ''.join(out)


def _clean_content(text):
    s = _strip_tags(text)
    s = s.replace('\r\n', '\n').replace('\r', '\n')
    lines = [line.strip() for line in s.split('\n')]
    s = '\n'.join(lines)
    s = re.sub(r'\n{3,}', '\n\n', s).strip()
    s = _limit_exclamations(s, max_count=1)
    return s


def _clean_title(text):
    s = _strip_tags(text)
    s = re.sub(r'\s+', ' ', s).strip()
    s = s.strip('《》「」『』""\'\'【】')
    s = _limit_exclamations(s, max_count=0)
    return s[:16]


def _clean_images(raw_images):
    if not isinstance(raw_images, list):
        return []
    out = []
    seen = set()
    for item in raw_images:
        name = str(item or '').strip()
        if not name or '..' in name or '/' in name or '\\' in name:
            continue
        if name not in seen:
            seen.add(name)
            out.append(name)
            if len(out) >= _MAX_IMAGES:
                break
    return out


def _normalize_entry(raw):
    """校验并规范化单条日记字典；缺少有效日期或正文返回 None。"""
    if not isinstance(raw, dict):
        return None
    date_str = _norm_date(raw.get('date'))
    if not date_str:
        return None
    content = _clean_content(raw.get('content'))
    if not content:
        return None
    weekday = str(raw.get('weekday') or '').strip() or _weekday_of(date_str)
    title = _clean_title(raw.get('title'))
    mood_raw = str(raw.get('mood') or '').strip()
    mood = _normalize_emotion(mood_raw) or (mood_raw[:12] if mood_raw else '平静')
    try:
        msg_count = max(0, int(raw.get('msg_count', 0)))
    except (TypeError, ValueError):
        msg_count = 0
    images = _clean_images(raw.get('images'))
    created_at = str(raw.get('created_at') or '').strip()[:19]
    if not created_at:
        created_at = date_str + ' 23:00:00'
    return {
        'date': date_str,
        'weekday': weekday,
        'title': title,
        'mood': mood,
        'content': content,
        'msg_count': msg_count,
        'images': images,
        'created_at': created_at,
    }


# ---------- 数据存储 (<data_dir>/diary.json) ----------

def load_all(data_dir):
    """读取全部日记，按 date 去重并降序排列；仅文件缺失返回 []，锁冲突或损坏抛出 JsonStorageError。"""
    if not data_dir:
        return []
    raw = io_util.load_json_safe(
        _path(data_dir),
        list,
        expected_type=list,
        logger=io_util.get_storage_logger(data_dir, 'kawakaze.diary'),
    )
    by_date = {}
    for item in raw:
        entry = _normalize_entry(item)
        if not entry:
            continue
        d = entry['date']
        prev = by_date.get(d)
        if prev is None or entry['created_at'] >= prev['created_at']:
            by_date[d] = entry
    return sorted(by_date.values(), key=lambda x: x['date'], reverse=True)


def list_diaries(data_dir, limit=60):
    """按日期降序返回最近 limit 篇日记（默认 60）。"""
    entries = load_all(data_dir)
    if limit is None:
        return entries
    try:
        n = max(0, int(limit))
    except (TypeError, ValueError):
        n = 60
    return entries[:n]


def has_date(data_dir, date_str):
    """判断指定日期（YYYY-MM-DD）是否已有日记。"""
    target = _norm_date(date_str)
    if not target:
        return False
    return any(e['date'] == target for e in load_all(data_dir))


def get_by_date(data_dir, date_str):
    """按日期读取单篇日记；不存在返回 None。"""
    target = _norm_date(date_str)
    if not target:
        return None
    for e in load_all(data_dir):
        if e['date'] == target:
            return e
    return None


def save_entry(data_dir, entry):
    """按 date 唯一去重写入日记并按 date 降序原子落盘，返回规范化后的条目。"""
    norm = _normalize_entry(entry)
    if not data_dir or not norm:
        return None
    entries = [e for e in load_all(data_dir) if e['date'] != norm['date']]
    entries.append(norm)
    entries.sort(key=lambda x: x['date'], reverse=True)
    _atomic_write(_path(data_dir), entries)
    return norm


# ---------- 素材收集（全本地真实数据） ----------

def _extract_images_from_rows(rows):
    images = []
    seen = set()
    for r in rows:
        if r['role'] != 'user':
            continue
        content = str(r['content'] or '')
        for name in _IMG_TAG_RE.findall(content):
            if '..' in name or '/' in name or '\\' in name:
                continue
            if name not in seen:
                seen.add(name)
                images.append(name)
                if len(images) >= _MAX_IMAGES:
                    return images
    return images


def _format_dialogue_line(row):
    role = row['role']
    speaker = '他' if role == 'user' else '我'
    ts = str(row['ts'] or '')
    hhmm = ts[11:16] if len(ts) >= 16 else ''
    prefix = ('[%s] ' % hhmm) if hhmm else ''

    emo = _normalize_emotion(row['emotion']) if role == 'assistant' else ''
    emo_tag = ('（%s）' % emo) if (emo and emo != '平静') else ''

    body = str(row['content'] or '')
    body = _IMG_TAG_RE.sub('[发了张图]', body)
    body = _strip_tags(body)
    body = re.sub(r'\s+', ' ', body).strip()
    if not body:
        return ''
    if len(body) > _MAX_SINGLE_MSG_CHARS:
        body = body[:_MAX_SINGLE_MSG_CHARS - 1] + '…'
    return '%s%s%s：%s' % (prefix, speaker, emo_tag, body)


def _select_dialogue_excerpts(rows, max_chars=_MAX_DIALOGUE_CHARS):
    """挑选当天精选对话片段：保留头尾与较长/带非平静情绪轮次，总字数控在 ~1500 字内。"""
    formatted = []
    for i, r in enumerate(rows):
        line = _format_dialogue_line(r)
        if not line:
            continue
        emo = _normalize_emotion(r['emotion']) if r['role'] == 'assistant' else ''
        formatted.append({
            'idx': i,
            'role': r['role'],
            'line': line,
            'non_calm': bool(emo and emo != '平静'),
            'has_img': '[发了张图]' in line,
            'raw_len': len(str(r['content'] or '')),
        })
    if not formatted:
        return ''

    full_text = '\n'.join(item['line'] for item in formatted)
    if len(full_text) <= max_chars:
        return full_text

    n = len(formatted)
    picked = set()
    budget = max_chars

    def _try_pick(pos):
        nonlocal budget
        if pos in picked or pos < 0 or pos >= n:
            return False
        cost = len(formatted[pos]['line']) + 4  # 预留换行与省略号开销
        if cost > budget:
            return False
        picked.add(pos)
        budget -= cost
        return True

    # 1) 优先保留开头与结尾轮次
    head_count = min(3, n)
    tail_count = min(5, n)
    for pos in range(head_count):
        _try_pick(pos)
    for pos in range(n - 1, max(n - 1 - tail_count, -1), -1):
        _try_pick(pos)

    # 2) 中间轮次按非平静情绪、含图、字数综合打分补入
    scores = []
    for pos in range(n):
        if pos in picked:
            continue
        it = formatted[pos]
        score = min(it['raw_len'], 200) * 0.5
        if it['non_calm']:
            score += 120
        # 若紧随其后是带非平静情绪的回复，提升触发这轮情绪的用户发言优先级
        if pos + 1 < n and formatted[pos + 1]['non_calm'] and it['role'] == 'user':
            score += 95
        if it['has_img']:
            score += 45
        scores.append((score, pos))
    scores.sort(key=lambda x: (-x[0], x[1]))

    for _score, pos in scores:
        if budget <= 20:
            break
        _try_pick(pos)

    if not picked:
        # 极端情况：单条超长，截断首尾
        return full_text[:max_chars - 1] + '…'

    ordered = sorted(picked)
    out = []
    prev = None
    for pos in ordered:
        if prev is not None and pos > prev + 1:
            out.append('……')
        out.append(formatted[pos]['line'])
        prev = pos
    text = '\n'.join(out)
    if len(text) > max_chars:
        text = text[:max_chars - 1] + '…'
    return text


def _pick_dominant_mood(rows, data_dir):
    """统计当日出现最多的有效 assistant 非空情绪；若无则取 state_short.json 的 emotion 或 '平静'。"""
    counts = Counter()
    last_pos = {}
    for idx, r in enumerate(rows):
        if r['role'] != 'assistant':
            continue
        emo = _normalize_emotion(r['emotion'])
        if emo:
            counts[emo] += 1
            last_pos[emo] = idx
    if counts:
        # 次数优先；并列时优先非平静情绪，再优先较晚出现者
        best = max(
            counts.keys(),
            key=lambda e: (counts[e], 1 if e != '平静' else 0, last_pos[e]),
        )
        return best
    if data_dir:
        try:
            st_path = emotion.state_path(data_dir)
            if os.path.isfile(st_path):
                st = emotion.read_state(data_dir)
                emo = _normalize_emotion(st.get('emotion'))
                if emo:
                    return emo
        except Exception:
            pass
    return '平静'


def _read_daily_arc_for_date(data_dir, date_str):
    """按日期读取她当天三段独处安排（支持 multi-day 保留最近 3 天 + 向下兼容旧格式，#75）。"""
    if not data_dir or not date_str:
        return []
    arc = daily_arc_mod.read_for_date(data_dir, date_str)
    if not isinstance(arc, dict):
        return []
    items = arc.get('items')
    if not isinstance(items, list):
        return []
    out = []
    for it in items:
        if not isinstance(it, dict):
            continue
        slot = str(it.get('slot') or '').strip()
        plan = str(it.get('plan') or '').strip()
        note = str(it.get('note') or '').strip()
        if not plan:
            continue
        lbl = _SLOT_LABELS.get(slot, slot)
        seg = '%s：%s' % (lbl, plan) if lbl else plan
        if note:
            seg += '（%s）' % note
        out.append(seg)
    return out[:3]


def _read_episodic_for_date(conn, date_str):
    """读取当天未被替代的情景记忆（最多 6 条）。"""
    if conn is None:
        return []
    try:
        rows = conn.execute(
            "SELECT content, feeling, ts FROM episodic_memories "
            "WHERE substr(ts, 1, 10) = ? AND superseded_by IS NULL "
            "ORDER BY importance DESC, id DESC LIMIT ?",
            (date_str, _MAX_EPISODIC),
        ).fetchall()
    except Exception:
        return []
    out = []
    for r in rows:
        content = str(r['content'] or '').strip()
        if not content:
            continue
        feeling = str(r['feeling'] or '').strip()
        if feeling:
            out.append('%s（当时感受：%s）' % (content, feeling))
        else:
            out.append(content)
    return out


def _read_solitary_for_date(data_dir, date_str):
    """读取 solitary_snapshots.json 中当天条目的 mood / drift（最多 3 条，严禁读 thought）。"""
    if not data_dir:
        return []
    path = os.path.join(data_dir, 'solitary_snapshots.json')
    try:
        arr = io_util.load_json_safe(
            path,
            list,
            expected_type=list,
            logger=io_util.get_storage_logger(data_dir, 'kawakaze.diary'),
        )
    except io_util.JsonStorageError:
        return []
    if not isinstance(arr, list):
        return []
    matched = []
    for s in arr:
        if not isinstance(s, dict):
            continue
        ts = str(s.get('ts') or '').strip()
        if not ts.startswith(date_str):
            continue
        mood = str(s.get('mood') or '').strip()
        drift = str(s.get('drift') or '').strip()
        if drift == '无':
            drift = ''
        if not mood and not drift:
            continue
        matched.append({
            'time': ts[11:16] if len(ts) >= 16 else '',
            'mood': mood[:40],
            'drift': drift[:80],
        })
    return matched[-_MAX_SOLITARY:]


def _read_tomorrow_upcoming(conn, date_str):
    """读取 upcoming_events 中次日（date_str + 1 天）的未提醒或有效约定（最多 3 条）。"""
    if conn is None:
        return []
    d = _parse_date(date_str)
    if d is None:
        return []
    tomorrow_str = (d + timedelta(days=1)).strftime(_DATE_FMT)
    try:
        rows = conn.execute(
            "SELECT event, kind, reminded FROM upcoming_events "
            "WHERE target_date = ? "
            "ORDER BY reminded ASC, id ASC LIMIT ?",
            (tomorrow_str, _MAX_UPCOMING),
        ).fetchall()
    except Exception:
        return []
    out = []
    for r in rows:
        ev = str(r['event'] or '').strip()
        if ev:
            out.append(ev)
    return out


def _read_today_state(data_dir, date_str, now):
    """仅当 date_str 是今天时，读取 state_short.json 当前状态作为当日收尾参考。"""
    if not data_dir:
        return None
    today_str = (now or datetime.now()).strftime(_DATE_FMT)
    if date_str != today_str:
        return None
    st_path = emotion.state_path(data_dir)
    if not os.path.isfile(st_path):
        return None
    try:
        st = emotion.read_state(data_dir)
    except Exception:
        return None
    state_text = str(st.get('state') or '').strip()
    drift = str(st.get('drift') or '').strip()
    if drift == '无':
        drift = ''
    emo = _normalize_emotion(st.get('emotion')) or '平静'
    if not state_text and not drift:
        return None
    return {'state': state_text, 'drift': drift, 'emotion': emo}


def collect_materials(conn, data_dir, date_str, now=None):
    """汇总指定日期的全部本地真实素材（绝不修改任何数据）。"""
    date_str = _norm_date(date_str)
    now = now or datetime.now()
    rows = []
    if conn is not None and date_str:
        try:
            rows = conn.execute(
                "SELECT id, role, content, emotion, ts FROM messages "
                "WHERE substr(ts, 1, 10) = ? ORDER BY id ASC",
                (date_str,),
            ).fetchall()
        except Exception:
            rows = []

    msg_count = len(rows)
    images = _extract_images_from_rows(rows)
    excerpts = _select_dialogue_excerpts(rows, max_chars=_MAX_DIALOGUE_CHARS)
    default_mood = _pick_dominant_mood(rows, data_dir)
    daily_arc = _read_daily_arc_for_date(data_dir, date_str)
    episodic = _read_episodic_for_date(conn, date_str)
    solitary_moods = _read_solitary_for_date(data_dir, date_str)
    tomorrow_upcoming = _read_tomorrow_upcoming(conn, date_str)
    closing_state = _read_today_state(data_dir, date_str, now)
    weather_line = ''
    try:
        weather_line = weather_mod.diary_line(data_dir, date_str)
    except Exception:
        weather_line = ''
    somatic_line = ''
    try:
        somatic_line = space_mod.diary_somatic_hint(data_dir, date_str, now=now)
    except Exception:
        somatic_line = ''

    return {
        'date': date_str,
        'weekday': _weekday_of(date_str),
        'msg_count': msg_count,
        'images': images,
        'excerpts': excerpts,
        'default_mood': default_mood,
        'daily_arc': daily_arc,
        'episodic': episodic,
        'solitary_moods': solitary_moods,
        'tomorrow_upcoming': tomorrow_upcoming,
        'closing_state': closing_state,
        'weather': weather_line,
        'somatic': somatic_line,
    }


def _render_materials_text(mat):
    sections = []
    sections.append('日期：%s（%s）' % (mat['date'], mat['weekday']))
    if mat.get('weather'):
        sections.append('当日天气：%s' % mat['weather'])
    sections.append('今日消息数：%d 条；当日主导情绪参考：%s' % (
        mat['msg_count'], mat['default_mood']))

    if mat['images']:
        sections.append('他今天发过的图片数：%d 张（具体内容以对话里的描述为准，不要提文件名）' % len(mat['images']))

    if mat['excerpts']:
        sections.append('【今日精选对话片段】\n' + mat['excerpts'])
    else:
        sections.append('【今日对话】\n今天他没有发消息，两人没有对话。')

    if mat['episodic']:
        sections.append('【今日沉淀的情景记忆】\n' + '\n'.join(
            '- ' + item for item in mat['episodic']))

    if mat['daily_arc']:
        sections.append('【我今天的独处小安排】\n' + '；'.join(mat['daily_arc']))

    if mat['solitary_moods']:
        lines = []
        for s in mat['solitary_moods']:
            parts = []
            if s.get('mood'):
                parts.append('心情：%s' % s['mood'])
            if s.get('drift'):
                parts.append('挂念：%s' % s['drift'])
            if parts:
                t = (s['time'] + ' ') if s.get('time') else ''
                lines.append('- %s%s' % (t, '，'.join(parts)))
        if lines:
            sections.append('【今日独处情绪参考（仅作情绪余味，不扩写不存在的事件）】\n' + '\n'.join(lines))

    if mat['tomorrow_upcoming']:
        sections.append(
            '【明天记在心里的事（可选轻描淡写提一句“明天好像有…”，不必生硬罗列）】\n'
            + '\n'.join('- ' + ev for ev in mat['tomorrow_upcoming'])
        )

    if mat.get('somatic'):
        sections.append('【今日微体感轨迹（极轻带过即可，不要写成医学/流水账）】\n' + mat['somatic'])

    st = mat.get('closing_state')
    if st:
        parts = []
        if st.get('state'):
            parts.append('当下状态：%s' % st['state'])
        if st.get('drift'):
            parts.append('心里还挂着：%s' % st['drift'])
        if parts:
            sections.append('【此刻睡前收尾状态参考】\n' + '；'.join(parts))

    return '\n\n'.join(sections)


def _build_messages(persona_text, mat, evolve_block=''):
    persona = str(persona_text or '').strip()
    if len(persona) > _MAX_PERSONA_CHARS:
        persona = persona[:_MAX_PERSONA_CHARS].rstrip() + '\n……'
    ev = str(evolve_block or '').strip()
    if persona and ev:
        head = persona + '\n\n' + ev
    else:
        head = persona or ev
    system_content = (head + _SYSTEM_SUFFIX) if head else _SYSTEM_SUFFIX.strip()

    materials_text = _render_materials_text(mat)
    tpl = _DIARY_PROMPT_WITH_CHAT if mat['msg_count'] > 0 else _DIARY_PROMPT_QUIET_DAY
    user_content = tpl.format(
        date_str=mat['date'],
        weekday=mat['weekday'],
        materials=materials_text,
    )
    return [
        {'role': 'system', 'content': system_content},
        {'role': 'user', 'content': user_content},
    ]


# ---------- 模型输出解析与降级 ----------

_REFUSAL_ERROR_RE = re.compile(
    r'抱歉[，, ]*我(?:无法|不能|没办法|做不到)'
    r'|作为一个?(?:人工)?智能|作为\s*AI\b|无法为您(?:提供|生成|撰写)'
    r'|As an AI\b|I(?: cannot| can\'t| am unable to| apologize| \'m sorry,\s*I (?:cannot|can\'t))'
    r'|^(?:Error|API Error|Request failed|模型调用失败|请求失败|超时)',
    re.I,
)


def _is_refusal_or_error(text):
    """识别模型拒答/异常兜底提示，避免误入库并锁死重试（#75）。"""
    s = str(text or '').strip()
    if len(s) < 8:
        return True
    return bool(_REFUSAL_ERROR_RE.search(s))


def _try_load_json(text):
    """统一复用 io_util.extract_json_obj 非贪婪提取 JSON 对象（#93）。"""
    return io_util.extract_json_obj(text)


def _extract_partial_json_field(text, key):
    """JSON 被截断或格式微损时的字段级兜底提取。"""
    m = re.search(r'"%s"\s*:\s*"((?:[^"\\]|\\.)*)(?:"|$)' % re.escape(key), text, re.S)
    if not m:
        return ''
    val = m.group(1)
    try:
        return json.loads('"' + val.replace('\n', '\\n') + '"')
    except Exception:
        return val.replace('\\n', '\n').replace('\\"', '"')


def _parse_diary_reply(raw, default_mood='平静'):
    """解析模型输出 JSON；解析失败优雅降级为清洗后的纯文本 content。"""
    fallback_mood = _normalize_emotion(default_mood) or '平静'
    text = _FENCE_RE.sub('', str(raw or '').strip()).strip()
    if not text:
        return None

    data = _try_load_json(text)
    if data is not None:
        title = _clean_title(data.get('title'))
        raw_mood = str(data.get('mood') or '').strip()
        mood = _normalize_emotion(raw_mood) or (raw_mood[:12] if raw_mood else fallback_mood)
        content = _clean_content(data.get('content'))
        if content:
            return {'title': title, 'mood': mood, 'content': content}

    # 若文本看起来像损坏的 JSON，先尝试提取 content 字段
    if text.lstrip().startswith('{') and '"content"' in text:
        partial_content = _clean_content(_extract_partial_json_field(text, 'content'))
        if partial_content:
            partial_title = _clean_title(_extract_partial_json_field(text, 'title'))
            raw_mood = _extract_partial_json_field(text, 'mood').strip()
            mood = _normalize_emotion(raw_mood) or (raw_mood[:12] if raw_mood else fallback_mood)
            return {'title': partial_title, 'mood': mood, 'content': partial_content}

    # 纯文本优雅降级
    plain = _clean_content(text)
    if not plain:
        return None
    return {
        'title': '',
        'mood': fallback_mood,
        'content': plain,
    }


# ---------- 自动触发判定与生成入口 ----------

def _has_activity_on_date(conn, data_dir, date_str):
    """判断指定日期是否有本地对话、独处记录或情景记忆。"""
    if conn is not None:
        try:
            row = conn.execute(
                "SELECT 1 FROM messages WHERE substr(ts, 1, 10) = ? LIMIT 1",
                (date_str,),
            ).fetchone()
            if row:
                return True
        except Exception:
            pass
        try:
            row = conn.execute(
                "SELECT 1 FROM episodic_memories "
                "WHERE substr(ts, 1, 10) = ? AND superseded_by IS NULL LIMIT 1",
                (date_str,),
            ).fetchone()
            if row:
                return True
        except Exception:
            pass

    if _read_daily_arc_for_date(data_dir, date_str):
        return True
    if _read_solitary_for_date(data_dir, date_str):
        return True
    return False


def pick_pending_date(conn, data_dir, conf, now=None):
    """判定当前是否需要自动写日记，返回待写日期 YYYY-MM-DD 或 None。

    - 若未启用返回 None；
    - 优先检查今天：若 now.hour >= write_hour(conf) 且今天尚未写过 -> 返回今日；
    - 否则若 backfill_yesterday(conf) 为 True：检查昨天是否未写过，且昨天至少有
      对话或昨天日期的独处/情景记录 -> 返回昨日；
    - 否则返回 None。
    """
    try:
        if not data_dir or not is_enabled(conf):
            return None
        now = now or datetime.now()
        today_str = now.strftime(_DATE_FMT)
        if now.hour >= write_hour(conf) and not has_date(data_dir, today_str):
            return today_str
        if backfill_yesterday(conf):
            yesterday_str = (now.date() - timedelta(days=1)).strftime(_DATE_FMT)
            if not has_date(data_dir, yesterday_str) and _has_activity_on_date(
                conn, data_dir, yesterday_str
            ):
                return yesterday_str
        return None
    except Exception:
        return None


def generate_for_date(conn, client, conf, persona_text, data_dir, date_str,
                      force=False, now=None):
    """为指定日期生成并保存一篇日记，返回 entry 字典或 None。

    - not force 且已有当日日记：直接返回已有条目（幂等，零 API 调用）；
    - client 为 None 或 client.name == 'stub'：返回 None；
    - 调用 client.chat(messages) 生成，校验清洗后原子写入 diary.json。
    """
    try:
        target = _norm_date(date_str)
        if not target or not data_dir:
            return None
        if not force:
            existing = get_by_date(data_dir, target)
            if existing is not None:
                return existing
        if client is None or getattr(client, 'name', '') == 'stub':
            return None
        chat_fn = getattr(client, 'chat', None)
        if not callable(chat_fn):
            return None

        now = now or datetime.now()
        mat = collect_materials(conn, data_dir, target, now=now)
        ev_full = ''
        try:
            ev_full = evolve_mod.render_block(data_dir, conf, tier='full')
        except Exception:
            ev_full = ''
        messages = _build_messages(persona_text, mat, evolve_block=ev_full)
        raw = chat_fn(messages)
        parsed = _parse_diary_reply(raw, default_mood=mat['default_mood'])
        if not parsed or not parsed.get('content') or _is_refusal_or_error(parsed['content']):
            return None

        entry = {
            'date': target,
            'weekday': _weekday_of(target),
            'title': parsed['title'],
            'mood': parsed['mood'],
            'content': parsed['content'],
            'msg_count': mat['msg_count'],
            'images': list(mat['images']),
            'created_at': now.strftime(_TS_FMT),
        }
        return save_entry(data_dir, entry)
    except Exception:
        return None


def ensure_pending(conn, client, conf, persona_text, data_dir, now=None):
    """供心跳/启动调用：检查待写日期并自动生成日记，无待写或失败返回 None。"""
    try:
        now = now or datetime.now()
        target = pick_pending_date(conn, data_dir, conf, now=now)
        if not target:
            return None
        return generate_for_date(
            conn, client, conf, persona_text, data_dir, target,
            force=False, now=now,
        )
    except Exception:
        return None
