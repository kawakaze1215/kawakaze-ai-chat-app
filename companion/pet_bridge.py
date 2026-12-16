"""Live2D 桌宠桥（2026-11-13 合并版）。

江风 exe ↔ Electron 桌宠（宠物窗）之间的一切都走这里：

- 单向控制：状态/情绪 → ``<pet_home>\\bridge\\state.json``（原子写 +
  seq 单调递增，Electron 端 300ms 轮询、seq 防旧包），两进程崩溃
  互相隔离。模型渲染端只认 6 档情绪：
      calm / happy / shy / angry / sad / sleepy
- 情绪映射：情绪层 12 档表情标签 → 上述 6 档（Live2D 模型只有这些
  参数表现，映射后不可用表情自动落 calm，不丢状态机本身）。
- 进程管理：ensure() 拉起桌宠 exe（幂等，已在跑就只推状态）、
  shutdown() 结束。ui.py 开关按钮控制，配置见 config [pet2]。

路径约定：pet_home = config[pet2].home（默认项目内 pet 文件夹）。
全部失败静默（聊天主业务不受桌宠影响）。
"""
import ctypes
import json
import os
import subprocess
import sys
import threading
import time
from ctypes import wintypes

from . import io_util

_TS_FMT = '%Y-%m-%d %H:%M:%S'
_MAX_INPUT_CHARS = 4000


def _base_dir():
    """exe 所在目录（打包后）或项目根目录（源码运行）。"""
    if getattr(sys, 'frozen', False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# ---------- 进程枚举/终止（ctypes 直调 Win32，替代 PowerShell+WMI） ----------
# 2026-11-16：PowerShell 方案每次冷启动 ~0.5s 且偶发 WMI 抽风卡数秒；
# Toolhelp32 快照 + QueryFullProcessImageName 毫秒级完成，还更准——
# 按 exe 映像路径前缀匹配，不会误伤别的 Electron 应用。

_TH32CS_SNAPPROCESS = 0x2
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_PROCESS_TERMINATE = 0x0001


_ULONG_PTR = (ctypes.c_ulonglong
              if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_ulong)


class _PROCESSENTRY32W(ctypes.Structure):
    # 注意：th32DefaultHeapID 是 ULONG_PTR（指针宽度），pcPriClassBase 是
    # LONG（4 字节）——照 MS 文档原样，错一个字节 Process32FirstW 就报
    # ERROR_BAD_LENGTH(24)，快照枚举永远为空（2026-11-16 实测踩过）。
    _fields_ = [
        ('dwSize', wintypes.DWORD),
        ('cntUsage', wintypes.DWORD),
        ('th32ProcessID', wintypes.DWORD),
        ('th32DefaultHeapID', _ULONG_PTR),
        ('th32ModuleID', wintypes.DWORD),
        ('cntThreads', wintypes.DWORD),
        ('th32ParentProcessID', wintypes.DWORD),
        ('pcPriClassBase', wintypes.LONG),
        ('dwFlags', wintypes.DWORD),
        ('szExeFile', wintypes.WCHAR * 260),
    ]


_K32_LOCK = threading.Lock()
_K32 = None


def _get_k32():
    """私有 kernel32 WinDLL 实例与完整 64 位签名，避免全局 windll 互相踩踏与句柄截断。"""
    global _K32
    if _K32 is not None:
        return _K32
    with _K32_LOCK:
        if _K32 is not None:
            return _K32
        k32 = ctypes.WinDLL('kernel32', use_last_error=True)
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        k32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        k32.Process32FirstW.argtypes = [
            wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W),
        ]
        k32.Process32FirstW.restype = wintypes.BOOL
        k32.Process32NextW.argtypes = [
            wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W),
        ]
        k32.Process32NextW.restype = wintypes.BOOL
        k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
        k32.TerminateProcess.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL
        _K32 = k32
        return _K32


def _norm_exe_path(path):
    if not path:
        return ''
    return os.path.normcase(os.path.normpath(os.path.abspath(path)))


def _query_handle_image_path(k32, handle):
    buf = ctypes.create_unicode_buffer(1024)
    size = wintypes.DWORD(1024)
    if k32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
        return buf.value
    return ''


def _process_image_path(pid):
    """进程 exe 的完整路径；打不开（权限/已退出）返回 ''。"""
    if os.name != 'nt' or not pid:
        return ''
    k32 = _get_k32()
    h = k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not h:
        return ''
    try:
        return _query_handle_image_path(k32, h)
    finally:
        k32.CloseHandle(h)


def _pids_with_exact_image(exe_path):
    """exe 映像路径与 exe_path 规范化精确相等的全部 PID（绝不做宽泛前缀匹配）。"""
    if os.name != 'nt' or not exe_path:
        return set()
    target_norm = _norm_exe_path(exe_path)
    k32 = _get_k32()
    snap = k32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
    if not snap or snap == wintypes.HANDLE(-1).value:
        return set()
    pids = set()
    try:
        entry = _PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
        alive = bool(k32.Process32FirstW(snap, ctypes.byref(entry)))
        while alive:
            if entry.szExeFile.lower() == 'electron.exe':
                img = _process_image_path(entry.th32ProcessID)
                if img and _norm_exe_path(img) == target_norm:
                    pids.add(int(entry.th32ProcessID))
            alive = bool(k32.Process32NextW(snap, ctypes.byref(entry)))
        return pids
    finally:
        k32.CloseHandle(snap)


