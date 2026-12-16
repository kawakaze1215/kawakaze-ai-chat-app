# -*- coding: utf-8 -*-
"""轻量前台白名单感知 + 内存即焚窗口截屏（2026-11-28 #3 & #1 安全门卫）。

核心铁律：
1. 100% 纯本地 Win32 ctypes 读取，零外部控制台命令（绝不闪黑窗）；
2. 硬件级隐私黑名单（微信/QQ/浏览器/密码管理器/终端/文件管理器等），即使配置文件误写
   白名单也绝对拦截主动窥屏；
3. 主动窥屏截屏纯内存处理（PIL.ImageGrab 或 Win32 GDI BitBlt -> BytesIO -> base64），
   绝不向磁盘写入任何图片文件；
4. 任何 Win32 / 截屏异常一律静默降级返回 None/False，绝不阻塞聊天或心跳。
"""
import base64
import ctypes
import ctypes.wintypes as wt
import io
import os
import time
from datetime import datetime

# 硬件级隐私黑名单：主动窥屏与自动背景注入一律禁止（进程名小写）
HARD_BLACKLIST = frozenset({
    'wechat.exe', 'weixin.exe', 'wechatappex.exe', 'qq.exe', 'tim.exe',
    'telegram.exe', 'discord.exe', 'dingtalk.exe', 'feishu.exe', 'lark.exe',
    'chrome.exe', 'msedge.exe', 'firefox.exe', 'brave.exe', 'opera.exe',
    '360se.exe', '360chrome.exe', 'quark.exe', 'safari.exe', 'arc.exe',
    'explorer.exe', 'searchhost.exe', 'shellexperiencehost.exe',
    '1password.exe', 'keepass.exe', 'keepassxc.exe', 'bitwarden.exe',
    'mstsc.exe', 'cmd.exe', 'powershell.exe', 'pwsh.exe',
    'windowsterminal.exe', 'taskmgr.exe', 'regedit.exe',
    'kawakaze.exe', 'electron.exe', 'core_daemon.exe',
})

# 默认安全白名单：仅包含绘图/创作与游戏软件（移除 IDE 与办公文档软件，防止源码/密钥/隐私文档泄露）
DEFAULT_WHITELIST = {
    'krita.exe': ('Krita', 'creative'),
    'photoshop.exe': ('Photoshop', 'creative'),
    'clipstudiopaint.exe': ('CSP', 'creative'),
    'aseprite.exe': ('Aseprite', 'creative'),
    'blender.exe': ('Blender', 'creative'),
    'victoria3.exe': ('维多利亚3', 'game'),
    'eu5.exe': ('欧陆风云5', 'game'),
    'eu4.exe': ('欧陆风云4', 'game'),
    'valorant-win64-shipping.exe': ('无畏契约', 'game'),
    'valorant.exe': ('无畏契约', 'game'),
}


def is_enabled(conf):
    return bool(((conf or {}).get('presence') or {}).get('on', True))


def is_blacklisted_exe(exe_name):
    return str(exe_name or '').strip().lower() in HARD_BLACKLIST


def _effective_whitelist(conf):
    wl = dict(DEFAULT_WHITELIST)
    pconf = (conf or {}).get('presence') or {}
    extra = pconf.get('apps')
    if isinstance(extra, dict):
        for exe, val in extra.items():
            k = str(exe or '').strip().lower()
            if not k or k in HARD_BLACKLIST:
                continue
            if isinstance(val, (list, tuple)) and len(val) >= 2:
                wl[k] = (str(val[0]), str(val[1]))
            elif isinstance(val, str) and val.strip():
                wl[k] = (val.strip(), 'creative')
    return wl


# ---------- 纯 ctypes Win32 前台窗口读取 ----------

class _RECT(ctypes.Structure):
    _fields_ = [('left', wt.LONG), ('top', wt.LONG),
                ('right', wt.LONG), ('bottom', wt.LONG)]


