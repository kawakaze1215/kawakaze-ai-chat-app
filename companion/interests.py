"""江风的小兴趣（2026-11-13 v3 发展型）。

发展链路：产生（快照 interest）→ 深化（deepen，她自己接着想）→
分档（tier_of，程序判定）→ 出口（主对话注入 block / 主动搭话开场
strong_opener）→ 衰减 → 沉睡 → 复活抽签（对冲固化）。

v3 变更（相对 2026-11-04 v2）：
- 条目扩字段：stance（她对它的看法）/ notes（想到的每一层，程序
  只存她写的想法）/ events（**只有程序记账**：查了下/翻了不少——
  她永远不说自己没做过的事）/ sleeping（沉睡闸，与强度解耦）/
  last_pushed（主动提起冷却）/ last_recalled（偶尔想起冷却）/
  weight（条目级抽签系数例外，如特批不打折的火纹）
- tier_of 分档：dormant/light/medium/strong；notes 数 + 强度共同
  决定，sleeping 最优先，tier_pin 手工钉死
- 网搜轮次不记新兴趣（只 daydream/heart 记）；种子撞上她自己的
  兴趣走 deepen_on_hit 深化
- bump 前先相似去重（2-gram 交集 >= similar_min 视为同一东西），
  命中即清沉睡；新建受每日配额限制，0.35 起步熬过选拔
- sweep 三条删除路径：无 note 衰减到底删 / 沉睡满 purge 天删；
  有 note 的条目只沉睡不删（"忘不掉但不再提"）
- maybe_revive 每日抽签叫醒一条沉睡条目；block 里留"很久没碰"
  偶尔想起位——对冲马太固化
- block() v2 的 line() 升级：第一人称、按档分组、全量 notes

注意：想法（notes/stance）她随便想，事实（events）只有程序写。
"""
import json
import os
import random
import re
import threading
from datetime import datetime, timedelta

from . import io_util

_TS_FMT = '%Y-%m-%d %H:%M:%S'
_NON_WORD_RE = re.compile(r'[^\w\u4e00-\u9fff]+')
_INTERESTS_LOCK = threading.Lock()

# 抽签来源系数：她 1.0 / 他 0.4（她放空时多搜自己的东西）——
# 条目带 weight 字段时以条目为准（个别特批）
KIND_WEIGHT = {'her': 1.0, 'his': 0.4, 'daily': 0.6, 'chat': 0.5, 'rand': 0.5}

_TIERS_CN = (
    ('strong', '可以开口找他说'),
    ('medium', '可以自己岔过去'),
    ('light', '他聊到挨着的，带一句'),
)


def _path(data_dir):
    return os.path.join(data_dir, 'interests.json')


def load(data_dir):
    return io_util.load_json_safe(
        _path(data_dir),
        list,
        expected_type=list,
        logger=io_util.get_storage_logger(data_dir, 'kawakaze.interests'),
    )


def _atomic_dump(path, data):
    """原子写 JSON，走公共 io_util，异常时强制清理残留临时文件。"""
    io_util.atomic_write_json(path, data)


def _save(data_dir, arr):
    """原子落盘，超 200 条上限时先分离保留全部 pinned 核心兴趣，仅淘汰非 pinned 旧条目（#91）。"""
    if len(arr) > 200:
        pinned = [it for it in arr if isinstance(it, dict) and it.get('pinned')]
        normal = [it for it in arr if not (isinstance(it, dict) and it.get('pinned'))]
        keep_n = max(0, 200 - len(pinned))
        keep_set = set(id(x) for x in pinned) | set(id(x) for x in (normal[-keep_n:] if keep_n > 0 else []))
        arr = [it for it in arr if id(it) in keep_set]
    _atomic_dump(_path(data_dir), arr)


def _num(e, key, default):
    try:
        return float(e.get(key, default))
    except (TypeError, ValueError):
        return float(default)


def _parse_ts(s):
    try:
        return datetime.strptime(s or '', _TS_FMT)
    except ValueError:
        return None


# ---------- v3 meta（每日维护的时间戳，独立小文件） ----------

def _meta_path(data_dir):
    return os.path.join(data_dir, 'interests_meta.json')


