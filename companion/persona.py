"""人设加载：读 soul.md，剥离 HTML 注释（填写说明不进上下文），压缩空行。

改人设 = 改 data/soul.md，保存即生效（每次对话开始重新读取）。

分发版没有 soul.md，只有加密的人设文件（见 companion/secret.py）。
按以下顺序找：soul.md → soul.md.enc → soul.enc，命中哪个用哪个。
"""
import os
import re


def find(path):
    """返回实际存在的人设文件路径；都不存在返回 None。"""
    stem, _ext = os.path.splitext(path)
    for cand in (path, path + '.enc', stem + '.enc'):
        if os.path.exists(cand):
            return cand
    return None


def _read_raw(path):
    real = find(path)
    if not real:
        raise FileNotFoundError(path)
    if real.endswith('.enc'):
        from . import secret
        return secret.read_sealed_text(real)
    with open(real, encoding='utf-8') as f:
        return f.read()


def load(path):
    raw = _read_raw(path)
    text = re.sub(r'<!--.*?-->', '', raw, flags=re.S)
    text = re.sub(r'\n{3,}', '\n\n', text).strip()
    return text