class _MONITORINFO(ctypes.Structure):
    _fields_ = [('cbSize', wt.DWORD), ('rcMonitor', _RECT),
                ('rcWork', _RECT), ('dwFlags', wt.DWORD)]


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ('biSize', wt.DWORD),
        ('biWidth', wt.LONG),
        ('biHeight', wt.LONG),
        ('biPlanes', wt.WORD),
        ('biBitCount', wt.WORD),
        ('biCompression', wt.DWORD),
        ('biSizeImage', wt.DWORD),
        ('biXPelsPerMeter', wt.LONG),
        ('biYPelsPerMeter', wt.LONG),
        ('biClrUsed', wt.DWORD),
        ('biClrImportant', wt.DWORD),
    ]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [
        ('bmiHeader', _BITMAPINFOHEADER),
        ('bmiColors', wt.DWORD * 3),
    ]


_DPI_INITED = False
_WIN32_CACHE = None


def _ensure_dpi_aware(u32=None):
    global _DPI_INITED
    if _DPI_INITED or os.name != 'nt':
        return
    _DPI_INITED = True
    try:
        lib = u32 or ctypes.WinDLL('user32', use_last_error=True)
        lib.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        lib.SetProcessDpiAwarenessContext.restype = wt.BOOL
        # 防止 125%/150% 缩放屏下 GetWindowRect 与截屏物理像素错位
        lib.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            lib = u32 or ctypes.WinDLL('user32', use_last_error=True)
            lib.SetProcessDPIAware.argtypes = []
            lib.SetProcessDPIAware.restype = wt.BOOL
            lib.SetProcessDPIAware()
        except Exception:
            pass


def _setup_win32():
    global _WIN32_CACHE
    if os.name != 'nt':
        return None, None
    if _WIN32_CACHE is not None:
        return _WIN32_CACHE[0], _WIN32_CACHE[1]
    u32 = ctypes.WinDLL('user32', use_last_error=True)
    k32 = ctypes.WinDLL('kernel32', use_last_error=True)
    g32 = ctypes.WinDLL('gdi32', use_last_error=True)
    _ensure_dpi_aware(u32)
    u32.GetForegroundWindow.argtypes = []
    u32.GetForegroundWindow.restype = wt.HWND
    u32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
    u32.GetWindowThreadProcessId.restype = wt.DWORD
    u32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
    u32.GetWindowTextW.restype = ctypes.c_int
    u32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(_RECT)]
    u32.GetWindowRect.restype = wt.BOOL
    u32.MonitorFromWindow.argtypes = [wt.HWND, wt.DWORD]
    u32.MonitorFromWindow.restype = wt.HMONITOR
    u32.GetMonitorInfoW.argtypes = [wt.HMONITOR, ctypes.POINTER(_MONITORINFO)]
    u32.GetMonitorInfoW.restype = wt.BOOL
    u32.GetWindowDC.argtypes = [wt.HWND]
    u32.GetWindowDC.restype = wt.HDC
    u32.ReleaseDC.argtypes = [wt.HWND, wt.HDC]
    u32.ReleaseDC.restype = ctypes.c_int
    u32.PrintWindow.argtypes = [wt.HWND, wt.HDC, wt.UINT]
    u32.PrintWindow.restype = wt.BOOL

    k32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    k32.OpenProcess.restype = wt.HANDLE
    k32.QueryFullProcessImageNameW.argtypes = [
        wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)]
    k32.QueryFullProcessImageNameW.restype = wt.BOOL
    k32.CloseHandle.argtypes = [wt.HANDLE]
    k32.CloseHandle.restype = wt.BOOL

    g32.CreateCompatibleDC.argtypes = [wt.HDC]
    g32.CreateCompatibleDC.restype = wt.HDC
    g32.CreateCompatibleBitmap.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int]
    g32.CreateCompatibleBitmap.restype = wt.HBITMAP
    g32.SelectObject.argtypes = [wt.HDC, wt.HGDIOBJ]
    g32.SelectObject.restype = wt.HGDIOBJ
    g32.GetDIBits.argtypes = [
        wt.HDC, wt.HBITMAP, wt.UINT, wt.UINT, ctypes.c_void_p,
        ctypes.POINTER(_BITMAPINFO), wt.UINT,
    ]
    g32.GetDIBits.restype = ctypes.c_int
    g32.DeleteObject.argtypes = [wt.HGDIOBJ]
    g32.DeleteObject.restype = wt.BOOL
    g32.DeleteDC.argtypes = [wt.HDC]
    g32.DeleteDC.restype = wt.BOOL

    _WIN32_CACHE = (u32, k32, g32)
    return u32, k32


