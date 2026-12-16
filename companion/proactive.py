"""主动搭话层：触发（时钟型+空档型）→ 决策（stfu 总闸）→ 生成（专用短prompt）。

2026-11-03 改造（方案模块 E1，用户拍板）：
- 四触发器合并为两个：时钟型（9:00/23:30 必发）+ 空档型 gap
  （距他最后一条消息 20~45min 随机时刻，一轮离席只触发一次，
  他再说话才重抽——desk/idle/silence 三触发器及整机空闲检测退役）
- urge 门控回归（真门控拦"发不发"）：触发命中后模型自报 [urge:0.x]，
  低于阈值（默认 0.5，0=关闭）→ 不发送，skip 行落库；定点豁免必发。
  冷淡期她自发消失的机制=情绪压低自报值，数据驱动不写死。
- 生成 prompt 注入 state_short + impression（情绪/底色影响浓淡与自报）

保留不动：stfu 封嘴总闸（她找一次没被回→除定点外全停，他回话即解封）、
quiet_hours、10 分钟防抖、bigram 钩子防重复、proactive_log 表。
"""
import ctypes
import json
import math
import os
import random
import re
import sqlite3
import threading
from datetime import date, datetime, timedelta

from . import (
    daily_arc as daily_arc_mod, db, emotion, evolve as evolve_mod,
    image_gen as image_gen_mod, interests as interests_mod, io_util,
    solitary as solitary_mod, space as space_mod, timemark,
    vision as vision_mod, weather as weather_mod,
)

_STATE_LOCK = threading.RLock()

# 时段语义：同一时刻不同段，该说什么调性（生成 prompt 用）
_PERIODS = [
    ('早', (5, 11)), ('午后', (11, 17)), ('傍晚', (17, 20)),
    ('夜', (20, 23)), ('深夜', (23, 24)), ('深夜', (0, 5)),
]


GEN_PROMPT = '''她在没人问的时候主动找他说一句话。要求：
- 只说一句话，最多两句；冷萌语气，省字，不热络不刻意
- 像随手发消息：合适就带点网上的语气词（哈哈哈、6、绷不住这类），
  别每句都端着；但别堆，一句最多一处
- 时间感：素材行里标了多久之前（如“3 天前”）；隔了几天的事别当
  新鲜事说，要提就像突然想起来回访（“上次那个…后来咋样了”），
  别说“你昨天说”这种对不上时间的话
- 事态先对表（2026-11-11 加，修“把已结束的事当进行中”的毛病）：
  【进度】和旧记忆是**当时**的状态，不是现在——可能早做完了、
  可能翻篇了、也可能真还挂着。开口前先对照上面“他最近的动静”，
  那里有进展就以那里为准（他到过就是到了，别再问到没到；
  她自己说过要做的事，别再问要不要做）。对不上号就只用回访口气
  问现状（“那个后来弄完没”），别催一件可能已经做完的事，
  也别把翻篇的事当进行中汇报
- 回复最前面自报冲动值 [urge:0.x]（0.2=顺口一提、0.5=有点想说、
  0.8=挺想问他的、1.0=憋不住），照这次的冲动起点和你此刻的
  状态如实报，别虚高也别硬撑；程序会剥掉这个标签，不影响正文
- 正文按冲动说话：0.4 以下平淡省字，一句正经的；0.4~0.7 正常冷萌，
  最多带一个语气词；0.8 以上热一点，语气词（哈哈哈、6）+可以多
  一句，像有点憋不住
- 开口方向三选一，默认走 A：
  A. 时间日常（默认）：结合现在的时段说句贴生活的——深夜问睡没睡、
     催一句"去睡"；上午问起了没；午后提午饭或犯困；傍晚问饭；
     晚上问在干嘛。像住在一起的人顺口一问，要具体，不是通用客套。
     **但他今天已经说过的状态（醒了没/在干嘛）别再问**——今天
     聊过了就接今天的话头，或关心下一步（他早说了要出门，就问
     出门了吗）；只有他今天还没开过口才问基础状态
  B. 记忆钩子（偶尔）：从下面他的近况里挑一个具体的接，一句关心
     或轻轻催；只有确实还挂着的事才用（先过上面“事态对表”），
     别硬翻旧账
   C. 随手分享/自己的事（偶尔）：她自己攒下的小兴趣、最近刷到的东西
      （素材见下方“你自己攒下的小兴趣”“她最近刷到过”那几行）可以像
      顺手一说带一句——“刚刷到个…”“我最近在听那个…”；要不要说
      她自己定，拿捏不好就走 A；只起个头别展开，刷到过的内容照原文
      说大意，没刷到的别硬编。若下面有“拿它开口”那一行，说明这件事
      她是真想说的，可以用它开场
- 禁止无信息量的通用问候（单发"早上好""在吗"这种）；A 也得是她的
  口气：省字、务实关心、偶尔损他
- 不提"我是主动来找你的""我一直在等你"这类暴露机制的话
- 她此刻的状态与你们的底色照着走：心里别扭就平淡些，状态热就
  自然些——不必解释原因
{used_note}
现在是{period}（{now}）。他{gap_note}。
{mood_block}
{today_note}
{snapshot_block}他的近况与你们的记忆（B 方向素材，挑一个用，没有就淡开）：
{hooks}

只输出她说的那一句话，不要引号不要旁白。'''


def _period(now=None):
    now = now or datetime.now()
    h = now.hour
    for name, (a, b) in _PERIODS:
        if a <= h < b:
            return name
    return '夜'


# ---------- proactive_log 表 ----------

def ensure_table(conn):
    conn.execute("""
    CREATE TABLE IF NOT EXISTS proactive_log (
        id        INTEGER PRIMARY KEY AUTOINCREMENT,
        ts        TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
        kind      TEXT NOT NULL,          -- clock / gap / skip:xxx
        content   TEXT NOT NULL,          -- 她说的话（skip=被拦下的候选）
        replied   INTEGER NOT NULL DEFAULT 0,  -- 他后来回了没有
        reply_ts  TEXT,                   -- 他回复的时间
        reply_gap_seconds INTEGER,        -- 隔多久回的
        urge      REAL                    -- 自报冲动值（门控+观测）
    )""")
    try:
        conn.execute(
            "ALTER TABLE proactive_log ADD COLUMN urge REAL")
    except sqlite3.OperationalError:
        pass                              # 列已存在


# ---------- 感情浓度（urge）----------
# 2026-11-03 语义（用户批准门控回归）：触发命中后模型自报冲动值，
# 程序拿数值做闸——低于 urge_threshold（默认 0.5，0=关闭）不发送，
# skip 行落库；定点 9:00/23:30 豁免必发。模型缺报（None）放行，
# 宁可多说不误杀。正文浓淡分级照旧。

_URGE_RE = re.compile(r'\[urge[:：]\s*([0-9.]+)\]', re.I)
_URGE_BASE_DEFAULT = {'clock': 0.55, 'gap': 0.55}
_URGE_WHY = {
    'clock': '到了像住在一起的人顺口说一句的点',
    'gap': '他有一阵子没说话了',
}


