# -*- coding: utf-8 -*-
"""2.5D 绘本矢量虚拟空间资产库与异步增量绘制管理器（data/world_assets/）。

职责：
1. 维护永久固化的空房间底图（room_base.svg）、独立家具仓库（furniture/*.svg）、
   户外“战争迷雾开图”缓存（scenes/<location_id>.svg + scenes_catalog.json）、
   家具全量登记表（furniture_catalog.json，只增不删）与当前布局（active_layout.json）；
2. 对接火山方舟 Seed（复用 config.toml [vision] 配置），在后台线程异步绘制
   首次开图户外场景与新增家具摆件（内嵌 room_base.svg / bed.svg Few-shot 样板）；
3. 双重安全护栏：
   - 复用 prop_artist.sanitize_svg() 强力清洗 XML/SVG；
   - 原子落盘（tempfile + os.replace）后再触发回调广播 SSE；
   - 断网/超时降级内置兜底图时标记 is_fallback=True，不永久锁死缓存；
   - 替换旧家具时仅置 in_storage=True 收进储藏室，严禁删除原 SVG 文件。
"""
import copy
import hashlib
import json
import os
import re
import tempfile
import threading
import urllib.parse
import urllib.request
from datetime import datetime

from . import io_util, prop_artist, world_svg_kit

_LOCK = threading.RLock()
_INFLIGHT_LOCK = threading.Lock()
_INFLIGHT = set()
_TS_FMT = '%Y-%m-%d %H:%M:%S'

_DEFAULT_CATALOG = [
    {'id': 'bed', 'name': '单人床', 'category': 'furniture', 'file': 'furniture/bed.svg',
     'created_at': '2026-12-01 00:00:00', 'is_builtin': True, 'is_fallback': False, 'source': 'builtin'},
    {'id': 'desk', 'name': '电脑桌', 'category': 'furniture', 'file': 'furniture/desk.svg',
     'created_at': '2026-12-01 00:00:00', 'is_builtin': True, 'is_fallback': False, 'source': 'builtin'},
    {'id': 'sofa', 'name': '布艺沙发', 'category': 'furniture', 'file': 'furniture/sofa.svg',
     'created_at': '2026-12-01 00:00:00', 'is_builtin': True, 'is_fallback': False, 'source': 'builtin'},
    {'id': 'coffee_table', 'name': '小茶几', 'category': 'furniture', 'file': 'furniture/coffee_table.svg',
     'created_at': '2026-12-01 00:00:00', 'is_builtin': True, 'is_fallback': False, 'source': 'builtin'},
    {'id': 'fridge', 'name': '小冰箱', 'category': 'furniture', 'file': 'furniture/fridge.svg',
     'created_at': '2026-12-01 00:00:00', 'is_builtin': True, 'is_fallback': False, 'source': 'builtin'},
    {'id': 'corkboard', 'name': '墙面软木板', 'category': 'decoration', 'file': 'furniture/corkboard.svg',
     'created_at': '2026-12-01 00:00:00', 'is_builtin': True, 'is_fallback': False, 'source': 'builtin'},
    {'id': 'storage_box', 'name': '收纳小木箱', 'category': 'furniture', 'file': 'furniture/storage_box.svg',
     'created_at': '2026-12-02 00:00:00', 'is_builtin': True, 'is_fallback': False, 'source': 'builtin'},
]

_DEFAULT_ROOMS_CATALOG = [
    {
        'id': 'bedroom', 'name': '卧室', 'file': 'rooms/bedroom.svg', 'ready': True,
        'default_spot': {'x': 388, 'y': 374},
        'extra_slots': [
            {'slot_id': 'br_1', 'x': 182, 'y': 366, 'scale': 0.62, 'z_index': 26, 'char_spot': {'x': 216, 'y': 374}},
            {'slot_id': 'br_2', 'x': 356, 'y': 272, 'scale': 0.60, 'z_index': 15, 'char_spot': {'x': 364, 'y': 302}},
            {'slot_id': 'br_3', 'x': 364, 'y': 456, 'scale': 0.62, 'z_index': 38, 'char_spot': {'x': 364, 'y': 424}},
            {'slot_id': 'br_4', 'x': 524, 'y': 398, 'scale': 0.62, 'z_index': 34, 'char_spot': {'x': 490, 'y': 392}},
            {'slot_id': 'br_5', 'x': 462, 'y': 448, 'scale': 0.60, 'z_index': 40, 'char_spot': {'x': 438, 'y': 422}},
        ],
    },
    {
        'id': 'living_room', 'name': '客厅', 'file': 'rooms/living_room.svg', 'ready': True,
        'default_spot': {'x': 400, 'y': 380},
        'extra_slots': [
            {'slot_id': 'lr_1', 'x': 196, 'y': 362, 'scale': 0.64, 'z_index': 24, 'char_spot': {'x': 230, 'y': 370}},
            {'slot_id': 'lr_2', 'x': 492, 'y': 292, 'scale': 0.62, 'z_index': 18, 'char_spot': {'x': 468, 'y': 318}},
            {'slot_id': 'lr_3', 'x': 566, 'y': 356, 'scale': 0.62, 'z_index': 26, 'char_spot': {'x': 528, 'y': 364}},
            {'slot_id': 'lr_4', 'x': 270, 'y': 442, 'scale': 0.62, 'z_index': 38, 'char_spot': {'x': 304, 'y': 424}},
            {'slot_id': 'lr_5', 'x': 516, 'y': 434, 'scale': 0.60, 'z_index': 38, 'char_spot': {'x': 480, 'y': 414}},
        ],
    },
    {
        'id': 'kitchen', 'name': '厨房', 'file': 'rooms/kitchen.svg', 'ready': True,
        'default_spot': {'x': 412, 'y': 376},
        'extra_slots': [
            {'slot_id': 'kt_1', 'x': 224, 'y': 374, 'scale': 0.60, 'z_index': 26, 'char_spot': {'x': 258, 'y': 378}},
            {'slot_id': 'kt_2', 'x': 368, 'y': 448, 'scale': 0.60, 'z_index': 38, 'char_spot': {'x': 376, 'y': 414}},
            {'slot_id': 'kt_3', 'x': 512, 'y': 420, 'scale': 0.60, 'z_index': 36, 'char_spot': {'x': 476, 'y': 406}},
            {'slot_id': 'kt_4', 'x': 582, 'y': 374, 'scale': 0.58, 'z_index': 28, 'char_spot': {'x': 540, 'y': 374}},
        ],
    },
    {
        'id': 'bathroom', 'name': '卫生间', 'file': 'rooms/bathroom.svg', 'ready': True,
        'default_spot': {'x': 404, 'y': 378},
        'extra_slots': [
            {'slot_id': 'bt_1', 'x': 234, 'y': 398, 'scale': 0.58, 'z_index': 28, 'char_spot': {'x': 268, 'y': 394}},
            {'slot_id': 'bt_2', 'x': 496, 'y': 424, 'scale': 0.58, 'z_index': 36, 'char_spot': {'x': 462, 'y': 408}},
            {'slot_id': 'bt_3', 'x': 374, 'y': 454, 'scale': 0.58, 'z_index': 38, 'char_spot': {'x': 380, 'y': 420}},
        ],
    },
    {
        'id': 'courtyard', 'name': '小庭院', 'file': 'rooms/courtyard.svg', 'ready': True,
        'default_spot': {'x': 454, 'y': 304},
        'extra_slots': [
            {'slot_id': 'cy_1', 'x': 198, 'y': 309, 'scale': 0.60, 'z_index': 22, 'char_spot': {'x': 236, 'y': 318}},
            {'slot_id': 'cy_2', 'x': 447, 'y': 263, 'scale': 0.60, 'z_index': 18, 'char_spot': {'x': 454, 'y': 292}},
            {'slot_id': 'cy_3', 'x': 333, 'y': 429, 'scale': 0.60, 'z_index': 38, 'char_spot': {'x': 358, 'y': 414}},
            {'slot_id': 'cy_4', 'x': 427, 'y': 445, 'scale': 0.60, 'z_index': 40, 'char_spot': {'x': 422, 'y': 424}},
        ],
    },
]

