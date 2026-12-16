"""独处快照（2026-11-03 方案模块 D；2026-11-04 双触发器版）。

她的独立思绪：不是在等回复，是回归独处状态。

触发（2026-11-04 用户拍板 A/B 双触发器，A 优先单向让路）：
- A 离线型：距他最后一条消息 >= 随机 2.5~3.0h（每次触发重抽）；
  他每开口即重抽（聊天把他拉回来，A 随之后移）
- B 挂机型：距江风启动 >= 随机 3.0~3.5h，不受聊天影响——
  聊天密集日 A 一直被推走，由 B 补位（聊着聊着她也放空）
- 优先级：A 到点即赢，B 当次作废并重抽为 A 触发点+3.0~3.5h；
  B 触发不动 A，但 A 的到点叠加全局频控：距上次快照（任意型）
  >= 2.5h 才发，不足则继续等（防 B 触发后 A 半小时内连发）
- 重启后：B 锚点重置为新启动时刻，静默标记清零（state 在内存）；
  A 锚点=最后消息（持久事实），last_snap 从快照文件读回
- 不受 stfu 拦（stfu 只挡“找人”，独处是自处；stfu 状态反而是素材）
- 全屏/打瓦照常生成：纯后台落盘，零 UI、零通知

过河规则（“过河不带行李”）：
- thought 留在 solitary_snapshots.json，不进蒸馏、不进记忆库
  （独处脑补不算双方发生过的事——隔离规则 4）
- 能过河的只有 mood（写 state_short.state）与 drift（写心结行），
  经由 emotion.write_state() 唯一写入口，回归后前几轮织进语气

硬隔离：快照内容从不进任何 LLM 输入（除 mood/drift 过河）。

素材轮盘（2026-11-04 多样化版，不分 A/B，权重可配）：
- 心内 30%（想他/心结，A/B 用各自 away 语境）
- 杂想 40%（时段+自己的小日子，纯内心零成本）
- 网搜 30%（先上网看一眼再放空；话题种子：她兴趣 40/
  他画像 30/日常 10/聊过 10/随机 10；搜索失败静默降级杂想；
  搜过的东西记进 interests.json 小兴趣，久不提自动淡化）
- 防复读：prev 只带上次的 mood/drift，不再喂上次 thought 原文
- 2026-11-12 心结去复读：drift 写盘前程序层护栏——与最近 3 条快照的
  drift 归一化相似度 >= 0.6 判定撞车，本次不挂心结（thought/mood 照常）；
  心结范围放宽：可以是关于他的，也可以是她自己的事
"""
import difflib
import html as _html
import json
import os
import random
import re as _re
import urllib.parse
import urllib.request
from datetime import datetime, timedelta

from . import (
    daily_arc as daily_arc_mod, db as db_mod, douyin_cli as douyin_cli_mod,
    embed as embed_mod, emotion, evolve as evolve_mod,
    interests as interests_mod, io_util, space as space_mod, timemark,
    weather as weather_mod,
)

_TS_FMT = '%Y-%m-%d %H:%M:%S'

# ---------- 心结去复读护栏（2026-11-13）----------
_DRIFT_STRIP = '，。、；：！？…—-~·"\'（）《》()[]【】 '
_DRIFT_TAILS = '啊呢吧吗哦哇嘛呀哈嘿咯哟啦喽'


def _norm_drift(s):
    """归一化：去标点/空白/句尾语气词，只留语义骨架。"""
    s = str(s or '')
    for ch in _DRIFT_STRIP:
        s = s.replace(ch, '')
    for ch in _DRIFT_TAILS:
        s = s.replace(ch, '')
    return s.strip()


def drift_repeated(snaps, new_drift, window=3, threshold=0.6):
    """新心结是否与最近 window 条快照撞车（程序硬护栏，不靠模型自觉）。"""
    nd = _norm_drift(new_drift)
    if not nd:
        return False
    for s in snaps[-window:]:
        old = _norm_drift(s.get('drift'))
        if old and difflib.SequenceMatcher(None, nd, old).ratio() >= threshold:
            return True
    return False

_SNAP_OPEN_HEART_A = '''他在很久没出现了（{away}）。她不等回复，回到独处状态，
自己在心里过事情。不是对他说话，不面向任何人。'''

_SNAP_OPEN_HEART_B = '''今天他多半就挂在不远处，两人偶有闲聊（最近一次是{away}）。
这会儿闲下来，她回到独处状态，自己在心里过事情。不是对他说话，
不面向任何人。'''

_SNAP_OPEN_DAYDREAM = '''{period}，她一个人待着，没什么要忙的。脑子里飘过些
杂七杂八的小事——想到什么是什么：天气、吃过的东西、路过的店、
忽然冒出来的小念头。不是对他说话，不面向任何人。'''

_SNAP_OPEN_WEB = '''她刚才随手翻了一下（{topic}），看到这些东西：
{web_results}

她没就着东西刨根问底，就是自己在心里把它过了过——有点想法、
嫌弃、或者根本没走心。不是对他说话，不面向任何人。'''

_SNAP_OPEN_NIGHT_HEART = '''{period}，夜深了，她一个人没睡。心静下来，
偶尔就会想起他——不是要有事说，就是想到了。不是对他说话，不面向任何人。'''