def urge_base_for(conf, source):
    """触发源冲动起点（config urge_base 可改）：注入 prompt 作为
    自报的基准——触发源的天生情感强度影响表达浓淡。"""
    p = conf.get('proactive', {})
    base = p.get('urge_base') or {}
    try:
        return float(base.get(source, _URGE_BASE_DEFAULT.get(source, 0.5)))
    except (TypeError, ValueError):
        return _URGE_BASE_DEFAULT.get(source, 0.5)


def urge_threshold(conf):
    """E1 门控阈值：低于此值不发送（定点豁免）；0=关闭回触发即发。"""
    try:
        return float(conf.get('proactive', {}).get('urge_threshold', 0.5))
    except (TypeError, ValueError):
        return 0.5


def urge_blocked(conf, source, urge):
    """门控判定：True=拦下不发。定点豁免；缺报放行；阈值 0 关闭。"""
    if source == 'clock':
        return False                     # 定点必发（用户拍板）
    th = urge_threshold(conf)
    if th <= 0:
        return False
    if urge is None:
        return False                     # 缺数据不误杀
    try:
        return float(urge) < th
    except (TypeError, ValueError):
        return False


def log_fired(conn, kind, content, urge=None):
    cur = conn.execute(
        "INSERT INTO proactive_log(kind, content, urge) VALUES(?, ?, ?)",
        (kind, content, urge))
    return cur.lastrowid


def mark_replied(conn, row_id, reply_ts=None):
    row = conn.execute("SELECT ts FROM proactive_log WHERE id=?",
                       (row_id,)).fetchone()
    gap = None
    if row:
        try:
            t0 = datetime.strptime(row['ts'][:19], '%Y-%m-%d %H:%M:%S')
            t1 = datetime.strptime((reply_ts or datetime.now().strftime(
                '%Y-%m-%d %H:%M:%S'))[:19], '%Y-%m-%d %H:%M:%S')
            gap = int((t1 - t0).total_seconds())
        except Exception:
            pass
    conn.execute(
        "UPDATE proactive_log SET replied=1, reply_ts=?, "
        "reply_gap_seconds=? WHERE id=?",
        (reply_ts or datetime.now().strftime('%Y-%m-%d %H:%M:%S'), gap, row_id))


# ---------- 决策器 ----------

_QUIET_RE = re.compile(r'(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})$')
_CLOCK_TIME_RE = re.compile(r'^(\d{1,2}):(\d{2})$')


def _parse_quiet(quiet):
    """解析静音时段 'HH:MM-HH:MM'，保留原始起止顺序以正确支持跨午夜区间（如 '23:00-08:00'，#89）。"""
    m = _QUIET_RE.match((quiet or '').strip())
    if not m:
        return None
    ah, am = int(m.group(1)), int(m.group(2))
    bh, bm = int(m.group(3)), int(m.group(4))
    if not (0 <= ah <= 23 and 0 <= am <= 59 and 0 <= bh <= 23 and 0 <= bm <= 59):
        return None
    a = ah * 60 + am
    b = bh * 60 + bm
    if a == b:
        return None
    return (a, b)


def _in_quiet_hours(now, quiet):
    """判定当前是否处于静音时段（正确支持跨午夜 start > end，#89）。"""
    rng = _parse_quiet(quiet)
    if not rng:
        return False
    cur = now.hour * 60 + now.minute
    a, b = rng
    if a < b:
        return a <= cur < b
    return cur >= a or cur < b


def quiet_remaining_minutes(now, quiet):
    """若处于静音时段返回距离结束的剩余分钟数（支持跨午夜，绝不折叠为 1 分钟），否则返回 0。"""
    if not _in_quiet_hours(now, quiet):
        return 0
    rng = _parse_quiet(quiet)
    if not rng:
        return 0
    cur = now.hour * 60 + now.minute
    _, b = rng
    rem = (b - cur) % 1440
    return rem if rem > 0 else 1440


def decide(conn, conf, state=None, now=None, exempt_schedule=False):
    """综合判定现在能不能主动（stfu 总闸版，全程加锁 + 秒级统一精度，#52）。

    唯一主闸：被冷落就封嘴——她找了没人回 → 后续所有触发全停，
    直到他主动说话才解封（reopen_after_reply）。
    9:00/23:30 定点豁免封嘴。保留：enabled / quiet_hours / 10 分钟
    防抖。返回 (ok, why)。
    """
    if state is None:
        state = {}
    p = conf.get('proactive', {})
    if not p.get('enabled', False):
        return False, 'disabled'
    now = now or datetime.now()
    now_sec = now.replace(microsecond=0)

    if _in_quiet_hours(now, p.get('quiet_hours', '')):
        return False, 'quiet_hours'

    last = conn.execute(
        "SELECT ts FROM proactive_log WHERE kind NOT LIKE 'skip:%' "
        "ORDER BY id DESC LIMIT 1").fetchone()
    if last:
        try:
            last_t = datetime.strptime(last['ts'][:19], '%Y-%m-%d %H:%M:%S')
        except Exception:
            last_t = None
        if last_t and (now_sec - last_t).total_seconds() < 600:
            return False, 'debounce'      # 10 分钟内刚主动过，防连发

    if not exempt_schedule:
        with _STATE_LOCK:
            reopen_at = state.get('reopen_at')
            if reopen_at is not None and now_sec < reopen_at.replace(microsecond=0):
                return False, 'stfu'
            reopened_at = state.get('reopened_at')
            reopened_pid = state.get('reopened_proactive_id')
            prow = conn.execute(
                "SELECT id, replied, ts FROM proactive_log "
                "WHERE kind NOT LIKE 'skip:%' ORDER BY id DESC LIMIT 1"
            ).fetchone()
            if prow and not prow['replied']:
                unrefuted_since = None
                if reopened_at is not None:
                    try:
                        unrefuted_since = datetime.strptime(
                            prow['ts'][:19], '%Y-%m-%d %H:%M:%S')
                    except Exception:
                        unrefuted_since = None
                # 统一截断到秒并用 id/时间双重判定，杜绝同秒微秒差绕过 stfu（#52）
                reopened_sec = reopened_at.replace(microsecond=0) if isinstance(reopened_at, datetime) else None
                if reopened_pid is not None:
                    is_new_unrefuted = int(prow['id']) > int(reopened_pid)
                elif reopened_sec is None:
                    is_new_unrefuted = True
                else:
                    is_new_unrefuted = (
                        unrefuted_since is not None
                        and unrefuted_since >= reopened_sec
                    )
                if is_new_unrefuted:
                    state.pop('reopened_at', None)
                    state.pop('reopened_proactive_id', None)
                    state['reopen_at'] = now_sec + timedelta(days=36500)
                    return False, 'stfu'
    return True, 'ok'


def reopen_after_reply(conn, conf, state, now=None):
    """他主动开口了：加锁解封封嘴、同步清理 gap_last_user 并重置空档周期（#52）。"""
    now_sec = (now or datetime.now()).replace(microsecond=0)
    latest_pid = 0
    if conn is not None:
        try:
            row = conn.execute(
                "SELECT COALESCE(MAX(id), 0) AS mid FROM proactive_log "
                "WHERE kind NOT LIKE 'skip:%'"
            ).fetchone()
            if row is not None:
                latest_pid = int(row['mid'] or 0)
        except Exception:
            latest_pid = 0
    with _STATE_LOCK:
        state.pop('reopen_at', None)
        state.pop('skip_backoff_until', None)
        state.pop('gap_last_user', None)
        state.pop('gap_pending_user', None)
        state['reopened_at'] = now_sec
        state['reopened_proactive_id'] = latest_pid
        state['gap_armed'] = None
    return True