def _pids_with_image_prefix(exe_path):
    """兼容旧符号名：已收紧为规范化精确路径匹配。"""
    return _pids_with_exact_image(exe_path)


def _terminate_exact_image_pids(pids, exe_path, k32=None):
    """同一进程句柄内先验证精确映像路径再 TerminateProcess，彻底消除 PID 复用 TOCTOU 误杀。"""
    if os.name != 'nt' or not pids or not exe_path:
        return 0
    target_norm = _norm_exe_path(exe_path)
    k32 = k32 or _get_k32()
    access = _PROCESS_QUERY_LIMITED_INFORMATION | _PROCESS_TERMINATE
    killed = 0
    for pid in pids:
        h = k32.OpenProcess(access, False, int(pid))
        if not h:
            continue
        try:
            img = _query_handle_image_path(k32, h)
            if img and _norm_exe_path(img) == target_norm:
                if k32.TerminateProcess(h, 1):
                    killed += 1
        finally:
            k32.CloseHandle(h)
    return killed

# Live2D 渲染端支持的 10 档情绪（2026-11-26 扩充：对齐 emotion.EMOTIONS 12 档）
_LIVE2D_STATES = (
    'calm', 'happy', 'touched', 'shy', 'angry', 'speechless',
    'sad', 'curious', 'surprised', 'sleepy',
)

# 情绪层标签（emotion.py 判定输出）→ Live2D 10 档（兼容旧词表）
_EMO_MAP = {
    '平静': 'calm',
    '开心': 'happy', '期待': 'happy',
    '感动': 'touched',
    '害羞': 'shy',
    '愤怒': 'angry', '生气': 'angry', '火大': 'angry',
    '无语': 'speechless',
    '伤心': 'sad', '难过': 'sad', '委屈': 'sad', '心虚': 'sad',
    '疑惑': 'curious', '好奇': 'curious',
    '惊讶': 'surprised',
}
# 心内自由文本兜底：命中关键词也映射（匹配不到就是 calm）
_TEXT_HINTS = (
    ('touched', ('感动', '鼻酸', '心头一暖', '暖')),
    ('happy', ('开心', '想笑', '得意', '被逗', '挺好玩', '来了兴致', '挺乐')),
    ('shy', ('脸红', '害羞', '别扭', '不敢', '心虚')),
    ('speechless', ('无语', '服了', '嫌弃', '懒得接')),
    ('angry', ('愤怒', '火大', '冒火', '气人', '气不打一处')),
    ('surprised', ('惊讶', '愣住', '吃惊')),
    ('curious', ('疑惑', '好奇', '纳闷', '想不明白', '没搞懂')),
    ('sad', ('伤心', '难过', '委屈', '低落', '空落落', '惦记', '担心')),
    ('sleepy', ('困', '犯困', '哈欠', '瞌睡')),
)


def emotion_to_live2d(tag, state_text=''):
    """情绪标签（+可选心内自由文本）→ 10 档 Live2D 情绪。"""
    t = (tag or '').strip()
    if t in _LIVE2D_STATES:
        return t
    if t in _EMO_MAP:
        return _EMO_MAP[t]
    s = (state_text or '').strip()
    if s:
        for emo, words in _TEXT_HINTS:
            if any(w in s for w in words):
                return emo
    return 'calm'