_DEFAULT_LAYOUT = {
    'version': 2,
    'room_id': 'bedroom',
    'stage': {'width': 800, 'height': 560},
    'items': [
        {'item_id': 'corkboard', 'room_id': 'bedroom', 'object_ids': ['obj_03'],
         'x': 526, 'y': 214, 'scale': 0.72, 'flip_x': False, 'z_index': 12,
         'in_storage': False, 'char_spot': {'x': 500, 'y': 308}},
        {'item_id': 'desk', 'room_id': 'bedroom', 'object_ids': ['obj_02', 'inv_01'],
         'x': 472, 'y': 304, 'scale': 0.98, 'flip_x': False, 'z_index': 18,
         'in_storage': False, 'char_spot': {'x': 444, 'y': 334}},
        {'item_id': 'bed', 'room_id': 'bedroom', 'object_ids': ['obj_01'],
         'x': 274, 'y': 368, 'scale': 1.08, 'flip_x': False, 'z_index': 22,
         'in_storage': False, 'char_spot': {'x': 282, 'y': 336}},
        {'item_id': 'sofa', 'room_id': 'living_room', 'object_ids': ['obj_04', 'obj_05'],
         'x': 342, 'y': 376, 'scale': 1.02, 'flip_x': False, 'z_index': 26,
         'in_storage': False, 'char_spot': {'x': 350, 'y': 358}},
        {'item_id': 'coffee_table', 'room_id': 'living_room', 'object_ids': ['obj_06'],
         'x': 432, 'y': 424, 'scale': 0.84, 'flip_x': False, 'z_index': 40,
         'in_storage': False, 'char_spot': {'x': 392, 'y': 392}},
        {'item_id': 'fridge', 'room_id': 'kitchen', 'object_ids': ['obj_07', 'obj_08'],
         'x': 545, 'y': 319, 'scale': 0.88, 'flip_x': False, 'z_index': 22,
         'in_storage': False, 'char_spot': {'x': 500, 'y': 348}},
        {'item_id': 'storage_box', 'room_id': 'living_room', 'object_ids': ['obj_15'],
         'x': 226, 'y': 408, 'scale': 0.78, 'flip_x': False, 'z_index': 30,
         'in_storage': False, 'char_spot': {'x': 266, 'y': 400}},
    ],
}

_BUILTIN_ROOM_DEFAULTS = {it['item_id']: copy.deepcopy(it) for it in _DEFAULT_LAYOUT['items']}

# 兼容兜底槽位列表（优先使用各房间在 rooms_catalog.json 中的独立 extra_slots）
_EXTRA_SLOTS = _DEFAULT_ROOMS_CATALOG[0]['extra_slots']

_PLACE_ID_MAP = (
    (('河边', '水边', '钓鱼', '江边', '湖边'), 'river_spot'),
    (('商业街', '杂货', '小卖部'), 'commercial_street'),
    (('咖啡', '奶茶', '茶馆'), 'coffee_shop'),
    (('公园', '散步', '草坪'), 'park'),
    (('菜市场', '超市', '集市'), 'market'),
    (('书店', '图书馆'), 'bookstore'),
)

_FALLBACK_FURNITURE_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 200" width="200" height="200">'
    '<ellipse cx="100" cy="176" rx="46" ry="12" fill="#6f533b" opacity="0.18"/>'
    '<polygon points="62,134 100,116 138,134 100,152" fill="#eed4b0" stroke="#5a4332" stroke-width="2.6" stroke-linejoin="round"/>'
    '<polygon points="62,134 100,152 100,174 62,156" fill="#d9b489" stroke="#5a4332" stroke-width="2.6" stroke-linejoin="round"/>'
    '<polygon points="100,152 138,134 138,156 100,174" fill="#c69d70" stroke="#5a4332" stroke-width="2.6" stroke-linejoin="round"/>'
    '<circle cx="100" cy="108" r="22" fill="#c9e4f5" stroke="#5a4332" stroke-width="2.6"/>'
    '<path d="M90,108 Q100,96 110,108 Q100,120 90,108 Z" fill="#fff7dc" stroke="#5a4332" stroke-width="2"/>'
    '</svg>'
)

_FALLBACK_SCENE_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 560" width="800" height="560">'
    '<defs>'
    '<linearGradient id="outSky" x1="0" y1="0" x2="0" y2="1">'
    '<stop offset="0%" stop-color="#bfe4f7"/><stop offset="70%" stop-color="#e4f4fc"/><stop offset="100%" stop-color="#f9f2e4"/>'
    '</linearGradient>'
    '<linearGradient id="outWater" x1="0" y1="0" x2="1" y2="1">'
    '<stop offset="0%" stop-color="#a2d5ec"/><stop offset="100%" stop-color="#7ebad8"/>'
    '</linearGradient>'
    '</defs>'
    '<rect x="0" y="0" width="800" height="560" fill="url(#outSky)"/>'
    '<path d="M0,290 Q160,220 340,260 Q520,200 800,260 L800,360 L0,360 Z" fill="#b7d9bc" stroke="#5a4332" stroke-width="2.2"/>'
    '<path d="M0,330 Q220,305 440,335 Q620,355 800,320 L800,560 L0,560 Z" fill="#e6d3b3" stroke="#5a4332" stroke-width="2.4"/>'
    '<path d="M0,410 Q240,375 490,415 Q670,440 800,400 L800,560 L0,560 Z" fill="url(#outWater)" stroke="#5a4332" stroke-width="2.2"/>'
    '<path d="M120,120 Q145,96 185,104 Q210,88 242,106 Q262,112 252,128 Q186,140 120,120 Z" fill="#ffffff" opacity="0.88"/>'
    '<path d="M510,104 Q535,84 574,92 Q600,78 628,96 Q646,104 634,118 Q572,128 510,104 Z" fill="#ffffff" opacity="0.82"/>'
    '<circle cx="110" cy="316" r="34" fill="#92c99b" stroke="#5a4332" stroke-width="2.4"/>'
    '<rect x="104" y="340" width="12" height="32" rx="4" fill="#b88456" stroke="#5a4332" stroke-width="2.2"/>'
    '<circle cx="678" cy="306" r="38" fill="#88c291" stroke="#5a4332" stroke-width="2.4"/>'
    '<rect x="671" y="336" width="14" height="34" rx="4" fill="#b88456" stroke="#5a4332" stroke-width="2.2"/>'
    '</svg>'
)


def assets_dir(data_dir):
    return os.path.join(data_dir or 'data', 'world_assets')


def scenes_dir(data_dir):
    return os.path.join(assets_dir(data_dir), 'scenes')


def location_id_for_place(place_name):
    """将外出地点名规范化为稳定的 location_id（常见地点语义映射，自定义地点哈希兜底）。"""
    name = str(place_name or '').strip()
    if not name:
        return 'outdoor_default'
    for tokens, loc_id in _PLACE_ID_MAP:
        if any(t in name for t in tokens):
            return loc_id
    digest = hashlib.sha1(name.lower().encode('utf-8')).hexdigest()[:8]
    return 'place_%s' % digest


def _furniture_id_for_name(name):
    digest = hashlib.sha1(str(name or '').strip().lower().encode('utf-8')).hexdigest()[:8]
    return 'item_%s' % digest


_MISSING_SENTINEL = object()


def _atomic_write_text(path, text):
    io_util.atomic_write_text(path, text)


def _atomic_write_json(path, obj):
    io_util.atomic_write_json(path, obj)


def _safe_asset_path(base_dir, rel_path):
    """公共资产路径穿越校验：统一 realpath + 末尾分隔符边界检查（#16）。"""
    if not base_dir or not rel_path:
        return None
    rel = str(rel_path).strip()
    if not rel or os.path.isabs(rel) or '\x00' in rel:
        return None
    real_base = os.path.realpath(base_dir)
    real_target = os.path.realpath(os.path.join(real_base, rel))
    if not real_target.startswith(real_base + os.sep):
        return None
    return real_target


