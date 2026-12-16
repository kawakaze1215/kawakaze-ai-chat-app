"""桌宠手账风 SVG 道具贴纸生成器（2026-11-29 Prop GUI Artist）。

职责：
1. 本地缓存优先：按规范化道具名哈希缓存到 <data_dir>/space_assets/*.svg，命中零开销；
2. 异步 LLM 生成：未命中时后台调用轻量对话模型生成日系手账风透明矢量贴纸，带超时兜底；
3. XML 安全清洗：剥离 script / foreignObject / on* / 外链，并用 ElementTree 校验合法性；
4. 内置手账风兜底图标：离线、无 Key 或生成超时时自动回退到本地内置精美矢量图。
"""
import concurrent.futures
import hashlib
import os
import re
import threading
import xml.etree.ElementTree as ET

from . import io_util

_SVG_BLOCK_RE = re.compile(r'<svg\b[^>]*?(?:/>|>.*?</svg>)', re.S | re.I)
_DOCTYPE_ENTITY_RE = re.compile(
    r'<!DOCTYPE\b[^>\[]*(?:\[[\s\S]*?\])?\s*>|<!ENTITY\b[^>]*>',
    re.I,
)
_DANGEROUS_VAL_RE = re.compile(
    r'(?:javascript|vbscript|data)\s*:|expression\s*\(|@import\b',
    re.I,
)
_URL_REF_RE = re.compile(r'url\s*\(\s*["\']?([^"\')\s]+)["\']?\s*\)', re.I)
_LOCAL_FRAG_RE = re.compile(r'^#[A-Za-z_][A-Za-z0-9_.-]*$')
_VIEWBOX_NUM_RE = re.compile(r'^[+-]?(?:\d+\.?\d*|\.\d+)$')

# 严格 XML 元素白名单（彻底剥离 script/style/animate*/set/foreignObject/image/use/a/iframe 等，#1）
_ALLOWED_SVG_TAGS = {
    'svg': 'svg',
    'g': 'g',
    'defs': 'defs',
    'title': 'title',
    'desc': 'desc',
    'path': 'path',
    'rect': 'rect',
    'circle': 'circle',
    'ellipse': 'ellipse',
    'line': 'line',
    'polyline': 'polyline',
    'polygon': 'polygon',
    'text': 'text',
    'tspan': 'tspan',
    'lineargradient': 'linearGradient',
    'radialgradient': 'radialGradient',
    'stop': 'stop',
    'clippath': 'clipPath',
    'mask': 'mask',
    'pattern': 'pattern',
    'filter': 'filter',
    'fegaussianblur': 'feGaussianBlur',
    'fedropshadow': 'feDropShadow',
    'feoffset': 'feOffset',
    'feblend': 'feBlend',
    'fecolormatrix': 'feColorMatrix',
}

# 严格属性白名单（小写键 -> 规范化属性名；此外仅放行安全的 data-room/data-item/data-name）
_ALLOWED_SVG_ATTRS = {
    'id': 'id', 'class': 'class', 'viewbox': 'viewBox',
    'width': 'width', 'height': 'height',
    'x': 'x', 'y': 'y', 'x1': 'x1', 'y1': 'y1', 'x2': 'x2', 'y2': 'y2',
    'cx': 'cx', 'cy': 'cy', 'r': 'r', 'rx': 'rx', 'ry': 'ry',
    'd': 'd', 'points': 'points', 'transform': 'transform',
    'fill': 'fill', 'fill-opacity': 'fill-opacity', 'fill-rule': 'fill-rule',
    'stroke': 'stroke', 'stroke-width': 'stroke-width',
    'stroke-linecap': 'stroke-linecap', 'stroke-linejoin': 'stroke-linejoin',
    'stroke-dasharray': 'stroke-dasharray', 'stroke-dashoffset': 'stroke-dashoffset',
    'stroke-opacity': 'stroke-opacity', 'stroke-miterlimit': 'stroke-miterlimit',
    'opacity': 'opacity', 'stop-color': 'stop-color', 'stop-opacity': 'stop-opacity',
    'offset': 'offset', 'gradientunits': 'gradientUnits',
    'gradienttransform': 'gradientTransform', 'spreadmethod': 'spreadMethod',
    'fx': 'fx', 'fy': 'fy', 'fr': 'fr',
    'clip-path': 'clip-path', 'clip-rule': 'clip-rule',
    'mask': 'mask', 'filter': 'filter', 'stddeviation': 'stdDeviation',
    'dx': 'dx', 'dy': 'dy', 'flood-color': 'flood-color', 'flood-opacity': 'flood-opacity',
    'in': 'in', 'in2': 'in2', 'mode': 'mode', 'result': 'result',
    'type': 'type', 'values': 'values',
    'color-interpolation-filters': 'color-interpolation-filters',
    'filterunits': 'filterUnits', 'patternunits': 'patternUnits',
    'patterntransform': 'patternTransform', 'preserveaspectratio': 'preserveAspectRatio',
    'font-family': 'font-family', 'font-size': 'font-size',
    'font-weight': 'font-weight', 'font-style': 'font-style',
    'text-anchor': 'text-anchor', 'dominant-baseline': 'dominant-baseline',
    'letter-spacing': 'letter-spacing', 'text-decoration': 'text-decoration',
    'visibility': 'visibility', 'display': 'display',
    'paint-order': 'paint-order', 'vector-effect': 'vector-effect',
    'pointer-events': 'pointer-events', 'style': 'style',
    'href': 'href', 'data-room': 'data-room', 'data-item': 'data-item', 'data-name': 'data-name',
}