_SNAP_OPEN_SPACE = '''{period}，她此刻在「{room_name}」，正和「{object_name}」待在一块（{current_action}）。
{origin_note}不是对他说话，不面向任何人，只是顺着眼前这点小事自己待一会儿。'''

_SNAP_BODY = '''
你们的关系底色：{impression}
她此刻的状态：{mood}
{prev_note}
{stfu_note}

写她此刻的一段独处思绪，规则：
- 是发呆、自己的小烦恼、忽然想起什么、当下的心境——不是留言
- 只能基于上面给的真实记忆发酵情绪，禁止虚构新事件、禁止脑补
  没发生过的新对话
- 贴合关系底色：生分别扭时偏安静退缩；在意时有淡淡的挂念，但
  不会一直等候，也不会自怜
- 她“梦”的表达习惯照旧（冷萌、省字、不煽情）
- 30~80 字，一小段
- 另给 mood（思绪过后留下的情绪，一行短词）和 drift（心里挂着
  的一件事，一句话；没有给“无”）。drift 不一定跟他有关，可以是
  关于他的，也可以是你自己的事——想做的、念着的、没着落的小牵挂
  都行，从你此刻真实的思绪里取
- 另给 interest（这次思绪里你留意到、想再看一眼的**具体**一个小东西：
  一首歌、一款游戏、一种吃的、一个地方这样，≤12 字；没留意到就给空串）

只输出 JSON：{{"thought":"…","mood":"…","drift":"…","interest":"…"}}'''

SNAP_PROMPT = _SNAP_OPEN_HEART_A + _SNAP_BODY    # 心内型·离线版（保留原名）
SNAP_PROMPT_B = _SNAP_OPEN_HEART_B + _SNAP_BODY  # 心内型·挂机版

# ---------- 素材轮盘与话题种子（2026-11-04 多样化版）----------

# 日常生活类话题池（可手改）
_DAILY_TOPICS = [
    '最近的天气和这个季节该吃的', '好喝的奶茶或咖啡新品',
    '周末可以去的地方', '最近流行的一种小吃', '适合深夜的宵夜',
    '一个人住的小确幸生活方式', '最近出的休闲小游戏',
    '新出的剧或番', '最近的大热梗', '一种好养的小绿植',
]

# 随机杂题池（完全随机内容）
_RAND_TOPICS = [
    '最近的科技新品', '一个冷知识', '最近的城市新闻',
    '有趣的自然现象', '一部经典老片', '最近的体育赛事',
    '一首好听的歌', '某个历史小故事',
]

_DAYDREAM_PERIODS = [
    ('凌晨', (0, 5)), ('清晨', (5, 8)), ('上午', (8, 11)),
    ('午后', (11, 17)), ('傍晚', (17, 20)), ('晚上', (20, 23)),
    ('深夜', (23, 24)),
]


def _daydream_period(now):
    for name, (a, b) in _DAYDREAM_PERIODS:
        if a <= now.hour < b:
            return name
    return '晚上'


def _roll_material(conf, night=False, afternoon=False):
    """素材轮盘：白天心内 30 / 杂想 40 / 网搜 30；深夜 10 / 20 / 70；
    午后 20 / 30 / 50（config 权重可改）。深夜她主要在刷网。"""
    s = conf.get('solitary', {})
    if night:
        try:
            h = max(0, int(s.get('night_heart_weight', 10)))
            d = max(0, int(s.get('night_daydream_weight', 20)))
            w = max(0, int(s.get('night_web_weight', 70)))
        except (TypeError, ValueError):
            h, d, w = 10, 20, 70
    elif afternoon:
        try:
            h = max(0, int(s.get('afternoon_heart_weight', 20)))
            d = max(0, int(s.get('afternoon_daydream_weight', 30)))
            w = max(0, int(s.get('afternoon_web_weight', 50)))
        except (TypeError, ValueError):
            h, d, w = 20, 30, 50
    else:
        try:
            h = max(0, int(s.get('heart_weight', 30)))
            d = max(0, int(s.get('daydream_weight', 40)))
            w = max(0, int(s.get('web_weight', 30)))
        except (TypeError, ValueError):
            h, d, w = 30, 40, 30
    total = h + d + w or 1
    r = random.uniform(0, total)
    if r < h:
        return 'heart'
    if r < h + d:
        return 'daydream'
    return 'web'


def _deep_night_range(conf):
    """深夜时段 (start, end) 小时。支持跨天（如 22-6）。"""
    s = conf.get('solitary', {})
    try:
        st = int(s.get('deep_night_start', 1))
        en = int(s.get('deep_night_end', 6))
    except (TypeError, ValueError):
        st, en = 1, 6
    return st, en


def _in_deep_night(conf, now):
    st, en = _deep_night_range(conf)
    h = now.hour
    if st <= en:
        return st <= h < en
    return h >= st or h < en


def _night_interval(conf):
    try:
        return max(1, int(conf.get('solitary', {}).get(
            'deep_night_interval', 30)))
    except (TypeError, ValueError):
        return 30


def _afternoon_range(conf):
    """午后时段 (start, end) 小时，支持小数（14.5 = 14:30）。"""
    s = conf.get('solitary', {})
    try:
        st = float(s.get('afternoon_start', 13))
        en = float(s.get('afternoon_end', 14.5))
    except (TypeError, ValueError):
        st, en = 13, 14.5
    return st, en


