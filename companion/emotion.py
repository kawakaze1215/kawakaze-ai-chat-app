"""情绪与印象层（2026-11-03 定稿方案 A+B 数据层）。

三层分离：性格内核（soul，固定）→ 印象底色（impression，缓慢双向）
→ 短期情绪（state_short，临时波动自主衰减）。

文件（JSON 明文，手改保存即生效，重开 exe 载入）：
- data/state_short.json   {"state","drift","emotion","ts"} 情绪一行+心结
                          一行+表情标签（2026-11-11：标签只喂 B 线的脸，
                          不进她的语境注入）
- data/impression.json    {"value","label","ts"} 数值轨道+档位描述

写方纪律（隔离规则，防逻辑崩坏）：
- state_short 只有两条写路径：情绪更新（每轮，吃 inner）与独处快照
  （mood/drift 回灌）——两者都走本模块 write_state()。
- impression 只有蒸馏（含校准）能写，单次限幅一档。
- 失败兜底一律保留旧值，不覆盖。

inner 三道闸（用户拍板：情绪跟心里走，但不许把内心戏当事实）：
更新侧只许提炼感受 / 输出带模糊缘由 / 注入侧注明是感受不是事实。
"""
import json
import math
import os
import random
import re
import threading
from datetime import datetime, timedelta

from . import io_util, timemark

_TS_FMT = '%Y-%m-%d %H:%M:%S'
_EMOTION_LOCK = threading.Lock()
_CALIBRATE_LINE_RE = re.compile(
    r'^\s*(?:分数|评分|数值|impression|value|score)?\s*[:：=]?\s*(0(?:\.\d+)?|1(?:\.0+)?)\s*$',
    re.I,
)
_CALIBRATE_DEC_RE = re.compile(r'(?<![0-9.])(0\.\d+|1\.0+)(?![0-9.])')

# 印象数值轨道 → 档位（prompt 里只见文本，数值只做程序限幅）
_TIERS = [
    (0.00, '退避', '生分，话到嘴边又收回去，能不说就不说'),
    (0.20, '客气', '有分寸的熟，聊得起来但不交底'),
    (0.40, '熟稔', '放下大半防备，会主动轻损打趣，日常顺手'),
    (0.60, '在意', '他的事会挂心，分开后会想，偶尔藏不住关心，嘴上仍收着大半'),
    (0.80, '偏爱', '早已认定在身侧的人：冷壳明显变薄，日常里自然护短且藏不住偏爱；想他、撒娇、舍不得他走愿意大方漏出五六分，说到太直白动心的话才会自己微微害羞卡壳，偶尔把"梦"挂嘴边'),
]

_CALM_STATE = '平静'
_TIER_STEP = 0.2          # 单次蒸馏最多动一档

# ---------- 表情标签（2026-11-11 定案，B 线脸的合同，全表见锚点） ----------
# 判定分场景（2026-11-20 改版）：心里话权重高——嘴上平淡心里有波动按
# 心里话标；但说出口的话明显热（笑出声、来了兴致、话变多）而心里
# 收着时按说出口的标。标签只进 state_short 的 emotion 字段喂脸，
# 不进 state_lines（不污染她自己的语境）。
EMOTIONS = ('平静', '开心', '期待', '害羞', '伤心', '委屈', '愤怒',
            '无语', '疑惑', '惊讶', '感动', '心虚')
DEFAULT_EMOTION = '平静'

# 关键词兜底：模型漏报/报错标签时按 state 文本猜（顺序即优先级，
# 具体情绪在前，命中即返回）。正常轮次走不到这里。
# 2026-11-13 收紧：删掉"无奈/服了/没话说/意外/没想到"这类她日常
# 口头禅和模糊词——它们高频出现在正常 state 里，漏报轮全被吸到
# 无语/惊讶，形成"无语偏多"的系统性偏置。兜底只留强信号词，
# 拿不准一律归平静（兜底的本分是保守，不是积极猜）。
# 2026-11-20 开心组扩充：分布实测（11-14~11-20，155 条）开心仅
# 2.6%，漏报轮的开心强信号（想笑/被逗/来了兴致）全漏进平静。
# 恢复 11-13 删掉的词并补"开心/挺乐/有点想笑/来了兴致"；
# 开心组仍排末位，不抢其他具体情绪的优先级。
_EMOTION_KEYWORDS = (
    ('委屈', ('委屈', '被误会', '被冤')),
    ('心虚', ('心虚', '被抓包', '被看穿')),
    ('害羞', ('害羞', '脸热')),
    ('感动', ('鼻酸', '心头一暖')),
    ('伤心', ('伤心', '难过', '空落落')),
    ('愤怒', ('火大', '冒火', '气不打一处')),
    ('无语', ('无语',)),
    ('疑惑', ('想不明白', '没搞懂')),
    ('惊讶', ('愣住',)),
    ('期待', ('跃跃欲试', '手痒')),
    ('开心', ('开心', '想笑', '被逗', '挺乐', '有点想笑', '来了兴致',
              '得意的')),
)