_MAX_CACHE_FILES = 200
_CACHE_LOCK = threading.Lock()
_INFLIGHT_LOCK = threading.Lock()
_INFLIGHT_WAITERS = {}  # real_cpath -> list[(emit_fn, payload_builder)]
_POOL_LOCK = threading.Lock()
_POOL = None


def _get_pool():
    global _POOL
    if _POOL is not None:
        return _POOL
    with _POOL_LOCK:
        if _POOL is None:
            _POOL = concurrent.futures.ThreadPoolExecutor(
                max_workers=2,
                thread_name_prefix='prop_artist',
            )
        return _POOL

_PROMPT = '''请为一个桌面宠物气泡绘制一个“日系手账贴纸风”的扁平矢量小图标。
道具名称：{item_name}（类别：{category}）

严格要求：
1. 只输出一段合法的 <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 120 120">...</svg> 代码，不要 markdown 代码块，不要任何解释文字；
2. 背景完全透明（不要加任何满屏背景矩形）；
3. 风格：暖棕色手绘感描边（stroke="#5a4332"，stroke-width="3"，stroke-linecap="round"，stroke-linejoin="round"），搭配柔和马卡龙填充色；
4. 图形简洁居中（坐标尽量落在 18~102 之间），总路径数控制在 3~10 个基础标签（path/circle/rect/ellipse/line）内。'''