def _exe_for_hwnd(hwnd):
    if os.name != 'nt' or not hwnd:
        return ''
    u32, _ = _setup_win32()
    pid = wt.DWORD(0)
    u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return _process_exe_name(pid.value)


def _capture_hwnd_printwindow(hwnd, w, h):
    """优先使用 Win32 PrintWindow(PW_RENDERFULLCONTENT) 仅抓取目标窗口自身表面，防止上方隐私弹窗被合成偷拍。"""
    if os.name != 'nt' or not hwnd or w <= 0 or h <= 0:
        return None
    from PIL import Image
    u32, _ = _setup_win32()
    g32 = _WIN32_CACHE[2]
    PW_RENDERFULLCONTENT = 0x2
    BI_RGB = 0
    DIB_RGB_COLORS = 0

    hdc_win = u32.GetWindowDC(hwnd)
    if not hdc_win:
        return None
    hdc_mem = None
    hbm = None
    old_obj = None
    try:
        hdc_mem = g32.CreateCompatibleDC(hdc_win)
        if not hdc_mem:
            return None
        hbm = g32.CreateCompatibleBitmap(hdc_win, w, h)
        if not hbm:
            return None
        old_obj = g32.SelectObject(hdc_mem, hbm)
        ok = u32.PrintWindow(hwnd, hdc_mem, PW_RENDERFULLCONTENT)
        if not ok:
            ok = u32.PrintWindow(hwnd, hdc_mem, 0)
        if not ok:
            return None

        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = w
        bmi.bmiHeader.biHeight = -h   # top-down DIB
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = BI_RGB

        buf = ctypes.create_string_buffer(w * h * 4)
        lines = g32.GetDIBits(hdc_mem, hbm, 0, h, buf, ctypes.byref(bmi), DIB_RGB_COLORS)
        if lines <= 0:
            return None
        im = Image.frombuffer('RGB', (w, h), buf.raw, 'raw', 'BGRX', 0, 1).copy()
        # 避免硬件加速窗口返回全黑帧时盲传黑图
        extrema = im.getextrema()
        if all(lo == 0 and hi == 0 for lo, hi in extrema):
            return None
        return im
    except Exception:
        return None
    finally:
        if hdc_mem and old_obj:
            try:
                g32.SelectObject(hdc_mem, old_obj)
            except Exception:
                pass
        if hbm:
            try:
                g32.DeleteObject(hbm)
            except Exception:
                pass
        if hdc_mem:
            try:
                g32.DeleteDC(hdc_mem)
            except Exception:
                pass
        try:
            u32.ReleaseDC(hwnd, hdc_win)
        except Exception:
            pass


def _process_exe_name(pid):
    if os.name != 'nt' or not pid:
        return ''
    _, k32 = _setup_win32()
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not h:
        return ''
    try:
        buf = ctypes.create_unicode_buffer(512)
        size = wt.DWORD(len(buf))
        if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return os.path.basename(buf.value).lower()
    except Exception:
        pass
    finally:
        k32.CloseHandle(h)
    return ''


def _window_rect(hwnd):
    if os.name != 'nt' or not hwnd:
        return None
    u32, _ = _setup_win32()
    r = _RECT()
    if not u32.GetWindowRect(hwnd, ctypes.byref(r)):
        return None
    return (int(r.left), int(r.top), int(r.right), int(r.bottom))


def _is_hwnd_fullscreen(hwnd, rect):
    if os.name != 'nt' or not hwnd or not rect:
        return False
    try:
        u32, _ = _setup_win32()
        MONITOR_DEFAULTTONEAREST = 2
        hmon = u32.MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST)
        if not hmon:
            return False
        mi = _MONITORINFO()
        mi.cbSize = ctypes.sizeof(_MONITORINFO)
        if not u32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
            return False
        m = mi.rcMonitor
        l, t, r, b = rect
        return (l <= m.left + 2 and t <= m.top + 2
                and r >= m.right - 2 and b >= m.bottom - 2)
    except Exception:
        return False