def resolve_emotion(state_text, tag=None):
    """表情兜底链：合法标签 → state 文本关键词 → 平静。"""
    if tag in EMOTIONS:
        return tag
    text = str(state_text or '')
    for emo, words in _EMOTION_KEYWORDS:
        for w in words:
            if w in text:
                return emo
    return DEFAULT_EMOTION


# ---------- 通用读写 ----------

def _atomic_write(path, data):
    """先写唯一临时文件并 fsync 再原子替换，异常时强制清理 .tmp。"""
    io_util.atomic_write_json(path, data)


def _load_json(path, default):
    return io_util.load_json_safe(
        path,
        lambda: dict(default),
        expected_type=dict,
        logger=io_util.get_storage_logger(os.path.dirname(os.path.abspath(path)), 'kawakaze.emotion'),
    )


def state_path(data_dir):
    return os.path.join(data_dir, 'state_short.json')


def impression_path(data_dir):
    return os.path.join(data_dir, 'impression.json')


def impression_history_path(data_dir):
    return os.path.join(data_dir, 'impression_history.jsonl')


def _append_impression_history(data_dir, old_val, new_val, old_label, new_label, why=''):
    """长期印象变动只读留痕（纯后台追加 JSONL，绝不展示为好感条；失败静默）。"""
    try:
        path = impression_history_path(data_dir)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        rec = {
            'ts': datetime.now().strftime(_TS_FMT),
            'old_value': round(float(old_val), 4) if old_val is not None else None,
            'value': round(float(new_val), 4),
            'old_label': old_label or '',
            'label': new_label or '',
            'why': str(why or '').strip()[:80],
        }
        with open(path, 'a', encoding='utf-8') as f:
            f.write(json.dumps(rec, ensure_ascii=False) + '\n')
    except Exception:
        pass


def _safe_float(mapping, key, default):
    try:
        v = float((mapping or {}).get(key, default))
        return v if math.isfinite(v) else float(default)
    except (TypeError, ValueError):
        return float(default)


def _is_calm_state(state_text, emotion_tag):
    """判断短期情绪是否处于平静底色（平静态不附加余味回落提示）。"""
    s = str(state_text or '').strip()
    if not s or s == _CALM_STATE:
        return True
    if emotion_tag == DEFAULT_EMOTION and (
        s.startswith('平常，没什么波澜')
        or s.startswith('平常,没什么波澜')
        or s.startswith(_CALM_STATE)
    ):
        return True
    return False


# ---------- state_short ----------

def read_state(data_dir):
    st = _load_json(state_path(data_dir),
                    {'state': _CALM_STATE, 'drift': '', 'ts': '',
                     'emotion': DEFAULT_EMOTION})
    if st.get('emotion') not in EMOTIONS:
        # 旧文件无 emotion 键（或值非法）：按 state 文本关键词归一
        st['emotion'] = resolve_emotion(st.get('state'))
    return st


def write_state(data_dir, state, drift, emotion=None):
    """唯一写入口（情绪更新与独处快照共用），加锁重读合并后原子覆盖（#53）。
    emotion=表情标签（B 线脸用）；None 时按 state 文本关键词兜底。"""
    path = state_path(data_dir)
    with _EMOTION_LOCK:
        try:
            cur = _load_json(path, {})
            if not isinstance(cur, dict):
                cur = {}
        except Exception:
            cur = {}
        cur.update({
            'state': str(state or '').strip()[:80],
            'drift': str(drift or '').strip()[:80],
            'emotion': resolve_emotion(state, emotion),
            'ts': datetime.now().strftime(_TS_FMT),
        })
        _atomic_write(path, cur)