def _in_afternoon(conf, now):
    st, en = _afternoon_range(conf)
    hf = now.hour + now.minute / 60.0
    if st <= en:
        return st <= hf < en
    return hf >= st or hf < en        # 支持跨天写法（如 13-2）


def _afternoon_interval(conf):
    try:
        return max(1, int(conf.get('solitary', {}).get(
            'afternoon_interval', 30)))
    except (TypeError, ValueError):
        return 30


def _profile_topic(conn):
    """他的画像里抽一条能当话题的（称呼/关系类跳过）。"""
    try:
        rows = conn.execute(
            "SELECT key, value FROM profile_facts").fetchall()
        skip = ('称呼', '昵称', '关系', '姓名', '称呼偏好')
        for row in rows:
            k, v = row['key'], row['value']
            if v and k not in skip:
                return str(v)[:40]
    except Exception:
        pass
    return None


def _chatted_topic(conn):
    """聊过的内容里随机抽一句当话题种子。"""
    try:
        row = conn.execute(
            "SELECT content FROM messages WHERE role='user' AND "
            "length(content) > 4 ORDER BY RANDOM() LIMIT 1").fetchone()
        return row['content'][:30] if row else None
    except Exception:
        return None


def _topic_seed(conn, data_dir, conf):
    """网搜话题种子来源权重：她兴趣 40 / 他画像 30 / 日常 10 /
    聊过 10 / 随机 10（来源池空时降级到日常池）。返回 (topic, source)。"""
    s = conf.get('solitary', {})
    try:
        her = max(0, int(s.get('seed_her', 40)))
        his = max(0, int(s.get('seed_user', 30)))
        daily = max(0, int(s.get('seed_daily', 10)))
        chat = max(0, int(s.get('seed_chat', 10)))
        rnd = max(0, int(s.get('seed_rand', 10)))
    except (TypeError, ValueError):
        her, his, daily, chat, rnd = 40, 30, 10, 10, 10
    total = her + his + daily + chat + rnd or 1
    r = random.uniform(0, total)
    if r < her:
        try:
            t = interests_mod.pick_weighted(data_dir, conf)
            if t:
                return t, 'her'
        except Exception:
            pass
    elif r < her + his:
        t = _profile_topic(conn)
        if t:
            return t, 'his'
    elif r < her + his + daily:
        return random.choice(_DAILY_TOPICS), 'daily'
    elif r < her + his + daily + chat:
        t = _chatted_topic(conn)
        if t:
            return t, 'chat'
    else:
        return random.choice(_RAND_TOPICS), 'rand'
    return random.choice(_DAILY_TOPICS), 'daily'   # 空池兜底


def _snap_path(data_dir):
    return os.path.join(data_dir, 'solitary_snapshots.json')


def _read_snaps(data_dir):
    return io_util.load_json_safe(
        _snap_path(data_dir),
        list,
        expected_type=list,
        logger=io_util.get_storage_logger(data_dir, 'kawakaze.solitary'),
    )


def _append_snap(data_dir, snap):
    arr = _read_snaps(data_dir)
    arr.append(snap)
    io_util.atomic_write_json(_snap_path(data_dir), arr[-200:])  # 上限 200 条


_MIN_SNAP_GAP = timedelta(hours=2.5)   # 全局频控：任何两次快照最小间隔