def get_foreground_info():
    """返回前台窗口信息字典，失败或非 Windows 返回 None。"""
    if os.name != 'nt':
        return None
    try:
        u32, _ = _setup_win32()
        hwnd = u32.GetForegroundWindow()
        if not hwnd:
            return None
        pid = wt.DWORD(0)
        u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        exe = _process_exe_name(pid.value)
        if not exe:
            return None
        tbuf = ctypes.create_unicode_buffer(256)
        u32.GetWindowTextW(hwnd, tbuf, len(tbuf))
        rect = _window_rect(hwnd)
        return {
            'hwnd': int(hwnd),
            'pid': int(pid.value),
            'exe': exe,
            'title': tbuf.value.strip(),
            'rect': rect,
            'is_fullscreen': _is_hwnd_fullscreen(hwnd, rect),
        }
    except Exception:
        return None


# ---------- 内存即焚窗口截屏 ----------

def _encode_pil_jpeg(im, max_side=1024, quality=82):
    if im.mode != 'RGB':
        im = im.convert('RGB')
    w, h = im.size
    if max(w, h) > max_side > 0:
        im.thumbnail((max_side, max_side))
    buf = io.BytesIO()
    im.save(buf, format='JPEG', quality=quality, optimize=True)
    return 'data:image/jpeg;base64,' + base64.b64encode(buf.getvalue()).decode('ascii')


def capture_active_window_jpeg(max_side=1024, hwnd=None, allow_fullscreen=True,
                               conf=None, require_whitelist=None):
    """截取指定/当前活动窗口并纯内存编码为 data:image/jpeg;base64,...（绝不写盘）。

    安全门卫：
    - 绝不允许 hwnd=None 绕过 HARD_BLACKLIST 与白名单校验；
    - 优先使用 Win32 PrintWindow(PW_RENDERFULLCONTENT) 仅抓取目标窗口表面（防弹窗合成偷拍）；
    - 截屏前后二次核对 GetForegroundWindow() == target_hwnd（焦点切换立即丢弃）。
    """
    if os.name != 'nt':
        return None
    try:
        u32, _ = _setup_win32()
        enforce_wl = (hwnd is None) if require_whitelist is None else bool(require_whitelist)
        if not hwnd:
            fg = get_foreground_info()
            if not fg:
                return None
            if not allow_fullscreen and fg.get('is_fullscreen'):
                return None
            hwnd = fg['hwnd']
            exe = str(fg.get('exe') or '').strip().lower()
            rect = fg.get('rect')
        else:
            exe = _exe_for_hwnd(hwnd)
            rect = _window_rect(hwnd)

        # 无论是否传入 hwnd，一律过 HARD_BLACKLIST；未传 hwnd 时强制叠加白名单校验
        if not exe or exe in HARD_BLACKLIST:
            return None
        if enforce_wl:
            wl = _effective_whitelist(conf)
            if exe not in wl:
                return None
        if not rect:
            return None
        l, t, r, b = rect
        w, h = r - l, b - t
        if w < 80 or h < 80:
            return None

        # 截屏前核对前台窗口一致性（防 TOCTOU）
        if int(u32.GetForegroundWindow() or 0) != int(hwnd):
            return None

        im = _capture_hwnd_printwindow(hwnd, w, h)
        if im is None:
            # PrintWindow 不支持时受控回退 ImageGrab（严格夹在前后焦点核对内）
            try:
                from PIL import ImageGrab
                if int(u32.GetForegroundWindow() or 0) != int(hwnd):
                    return None
                im = ImageGrab.grab(bbox=(l, t, r, b), all_screens=True)
            except Exception:
                return None

        # 截屏后二次核对前台窗口与进程黑名单，切换即丢弃
        if int(u32.GetForegroundWindow() or 0) != int(hwnd):
            return None
        if _exe_for_hwnd(hwnd) in HARD_BLACKLIST:
            return None
        return _encode_pil_jpeg(im, max_side=max_side)
    except Exception:
        return None


# ---------- 前台状态追踪器 ----------