def calm_if_stale(data_dir, conf, now=None):
    """超时归平静（程序兜底，不靠模型自觉）：距上次情绪更新超过
    calm_after_hours 小时（默认 12）无对话 → 直接写平静+清心结。
    返回是否执行了归零。"""
    e = conf.get('emotion', {})
    try:
        hours = float(e.get('calm_after_hours', 12))
    except (TypeError, ValueError):
        hours = 12.0
    if hours <= 0:
        return False
    st = read_state(data_dir)
    t = timemark.parse_ts(st.get('ts'))
    if t is None:
        return False
    now = now or datetime.now()
    if (now - t) < timedelta(hours=hours):
        return False
    write_state(data_dir, _CALM_STATE, '', emotion='平静')
    return True


def state_lines(data_dir, conf=None, now=None):
    """注入主对话/主动生成/独处快照的状态行（纯只读，绝不写盘、绝不注入表情标签）。
    含第三道闸（注明是她的感受不是事实）与 4 阶段平滑回落提示。开关关闭返回空。"""
    if conf is not None and not conf.get('emotion', {}).get('on', True):
        return ''
    st = read_state(data_dir)
    emo_conf = (conf or {}).get('emotion', {})
    fade_after = _safe_float(emo_conf, 'fade_after_hours', 3.0)
    fade_deep = _safe_float(emo_conf, 'fade_deep_hours', 6.0)
    calm_after = _safe_float(emo_conf, 'calm_after_hours', 12.0)

    now_dt = timemark.parse_ts(now) if now is not None else datetime.now()
    if now_dt is None:
        now_dt = datetime.now()
    ts_dt = timemark.parse_ts(st.get('ts'))
    if ts_dt is None:
        age_hours = 0.0
    else:
        delta_s = (now_dt - ts_dt).total_seconds()
        age_hours = (delta_s / 3600.0) if delta_s >= 0 else 0.0

    # Stage 4（优先判定）：超时已回落平静，纯只读省略过期心结
    if calm_after > 0 and age_hours >= calm_after:
        return ('她此刻的状态：%s（这是她当下的感受，不是事实；她没说出口'
                '的担心不算你们聊过的事，只能织进语气）' % _CALM_STATE)

    raw_state = st.get('state') or _CALM_STATE
    emo_tag = st.get('emotion') or DEFAULT_EMOTION
    drift = (st.get('drift') or '').strip()

    # Stage 1：未到回落阈值或回落提示关闭——与原版逐字节一致
    if fade_after <= 0 or age_hours < fade_after:
        lines = ['她此刻的状态：%s（这是她当下的感受，不是事实；她没说出口'
                 '的担心不算你们聊过的事，只能织进语气）' % raw_state]
        if drift and drift != '无':
            lines.append('她心里还挂着：%s（同样不是事实，别当把柄提）' % drift)
        return '\n'.join(lines)

    is_calm = _is_calm_state(st.get('state'), emo_tag)
    is_deep = fade_deep > fade_after and age_hours >= fade_deep

    if is_deep:
        state_suffix = (
            '' if is_calm else
            '；这已经是挺久之前的感受了，情绪基本散得差不多、快回到平常底子，只剩极轻的一点余温'
        )
        drift_suffix = '（隔了挺久，基本快翻篇了，不必刻意抓着不放）'
    else:
        state_suffix = (
            '' if is_calm else
            '；不过这已经是几个小时前的感受了，此刻情绪正慢慢散开，只剩一点淡淡余味，正往平常状态回落'
        )
        drift_suffix = '（也是几小时前挂着的事，劲头淡了些）'

    lines = ['她此刻的状态：%s（这是她当下的感受，不是事实；她没说出口'
             '的担心不算你们聊过的事，只能织进语气%s）' % (raw_state, state_suffix)]
    if drift and drift != '无':
        lines.append('她心里还挂着：%s（同样不是事实，别当把柄提）%s' % (drift, drift_suffix))
    return '\n'.join(lines)


# ---------- impression ----------

_VALID_TRENDS = ('warming', 'steady', 'cooling')
_LEVEL_DELTAS = {
    2: 0.06,
    1: 0.03,
    0: 0.0,
    -1: -0.04,
    -2: -0.08,
}