def should_fire(conn, conf, state, data_dir=None, now=None):
    """独处快照触发判定（心跳每分钟调）。
    state: {'a_next': dt|None, 'b_next': dt|None, 'boot': dt,
            'last_snap': dt|None, 'night_next': dt|None,
            'afternoon_next': dt|None}.
    返回 'a'/'b'/'night'/'afternoon'（该触发的类型）或 None；触发时
    推进对应 next。
    A 触发同时把 B 静默重抽（A 优先，B 只让路一次）；
    B 触发不动 A，A 靠全局频控（距上次快照>=2.5h）防连发。
    深夜（deep_night_start~end，默认 1-6 点）走独立 30min 节奏，豁免
    全局频控；A/B 深夜静默，6 点后由 last_snap 频控自然衔接不连发。
    午后（afternoon_start~end，默认 13-14:30）同理：独立节奏豁免
    频控，A/B 午后静默，出时段重起算。"""
    if not conf.get('solitary', {}).get('on', True):
        return None
    now = now or datetime.now()
    # 深夜自由网逛：独立节奏（豁免 2.5h 频控），A/B 静默
    if _in_deep_night(conf, now):
        nxt = state.get('night_next')
        if nxt is None:
            state['night_next'] = now + timedelta(
                minutes=_night_interval(conf))
            return 'night'              # 进深夜即来第一发
        if now >= nxt:
            state['night_next'] = now + timedelta(
                minutes=_night_interval(conf))
            return 'night'
        return None
    # 非深夜：A/B 正常；若刚出深夜（night_next 残留），A/B 重新
    # 起算——B 的旧窗口可能紧贴深夜快照，不能立即发（6 点衔接）
    if state.get('night_next') is not None:
        state['night_next'] = None
        state['a_next'] = now + timedelta(
            hours=emotion.sol_window(conf))
        state['b_next'] = now + timedelta(
            hours=emotion.sol_window_b(conf))
        return None
    # 午后自由放空（2026-11-08）：13:00-14:30 独立 30min 节奏，豁免
    # 2.5h 全局频控；A/B 午后静默，出时段重起算（同深夜衔接逻辑）
    if _in_afternoon(conf, now):
        nxt = state.get('afternoon_next')
        if nxt is None:
            state['afternoon_next'] = now + timedelta(
                minutes=_afternoon_interval(conf))
            return 'afternoon'           # 进午后即来第一发
        if now >= nxt:
            state['afternoon_next'] = now + timedelta(
                minutes=_afternoon_interval(conf))
            return 'afternoon'
        return None
    if state.get('afternoon_next') is not None:
        state['afternoon_next'] = None
        state['a_next'] = now + timedelta(
            hours=emotion.sol_window(conf))
        state['b_next'] = now + timedelta(
            hours=emotion.sol_window_b(conf))
        return None
    # 首次初始化：各用各的锚点（A=最后消息，B=启动时刻）
    if state.get('a_next') is None:
        last_user = last_user_ts(conn)
        if last_user is not None:
            state['a_next'] = last_user + timedelta(
                hours=emotion.sol_window(conf))
    if state.get('b_next') is None:
        boot = state.get('boot') or now
        state['b_next'] = boot + timedelta(hours=emotion.sol_window_b(conf))
    if state.get('last_snap') is None and data_dir:
        snaps = _read_snaps(data_dir)
        if snaps and snaps[-1].get('ts'):
            try:
                state['last_snap'] = datetime.strptime(
                    snaps[-1]['ts'], _TS_FMT)
            except ValueError:
                pass
    # A 到点：距最后消息窗口到 + 距上次快照 >= 2.5h（不足则继续等）
    a = state.get('a_next')
    if a is not None and now >= a:
        ls = state.get('last_snap')
        if ls is None or now - ls >= _MIN_SNAP_GAP:
            state['a_next'] = now + timedelta(
                hours=emotion.sol_window(conf))
            # A 赢：B 当次作废，重抽为 A 触发点 + B 窗口（静默一次）
            state['b_next'] = now + timedelta(
                hours=emotion.sol_window_b(conf))
            return 'a'
    # B 到点：不看离线时长（聊天密集日由它补位）
    b = state.get('b_next')
    if b is not None and now >= b:
        state['b_next'] = now + timedelta(
            hours=emotion.sol_window_b(conf))
        return 'b'
    return None


def on_user_message(state, conf, last_user=None):
    """他回话了：本轮 A 型独处结束，重抽 A 窗口；B 不动（不受聊天影响）。
    （mood/drift 已在 state_short 里，回归后前几轮自然注入）"""
    last_user = last_user or datetime.now()
    state['a_next'] = last_user + timedelta(hours=emotion.sol_window(conf))


def last_user_ts(conn):
    try:
        row = conn.execute(
            "SELECT ts FROM messages WHERE role='user' "
            "ORDER BY id DESC LIMIT 1").fetchone()
    except Exception:
        return None
    if not row or not row['ts']:
        return None
    return timemark.parse_ts(row['ts'])


def build_stfu_note(conn, now=None):
    """检测是否处于被冷落状态，并按未回时长生成轻度傲娇小嘀咕（不造假数值条、不内耗）。

    修复原 Bug：不仅查 proactive_log.replied=0，还校验 messages 中用户最新消息时间——
    只要用户在主动消息发出后已开口（哪怕换了话题），立即解除被冷落判定。
    """
    if conn is None:
        return ''
    now = now or datetime.now()
    try:
        prow = conn.execute(
            "SELECT ts, replied FROM proactive_log "
            "WHERE kind NOT LIKE 'skip:%' ORDER BY id DESC LIMIT 1"
        ).fetchone()
    except Exception:
        return ''
    if not prow or prow['replied']:
        return ''
    pro_ts = timemark.parse_ts(prow['ts'])
    if pro_ts is None:
        return ''
    # 关键修复：用户在主动消息之后发过任何新消息即解除被冷落
    last_u = last_user_ts(conn)
    if last_u is not None and last_u >= pro_ts:
        return ''
    wait_hours = max(0.0, (now - pro_ts).total_seconds() / 3600.0)
    if wait_hours < 1.0:
        return ''
    if wait_hours < 3.0:
        return (
            '（你大概 %.1f 小时前主动找过他，他还没回——心里略微有点小嘀咕'
            '“又忙忘了还是装没看见”，但嘴上懒得催，顺手干自己的事。）' % wait_hours
        )
    if wait_hours < 8.0:
        return (
            '（你主动发消息已经过去 %d 个多小时他还没回——微微有点被晾着的小别扭，'
            '不过也不至于生气内耗，干脆收起念头自己玩。）' % int(wait_hours)
        )
    gap = timemark.relative_tag(prow['ts'], now) or '挺久'
    return (
        '（你之前主动找过他，已经过去 %s 还没被回——这件事在心里基本翻篇了，'
        '淡淡记住但不纠结，过好自己的日子。）' % gap
    )