def _load_meta(data_dir):
    return io_util.load_json_safe(
        _meta_path(data_dir),
        dict,
        expected_type=dict,
        logger=io_util.get_storage_logger(data_dir, 'kawakaze.interests'),
    )


def _save_meta(data_dir, meta):
    _atomic_dump(_meta_path(data_dir), meta)


# ---------- 分档 ----------

def tier_of(it):
    """程序判档（不信模型）：sleeping 最优先，tier_pin 钉死；
    有内容的按 notes 数 + 强度升档。"""
    pin = (it.get('tier_pin') or '').strip()
    if pin:
        return pin
    if it.get('sleeping'):
        return 'dormant'
    s = float(it.get('strength', 0.5))
    n = len(it.get('notes') or [])
    if n == 0:
        return 'dormant'
    if n >= 3 and s >= 0.85:
        return 'strong'
    if n >= 2 and s >= 0.70:
        return 'medium'
    return 'light'


def _norm_topic(s):
    return _NON_WORD_RE.sub('', str(s or '')).strip().lower()


def _bigrams(s):
    s = _norm_topic(s)
    if len(s) < 2:
        return set()
    return {s[i:i + 2] for i in range(len(s) - 1)}


def _similar(a, b, conf=None):
    na, nb = _norm_topic(a), _norm_topic(b)
    if not na or not nb:
        return False
    # 长度 <= 2 的二字话题改为精确子串匹配，避免 2-gram 集合长度只有 1 永远达不到 similar_min=2（#91）
    if len(na) <= 2 or len(nb) <= 2:
        if len(na) < 2 or len(nb) < 2:
            return na == nb
        return (na in nb) or (nb in na)
    e = (conf or {}).get('interests', {})
    try:
        sim_min = int(_num(e, 'similar_min', 2))
    except (TypeError, ValueError):
        sim_min = 2
    return len(_bigrams(na) & _bigrams(nb)) >= max(1, sim_min)


# ---------- 衰减 / 沉睡 / 清理 ----------

def sweep(data_dir, conf, now=None):
    """v4 两段式新陈代谢：
    1) 超 decay_hours（默认 7 天）未提及 → 每 24 小时最多衰减一次，
       核心 pinned 项最低截断至 0.3 且永不沉睡/删除，普通项最低截断至 0.1；
    2) 普通项跌至 <= 0.2 进入沉睡并记录 dormant_since；
    3) 普通项沉睡连续满 14 天仍未在对话中重提 → 直接从 interests.json 删除。
    """
    now = now or datetime.now()
    e = conf.get('interests', {})
    decay_h = _num(e, 'decay_hours', 168)
    step = _num(e, 'decay_step', 0.25)
    dormant_days = _num(e, 'sleep_after_days', 14)
    arr = load(data_dir)
    if not arr:
        return False
    changed = False
    kept = []
    now_str = now.strftime(_TS_FMT)
    for it in arr:
        try:
            ls = datetime.strptime(it.get('last_seen') or '', _TS_FMT)
        except ValueError:
            kept.append(it)
            continue
        pinned = bool(it.get('pinned', False))
        floor = 0.3 if pinned else 0.1
        cur_s = float(it.get('strength', 0.5))
        if cur_s < floor:
            cur_s = floor
            it['strength'] = cur_s
            changed = True

        silent = now - ls
        if silent >= timedelta(hours=decay_h):
            last_dec = _parse_ts(it.get('last_decay_ts'))
            if last_dec is None or (now - last_dec) >= timedelta(hours=24):
                new_s = round(max(floor, cur_s - step), 4)
                if new_s != cur_s or it.get('last_decay_ts') != now_str:
                    it['strength'] = new_s
                    it['last_decay_ts'] = now_str
                    cur_s = new_s
                    changed = True

        if pinned:
            if it.get('sleeping') or it.get('dormant_since'):
                it['sleeping'] = False
                it.pop('dormant_since', None)
                changed = True
            kept.append(it)
            continue

        # 普通兴趣：跌至 <= 0.2 进入沉睡期并记录 dormant_since
        if cur_s <= 0.2 + 1e-9:
            if not it.get('sleeping'):
                it['sleeping'] = True
                it['dormant_since'] = now_str
                changed = True
            elif not it.get('dormant_since'):
                it['dormant_since'] = now_str
                changed = True

        if it.get('sleeping'):
            ds = _parse_ts(it.get('dormant_since')) or ls
            if (now - ds) >= timedelta(days=dormant_days):
                changed = True
                continue  # 沉睡连续满 14 天：自动淘汰删除
        kept.append(it)
    if changed or len(kept) != len(arr):
        _save(data_dir, kept)
        return True
    return False