def tier_of(value):
    """数值 → (档位名, 描述)。使用 round + 1e-9 浮点容差避免 0.4+0.2=0.6000000000000001 边界误降档（#92）。"""
    try:
        v = float(value)
        if not math.isfinite(v):
            v = 0.45
    except (TypeError, ValueError):
        v = 0.45
    v = round(max(0.0, min(1.0, v)), 4)
    for bound, name, desc in _TIERS:
        if v < bound + _TIER_STEP - 1e-9:
            return name, desc
    return _TIERS[-1][1], _TIERS[-1][2]


def read_impression(data_dir):
    imp = _load_json(impression_path(data_dir), {})
    try:
        value = float(imp.get('value', 0.45))
        if not math.isfinite(value):
            value = 0.45
    except (TypeError, ValueError):
        value = 0.45
    value = round(max(0.0, min(1.0, value)), 4)
    label, _ = tier_of(value)

    trend = imp.get('trend', 'steady')
    if trend not in _VALID_TRENDS:
        trend = 'steady'

    try:
        peak_val = float(imp.get('peak_value', value))
        if not math.isfinite(peak_val):
            peak_val = value
    except (TypeError, ValueError):
        peak_val = value
    peak_val = round(max(0.0, min(1.0, peak_val)), 4)

    raw_deltas = imp.get('recent_deltas')
    recent_deltas = []
    if isinstance(raw_deltas, list):
        for item in raw_deltas:
            if isinstance(item, bool):
                continue
            try:
                fv = float(item)
                if math.isfinite(fv):
                    recent_deltas.append(round(fv, 4))
            except (TypeError, ValueError):
                pass
        recent_deltas = recent_deltas[-3:]

    last_decay_date = str(imp.get('last_decay_date') or '').strip()
    return {
        'value': value,
        'label': label,
        'ts': str(imp.get('ts') or ''),
        'trend': trend,
        'peak_value': peak_val,
        'recent_deltas': recent_deltas,
        'last_decay_date': last_decay_date,
    }


def _write_impression_unlocked(data_dir, value, why='', trend=None,
                               peak_value=None, recent_deltas=None,
                               last_decay_date=None):
    existed = os.path.exists(impression_path(data_dir))
    old = read_impression(data_dir) if existed else None
    new_v = round(max(0.0, min(1.0, float(value))), 4)
    label, _ = tier_of(new_v)

    if trend in _VALID_TRENDS:
        final_trend = trend
    else:
        final_trend = old['trend'] if old else 'steady'

    if peak_value is not None:
        final_peak = round(max(0.0, min(1.0, float(peak_value))), 4)
    else:
        final_peak = round(max(old['peak_value'], new_v), 4) if old else new_v

    if recent_deltas is not None:
        final_deltas = [round(float(x), 4) for x in recent_deltas][-3:]
    else:
        final_deltas = list(old['recent_deltas']) if old else []

    if last_decay_date is not None:
        final_decay_date = str(last_decay_date).strip()
    else:
        final_decay_date = old['last_decay_date'] if old else ''

    _atomic_write(impression_path(data_dir), {
        'value': new_v,
        'label': label,
        'ts': datetime.now().strftime(_TS_FMT),
        'trend': final_trend,
        'peak_value': final_peak,
        'recent_deltas': final_deltas,
        'last_decay_date': final_decay_date,
    })
    if (not existed
            or round(float(old['value']), 4) != new_v
            or old['label'] != label):
        _append_impression_history(
            data_dir,
            old['value'] if old else None,
            new_v,
            old['label'] if old else '',
            label,
            why=why,
        )
    return new_v, label


def write_impression(data_dir, value, why=''):
    with _EMOTION_LOCK:
        return _write_impression_unlocked(data_dir, value, why=why)


def impression_lines(data_dir, conf=None):
    """注入用的印象底色行。soul 手术后关系程度由这里供应。"""
    if conf is not None and not conf.get('emotion', {}).get('on', True):
        return ''
    imp = read_impression(data_dir)
    label, desc = tier_of(imp['value'])
    line = ('你们现在的关系底色：%s——%s。（程度照这个走，别突然越过'
            '也别突然生分）' % (label, desc))
    if imp.get('trend') == 'cooling':
        line += '（较前阵子略微降温，冷壳先合上一点、观望为主，别急着贴上去或当无事发生）'
    return line


