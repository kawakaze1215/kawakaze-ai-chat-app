# -*- coding: utf-8 -*-
"""极简一起听歌与循环曲轻记忆（2026-11-28 #4）。

设计铁律：
- 100% 纯 Win32 ctypes EnumWindows 读音乐播放器窗口标题（零外部进程、零闪黑框、不录音频）；
- 没放歌时严格返回 ''，零 Prompt 噪音、零额外负担；
- 只沉淀真正单曲循环 / 重复听 ≥ 3 次的歌进 data/music_taste.json（上限 20 首，不污染主记忆库）。
"""
from collections import OrderedDict
import ctypes
import ctypes.wintypes as wt
import json
import os
import threading
import time
import uuid
from datetime import datetime

from . import io_util

_MAX_SESSION_COUNTS = 200
_WIN32_LOCK = threading.Lock()
_WIN32_CACHE = None


def _get_win32():
    """私有 WinDLL 实例并一次性声明完整 64 位签名，杜绝全局 windll 多线程互踩。"""
    global _WIN32_CACHE
    if _WIN32_CACHE is not None:
        return _WIN32_CACHE
    with _WIN32_LOCK:
        if _WIN32_CACHE is not None:
            return _WIN32_CACHE
        k32 = ctypes.WinDLL('kernel32', use_last_error=True)
        u32 = ctypes.WinDLL('user32', use_last_error=True)
        k32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
        k32.OpenProcess.restype = wt.HANDLE
        k32.QueryFullProcessImageNameW.argtypes = [
            wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)]
        k32.QueryFullProcessImageNameW.restype = wt.BOOL
        k32.CloseHandle.argtypes = [wt.HANDLE]
        k32.CloseHandle.restype = wt.BOOL

        u32.IsWindowVisible.argtypes = [wt.HWND]
        u32.IsWindowVisible.restype = wt.BOOL
        u32.GetWindowTextLengthW.argtypes = [wt.HWND]
        u32.GetWindowTextLengthW.restype = ctypes.c_int
        u32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
        u32.GetWindowThreadProcessId.restype = wt.DWORD
        u32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
        u32.GetWindowTextW.restype = ctypes.c_int
        u32.EnumWindows.argtypes = [ctypes.c_void_p, wt.LPARAM]
        u32.EnumWindows.restype = wt.BOOL

        _WIN32_CACHE = (k32, u32)
        return _WIN32_CACHE

_PLAYER_EXES = {
    'cloudmusic.exe': '网易云音乐',
    'qqmusic.exe': 'QQ音乐',
    'spotify.exe': 'Spotify',
    'lx-music-desktop.exe': '洛雪音乐',
    'foobar2000.exe': 'foobar2000',
    'applemusic.exe': 'Apple Music',
    'kugou.exe': '酷狗音乐',
}

_IDLE_TITLES = frozenset({
    '', '网易云音乐', 'cloudmusic', 'qq音乐', 'spotify', 'spotify free', 'spotify premium',
    '洛雪音乐助手', 'lx music', 'foobar2000', 'apple music', '酷狗音乐',
    '桌面歌词', '迷你模式', 'mini', 'msctfime ui', 'default ime',
    'gdi+ window', 'chrome legacy window',
})

_SUFFIXES = (
    ' - 网易云音乐', ' - QQ音乐', ' - 洛雪音乐助手', ' - 酷狗音乐',
    ' - foobar2000', ' | Spotify',
)

_SMTC_PLAYERS = (
    ('cloudmusic', '网易云音乐'),
    ('qqmusic', 'QQ音乐'),
    ('spotify', 'Spotify'),
    ('lx-music', '洛雪音乐'),
    ('lxmusic', '洛雪音乐'),
    ('foobar2000', 'foobar2000'),
    ('applemusic', 'Apple Music'),
    ('kugou', '酷狗音乐'),
    ('msedge', '浏览器'),
    ('chrome', '浏览器'),
    ('firefox', '浏览器'),
    ('brave', '浏览器'),
    ('arc', '浏览器'),
)

_SMTC_LOCK = threading.Lock()
_SMTC_CACHE = None


class _WinRTGUID(ctypes.Structure):
    _fields_ = [
        ('Data1', wt.DWORD),
        ('Data2', wt.WORD),
        ('Data3', wt.WORD),
        ('Data4', ctypes.c_ubyte * 8),
    ]


