# -*- coding: utf-8 -*-
"""视觉看图模块（2026-11-26，路线 #5 · 支持 direct / relay 双模式）。

- direct（默认）：发图当轮把完整上下文 + 原图直送多模态模型（如火山方舟
  doubao-seed-2-1-pro），关深度思考流式直出回复，末尾隐形 [img_note]…[/img_note]
  入库，保证下一轮切回 DeepSeek 时上下文 100% 连续。
- relay：多模态模型先输出高保真客观详单（含 OCR / 神态 / 角落细节），
  再交给主聊天模型（DeepSeek）按纯血江风口风回答。

纯标准库网络实现（urllib.request），图片压缩优先用 Pillow，无 Pillow 时自动原样保存。
"""
import base64
import io
import json
import os
import re
import secrets
import threading
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime

IMG_TAG_RE = re.compile(r'\[img:([A-Za-z0-9._-]+)\]')
IMG_NOTE_BLOCK_RE = re.compile(r'\[img_note\](.*?)\[/img_note\]', re.S | re.I)
IMG_NOTE_TAIL_RE = re.compile(r'\[img_note\](.*)$', re.S | re.I)
_DATA_URL_RE = re.compile(r'^data:(image/[a-zA-Z0-9.+-]+);base64,(.+)$', re.S)
_SAFE_NAME_RE = re.compile(r'^[A-Za-z0-9._-]{4,80}$')
_ALLOWED_MIMES = frozenset({'image/jpeg', 'image/jpg', 'image/png', 'image/webp', 'image/gif'})
_MAX_RAW_IMAGE_BYTES = 15 * 1024 * 1024
_MAX_B64_CHARS = 21 * 1024 * 1024
_MAX_IMAGE_PIXELS = 25_000_000
_MAX_HTTP_BYTES = 10 * 1024 * 1024

RELAY_PROMPT = (
    '你是客观的画面记录员。请仔细观察这张图片，用简洁中文写一份高保真画面详单'
    '（控制在 220 字以内，不要打招呼、不要评论、不要扮演角色），按要点覆盖：\n'
    '1. 画面主体与场景（在干什么/什么软件或游戏/什么食物或物品）；\n'
    '2. 图中所有清晰可读的关键文字、数字、报错或对话气泡（照抄关键信息）；\n'
    '3. 若是表情包/二次元/照片，点明神态、反差或笑点所在以及显眼角落细节。'
)


def _vconf(conf):
    return (conf or {}).get('vision') or {}


def is_enabled(conf):
    v = _vconf(conf)
    return bool(
        v.get('on', True)
        and str(v.get('base_url') or '').strip()
        and str(v.get('api_key') or '').strip()
        and str(v.get('model') or '').strip()
    )


def get_mode(conf):
    m = str(_vconf(conf).get('mode') or 'direct').strip().lower()
    return m if m in ('direct', 'relay') else 'direct'


def split_img_note(raw):
    """剥离 [img_note]...[/img_note]（含未闭合兜底），返回 (clean_text, note)。"""
    parts = IMG_NOTE_BLOCK_RE.findall(raw or '')
    cleaned = IMG_NOTE_BLOCK_RE.sub('', raw or '')
    m = IMG_NOTE_TAIL_RE.search(cleaned)
    if m:
        parts.append(m.group(1))
        cleaned = cleaned[:m.start()]
    note = ' '.join(p.strip() for p in parts if p.strip()).replace('\n', ' ')
    return cleaned.strip(), note[:220]


def image_dir(data_dir):
    return os.path.join(data_dir, 'images')


def safe_image_path(data_dir, filename):
    name = str(filename or '').strip()
    if not _SAFE_NAME_RE.match(name) or '/' in name or '\\' in name or '..' in name:
        return None
    p = os.path.join(image_dir(data_dir), name)
    return p if os.path.isfile(p) else None


def _atomic_write_bytes(path, payload):
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = os.path.join(
        parent,
        f'.{os.path.basename(path)}.{os.getpid()}.{threading.get_ident()}.{secrets.token_hex(4)}.tmp',
    )
    try:
        with open(tmp, 'wb') as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


def save_image(data_dir, data_url, conf=None):
    """把 data:image/...;base64,... 经 Pillow 校验防炸弹并压缩原子保存到 data/images/。"""
    m = _DATA_URL_RE.match(str(data_url or '').strip())
    if not m:
        raise ValueError('图片格式不对（需要 base64 data URL）')
    mime = m.group(1).lower()
    if mime not in _ALLOWED_MIMES:
        raise ValueError(f'不支持的图片 MIME 类型: {mime}')
    b64 = re.sub(r'\s+', '', m.group(2))
    if not b64 or len(b64) > _MAX_B64_CHARS:
        raise ValueError('图片为空或 base64 超过 15MB 上限')
    try:
        raw = base64.b64decode(b64, validate=True)
    except Exception as exc:
        raise ValueError('图片 base64 解码失败') from exc
    if not raw or len(raw) > _MAX_RAW_IMAGE_BYTES:
        raise ValueError('图片为空或超过 15MB 上限')

    max_side = int(_vconf(conf).get('max_side', 1280) or 1280)

    # 强制用 Pillow 校验与解码（防解压炸弹，严禁失败时静默写原始未校验字节）
    try:
        from PIL import Image
        Image.MAX_IMAGE_PIXELS = _MAX_IMAGE_PIXELS
        with Image.open(io.BytesIO(raw)) as im_opened:
            im_opened.load()
            if im_opened.mode not in ('RGB', 'L'):
                bg = Image.new('RGB', im_opened.size, (255, 255, 255))
                if im_opened.mode in ('RGBA', 'LA'):
                    bg.paste(im_opened, mask=im_opened.split()[-1])
                else:
                    bg.paste(im_opened.convert('RGB'))
                im = bg
            else:
                im = im_opened.convert('RGB')
        w, h = im.size
        if max(w, h) > max_side > 0:
            im.thumbnail((max_side, max_side))
        buf = io.BytesIO()
        im.save(buf, format='JPEG', quality=85, optimize=True)
        out_bytes = buf.getvalue()
        out_ext = 'jpg'
        out_mime = 'image/jpeg'
    except Exception as exc:
        raise ValueError(f'图片解码或安全校验失败，已拒收: {exc}') from exc

    idir = image_dir(data_dir)
    os.makedirs(idir, exist_ok=True)
    fname = '%s_%s.%s' % (
        datetime.now().strftime('%Y%m%d_%H%M%S'),
        secrets.token_hex(3),
        out_ext,
    )
    path = os.path.join(idir, fname)
    _atomic_write_bytes(path, out_bytes)
    packed_url = 'data:%s;base64,%s' % (
        out_mime, base64.b64encode(out_bytes).decode('ascii'))
    return fname, packed_url