def apply_impression_level(data_dir, level, why=''):
    """双向 5 档微步演化入口：level 钳制在 [-2, 2]（bool 视为 0）。
    防 cooling 锁死：连续两次正向增量进入 warming 并拉近 peak_value。
    返回 4 元组 (old_label, new_label, new_value, tier_changed)。"""
    with _EMOTION_LOCK:
        old = read_impression(data_dir)
        old_val = old['value']
        old_label = old['label']
        if isinstance(level, bool):
            lv = 0
        else:
            try:
                lv = max(-2, min(2, int(level)))
            except (TypeError, ValueError):
                lv = 0
        delta = _LEVEL_DELTAS[lv]
        if delta == 0.0:
            return old_label, old_label, old_val, False

        new_v = round(max(0.0, min(1.0, old_val + delta)), 4)
        recent_deltas = (list(old.get('recent_deltas') or []) + [round(delta, 4)])[-3:]
        prev_peak = max(old_val, float(old.get('peak_value', old_val)))
        new_peak = max(prev_peak, new_v)

        two_pos = (
            len(recent_deltas) >= 2
            and recent_deltas[-1] > 0
            and recent_deltas[-2] > 0
        )
        if two_pos:
            trend = 'warming'
            new_peak = max(
                new_v,
                round(new_v + min(0.03, max(0.0, prev_peak - new_v) * 0.3), 4),
            )
        elif delta < 0 or (new_peak - new_v >= 0.08 - 1e-9):
            trend = 'cooling'
        else:
            trend = 'steady'

        reason = why or ('distill:%+d' % lv)
        new_v, new_label = _write_impression_unlocked(
            data_dir,
            new_v,
            why=reason,
            trend=trend,
            peak_value=new_peak,
            recent_deltas=recent_deltas,
        )
        return old_label, new_label, new_v, old_label != new_label


def apply_impression_delta(data_dir, direction, steps=1, why=''):
    """蒸馏限幅入口：direction=+1/-1（0 明确保持不变），steps 钳制在 [1, 2]（#92）。
    全程加锁防并发覆盖（#53）。返回 (新值, 新档位)。"""
    with _EMOTION_LOCK:
        imp = read_impression(data_dir)
        try:
            d = int(direction)
        except (TypeError, ValueError):
            d = 0
        if d == 0:
            return imp['value'], imp['label']
        step_sign = 1 if d > 0 else -1
        try:
            clamped_steps = max(1, min(2, int(steps)))
        except (TypeError, ValueError):
            clamped_steps = 1
        newv = round(imp['value'] + _TIER_STEP * step_sign * clamped_steps, 4)
        reason = why or ('distill:%+d' % (step_sign * clamped_steps))
        return _write_impression_unlocked(data_dir, newv, why=reason)


def decay_impression_if_neglected(data_dir, last_user_ts, conf, now=None):
    """长期不理睬缓慢降温（按日防抖，绝不跌破 neglect_floor，附带 peak_value 温和收敛）。
    发生数值衰减时返回 (old_label, new_label, new_value, tier_changed)；否则返回 None。"""
    if conf is not None and not conf.get('emotion', {}).get('on', True):
        return None
    if last_user_ts is None:
        return None
    last_dt = timemark.parse_ts(last_user_ts)
    if last_dt is None:
        return None

    emo_conf = (conf or {}).get('emotion', {})
    grace_days = max(0.0, _safe_float(emo_conf, 'neglect_grace_days', 3.0))
    daily_decay = max(0.0, _safe_float(emo_conf, 'neglect_daily_decay', 0.015))
    max_catchup_days = max(1, int(_safe_float(emo_conf, 'neglect_max_catchup_days', 3)))
    floor = max(0.0, min(1.0, _safe_float(emo_conf, 'neglect_floor', 0.42)))

    now_dt = timemark.parse_ts(now) if now is not None else datetime.now()
    if now_dt is None:
        now_dt = datetime.now()
    today_str = now_dt.strftime('%Y-%m-%d')
    yesterday_str = (now_dt - timedelta(days=1)).strftime('%Y-%m-%d')

    with _EMOTION_LOCK:
        if not os.path.exists(impression_path(data_dir)):
            return None
        old = read_impression(data_dir)
        if old.get('last_decay_date') == today_str:
            return None

        days_since = (now_dt - last_dt).total_seconds() / 86400.0
        cur_val = old['value']
        old_peak = old['peak_value']
        conv_peak = max(cur_val, round(old_peak - 0.01, 4)) if old_peak > cur_val else old_peak

        raw_excess = days_since - grace_days
        excess_days = int(math.floor(raw_excess + 1e-9)) if raw_excess >= 1.0 - 1e-9 else 0
        if old.get('last_decay_date') == yesterday_str:
            days_to_deduct = 1
        else:
            days_to_deduct = min(excess_days, max_catchup_days)

        if excess_days >= 1 and daily_decay > 0 and cur_val > floor + 1e-9:
            new_v = max(floor, round(cur_val - daily_decay * days_to_deduct, 4))
            actual_delta = round(new_v - cur_val, 4)
            recent_deltas = (list(old.get('recent_deltas') or []) + [actual_delta])[-3:]
            new_v, new_label = _write_impression_unlocked(
                data_dir,
                new_v,
                why='neglect_cooling',
                trend='cooling',
                peak_value=max(conv_peak, new_v),
                recent_deltas=recent_deltas,
                last_decay_date=today_str,
            )
            return old['label'], new_label, new_v, old['label'] != new_label

        if abs(conv_peak - old_peak) >= 1e-6:
            new_trend = old['trend']
            recent_deltas = list(old.get('recent_deltas') or [])
            if (new_trend == 'cooling'
                    and (conv_peak - cur_val < 0.08 - 1e-9)
                    and (not recent_deltas or recent_deltas[-1] >= 0)):
                new_trend = 'steady'
            _write_impression_unlocked(
                data_dir,
                cur_val,
                why='',
                trend=new_trend,
                peak_value=conv_peak,
                recent_deltas=recent_deltas,
                last_decay_date=today_str,
            )
        return None