class PetBridge:
    """状态推送 + 桌宠进程管理。全方法静默失败。"""

    def __init__(self, conf=None, log=None):
        p = (conf or {}).get('pet2', {}) or {}
        self.on = bool(p.get('on', False))
        home = str(p.get('home', '') or '').strip()
        if not home:
            home = os.path.join(_base_dir(), 'pet')
        elif not os.path.isabs(home):
            # 相对路径：以 exe / 项目根为基准，整个文件夹搬走后仍能找到桌宠
            home = os.path.join(_base_dir(), home)
        home = os.path.normpath(home)
        self.home = home
        self.exe = os.path.join(self.home, 'node_modules', 'electron',
                                'dist', 'electron.exe')
        self.bridge_dir = os.path.join(self.home, 'bridge')
        self.bridge_path = os.path.join(self.bridge_dir, 'state.json')
        self._log = log or (lambda *a: None)
        self._seq = int(time.time())      # 起始取当前秒，重启也单调够用
        self._proc = None                 # 由我们拉起的子进程句柄
        self._lock = threading.Lock()
        self._last_content = None          # 上一包内容（去重，不含 seq）
        self._state = {'emotion': 'calm', 'talking': False,
                       'sleeping': False}
        # 黑气泡消息序号（2026-11-15 聊天控件）
        self._msg_seq = 0
        # 输入桥：bridge/input.json（桌宠→江风）已见 seq；None=尚未初始化
        self._input_path = os.path.join(self.bridge_dir, 'input.json')
        self._last_input_seq = None

    # ---------- 桥接文件 ----------

    def _write(self):
        """在锁内串行执行唯一临时文件原子落盘，仅在替换成功后才推进 _seq 与 _last_content。"""
        with self._lock:
            content = json.dumps(self._state, ensure_ascii=False)
            if content == self._last_content:
                return True             # 内容没变不写盘（seq 也不涨）
            next_seq = self._seq + 1
            payload = dict(self._state)
            payload['seq'] = next_seq
            try:
                io_util.atomic_write_json(self.bridge_path, payload, indent=None)
                self._seq = next_seq
                self._last_content = content
                return True
            except Exception as e:
                self._log('pet2 write fail: %r' % e)
                return False

    def push(self, emotion=None, talking=None, sleeping=None, state_text=''):
        """更新并推一包。emotion 传情绪层标签（自动映射）或直接档名。"""
        if not self.on:
            return False
        with self._lock:
            if emotion is not None:
                self._state['emotion'] = emotion_to_live2d(
                    emotion, state_text)
            if talking is not None:
                self._state['talking'] = bool(talking)
            if sleeping is not None:
                self._state['sleeping'] = bool(sleeping)
        return self._write()

    # ---------- 聊天双向桥（2026-11-15）----------

    def push_msg(self, text, secs=None):
        """她的一句话说给桌宠黑气泡。msg_seq 独立自增，桌宠按它去重。

        secs：气泡停留秒数（config [pet2] bubble_secs），不传由调用方
        在 ui.py 里读 config 填。空文本不推。
        """
        text = (text or '').strip()
        if not text or not self.on:
            return False
        with self._lock:
            self._msg_seq += 1
            self._state['msg'] = text
            self._state['msg_seq'] = self._msg_seq
            if secs:
                self._state['msg_secs'] = int(secs)
        return self._write()

    def poll_input(self):
        """桌宠输入条发来的话（bridge/input.json）。有新的返回文本（<=4000字），否则 None。
        启动时无旧文件将初始水位置 0，绝不吞掉用户首次发送的 seq=1 消息；全程受 _lock 保护。"""
        with self._lock:
            try:
                with open(self._input_path, encoding='utf-8') as f:
                    d = json.load(f)
                seq = int(d.get('seq') or 0)
                text = str(d.get('text') or '').strip()[:_MAX_INPUT_CHARS]
            except FileNotFoundError:
                if self._last_input_seq is None:
                    self._last_input_seq = 0
                return None
            except Exception:
                return None
            if self._last_input_seq is None:      # 启动首读已有旧文件：只记旧水位
                self._last_input_seq = seq
                return None
            if seq <= self._last_input_seq:
                return None
            self._last_input_seq = seq
            return text or None

    # ---------- 进程管理 ----------

    def _is_alive(self):
        """桌宠在不在跑：我们拉起的子进程活着 / 或系统里已有精确指向 self.exe 的 electron。"""
        if self._proc is not None and self._proc.poll() is None:
            return True
        try:
            return bool(_pids_with_exact_image(self.exe))
        except Exception:
            return self._proc is not None

    def ensure(self):
        """桌宠没在跑就拉起（幂等），二次调用保留已存活受管句柄 _proc，随后同步当前状态。"""
        if not self.on:
            return False
        if not os.path.exists(self.exe):
            self._log('pet2 exe missing: %s' % self.exe)
            return False
        managed_alive = (self._proc is not None and self._proc.poll() is None)
        if managed_alive:
            pass
        elif not self._is_alive():
            try:
                self._proc = subprocess.Popen(
                    [self.exe, '.'], cwd=self.home,
                    creationflags=getattr(
                        subprocess, 'CREATE_NO_WINDOW', 0))
                self._log('pet2 started pid=%s' % self._proc.pid)
                time.sleep(0.3)           # 微缓冲即可：状态落盘，Electron
                                          # 起来后 300ms 轮询自会读到
            except Exception as e:
                self._log('pet2 start fail: %r' % e)
                return False
        else:
            self._proc = None              # 外部启动的，别记句柄
        with self._lock:
            self._last_content = None      # 强制重推一包
        self.push()
        return True

    def shutdown(self):
        """结束桌宠：优先温和终止受管 _proc，再同句柄精确路径核验清理残留子进程。"""
        proc = self._proc
        self._proc = None
        if proc is not None:
            try:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=0.8)
                    except Exception:
                        proc.kill()
            except Exception:
                pass
        try:
            pids = _pids_with_exact_image(self.exe)
            if pids:
                _terminate_exact_image_pids(pids, self.exe)
                deadline = time.time() + 1.0   # 最多等 1s 确认退净
                while time.time() < deadline:
                    if not _pids_with_exact_image(self.exe):
                        break
                    time.sleep(0.05)
            self._log('pet2 shutdown')
            return True
        except Exception as e:
            self._log('pet2 shutdown fail: %r' % e)
            return False