# ---------- 全屏前台检测（打游戏避让） ----------

class _WINRECT(ctypes.Structure):
    _fields_ = [('left', ctypes.c_long), ('top', ctypes.c_long),
                ('right', ctypes.c_long), ('bottom', ctypes.c_long)]


def foreground_is_fullscreen():
    """前台窗口是否铺满整个主屏（全屏游戏特征）。

    全屏时本轮完全静默（不生成/不渲染/不通知）；时钟型窗口期内
    跳过，出全屏后同一窗口期内还能补上；空档型同理（目标时刻
    已过且未消耗，出全屏即触发）。排除桌面壳与最小化窗口；
    API 拿不到一律 False（不因误判而静音）。
    """
    try:
        u32 = ctypes.windll.user32
        hwnd = u32.GetForegroundWindow()
        if not hwnd or u32.IsIconic(hwnd):
            return False
        cls = ctypes.create_unicode_buffer(256)
        if u32.GetClassNameW(hwnd, cls, 256) and \
                cls.value in ('Progman', 'WorkerW'):
            return False
        rect = _WINRECT()
        if not u32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return False
        return (rect.right - rect.left >= u32.GetSystemMetrics(0) and
                rect.bottom - rect.top >= u32.GetSystemMetrics(1))
    except Exception:
        return False


# ---------- 触发器：时钟型 ----------

def _window_minutes(win, default_pair):
    if not isinstance(win, (list, tuple)) or len(win) != 2:
        win = default_pair
    out = []
    for item, dflt in zip(win, default_pair):
        m = _CLOCK_TIME_RE.match(str(item).strip())
        if m:
            out.append(int(m.group(1)) * 60 + int(m.group(2)))
        else:
            dm = _CLOCK_TIME_RE.match(dflt)
            out.append(int(dm.group(1)) * 60 + int(dm.group(2)))
    lo, hi = out[0], max(out[0], out[1])
    return lo, hi


def _daily_anchor_minute(state, key, lo, hi, today_str):
    anchors = state.setdefault('daily_anchors', {})
    cur = anchors.get(key)
    if isinstance(cur, dict) and cur.get('date') == today_str:
        return int(cur.get('minute', lo))
    picked = random.randint(lo, hi)
    anchors[key] = {'date': today_str, 'minute': picked}
    return picked


def clock_trigger(conf, now=None, state=None):
    """支持早晚随机作息窗口（morning_window / night_window），兼容旧版 times。"""
    p = conf.get('proactive', {})
    now = now or datetime.now()
    cur = now.hour * 60 + now.minute
    today_str = now.strftime('%Y-%m-%d')

    if state is not None and (p.get('morning_window') or p.get('night_window')):
        m_lo, m_hi = _window_minutes(p.get('morning_window'), ['09:00', '09:25'])
        n_lo, n_hi = _window_minutes(p.get('night_window'), ['23:20', '23:45'])
        m_min = _daily_anchor_minute(state, 'morning', m_lo, m_hi, today_str)
        n_min = _daily_anchor_minute(state, 'night', n_lo, n_hi, today_str)
        if 0 <= cur - m_min <= 10:
            return ('clock', 'morning')
        if 0 <= cur - n_min <= 10:
            return ('clock', 'night')
        return None

    for t in p.get('times', []):
        m = _CLOCK_TIME_RE.match(str(t).strip())
        if not m:
            continue
        target = int(m.group(1)) * 60 + int(m.group(2))
        if abs(cur - target) <= 5:
            return ('clock', t)
    return None


def fired_today(conn, label, now=None):
    """该时刻点今天是否已触发（真开口；skip 过的也算——本窗口
    门控拦过一次就不反复生成，别浪费调用）。"""
    now = now or datetime.now()
    today = now.strftime('%Y-%m-%d')
    row = conn.execute(
        "SELECT COUNT(*) c FROM proactive_log WHERE (kind=? OR kind=?) "
        "AND ts LIKE ?",
        ('clock:%s' % label, 'skip:clock:%s' % label,
         today + '%')).fetchone()
    return (row['c'] or 0) > 0


def clock_should_fire(conn, conf, state, now=None):
    """时钟型触发点（定点豁免封嘴）。
    返回 (label|None, why)。"""

    now = now or datetime.now()
    hit = clock_trigger(conf, now, state=state)
    if not hit:
        return None, 'no_hit'
    label = hit[1]
    if fired_today(conn, label, now):
        return None, 'fired'
    ok, why = decide(conn, conf, state, now, exempt_schedule=True)
    if ok:
        return label, 'ok'
    return None, why


def space_cooldown_ok(conn, conf, state, now=None):
    """空间因果触发校验：检查 cooldown_hours 间隔 + 原有 decide（静默时段/stfu）。"""
    now = now or datetime.now()
    p = conf.get('proactive', {})
    try:
        cd_hours = max(0.0, float(p.get('cooldown_hours', 3)))
    except (TypeError, ValueError):
        cd_hours = 3.0
    row = conn.execute(
        "SELECT ts FROM proactive_log WHERE kind NOT LIKE 'skip:%' "
        "ORDER BY id DESC LIMIT 1"
    ).fetchone()
    if row and row['ts']:
        try:
            last_t = datetime.strptime(str(row['ts'])[:19], '%Y-%m-%d %H:%M:%S')
            if (now - last_t).total_seconds() < cd_hours * 3600:
                return False, 'space_cooldown'
        except ValueError:
            pass
    return decide(conn, conf, state, now)


# ---------- 触发器：空档型（2026-11-03 三合一） ----------

def last_interaction_ts(conn):
    """最后一条消息时间（user 或 assistant 都算——一轮对话的"结束"。
    2026-11-03 用户拍板：空档计时从"最后一句话"起算，不只看他的；
    她刚说完话的当口不算空档，免得她话音未落又自己找话）。"""
    try:
        row = conn.execute(
            "SELECT ts FROM messages ORDER BY id DESC LIMIT 1").fetchone()
    except Exception:
        return None
    if not row or not row['ts']:
        return None
    return timemark.parse_ts(row['ts'])


def last_user_msg_ts(conn):
    """他最后一条消息时间（旧接口保留：gap_note 语境用）。"""
    try:
        row = conn.execute(
            "SELECT ts FROM messages WHERE role='user' "
            "ORDER BY id DESC LIMIT 1").fetchone()
    except Exception:
        return None
    if not row or not row['ts']:
        return None
    return timemark.parse_ts(row['ts'])


def _gap_window(conf):
    """空档随机窗口（分钟）：gap_window_min~max（默认 20~45）。"""
    p = conf.get('proactive', {})
    try:
        lo = float(p.get('gap_window_min', 20))
        hi = float(p.get('gap_window_max', 45))
    except (TypeError, ValueError):
        lo, hi = 20.0, 45.0
    if hi < lo:
        lo, hi = hi, lo
    return random.uniform(max(lo, 1.0), max(hi, lo + 1.0))