def _read_safe_svg(path):
    if not path or not os.path.isfile(path):
        return ''
    try:
        with open(path, encoding='utf-8') as f:
            raw = f.read()
        return prop_artist.sanitize_svg(raw) or ''
    except Exception:
        return ''


def _validate_svg(raw_text, expected_viewbox=None):
    """严格清洗并校验生成的 SVG（先校验 expected_viewbox 再补默认尺寸，走 XML 白名单无重复属性，#1/#97）。"""
    clean = prop_artist.sanitize_svg(raw_text, default_viewbox=expected_viewbox)
    if not clean:
        return None
    if not re.search(r'<(?:path|rect|circle|ellipse|polygon|polyline|line)\b', clean, re.I):
        return None
    return clean


def load_catalog(data_dir):
    """读取 furniture_catalog.json（仅缺失时返回默认标配并自动补写；锁冲突或损坏抛 JsonStorageError）。"""
    ad = assets_dir(data_dir)
    p = os.path.join(ad, 'furniture_catalog.json')
    logger = io_util.get_storage_logger(data_dir, 'kawakaze.world_assets')
    with _LOCK:
        data = io_util.load_json_safe(
            p,
            lambda: _MISSING_SENTINEL,
            expected_type=list,
            logger=logger,
        )
        if data is _MISSING_SENTINEL:
            data = copy.deepcopy(_DEFAULT_CATALOG)
            _atomic_write_json(p, data)
            return data
        # 自动无损补齐新增内置标配家具（如 storage_box 收纳小木箱）
        existing_ids = {str(c.get('id') or '') for c in data if isinstance(c, dict)}
        added = False
        for d_ent in _DEFAULT_CATALOG:
            if d_ent['id'] not in existing_ids:
                fp = _safe_asset_path(ad, d_ent['file'])
                if fp and os.path.isfile(fp):
                    data.append(copy.deepcopy(d_ent))
                    added = True
        if added:
            _atomic_write_json(p, data)
        return data


def load_scenes_catalog(data_dir):
    """读取 scenes_catalog.json（已探索户外场景清单，自动为旧条目补全交互锚点；锁冲突或损坏抛 JsonStorageError）。"""
    ad = assets_dir(data_dir)
    p = os.path.join(ad, 'scenes_catalog.json')
    logger = io_util.get_storage_logger(data_dir, 'kawakaze.world_assets')
    with _LOCK:
        items = io_util.load_json_safe(p, list, expected_type=list, logger=logger)
        for s in items:
            if isinstance(s, dict) and not isinstance(s.get('interactions'), list):
                nm = str(s.get('name') or s.get('id') or '')
                lid = location_id_for_place(nm)
                s['interactions'] = world_svg_kit.build_scene_interactions(None, place_name=nm, loc_id=lid)
        return items


def _save_scenes_catalog_unlocked(data_dir, items):
    p = os.path.join(assets_dir(data_dir), 'scenes_catalog.json')
    _atomic_write_json(p, items)


def _save_catalog_unlocked(data_dir, items):
    p = os.path.join(assets_dir(data_dir), 'furniture_catalog.json')
    _atomic_write_json(p, items)


def load_rooms_catalog(data_dir):
    """读取 rooms_catalog.json（仅缺失时自动补写；动态校对各房间 .svg 是否存在以判定 ready 状态）。"""
    ad = assets_dir(data_dir)
    p = os.path.join(ad, 'rooms_catalog.json')
    logger = io_util.get_storage_logger(data_dir, 'kawakaze.world_assets')
    with _LOCK:
        rooms = io_util.load_json_safe(
            p,
            lambda: _MISSING_SENTINEL,
            expected_type=list,
            logger=logger,
        )
        if rooms is _MISSING_SENTINEL:
            rooms = copy.deepcopy(_DEFAULT_ROOMS_CATALOG)
            _atomic_write_json(p, rooms)
        out = []
        for r in rooms:
            if not isinstance(r, dict) or not r.get('id'):
                continue
            item = copy.deepcopy(r)
            rel = str(item.get('file') or '').strip()
            fp = _safe_asset_path(ad, rel) if rel else None
            item['ready'] = bool(fp and os.path.isfile(fp))
            out.append(item)
        return out


def _slots_for_room(data_dir, room_id):
    rooms = load_rooms_catalog(data_dir)
    r = next((x for x in rooms if x.get('id') == room_id), None)
    slots = (r.get('extra_slots') if r else None) or _EXTRA_SLOTS
    return slots


def _pick_free_slot(room_slots, active_items):
    """挑选未被活跃家具占用的安全槽位（同时校验 slot_id 与坐标 (x, y) 避免叠放，#97）。"""
    used_sids = {str(it.get('slot_id')) for it in active_items if it.get('slot_id')}
    used_xy = {
        (int(round(float(it.get('x', -1)))), int(round(float(it.get('y', -1)))))
        for it in active_items
        if it.get('x') is not None and it.get('y') is not None
    }
    for s in room_slots:
        if s['slot_id'] in used_sids:
            continue
        if (int(round(float(s['x']))), int(round(float(s['y'])))) in used_xy:
            continue
        return s
    return None


def _migrate_layout_if_needed(data_dir, layout):
    """平滑迁移旧版 main_room 布局到 5 区多房归位版（绝不丢任何已买/获赠摆件且不重叠槽位，#97）。"""
    if not isinstance(layout, dict) or not isinstance(layout.get('items'), list):
        return layout, False
    needs = (int(layout.get('version') or 1) < 2) or (layout.get('room_id') == 'main_room')
    if not needs:
        needs = any((not it.get('room_id') or it.get('room_id') == 'main_room') for it in layout['items'])
    if not needs:
        return layout, False

    rooms = load_rooms_catalog(data_dir)
    valid_room_ids = {r['id'] for r in rooms}
    lr_slots = _slots_for_room(data_dir, 'living_room')
    # 先迁移内置家具，再统计客厅已有占用，给自定义摆件分配未占用槽位
    custom_to_migrate = []
    for it in layout['items']:
        iid = str(it.get('item_id') or '')
        cur_rid = str(it.get('room_id') or '')
        if iid in _BUILTIN_ROOM_DEFAULTS and (not cur_rid or cur_rid == 'main_room'):
            tpl = _BUILTIN_ROOM_DEFAULTS[iid]
            it['room_id'] = tpl['room_id']
            it['object_ids'] = list(tpl['object_ids'])
            it['x'] = tpl['x']
            it['y'] = tpl['y']
            it['scale'] = tpl['scale']
            it['z_index'] = tpl['z_index']
            it['char_spot'] = dict(tpl['char_spot'])
        elif not cur_rid or cur_rid == 'main_room' or cur_rid not in valid_room_ids:
            custom_to_migrate.append(it)

    lr_slot_idx = 0
    for it in custom_to_migrate:
        active_lr = [
            x for x in layout['items']
            if x is not it and not x.get('in_storage') and x.get('room_id') == 'living_room'
        ]
        sl = _pick_free_slot(lr_slots, active_lr)
        if sl is None:
            sl = lr_slots[lr_slot_idx % len(lr_slots)]
            lr_slot_idx += 1
        it['room_id'] = 'living_room'
        it['slot_id'] = sl['slot_id']
        it['x'] = sl['x']
        it['y'] = sl['y']
        it['scale'] = sl['scale']
        it['z_index'] = sl['z_index']
        it['char_spot'] = dict(sl['char_spot'])

    layout['version'] = 2
    layout['room_id'] = 'bedroom'
    layout['updated_at'] = datetime.now().strftime(_TS_FMT)
    return layout, True