# ---------- 记账（产生 / 加深 / 去重 / 配额） ----------

def bump(data_dir, topic, conf, kind='', gain=None, now=None):
    """出现即记账（v3）：精确命中 → 加深；相似命中（2-gram 交集
    >= similar_min）→ 当同一条加深（不另立户）；命中同时清沉睡。
    都没有且当日配额未满 → 新建（initial_strength 0.35 起步，得熬过
    一轮深化才够格竞争）。[interests] on=false 时不记账。"""
    e = conf.get('interests', {})
    if not e.get('on', True):
        return False
    now = now or datetime.now()
    init = _num(e, 'initial_strength', 0.35)
    if gain is None:
        gain = _num(e, 'bump_gain', 0.2)
    try:
        quota = int(e.get('new_per_day', 2))
    except (TypeError, ValueError):
        quota = 2
    topic = (topic or '').strip()[:40]
    if not topic:
        return False
    with _INTERESTS_LOCK:
        arr = load(data_dir)
        hit = None
        for it in arr:
            if it.get('topic') == topic:
                hit = it
                break
        if hit is None:
            for it in arr:
                tp = it.get('topic') or ''
                if tp and _similar(tp, topic, conf):
                    hit = it
                    break
        if hit is not None:
            was_sleeping = bool(hit.get('sleeping') or hit.get('dormant_since'))
            new_s = min(1.0, round(max(0.0, float(hit.get('strength', 0.5))) + gain, 4))
            if was_sleeping:
                new_s = max(_num(e, 'revive_strength', 0.45), new_s)
                hit['sleeping'] = False
                hit.pop('dormant_since', None)
            hit['strength'] = new_s
            hit['last_seen'] = now.strftime(_TS_FMT)
            _save(data_dir, arr)
            return True
        if quota > 0:                           # 0/负数 = 不限新条目
            d0 = now.strftime('%Y-%m-%d')
            n_new = sum(1 for it in arr
                        if str(it.get('created') or '').startswith(d0))
            if n_new >= quota:
                return False                    # 今日配额满：丢弃不替换
        arr.append({'topic': topic, 'kind': kind,
                    'strength': min(1.0, init),
                    'stance': '', 'notes': [], 'events': [],
                    'sleeping': False, 'last_pushed': None,
                    'last_recalled': None, 'tier_pin': '',
                    'last_seen': now.strftime(_TS_FMT),
                    'created': now.strftime(_TS_FMT)})
        _save(data_dir, arr)
        return True


def maybe_bump_from_text(data_dir, text, conf, now=None):
    """对话里提到某兴趣主题 → 自动加深（≥2 个共同 2-gram 视为提及）。"""
    if not conf.get('interests', {}).get('on', True):
        return 0
    text = (text or '').strip()
    if not text:
        return 0
    arr = load(data_dir)
    if not arr:
        return 0
    norm_text = _norm_topic(text)
    tb = _bigrams(norm_text)
    n = 0
    for it in arr:
        tp = it.get('topic') or ''
        ntp = _norm_topic(tp)
        if not ntp:
            continue
        # 二字话题（如"钓鱼"/"咖啡"）精确子串匹配；更长话题仍用 >=2 bigram 重合（#91）
        matched = (len(ntp) == 2 and ntp in norm_text) or (len(ntp) > 2 and len(_bigrams(ntp) & tb) >= 2)
        if matched:
            bump(data_dir, tp, conf, now=now)
            n += 1
    return n


# ---------- 抽签种子（供放空网搜） ----------