# ---------- 情绪更新子任务（每轮，吃 inner） ----------

UPDATE_PROMPT = '''你在扮演她本人，更新她的短期情绪状态。只输出三行，不要别的。

上一刻的你：{old_state}
你还挂着的：{old_drift}
距他上条消息：{gap}

刚刚发生：
他说：{user}
你说出口的：{spoken}
你没说出口的心里话：{inner}

规则：
- 你不是在给他的话分类，你是在演她：情绪是你自己的，永远从"上一刻的你"连续过渡过来。他这句话只是投进水里的石子，涟漪怎么荡由你的性格、上一刻状态和你们的关系决定，不由他的语气决定。
- 禁止照搬他话里的情绪色彩：他兴冲冲你不一定开心（可以无语、可以懒得接），他道歉你还可能挂着别扭，他讲烂笑话你可能想笑又忍住。
- 他的话戳到你的心事（对照"你还挂着的"）或在意点时，情绪才明显动；日常无感的话就保持或缓慢回落，别凭空起波澜。
- 情绪跟心里走，不跟嘴上走：嘴上说"随便"、心里在意，状态写在意。
- 短期情绪是临时感受，不等于长期信任。单次不愉快只动这里，不许写"对他失望透顶"这种总结语。
- 你的心里话是"你的想法"，不是"发生过的事"：只许提炼感受，禁止把猜测写成确认事实。
- 输出带模糊缘由，猜测永远带"好像/有点/还在想"这类词，不带确认语气。例："有点忐忑，好像刚才说错话了"。
- 轻微情绪当场消（写成平静）；沉重深刻的别扭、难过写成"仍有些…"，留着慢慢消。
- 他前后说法矛盾时，可以写"对他的想法感到困惑"。
- 无明显波动就写"平静"或"平常，没什么波澜"这类中性状态，不要默认写成"涣散/懒散/发空"。
- 心结行：此刻还在挂心的一件事，一句话；没有就写"无"。可以是关于他的，也可以是你自己的事。旧心结要对照他这句话和他最近的进展判断：已经有着落（吃了/做了/说开了/改主意了）就写"无"，别把已经过去的事继续挂着。
- 表情行：从【平静/开心/期待/害羞/伤心/委屈/愤怒/无语/疑惑/惊讶/感动/心虚】选一个词，标你此刻的主导情绪。判定把说出口的话和心里话都看，心里话权重高：嘴上平淡、心里有波动时按心里话标；但你说出口的话明显热（笑出声、来了兴致、话明显变多）而心里收着时，就按说出口的标。平静只给真没波澜的时候：被逗笑、被戳中笑点、接住了他的分享、自己来了兴致，就大方标开心，别往平静里缩。无语只给真被堵住、被鸡毛蒜皮来回磨的场合，别把无语当收纳处。又气又好笑、几种情绪并存时，掂量一下哪边占上风，标占上风的那一个——笑意占上风就标开心。真拿不准才写"平静"。

输出（严格三行）：
状态：……
心结：……
表情：……'''