_FALLBACK_SVGS = {
    'food': (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 120 120">'
        '<ellipse cx="60" cy="88" rx="34" ry="8" fill="#f2d7c4" opacity="0.55"/>'
        '<path d="M28 74 C28 46, 92 46, 92 74 C92 84, 28 84, 28 74 Z" '
        'fill="#fff6f0" stroke="#5a4332" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"/>'
        '<path d="M46 49 C48 34, 72 34, 74 49 C68 55, 52 55, 46 49 Z" '
        'fill="#ff8fa3" stroke="#5a4332" stroke-width="3" stroke-linejoin="round"/>'
        '<path d="M55 37 L60 28 L65 37" fill="none" stroke="#6aa84f" stroke-width="3" stroke-linecap="round"/>'
        '<circle cx="48" cy="68" r="2.5" fill="#5a4332"/>'
        '<circle cx="72" cy="68" r="2.5" fill="#5a4332"/>'
        '</svg>'
    ),
    'tea': (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 120 120">'
        '<path d="M34 48 H80 V78 C80 90, 34 90, 34 78 Z" '
        'fill="#e6f4ea" stroke="#5a4332" stroke-width="3" stroke-linejoin="round"/>'
        '<path d="M80 54 C93 54, 93 74, 80 74" fill="none" stroke="#5a4332" stroke-width="3" stroke-linecap="round"/>'
        '<path d="M46 36 Q43 28 48 22 M60 36 Q57 26 62 20 M72 36 Q69 28 74 22" '
        'fill="none" stroke="#9bb7a5" stroke-width="2.5" stroke-linecap="round"/>'
        '</svg>'
    ),
    'device': (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 120 120">'
        '<rect x="36" y="22" width="48" height="76" rx="10" '
        'fill="#d9eef7" stroke="#5a4332" stroke-width="3"/>'
        '<rect x="42" y="32" width="36" height="50" rx="4" '
        'fill="#ffffff" stroke="#5a4332" stroke-width="2.2"/>'
        '<circle cx="60" cy="90" r="3" fill="#5a4332"/>'
        '<path d="M50 54 L57 61 L71 47" fill="none" stroke="#6ea8d6" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"/>'
        '</svg>'
    ),
    'plant': (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 120 120">'
        '<path d="M42 68 H78 L72 96 H48 Z" fill="#e6a57e" stroke="#5a4332" stroke-width="3" stroke-linejoin="round"/>'
        '<path d="M60 68 V42" fill="none" stroke="#5a4332" stroke-width="3" stroke-linecap="round"/>'
        '<path d="M60 54 C44 50, 38 36, 52 32 C60 34, 62 44, 60 54 Z" fill="#9bd39e" stroke="#5a4332" stroke-width="2.8"/>'
        '<path d="M60 48 C76 44, 82 30, 68 26 C60 28, 58 38, 60 48 Z" fill="#7ec482" stroke="#5a4332" stroke-width="2.8"/>'
        '</svg>'
    ),
    'outdoor': (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 120 120">'
        '<circle cx="84" cy="34" r="11" fill="#ffd97d" stroke="#5a4332" stroke-width="2.8"/>'
        '<path d="M22 82 Q44 56 64 76 T100 72" fill="none" stroke="#6ea8d6" stroke-width="3.5" stroke-linecap="round"/>'
        '<path d="M26 92 Q50 76 74 90 T102 86" fill="none" stroke="#9ac9e8" stroke-width="3" stroke-linecap="round"/>'
        '<path d="M36 62 L50 38 L66 62 Z" fill="#a8d5ba" stroke="#5a4332" stroke-width="2.8" stroke-linejoin="round"/>'
        '</svg>'
    ),
    'default': (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 120 120">'
        '<path d="M60 22 L69 44 L93 46 L74 62 L80 86 L60 73 L40 86 L46 62 L27 46 L51 44 Z" '
        'fill="#ffe599" stroke="#5a4332" stroke-width="3" stroke-linejoin="round"/>'
        '</svg>'
    ),
}


def is_enabled(conf):
    sec = (conf or {}).get('space', {})
    if not sec.get('enabled', True):
        return False
    return bool(sec.get('prop_gui_enabled', True))


def _assets_dir(data_dir, conf):
    """返回安全的道具缓存目录：禁止绝对路径或 `..` 逃逸出 data_dir，越界强制回退 space_assets（#17）。"""
    base_dir = os.path.realpath(data_dir or 'data')
    default_dir = os.path.join(base_dir, 'space_assets')
    rel = str((conf or {}).get('space', {}).get('prop_assets_dir') or 'space_assets').strip()
    if rel.startswith('data/') or rel.startswith('data\\'):
        rel = rel[5:]
    if not rel or os.path.isabs(rel) or '\x00' in rel:
        return default_dir
    cand = os.path.realpath(os.path.join(base_dir, rel))
    if not cand.startswith(base_dir + os.sep):
        return default_dir
    return cand


def _cache_path(data_dir, conf, item_name):
    key = hashlib.sha1(str(item_name or '').strip().lower().encode('utf-8')).hexdigest()[:12]
    return os.path.join(_assets_dir(data_dir, conf), 'prop_%s.svg' % key)


def fallback_svg(item_name, category='item'):
    name = str(item_name or '')
    cat = str(category or '').lower()
    if any(k in name for k in ('茶', '咖啡', '奶')):
        return _FALLBACK_SVGS['tea']
    if cat == 'food' or any(k in name for k in ('大福', '蛋糕', '面包', '点心', '糖')):
        return _FALLBACK_SVGS['food']
    if cat == 'device' or any(k in name for k in ('手机', '电脑', '掌机')):
        return _FALLBACK_SVGS['device']
    if any(k in name for k in ('绿植', '花', '多肉')):
        return _FALLBACK_SVGS['plant']
    if cat == 'place' or any(k in name for k in ('钓鱼', '公园', '咖啡店', '杂货')):
        return _FALLBACK_SVGS['outdoor']
    return _FALLBACK_SVGS['default']


def _local_name(name):
    s = str(name or '')
    if '}' in s:
        s = s.rsplit('}', 1)[-1]
    if ':' in s:
        s = s.rsplit(':', 1)[-1]
    return s