def pick_weighted(data_dir, conf, exclude=None):
    """从兴趣池按「强度 × 来源系数」加权随机抽一条；池空返回 None。
    系数 KIND_WEIGHT（her 1.0 / his 0.4），条目自带 weight 时以条目
    为准。2026-11-13 v3：修"放空时总在搜他的游戏"。"""
    arr = [it for it in load(data_dir)
           if float(it.get('strength', 0.5)) > 0
           and (not exclude or it.get('topic') != exclude)]
    if not arr:
        return None
    w = []
    for it in arr:
        s = max(0.05, float(it.get('strength', 0.5)))
        ov = it.get('weight')
        used_override = False
        if ov is not None:
            try:
                s = s * float(ov)
                used_override = True
            except (TypeError, ValueError):
                pass
        if not used_override:
            s = s * KIND_WEIGHT.get(it.get('kind') or 'rand', 0.5)
        w.append(max(0.05, s))
    return random.choices(arr, weights=w, k=1)[0]['topic']


# ---------- 深化引擎（她自己接着想一层） ----------

def deepen(client, data_dir, conf, topic, web_results=None,
           persona_text=None, now=None):
    """让模型对着同一条兴趣往下想一层：note 进 notes、stance 覆盖、
    web_results 非空时程序记账 events（查了下/翻了不少）。想法她写、
    事实程序写（events 不接受模型输出）。失败返回 None 不落盘。"""
    e = conf.get('interests', {})
    if not e.get('on', True):
        return None
    if not hasattr(client, '_post'):
        return None
    now = now or datetime.now()
    arr = load(data_dir)
    it = next((x for x in arr if x.get('topic') == topic), None)
    if it is None or it.get('kind') != 'her':
        return None
    notes_max = max(1, int(_num(e, 'notes_max', 6)))
    events_max = max(1, int(_num(e, 'events_max', 5)))
    gain = _num(e, 'deepen_gain', 0.15)
    note_texts = [n.get('text') for n in (it.get('notes') or [])
                  if n.get('text')]
    events = list(it.get('events') or [])
    seg = ['你心里有个东西，最近一直没真正放下：%s' % topic, '']
    seg.append('你之前想到的：')
    seg.extend('- %s' % t for t in note_texts) if note_texts \
        else seg.append('（这是头一回细想）')
    seg.append('你为它做过的：%s' % ('；'.join(events) if events else '还没有'))
    if web_results:
        seg.append('')
        seg.append('你刚翻了下，看到这些：')
        seg.append(web_results[:600])
    prompt = '\n'.join(seg) + '''

就接着往下想一层——今天又想到什么、留意到什么细节、改了什么看法。
可以是具体的（某一句词、招牌的颜色），也可以是态度变了（上次觉得
好，这次觉得有点假）。30 字以内，用你自己的话，不要摘抄。

另外给一句你对它的整体看法（一句话，别客套、别用"挺有意思"这种空话）。

禁止写你去过、做过、见过的事——那些由系统记录，不用你写。

只输出 JSON：{"note":"…","stance":"…"}'''
    messages = []
    if persona_text:
        messages.append({'role': 'system', 'content': persona_text})
    messages.append({'role': 'user', 'content': prompt})
    try:
        raw = client._post({
            'messages': messages,
            'temperature': 0.7,
            'response_format': {'type': 'json_object'},
            'thinking': {'type': 'disabled'},
        }, client.chat_model)
    except Exception:
        return None
    data = io_util.extract_json_obj(raw)
    if not isinstance(data, dict):
        return None
    note = str(data.get('note') or '').strip()[:60]
    stance = str(data.get('stance') or '').strip()[:60]
    # 跨 LLM 耗时调用结束后加锁重读磁盘最新 JSON 并合并增量，绝不覆写中途并发修改（#53）
    with _INTERESTS_LOCK:
        fresh_arr = load(data_dir)
        fresh_it = next((x for x in fresh_arr if x.get('topic') == topic), None)
        if fresh_it is None:
            return note or None
        fresh_note_texts = [
            str(n.get('text') or '').strip()
            for n in (fresh_it.get('notes') or [])
            if isinstance(n, dict) and str(n.get('text') or '').strip()
        ]
        wrote = False
        if note and note not in fresh_note_texts:
            keep = list(fresh_it.get('notes') or [])
            keep.append({'ts': now.strftime(_TS_FMT), 'text': note,
                         'used': False})
            fresh_it['notes'] = keep[-notes_max:]
            wrote = True
        if stance and stance != (fresh_it.get('stance') or ''):
            fresh_it['stance'] = stance
            wrote = True
        if web_results:
            ev = list(fresh_it.get('events') or [])
            if '翻了不少' not in ev:
                if '查了下' in ev:
                    ev = [x for x in ev if x != '查了下'] + ['翻了不少']
                else:
                    ev = ev + ['查了下']
            if ev != (fresh_it.get('events') or []):
                fresh_it['events'] = ev[-events_max:]
                wrote = True
        if wrote:
            fresh_it['strength'] = min(1.0, round(float(fresh_it.get('strength', 0.5)) + gain, 4))
            fresh_it['last_seen'] = now.strftime(_TS_FMT)
            _save(data_dir, fresh_arr)
    return note or None