def load_layout(data_dir):
    """读取 active_layout.json（仅缺失时写入默认布局；旧版 main_room 自动平滑迁移落盘；锁冲突或损坏抛 JsonStorageError）。"""
    ad = assets_dir(data_dir)
    p = os.path.join(ad, 'active_layout.json')
    logger = io_util.get_storage_logger(data_dir, 'kawakaze.world_assets')
    with _LOCK:
        data = io_util.load_json_safe(
            p,
            lambda: _MISSING_SENTINEL,
            expected_type=dict,
            logger=logger,
        )
        if data is _MISSING_SENTINEL:
            data = copy.deepcopy(_DEFAULT_LAYOUT)
            _atomic_write_json(p, data)
            return data
        if not isinstance(data.get('items'), list):
            bak = io_util._backup_corrupt_file(p)
            msg = f'active_layout.json 缺少有效的 items 列表: {p}（损坏备份: {bak or "无"}）'
            logger.error(msg)
            raise io_util.JsonStorageError(msg, path=p, corrupt_backup=bak)
        data, migrated = _migrate_layout_if_needed(data_dir, data)
        # 自动无损补齐新增内置标配家具布局（如 storage_box，不占用 extra_slots）
        lay_ids = {str(it.get('item_id') or '') for it in data['items'] if isinstance(it, dict)}
        if 'storage_box' not in lay_ids:
            sb_fp = _safe_asset_path(ad, 'furniture/storage_box.svg')
            if sb_fp and os.path.isfile(sb_fp):
                data['items'].append(copy.deepcopy(_BUILTIN_ROOM_DEFAULTS['storage_box']))
                migrated = True
        if migrated:
            _atomic_write_json(p, data)
        return data


def update_layout(data_dir, updates):
    """更新指定家具的 room_id / cycle_slot / in_storage / x / y / flip_x / z_index（软隐藏，严禁删除原 SVG）。"""
    if isinstance(updates, dict):
        if isinstance(updates.get('items'), list):
            patch_list = updates['items']
        elif updates.get('item_id'):
            patch_list = [updates]
        else:
            patch_list = []
    elif isinstance(updates, list):
        patch_list = [u for u in updates if isinstance(u, dict)]
    else:
        patch_list = []

    ad = assets_dir(data_dir)
    p = os.path.join(ad, 'active_layout.json')
    with _LOCK:
        layout = load_layout(data_dir)
        rooms = load_rooms_catalog(data_dir)
        valid_room_ids = {r['id'] for r in rooms}
        by_id = {str(it.get('item_id')): it for it in layout.get('items', [])}
        changed = False
        for patch in patch_list:
            iid = str(patch.get('item_id') or '').strip()
            if not iid or iid not in by_id:
                continue
            target = by_id[iid]
            # 1) 跨房搬家具（移动到目标房间的空闲安全预设槽位；满槽时软隐藏最旧非内置件防叠放，#97）
            new_rid = str(patch.get('room_id') or '').strip()
            if new_rid and new_rid in valid_room_ids and new_rid != target.get('room_id'):
                room_slots = _slots_for_room(data_dir, new_rid)
                active_in_new = [
                    it for it in layout.get('items', [])
                    if it is not target and it.get('room_id') == new_rid and not it.get('in_storage')
                ]
                chosen = _pick_free_slot(room_slots, active_in_new)
                if chosen is None:
                    catalog_now = load_catalog(data_dir)
                    builtin_ids = {c['id'] for c in catalog_now if c.get('is_builtin')}
                    oldest = next((it for it in active_in_new if it.get('item_id') not in builtin_ids), None)
                    if oldest is not None:
                        oldest['in_storage'] = True
                        chosen = next((s for s in room_slots if s['slot_id'] == oldest.get('slot_id')), room_slots[0])
                    else:
                        chosen = room_slots[0]
                target['room_id'] = new_rid
                target['slot_id'] = chosen['slot_id']
                target['x'] = chosen['x']
                target['y'] = chosen['y']
                target['scale'] = chosen['scale']
                target['z_index'] = chosen['z_index']
                target['char_spot'] = dict(chosen['char_spot'])
                target['in_storage'] = False
                changed = True
            # 2) 当前房间预设安全槽位一键换位
            if patch.get('cycle_slot'):
                t_rid = str(target.get('room_id') or 'bedroom')
                room_slots = _slots_for_room(data_dir, t_rid)
                cur_sid = str(target.get('slot_id') or '')
                slot_ids = [s['slot_id'] for s in room_slots]
                cur_idx = slot_ids.index(cur_sid) if cur_sid in slot_ids else -1
                active_by_slot = {
                    str(it.get('slot_id')): it
                    for it in layout.get('items', [])
                    if it is not target and it.get('room_id') == t_rid
                    and not it.get('in_storage') and it.get('slot_id')
                }
                ordered = [
                    room_slots[(cur_idx + 1 + off) % len(room_slots)]
                    for off in range(max(1, len(room_slots) - 1))
                ]
                next_slot = next((s for s in ordered if s['slot_id'] not in active_by_slot), ordered[0])
                occupant = active_by_slot.get(next_slot['slot_id'])
                if occupant is not None and cur_idx >= 0:
                    old_slot = room_slots[cur_idx]
                    occupant['slot_id'] = old_slot['slot_id']
                    occupant['x'] = old_slot['x']
                    occupant['y'] = old_slot['y']
                    occupant['scale'] = old_slot['scale']
                    occupant['z_index'] = old_slot['z_index']
                    occupant['char_spot'] = dict(old_slot['char_spot'])
                target['slot_id'] = next_slot['slot_id']
                target['x'] = next_slot['x']
                target['y'] = next_slot['y']
                target['scale'] = next_slot['scale']
                target['z_index'] = next_slot['z_index']
                target['char_spot'] = dict(next_slot['char_spot'])
                changed = True
            if 'in_storage' in patch:
                want_storage = bool(patch['in_storage'])
                if target.get('in_storage') and not want_storage:
                    # 从储藏室取出摆回房间时，若原槽位已被占用则自动重分配空闲槽位（#97）
                    t_rid = str(target.get('room_id') or 'living_room')
                    room_slots = _slots_for_room(data_dir, t_rid)
                    active_others = [
                        it for it in layout.get('items', [])
                        if it is not target and it.get('room_id') == t_rid and not it.get('in_storage')
                    ]
                    cur_xy = (
                        int(round(float(target.get('x', -1)))) if target.get('x') is not None else -1,
                        int(round(float(target.get('y', -1)))) if target.get('y') is not None else -1,
                    )
                    occupied_sids = {str(it.get('slot_id')) for it in active_others if it.get('slot_id')}
                    occupied_xys = {
                        (int(round(float(it.get('x', -1)))), int(round(float(it.get('y', -1)))))
                        for it in active_others if it.get('x') is not None and it.get('y') is not None
                    }
                    if (target.get('slot_id') and str(target.get('slot_id')) in occupied_sids) or (cur_xy in occupied_xys):
                        free_sl = _pick_free_slot(room_slots, active_others)
                        if free_sl is not None:
                            target['slot_id'] = free_sl['slot_id']
                            target['x'] = free_sl['x']
                            target['y'] = free_sl['y']
                            target['scale'] = free_sl['scale']
                            target['z_index'] = free_sl['z_index']
                            target['char_spot'] = dict(free_sl['char_spot'])
                target['in_storage'] = want_storage
                changed = True
            if 'flip_x' in patch:
                target['flip_x'] = bool(patch['flip_x'])
                changed = True
            if 'z_index' in patch:
                try:
                    target['z_index'] = max(1, min(99, int(patch['z_index'])))
                    changed = True
                except (TypeError, ValueError):
                    pass
            if 'x' in patch:
                try:
                    target['x'] = max(90, min(710, int(round(float(patch['x'])))))
                    changed = True
                except (TypeError, ValueError):
                    pass
            if 'y' in patch:
                try:
                    target['y'] = max(140, min(510, int(round(float(patch['y'])))))
                    changed = True
                except (TypeError, ValueError):
                    pass
        if changed:
            layout['updated_at'] = datetime.now().strftime(_TS_FMT)
            _atomic_write_json(p, layout)
        return layout


# ---------- 火山方舟 Seed 异步 SVG 绘制管线 ----------

def _vision_timeout(conf, floor=60.0):
    try:
        cfg_to = float(((conf or {}).get('vision') or {}).get('timeout', floor) or floor)
    except (TypeError, ValueError):
        cfg_to = floor
    return max(float(floor), cfg_to)