def find_past_outing_memories(conn, place, limit=2):
    """按目的地关键词检索 1~2 条历史 source='outing' 外出记忆，让见闻具有连续剧感。"""
    if conn is None or not place:
        return []
    p = str(place).strip()
    if not p:
        return []
    kws = [p]
    for token in ('河边', '钓鱼', '咖啡', '商业街', '杂货铺', '公园', '菜市场', '书店', '超市', '江边', '湖边'):
        if token in p and token not in kws:
            kws.append(token)
    if len(kws) == 1 and len(p) >= 4:
        kws.extend([p[:2], p[-2:]])
    where = ' OR '.join('content LIKE ?' for _ in kws)
    params = ['%' + k + '%' for k in kws] + [max(1, int(limit))]
    try:
        rows = conn.execute(
            "SELECT ts, content FROM episodic_memories "
            "WHERE superseded_by IS NULL AND source = 'outing' AND (%s) "
            "ORDER BY ts DESC LIMIT ?" % where,
            params,
        ).fetchall()
        return [(str(r['ts'] or ''), str(r['content'] or '')) for r in rows if r['content']]
    except Exception:
        return []


def run(conn, client, conf, persona_text, data_dir, kind='a',
        state=None, material=None, now=None):
    """生成一条独处快照并落盘+回灌 mood/drift；state 传入时成功后
    更新 last_snap（全局频控基准）。kind 区分离线/挂机语境（仅
    心内型用）；material 固定素材型（测试用），None 则轮盘随机
    （心内 30/杂想 40/网搜 30）。失败跳过不写（兜底）。
    返回 snap dict 或 None。"""
    if not hasattr(client, '_post'):
        return None                     # stub：跳过
    now = now or datetime.now()
    # 小兴趣时间衰减（与快照同节奏即可，纯后台）
    try:
        interests_mod.sweep(data_dir, conf, now)
    except Exception:
        pass
    # v3 日常维护（2026-11-13）：沉睡复活抽签 + 每日兴趣深化
    # （各带独立每日时间戳，见 interests_meta.json）
    try:
        interests_mod.maybe_revive(data_dir, conf, now=now)
    except Exception:
        pass
    try:
        interests_mod.maybe_deepen(client, data_dir, conf,
                                   persona_text=persona_text, now=now)
    except Exception:
        pass
    last_user = last_user_ts(conn)
    if last_user is None:
        return None
    away = timemark.relative_tag(last_user.strftime(_TS_FMT), now) or '有一阵子'
    snaps = _read_snaps(data_dir)
    prev = snaps[-1] if snaps else None
    prev_note = ''
    if prev:
        # 防复读（2026-11-12 调整）：不再回喂上次 drift 原文（那是复读的锚），
        # 只带情绪余味，并提示这次可以想完全别的事——包括她自己的事
        pm = (prev.get('mood') or '').strip()
        if pm:
            prev_note = ('她上次独处后：%s（这次想点不一样的，不一定跟他'
                         '有关，她自己生活里的事也行）' % pm)
    stfu_note = build_stfu_note(conn, now=now)
    st = emotion.read_state(data_dir)
    # 放空仅先只读预取 1 条 pending_thoughts，待 LLM 成功落盘后再消费移除（失败不白烧，#90）
    consumed_thought = None
    if data_dir and space_mod.is_enabled(conf):
        try:
            ths = space_mod.list_pending_thoughts(data_dir, conf=conf, now=now)
            consumed_thought = ths[0] if ths else None
        except Exception:
            consumed_thought = None
    # 虚拟空间合并驱动（2026-11-29）：彻底取代旧版抽象抽签，由空间物体 trigger_mode 决定
    space_ctx = None
    if material is None and space_mod.drive_solitary(conf):
        try:
            space_ctx = space_mod.pick_deep_target(
                data_dir, conf, kind=kind, now=now)
        except Exception:
            space_ctx = None

    if space_ctx:
        tmode = space_ctx.get('trigger_mode', 'daydream_or_associate')
        if tmode == 'web_surfing':
            mat = 'web'
        elif tmode == 'daydream_or_associate':
            mat = 'heart' if (kind == 'night' or random.random() < 0.35) else 'daydream'
        else:
            mat = 'space'
    else:
        mat = material or _roll_material(
            conf, night=(kind == 'night'), afternoon=(kind == 'afternoon'))
    opening = None
    if mat == 'web':
        seed, _src = _topic_seed(conn, data_dir, conf)
        results = ''
        if douyin_cli_mod.is_enabled(conf):
            try:
                ratio = max(0.0, min(100.0, float(
                    (conf.get('douyin') or {}).get('solitary_douyin_ratio', 25))))
            except (TypeError, ValueError):
                ratio = 25.0
            if ratio > 0 and random.uniform(0, 100) < ratio:
                try:
                    dy_res = douyin_cli_mod.search_videos(seed, conf=conf, count=3)
                    vids = dy_res.get('videos') if isinstance(dy_res, dict) else []
                    if vids:
                        results = '\n'.join(
                            '- [抖音] %s%s' % (
                                v['title'],
                                ('（作者：%s）' % v['author']) if v.get('author') else '',
                            )
                            for v in vids
                        ).strip()
                except Exception:
                    results = ''
        if not results and hasattr(client, 'search'):
            try:
                results = (client.search(seed) or '').strip()
            except Exception:
                results = ''
        if results:
            opening = _SNAP_OPEN_WEB.format(
                topic=seed, web_results=results[:600])
            if space_ctx:
                opening = ('她此刻在「%s」的「%s」前。\n' % (
                    space_ctx.get('room_name', '房间'),
                    space_ctx.get('object_name', '电脑桌'))) + opening
            try:   # 见闻库存搜索结果；兴趣不再拿种子记账（2026-11-12
                # 修正：种子是占位词/画像长句，由快照的 interest
                # 字段提炼真实兴趣）
                interests_mod.add_sight(data_dir, seed,
                                        results[:300], now=now)
            except Exception:
                pass
            # 种子是她自己的兴趣且已有内容 → 顺手深化一层
            # （2026-11-13 v3：网搜轮次不记新兴趣，只在命中
            # 已有 her 兴趣时让她把搜到的东西想成自己的）
            if _src == 'her':
                try:
                    interests_mod.deepen_on_hit(
                        client, data_dir, conf, seed, results,
                        persona_text=persona_text, now=now)
                except Exception:
                    pass
        if opening is None:
            mat = 'daydream'            # 无搜索能力/失败：静默降级杂想
    if mat == 'space' and space_ctx:
        orig = (space_ctx.get('origin') or '').strip()
        origin_note = ('（关于它：%s。）\n' % orig) if orig and orig != '初始家具' else ''
        opening = _SNAP_OPEN_SPACE.format(
            period=_daydream_period(now),
            room_name=space_ctx.get('room_name', '房间'),
            object_name=space_ctx.get('object_name', '身边'),
            current_action=space_ctx.get('current_action', '发呆'),
            origin_note=origin_note,
        )
    elif mat == 'daydream':
        opening = _SNAP_OPEN_DAYDREAM.format(
            period=_daydream_period(now))
        if space_ctx:
            opening = ('她此刻在「%s」（%s）。\n' % (
                space_ctx.get('room_name', '房间'),
                space_ctx.get('current_action', '发呆'))) + opening
    elif mat == 'heart':
        if kind == 'night':
            opening = _SNAP_OPEN_NIGHT_HEART.format(
                period=_daydream_period(now))
        else:
            base = _SNAP_OPEN_HEART_A if kind == 'a' else _SNAP_OPEN_HEART_B
            opening = base.format(away=away)
    # 当日生活线（2026-11-26 #8）：杂想 / B 挂机 / 午后温和附带 1 行今日小安排
    if mat == 'daydream' or kind in ('b', 'afternoon'):
        try:
            arc_hint = daily_arc_mod.solitary_hint(data_dir, conf, now=now)
            if arc_hint:
                opening = opening + '\n' + arc_hint + '（顺着发呆也行，不想它也行）'
        except Exception:
            pass
    if consumed_thought and consumed_thought.get('text'):
        opening = (
            opening
            + '\n（你脑子里刚好还挂着之前没想完的一个小念头：%s——'
            '可以顺着它继续往下想，想完再决定只留在心里还是回头顺口跟他聊。）'
            % consumed_thought['text']
        )
    if data_dir and space_mod.is_enabled(conf):
        try:
            som_lite = space_mod.somatic_lines(data_dir, conf, tier='lite', now=now)
            if som_lite:
                opening = opening + '\n' + som_lite
        except Exception:
            pass
    prompt = opening + _SNAP_BODY.format(
        impression=emotion.impression_lines(data_dir, conf) or '熟稔',
        mood=st.get('state') or '平静',
        prev_note=prev_note, stfu_note=stfu_note)
    sys_content = persona_text
    if data_dir:
        try:
            ev_lite = evolve_mod.render_block(data_dir, conf, tier='lite')
            if ev_lite:
                sys_content = ((sys_content or '') + '\n\n' + ev_lite) if sys_content else ev_lite
        except Exception:
            pass
    try:
        raw = client._post({
            'messages': [
                {'role': 'system', 'content': sys_content},
                {'role': 'user', 'content': prompt}],
            'temperature': 0.7,
            'response_format': {'type': 'json_object'},
            'thinking': {'type': 'disabled'},
        }, client.chat_model)
        data = io_util.extract_json_obj(raw)
        if not isinstance(data, dict):
            return None
        thought = str(data.get('thought') or '').strip()
        mood = str(data.get('mood') or '').strip()
        drift = str(data.get('drift') or '').strip()
        interest = str(data.get('interest') or '').strip()[:12]
        if not thought:
            return None
        # 心结去复读硬护栏（2026-11-12）：与最近 3 条撞车则本次不挂心结，
        # thought/mood 照常落库（心结留给对话侧或下一条快照更新）
        if drift and drift != '无' and drift_repeated(snaps, drift):
            drift = ''
        snap = {'ts': now.strftime(_TS_FMT), 'kind': kind,
                'thought': thought[:200],
                'mood': mood[:40], 'drift': (drift if drift and drift != '无'
                                             else '')[:80]}
        _append_snap(data_dir, snap)
        # LLM 生成与落盘均成功后，再正式消费对应 pending_thought（#90）
        if consumed_thought and consumed_thought.get('id') and data_dir:
            try:
                space_mod.remove_pending_thought(
                    data_dir, consumed_thought['id'], conf=conf, now=now)
            except Exception:
                pass
        # 小兴趣（2026-11-13 v3）：只有杂想/心内轮次的 interest 才记账
        if len(interest) >= 2 and mat in ('daydream', 'heart', 'space'):
            try:
                interests_mod.bump(data_dir, interest, conf, kind='her',
                                   now=now)
            except Exception:
                pass
        if state is not None:
            state['last_snap'] = now    # 全局频控基准（A 的到点条件用）
        # 过河：只有 mood+drift 进 state_short（同一写入口）
        if mood:
            emotion.write_state(data_dir, mood, snap['drift'])
            # 当日生活线（#8）：仅把可过河的短情绪随感记到当前时段 note（严守“过河不带行李”，绝不写 thought）
            if daily_arc_mod.is_enabled(conf):
                try:
                    daily_arc_mod.record_progress(data_dir, mood, now=now)
                except Exception:
                    pass
        out = dict(snap)
        if consumed_thought:
            out['_consumed_thought'] = consumed_thought
        if space_ctx:
            out['_space_event'] = {
                'can_message': bool(space_ctx.get('can_message', False)),
                'highlight': space_ctx.get('highlight') or '',
                'object_name': space_ctx.get('object_name') or '',
                'action': space_ctx.get('current_action') or '',
            }
            if space_ctx.get('object_name'):
                out['_prop_event'] = {
                    'item_name': space_ctx['object_name'],
                    'category': 'place' if space_ctx.get('location') == 'outside' else 'item',
                    'pet_effect': 'gentle_bob',
                }
            # 严守“过河不带行李”隔离契约：绝不将私密 thought 写入共享空间时间线（#76）
        return out
    except Exception:
        return None