def build_multimodal_messages(messages, image_data_url):
    """把 messages 末尾的 user 消息替换为 OpenAI 兼容多模态 content 数组（不修改原列表）。"""
    out = [dict(m) for m in messages]
    for i in range(len(out) - 1, -1, -1):
        if out[i].get('role') == 'user':
            txt = str(out[i].get('content') or '').strip()
            parts = [
                {'type': 'image_url', 'image_url': {'url': image_data_url}},
                {'type': 'text', 'text': txt or '（他发来一张图片，没有附文字）'},
            ]
            out[i] = {'role': 'user', 'content': parts}
            break
    return out


def _thinking_payload(conf):
    on = bool(_vconf(conf).get('thinking', False))
    return {'type': 'enabled' if on else 'disabled'}


def _endpoint(conf, suffix='/chat/completions'):
    base = str(_vconf(conf).get('base_url') or '').strip().rstrip('/')
    parsed = urllib.parse.urlparse(base)
    if parsed.scheme.lower() not in ('http', 'https') or not parsed.netloc:
        raise ValueError(f'不允许的视觉接口地址: {base!r}')
    if base.endswith('/chat/completions'):
        return base
    if base.endswith('/responses'):
        # 统一规范化到 /chat/completions，避免发 chat/completions 载荷到 /responses 静默空回
        return base[:-len('/responses')] + suffix
    return base + suffix


def _headers(conf):
    key = str(_vconf(conf).get('api_key') or '').strip()
    return {
        'Content-Type': 'application/json',
        'Authorization': 'Bearer ' + key,
    }


def _timeout(conf):
    try:
        return max(10.0, float(_vconf(conf).get('timeout', 60) or 60))
    except (TypeError, ValueError):
        return 60.0


def _extract_response_text(data):
    """兼容 /chat/completions 与 /responses 两种返回结构。"""
    if isinstance(data.get('choices'), list) and data['choices']:
        msg = data['choices'][0].get('message') or {}
        return str(msg.get('content') or '')
    if isinstance(data.get('output_text'), str):
        return data['output_text']
    out = []
    for item in (data.get('output') or []):
        for c in (item.get('content') or []):
            if isinstance(c, dict) and c.get('text'):
                out.append(str(c['text']))
    return ''.join(out)


def chat_stream(conf, messages, image_data_url, on_chunk=None):
    """direct 模式：带图流式调多模态模型（/chat/completions），返回完整文本。"""
    mm_msgs = build_multimodal_messages(messages, image_data_url)
    payload = {
        'model': str(_vconf(conf).get('model') or '').strip(),
        'messages': mm_msgs,
        'temperature': 0.85,
        'thinking': _thinking_payload(conf),
        'stream': True,
    }
    url = _endpoint(conf, '/chat/completions')
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode('utf-8'),
        headers=dict(_headers(conf), Accept='text/event-stream'),
        method='POST',
    )
    full = []
    with urllib.request.urlopen(req, timeout=_timeout(conf)) as resp:
        for raw_line in resp:
            line = raw_line.decode('utf-8', errors='replace').strip()
            if not line.startswith('data:'):
                continue
            ds = line[5:].strip()
            if ds == '[DONE]':
                break
            try:
                ev = json.loads(ds)
            except Exception:
                continue
            choices = ev.get('choices') or []
            if not choices:
                continue
            delta = choices[0].get('delta') or {}
            piece = delta.get('content')
            if piece:
                full.append(piece)
                if on_chunk:
                    on_chunk(piece)
    return ''.join(full)


def describe_image(conf, image_data_url, user_text=''):
    """relay 模式：调视觉模型生成高保真客观画面详单（含 OCR / 细节）。"""
    prompt = RELAY_PROMPT
    if user_text:
        prompt += '\n\n用户附带的文字（仅供理解关注重点）：' + user_text[:200]
    payload = {
        'model': str(_vconf(conf).get('model') or '').strip(),
        'messages': [{
            'role': 'user',
            'content': [
                {'type': 'image_url', 'image_url': {'url': image_data_url}},
                {'type': 'text', 'text': prompt},
            ],
        }],
        'temperature': 0.2,
        'thinking': _thinking_payload(conf),
        'stream': False,
    }
    url = _endpoint(conf, '/chat/completions')
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode('utf-8'),
        headers=_headers(conf),
        method='POST',
    )
    with urllib.request.urlopen(req, timeout=_timeout(conf)) as resp:
        raw_bytes = resp.read(_MAX_HTTP_BYTES + 1)
        if len(raw_bytes) > _MAX_HTTP_BYTES:
            raise ValueError('视觉接口响应超过大小上限')
        data = json.loads(raw_bytes.decode('utf-8', errors='replace'))
    return _extract_response_text(data).strip()[:400]