def _call_ark_seed_svg(conf, system_prompt, user_prompt, timeout=60, max_tokens=6000, data_dir=None):
    """调用 config.toml [vision] 已配置的火山方舟 Seed 模型生成 SVG（仅允许 http/https，限制响应上限）。"""
    v = (conf or {}).get('vision') or {}
    base_url = str(v.get('base_url') or '').strip().rstrip('/')
    api_key = str(v.get('api_key') or '').strip()
    model_name = str(v.get('model') or '').strip()
    if not (base_url and api_key and model_name):
        return None
    parsed = urllib.parse.urlparse(base_url)
    if parsed.scheme.lower() not in ('http', 'https') or not parsed.netloc:
        return None
    if base_url.endswith('/chat/completions'):
        endpoint = base_url
    elif base_url.endswith('/responses'):
        endpoint = base_url[:-len('/responses')] + '/chat/completions'
    else:
        endpoint = base_url + '/chat/completions'
    body = json.dumps({
        'model': model_name,
        'messages': [
            {'role': 'system', 'content': system_prompt},
            {'role': 'user', 'content': user_prompt},
        ],
        'temperature': 0.5,
        'max_tokens': max(1200, int(max_tokens or 6000)),
        'thinking': {'type': 'disabled'},
    }, ensure_ascii=False).encode('utf-8')
    req = urllib.request.Request(
        endpoint,
        data=body,
        headers={
            'Content-Type': 'application/json',
            'Authorization': 'Bearer ' + api_key,
        },
        method='POST',
    )
    max_bytes = 10 * 1024 * 1024
    try:
        with urllib.request.urlopen(req, timeout=max(5.0, float(timeout))) as resp:
            raw = resp.read(max_bytes + 1)
            if len(raw) > max_bytes:
                return None
            obj = json.loads(raw.decode('utf-8', errors='replace'))
        choices = obj.get('choices') or []
        if not choices:
            return None
        msg = choices[0].get('message') or {}
        content = msg.get('content')
        if isinstance(content, list):
            parts = [str(p.get('text') or '') for p in content if isinstance(p, dict)]
            text = '\n'.join(parts).strip()
        else:
            text = str(content or '').strip()
        finish = choices[0].get('finish_reason')
        if finish == 'length' and '</svg>' not in text.lower() and data_dir:
            io_util.get_storage_logger(data_dir, 'kawakaze.world_assets').warning(
                'Ark Seed SVG 输出触及 max_tokens(%s) 被截断，未闭合 </svg>', max_tokens
            )
        return text
    except Exception as exc:
        if data_dir:
            io_util.get_storage_logger(data_dir, 'kawakaze.world_assets').warning(
                'Ark Seed SVG 请求失败（timeout=%ss）: %s', timeout, exc
            )
        return None


def _read_sample_snippet(data_dir, rel_path, max_chars=900):
    fp = _safe_asset_path(assets_dir(data_dir), rel_path)
    if not fp or not os.path.isfile(fp):
        return ''
    try:
        with open(fp, encoding='utf-8') as f:
            return f.read()[:max_chars]
    except Exception:
        return ''


def _is_usable_api_key(key):
    low = str(key or '').strip().lower()
    return bool(low and not low.startswith(('offline-', 'stub-', 'test-offline')))


def _call_json_selector(conf, system_prompt, user_prompt, timeout=18, data_dir=None):
    """为冷门地点/礼物请求极简 JSON 模板选择（不让模型盲写 SVG 坐标，优先轻量对话模型，兜底方舟视觉模型）。"""
    c = conf or {}
    m = c.get('model') or {}
    v = c.get('vision') or {}
    candidates = []
    if _is_usable_api_key(m.get('api_key')) and m.get('base_url') and m.get('chat_model'):
        candidates.append((str(m['base_url']).strip().rstrip('/'), str(m['api_key']).strip(), str(m['chat_model']).strip(), False))
    if _is_usable_api_key(v.get('api_key')) and v.get('base_url') and v.get('model'):
        candidates.append((str(v['base_url']).strip().rstrip('/'), str(v['api_key']).strip(), str(v['model']).strip(), True))
    if not candidates:
        return None

    max_bytes = 2 * 1024 * 1024
    for base_url, api_key, model_name, is_ark in candidates:
        parsed = urllib.parse.urlparse(base_url)
        if parsed.scheme.lower() not in ('http', 'https') or not parsed.netloc:
            continue
        if base_url.endswith('/chat/completions'):
            endpoint = base_url
        elif base_url.endswith('/responses'):
            endpoint = base_url[:-len('/responses')] + '/chat/completions'
        else:
            endpoint = base_url + '/chat/completions'
        payload = {
            'model': model_name,
            'messages': [
                {'role': 'system', 'content': system_prompt},
                {'role': 'user', 'content': user_prompt},
            ],
            'temperature': 0.2,
            'max_tokens': 420,
        }
        if is_ark:
            payload['thinking'] = {'type': 'disabled'}
        req = urllib.request.Request(
            endpoint,
            data=json.dumps(payload, ensure_ascii=False).encode('utf-8'),
            headers={
                'Content-Type': 'application/json',
                'Authorization': 'Bearer ' + api_key,
            },
            method='POST',
        )
        try:
            with urllib.request.urlopen(req, timeout=max(5.0, float(timeout))) as resp:
                raw = resp.read(max_bytes + 1)
                if len(raw) > max_bytes:
                    continue
                obj = json.loads(raw.decode('utf-8', errors='replace'))
            choices = obj.get('choices') or []
            if not choices:
                continue
            content = (choices[0].get('message') or {}).get('content')
            if isinstance(content, list):
                text = '\n'.join(str(p.get('text') or '') for p in content if isinstance(p, dict)).strip()
            else:
                text = str(content or '').strip()
            if text:
                return text
        except Exception as exc:
            if data_dir:
                io_util.get_storage_logger(data_dir, 'kawakaze.world_assets').warning(
                    'SVG 积木 JSON 选型请求失败（%s）: %s', model_name, exc
                )
    return None


def _generate_scene_bundle(data_dir, place_name, conf, generator=None):
    """生成 800x560 纯 SVG 暖棕绘本户外场景 + 逻辑交互锚点列表，返回 (svg_txt, is_fb, interactions)。"""
    loc_id = location_id_for_place(place_name)
    sys_p = (
        '你是日系绘本场景编排助手。不要输出 SVG 代码，只输出一个合法 JSON 对象，字段如下：\n'
        '{"template":"waterfront|street|park|indoor_shop|hillside",'
        '"palette":"fresh_day|warm_sunset|spring_sakura|cozy_wood|mist_blue",'
        '"props":["tree","willow","lamp","bench","awning","signpost","bushes","lantern 中选 2~3 个"],'
        '"sign_text":"木牌短字(<=6字)",'
        '"interactions":[{"id":"英文id","name":"交互点名(<=10字)","action_type":"gather_fish|buy_local|rest_soak|explore_view","item_name":"可获得或购买物品名(可选)","cost":0,"desc":"简短描述(<=28字)"}]}'
    )
    user_p = f'请为户外地点「{place_name}」选择最贴合氛围的绘本底板、配色、2~3 个前景积木与 2~3 个可交互点，只输出 JSON。'

    if callable(generator):
        raw = None
        try:
            raw = generator('scene', place_name, sys_p, user_p)
        except Exception:
            raw = None
        if raw:
            clean = _validate_svg(raw, expected_viewbox='0 0 800 560')
            if clean:
                inters = world_svg_kit.build_scene_interactions(None, place_name=place_name, loc_id=loc_id)
                return clean, False, inters
            spec = world_svg_kit.extract_json_object(raw)
            if spec:
                built = world_svg_kit.compose_scene_svg(spec, place_name=place_name)
                clean = _validate_svg(built, expected_viewbox='0 0 800 560')
                if clean:
                    inters = world_svg_kit.build_scene_interactions(spec, place_name=place_name, loc_id=loc_id)
                    return clean, False, inters
        inters = world_svg_kit.build_scene_interactions(None, place_name=place_name, loc_id=loc_id)
        return _FALLBACK_SCENE_SVG, True, inters

    # 1) 优先命中高频 6 大精绘固化户外资产（磁盘预设优先，缺失则取内置精绘）
    preset_fp = _safe_asset_path(assets_dir(data_dir), os.path.join('presets', 'scenes', f'{loc_id}.svg'))
    preset_raw = _read_safe_svg(preset_fp) if (preset_fp and os.path.isfile(preset_fp)) else ''
    if not preset_raw:
        preset_raw = world_svg_kit.get_preset_scene_svg(loc_id) or ''
    if preset_raw:
        clean = _validate_svg(preset_raw, expected_viewbox='0 0 800 560')
        if clean:
            inters = world_svg_kit.build_scene_interactions(None, place_name=place_name, loc_id=loc_id)
            return clean, False, inters

    # 2) 冷门自创地点：模型只出极简 JSON（含 interactions；离线自动退回关键词选型），由 Python 确定性拼装 SVG 积木
    raw = _call_json_selector(conf, sys_p, user_p, timeout=18, data_dir=data_dir)
    spec = world_svg_kit.extract_json_object(raw) if raw else None
    built = world_svg_kit.compose_scene_svg(spec, place_name=place_name)
    clean = _validate_svg(built, expected_viewbox='0 0 800 560')
    inters = world_svg_kit.build_scene_interactions(spec, place_name=place_name, loc_id=loc_id)
    if clean:
        return clean, False, inters
    return _FALLBACK_SCENE_SVG, True, inters