_HTML_TAG_RE = _re.compile(r'<[^>]+>')
_WS_RE = _re.compile(r'\s+')
_DEFAULT_SURF_TOPICS = ('近岸台钓技巧', '老城小店日常', '江边散步风景')


def _strip_html(text, limit=150):
    s = _HTML_TAG_RE.sub(' ', str(text or ''))
    s = _html.unescape(s)
    s = _WS_RE.sub(' ', s).strip()
    return s[:limit]


def run_web_surf(conn, client, conf, data_dir, now=None, fetcher=None):
    """刷手机/电脑时的真实轻量联网冲浪（仅由后台 worker 异步执行，超时 5s 静默降级）。"""
    if not data_dir or not space_mod.is_enabled(conf):
        return None
    now = now or datetime.now()
    # 优先挑活跃高权兴趣词，无则用日常/钓鱼默认词
    topic = ''
    matched_interest = False
    try:
        active = [
            it for it in interests_mod.load(data_dir)
            if not it.get('sleeping') and float(it.get('strength', 0)) > 0.25
        ]
        active.sort(key=lambda x: float(x.get('strength', 0)), reverse=True)
        if active:
            topic = str(random.choice(active[:4]).get('topic') or '').strip()
            matched_interest = bool(topic)
    except Exception:
        pass
    if not topic:
        topic = random.choice(_DEFAULT_SURF_TOPICS)

    items = []
    try:
        if callable(fetcher):
            raw_items = fetcher(topic, timeout=5) or []
            for it in raw_items[:2]:
                if isinstance(it, dict):
                    title = _strip_html(it.get('title', ''), 60)
                    summary = _strip_html(it.get('summary', ''), 150)
                    if title or summary:
                        items.append({'topic': topic, 'title': title, 'summary': summary})
        elif client and hasattr(client, 'search'):
            res_txt = (client.search(topic) or '').strip()
            for line in res_txt.splitlines():
                line = line.strip().lstrip('- ').strip()
                if not line:
                    continue
                parts = line.split('：', 1)
                title = _strip_html(parts[0], 60)
                summary = _strip_html(parts[1] if len(parts) > 1 else line, 150)
                items.append({'topic': topic, 'title': title, 'summary': summary})
                if len(items) >= 2:
                    break
        else:
            # 无配置搜索器时静默降级为纯本地发呆，绝不向硬编码第三方接口明文外发用户兴趣词（#76）
            return None
    except Exception:
        return None

    if not items:
        return None
    space_mod.record_browsing(data_dir, items, now=now)
    try:
        first = items[0]
        brief_title = (first.get('title') or topic)[:36]
        if brief_title:
            space_mod.add_pending_thought(
                data_dir, '刚刷到「%s」，有点意思' % brief_title,
                source='web', conf=conf, now=now,
            )
    except Exception:
        pass
    try:
        first = items[0]
        interests_mod.add_sight(
            data_dir, topic,
            ('%s：%s' % (first.get('title', ''), first.get('summary', '')))[:220],
            now=now,
        )
        if matched_interest:
            interests_mod.bump(data_dir, topic, conf, kind='her', gain=0.05, now=now)
    except Exception:
        pass
    return items


