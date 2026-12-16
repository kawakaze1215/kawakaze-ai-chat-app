"""密钥与人设的本地保护（2026-11-13，分发版方案 A）。

两件事分开做，别混：

1. API key —— 用 Windows DPAPI 加密后存 ``<data_dir>/api_key.dat``。
   DPAPI 绑定「当前 Windows 账户 + 当前机器」，文件被拷走也解不开，
   且不需要用户记密码（密钥由系统托管）。只在本机可用，
   所以分发版是「让对方填自己的 key」，而不是把我们的 key 塞进去。

2. 人设文本 —— 用内置常量派生的 SHA256-CTR 流加密，存 ``soul.enc``。
   这一层不是密码学意义上的强保护（密钥在程序里），目的是
   不让 soul.md 以明文躺在文件夹里被人直接打开复制。

全部失败静默返回 None / False，绝不因为保护机制拖垮聊天。
"""
import ctypes
import ctypes.wintypes as wt
import hashlib
import os
import secrets
import threading

# 人设流加密的内置密钥材料（分发版与自用版共用）
_PERSONA_SALT = b'kawakaze/persona/v1/2026-11-13'

_KEY_FILE = 'api_key.dat'
_VISION_KEY_FILE = 'vision_key.dat'
_VISION_CLEARED_FILE = 'vision_key.cleared'
_MAGIC = b'KFP1'          # 人设文件头，便于识别与升级

CRYPTPROTECT_UI_FORBIDDEN = 0x1


# ---------------- DPAPI ----------------

class _BLOB(ctypes.Structure):
    _fields_ = [('cbData', wt.DWORD),
                ('pbData', ctypes.POINTER(ctypes.c_char))]


_WIN32_LOCK = threading.Lock()
_WIN32_LIBS = None


def _get_win32_dpapi():
    """使用独立 WinDLL 实例并完整声明 64 位 argtypes/restype，避免指针截断与全局 windll 污染。"""
    global _WIN32_LIBS
    if _WIN32_LIBS is not None:
        return _WIN32_LIBS
    with _WIN32_LOCK:
        if _WIN32_LIBS is not None:
            return _WIN32_LIBS
        crypt32 = ctypes.WinDLL('crypt32', use_last_error=True)
        kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)

        crypt32.CryptProtectData.argtypes = [
            ctypes.POINTER(_BLOB),
            wt.LPCWSTR,
            ctypes.POINTER(_BLOB),
            ctypes.c_void_p,
            ctypes.c_void_p,
            wt.DWORD,
            ctypes.POINTER(_BLOB),
        ]
        crypt32.CryptProtectData.restype = wt.BOOL

        crypt32.CryptUnprotectData.argtypes = [
            ctypes.POINTER(_BLOB),
            ctypes.POINTER(wt.LPWSTR),
            ctypes.POINTER(_BLOB),
            ctypes.c_void_p,
            ctypes.c_void_p,
            wt.DWORD,
            ctypes.POINTER(_BLOB),
        ]
        crypt32.CryptUnprotectData.restype = wt.BOOL

        kernel32.LocalFree.argtypes = [wt.HLOCAL]
        kernel32.LocalFree.restype = wt.HLOCAL

        _WIN32_LIBS = (crypt32, kernel32)
        return _WIN32_LIBS


def _make_blob(data):
    buf = ctypes.create_string_buffer(bytes(data), len(data))
    return _BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf


def _dpapi(data, protect=True):
    if os.name != 'nt':
        raise OSError('DPAPI only on Windows')
    crypt32, kernel32 = _get_win32_dpapi()
    blob_in, _keep = _make_blob(data)
    blob_out = _BLOB()
    # 保持熵值参数为 None 以 100% 向下兼容既有 DPAPI 密文；加 UI_FORBIDDEN 防后台阻塞弹窗
    if protect:
        ok = crypt32.CryptProtectData(
            ctypes.byref(blob_in), None, None, None, None,
            CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(blob_out),
        )
    else:
        ok = crypt32.CryptUnprotectData(
            ctypes.byref(blob_in), None, None, None, None,
            CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(blob_out),
        )
    if not ok:
        err = ctypes.get_last_error()
        raise OSError(f'DPAPI call failed (winerr={err})')
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        if blob_out.pbData:
            kernel32.LocalFree(ctypes.cast(blob_out.pbData, wt.HLOCAL))


# ---------------- API key ----------------