def _make_guid(s):
    g = _WinRTGUID()
    ctypes.memmove(ctypes.byref(g), uuid.UUID(s).bytes_le, 16)
    return g


def _get_combase():
    global _SMTC_CACHE
    if _SMTC_CACHE is not None:
        return _SMTC_CACHE
    with _SMTC_LOCK:
        if _SMTC_CACHE is not None:
            return _SMTC_CACHE
        cb = ctypes.WinDLL('combase')
        cb.WindowsCreateString.argtypes = [wt.LPCWSTR, wt.UINT, ctypes.POINTER(ctypes.c_void_p)]
        cb.WindowsCreateString.restype = ctypes.c_long
        cb.WindowsDeleteString.argtypes = [ctypes.c_void_p]
        cb.WindowsDeleteString.restype = ctypes.c_long
        cb.WindowsGetStringRawBuffer.argtypes = [ctypes.c_void_p, ctypes.POINTER(wt.UINT)]
        cb.WindowsGetStringRawBuffer.restype = wt.LPCWSTR
        cb.RoInitialize.argtypes = [ctypes.c_int]
        cb.RoInitialize.restype = ctypes.c_long
        cb.RoGetActivationFactory.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(_WinRTGUID), ctypes.POINTER(ctypes.c_void_p),
        ]
        cb.RoGetActivationFactory.restype = ctypes.c_long
        _SMTC_CACHE = (
            cb,
            _make_guid('{00000036-0000-0000-C000-000000000046}'),  # IAsyncInfo
            _make_guid('{2050C4EE-11A0-57DE-AED7-C97C70338245}'),  # SMTC SessionManagerStatics
        )
        return _SMTC_CACHE


def _smtc_vcall(ptr, idx, restype, *argtypes):
    vtbl = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    return ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(vtbl[idx])


def _smtc_release(ptr):
    if ptr and getattr(ptr, 'value', ptr):
        try:
            _smtc_vcall(ptr, 2, ctypes.c_ulong)(ptr)
        except Exception:
            pass


def _smtc_hstr_to_py(cb, h):
    if not h or not getattr(h, 'value', h):
        return ''
    try:
        ln = wt.UINT(0)
        buf = cb.WindowsGetStringRawBuffer(h, ctypes.byref(ln))
        return str(buf or '')
    finally:
        try:
            cb.WindowsDeleteString(h)
        except Exception:
            pass