def maybe_deepen(client, data_dir, conf, persona_text=None, now=None):
    """每日一次深化（快照心跳里顺带调）：挑 notes 最少、强度最高
    的活跃 her 条目，让她接着想一层。挑不到合格候选不消耗当日次数；
    时间戳在调用模型前落盘（模型挂了也只空转一天，不重试轰炸）。"""
    e = conf.get('interests', {})
    if not e.get('on', True) or not e.get('deepen_daily', True):
        return False
    now = now or datetime.now()
    gap_h = _num(e, 'deepen_gap_hours', 24)
    meta = _load_meta(data_dir)
    last = _parse_ts(meta.get('last_deepen'))
    if last is not None and now - last < timedelta(hours=gap_h):
        return False
    notes_max = max(1, int(_num(e, 'notes_max', 6)))
    arr = load(data_dir)
    cands = [it for it in arr
             if it.get('kind') == 'her' and not it.get('sleeping')
             and len(it.get('notes') or []) < notes_max]
    if not cands:
        return False
    pick = min(cands, key=lambda it: (len(it.get('notes') or []),
                                      -float(it.get('strength', 0))))
    meta['last_deepen'] = now.strftime(_TS_FMT)
    _save_meta(data_dir, meta)              # 先记时间：失败也不当日重试
    try:
        deepen(client, data_dir, conf, pick['topic'],
               persona_text=persona_text, now=now)
        return True
    except Exception:
        return False


def deepen_on_hit(client, data_dir, conf, topic, web_results,
                  persona_text=None, now=None):
    """放空网搜的种子撞上她自己的兴趣（tier>=light）→ 顺手深化一层
    （搜到的东西让她消化成自己的想法，不是只刷过）。失败静默。"""
    arr = load(data_dir)
    it = next((x for x in arr if x.get('topic') == topic), None)
    if it is None or it.get('kind') != 'her':
        return None
    if tier_of(it) == 'dormant':
        return None
    return deepen(client, data_dir, conf, topic,
                  web_results=web_results, persona_text=persona_text,
                  now=now)


# ---------- 复活抽签（对冲固化） ----------

def maybe_revive(data_dir, conf, now=None):
    """v4：关闭普通沉睡兴趣的程序自动随机复活（防止沉睡项永远删不掉）。
    沉睡兴趣仅在真实对话被重新提及（bump）时复活。"""
    return False


# ---------- 出口 1：主对话 / 主动搭话的分级注入块 ----------

def _read_drift(data_dir):
    try:
        st = io_util.load_json_safe(
            os.path.join(data_dir, 'state_short.json'),
            dict,
            expected_type=dict,
            logger=io_util.get_storage_logger(data_dir, 'kawakaze.interests'),
        )
        return (st.get('drift') or '').strip()
    except io_util.JsonStorageError:
        return ''


def _pick_notes(it, k, mark_used=False):
    """取至多 k 条非空白 note 供注入：优先没用过的，全用过则回卷；空列表安全返回 []（#91）。"""
    notes = [
        n for n in (it.get('notes') or [])
        if isinstance(n, dict) and str(n.get('text') or '').strip()
    ]
    if not notes:
        return []
    unused = [n for n in notes if not n.get('used')]
    if not unused:
        for n in notes:
            n['used'] = False
        unused = notes
    out = unused[:max(0, int(k))]
    if mark_used:
        for n in out:
            n['used'] = True
    return out