def _normalize_viewbox(raw_vb):
    """规范化 viewBox（支持空格或逗号分隔，如 '0,0,320,220' -> '0 0 320 220'，#97）。"""
    parts = [p for p in re.split(r'[\s,]+', str(raw_vb or '').strip()) if p]
    if len(parts) != 4:
        return None
    if not all(_VIEWBOX_NUM_RE.fullmatch(p) for p in parts):
        return None
    try:
        if float(parts[2]) <= 0 or float(parts[3]) <= 0:
            return None
    except ValueError:
        return None
    return ' '.join(parts)


def _attr_value_safe(attr_key, val):
    """校验属性值安全性：拦截 javascript:/data:/vbscript:/expression() 与外链 url()/href（#1）。"""
    s = str(val or '').strip()
    compact = re.sub(r'[\x00-\x20]+', '', s)
    if _DANGEROUS_VAL_RE.search(compact):
        return None
    if attr_key == 'href':
        return s if _LOCAL_FRAG_RE.fullmatch(s) else None
    for m in _URL_REF_RE.finditer(s):
        ref = m.group(1).strip()
        if not _LOCAL_FRAG_RE.fullmatch(ref):
            return None
    if attr_key == 'viewBox':
        return _normalize_viewbox(s)
    return s


def _rebuild_clean_element(src_el):
    local = _local_name(src_el.tag).lower()
    canon_tag = _ALLOWED_SVG_TAGS.get(local)
    if not canon_tag:
        return None
    dst = ET.Element(canon_tag)
    for k, v in src_el.attrib.items():
        lk = _local_name(k).lower()
        if lk.startswith('on') or lk == 'xmlns':
            continue
        canon_attr = _ALLOWED_SVG_ATTRS.get(lk)
        if not canon_attr:
            continue
        safe_v = _attr_value_safe(canon_attr, v)
        if safe_v is not None:
            dst.set(canon_attr, safe_v)
    if canon_tag in ('text', 'tspan', 'title', 'desc'):
        if src_el.text:
            dst.text = src_el.text
    for child in src_el:
        clean_child = _rebuild_clean_element(child)
        if clean_child is not None:
            dst.append(clean_child)
    return dst


def sanitize_svg(raw, default_viewbox='0 0 120 120'):
    """基于 XML ElementTree 的严格白名单 SVG 重建清洗（#1 / #97）。

    - 剥离 <!DOCTYPE>/<!ENTITY>（防 XXE / 实体扩展）；
    - 仅放行安全矢量绘图元素，彻底移除 script/style/animate*/set/foreignObject/image/use/a/iframe；
    - 剥离全部 on*（含大小写与命名空间前缀）、javascript:/data: 及外链 href/url()；
    - 兼容自闭合 <svg/>、逗号分隔 viewBox 与大小写 viewbox 归一化，自动补齐 xmlns。
    """
    src = str(raw or '')
    if not src:
        return None
    src = _DOCTYPE_ENTITY_RE.sub('', src)
    if re.search(r'<!(?:DOCTYPE|ENTITY)\b', src, re.I):
        return None
    m = _SVG_BLOCK_RE.search(src)
    if not m:
        return None
    svg_text = m.group(0)
    try:
        parsed = ET.fromstring(svg_text)
    except Exception:
        return None
    if _local_name(parsed.tag).lower() != 'svg':
        return None
    clean_root = _rebuild_clean_element(parsed)
    if clean_root is None:
        return None
    clean_root.set('xmlns', 'http://www.w3.org/2000/svg')
    if 'viewBox' not in clean_root.attrib and default_viewbox:
        norm_vb = _normalize_viewbox(default_viewbox)
        if norm_vb:
            clean_root.set('viewBox', norm_vb)
    return ET.tostring(clean_root, encoding='unicode')


def _is_offline_stub_key(key):
    low = str(key or '').strip().lower()
    return (
        not low
        or low.startswith('offline-')
        or low.startswith('stub-')
        or low.startswith('test-offline')
    )


def _has_ark_seed(conf):
    v = (conf or {}).get('vision') or {}
    key = str(v.get('api_key') or '').strip()
    return bool(
        v.get('on', True)
        and str(v.get('base_url') or '').strip()
        and key and not _is_offline_stub_key(key)
        and str(v.get('model') or '').strip()
    )


