# -*- coding: utf-8 -*-
"""江风主动发图模块（2026-11-29 双通道版）：
- 通道 A（默认室内/摆件）：由 DeepSeek 读取 world_state.json 真实房间与物品生成日系手账风 SVG，1~2 秒秒出；
- 通道 B（高清/外出风景/高光分享）：调用火山方舟 Seedream 文生图（带日系乡野小镇防脑补风格锁），
  失败时自动降级到本地图库 data/her_photos/。
"""
import base64
import io
import ipaddress
import json
import os
import random
import re
import secrets
import shutil
import socket
import threading
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime

from . import io_util, prop_artist, space as space_mod, weather as weather_mod

_MAX_IMAGE_BYTES = 15 * 1024 * 1024
_MAX_JSON_BYTES = 10 * 1024 * 1024
_MAX_IMAGE_PIXELS = 25_000_000
_PROACTIVE_META_LOCK = threading.Lock()

SEND_IMAGE_OPEN_RE = re.compile(r'\[send_image\]', re.I)
SEND_IMAGE_CLOSE_RE = re.compile(r'\[/send_image\]', re.I)
SEND_IMAGE_BLOCK_RE = re.compile(r'\[send_image\](.*?)\[/send_image\]', re.S | re.I)
SEND_IMAGE_TAIL_RE = re.compile(r'\[send_image\](.*)$', re.S | re.I)

SEND_SVG_OPEN_RE = re.compile(r'\[send_svg\]', re.I)
SEND_SVG_CLOSE_RE = re.compile(r'\[/send_svg\]', re.I)
SEND_SVG_BLOCK_RE = re.compile(r'\[send_svg\](.*?)\[/send_svg\]', re.S | re.I)
SEND_SVG_TAIL_RE = re.compile(r'\[send_svg\](.*)$', re.S | re.I)

_SVG_SCENE_PROMPT = '''请根据下面她此刻真实的虚拟空间状态，为聊天窗画一张「日系手账简笔画风格」的透明/淡米纸底 SVG 场景图。
【真实房间与物品（只能画这里面真实存在的东西，没有的东西绝不能编造）】
{space_context}

【要画的画面内容】
{prompt_text}

严格要求：
1. 只输出一段合法的 <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 320 220">...</svg> 代码，不要 markdown 代码块，不要解释；
2. 第一层可放一个淡米色圆角手账纸底 <rect x="4" y="4" width="312" height="212" rx="14" fill="#fdfaf2" stroke="#d8cbb8" stroke-width="2"/>；
3. 风格：暖棕色手绘感线条（stroke="#5a4332"，stroke-width="2.5"，stroke-linecap="round"，stroke-linejoin="round"），搭配柔和马卡龙色块；
4. 房间空着的地方就留白，忠实反映真实家具数量，控制在 8~22 个基础矢量元素内，清晰好看。'''


def _ig_conf(conf):
    return (conf or {}).get('image_gen') or {}


def _ark_key(conf):
    ig = _ig_conf(conf)
    k = str(ig.get('api_key') or '').strip()
    if k:
        return k
    return str(((conf or {}).get('vision') or {}).get('api_key') or '').strip()


def _ark_base_url(conf):
    ig = _ig_conf(conf)
    b = str(ig.get('base_url') or '').strip()
    if b:
        return b.rstrip('/')
    vb = str(((conf or {}).get('vision') or {}).get('base_url') or '').strip()
    return (vb or 'https://ark.cn-beijing.volces.com/api/v3').rstrip('/')


def is_enabled(conf):
    ig = _ig_conf(conf)
    if not ig.get('on', False):
        return False
    mode = str(ig.get('mode') or 'ark_seedream').strip().lower()
    if mode == 'local_pool':
        return True
    return bool(_ark_key(conf) and str(ig.get('model') or '').strip())


def split_send_image(raw):
    parts = SEND_IMAGE_BLOCK_RE.findall(raw or '')
    cleaned = SEND_IMAGE_BLOCK_RE.sub('', raw or '')
    m = SEND_IMAGE_TAIL_RE.search(cleaned)
    if m:
        parts.append(m.group(1))
        cleaned = cleaned[:m.start()]
    prompts = [p.strip() for p in parts if p.strip()]
    return cleaned.strip(), (prompts[0] if prompts else '')


def split_send_svg(raw):
    parts = SEND_SVG_BLOCK_RE.findall(raw or '')
    cleaned = SEND_SVG_BLOCK_RE.sub('', raw or '')
    m = SEND_SVG_TAIL_RE.search(cleaned)
    if m:
        parts.append(m.group(1))
        cleaned = cleaned[:m.start()]
    prompts = [p.strip() for p in parts if p.strip()]
    return cleaned.strip(), (prompts[0] if prompts else '')