def block(data_dir, conf=None, now=None, limit_light=None):
    """第一人称分级注入块（v3，替代 v2 line() 的消音式注入）。
    strong→【可以开口找他说】 medium→【可以自己岔过去】
    light→【他聊到挨着的，带一句】 + 一格【很久没碰的】偶尔想起位。
    带使用规则：禁念清单禁自我介绍、正事优先；与 drift 撞车的
    条目标注"同一件事"。注入会标记 used / last_recalled 并落盘。"""
    if conf is not None and not conf.get('interests', {}).get('on', True):
        return ''
    now = now or datetime.now()
    e = (conf or {}).get('interests', {})
    if limit_light is None:
        try:
            limit_light = int(e.get('inject_light_top', 3))
        except (TypeError, ValueError):
            limit_light = 3
    arr_all = load(data_dir)
    arr = [it for it in arr_all if it.get('kind') == 'her']
    if not arr:
        return ''
    drift = _read_drift(data_dir)
    recall_gap = _num(e, 'recall_gap_days', 7)
    parts = []
    dirty = False

    for key, label in _TIERS_CN:
        items = [it for it in arr if tier_of(it) == key]
        items.sort(key=lambda it: float(it.get('strength', 0)), reverse=True)
        if key == 'light':
            items = items[:max(1, limit_light)]
        if not items:
            continue
        seg = ['【%s】' % label]
        for it in items:
            line = '- %s' % it['topic']
            if drift and _similar(drift, it['topic']):
                line += '（这条就是你心里挂着的那件事，别当两件事提）'
            seg.append(line)
            stance = (it.get('stance') or '').strip()
            k = 3 if key in ('strong', 'medium') else 1
            notes = _pick_notes(it, k, mark_used=True)
            dirty = dirty or bool(notes)
            if stance:
                seg.append('  你的看法：%s' % stance)
            for n in notes:
                seg.append('  你想过的（%s）：%s' % (n['ts'][5:10], n['text']))
            ev = [x for x in (it.get('events') or []) if x]
            if ev:
                seg.append('  你做过的：%s' % '；'.join(ev[-2:]))
        parts.append('\n'.join(seg))

    # 偶尔想起位：从沉睡且有有效非空 note 的条目里随机一条（杜绝纯空白 notes 触发 IndexError，#91）
    gap = timedelta(days=recall_gap)
    cands = []
    for it in arr:
        if tier_of(it) != 'dormant':
            continue
        if not any(isinstance(n, dict) and str(n.get('text') or '').strip()
                   for n in (it.get('notes') or [])):
            continue
        lr = _parse_ts(it.get('last_recalled'))
        if lr is not None and now - lr < gap:
            continue
        cands.append(it)
    if cands:
        it = random.choice(cands)
        picked_notes = _pick_notes(it, 1, mark_used=False)
        if picked_notes:
            it['last_recalled'] = now.strftime(_TS_FMT)
            note = picked_notes[0]
            seg = ['【很久没碰的，忽然想起才提一嘴】',
                   '- %s：%s' % (it['topic'], str(note.get('text') or '').strip())]
            parts.append('\n'.join(seg))
            dirty = True

    if not parts:
        return ''
    if dirty:
        _save(data_dir, arr_all)
    return ('# 你自己攒下的小兴趣（你自己的东西，不是他的）\n'
            + '\n\n'.join(parts)
            + '\n\n怎么用：话赶话说到那儿了才提，别念清单，别说"我最近'
              '迷上了"这种自我介绍。他在说正事、提问或情绪重时，先接'
              '他的，别岔题；想提自己在意的事，可以在把他的话接完之后'
              '补一句，别抢主场。')


def line(data_dir, conf=None, limit=2):
    """v2 兼容行（旧工具/调试用）：只报有内容的 her 高兴趣。
    主链路请用 block()。"""
    if conf is not None and not conf.get('interests', {}).get('on', True):
        return ''
    arr = sorted((it for it in load(data_dir) if it.get('kind') == 'her'),
                 key=lambda it: float(it.get('strength', 0)), reverse=True)
    topics = [it['topic'] for it in arr
              if tier_of(it) != 'dormant'
              and float(it.get('strength', 0)) > 0.3][:limit]
    if not topics:
        return ''
    return '她最近有些在意的：%s（小兴趣，顺口可提，不硬聊）' \
        % '；'.join(topics)