def _generate_svg_sync(client, conf, item_name, category):
    """统一走火山方舟 Seed Pro 绘制手账风贴纸 SVG（不再调用 DeepSeek）。"""
    if not _has_ark_seed(conf):
        return None
    try:
        to = max(35.0, float((conf or {}).get('space', {}).get('prop_timeout_sec', 35) or 35))
    except (TypeError, ValueError):
        to = 35.0
    try:
        from . import world_assets
        raw = world_assets._call_ark_seed_svg(
            conf,
            '你是日系手账贴纸矢量插画师，只输出一段合法闭合的 <svg>...</svg> 代码，不要解释。',
            _PROMPT.format(item_name=item_name, category=category),
            timeout=to,
            max_tokens=2400,
        )
        return sanitize_svg(raw)
    except Exception:
        return None


def _evict_cache_if_needed(dir_path, max_files=_MAX_CACHE_FILES):
    """space_assets 缓存超上限时按 mtime 淘汰最老文件（#55）。"""
    try:
        if not os.path.isdir(dir_path):
            return
        svgs = []
        for fn in os.listdir(dir_path):
            if fn.lower().endswith('.svg'):
                fp = os.path.join(dir_path, fn)
                if os.path.isfile(fp):
                    try:
                        svgs.append((os.path.getmtime(fp), fp))
                    except OSError:
                        pass
        if len(svgs) <= max_files:
            return
        svgs.sort(key=lambda x: x[0])
        for _, old_fp in svgs[:len(svgs) - max_files]:
            try:
                os.unlink(old_fp)
            except OSError:
                pass
    except Exception:
        pass


def _save_cache(path, svg_text, max_files=_MAX_CACHE_FILES):
    with _CACHE_LOCK:
        try:
            io_util.atomic_write_text(path, svg_text, encoding='utf-8')
            _evict_cache_if_needed(os.path.dirname(os.path.abspath(path)), max_files=max_files)
        except Exception:
            pass


def _duration_ms(conf, category):
    sec = (conf or {}).get('space', {})
    try:
        if str(category).lower() == 'food':
            return max(5000, int(sec.get('prop_consume_ms', 45000)))
        return max(5000, int(sec.get('prop_default_ms', 90000)))
    except (TypeError, ValueError):
        return 45000 if str(category).lower() == 'food' else 90000


def dispatch_prop(client, data_dir, conf, prop_event, emit_fn):
    """命中缓存立刻推；未命中时经有界线程池 + _INFLIGHT 去重异步生成，独立 Ark 配置不依赖 DeepSeek client（#55/#97）。"""
    if not is_enabled(conf) or not prop_event or not callable(emit_fn):
        return
    item_name = str(prop_event.get('item_name') or '').strip()
    if not item_name:
        return
    category = str(prop_event.get('category') or 'item')
    pet_effect = str(prop_event.get('pet_effect') or 'gentle_bob')
    dur_ms = _duration_ms(conf, category)
    cpath = _cache_path(data_dir, conf, item_name)

    def _build_payload(svg_str):
        return {
            'item_name': item_name,
            'category': category,
            'svg': svg_str,
            'pet_effect': pet_effect,
            'duration_ms': dur_ms,
            'animate_draw': True,
        }

    if os.path.isfile(cpath):
        try:
            with open(cpath, encoding='utf-8') as f:
                cached = sanitize_svg(f.read())
            if cached:
                emit_fn(_build_payload(cached))
                return
        except Exception:
            pass

    if not _has_ark_seed(conf):
        emit_fn(_build_payload(fallback_svg(item_name, category)))
        return

    inflight_key = os.path.realpath(cpath)
    with _INFLIGHT_LOCK:
        waiters = _INFLIGHT_WAITERS.get(inflight_key)
        if waiters is not None:
            waiters.append((emit_fn, _build_payload))
            return
        _INFLIGHT_WAITERS[inflight_key] = [(emit_fn, _build_payload)]

    def _bg():
        svg_str = None
        try:
            svg_str = _generate_svg_sync(client, conf, item_name, category)
            if svg_str:
                _save_cache(cpath, svg_str)
            else:
                svg_str = fallback_svg(item_name, category)
        except Exception:
            svg_str = fallback_svg(item_name, category)
        finally:
            with _INFLIGHT_LOCK:
                pending = _INFLIGHT_WAITERS.pop(inflight_key, [])
        for fn, builder in pending:
            try:
                fn(builder(svg_str))
            except Exception:
                pass

    _get_pool().submit(_bg)