def _validate_api_http_url(url):
    """校验 API 端点仅允许 http:// 与 https://（拦截 file:// 等非法协议）。"""
    u = str(url or '').strip()
    parsed = urllib.parse.urlparse(u)
    if parsed.scheme.lower() not in ('http', 'https') or not parsed.netloc:
        raise ValueError(f'不允许的生图 API 协议或地址: {u!r}')
    return u


def _validate_public_image_url(url):
    """校验生图结果下载 URL：仅放行 http(s) 且全部解析 IP 必须为公网全局地址（防 SSRF / file:// / 内网）。"""
    u = str(url or '').strip()
    parsed = urllib.parse.urlparse(u)
    scheme = parsed.scheme.lower()
    if scheme not in ('https', 'http') or not parsed.hostname:
        raise ValueError(f'不允许的图片下载协议或地址: {u!r}')
    host = parsed.hostname.strip()
    port = parsed.port or (443 if scheme == 'https' else 80)

    # 若主机名本身是 IP 字面量，先直接校验
    try:
        ip_obj = ipaddress.ip_address(host)
        if not ip_obj.is_global:
            raise ValueError(f'禁止访问非公网 IP 地址: {host}')
        return u
    except ValueError as exc:
        if '禁止访问非公网' in str(exc):
            raise

    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise ValueError(f'图片主机名解析失败: {host}') from exc
    if not infos:
        raise ValueError(f'图片主机名无有效解析记录: {host}')
    for info in infos:
        addr = info[4][0]
        ip_obj = ipaddress.ip_address(addr)
        if not ip_obj.is_global:
            raise ValueError(f'禁止下载指向内网/回环/保留地址的 URL: {host} -> {addr}')
    return u


class _SafePublicRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _validate_public_image_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _read_bounded(resp, max_bytes):
    chunks = []
    total = 0
    while True:
        chunk = resp.read(65536)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise ValueError(f'响应体超出大小上限 ({max_bytes} bytes)')
        chunks.append(chunk)
    return b''.join(chunks)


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


def _save_bytes_as_image(data_dir, raw_bytes, max_side=1280):
    if not raw_bytes or len(raw_bytes) > _MAX_IMAGE_BYTES:
        raise ValueError('图片字节为空或超过 15MB 上限')
    try:
        from PIL import Image
        Image.MAX_IMAGE_PIXELS = _MAX_IMAGE_PIXELS
        with Image.open(io.BytesIO(raw_bytes)) as im_opened:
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
        im.save(buf, format='JPEG', quality=88, optimize=True)
        out_bytes = buf.getvalue()
        out_ext = 'jpg'
    except Exception as exc:
        raise ValueError(f'生图字节解码或防炸弹校验失败，已拒收: {exc}') from exc

    idir = os.path.join(data_dir, 'images')
    os.makedirs(idir, exist_ok=True)
    fname = 'her_%s_%s.%s' % (
        datetime.now().strftime('%Y%m%d_%H%M%S'),
        secrets.token_hex(3),
        out_ext,
    )
    _atomic_write_bytes(os.path.join(idir, fname), out_bytes)
    return fname


def _pick_from_local_pool(data_dir, prompt_text):
    pool_dir = os.path.join(data_dir, 'her_photos')
    if not os.path.isdir(pool_dir):
        return None
    exts = ('.jpg', '.jpeg', '.png', '.webp', '.gif', '.svg')
    files = [fn for fn in os.listdir(pool_dir) if fn.lower().endswith(exts)]
    if not files:
        return None
    words = [w for w in re.split(r'[\s,，。、]+', str(prompt_text or '')) if len(w) >= 2]
    matched = [fn for fn in files if any(w in fn for w in words)]
    chosen = random.choice(matched or files)
    src = os.path.join(pool_dir, chosen)
    idir = os.path.join(data_dir, 'images')
    os.makedirs(idir, exist_ok=True)
    ext = os.path.splitext(chosen)[1].lower() or '.jpg'
    fname = 'her_%s_%s%s' % (
        datetime.now().strftime('%Y%m%d_%H%M%S'),
        secrets.token_hex(3),
        ext,
    )
    dst = os.path.join(idir, fname)
    if ext == '.svg':
        with open(src, 'r', encoding='utf-8', errors='replace') as f:
            raw_svg = f.read()
        clean_svg = prop_artist.sanitize_svg(raw_svg)
        if not clean_svg:
            return None
        io_util.atomic_write_text(dst, clean_svg, encoding='utf-8')
        return fname
    shutil.copy2(src, dst)
    return fname