def _generate_scene_svg(data_dir, place_name, conf, generator=None):
    svg_txt, is_fb, _inters = _generate_scene_bundle(data_dir, place_name, conf, generator=generator)
    return svg_txt, is_fb


def _generate_furniture_svg(data_dir, item_name, category, conf, generator=None):
    """生成 200x200 底部锚点 (100,180) 2.5D 纯 SVG 家具/摆件：
    1. 自主网购候选池与常见高频摆件直接命中精绘固化 SVG（0 API，统一等轴测视角）；
    2. 冷门临时礼物通过极简 JSON 选型 + 6 套 2.5D 矢量模板与暖色调配色盘确定性拼装。
    """
    sys_p = (
        '你是日系绘本 2.5D 家具配色选型助手。不要输出 SVG 代码，只输出一个合法 JSON 对象，字段如下：\n'
        '{"template":"plant|plush|teaware|shelf|lamp_audio|gift_stand",'
        '"palette":"sage|cream|sky|peach|terracotta|lavender|amber",'
        '"label":"简短铭牌(<=4字)"}'
    )
    user_p = f'请为室内摆件/礼物「{item_name}」（类别：{category}）选择最匹配的 2.5D 矢量模板与配色盘，只输出 JSON。'

    if callable(generator):
        raw = None
        try:
            raw = generator('furniture', item_name, sys_p, user_p)
        except Exception:
            raw = None
        if raw:
            clean = _validate_svg(raw, expected_viewbox='0 0 200 200')
            if clean:
                return clean, False
            spec = world_svg_kit.extract_json_object(raw)
            if spec:
                built = world_svg_kit.compose_furniture_svg(spec, item_name=item_name, category=category)
                clean = _validate_svg(built, expected_viewbox='0 0 200 200')
                if clean:
                    return clean, False
        return _FALLBACK_FURNITURE_SVG, True

    # 1) 优先命中精绘固化常见摆件库（磁盘预设优先，缺失则取内置精绘）
    pkey, p_svg = world_svg_kit.get_preset_furniture_key_and_svg(item_name)
    if pkey:
        preset_fp = _safe_asset_path(assets_dir(data_dir), os.path.join('presets', 'furniture', f'{pkey}.svg'))
        preset_raw = _read_safe_svg(preset_fp) if (preset_fp and os.path.isfile(preset_fp)) else p_svg
        clean = _validate_svg(preset_raw, expected_viewbox='0 0 200 200') if preset_raw else None
        if clean:
            return clean, False

    # 2) 冷门临时礼物：模型只出极简 JSON（离线自动退回关键词选型），由 Python 确定性拼装 2.5D SVG
    raw = _call_json_selector(conf, sys_p, user_p, timeout=18, data_dir=data_dir)
    spec = world_svg_kit.extract_json_object(raw) if raw else None
    built = world_svg_kit.compose_furniture_svg(spec, item_name=item_name, category=category)
    clean = _validate_svg(built, expected_viewbox='0 0 200 200')
    if clean:
        return clean, False
    return _FALLBACK_FURNITURE_SVG, True


# ---------- 项 1：户外“战争迷雾开图” ----------

def ensure_scene(data_dir, place_name, conf=None, force=False, generator=None):
    """同步确保某户外地点已开图（已存在且非 fallback 时 0 API 直接命中缓存）。

    返回 {'id', 'name', 'file', 'is_fallback', 'cached'}。
    """
    place = str(place_name or '外面').strip()[:24]
    loc_id = location_id_for_place(place)
    rel_file = 'scenes/%s.svg' % loc_id
    abs_file = os.path.join(assets_dir(data_dir), 'scenes', '%s.svg' % loc_id)

    with _LOCK:
        sc_list = load_scenes_catalog(data_dir)
        existing = next((s for s in sc_list if s.get('id') == loc_id), None)
        if (not force and existing and not existing.get('is_fallback')
                and os.path.isfile(abs_file)):
            return {
                'id': loc_id,
                'name': existing.get('name') or place,
                'file': rel_file,
                'is_fallback': False,
                'cached': True,
            }

    svg_txt, is_fb, interactions = _generate_scene_bundle(data_dir, place, conf, generator=generator)
    now_str = datetime.now().strftime(_TS_FMT)
    # 锁内原子落盘 SVG 与元数据（含自动生成的 interactions），且兜底图绝不覆盖已存在的真实成品（#54）
    with _LOCK:
        sc_list = load_scenes_catalog(data_dir)
        existing = next((s for s in sc_list if s.get('id') == loc_id), None)
        if is_fb and existing and not existing.get('is_fallback') and os.path.isfile(abs_file):
            return {
                'id': loc_id,
                'name': existing.get('name') or place,
                'file': rel_file,
                'is_fallback': False,
                'cached': True,
                'interactions': existing.get('interactions') or interactions,
            }
        _atomic_write_text(abs_file, svg_txt)
        # 清理同名旧哈希占位条目（例如改映射后残留的 place_xxxxxxxx），避免“已开地图”出现两张同名卡片
        sc_list = [
            s for s in sc_list
            if not (isinstance(s, dict) and s.get('id') != loc_id
                    and str(s.get('id') or '').startswith('place_')
                    and str(s.get('name') or '').strip() == place)
        ]
        existing = next((s for s in sc_list if s.get('id') == loc_id), None)
        if existing:
            existing['name'] = existing.get('name') or place
            existing['file'] = rel_file
            existing['is_fallback'] = bool(is_fb)
            existing['interactions'] = interactions
            existing['updated_at'] = now_str
        else:
            sc_list.append({
                'id': loc_id,
                'name': place,
                'file': rel_file,
                'created_at': now_str,
                'is_fallback': bool(is_fb),
                'interactions': interactions,
            })
        _save_scenes_catalog_unlocked(data_dir, sc_list)
    return {
        'id': loc_id,
        'name': place,
        'file': rel_file,
        'is_fallback': bool(is_fb),
        'cached': False,
        'interactions': interactions,
    }


def ensure_scene_async(data_dir, place_name, conf=None, force=False, on_ready=None, generator=None):
    """后台守护线程异步开图（绝不阻塞主心跳；同一数据目录下同一地点并发防重，#54）。"""
    loc_id = location_id_for_place(place_name)
    key = (os.path.realpath(data_dir or 'data'), 'scene', loc_id)
    with _INFLIGHT_LOCK:
        if key in _INFLIGHT:
            return False
        _INFLIGHT.add(key)

    def _run():
        try:
            res = ensure_scene(data_dir, place_name, conf=conf, force=force, generator=generator)
            if callable(on_ready):
                try:
                    on_ready(res)
                except Exception:
                    pass
        except Exception:
            pass
        finally:
            with _INFLIGHT_LOCK:
                _INFLIGHT.discard(key)

    t = threading.Thread(target=_run, daemon=True)
    t.start()
    return True