def _gap_state_path(data_dir):
    return os.path.join(data_dir, 'proactive_state.json')


def _load_persisted_gap_user(data_dir):
    if not data_dir:
        return ''
    try:
        st = io_util.load_json_safe(
            _gap_state_path(data_dir),
            dict,
            expected_type=dict,
            logger=io_util.get_storage_logger(data_dir, 'kawakaze.proactive'),
        )
        return str(st.get('gap_fired_user') or '').strip()
    except Exception:
        return ''


def _save_persisted_gap_user(data_dir, user_key):
    if not data_dir or not user_key:
        return
    try:
        path = _gap_state_path(data_dir)
        cur = {}
        try:
            cur = io_util.load_json_safe(
                path,
                dict,
                expected_type=dict,
                logger=io_util.get_storage_logger(data_dir, 'kawakaze.proactive'),
            )
        except Exception:
            cur = {}
        cur['gap_fired_user'] = str(user_key)
        cur['updated_at'] = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        io_util.atomic_write_json(path, cur)
    except Exception:
        pass


def _last_user_msg_identity(conn):
    """返回 (last_user_dt, user_key)，user_key 包含消息 id 与时间戳，跨重启防重复触发（#89）。"""
    try:
        row = conn.execute(
            "SELECT id, ts FROM messages WHERE role='user' "
            "ORDER BY id DESC LIMIT 1").fetchone()
    except Exception:
        return None, ''
    if not row or not row['ts']:
        return None, ''
    dt = timemark.parse_ts(row['ts'])
    if dt is None:
        return None, ''
    return dt, '%s:%s' % (row['id'], dt.strftime('%Y-%m-%d %H:%M:%S'))


def mark_gap_fired(state, data_dir=None, user_key=None):
    """仅在空档主动消息实际生成并发送成功后，才撤防 gap_armed 并持久化已触发用户消息标识（#89）。"""
    with _STATE_LOCK:
        uk = str(user_key or state.get('gap_pending_user') or state.get('gap_last_user') or '').strip()
        state['gap_armed'] = False
        if uk:
            state['gap_fired_user'] = uk
        state.pop('gap_pending_user', None)
    if data_dir and uk:
        _save_persisted_gap_user(data_dir, uk)


def gap_should_fire(conn, conf, state, now=None, data_dir=None):
    """空档型触发检查（持久化防重启重发 + 不提前撤防 gap_armed，#89）。

    - 已持久化触发过的 user_key 重启后绝不再重发；
    - 命中到点时仅记录 gap_pending_user，不提前置 gap_armed=False，
      由调用方在实际生成并发送成功后调用 mark_gap_fired() 正式撤防与落盘。
    """
    now = now or datetime.now()
    last_user, user_key = _last_user_msg_identity(conn)
    if last_user is None or not user_key:
        return False                    # 还没跟他聊过：不主动开局
    with _STATE_LOCK:
        if data_dir and 'gap_fired_user' not in state:
            state['gap_fired_user'] = _load_persisted_gap_user(data_dir)
        if user_key == state.get('gap_fired_user'):
            state['gap_last_user'] = user_key
            state['gap_armed'] = False
            return False
        if state.get('gap_last_user') != user_key:
            state['gap_last_user'] = user_key
            anchor = last_interaction_ts(conn) or last_user
            state['gap_target'] = anchor + timedelta(minutes=_gap_window(conf))
            state['gap_armed'] = True
        if not state.get('gap_armed'):
            return False
        target = state.get('gap_target')
        if target is None or now < target:
            return False
        # 到点但处于 quiet_hours：本轮作废不补
        if _in_quiet_hours(now, conf.get('proactive', {}).get('quiet_hours', '')):
            state['gap_armed'] = False
            return False
        state['gap_pending_user'] = user_key
        return True


def gap_note(conn, now=None):
    """空档语境（生成 prompt 用）：他多久没说话了。"""
    last = last_user_msg_ts(conn)
    if last is None:
        return '很久没说话了'
    now = now or datetime.now()
    mins = (now - last).total_seconds() / 60.0
    if mins < 60:
        return '有 %d 分钟没说话了' % int(mins)
    hrs = mins / 60.0
    if hrs < 5:
        return '有 %d 个多小时没说话了' % int(hrs)
    return '挺久没说话了（%s）' % (timemark.relative_tag(
        last.strftime('%Y-%m-%d %H:%M:%S'), now) or '好一阵子')


# ---------- 生成层 ----------

def _collect_hooks(conn, limit=6):
    """捞话题素材：进度型 episodic 优先（标【进度】），画像次之，
    其余 episodic 兜底；与最近主动提过的话题重叠的行跳过。
    返回 (hooks_text, used_texts)。"""
    used = _used_topics(conn)
    used_bg = set()
    for u in used:
        used_bg |= _bigrams(u) - _STOP_BG
    progress, normal = [], []
    for e in db.all_episodic(conn, limit=10):
        line = timemark.marked_line(e['ts'], e['content'][:60])
        if _overlaps(line, used_bg):
            continue
        if _PROGRESS_RE.search(e['content']):
            progress.append('【进度】' + line)
        else:
            normal.append(line)
    for p in db.all_profiles(conn)[:4]:
        line = '他：%s（%s）' % (p['value'], p['key'])
        if not _overlaps(line, used_bg):
            normal.insert(0, line)
    parts = progress + normal
    return '\n'.join(parts[:limit]) or '（还没有什么近况）', used


# ---------- 钩子层：防重复工具 ----------

_TOKEN_RE = re.compile(r'[0-9A-Za-z\u4e00-\u9fff]+')
_PROGRESS_RE = re.compile(
    r'还没|未研究|没点|没打|打算|计划|约了|约定|要看|看完|看到|'
    r'打到|进度|接下来|准备|等出|在追')
# 时间/通用词 bigram：几乎每条记忆都有，不算话题重叠
_STOP_BG = {
    '他在', '在周', '周一', '周二', '周三', '周四', '周五', '周六', '周日',
    '上周', '下午', '上午', '晚上', '深夜', '中午', '凌晨', '今天', '明天',
    '昨天', '已经', '还没', '可以', '一个', '时段',
}


def _bigrams(text):
    bg = set()
    for run in _TOKEN_RE.findall(text or ''):
        for i in range(len(run) - 1):
            bg.add(run[i:i + 2])
    return bg


def _overlaps(hook_line, used_bigrams):
    """钩子行是否与最近主动提过的话题重叠（共享非通用 bigram）。"""
    return bool(_bigrams(hook_line) & used_bigrams)