def run_outing_story(conn, client, conf, persona_text, data_dir, outing_info, now=None):
    """异步生成外出真实见闻并回写 active_outing（失败静默降级为简短默认经历）。"""
    if not data_dir or not isinstance(outing_info, dict):
        return None
    outing_id = str(outing_info.get('outing_id') or '').strip()
    place = str(outing_info.get('place') or '外面').strip()
    purpose = str(outing_info.get('purpose') or '').strip()[:40]
    if not outing_id:
        return None
    now = now or datetime.now()
    weather_line = ''
    try:
        weather_line = weather_mod.proactive_bg_line(data_dir, conf) or ''
    except Exception:
        weather_line = ''
    period = _daydream_period(now)
    past_outings = find_past_outing_memories(conn, place, limit=2)
    past_block = ''
    if past_outings:
        past_lines = ['- [%s] %s' % (ts[:10], txt[:80]) for ts, txt in past_outings]
        past_block = (
            '你之前去过这里相关的记忆：\n'
            + '\n'.join(past_lines)
            + '\n（可以自然承接上次的经历或小对比，不要生硬复述）\n'
        )
    purpose_hint = ('（这趟出门的打算：%s）' % purpose) if purpose else ''

    story = ''
    feeling = '放松'
    delta_money = 0.0
    item_acq = None
    gains_acq = None
    if client and hasattr(client, '_post'):
        prompt = (
            '你刚才%s出门去了「%s」%s。%s\n'
            '%s'
            '请用江风的视角写一段 40~90 字的真实外出小经历（具体一点，贴合这趟出门的打算，比如钓鱼收获、遇到的小景、买的小零食/小物或水边动静），'
            '仅输出严格 JSON：\n'
            '{"story":"外出经历（第一人称或客观短记，40~90字）","feeling":"简短感受（2~8字）",'
            '"delta_money":0,"gains":[]}\n'
            '说明：\n'
            '1) 若花钱买了东西，delta_money 填负数（如 -18），否则填 0。\n'
            '2) gains 为本次外出收获数组（最多 3 项，没收获填 []），每项格式：\n'
            '   {"name":"物品名","kind":"fish|crop|flower|food|item|furniture","dest":"pantry|pond|fridge|storage_box|furniture|none","count":1,"note":"可选简短说明"}\n'
            '   - 钓到准备带回家吃的鱼或新鲜食材：dest="pantry"；\n'
            '   - 钓到/买到准备养进庭院水塘的鱼：dest="pond"；\n'
            '   - 买回家的零食/饮品：dest="fridge"；\n'
            '   - 带回家的花籽/菜种/纪念小物：dest="storage_box"；\n'
            '   - 买回家摆房间的家居小摆件：dest="furniture"；\n'
            '   - 当场吃掉的小吃或放生的小鱼：dest="none"（不入库）。'
            % (period, place, purpose_hint, weather_line, past_block)
        )
        sys_content = persona_text or ''
        if data_dir:
            try:
                ev_lite = evolve_mod.render_block(data_dir, conf, tier='lite')
                if ev_lite:
                    sys_content = (sys_content + '\n\n' + ev_lite) if sys_content else ev_lite
            except Exception:
                pass
        try:
            raw = client._post({
                'messages': [
                    {'role': 'system', 'content': sys_content},
                    {'role': 'user', 'content': prompt},
                ],
                'temperature': 0.7,
                'response_format': {'type': 'json_object'},
                'thinking': {'type': 'disabled'},
            }, getattr(client, 'chat_model', ''), timeout=15, retry=0)
            d = io_util.extract_json_obj(raw)
            if isinstance(d, dict):
                story = str(d.get('story') or '').strip()[:240]
                feeling = str(d.get('feeling') or '放松').strip()[:40]
                try:
                    dm = float(d.get('delta_money') or 0)
                    # 外出只允许消费（<= 0），严禁凭空增发余额（#90）
                    delta_money = max(-200.0, min(0.0, dm))
                except (TypeError, ValueError):
                    delta_money = 0.0
                if isinstance(d.get('gains'), list):
                    gains_acq = [g for g in d['gains'] if isinstance(g, dict)][:3]
                if isinstance(d.get('item'), dict) and str(d['item'].get('name') or '').strip():
                    item_acq = d['item']
        except Exception:
            story = ''
    if not story:
        story = '%s去%s转了一圈，吹了会儿风才回来。' % (period, place)
    updated = space_mod.update_outing_story(
        data_dir, outing_id, story, feeling=feeling,
        delta_money=delta_money, item_acquired=item_acq, gains=gains_acq, now=now,
    )
    if updated and story:
        try:
            space_mod.add_pending_thought(
                data_dir, '去%s时：%s' % (place[:12], story[:40]),
                source='outing', conf=conf, now=now,
            )
        except Exception:
            pass
    return updated


