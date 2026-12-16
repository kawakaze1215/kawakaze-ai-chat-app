"""配置读取：优先 tomllib（Python 3.11+ 自带），否则退回内置极简解析。

- 按规范化绝对路径隔离缓存，每次 load() 返回 deepcopy 副本防调用方原地污染全局缓存；
- 降级解析器支持嵌套表头（如 [presence.apps]）及引号感知的注释/逗号处理。
"""
import copy
import os
import threading

_CACHE_LOCK = threading.Lock()
_cache = {}

_DOUBLE_ESCAPES = {
    '"': '"',
    '\\': '\\',
    'b': '\b',
    'f': '\f',
    'n': '\n',
    'r': '\r',
    't': '\t',
}


def _strip_comment_aware(text):
    """引号感知的行尾 # 注释剥离（支持双引号转义与单引号字面串）。"""
    in_quote = None
    escaped = False
    for idx, ch in enumerate(text):
        if in_quote == '"':
            if escaped:
                escaped = False
            elif ch == '\\':
                escaped = True
            elif ch == '"':
                in_quote = None
        elif in_quote == "'":
            if ch == "'":
                in_quote = None
        else:
            if ch in ('"', "'"):
                in_quote = ch
            elif ch == '#':
                return text[:idx].strip()
    return text.strip()


def _parse_quoted_string(val):
    """解析单/双引号字符串；双引号支持常见转义序列。"""
    quote = val[0]
    if quote == "'":
        end = val.find("'", 1)
        return val[1:end] if end > 0 else val[1:]
    out = []
    escaped = False
    for ch in val[1:]:
        if escaped:
            out.append(_DOUBLE_ESCAPES.get(ch, ch))
            escaped = False
        elif ch == '\\':
            escaped = True
        elif ch == '"':
            return ''.join(out)
        else:
            out.append(ch)
    return ''.join(out)


def _split_array_aware(inner):
    """引号感知的数组逗号切分，字符串内部的逗号不会被误拆。"""
    parts = []
    buf = []
    in_quote = None
    escaped = False
    for ch in inner:
        if in_quote == '"':
            buf.append(ch)
            if escaped:
                escaped = False
            elif ch == '\\':
                escaped = True
            elif ch == '"':
                in_quote = None
        elif in_quote == "'":
            buf.append(ch)
            if ch == "'":
                in_quote = None
        else:
            if ch in ('"', "'"):
                in_quote = ch
                buf.append(ch)
            elif ch == ',':
                parts.append(''.join(buf).strip())
                buf = []
            else:
                buf.append(ch)
    tail = ''.join(buf).strip()
    if tail:
        parts.append(tail)
    return parts


def _parse_scalar(raw_val):
    v = raw_val.strip()
    if not v:
        return ''
    if v[0] in ('"', "'"):
        return _parse_quoted_string(v)
    if v == 'true':
        return True
    if v == 'false':
        return False
    try:
        return int(v)
    except ValueError:
        try:
            return float(v)
        except ValueError:
            return v


def _split_table_path(header):
    """按点号拆分表头（保留引号段，如 [presence.apps] -> ['presence', 'apps']）。"""
    parts = []
    buf = []
    in_quote = None
    for ch in header:
        if in_quote:
            if ch == in_quote:
                in_quote = None
            else:
                buf.append(ch)
        else:
            if ch in ('"', "'"):
                in_quote = ch
            elif ch == '.':
                seg = ''.join(buf).strip()
                if seg:
                    parts.append(seg)
                buf = []
            else:
                buf.append(ch)
    tail = ''.join(buf).strip()
    if tail:
        parts.append(tail)
    return parts


def _simple_toml(path):
    data = {}
    target = data
    with open(path, encoding='utf-8') as f:
        for raw in f:
            line = _strip_comment_aware(raw.strip())
            if not line:
                continue
            if line.startswith('[') and line.endswith(']'):
                header = line[1:-1].strip()
                parts = _split_table_path(header)
                cur = data
                for seg in parts:
                    nxt = cur.get(seg)
                    if not isinstance(nxt, dict):
                        nxt = {}
                        cur[seg] = nxt
                    cur = nxt
                target = cur
                continue
            if '=' not in line:
                continue
            key_raw, _, val = line.partition('=')
            key = key_raw.strip().strip('"').strip("'")
            val = val.strip()
            if not key:
                continue
            if val.startswith('[') and val.endswith(']'):
                inner = val[1:-1].strip()
                if not inner:
                    value = []
                else:
                    value = [_parse_scalar(p) for p in _split_array_aware(inner) if p]
            else:
                value = _parse_scalar(val)
            target[key] = value
    return data


def clear_cache(path=None):
    """清除指定路径或全部配置缓存。"""
    with _CACHE_LOCK:
        if path is None:
            _cache.clear()
        else:
            _cache.pop(os.path.normcase(os.path.abspath(path)), None)


def load(path):
    """按绝对路径隔离缓存读取 config.toml，始终返回 deepcopy 副本防止原地污染。"""
    abs_path = os.path.abspath(path)
    cache_key = os.path.normcase(abs_path)
    with _CACHE_LOCK:
        cached = _cache.get(cache_key)
        if cached is not None:
            return copy.deepcopy(cached)
    try:
        import tomllib
        with open(abs_path, 'rb') as f:
            parsed = tomllib.load(f)
    except ImportError:
        parsed = _simple_toml(abs_path)
    with _CACHE_LOCK:
        _cache[cache_key] = parsed
        return copy.deepcopy(parsed)