def _space_scene_summary(data_dir):
    try:
        st = space_mod.load_state(data_dir)
        status = st.get('status') or {}
        loc = status.get('current_location', 'bedroom')
        room = (st.get('rooms') or {}).get(loc) or {}
        room_name = room.get('name', '卧室')
        objs = [o.get('name') for o in (room.get('objects') or []) if o.get('name')]
        inv = ['%s×%s' % (i.get('name'), i.get('count', 1)) for i in (st.get('inventory') or []) if int(i.get('count', 0)) > 0]
        return (
            '当前房间：%s；房间内真实物品：%s；随身物品：%s；当前动作：%s'
            % (room_name, '、'.join(objs) or '空无一物', '、'.join(inv) or '无', status.get('current_action', ''))
        )
    except Exception:
        return '当前房间：简朴的小卧室（单人床、电脑桌、复古小夜灯）'


def _ensure_svg_dimensions(svg_str):
    """通过 ElementTree 确保 SVG 根节点具有显式 width/height，兼容自闭合 <svg/> 与逗号 viewBox（#97）。"""
    if not svg_str:
        return svg_str
    try:
        ET.register_namespace('', 'http://www.w3.org/2000/svg')
        root = ET.fromstring(svg_str)
    except Exception:
        return svg_str
    tag_local = root.tag.rsplit('}', 1)[-1].lower()
    if tag_local != 'svg':
        return svg_str
    # 规范化属性名（兼容小写 viewbox）
    existing = {}
    for k in list(root.attrib.keys()):
        lk = k.lower()
        if lk == 'viewbox' and k != 'viewBox':
            v = root.attrib.pop(k)
            root.set('viewBox', v)
            existing['viewbox'] = v
        else:
            existing[lk] = root.attrib[k]
    w, h = '320', '220'
    vb = existing.get('viewbox') or ''
    if vb:
        parts = [p for p in re.split(r'[\s,]+', vb.strip()) if p]
        if len(parts) == 4:
            try:
                if float(parts[2]) > 0 and float(parts[3]) > 0:
                    w, h = parts[2], parts[3]
            except ValueError:
                pass
    if 'width' not in existing:
        root.set('width', w)
    if 'height' not in existing:
        root.set('height', h)
    return ET.tostring(root, encoding='unicode')


def generate_svg_scene(client, conf, data_dir, prompt_text):
    """通道 A：读取真实空间状态，统一由火山方舟 Seed Pro 生成日系手账风 SVG 并存为 data/images/her_*.svg。
    独立 Ark 配置生效，不再被无关 DeepSeek client is None 守卫阻塞（#97）。"""
    if not data_dir or not str(prompt_text or '').strip():
        return None
    svg_str = None
    if prop_artist._has_ark_seed(conf):
        try:
            from . import world_assets
            prompt = _SVG_SCENE_PROMPT.format(
                space_context=_space_scene_summary(data_dir),
                prompt_text=str(prompt_text)[:300],
            )
            raw = world_assets._call_ark_seed_svg(
                conf,
                '你是日系手账简笔画矢量插画师，只输出一段合法闭合的 <svg>...</svg> 代码，不要解释。',
                prompt,
                timeout=20,
            )
            svg_str = prop_artist.sanitize_svg(raw, default_viewbox='0 0 320 220')
        except Exception:
            svg_str = None
    if not svg_str:
        svg_str = prop_artist.fallback_svg(prompt_text, 'item')
    svg_str = _ensure_svg_dimensions(svg_str)

    idir = os.path.join(data_dir, 'images')
    os.makedirs(idir, exist_ok=True)
    fname = 'her_%s_%s.svg' % (
        datetime.now().strftime('%Y%m%d_%H%M%S'),
        secrets.token_hex(3),
    )
    io_util.atomic_write_text(os.path.join(idir, fname), svg_str, encoding='utf-8')
    return fname