def _parse_state_reply(raw):
    """宽容解析三行输出；拿不到有效状态行返回 None（调用方保旧值）。
    表情行缺省/不在枚举内 → 返回 None，由 write_state 走关键词兜底。"""
    text = (raw or '').strip()
    state, drift, tag = None, '', None
    for line in text.splitlines():
        line = line.strip()
        if line.startswith(('状态：', '状态:')):
            state = line[3:].strip()[:80]
        elif line.startswith(('心结：', '心结:')):
            drift = line[3:].strip()[:80]
        elif line.startswith(('表情：', '表情:')):
            tag = line[3:].strip()[:12]
    if tag not in EMOTIONS:
        tag = None
    return state, drift, tag


def update_after_turn(client, data_dir, conf, user_text, spoken, inner,
                      last_user_ts=None, now=None, conn=None, msg_id=None):
    """每轮 spoken 完成后调用（回复先上屏情绪后补）。
    失败/解析不出 → 保留旧值（隔离兜底），永不抛出。

    conn/msg_id（2026-11-20）：判定成功时把表情标签写进
    messages.emotion（按消息 id UPDATE，供分布统计）。更新失败静默——
    标签缺失本来就可容忍，不影响 state_short 主路径。"""
    if not conf.get('emotion', {}).get('on', True):
        return None
    if not hasattr(client, '_post'):
        return None                     # stub：跳过
    old = read_state(data_dir)
    now = now or datetime.now()
    if last_user_ts:
        gap = timemark.relative_tag(last_user_ts.strftime(_TS_FMT), now) or '刚说的'
    else:
        gap = '刚说的'
    prompt = UPDATE_PROMPT.format(
        old_state=old.get('state') or _CALM_STATE,
        old_drift=old.get('drift') or '无',
        gap=gap,
        user=(user_text or '')[:300],
        spoken=(spoken or '')[:300] or '（她没说话）',
        inner=(inner or '（没有）')[:200],
    )
    try:
        from . import evolve as evolve_mod
        ev_lite = evolve_mod.render_block(data_dir, conf, tier='lite')
        if ev_lite:
            prompt = prompt + '\n\n关系背景参考：\n' + ev_lite
    except Exception:
        pass
    try:
        raw = client._post({
            'messages': [{'role': 'user', 'content': prompt}],
            'temperature': 0.3,
            'thinking': {'type': 'disabled'},
        }, client.chat_model)
    except Exception:
        return None                     # 调用失败：保旧值
    state, drift, tag = _parse_state_reply(raw)
    if not state:
        return None                     # 格式异常：保旧值
    resolved_tag = resolve_emotion(state, tag)
    write_state(data_dir, state, drift if drift and drift != '无' else '',
                emotion=resolved_tag)
    # 增量落库：这轮她的消息行记下表情标签（noreply/refuse 轮
    # msg_id=None 不写——那轮她没说话，写了就是错位数据）
    if conn is not None and msg_id is not None:
        try:
            conn.execute(
                'UPDATE messages SET emotion=? WHERE id=?',
                (resolved_tag, msg_id))
            conn.commit()
        except Exception:
            pass
    return state


# ---------- 校准蒸馏（上线一次） ----------

CALIBRATE_PROMPT = '''你在为"她对用户的长期印象"定起点档位。

<关于他的画像>
{profile}
</关于他的画像>

<过往记忆（含她的感受标注）>
{memories}
</过往记忆>

<她主动找过他的记录>
{proactive}
</她主动找过他的记录>

档位（数值区间 0~1）：
0~0.2 退避：生分，话到嘴边又收回去
0.2~0.4 客气：有分寸的熟
0.4~0.6 熟稔：放下大半防备，会主动损他
0.6~0.8 在意：他的事会挂心，分开后会想
0.8~1.0 偏爱：认定的人

依据相处密度、深浅话题、他是否信任她来评。保守取值：拿不准往低半档取。
只输出一个 0~1 的小数。'''