# ---------- 项 2：新增家具/摆件入库（预设安全槽位 + 满槽软隐藏）与异步绘制 ----------

def register_furniture(data_dir, name, category='decoration', source='self_bought',
                       conf=None, draw_now=False, generator=None,
                       target_room=None, predraw_only=False):
    """登记新家具进 catalog 与 active_layout（预设安全槽位；满槽仅软隐藏最旧非内置件，绝不删文件）。

    predraw_only=True 时仅登记进 catalog 并写入/预画 SVG 文件，暂不摆进房间布局（用于网购在途/邮箱待拆封）；
    拆箱取件时再次调用 predraw_only=False 即可秒速使用已预画好的 SVG 摆进目标房间空闲安全槽位。
    返回 {'id', 'name', 'file', 'is_fallback', 'swapped_out_id', 'is_new', 'predraw_only'}。
    """
    clean_name = str(name or '').strip()[:24]
    if not clean_name:
        return None
    cat = 'furniture' if str(category or '').strip() == 'furniture' else 'decoration'
    item_id = _furniture_id_for_name(clean_name)
    rel_file = 'furniture/%s.svg' % item_id
    abs_file = os.path.join(assets_dir(data_dir), 'furniture', '%s.svg' % item_id)
    now_str = datetime.now().strftime(_TS_FMT)
    swapped_out_id = ''
    is_new = False

    def _place_in_layout_unlocked(cat_list):
        nonlocal swapped_out_id
        layout = load_layout(data_dir)
        li = next((i for i in layout['items'] if i.get('item_id') == item_id), None)
        if li is not None:
            if li.get('in_storage'):
                t_rid = str(li.get('room_id') or 'living_room')
                room_slots = _slots_for_room(data_dir, t_rid)
                active_others = [
                    x for x in layout['items']
                    if x is not li and not x.get('in_storage') and x.get('room_id') == t_rid
                ]
                occ_sids = {str(x.get('slot_id')) for x in active_others if x.get('slot_id')}
                if li.get('slot_id') and str(li.get('slot_id')) in occ_sids:
                    free_sl = _pick_free_slot(room_slots, active_others)
                    if free_sl is not None:
                        li['slot_id'] = free_sl['slot_id']
                        li['x'] = free_sl['x']
                        li['y'] = free_sl['y']
                        li['scale'] = free_sl['scale']
                        li['z_index'] = free_sl['z_index']
                        li['char_spot'] = dict(free_sl['char_spot'])
                li['in_storage'] = False
                layout['updated_at'] = now_str
                _atomic_write_json(os.path.join(assets_dir(data_dir), 'active_layout.json'), layout)
            return
        rooms = load_rooms_catalog(data_dir)
        ready_ids = {r.get('id') for r in rooms if r.get('ready')}
        if target_room and target_room in ready_ids:
            target_rid = target_room
        else:
            target_rid = 'living_room' if 'living_room' in ready_ids else 'bedroom'
        room_slots = _slots_for_room(data_dir, target_rid)
        builtin_ids = {c['id'] for c in cat_list if c.get('is_builtin')}
        active_in_room = [
            i for i in layout['items']
            if not i.get('in_storage') and i.get('room_id') == target_rid
        ]
        chosen_slot = _pick_free_slot(room_slots, active_in_room)
        if chosen_slot is None:
            oldest_extra = next(
                (i for i in layout['items']
                 if not i.get('in_storage') and i.get('room_id') == target_rid
                 and i.get('item_id') not in builtin_ids),
                None,
            )
            if oldest_extra is not None:
                oldest_extra['in_storage'] = True
                swapped_out_id = str(oldest_extra.get('item_id') or '')
                sid = oldest_extra.get('slot_id')
                chosen_slot = next((s for s in room_slots if s['slot_id'] == sid), room_slots[0])
            else:
                chosen_slot = room_slots[len(active_in_room) % len(room_slots)]

        layout['items'].append({
            'item_id': item_id,
            'room_id': target_rid,
            'slot_id': chosen_slot['slot_id'],
            'object_ids': [],
            'x': chosen_slot['x'],
            'y': chosen_slot['y'],
            'scale': chosen_slot['scale'],
            'flip_x': False,
            'z_index': chosen_slot['z_index'],
            'in_storage': False,
            'char_spot': dict(chosen_slot['char_spot']),
        })
        layout['updated_at'] = now_str
        _atomic_write_json(os.path.join(assets_dir(data_dir), 'active_layout.json'), layout)

    with _LOCK:
        catalog = load_catalog(data_dir)
        # 按名称或 ID 去重
        existing = next((c for c in catalog if c.get('id') == item_id or c.get('name') == clean_name), None)
        if existing:
            item_id = existing['id']
            rel_file = existing['file']
            safe_existing = _safe_asset_path(assets_dir(data_dir), rel_file)
            if not safe_existing:
                rel_file = 'furniture/%s.svg' % item_id
                existing['file'] = rel_file
                _save_catalog_unlocked(data_dir, catalog)
                safe_existing = _safe_asset_path(assets_dir(data_dir), rel_file)
            abs_file = safe_existing
            if not predraw_only:
                _place_in_layout_unlocked(catalog)
            need_draw = bool(existing.get('is_fallback')) or (not os.path.isfile(abs_file))
        else:
            is_new = True
            need_draw = True
            if not os.path.isfile(abs_file):
                _atomic_write_text(abs_file, _FALLBACK_FURNITURE_SVG)
            entry = {
                'id': item_id,
                'name': clean_name,
                'category': cat,
                'file': rel_file,
                'created_at': now_str,
                'is_builtin': False,
                'is_fallback': True,
                'source': str(source or 'self_bought'),
            }
            catalog.append(entry)
            _save_catalog_unlocked(data_dir, catalog)
            if not predraw_only:
                _place_in_layout_unlocked(catalog)

    is_fb = True
    if draw_now and need_draw:
        svg_txt, is_fb = _generate_furniture_svg(data_dir, clean_name, cat, conf, generator=generator)
        # 锁内原子落盘 SVG + 更新 catalog，且兜底图绝不覆盖已存在的真实成品（#54）
        with _LOCK:
            catalog = load_catalog(data_dir)
            ent = next((c for c in catalog if c.get('id') == item_id), None)
            if is_fb and ent and not ent.get('is_fallback') and os.path.isfile(abs_file):
                is_fb = False
            else:
                _atomic_write_text(abs_file, svg_txt)
                if ent:
                    ent['is_fallback'] = bool(is_fb)
                    ent['updated_at'] = datetime.now().strftime(_TS_FMT)
                    _save_catalog_unlocked(data_dir, catalog)
    else:
        with _LOCK:
            catalog = load_catalog(data_dir)
            ent = next((c for c in catalog if c.get('id') == item_id), None)
            is_fb = bool(ent.get('is_fallback', False)) if ent else True

    return {
        'id': item_id,
        'name': clean_name,
        'file': rel_file,
        'is_fallback': is_fb,
        'swapped_out_id': swapped_out_id,
        'is_new': is_new,
        'predraw_only': bool(predraw_only),
    }


def register_and_draw_furniture_async(data_dir, name, category='decoration', source='self_bought',
                                      conf=None, on_ready=None, generator=None,
                                      target_room=None, predraw_only=False):
    """立即登记入库（predraw_only=True 仅在途预画不摆出），同时后台异步绘制专属 SVG 覆盖兜底图。"""
    reg = register_furniture(
        data_dir, name, category=category, source=source, conf=conf,
        draw_now=False, target_room=target_room, predraw_only=predraw_only,
    )
    if not reg:
        return None
    item_id = reg['id']
    if not reg.get('is_fallback'):
        if callable(on_ready):
            try:
                on_ready(reg)
            except Exception:
                pass
        return reg

    key = (os.path.realpath(data_dir or 'data'), 'furniture', item_id)
    with _INFLIGHT_LOCK:
        if key in _INFLIGHT:
            return reg
        _INFLIGHT.add(key)

    def _run():
        try:
            res = regenerate_asset(
                data_dir, 'furniture', item_id, conf=conf, generator=generator)
            if callable(on_ready):
                try:
                    on_ready(res or reg)
                except Exception:
                    pass
        except Exception:
            pass
        finally:
            with _INFLIGHT_LOCK:
                _INFLIGHT.discard(key)

    threading.Thread(target=_run, daemon=True).start()
    return reg