def _save_dpapi_file(data_dir, filename, value):
    value = (value or '').strip()
    if not value:
        return False
    tmp = ''
    try:
        os.makedirs(data_dir, exist_ok=True)
        blob = _dpapi(value.encode('utf-8'), protect=True)
        path = os.path.join(data_dir, filename)
        tmp = os.path.join(
            data_dir,
            f'.{filename}.{os.getpid()}.{threading.get_ident()}.{secrets.token_hex(4)}.tmp',
        )
        with open(tmp, 'wb') as f:
            f.write(blob)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        return True
    except Exception:
        return False
    finally:
        if tmp and os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


def _load_dpapi_file(data_dir, filename):
    path = os.path.join(data_dir, filename)
    try:
        with open(path, 'rb') as f:
            blob = f.read()
        return _dpapi(blob, protect=False).decode('utf-8').strip()
    except Exception:
        return ''


def _remove_dpapi_file(data_dir, filename):
    path = os.path.join(data_dir, filename)
    try:
        if os.path.exists(path):
            os.remove(path)
        return True
    except Exception:
        return False


def save_api_key(data_dir, key):
    """把 DeepSeek key 用 DPAPI 加密落盘；返回是否成功。"""
    return _save_dpapi_file(data_dir, _KEY_FILE, key)


def load_api_key(data_dir):
    """读回本机保存的 DeepSeek key；没有或解不开返回空串。"""
    return _load_dpapi_file(data_dir, _KEY_FILE)


def has_api_key(data_dir):
    return bool(load_api_key(data_dir))


def save_vision_key(data_dir, key):
    """把火山方舟视觉 key 用 DPAPI 加密落盘并清除主动禁用标记；返回是否成功。"""
    ok = _save_dpapi_file(data_dir, _VISION_KEY_FILE, key)
    if ok:
        _remove_dpapi_file(data_dir, _VISION_CLEARED_FILE)
    return ok


def load_vision_key(data_dir):
    """读回本机保存的火山方舟视觉 key；没有或解不开返回空串。"""
    return _load_dpapi_file(data_dir, _VISION_KEY_FILE)


def is_vision_key_cleared(data_dir):
    """用户是否显式清空过视觉 key（防止重启后从旧明文配置复活）。"""
    if not data_dir:
        return False
    return os.path.isfile(os.path.join(data_dir, _VISION_CLEARED_FILE))


def clear_vision_key(data_dir):
    """清除本机保存的火山方舟视觉 key 并写入显式清空标记（禁用看图）。"""
    ok = _remove_dpapi_file(data_dir, _VISION_KEY_FILE)
    try:
        os.makedirs(data_dir, exist_ok=True)
        marker = os.path.join(data_dir, _VISION_CLEARED_FILE)
        with open(marker, 'w', encoding='utf-8') as f:
            f.write('cleared\n')
    except Exception:
        pass
    return ok


# ---------------- 人设流加密 ----------------

def _derive_key(salt=_PERSONA_SALT):
    # 固定材料 → 32 字节密钥。不是机密，只是避免明文直接可读。
    return hashlib.sha256(salt).digest()


def _keystream(key, nonce, n):
    out = bytearray()
    counter = 0
    while len(out) < n:
        out += hashlib.sha256(key + nonce + counter.to_bytes(8, 'big')).digest()
        counter += 1
    return bytes(out[:n])


def seal_bytes(data):
    """加密任意字节，返回带文件头的密文。"""
    key = _derive_key()
    nonce = os.urandom(16)
    ks = _keystream(key, nonce, len(data))
    body = bytes(a ^ b for a, b in zip(data, ks))
    return _MAGIC + nonce + body


def unseal_bytes(blob):
    """解密 seal_bytes 的产物；格式不符抛 ValueError。"""
    if not blob.startswith(_MAGIC) or len(blob) < len(_MAGIC) + 16:
        raise ValueError('not a sealed file')
    nonce = blob[len(_MAGIC):len(_MAGIC) + 16]
    body = blob[len(_MAGIC) + 16:]
    key = _derive_key()
    ks = _keystream(key, nonce, len(body))
    return bytes(a ^ b for a, b in zip(body, ks))


def seal_file(src_path, dst_path=None):
    with open(src_path, 'rb') as f:
        data = f.read()
    dst = dst_path or (src_path + '.enc')
    with open(dst, 'wb') as f:
        f.write(seal_bytes(data))
    return dst


def read_sealed_text(path):
    with open(path, 'rb') as f:
        return unseal_bytes(f.read()).decode('utf-8')