def _parse_calibrate_value(raw):
    """结构化/行首锚定提取校准分数 [0.0, 1.0]，避免全文盲抓列表编号 '1.'（#92）。"""
    text = str(raw or '').strip()
    if not text:
        return None
    obj = io_util.extract_json_obj(text)
    if isinstance(obj, dict):
        for k in ('value', 'score', 'impression'):
            if k in obj:
                try:
                    v = float(obj[k])
                    if math.isfinite(v) and 0.0 <= v <= 1.0:
                        return v
                except (TypeError, ValueError):
                    pass
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    for ln in reversed(lines):
        m = _CALIBRATE_LINE_RE.match(ln)
        if m:
            try:
                v = float(m.group(1))
                if 0.0 <= v <= 1.0:
                    return v
            except ValueError:
                pass
    decs = _CALIBRATE_DEC_RE.findall(text)
    if decs:
        try:
            v = float(decs[-1])
            if 0.0 <= v <= 1.0:
                return v
        except ValueError:
            pass
    return None


def calibrate_impression(conn, client, data_dir):
    """首次上线（impression.json 不存在）对现有库跑一次定起点。
    返回 (value, label) 或 None（失败/无记忆）。"""
    if os.path.exists(impression_path(data_dir)):
        return None                     # 已有：不重复校准
    profiles = conn.execute(
        "SELECT key, value FROM profile_facts").fetchall()
    epis = conn.execute(
        "SELECT content FROM episodic_memories "
        "WHERE superseded_by IS NULL ORDER BY ts DESC LIMIT 25").fetchall()
    if not profiles and not epis:
        write_impression(data_dir, 0.45, why='calibrate:empty')   # 空库：默认熟稔起步
        return 0.45, '熟稔'
    if not hasattr(client, '_post'):
        write_impression(data_dir, 0.45, why='calibrate:stub')
        return 0.45, '熟稔'
    prompt = CALIBRATE_PROMPT.format(
        profile='\n'.join('%s: %s' % (p['key'], p['value']) for p in profiles)
        or '（暂无）',
        memories='\n'.join(e['content'][:60] for e in epis) or '（暂无）',
        proactive=_recent_proactive(conn),
    )
    try:
        raw = client._post({
            'messages': [{'role': 'user', 'content': prompt}],
            'temperature': 0.1,
            'thinking': {'type': 'disabled'},
        }, client.chat_model)
        val = _parse_calibrate_value(raw)
        if val is None:
            write_impression(data_dir, 0.45, why='calibrate:fallback')
            return 0.45, '熟稔'
        value = max(0.0, min(1.0, val))
        value, label = write_impression(data_dir, value, why='calibrate')
        return value, label
    except Exception:
        write_impression(data_dir, 0.45, why='calibrate:error')   # 失败兜底：默认档
        return 0.45, '熟稔'


def _recent_proactive(conn):
    """校准用：她最近主动找过他的记录（表不存在/查询失败当没有）。"""
    try:
        rows = conn.execute(
            "SELECT content FROM proactive_log "
            "WHERE kind NOT LIKE 'skip:%' ORDER BY id DESC LIMIT 8"
        ).fetchall()
        return '\n'.join(r['content'][:40] for r in rows) or '（还没主动找过）'
    except Exception:
        return '（还没主动找过）'


# ---------- 独处快照的随机窗口 ----------

def sol_window(conf):
    """A 离线型随机窗口（小时）：window_min~window_max（默认 2.5~3.0）。
    锚点=他最后一条消息；他每开口即重抽。"""
    s = conf.get('solitary', {})
    try:
        lo = float(s.get('window_min', 2.5))
        hi = float(s.get('window_max', 3.0))
    except (TypeError, ValueError):
        lo, hi = 2.5, 3.0
    if hi < lo:
        lo, hi = hi, lo
    return random.uniform(max(lo, 0.1), max(hi, lo + 0.1))


def sol_window_b(conf):
    """B 挂机型随机窗口（小时）：b_window_min~b_window_max（默认 3.0~3.5）。
    锚点=江风启动时刻；不受聊天影响（2026-11-04 双触发器版）。"""
    s = conf.get('solitary', {})
    try:
        lo = float(s.get('b_window_min', 3.0))
        hi = float(s.get('b_window_max', 3.5))
    except (TypeError, ValueError):
        lo, hi = 3.0, 3.5
    if hi < lo:
        lo, hi = hi, lo
    return random.uniform(max(lo, 0.1), max(hi, lo + 0.1))