# ---------- 出口 2：gap 型主动搭话的"拿它开口"行 ----------

def peek_strong_opener(data_dir, conf, now=None):
    """只读挑选一条 strong 档 her 兴趣（48h 内没主动提过），不提前消费冷却（#90）。
    返回 (opener_text, topic) 或 ('', '')。"""
    e = (conf or {}).get('interests', {})
    if not e.get('on', True):
        return '', ''
    now = now or datetime.now()
    cool = _num(e, 'cooldown_hours', 48)
    arr = load(data_dir)
    cands = sorted((it for it in arr
                    if it.get('kind') == 'her' and tier_of(it) == 'strong'),
                   key=lambda it: float(it.get('strength', 0)), reverse=True)
    for it in cands:
        lp = _parse_ts(it.get('last_pushed'))
        if lp is not None and now - lp < timedelta(hours=cool):
            continue
        notes = [n for n in (it.get('notes') or []) if isinstance(n, dict) and str(n.get('text') or '').strip()]
        latest = str(notes[-1]['text']).strip() if notes else ''
        seg = '你这两天自己在琢磨这个：%s' % it['topic']
        if latest:
            seg += '（最新想到的：%s）' % latest
        return seg + ('\n这次找他可以拿它开口——不是找话题，是你真想说，'
                      '用分享的口气说就行，只起个头别展开。'), str(it['topic'])
    return '', ''


def mark_strong_opener_pushed(data_dir, topic, now=None):
    """在主动消息实际生成并放行后，再加锁写盘消费 48h 兴趣开场冷却（#90）。"""
    if not data_dir or not topic:
        return False
    now = now or datetime.now()
    with _INTERESTS_LOCK:
        arr = load(data_dir)
        for it in arr:
            if it.get('topic') == topic:
                it['last_pushed'] = now.strftime(_TS_FMT)
                _save(data_dir, arr)
                return True
    return False


def strong_opener(data_dir, conf, now=None, commit=True):
    """挑一条 strong 档 her 兴趣（48h 内没主动提过）给主动搭话当开场由头。
    commit=True 时立即写盘消费冷却（兼容旧调用方）；commit=False 仅预取不写盘。"""
    text, topic = peek_strong_opener(data_dir, conf, now=now)
    if text and topic and commit:
        mark_strong_opener_pushed(data_dir, topic, now=now)
    return text


# ---------- 见闻库（她自由上网看到的具体内容，白天可真实引用）----------

_SIGHTS_PATH = 'sights.json'


def _sights_path(data_dir):
    return os.path.join(data_dir, _SIGHTS_PATH)


def add_sight(data_dir, topic, text, now=None):
    """存一条她刷到的东西（topic + 内容摘要）。上限 100 条。"""
    now = now or datetime.now()
    topic = (topic or '').strip()[:40]
    text = (text or '').strip()[:300]
    if not topic and not text:
        return False
    arr = io_util.load_json_safe(
        _sights_path(data_dir),
        list,
        expected_type=list,
        logger=io_util.get_storage_logger(data_dir, 'kawakaze.interests'),
    )
    arr.append({'topic': topic, 'text': text,
                'ts': now.strftime(_TS_FMT)})
    _save_sights(data_dir, arr[-100:])
    return True


def recent_sights(data_dir, limit=2):
    """最近刷到的见闻（新→旧）。返回 list[{'topic','text','ts'}]。"""
    arr = io_util.load_json_safe(
        _sights_path(data_dir),
        list,
        expected_type=list,
        logger=io_util.get_storage_logger(data_dir, 'kawakaze.interests'),
    )
    return arr[-limit:][::-1]


def sight_line(data_dir, limit=2):
    """给主动分享注入的行：她最近刷到的东西（含内容摘要，可真实引用）。"""
    arr = recent_sights(data_dir, limit)
    if not arr:
        return ''
    parts = ['「%s」%s' % (a['topic'], a['text'][:100]) for a in arr]
    return '她最近刷到过：%s（她夜里看到的，想聊可以引用，别当他说过的话）' \
        % '；'.join(parts)


def _save_sights(data_dir, arr):
    """见闻库原子写（走公共 io_util，绝不残留 .tmp）。"""
    io_util.atomic_write_json(_sights_path(data_dir), arr)