class PresenceTracker:
    """心跳驱动的前台白名单追踪器（连续时长 / 退游戏接话 / 深夜盯屏疲劳 / 窥屏安全门卫）。"""

    def __init__(self):
        self._cur_exe = ''
        self._cur_label = ''
        self._cur_cat = ''
        self._since = None
        self._last_seen = None
        self._pending_game_exit = None
        self._last_game_exit_fired = None
        self._late_tired = False

    def tick(self, conf=None, now=None, fg_override=None):
        now = now or datetime.now()
        if not is_enabled(conf):
            self._cur_exe = self._cur_label = self._cur_cat = ''
            self._since = None
            self._late_tired = False
            return None

        fg = fg_override if fg_override is not None else get_foreground_info()
        wl = _effective_whitelist(conf)
        pconf = (conf or {}).get('presence') or {}
        min_game_min = float(pconf.get('min_game_minutes', 20) or 20)
        game_cd_min = float(pconf.get('game_exit_cooldown_min', 60) or 60)
        late_min = float(pconf.get('late_night_minutes', 90) or 90)

        exe = str((fg or {}).get('exe') or '').strip().lower()
        hit = None if (not exe or exe in HARD_BLACKLIST) else wl.get(exe)

        # 检测从 game 类别退出
        if self._cur_cat == 'game' and (not hit or hit[1] != 'game'):
            if self._since is not None:
                dur_min = (now - self._since).total_seconds() / 60.0
                cd_ok = (
                    self._last_game_exit_fired is None
                    or (now - self._last_game_exit_fired).total_seconds() >= game_cd_min * 60
                )
                if dur_min >= min_game_min and cd_ok:
                    self._pending_game_exit = {
                        'app': self._cur_label,
                        'minutes': int(round(dur_min)),
                        'ended_at': now,
                    }

        if hit:
            label, cat = hit
            if exe != self._cur_exe:
                self._cur_exe = exe
                self._cur_label = label
                self._cur_cat = cat
                self._since = now
            self._last_seen = now
            dur_min = (now - self._since).total_seconds() / 60.0 if self._since else 0.0
            self._late_tired = bool(
                1 <= now.hour < 5
                and cat in ('code', 'doc')
                and dur_min >= late_min
            )
            return {
                'exe': exe, 'label': label, 'category': cat,
                'minutes': int(dur_min), 'late_night_tired': self._late_tired,
            }

        self._cur_exe = self._cur_label = self._cur_cat = ''
        self._since = None
        self._late_tired = False
        return None

    def consume_game_exit_hint(self, now=None):
        """若 2 分钟内刚退全屏/长时游戏，消费一次返回提示文本，否则返回 ''。"""
        now = now or datetime.now()
        ev = self._pending_game_exit
        if not ev:
            return ''
        age = (now - ev['ended_at']).total_seconds()
        if age > 120:
            self._pending_game_exit = None
            return ''
        self._pending_game_exit = None
        self._last_game_exit_fired = now
        return '他刚玩完约 %d 分钟的%s切回桌面（刚退出不到两分钟，可以顺口问一句打完了没/顺不顺）' % (
            max(1, int(ev['minutes'])), ev['app'])

    def late_night_tired(self):
        return bool(self._late_tired)

    def context_line(self, conf=None, now=None):
        """聊天上下文极简现场背景（仅白名单软件且持续 >= 1 分钟才注入，否则 ''）。"""
        if not is_enabled(conf) or not self._cur_label or self._since is None:
            return ''
        now = now or datetime.now()
        if self._last_seen and (now - self._last_seen).total_seconds() > 180:
            return ''
        mins = int((now - self._since).total_seconds() // 60)
        if mins < 1:
            return ''
        return '他这会儿电脑开着：%s（已连续约 %d 分钟，仅作背景了解，别主动点破监视感）' % (
            self._cur_label, mins)

    def can_peek(self, conf=None, fg_override=None):
        """主动 10% 窥屏硬件级安全门卫：仅白名单 + 非黑名单 + 非全屏游戏放行。"""
        if not is_enabled(conf):
            return False, 'presence_off', 0
        fg = fg_override if fg_override is not None else get_foreground_info()
        if not fg:
            return False, 'no_fg', 0
        exe = str(fg.get('exe') or '').strip().lower()
        if not exe or exe in HARD_BLACKLIST:
            return False, 'blacklisted', 0
        wl = _effective_whitelist(conf)
        hit = wl.get(exe)
        if not hit:
            return False, 'not_whitelisted', 0
        label, cat = hit
        if cat == 'game' and fg.get('is_fullscreen'):
            return False, 'fullscreen_game', 0
        return True, label, int(fg.get('hwnd') or 0)