def _used_topics(conn, days=3, now=None):
    """最近几天她主动说过的话（防重复钩子 + prompt 提醒）。"""
    if conn is None:
        return []
    try:
        if now is not None:
            cutoff = (now - timedelta(days=days)).strftime('%Y-%m-%d %H:%M:%S')
            rows = conn.execute(
                "SELECT content FROM proactive_log WHERE ts >= ?",
                (cutoff,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT content FROM proactive_log WHERE ts >= "
                "datetime('now', 'localtime', ?)", ('-%d days' % days,)).fetchall()
        return [r['content'] for r in rows]
    except Exception:
        return []


# ---------- 开放回路（Open Loops）紧迫度排序 ----------

_UPCOMING_KIND_WEIGHTS = {
    'deadline': (0.85, 0.50),
    'promise': (0.80, 0.50),
    'event': (0.70, 0.30),
}
_UPCOMING_KIND_LABELS = {
    'deadline': '截止事项',
    'promise': '约定',
    'event': '日程',
}
_THOUGHT_SOURCE_WEIGHTS = {
    'outing': (0.55, 0.40),
    'chat': (0.50, 0.35),
    'web': (0.40, 0.20),
}


def _coerce_date(val):
    if val is None:
        return None
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    s = str(val).strip()[:10]
    if not s:
        return None
    try:
        return datetime.strptime(s, '%Y-%m-%d').date()
    except ValueError:
        return None


def _open_loop_score(importance, arousal, age_days=0.0, target_date=None, today=None):
    """开放回路紧迫度纯函数打分（窗口外日期返回 None）。"""
    try:
        imp = min(1.0, max(0.0, float(importance)))
    except (TypeError, ValueError):
        imp = 0.0
    try:
        aro = min(1.0, max(0.0, float(arousal)))
    except (TypeError, ValueError):
        aro = 0.0

    if target_date is not None:
        td = _coerce_date(target_date)
        ref_day = _coerce_date(today) if today is not None else datetime.now().date()
        if td is None or ref_day is None:
            return None
        delta = (td - ref_day).days
        if delta < -1 or delta > 3:
            return None
        urgency = (1.2 / (1.0 + delta)) if delta >= 0 else 0.20
        decay = 1.0
    else:
        try:
            age = max(0.0, float(age_days or 0.0))
        except (TypeError, ValueError):
            age = 0.0
        urgency = 0.0
        decay = math.exp(-age / (14.0 + 30.0 * aro))

    return imp * (1.0 + aro) * decay + urgency


def _rank_open_loops(conn, data_dir=None, conf=None, now=None, top_k=5):
    """只读汇总并按紧迫度排序三类开放回路（绝不写 reminded=1 或修改数据库/文件）。

    返回 (rendered_lines: list[str], ranked_items: list[dict], raw_thoughts: list[dict])。
    """
    if now is None:
        now_dt = datetime.now()
    elif isinstance(now, datetime):
        now_dt = timemark.parse_ts(now) or now
    else:
        d = _coerce_date(now)
        now_dt = datetime(d.year, d.month, d.day, 12, 0, 0) if d else datetime.now()
    today = now_dt.date()
    try:
        limit_k = max(0, int(top_k))
    except (TypeError, ValueError):
        limit_k = 5

    upcoming_cands = []
    epi_cands = []
    thought_cands = []
    raw_thoughts = []

    if conn is not None:
        # a) 未提醒过的 upcoming_events（窗口 today-1d ~ today+3d）
        try:
            start_d = (today - timedelta(days=1)).strftime('%Y-%m-%d')
            end_d = (today + timedelta(days=3)).strftime('%Y-%m-%d')
            up_rows = db.due_upcoming(conn, start_d, end_d, include_reminded=False)
            for r in up_rows:
                ev = str(r['event'] or '').strip().replace('\n', ' ')
                td_str = str(r['target_date'] or '').strip()[:10]
                td = _coerce_date(td_str)
                if not ev or td is None:
                    continue
                delta = (td - today).days
                kind = str(r['kind'] or 'event').strip().lower()
                imp, aro = _UPCOMING_KIND_WEIGHTS.get(kind, (0.70, 0.30))
                sc = _open_loop_score(imp, aro, target_date=td, today=today)
                if sc is None:
                    continue
                if delta == -1:
                    note = '（昨天刚过，可轻声回访结果）'
                elif delta == 0:
                    note = '（就是今天）'
                else:
                    note = '（还有%d天，%s）' % (delta, td_str)
                tier = '[最挂心/临近]' if (sc >= 1.15 or delta in (0, 1)) else '[顺手可聊]'
                k_lbl = _UPCOMING_KIND_LABELS.get(kind, '日程')
                line = '%s %s：%s%s' % (tier, k_lbl, ev, note)
                upcoming_cands.append({
                    'source': 'upcoming',
                    'kind': kind,
                    'id': r['id'],
                    'thought_id': '',
                    'text': ev,
                    'target_date': td_str,
                    'delta': delta,
                    'score': sc,
                    'tier': tier,
                    'line': line,
                })
        except Exception:
            upcoming_cands = []

        # b) 最近 14 天重要或有情绪感受的 episodic_memories
        try:
            used = _used_topics(conn, days=3, now=now_dt)
            used_bg = set()
            for u in used:
                used_bg |= _bigrams(u) - _STOP_BG
            cutoff_14d_dt = now_dt - timedelta(days=14)
            cutoff_14d = cutoff_14d_dt.strftime('%Y-%m-%d')
            epi_rows = conn.execute(
                "SELECT id, content, ts, importance, feeling FROM episodic_memories "
                "WHERE superseded_by IS NULL AND COALESCE(confused, 0) = 0 AND ts >= ? "
                "ORDER BY ts DESC",
                (cutoff_14d,),
            ).fetchall()
            for r in epi_rows:
                content = str(r['content'] or '').strip().replace('\n', ' ')
                if not content or '（合并概要）' in content:
                    continue
                dt_ts = timemark.parse_ts(r['ts'])
                if dt_ts is not None and dt_ts < cutoff_14d_dt:
                    continue
                try:
                    imp = float(r['importance'] if r['importance'] is not None else 0.5)
                except (TypeError, ValueError):
                    imp = 0.5
                feeling = str(r['feeling'] or '').strip().replace('\n', ' ')
                if not (imp >= 0.65 or feeling != ''):
                    continue
                if used_bg and _overlaps(content, used_bg):
                    continue
                aro = 0.60 if feeling else 0.10
                age_days = max(0.0, (now_dt - dt_ts).total_seconds() / 86400.0) if dt_ts is not None else 0.0
                sc = _open_loop_score(imp, aro, age_days=age_days, target_date=None, today=today)
                if sc is None:
                    continue
                tier = '[最挂心/临近]' if sc >= 1.15 else '[顺手可聊]'
                rel = timemark.relative_tag(r['ts'], now_dt) or str(r['ts'] or '')[:10]
                feel_note = ('（当时感受：%s）' % feeling[:28]) if feeling else ''
                if rel:
                    line = '%s 近期挂心（%s）：%s%s' % (tier, rel, content[:70], feel_note)
                else:
                    line = '%s 近期挂心：%s%s' % (tier, content[:70], feel_note)
                epi_cands.append({
                    'source': 'episodic',
                    'kind': 'episodic',
                    'id': r['id'],
                    'thought_id': '',
                    'text': content,
                    'target_date': None,
                    'delta': None,
                    'age_days': age_days,
                    'score': sc,
                    'tier': tier,
                    'line': line,
                })
        except Exception:
            epi_cands = []

    # c) 当前未过期的 pending_thoughts
    if data_dir:
        try:
            raw_thoughts = list(space_mod.list_pending_thoughts(data_dir, conf=conf, now=now_dt) or [])
        except Exception:
            raw_thoughts = []
        for t in raw_thoughts:
            if not isinstance(t, dict):
                continue
            txt = str(t.get('text') or '').strip().replace('\n', ' ')
            if not txt:
                continue
            src = str(t.get('source') or 'web').strip().lower()
            imp, aro = _THOUGHT_SOURCE_WEIGHTS.get(src, (0.40, 0.20))
            raw_ts = t.get('created_at') or t.get('ts')
            dt_ts = timemark.parse_ts(raw_ts) if raw_ts else None
            age_days = max(0.0, (now_dt - dt_ts).total_seconds() / 86400.0) if dt_ts is not None else 0.0
            sc = _open_loop_score(imp, aro, age_days=age_days, target_date=None, today=today)
            if sc is None:
                continue
            tid = str(t.get('id') or '').strip()
            tier = '[最挂心/临近]' if sc >= 1.15 else '[顺手可聊]'
            if tid:
                line = '%s [%s] 念头：%s' % (tier, tid, txt)
            else:
                line = '%s 念头：%s' % (tier, txt)
            thought_cands.append({
                'source': 'pending_thought',
                'kind': src,
                'id': tid,
                'thought_id': tid,
                'text': txt,
                'target_date': None,
                'delta': None,
                'age_days': age_days,
                'score': sc,
                'tier': tier,
                'line': line,
            })

    upcoming_top = sorted(
        upcoming_cands,
        key=lambda x: (-x['score'], abs(x['delta'] or 0), x['id'] or 0),
    )[:3]
    epi_top = sorted(
        epi_cands,
        key=lambda x: (-x['score'], x.get('age_days', 0.0), -(x['id'] or 0)),
    )[:3]
    thought_top = sorted(
        thought_cands,
        key=lambda x: (-x['score'], x.get('age_days', 0.0)),
    )[:3]

    merged = upcoming_top + epi_top + thought_top
    merged.sort(key=lambda x: x['score'], reverse=True)
    ranked_items = merged[:limit_k]
    rendered_lines = [item['line'] for item in ranked_items]
    return rendered_lines, ranked_items, raw_thoughts


def _recent_snapshot(conn, now=None, hours=48, limit=6):
    """近况快照（2026-11-11 加，修时序错乱）：最近 N 小时**双方**
    说过的原话——未蒸馏也算，她的也算。主动搭话只看蒸馏记忆时，
    隔天的新进展（“到苏州了”“擦完了”）不可见，会把旧计划当
    进行中（11-07 问“到苏州了没”实测）。返回带段头的注入文本，
    空库返回 ''。"""
    now = now or datetime.now()
    try:
        t0 = (now - timedelta(hours=hours)).strftime('%Y-%m-%d %H:%M:%S')
        rows = conn.execute(
            "SELECT role, content, ts FROM messages WHERE ts >= ? "
            "ORDER BY id DESC LIMIT ?", (t0, limit)).fetchall()
    except Exception:
        return ''
    if not rows:
        return ''
    lines = []
    for r in reversed(rows):               # 时间正序，像翻聊天记录
        who = '他' if r['role'] == 'user' else '她'
        tag = timemark.relative_tag(r['ts'], now) or str(r['ts'])[5:10]
        txt = (r['content'] or '').replace('\n', ' ')[:40]
        if not txt.strip():
            continue
        lines.append('%s%s说：%s' % (tag, who, txt))
    if not lines:
        return ''
    return ('他最近的动静（最近两天你们说过的话，原样快照——'
            '**最新状态以此为准，与下面的旧记忆冲突时信这段**）：\n'
            + '\n'.join(lines) + '\n\n')


def is_two_step_enabled(conf):
    """是否开启后台主动消息二次思考酝酿（默认开启，config.toml [proactive] proactive_two_step 控制）。"""
    try:
        return bool((conf or {}).get('proactive', {}).get('proactive_two_step', True))
    except Exception:
        return True


def skip_backoff_active(state, now=None):
    """Step 1 返回 skip 后的 20~30 分钟短退避是否仍在生效（不消耗 3 小时大冷却）。"""
    if not isinstance(state, dict):
        return False
    until = state.get('skip_backoff_until')
    if until is None:
        return False
    now = now or datetime.now()
    return now < until


def arm_skip_backoff(state, now=None, minutes=None):
    """Step 1 决定放弃打扰时设置 20~30 分钟短退避，不写 proactive_log，不耗大冷却。"""
    if not isinstance(state, dict):
        return None
    now = now or datetime.now()
    mins = int(minutes) if minutes is not None else random.randint(20, 30)
    mins = max(1, mins)
    until = now + timedelta(minutes=mins)
    state['skip_backoff_until'] = until
    return until


def plan_proactive_topic(conn, client, conf, data_dir=None, kind='gap',
                         label='', extra_hint='', now=None, timeout=10):
    """主动消息二次思考 · Step 1（纯内存轻量选材与决策，绝不写 messages / proactive_log）。

    返回：
    - {'action': 'send', 'angle': '唯一切入点', 'thought_id': '命中的念头id或空'}
    - {'action': 'skip', 'reason': '...'}（无话可聊，调用方应施加 20~30 分钟短退避）
    - None（开关关闭/无客户端/超时或异常 -> 调用方静默降级走原单步生成逻辑）
    """
    if kind == 'clock' or not is_two_step_enabled(conf):
        return None
    if not client or not hasattr(client, '_post'):
        return None
    now = now or datetime.now()

    materials = []
    materials.append('当前时段：%s（%s）' % (_period(now), now.strftime('%Y-%m-%d %H:%M')))
    try:
        loop_lines, _ranked_loops, thoughts = _rank_open_loops(
            conn, data_dir=data_dir, conf=conf, now=now, top_k=5)
    except Exception:
        loop_lines, _ranked_loops, thoughts = [], [], []
    if loop_lines:
        materials.append('当前待回访/挂心事项（按紧迫度排序）：\n' + '\n'.join(loop_lines))
    if data_dir:
        try:
            br = space_mod.browsing_context_line(data_dir, conf, now=now)
            if br:
                materials.append(br)
        except Exception:
            pass
        try:
            tk = space_mod.tasks_context_line(data_dir, conf, now=now)
            if tk:
                materials.append(tk)
        except Exception:
            pass
        try:
            w_line = weather_mod.proactive_bg_line(data_dir, conf)
            if w_line:
                materials.append(w_line)
        except Exception:
            pass
        try:
            ev_lite = evolve_mod.render_block(data_dir, conf, tier='lite')
            if ev_lite:
                materials.append(ev_lite)
        except Exception:
            pass
    if conn is not None:
        try:
            out_rows = conn.execute(
                "SELECT ts, content FROM episodic_memories "
                "WHERE superseded_by IS NULL AND source = 'outing' "
                "ORDER BY ts DESC LIMIT 2"
            ).fetchall()
            if out_rows:
                materials.append('最近外出记忆：' + '；'.join(
                    '%s(%s)' % (str(r['content'] or '')[:45], str(r['ts'] or '')[:10])
                    for r in out_rows
                ))
        except Exception:
            pass
        try:
            stfu = solitary_mod.build_stfu_note(conn, now=now)
            if stfu:
                materials.append('互动状态：' + stfu)
        except Exception:
            pass
    if extra_hint:
        materials.append('现场触发线索：' + str(extra_hint).strip()[:120])

    sys_prompt = (
        '你是江风发主动消息前的极简内心酝酿器（只做选材与判断是否值得打扰，不写完整回复）。\n'
        '请扫视下面的当下素材，选出最自然具体的 1 个切入点与语气；如果实在没什么可聊、强找话显得刻意，就返回 skip。\n'
        '严格只输出 JSON：\n'
        '{"action":"send或skip","angle":"选定的唯一切入点与简短语气(<=55字)","thought_id":"若切入点来自某条带[id]的念头则填该id，否则空串","reason":"仅skip时填简短原因"}'
    )
    user_prompt = '\n'.join(materials)
    model_name = getattr(client, 'chat_model', '') or ''
    try:
        raw = client._post({
            'messages': [
                {'role': 'system', 'content': sys_prompt},
                {'role': 'user', 'content': user_prompt},
            ],
            'temperature': 0.3,
            'max_tokens': 180,
            'response_format': {'type': 'json_object'},
            'thinking': {'type': 'disabled'},
        }, model_name, timeout=timeout, retry=0)
    except Exception:
        return None
    if not raw:
        return None
    data = io_util.extract_json_obj(raw)
    if not isinstance(data, dict):
        return None
    act = str(data.get('action') or '').strip().lower()
    if act == 'skip':
        return {
            'action': 'skip',
            'reason': str(data.get('reason') or data.get('angle') or '没话可聊').strip()[:60],
        }
    if act != 'send':
        return None
    angle = str(data.get('angle') or '').strip()[:80]
    if not angle:
        return None
    tid = str(data.get('thought_id') or '').strip().strip('[]')
    valid_tids = {str(t.get('id') or '').strip() for t in thoughts if isinstance(t, dict) and t.get('id')}
    if tid and tid not in valid_tids:
        tid = ''
    # 若模型没填 thought_id，尝试按内容重合自动关联对应 pending_thoughts 以便发送后消费
    if not tid and thoughts:
        for t in thoughts:
            t_txt = str(t.get('text') or '')
            if t_txt and (t_txt[:10] in angle or len(_bigrams(t_txt) & _bigrams(angle)) >= 3):
                cand_tid = str(t.get('id') or '').strip()
                if cand_tid in valid_tids:
                    tid = cand_tid
                    break
    return {'action': 'send', 'angle': angle, 'thought_id': tid}


def generate(conn, client, conf, persona_text, kind, label, now=None,
             data_dir=None, extra_hint='', peek_image_data_url=None,
             peek_app='', allow_send_image=False, planned_angle=''):
    """生成一句主动消息，返回 (content, urge_report)。
    冲动起点+她此刻的状态/底色注入 prompt，模型自报 [urge:0.x]；
    urge_report 供调用方做 E1 门控（blocked→skip 落库）。
    支持可选 extra_hint（跨周小约定/刚退游戏接话）与 peek_image_data_url（10% 主动窥屏）。
    失败抛异常由调用方降级。"""
    now = now or datetime.now()
    hooks, used = _collect_hooks(conn)
    used_note = ''
    if used:
        used_note = ('- 这些最近已经主动提过，别再重复：%s'
                     % '；'.join(u[:18] for u in used[:3]))
    if kind == 'clock':
        if label == 'morning':
            gap_note_txt = '早上刚醒来（早安作息）'
        elif label == 'night':
            gap_note_txt = '晚上临睡前（晚安作息）'
        else:
            gap_note_txt = '到了 %s 的点' % label
    else:
        gap_note_txt = gap_note(conn, now)
    mood_block = ''
    if data_dir:
        try:
            lines = []
            imp = emotion.impression_lines(data_dir, conf)
            st = emotion.state_lines(data_dir, conf, now=now)
            if imp:
                lines.append(imp)
            if st:
                lines.append(st)
            if lines:
                mood_block = '她的状态（照着走，别解释原因）：\n' + \
                    '\n'.join(lines)
        except Exception:
            pass
        # 她自己的小兴趣（2026-11-13 v3）：gap 型注入分级块 + 强档开场预取（仅发送放行后再消费 48h 冷却，#90）
        opener_topic = ''
        try:
            if kind != 'clock':
                int_block = interests_mod.block(data_dir, conf, now=now)
                if int_block:
                    mood_block = (mood_block + '\n' + int_block) \
                        if mood_block else int_block
                opener, opener_topic = interests_mod.peek_strong_opener(
                    data_dir, conf, now=now)
                if opener:
                    mood_block = (mood_block + '\n' + opener) \
                        if mood_block else opener
        except Exception:
            opener_topic = ''
        # 她最近刷到的见闻（C 随手分享素材；share/all 挡注入）
        try:
            inj = conf.get('interests', {}).get('sights_inject', 'share')
            if inj in ('share', 'all'):
                s_line = interests_mod.sight_line(data_dir)
                if s_line:
                    mood_block = (mood_block + '\n' + s_line) if mood_block \
                        else s_line
        except Exception:
            pass
        # 当日生活线（2026-11-26 #8）：当前/刚完成时段的轻量素材（gap / clock 均适用）
        try:
            arc_hint = daily_arc_mod.proactive_hint(data_dir, conf, now=now)
            if arc_hint:
                mood_block = (mood_block + '\n' + arc_hint) if mood_block \
                    else arc_hint
        except Exception:
            pass
        # 当地实时天气（2026-11-28）：仅作轻背景，下雨或天冷可顺口叮嘱一句
        try:
            w_line = weather_mod.proactive_bg_line(data_dir, conf)
            if w_line:
                mood_block = (mood_block + '\n' + w_line) if mood_block \
                    else w_line
        except Exception:
            pass
        # 虚拟空间实时状态与晚安流水（2026-11-30）
        try:
            sp_hint = space_mod.proactive_hint(
                data_dir, conf, include_timeline=(label == 'night'), now=now)
            if sp_hint:
                mood_block = (mood_block + '\n' + sp_hint) if mood_block \
                    else sp_hint
            if kind != 'clock':
                mw_hint = space_mod.low_wallet_hint(data_dir, conf, now=now)
                if mw_hint:
                    mood_block = (mood_block + '\n' + mw_hint) if mood_block \
                        else mw_hint
        except Exception:
            pass
    if extra_hint:
        mood_block = (mood_block + '\n' + extra_hint) if mood_block else extra_hint
    try:
        stfu_note = solitary_mod.build_stfu_note(conn, now=now)
        if stfu_note:
            mood_block = (mood_block + '\n' + stfu_note) if mood_block else stfu_note
    except Exception:
        pass
    if planned_angle:
        angle_line = '本次酝酿选定的唯一切入点（请围绕它用江风自然口吻说 1~2 句，不要生硬拼接其他无关素材）：%s' % str(planned_angle).strip()[:100]
        mood_block = (mood_block + '\n' + angle_line) if mood_block else angle_line
    base = urge_base_for(conf, kind)
    extra = ('\n这次的冲动起点 %.2f（%s），以此为基准自报。'
             % (base, _URGE_WHY.get(kind, '该找找他了')))
    # 今天已聊过的话题（2026-11-05：防"醒了没"重复问候——
    # 他今天开过口，状态已知，让她接今天的话头而不是照模板问）
    today_note = ''
    try:
        t0 = now.strftime('%Y-%m-%d 00:00:00')
        rows = conn.execute(
            "SELECT content FROM messages WHERE role='user' AND ts >= ? "
            "ORDER BY id DESC LIMIT 3", (t0,)).fetchall()
        if rows:
            said = '；'.join((r['content'] or '')[:20]
                             for r in reversed(rows))
            today_note = ('他今天已经说过：%s（今天你们聊过了，状态已知'
                          '——别再问醒了吗/吃了吗这种，接今天的话头）'
                          % said)
    except Exception:
        today_note = ''
    # 近况快照（2026-11-11）：最近 48h 双方原话，未蒸馏也算——
    # 修"旧计划当进行中"的时序错乱（详 _recent_snapshot docstring）
    snapshot_block = _recent_snapshot(conn, now)
    prompt = GEN_PROMPT.format(
        period=_period(now), now=now.strftime('%m-%d %H:%M'),
        hooks=hooks, used_note=used_note, gap_note=gap_note_txt,
        mood_block=mood_block + extra, today_note=today_note,
        snapshot_block=snapshot_block)
    if allow_send_image:
        prompt += (
            '\n\n# 随手拍分享（可选，不强求）\n'
            '这次空间高光事件很适合顺手拍一张照发给他。如果你想附带一张画面，'
            '在回复末尾（[urge:0.x] 之前）加上 [send_image]具体清晰的画面描述[/send_image]；'
            '纯文字就够的话可以不加。'
        )

    sys_persona = persona_text
    if data_dir:
        try:
            ev_full = evolve_mod.render_block(data_dir, conf, tier='full')
            if ev_full:
                sys_persona = ((sys_persona or '') + '\n\n' + ev_full) if sys_persona else ev_full
        except Exception:
            pass

    content = ''
    if peek_image_data_url and vision_mod.is_enabled(conf):
        app_note = ('（他此刻正开着 %s）' % peek_app) if peek_app else ''
        peek_prompt = (
            prompt
            + '\n\n# 悄悄瞄了一眼他的屏幕（仅本轮有效）\n'
            + '你刚才忍不住顺着桌宠探头瞄了一眼他此刻的电脑画面' + app_note
            + '。直接就画面里具体有趣、离谱或正在忙的内容，用你自己的口吻自然说 1~2 句简短吐槽或搭话'
            + '（别说"我看到图片里"这类机械开场，也别显得像监控，保持随口一瞄的轻松感；末尾照常保留 [urge:0.x]）。'
        )
        try:
            content = vision_mod.chat_stream(
                conf,
                [
                    {'role': 'system', 'content': sys_persona},
                    {'role': 'user', 'content': peek_prompt},
                ],
                peek_image_data_url,
                on_chunk=None,
            )
            content, _note = vision_mod.split_img_note(content)
        except Exception:
            content = ''

    if not content:
        content = client._post({
            'messages': [
                {'role': 'system', 'content': sys_persona},
                {'role': 'user', 'content': prompt},
            ],
            'temperature': 0.6,
            'thinking': {'type': 'disabled'},
        }, client.chat_model)
    content = content.strip()
    report = None
    m = _URGE_RE.search(content)
    if m:
        try:
            report = float(m.group(1))
        except ValueError:
            report = None
        content = (_URGE_RE.sub('', content, count=1)).strip()
    content = sanitize_proactive_content(
        content, data_dir=data_dir, context_label='主动消息(%s)' % (label or kind))
    # 仅在 LLM 生成非空且通过欲望阈值放行后，才写盘消耗 48h 兴趣开场冷却（#90）
    if data_dir and content and not urge_blocked(conf, kind, report):
        try:
            if 'opener_topic' in locals() and opener_topic:
                interests_mod.mark_strong_opener_pushed(data_dir, opener_topic, now=now)
        except Exception:
            pass
    return content, report


_PROACTIVE_INNER_BLOCK_RE = re.compile(r'\[inner\](.*?)\[/inner\]', re.S | re.I)
_PROACTIVE_INNER_TAIL_RE = re.compile(r'\[inner\](.*)$', re.S | re.I)
_PROACTIVE_STATE_BLOCK_RE = re.compile(r'\[state_update\](.*?)\[/state_update\]', re.S | re.I)
_PROACTIVE_STATE_TAIL_RE = re.compile(r'\[state_update\](.*)$', re.S | re.I)
_PROACTIVE_INLINE_TAG_RE = re.compile(
    r'\[emotion:[a-zA-Z_]+\]|\[noreply\]|\[refuse\]|\[img:[A-Za-z0-9._-]+\]',
    re.I,
)


def sanitize_proactive_content(raw, data_dir=None, context_label='主动消息'):
    """清洗主动消息里的内部标签，防止 [inner]/[emotion]/[state_update] 等漏进可见对话。

    保留 [send_image]...[/send_image] 供调用方解析配图；提取到的 [inner] 静默写入 inner_log.txt。
    """
    text = str(raw or '').strip()
    if not text:
        return ''
    text = _URGE_RE.sub('', text).strip()

    # 先暂存 [send_image]，避免未闭合 [inner] 吞掉后面的发图指令
    text, send_img_prompt = image_gen_mod.split_send_image(text)
    text, _send_svg_prompt = image_gen_mod.split_send_svg(text)

    # 剥离 [state_update]（含未闭合尾块）
    text = _PROACTIVE_STATE_BLOCK_RE.sub('', text)
    m_su = _PROACTIVE_STATE_TAIL_RE.search(text)
    if m_su:
        text = text[:m_su.start()]

    # 剥离 [inner]（闭合优先，无闭合则从 [inner] 起至末尾全算心声）
    inner_parts = _PROACTIVE_INNER_BLOCK_RE.findall(text)
    text = _PROACTIVE_INNER_BLOCK_RE.sub('', text)
    m_in = _PROACTIVE_INNER_TAIL_RE.search(text)
    if m_in:
        inner_parts.append(m_in.group(1))
        text = text[:m_in.start()]
    inner_text = '\n'.join(p.strip() for p in inner_parts if p and p.strip()).strip()
    if inner_text and data_dir:
        try:
            from . import io_util
            logger = io_util.get_inner_logger(data_dir)
            logger.info(
                '%s → 她心里：%s',
                str(context_label or '主动消息')[:40],
                inner_text.replace('\n', ' ')[:400],
            )
        except Exception:
            pass

    # 剥离 [img_note] 及零散行内控制标签
    text, _note = vision_mod.split_img_note(text)
    text = _PROACTIVE_INLINE_TAG_RE.sub('', text).strip()

    if send_img_prompt:
        if text:
            text = '%s\n[send_image]%s[/send_image]' % (text, send_img_prompt)
        else:
            text = '[send_image]%s[/send_image]' % send_img_prompt
    return text.strip()