def _enhance_seedream_prompt(prompt_text, data_dir, conf):
    """通道 B 防脑补锁：固定日系清新乡野/小镇简朴氛围 + 同步时段天气 + 禁用大都会。"""
    now = datetime.now()
    h = now.hour
    if 5 <= h < 9:
        light = '清晨柔和微光'
    elif 9 <= h < 17:
        light = '白天自然柔光'
    elif 17 <= h < 20:
        light = '傍晚温暖橘色夕阳'
    else:
        light = '夜晚安静暖黄小灯与深蓝夜色'

    weather_note = ''
    try:
        w = weather_mod._fresh_cached_snap(data_dir, conf)
        if isinstance(w, dict) and w.get('desc'):
            if w.get('temp') is not None:
                weather_note = '，当前天气：%s（约%d°C）' % (w['desc'], int(round(float(w['temp']))))
            else:
                weather_note = '，当前天气：%s' % w['desc']
    except Exception:
        pass

    space_note = ''
    try:
        st = space_mod.load_state(data_dir)
        loc = (st.get('status') or {}).get('current_location', 'bedroom')
        room = (st.get('rooms') or {}).get(loc) or {}
        if loc != 'outside':
            objs = [o.get('name') for o in (room.get('objects') or []) if o.get('name')]
            space_note = '，简朴木质小屋%s内（仅陈设：%s，简单留白无豪华装修）' % (
                room.get('name', '房间'), '、'.join(objs) or '少量日常物件')
        else:
            space_note = '，安静的乡野小镇、老旧木栈道或街角小店环境'
    except Exception:
        pass

    style_lock = (
        '日系清新动画插画风格（cozy anime slice-of-life illustration），柔和自然光，'
        '低饱和暖色调，第一人称随手拍生活视角，%s%s%s。'
        '严禁出现现代摩天大楼、繁华大都市夜景、霓虹灯、赛博朋克或欧美城市天际线。'
    ) % (light, weather_note, space_note)
    return '%s 画面内容：%s' % (style_lock, str(prompt_text or '').strip()[:360])


def _generate_ark_seedream(conf, data_dir, prompt_text):
    ig = _ig_conf(conf)
    key = _ark_key(conf)
    model_id = str(ig.get('model') or '').strip()
    if not key or not model_id:
        return None
    url = _validate_api_http_url(_ark_base_url(conf) + '/images/generations')
    size = str(ig.get('size') or '2K').strip()
    try:
        to = max(10.0, float(ig.get('timeout', 45) or 45))
    except (TypeError, ValueError):
        to = 45.0

    enhanced = _enhance_seedream_prompt(prompt_text, data_dir, conf)
    payload = {
        'model': model_id,
        'prompt': enhanced[:600],
        'size': size,
        'response_format': 'url',
        'watermark': False,
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode('utf-8'),
        headers={
            'Content-Type': 'application/json',
            'Authorization': 'Bearer ' + key,
        },
        method='POST',
    )
    with urllib.request.urlopen(req, timeout=to) as resp:
        data = json.loads(_read_bounded(resp, _MAX_JSON_BYTES).decode('utf-8', errors='replace'))
    items = data.get('data') or []
    if not items:
        return None
    first = items[0]
    if first.get('b64_json'):
        b64_str = str(first['b64_json'])
        if len(b64_str) > 21 * 1024 * 1024:
            raise ValueError('生图 base64 超出大小上限')
        raw_bytes = base64.b64decode(b64_str)
        return _save_bytes_as_image(data_dir, raw_bytes)
    if first.get('url'):
        img_url = _validate_public_image_url(first['url'])
        opener = urllib.request.build_opener(_SafePublicRedirectHandler())
        with opener.open(img_url, timeout=to) as img_resp:
            return _save_bytes_as_image(data_dir, _read_bounded(img_resp, _MAX_IMAGE_BYTES))
    return None


def generate_and_save(conf, data_dir, prompt_text):
    """通道 B 生成或选取图片存入 data/images/，失败静默返回 None。"""
    if not is_enabled(conf) or not data_dir or not str(prompt_text or '').strip():
        return None
    mode = str(_ig_conf(conf).get('mode') or 'ark_seedream').strip().lower()
    if mode == 'local_pool':
        try:
            return _pick_from_local_pool(data_dir, prompt_text)
        except Exception:
            return None
    try:
        fname = _generate_ark_seedream(conf, data_dir, prompt_text)
        if fname:
            return fname
    except Exception:
        pass
    try:
        return _pick_from_local_pool(data_dir, prompt_text)
    except Exception:
        return None


# ---------- 主动发图每日限流阀门 ----------

def _proactive_meta_path(data_dir):
    return os.path.join(data_dir, 'proactive_image_meta.json')


def _read_proactive_meta_unlocked(data_dir):
    p = _proactive_meta_path(data_dir)
    if not data_dir or not os.path.isfile(p):
        return {}
    try:
        with open(p, encoding='utf-8') as f:
            meta = json.load(f)
        return meta if isinstance(meta, dict) else {}
    except Exception:
        return {}