def _smtc_wait_async(op_ptr, iid_async_info, timeout_s=0.35):
    if not op_ptr or not getattr(op_ptr, 'value', op_ptr):
        return None
    ai = ctypes.c_void_p()
    try:
        hr_qi = _smtc_vcall(
            op_ptr, 0, ctypes.c_long,
            ctypes.POINTER(_WinRTGUID), ctypes.POINTER(ctypes.c_void_p),
        )(op_ptr, ctypes.byref(iid_async_info), ctypes.byref(ai))
        if hr_qi != 0 or not ai.value:
            return None
        get_st = _smtc_vcall(ai, 7, ctypes.c_long, ctypes.POINTER(ctypes.c_int))
        st = ctypes.c_int(-1)
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if get_st(ai, ctypes.byref(st)) != 0:
                return None
            if st.value != 0:
                break
            time.sleep(0.005)
        if st.value != 1:
            return None
        res = ctypes.c_void_p()
        hr_r = _smtc_vcall(op_ptr, 8, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(op_ptr, ctypes.byref(res))
        return res if (hr_r == 0 and res.value) else None
    finally:
        _smtc_release(ai)


def _smtc_player_name(app_id):
    low = str(app_id or '').strip().lower()
    for key, label in _SMTC_PLAYERS:
        if key in low:
            return label
    return ''


def _smtc_read_session(cb, iid_async_info, sess):
    if not sess or not getattr(sess, 'value', sess):
        return None
    pb = ctypes.c_void_p()
    op_m = ctypes.c_void_p()
    props = None
    try:
        if _smtc_vcall(sess, 9, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(sess, ctypes.byref(pb)) != 0 or not pb.value:
            return None
        pstatus = ctypes.c_int(-1)
        hr_ps = _smtc_vcall(pb, 7, ctypes.c_long, ctypes.POINTER(ctypes.c_int))(pb, ctypes.byref(pstatus))
        if hr_ps != 0 or pstatus.value != 4:  # 4 = Playing（暂停/停止不误报）
            return None
        app_h = ctypes.c_void_p()
        _smtc_vcall(sess, 6, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(sess, ctypes.byref(app_h))
        player = _smtc_player_name(_smtc_hstr_to_py(cb, app_h))
        if _smtc_vcall(sess, 7, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(sess, ctypes.byref(op_m)) != 0 or not op_m.value:
            return None
        props = _smtc_wait_async(op_m, iid_async_info)
        if not props:
            return None
        th = ctypes.c_void_p()
        ah = ctypes.c_void_p()
        albh = ctypes.c_void_p()
        _smtc_vcall(props, 6, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(props, ctypes.byref(th))
        _smtc_vcall(props, 9, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(props, ctypes.byref(ah))
        title = io_util.strip_control_tags(_smtc_hstr_to_py(cb, th)).strip()
        artist = io_util.strip_control_tags(_smtc_hstr_to_py(cb, ah)).strip()
        if not artist:
            _smtc_vcall(props, 8, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(props, ctypes.byref(albh))
            artist = io_util.strip_control_tags(_smtc_hstr_to_py(cb, albh)).strip()
        if not title:
            return None
        if not artist:
            parsed = parse_track_title(title, player)
            if parsed:
                title, artist = parsed
        return {'title': title[:60], 'artist': artist[:40], 'player': player}
    finally:
        _smtc_release(props)
        _smtc_release(op_m)
        _smtc_release(pb)


def _detect_playing_smtc():
    """纯 ctypes 调 WinRT SMTC 读系统正在播放的媒体（支持托盘最小化、网易云3.x、网页放歌）。"""
    if os.name != 'nt':
        return None
    factory = ctypes.c_void_p()
    op = ctypes.c_void_p()
    mgr = None
    sess_cur = ctypes.c_void_p()
    vec = ctypes.c_void_p()
    cname = ctypes.c_void_p()
    try:
        cb, iid_ai, iid_mgr = _get_combase()
        cb.RoInitialize(1)  # 若本线程已是 STA 则返回 RPC_E_CHANGED_MODE，同样可继续调用
        cls_name = 'Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager'
        if cb.WindowsCreateString(cls_name, len(cls_name), ctypes.byref(cname)) != 0:
            return None
        if cb.RoGetActivationFactory(cname, ctypes.byref(iid_mgr), ctypes.byref(factory)) != 0 or not factory.value:
            return None
        if _smtc_vcall(factory, 6, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(factory, ctypes.byref(op)) != 0 or not op.value:
            return None
        mgr = _smtc_wait_async(op, iid_ai)
        if not mgr:
            return None
        if _smtc_vcall(mgr, 6, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(mgr, ctypes.byref(sess_cur)) == 0 and sess_cur.value:
            hit = _smtc_read_session(cb, iid_ai, sess_cur)
            if hit:
                return hit
        if _smtc_vcall(mgr, 7, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(mgr, ctypes.byref(vec)) == 0 and vec.value:
            sz = wt.UINT(0)
            if _smtc_vcall(vec, 7, ctypes.c_long, ctypes.POINTER(wt.UINT))(vec, ctypes.byref(sz)) == 0:
                for i in range(min(int(sz.value), 12)):
                    s_i = ctypes.c_void_p()
                    if _smtc_vcall(vec, 6, ctypes.c_long, wt.UINT, ctypes.POINTER(ctypes.c_void_p))(vec, i, ctypes.byref(s_i)) == 0 and s_i.value:
                        try:
                            hit = _smtc_read_session(cb, iid_ai, s_i)
                            if hit:
                                return hit
                        finally:
                            _smtc_release(s_i)
        return None
    except Exception:
        return None
    finally:
        _smtc_release(vec)
        _smtc_release(sess_cur)
        _smtc_release(mgr)
        _smtc_release(op)
        _smtc_release(factory)
        if cname and cname.value:
            try:
                _get_combase()[0].WindowsDeleteString(cname)
            except Exception:
                pass


def is_enabled(conf):
    return bool(((conf or {}).get('media') or {}).get('on', True))


def parse_track_title(raw_title, player_name=''):
    """把常见播放器窗口标题解析为 (title, artist)；空闲/无效标题返回 None。"""
    s = str(raw_title or '').strip()
    if not s or s.lower() in _IDLE_TITLES:
        return None
    for suf in _SUFFIXES:
        if s.endswith(suf):
            s = s[:-len(suf)].strip()
    if not s or s.lower() in _IDLE_TITLES:
        return None
    # 常见格式："歌名 - 歌手" 或 "歌手 - 歌名"（保留原序，统一拆两段）
    for sep in (' - ', ' — ', ' – '):
        if sep in s:
            left, right = s.split(sep, 1)
            left, right = left.strip(), right.strip()
            if left and right:
                return left[:60], right[:40]
    # 仅歌名且非纯播放器名
    if len(s) >= 2 and s != player_name:
        return s[:60], ''
    return None


def _pid_exe_lower(pid):
    if os.name != 'nt' or not pid:
        return ''
    k32, _ = _get_win32()
    h = k32.OpenProcess(0x1000, False, int(pid))
    if not h:
        return ''
    try:
        buf = ctypes.create_unicode_buffer(512)
        sz = wt.DWORD(len(buf))
        if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(sz)):
            return os.path.basename(buf.value).lower()
    except Exception:
        pass
    finally:
        k32.CloseHandle(h)
    return ''


def _detect_playing_windows():
    """Win32 枚举音乐播放器窗口标题（可见窗口优先，兜底缩到系统托盘的隐藏窗口）。"""
    if os.name != 'nt':
        return None
    try:
        _, u32 = _get_win32()
        visible_hits = []
        hidden_hits = []

        @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
        def _cb(hwnd, _lp):
            tlen = u32.GetWindowTextLengthW(hwnd)
            if tlen <= 1 or tlen > 240:
                return True
            pid = wt.DWORD(0)
            u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            exe = _pid_exe_lower(pid.value)
            player = _PLAYER_EXES.get(exe)
            if not player:
                return True
            buf = ctypes.create_unicode_buffer(tlen + 2)
            u32.GetWindowTextW(hwnd, buf, len(buf))
            parsed = parse_track_title(buf.value, player)
            if parsed:
                rec = {
                    'title': io_util.strip_control_tags(parsed[0]),
                    'artist': io_util.strip_control_tags(parsed[1]),
                    'player': player,
                }
                if u32.IsWindowVisible(hwnd):
                    visible_hits.append(rec)
                    return False  # 找到可见播放窗口直接返回
                hidden_hits.append(rec)
            return True

        u32.EnumWindows(_cb, 0)
        if visible_hits:
            return visible_hits[0]
        return hidden_hits[0] if hidden_hits else None
    except Exception:
        return None


def detect_playing():
    """优先读 Windows SMTC 媒体中心（支持托盘/网易云3.x/网页），兜底枚举播放器窗口标题。"""
    if os.name != 'nt':
        return None
    smtc = _detect_playing_smtc()
    if smtc:
        return smtc
    return _detect_playing_windows()


# ---------- 循环曲轻记忆（data/music_taste.json） ----------

def _taste_path(data_dir):
    return os.path.join(data_dir, 'music_taste.json')


def read_taste(data_dir):
    if not data_dir:
        return []
    p = _taste_path(data_dir)
    if not os.path.isfile(p):
        return []
    try:
        with open(p, encoding='utf-8') as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _atomic_write_json(path, obj):
    try:
        io_util.atomic_write_json(path, obj)
    except Exception:
        pass


def _track_key(title, artist):
    return (str(title or '').strip().lower(), str(artist or '').strip().lower())


class MediaWatcher:
    """记录当前正在播放的歌（线程安全 + 有界淘汰），并在单曲循环/复播 >= 3 次时静默沉淀到 music_taste.json。"""

    def __init__(self, max_session_counts=_MAX_SESSION_COUNTS):
        self._lock = threading.Lock()
        self._max_session_counts = max(1, int(max_session_counts))
        self._session_day = ''
        self._cur = None               # {'title','artist','player'}
        self._cur_since = None
        self._last_count_at = None
        self._last_probe_ts = 0.0
        self._session_counts = OrderedDict()  # (title_low, artist_low) -> int

    def _bump_count_unlocked(self, key, day_str):
        if self._session_day != day_str:
            self._session_counts.clear()
            self._session_day = day_str
        cnt = self._session_counts.get(key, 0) + 1
        self._session_counts[key] = cnt
        self._session_counts.move_to_end(key)
        while len(self._session_counts) > self._max_session_counts:
            self._session_counts.popitem(last=False)
        return cnt

    def tick(self, data_dir, conf=None, now=None, playing_override=None):
        now = now or datetime.now()
        if not is_enabled(conf):
            with self._lock:
                self._cur = None
            return None
        mconf = (conf or {}).get('media') or {}
        try:
            threshold = max(2, int(mconf.get('repeat_threshold', 3) or 3))
        except (TypeError, ValueError):
            threshold = 3

        cur = playing_override if playing_override is not None else detect_playing()
        with self._lock:
            self._last_probe_ts = time.monotonic()
        if not cur:
            with self._lock:
                self._cur = None
                self._cur_since = None
                self._last_count_at = None
            return None

        key = _track_key(cur.get('title'), cur.get('artist'))
        day_str = now.strftime('%Y-%m-%d')
        inc = False
        cnt = 0
        cur_copy = None
        with self._lock:
            prev_key = _track_key(self._cur.get('title'), self._cur.get('artist')) if self._cur else None
            if key != prev_key:
                # 切到这首歌（含切回来复听）
                self._cur = dict(cur)
                self._cur_since = now
                self._last_count_at = now
                cnt = self._bump_count_unlocked(key, day_str)
                inc = True
            else:
                # 同一首歌连续播：每满 4 分钟视为单曲循环 +1 次
                if self._last_count_at and (now - self._last_count_at).total_seconds() >= 240:
                    self._last_count_at = now
                    cnt = self._bump_count_unlocked(key, day_str)
                    inc = True
                else:
                    cnt = self._session_counts.get(key, 0)
            cur_copy = dict(self._cur) if self._cur else None

        if inc and cnt >= threshold and data_dir:
            self._persist_taste(data_dir, cur, cnt, now)
        return cur_copy

    def _persist_taste(self, data_dir, cur, session_cnt, now):
        with self._lock:
            items = read_taste(data_dir)
            key = _track_key(cur.get('title'), cur.get('artist'))
            ts = now.strftime('%Y-%m-%d %H:%M')
            hit = None
            for it in items:
                if _track_key(it.get('title'), it.get('artist')) == key:
                    hit = it
                    break
            if hit is not None:
                hit['count'] = max(int(hit.get('count') or 0) + 1, session_cnt)
                hit['last_ts'] = ts
            else:
                items.append({
                    'title': cur.get('title', ''),
                    'artist': cur.get('artist', ''),
                    'count': session_cnt,
                    'last_ts': ts,
                })
            items.sort(key=lambda x: (int(x.get('count') or 0), str(x.get('last_ts') or '')), reverse=True)
            _atomic_write_json(_taste_path(data_dir), items[:20])

    def context_line(self, data_dir, conf=None):
        """仅此刻正在放歌时注入极简半句；对话前若距上次探测 >= 3s 自动现抓一次。"""
        if not is_enabled(conf):
            return ''
        with self._lock:
            stale = (time.monotonic() - self._last_probe_ts) >= 3.0
        if stale:
            try:
                self.tick(data_dir, conf)
            except Exception:
                pass
        with self._lock:
            cur = dict(self._cur) if self._cur else None
        if not cur:
            return ''
        title = cur.get('title') or ''
        artist = cur.get('artist') or ''
        if not title:
            return ''
        label = '《%s》- %s' % (title, artist) if artist else '《%s》' % title
        # 若已在常听记忆中，轻带一句
        fav = False
        key = _track_key(title, artist)
        for it in read_taste(data_dir):
            if _track_key(it.get('title'), it.get('artist')) == key and int(it.get('count') or 0) >= 3:
                fav = True
                break
        tail = '（他最近循环过好几遍）' if fav else ''
        return '他电脑正放着：%s%s（仅作背景，聊到歌或合适时才提）' % (label, tail)