def commit_outing_to_memory(conn, conf, data_dir, outing_info, now=None):
    """外出结束回家时，幂等写入 memory.db 的 episodic_memories（参与混合检索与当日日记）。"""
    if conn is None or not data_dir or not isinstance(outing_info, dict):
        return None
    if outing_info.get('recorded'):
        return None
    outing_id = str(outing_info.get('outing_id') or '').strip()
    if not outing_id:
        return None
    now = now or datetime.now()
    place = str(outing_info.get('place') or '外面').strip()
    story = str(outing_info.get('story') or '').strip()
    if not story:
        story = '出门去了%s转了一圈，散了散心。' % place
    feeling = str(outing_info.get('feeling') or '').strip()
    ts_str = str(outing_info.get('started_ts') or now.strftime(_TS_FMT))[:19]
    src_id = 'outing:%s' % outing_id

    epi_id = db_mod.insert_episodic(
        conn, story, ts_str, 0.6, src_id,
        feeling=feeling, source='outing', category='life_event',
    )
    if epi_id is not None and embed_mod.is_enabled(conf):
        try:
            vec = embed_mod.embed_text(story, conf)
            blob = embed_mod.pack_vector(vec) if vec is not None else b''
            if blob:
                db_mod.set_episodic_embedding(conn, epi_id, blob, embed_mod.get_model(conf))
        except Exception:
            pass
    space_mod.mark_outing_recorded(data_dir, outing_id, now=now)
    return epi_id                     # 兜底：跳过不写


def read_all(data_dir):
    """调试/查看用：全部快照。"""
    return _read_snaps(data_dir)