def _safe_meta_count(meta, today):
    """安全读取今日已用次数（容错 count: null / 非法字符串，#56）。"""
    if not isinstance(meta, dict) or meta.get('date') != today:
        return 0
    try:
        return max(0, int(meta.get('count') or 0))
    except (TypeError, ValueError):
        return 0


def _can_proactive_unlocked(data_dir, conf, now):
    ig = _ig_conf(conf)
    if not ig.get('proactive_on', True) or not is_enabled(conf):
        return False
    today = now.strftime('%Y-%m-%d')
    try:
        limit = max(0, int(ig.get('proactive_daily_limit', 2)))
    except (TypeError, ValueError):
        limit = 2
    if limit <= 0:
        return False
    try:
        cd_hours = max(0.0, float(ig.get('proactive_cooldown_hours', 4)))
    except (TypeError, ValueError):
        cd_hours = 4.0

    meta = _read_proactive_meta_unlocked(data_dir)
    count = _safe_meta_count(meta, today)
    if count >= limit:
        return False
    last_ts = meta.get('last_ts')
    if last_ts:
        try:
            dt = datetime.strptime(str(last_ts)[:19], '%Y-%m-%d %H:%M:%S')
            if (now - dt).total_seconds() < cd_hours * 3600:
                return False
        except ValueError:
            pass
    return True


def can_proactive_image(data_dir, conf, now=None):
    now = now or datetime.now()
    with _PROACTIVE_META_LOCK:
        return _can_proactive_unlocked(data_dir, conf, now)


def reserve_proactive_image(data_dir, conf, now=None):
    """原子检查并预占今日主动生图额度（配合 release_proactive_image 失败回滚，彻底防并发超限，#56）。"""
    now = now or datetime.now()
    today = now.strftime('%Y-%m-%d')
    with _PROACTIVE_META_LOCK:
        if not _can_proactive_unlocked(data_dir, conf, now):
            return False
        meta = _read_proactive_meta_unlocked(data_dir)
        prev_last_ts = meta.get('last_ts') or ''
        count = _safe_meta_count(meta, today) + 1
        out = {
            'date': today,
            'count': count,
            'last_ts': now.strftime('%Y-%m-%d %H:%M:%S'),
            'prev_last_ts': prev_last_ts,
        }
        try:
            io_util.atomic_write_json(_proactive_meta_path(data_dir), out)
            return True
        except Exception:
            return False


def release_proactive_image(data_dir, now=None):
    """生图失败时原子回滚一次已预占的主动生图额度（#56）。"""
    now = now or datetime.now()
    today = now.strftime('%Y-%m-%d')
    with _PROACTIVE_META_LOCK:
        meta = _read_proactive_meta_unlocked(data_dir)
        count = _safe_meta_count(meta, today)
        if count <= 0:
            return False
        new_count = count - 1
        out = {
            'date': today,
            'count': new_count,
            'last_ts': meta.get('prev_last_ts') or '',
        }
        try:
            io_util.atomic_write_json(_proactive_meta_path(data_dir), out)
            return True
        except Exception:
            return False


def record_proactive_image(data_dir, now=None):
    now = now or datetime.now()
    today = now.strftime('%Y-%m-%d')
    p = _proactive_meta_path(data_dir)
    with _PROACTIVE_META_LOCK:
        meta = _read_proactive_meta_unlocked(data_dir)
        count = _safe_meta_count(meta, today) + 1
        out = {'date': today, 'count': count, 'last_ts': now.strftime('%Y-%m-%d %H:%M:%S')}
        try:
            io_util.atomic_write_json(p, out)
        except Exception:
            pass


def proactive_status(data_dir, conf, now=None):
    """供检修面板展示的只读状态摘要。"""
    ig = _ig_conf(conf)
    now = now or datetime.now()
    today = now.strftime('%Y-%m-%d')
    try:
        limit = max(0, int(ig.get('proactive_daily_limit', 2)))
    except (TypeError, ValueError):
        limit = 2
    with _PROACTIVE_META_LOCK:
        meta = _read_proactive_meta_unlocked(data_dir) if data_dir else {}
        used = _safe_meta_count(meta, today)
        can_now = _can_proactive_unlocked(data_dir, conf, now) if data_dir else False
    return {
        'on': is_enabled(conf),
        'mode': str(ig.get('mode') or 'ark_seedream'),
        'model': str(ig.get('model') or ''),
        'proactive_on': bool(ig.get('proactive_on', True)),
        'today_used': used,
        'daily_limit': limit,
        'can_send_now': can_now,
    }