# ---------- 项 3：单件资产手动重绘接口 ----------

def regenerate_asset(data_dir, kind, asset_id, conf=None, force_builtin=False, generator=None):
    """同步重绘单件家具或户外开图并原子覆盖原文件（默认保护 6 件内置手绘标配家具）。"""
    k = str(kind or '').strip().lower()
    aid = str(asset_id or '').strip()
    if k not in ('furniture', 'scene') or not aid:
        return {'ok': False, 'error': 'invalid_params'}

    if k == 'scene':
        with _LOCK:
            sc_list = load_scenes_catalog(data_dir)
            ent = next((s for s in sc_list if s.get('id') == aid), None)
        if not ent:
            return {'ok': False, 'error': 'scene_not_found'}
        abs_file = _safe_asset_path(assets_dir(data_dir), ent.get('file') or ('scenes/%s.svg' % aid))
        if not abs_file:
            return {'ok': False, 'error': 'invalid_asset_path'}
        place_nm = ent.get('name') or aid
        svg_txt, is_fb, interactions = _generate_scene_bundle(data_dir, place_nm, conf, generator=generator)
        with _LOCK:
            sc_list = load_scenes_catalog(data_dir)
            cur = next((s for s in sc_list if s.get('id') == aid), None)
            if is_fb and cur and not cur.get('is_fallback') and os.path.isfile(abs_file):
                is_fb = False
            else:
                _atomic_write_text(abs_file, svg_txt)
                if cur:
                    cur['is_fallback'] = bool(is_fb)
                    cur['interactions'] = interactions
                    cur['updated_at'] = datetime.now().strftime(_TS_FMT)
                    _save_scenes_catalog_unlocked(data_dir, sc_list)
        return {
            'ok': True,
            'kind': 'scene',
            'asset': {'id': aid, 'name': place_nm, 'file': ent.get('file') or ('scenes/%s.svg' % aid),
                      'is_fallback': bool(is_fb), 'cached': False, 'interactions': interactions},
        }

    # furniture
    with _LOCK:
        catalog = load_catalog(data_dir)
        ent = next((c for c in catalog if c.get('id') == aid), None)
    if not ent:
        return {'ok': False, 'error': 'furniture_not_found'}
    if ent.get('is_builtin') and not force_builtin:
        return {'ok': False, 'error': 'builtin_protected'}

    abs_file = _safe_asset_path(assets_dir(data_dir), ent.get('file'))
    if not abs_file:
        return {'ok': False, 'error': 'invalid_asset_path'}
    svg_txt, is_fb = _generate_furniture_svg(
        data_dir, ent.get('name') or aid, ent.get('category') or 'decoration',
        conf, generator=generator,
    )
    # 锁内原子落盘 SVG 与 catalog，且兜底图绝不覆盖已存在的真实成品（#54）
    with _LOCK:
        catalog = load_catalog(data_dir)
        cur = next((c for c in catalog if c.get('id') == aid), None)
        if is_fb and cur and not cur.get('is_fallback') and os.path.isfile(abs_file):
            is_fb = False
        else:
            _atomic_write_text(abs_file, svg_txt)
            if cur:
                cur['is_fallback'] = bool(is_fb)
                cur['updated_at'] = datetime.now().strftime(_TS_FMT)
                _save_catalog_unlocked(data_dir, catalog)
    return {
        'ok': True,
        'kind': 'furniture',
        'asset': {'id': aid, 'name': ent.get('name'), 'file': ent['file'], 'is_fallback': bool(is_fb)},
    }


def regenerate_asset_async(data_dir, kind, asset_id, conf=None, on_ready=None, generator=None):
    """后台异步重绘单件资产（供 POST /api/world/regenerate_asset 非阻塞调用）。"""
    k = str(kind or '').strip().lower()
    aid = str(asset_id or '').strip()
    if k not in ('furniture', 'scene') or not aid:
        return {'ok': False, 'error': 'invalid_params'}
    if k == 'furniture':
        catalog = load_catalog(data_dir)
        ent = next((c for c in catalog if c.get('id') == aid), None)
        if not ent:
            return {'ok': False, 'error': 'furniture_not_found'}
        if ent.get('is_builtin'):
            return {'ok': False, 'error': 'builtin_protected'}
    else:
        sc_list = load_scenes_catalog(data_dir)
        if not any(s.get('id') == aid for s in sc_list):
            return {'ok': False, 'error': 'scene_not_found'}

    key = (os.path.realpath(data_dir or 'data'), k, aid)
    with _INFLIGHT_LOCK:
        if key in _INFLIGHT:
            return {'ok': True, 'queued': False, 'busy': True}
        _INFLIGHT.add(key)

    def _run():
        try:
            res = regenerate_asset(data_dir, k, aid, conf=conf, generator=generator)
            if callable(on_ready):
                try:
                    on_ready(res)
                except Exception:
                    pass
        except Exception:
            pass
        finally:
            with _INFLIGHT_LOCK:
                _INFLIGHT.discard(key)

    threading.Thread(target=_run, daemon=True).start()
    return {'ok': True, 'queued': True}


def bundle_payload(data_dir):
    """打包前端小屋渲染所需的全部多房间底图、户外场景、家具与布局数据（全部经过 SVG 安全清洗）。"""
    ad = assets_dir(data_dir)
    catalog = load_catalog(data_dir)
    layout = load_layout(data_dir)
    rooms_cat = load_rooms_catalog(data_dir)
    scenes_cat = load_scenes_catalog(data_dir)

    room_svgs = {}
    for rm in rooms_cat:
        rid = str(rm.get('id') or '').strip()
        rel = str(rm.get('file') or '').strip()
        fp = _safe_asset_path(ad, rel) if (rid and rel) else None
        if not fp:
            continue
        svg_txt = _read_safe_svg(fp)
        if svg_txt:
            room_svgs[rid] = svg_txt

    room_svg = room_svgs.get('bedroom') or _read_safe_svg(_safe_asset_path(ad, 'room_base.svg'))
    furniture_svgs = {}
    for entry in catalog:
        iid = str(entry.get('id') or '').strip()
        rel = str(entry.get('file') or '').strip()
        fp = _safe_asset_path(ad, rel) if (iid and rel) else None
        if not fp:
            continue
        svg_txt = _read_safe_svg(fp)
        if svg_txt:
            furniture_svgs[iid] = svg_txt

    scene_svgs = {}
    for s in scenes_cat:
        sid = str(s.get('id') or '').strip()
        rel = str(s.get('file') or '').strip()
        fp = _safe_asset_path(ad, rel) if (sid and rel) else None
        if not fp:
            continue
        svg_txt = _read_safe_svg(fp)
        if svg_txt:
            scene_svgs[sid] = svg_txt

    pano_svg = _read_safe_svg(os.path.join(ad, 'rooms', 'panorama_floorplan.svg'))
    pano_meta = {}
    pano_meta_path = os.path.join(ad, 'rooms', 'panorama_meta.json')
    try:
        pano_meta = io_util.load_json_safe(
            pano_meta_path,
            dict,
            expected_type=dict,
            logger=io_util.get_storage_logger(data_dir, 'kawakaze.world_assets'),
        )
    except io_util.JsonStorageError:
        pano_meta = {}

    return {
        'ok': True,
        'room_svg': room_svg,
        'rooms_catalog': rooms_cat,
        'room_svgs': room_svgs,
        'panorama_svg': pano_svg,
        'panorama_meta': pano_meta,
        'catalog': catalog,
        'layout': layout,
        'furniture_svgs': furniture_svgs,
        'scenes_catalog': scenes_cat,
        'scene_svgs': scene_svgs,
    }
