"""虚拟数字空间引擎（2026-11-29 Space-Driven Life System）。

用确定的本地 JSON 状态机维护房间树、家具可供性、背包库存、零花钱与生理/心理数值：
- 并发安全：模块级 threading.RLock + tempfile + os.replace 原子落盘；
- 方案 B 同轨双档：
  1) 普通切换（0 Token）：心跳每 25~45 分钟自动在空间内走动/吃零食/浇花/打游戏/白天外出；
  2) 深度事件（调 LLM）：由 solitary.py 调用 pick_deep_target()，按当前所在物体或外出地点的
     trigger_mode 直接路由到上网、瞎想、回忆或外出见闻，彻底替代旧版抽象抽签；
- 聊天在场切换：收到用户消息时记录 prev_action，并自然切到「看手机」或保持「电脑桌」前。
"""
import copy
import json
import math
import os
import random
import re
import threading
from datetime import datetime, timedelta

from . import io_util
from . import weather as weather_mod


def _safe_float(v, default=0.0, lo=None, hi=None):
    """安全数值转换：过滤 None / bool / 非数字 / NaN / Inf，并按需钳制上下界（#96）。"""
    if v is None or isinstance(v, bool):
        f = float(default)
    else:
        try:
            f = float(v)
        except (TypeError, ValueError):
            f = float(default)
    if not math.isfinite(f):
        f = float(default)
    if lo is not None and f < lo:
        f = float(lo)
    if hi is not None and f > hi:
        f = float(hi)
    return f

_TS_FMT = '%Y-%m-%d %H:%M:%S'
_LOCK = threading.RLock()

_DEFAULT_STATE = {
    'meta': {
        'character_name': 'Kawakaze',
        'version': 1,
        'last_updated': '',
        'last_decay_ts': '',
        'last_activity_ts': '',
        'last_chat_ts': '',
        'next_step_minutes': 30,
    },
    'status': {
        'current_location': 'bedroom',
        'interacting_object_id': 'obj_01',
        'pose': 'sitting',
        'current_action': '窝在房间里听音乐',
        'prev_action': '',
        'mood': '惬意',
        'energy': 80.0,
        'hunger': 70.0,
        'cleanliness': 85.0,
        'wallet_balance': 1000.0,
    },
    'rooms': {
        'bedroom': {
            'name': '卧室',
            'max_furniture': 6,
            'max_decorations': 10,
            'objects': [
                {
                    'id': 'obj_01',
                    'name': '单人床',
                    'type': 'furniture',
                    'trigger_mode': 'daydream_or_associate',
                    'origin': '初始家具',
                    'visual_meta': {'sprite_key': '', 'slot': 'bed_spot'},
                },
                {
                    'id': 'obj_02',
                    'name': '电脑桌',
                    'type': 'furniture',
                    'trigger_mode': 'web_surfing',
                    'can_message': True,
                    'origin': '初始家具',
                    'visual_meta': {'sprite_key': '', 'slot': 'desk_spot'},
                },
                {
                    'id': 'obj_03',
                    'name': '复古小夜灯',
                    'type': 'decoration',
                    'trigger_mode': 'item_memory',
                    'origin': '初始摆件',
                    'visual_meta': {'sprite_key': '', 'slot': 'bedside_table'},
                },
            ],
        },
        'living_room': {
            'name': '客厅',
            'max_furniture': 6,
            'max_decorations': 10,
            'objects': [
                {
                    'id': 'obj_04',
                    'name': '布艺沙发',
                    'type': 'furniture',
                    'trigger_mode': 'daydream_or_associate',
                    'origin': '初始家具',
                    'visual_meta': {'sprite_key': '', 'slot': 'sofa_spot'},
                },
                {
                    'id': 'obj_05',
                    'name': '窗台绿植',
                    'type': 'decoration',
                    'trigger_mode': 'hobby_gardening',
                    'origin': '初始摆件',
                    'visual_meta': {'sprite_key': '', 'slot': 'window_sill'},
                },
                {
                    'id': 'obj_06',
                    'name': '掌机',
                    'type': 'decoration',
                    'trigger_mode': 'hobby_gaming',
                    'origin': '初始摆件',
                    'visual_meta': {'sprite_key': '', 'slot': 'coffee_table'},
                },
                {
                    'id': 'obj_15',
                    'name': '收纳小木箱',
                    'type': 'furniture',
                    'trigger_mode': 'storage_box',
                    'origin': '初始家具',
                    'visual_meta': {'sprite_key': '', 'slot': 'storage_box_spot'},
                },
            ],
        },
        'kitchen': {
            'name': '厨房',
            'max_furniture': 4,
            'max_decorations': 6,
            'objects': [
                {
                    'id': 'obj_07',
                    'name': '小冰箱',
                    'type': 'furniture',
                    'trigger_mode': 'eat_snack',
                    'origin': '初始家具',
                    'visual_meta': {'sprite_key': '', 'slot': 'fridge_spot'},
                },
                {
                    'id': 'obj_08',
                    'name': '茶水角',
                    'type': 'furniture',
                    'trigger_mode': 'hobby_tea',
                    'origin': '初始家具',
                    'visual_meta': {'sprite_key': '', 'slot': 'tea_counter'},
                },
            ],
        },
        'bathroom': {
            'name': '卫生间',
            'max_furniture': 4,
            'max_decorations': 6,
            'objects': [
                {
                    'id': 'obj_09',
                    'name': '洗漱台',
                    'type': 'furniture',
                    'trigger_mode': 'hygiene_wash',
                    'origin': '初始家具',
                    'visual_meta': {'sprite_key': '', 'slot': 'vanity_spot'},
                },
                {
                    'id': 'obj_10',
                    'name': '浴缸',
                    'type': 'furniture',
                    'trigger_mode': 'hygiene_bath',
                    'origin': '初始家具',
                    'visual_meta': {'sprite_key': '', 'slot': 'bathtub_spot'},
                },
            ],
        },
        'courtyard': {
            'name': '小庭院',
            'max_furniture': 6,
            'max_decorations': 10,
            'objects': [
                {
                    'id': 'obj_11',
                    'name': '菜地',
                    'type': 'furniture',
                    'trigger_mode': 'hobby_gardening',
                    'origin': '初始设施',
                    'visual_meta': {'sprite_key': '', 'slot': 'garden_plots'},
                },
                {
                    'id': 'obj_12',
                    'name': '花坛',
                    'type': 'furniture',
                    'trigger_mode': 'hobby_gardening',
                    'origin': '初始设施',
                    'visual_meta': {'sprite_key': '', 'slot': 'flowerbeds'},
                },
                {
                    'id': 'obj_13',
                    'name': '小水塘',
                    'type': 'furniture',
                    'trigger_mode': 'daydream_or_associate',
                    'origin': '初始设施',
                    'visual_meta': {'sprite_key': '', 'slot': 'pond'},
                },
                {
                    'id': 'obj_14',
                    'name': '庭院小邮箱',
                    'type': 'furniture',
                    'trigger_mode': 'item_memory',
                    'origin': '初始设施',
                    'visual_meta': {'sprite_key': '', 'slot': 'mailbox'},
                },
            ],
        },
        'outside': {
            'name': '外出',
            'max_furniture': 0,
            'max_decorations': 0,
            'objects': [
                {
                    'id': 'out_01',
                    'name': '街角咖啡店',
                    'type': 'place',
                    'trigger_mode': 'outdoor_shop',
                    'origin': '附近街区',
                    'visual_meta': {'sprite_key': '', 'slot': ''},
                },
                {
                    'id': 'out_02',
                    'name': '河边钓鱼点',
                    'type': 'place',
                    'trigger_mode': 'outdoor_fishing',
                    'origin': '附近河畔',
                    'visual_meta': {'sprite_key': '', 'slot': ''},
                },
                {
                    'id': 'out_03',
                    'name': '商业街杂货铺',
                    'type': 'place',
                    'trigger_mode': 'outdoor_shop',
                    'origin': '附近街区',
                    'visual_meta': {'sprite_key': '', 'slot': ''},
                },
                {
                    'id': 'out_04',
                    'name': '附近公园',
                    'type': 'place',
                    'trigger_mode': 'outdoor_walk',
                    'origin': '附近公园',
                    'visual_meta': {'sprite_key': '', 'slot': ''},
                },
            ],
        },
    },
    'inventory': [
        {
            'id': 'inv_01',
            'name': '智能手机',
            'category': 'device',
            'trigger_mode': 'web_surfing',
            'can_message': True,
            'count': 1,
        },
        {
            'id': 'inv_02',
            'name': '草莓大福',
            'category': 'food',
            'effect': {'hunger': 25, 'mood': 10},
            'count': 2,
        },
        {
            'id': 'inv_03',
            'name': '乌龙茶',
            'category': 'food',
            'effect': {'energy': 10, 'hunger': 8, 'mood': 6},
            'count': 2,
        },
    ],
    'daily_timeline': [],
    'pantry': {},
    'courtyard': {
        'plots': [None] * 9,
        'flowerbeds': [None] * 2,
        'pond': {
            'fish': [],
            'last_fed_at': '',
        },
        'mailbox': [],
    },
}

# ---------- 小庭院生态与厨房家常菜配置（纯本地零网络零 sqlite3） ----------

_CROP_CATALOG = (
    {'crop_id': 'tomato', 'name': '番茄', 'cost': 6.0, 'hours': 12.0, 'yield': 2, 'color': '#e65545'},
    {'crop_id': 'bokchoy', 'name': '小青菜', 'cost': 4.0, 'hours': 6.0, 'yield': 2, 'color': '#88cf6b'},
    {'crop_id': 'strawberry', 'name': '草莓', 'cost': 10.0, 'hours': 18.0, 'yield': 2, 'color': '#ef5b78'},
    {'crop_id': 'potato', 'name': '土豆', 'cost': 5.0, 'hours': 16.0, 'yield': 2, 'color': '#d9a45b'},
    {'crop_id': 'pepper', 'name': '青椒', 'cost': 6.0, 'hours': 14.0, 'yield': 2, 'color': '#57b85e'},
)

_FLOWER_CATALOG = (
    {'flower_id': 'sunflower', 'name': '向日葵', 'cost': 8.0, 'hours': 18.0, 'color': ['#ffd147', '#6f4a2e']},
    {'flower_id': 'hydrangea', 'name': '绣球', 'cost': 12.0, 'hours': 24.0, 'color': ['#9dc8f0', '#e3f1fc']},
    {'flower_id': 'daisy', 'name': '雏菊', 'cost': 6.0, 'hours': 12.0, 'color': ['#ffffff', '#f5c74b']},
    {'flower_id': 'rose', 'name': '月季', 'cost': 10.0, 'hours': 20.0, 'color': ['#f07a8c', '#c7485d']},
    {'flower_id': 'lavender', 'name': '薰衣草', 'cost': 9.0, 'hours': 16.0, 'color': ['#b28ee6', '#8d66cc']},
    {'flower_id': 'gardenia', 'name': '栀子花', 'cost': 11.0, 'hours': 20.0, 'color': ['#fffdf7', '#d9e6b8']},
    {'flower_id': 'jasmine', 'name': '茉莉', 'cost': 9.0, 'hours': 16.0, 'color': ['#fffef9', '#e2edc4']},
    {'flower_id': 'tulip', 'name': '郁金香', 'cost': 11.0, 'hours': 18.0, 'color': ['#f28da8', '#ffe08a']},
    {'flower_id': 'osmanthus', 'name': '桂花', 'cost': 10.0, 'hours': 20.0, 'color': ['#f5c969', '#d99a3c']},
)

_FISH_CATALOG = (
    {'fish_id': 'koi', 'name': '锦鲤', 'category': 'ornamental', 'cost': 18.0, 'hours': 24.0, 'color': ['#f2784b', '#fff8ef']},
    {'fish_id': 'goldfish', 'name': '金鱼', 'category': 'ornamental', 'cost': 12.0, 'hours': 18.0, 'color': ['#ffb545', '#ffe194']},
    {'fish_id': 'crucian', 'name': '小鲫鱼', 'category': 'edible', 'cost': 10.0, 'hours': 16.0, 'color': ['#7ba8be', '#d8eaf2']},
    {'fish_id': 'grass_carp', 'name': '草鱼', 'category': 'edible', 'cost': 14.0, 'hours': 20.0, 'color': ['#6ca693', '#cde6dc']},
)

_COOK_RECIPES = {
    'tomato': ('番茄', '番茄炒蛋', 38.0),
    'bokchoy': ('小青菜', '蒜蓉清炒小青菜', 32.0),
    'strawberry': ('草莓', '现熬草莓果酱吐司', 30.0),
    'potato': ('土豆', '家常焖土豆', 38.0),
    'pepper': ('青椒', '虎皮青椒小炒', 34.0),
    'crucian': ('小鲫鱼', '奶白鲫鱼豆腐汤', 42.0),
    'grass_carp': ('草鱼', '家常清炖鱼块', 42.0),
}

_INGREDIENT_NAMES = {k: v[0] for k, v in _COOK_RECIPES.items()}

_SOFT_FLOWER_PALETTES = (
    ['#f4a7b9', '#fbe3a8'],
    ['#b5c9eb', '#e8f1fb'],
    ['#d7b9e8', '#f6e7b8'],
    ['#f7c59f', '#fff3d6'],
    ['#f8f4ea', '#c8deb5'],
    ['#a7d8c9', '#eef8f3'],
    ['#f29b9b', '#ffe1a6'],
)
_SOFT_CROP_COLORS = ('#e87d63', '#8cc777', '#e6a35c', '#c97da8', '#78b892', '#df6d7d')
_SOFT_FISH_PALETTES = (
    ['#e88d67', '#fde8d7'],
    ['#7baec4', '#d9eef7'],
    ['#8bb89d', '#d9eee0'],
    ['#d995a8', '#fce4eb'],
    ['#d9b36c', '#fbf0d4'],
)


def _default_custom_catalogs():
    return {
        'flowers': [],
        'crops': [],
        'fish': [],
        'recipes': [],
        'decorations': [],
    }


def _default_courtyard():
    return {
        'plots': [None] * 9,
        'flowerbeds': [None] * 2,
        'pond': {'fish': [], 'last_fed_at': ''},
        'mailbox': [],
    }


def _ensure_courtyard_schema(state):
    """兼容旧版 world_state.json，无损补齐 courtyard、pantry、custom_catalogs 与 activity_until 字段。"""
    st = state.get('status')
    if isinstance(st, dict):
        st.setdefault('activity_kind', '')
        st.setdefault('activity_until', '')
    if not isinstance(state.get('pantry'), dict):
        state['pantry'] = {}
    cc = state.get('custom_catalogs')
    if not isinstance(cc, dict):
        cc = _default_custom_catalogs()
        state['custom_catalogs'] = cc
    for ck in ('flowers', 'crops', 'fish', 'recipes', 'decorations'):
        if not isinstance(cc.get(ck), list):
            cc[ck] = []
    if not isinstance(state.get('somatic_traces'), list):
        state['somatic_traces'] = []
    cy = state.get('courtyard')
    if not isinstance(cy, dict):
        cy = _default_courtyard()
        state['courtyard'] = cy
    plots = cy.get('plots')
    if not isinstance(plots, list):
        plots = [None] * 9
    if len(plots) < 9:
        plots = list(plots) + [None] * (9 - len(plots))
    elif len(plots) > 9:
        plots = list(plots[:9])
    cy['plots'] = plots

    fbs = cy.get('flowerbeds')
    if not isinstance(fbs, list):
        fbs = [None] * 2
    if len(fbs) < 2:
        fbs = list(fbs) + [None] * (2 - len(fbs))
    elif len(fbs) > 2:
        fbs = list(fbs[:2])
    cy['flowerbeds'] = fbs

    pond = cy.get('pond')
    if not isinstance(pond, dict):
        pond = {'fish': [], 'last_fed_at': ''}
        cy['pond'] = pond
    if not isinstance(pond.get('fish'), list):
        pond['fish'] = []
    pond.setdefault('last_fed_at', '')

    if not isinstance(cy.get('mailbox'), list):
        cy['mailbox'] = []
    # 无损补齐内置收纳小木箱（obj_15），供杂物与备用种子/鱼苗收纳及真实取用动线
    rooms = state.get('rooms')
    if isinstance(rooms, dict):
        has_box = any(
            isinstance(o, dict) and o.get('id') == 'obj_15'
            for r in rooms.values() if isinstance(r, dict)
            for o in (r.get('objects') or [])
        )
        if not has_box:
            dst_rk = 'living_room' if isinstance(rooms.get('living_room'), dict) else (
                'bedroom' if isinstance(rooms.get('bedroom'), dict) else ''
            )
            if dst_rk:
                rooms[dst_rk].setdefault('objects', []).append({
                    'id': 'obj_15',
                    'name': '收纳小木箱',
                    'type': 'furniture',
                    'trigger_mode': 'storage_box',
                    'origin': '初始家具',
                    'visual_meta': {'sprite_key': '', 'slot': 'storage_box_spot'},
                })
    return cy


def _clean_catalog_item_name(name, kind=''):
    """规范化物品名（去除末尾'种子/花籽/鱼苗'等包装后缀，保留真实品种名）。"""
    s = str(name or '').strip()[:24]
    if not s:
        return ''
    if kind == 'flowers':
        s = re.sub(r'(?:花籽|花种|种子|花苗|幼苗)$', '', s).strip() or s
    elif kind == 'crops':
        s = re.sub(r'(?:菜种|菜籽|种子|菜苗|幼苗)$', '', s).strip() or s
    elif kind == 'fish':
        s = re.sub(r'(?:鱼苗|苗)$', '', s).strip() or s
    return s


def _stable_custom_id(name):
    import hashlib as _hl
    h = _hl.sha1(str(name or '').strip().lower().encode('utf-8')).hexdigest()[:8]
    return 'custom_%s' % h


def _hash_idx(name, mod):
    import hashlib as _hl
    return int(_hl.sha1(str(name or '').encode('utf-8')).hexdigest()[:8], 16) % max(1, mod)


def _resolve_or_register_item(state, kind, name, hints=None):
    """活图鉴统一解析与自动登记：先查内置，再查 custom_catalogs；未命中时保留真实名称并持久化，严禁篡改成向日葵/番茄/锦鲤。"""
    _ensure_courtyard_schema(state)
    cc = state['custom_catalogs']
    h = hints if isinstance(hints, dict) else {}
    clean_name = _clean_catalog_item_name(name, kind=kind)

    if kind == 'flowers':
        if not clean_name:
            return dict(_FLOWER_CATALOG[0])
        hit = _match_catalog_entry(_FLOWER_CATALOG, 'flower_id', clean_name)
        if hit:
            return dict(hit)
        hit = _match_catalog_entry(cc['flowers'], 'flower_id', clean_name)
        if hit:
            return dict(hit)
        pal = list(h['color']) if isinstance(h.get('color'), list) and len(h['color']) == 2 else list(_SOFT_FLOWER_PALETTES[_hash_idx(clean_name, len(_SOFT_FLOWER_PALETTES))])
        entry = {
            'flower_id': _stable_custom_id('flower:' + clean_name),
            'name': clean_name,
            'cost': float(_safe_float(h.get('cost', 10.0), 10.0, lo=1.0, hi=500.0)),
            'hours': float(_safe_float(h.get('hours', 18.0), 18.0, lo=2.0, hi=72.0)),
            'color': pal,
        }
        cc['flowers'].append(entry)
        return dict(entry)

    if kind == 'crops':
        if not clean_name:
            return dict(_CROP_CATALOG[0])
        hit = _match_catalog_entry(_CROP_CATALOG, 'crop_id', clean_name)
        if hit:
            return dict(hit)
        hit = _match_catalog_entry(cc['crops'], 'crop_id', clean_name)
        if hit:
            return dict(hit)
        col = str(h.get('color') or '') or _SOFT_CROP_COLORS[_hash_idx(clean_name, len(_SOFT_CROP_COLORS))]
        entry = {
            'crop_id': _stable_custom_id('crop:' + clean_name),
            'name': clean_name,
            'cost': float(_safe_float(h.get('cost', 6.0), 6.0, lo=1.0, hi=500.0)),
            'hours': float(_safe_float(h.get('hours', 12.0), 12.0, lo=2.0, hi=72.0)),
            'yield': int(_safe_float(h.get('yield', 2), 2, lo=1, hi=6)),
            'color': col,
        }
        cc['crops'].append(entry)
        return dict(entry)

    if kind == 'fish':
        if not clean_name:
            return dict(_FISH_CATALOG[0])
        hit = _match_catalog_entry(_FISH_CATALOG, 'fish_id', clean_name)
        if hit:
            return dict(hit)
        hit = _match_catalog_entry(cc['fish'], 'fish_id', clean_name)
        if hit:
            return dict(hit)
        fcat = str(h.get('category') or '').strip().lower()
        if fcat not in ('edible', 'ornamental'):
            edible_kw = ('鲫', '草鱼', '鲤', '鲈', '鲶', '虾', '蟹', '泥鳅', '黄鳝', '青鱼', '鲢', '鳙', '鲑', '鳟', '带鱼', '鲳', '小龙虾')
            fcat = 'edible' if (any(k in clean_name for k in edible_kw) and '锦鲤' not in clean_name and '金鱼' not in clean_name) else 'ornamental'
        pal = list(h['color']) if isinstance(h.get('color'), list) and len(h['color']) == 2 else list(_SOFT_FISH_PALETTES[_hash_idx(clean_name, len(_SOFT_FISH_PALETTES))])
        entry = {
            'fish_id': _stable_custom_id('fish:' + clean_name),
            'name': clean_name,
            'category': fcat,
            'cost': float(_safe_float(h.get('cost', 14.0), 14.0, lo=1.0, hi=500.0)),
            'hours': float(_safe_float(h.get('hours', 18.0), 18.0, lo=2.0, hi=72.0)),
            'color': pal,
        }
        cc['fish'].append(entry)
        return dict(entry)

    if kind == 'decorations':
        if not clean_name:
            return {'name': '小摆件', 'cost': 45.0, 'target_room': 'living_room'}
        for dname, dcost, droom in _DECOR_CATALOG:
            if clean_name == dname:
                return {'name': dname, 'cost': dcost, 'target_room': droom}
        hit = next((x for x in cc['decorations'] if isinstance(x, dict) and x.get('name') == clean_name), None)
        if hit:
            return dict(hit)
        entry = {
            'name': clean_name,
            'cost': float(_safe_float(h.get('cost', 55.0), 55.0, lo=10.0, hi=1000.0)),
            'target_room': str(h.get('target_room') or 'living_room'),
        }
        cc['decorations'].append(entry)
        return dict(entry)

    return {'name': clean_name}


def _infer_trigger_mode(name, category='decoration'):
    """为任意新加入的摆件/家具自动分配通用交互标签，无需为每件新物品写死代码。"""
    s = str(name or '')
    cat = str(category or '').lower()
    if cat == 'food':
        return 'eat_snack'
    if any(k in s for k in ('盆栽', '多肉', '绿植', '花', '草', '仙人掌', '薄荷')):
        return 'hobby_gardening'
    if any(k in s for k in ('茶具', '茶壶', '茶杯', '咖啡', '杯')):
        return 'hobby_tea'
    if any(k in s for k in ('掌机', '游戏', '手柄', '棋')):
        return 'hobby_gaming'
    if any(k in s for k in ('抱枕', '玩偶', '毛绒', '鱼缸', '留声机', '香薰', '台灯', '夜灯', '风铃')):
        return 'daydream_or_associate'
    return 'item_memory'


_CAT_FLOWER_RE = re.compile(r'花籽|花种|花苗|月季|玫瑰|栀子|茉莉|郁金香|桂花|风信子|向日葵|绣球|雏菊|薰衣草|康乃馨|百合|牡丹|樱花|梅花|兰花|荷花|睡莲|海棠|蔷薇|芙蓉|满天星|桔梗|紫罗兰|铃兰|雏菊|含羞草|花$')
_CAT_CROP_RE = re.compile(r'菜种|菜籽|菜苗|种子|番茄|西红柿|青菜|草莓|土豆|马铃薯|青椒|辣椒|黄瓜|萝卜|白菜|菠菜|生菜|茄子|南瓜|冬瓜|丝瓜|豆角|豌豆|玉米|蒜苗|葱|香菜|韭菜|红薯|蓝莓|西瓜|甜瓜')
_CAT_FISH_RE = re.compile(r'鱼苗|锦鲤|金鱼|鲫鱼|草鱼|小龙虾|泥鳅|黄鳝|鲤鱼|鲈鱼|斗鱼|孔雀鱼|斑马鱼|热带鱼|小乌龟|龟苗|河虾|鱼$')
_CAT_DECOR_RE = re.compile(r'摆件|玩偶|抱枕|公仔|手办|盆栽|多肉|鱼缸|茶具|茶壶|钓具架|留声机|唱片机|日历|台历|台灯|夜灯|香薰|蜡烛|相框|挂画|风铃|花瓶|书架|地毯|沙发|小桌|收纳盒|八音盒|音乐盒|闹钟|挂钟|毛绒')
_CAT_FOOD_RE = re.compile(r'外卖|奶茶|咖啡|果茶|蛋糕|布丁|大福|牛肉汤|拉面|米线|寿司|炸鸡|烤串|汉堡|披萨|煎饼|包子|饺子|馄饨|小笼包|蛋挞|曲奇|薯片|零食|点心|甜品|酸奶|冰淇淋|面包|吐司|三明治|饭团|关东煮|螺蛳粉|凉皮|烤冷面|热汤|盒饭')


def _infer_item_category(state, name, raw_cat=''):
    """投递进邮箱前的智能分类纠偏：结合内置图鉴、custom_catalogs 与关键词自动修正漏填/误填的 category。"""
    s = str(name or '').strip()
    cat = str(raw_cat or '').strip().lower()
    if cat in ('seed_flower', 'seed_crop', 'fish_fry'):
        return cat
    _ensure_courtyard_schema(state)
    cc = state['custom_catalogs']
    clean_fl = _clean_catalog_item_name(s, 'flowers')
    clean_cr = _clean_catalog_item_name(s, 'crops')
    clean_fi = _clean_catalog_item_name(s, 'fish')

    # 若名称含盆栽/多肉/干花/花瓶/抱枕等明确摆件特征，优先归入 decoration
    if _CAT_DECOR_RE.search(s) and not any(k in s for k in ('花籽', '花种', '花苗', '种子', '鱼苗')):
        return 'decoration' if cat not in ('furniture',) else cat
    # 活图鉴与内置花卉/作物/鱼苗精确匹配（即使模型填了 item / food 也能准确纠偏）
    if (_match_catalog_entry(_FLOWER_CATALOG, 'flower_id', clean_fl)
            or _match_catalog_entry(cc['flowers'], 'flower_id', clean_fl)
            or _CAT_FLOWER_RE.search(s)):
        if not any(k in s for k in ('花茶', '桂花糕', '玫瑰饼', '茉莉奶', '茉莉茶', '鲜花饼')):
            return 'seed_flower'
    if (_match_catalog_entry(_CROP_CATALOG, 'crop_id', clean_cr)
            or _match_catalog_entry(cc['crops'], 'crop_id', clean_cr)
            or _CAT_CROP_RE.search(s)):
        if any(k in s for k in ('种', '籽', '苗')) or cat in ('', 'item', 'seed'):
            return 'seed_crop'
    if (_match_catalog_entry(_FISH_CATALOG, 'fish_id', clean_fi)
            or _match_catalog_entry(cc['fish'], 'fish_id', clean_fi)
            or _CAT_FISH_RE.search(s)):
        if not any(k in s for k in ('鱼汤', '烤鱼', '鱼片', '鱼丸', '鱼干', '炖鱼', '鱼豆腐', '酸菜鱼', '鱼香')):
            return 'fish_fry'
    if cat in ('decoration', 'furniture', 'food'):
        return cat
    if _CAT_FOOD_RE.search(s):
        return 'food'
    return cat or 'item'


def _ingredient_display_name(state, ing_id):
    if ing_id in _INGREDIENT_NAMES:
        return _INGREDIENT_NAMES[ing_id]
    cc = (state.get('custom_catalogs') or {}) if isinstance(state, dict) else {}
    for rec in (cc.get('recipes') or []):
        if isinstance(rec, dict) and rec.get('ingredient_id') == ing_id:
            return rec.get('ingredient_name') or ing_id
    for c in (cc.get('crops') or []):
        if isinstance(c, dict) and c.get('crop_id') == ing_id:
            return c.get('name') or ing_id
    for f in (cc.get('fish') or []):
        if isinstance(f, dict) and f.get('fish_id') == ing_id:
            return f.get('name') or ing_id
    return ing_id


def _add_somatic_trace(state, trace_type, label, now, duration_hours=3.0):
    """记录温和的体感余温（如温泉暖意 warm_cozy），自动清理过期条目。"""
    _ensure_courtyard_schema(state)
    traces = []
    for t in (state.get('somatic_traces') or []):
        if not isinstance(t, dict):
            continue
        exp = _parse_ts(t.get('expires_at'))
        if exp is None or now < exp:
            traces.append(t)
    traces = [t for t in traces if t.get('type') != trace_type]
    traces.append({
        'type': str(trace_type),
        'label': str(label or trace_type)[:40],
        'ts': _fmt_ts(now),
        'expires_at': _fmt_ts(now + timedelta(hours=float(duration_hours))),
    })
    state['somatic_traces'] = traces[-6:]


_COLD_FOOD_RE = re.compile(r'冰|奶茶|果茶|冰淇淋|雪糕|汽水|可乐|冰美式|冷饮|冻|奶昔|圣代')
_WARM_FOOD_RE = re.compile(r'热|汤|面|粥|茶|咖啡|拉面|馄饨|饺子|包子|火锅|豆浆|乌龙|米线|砂锅|关东煮|煎饼')


def _classify_food_somatic(name, is_hot_cooked=False):
    """识别吃喝带来的冷暖微体感，返回 (trace_type, label, hours) 或 None。"""
    nm = str(name or '').strip()
    if is_hot_cooked:
        return ('warm_stomach', '刚吃上自己做的热饭，胃里暖烘烘的', 2.5)
    if not nm:
        return None
    if _COLD_FOOD_RE.search(nm) and '热' not in nm:
        return ('cool_refresh', '刚喝了点冰凉的，喉咙和指尖凉丝丝的', 1.5)
    if _WARM_FOOD_RE.search(nm):
        return ('warm_stomach', '刚吃/喝了口热乎东西，胃里暖烘烘的', 2.0)
    return None


def _weather_climate_cue(data_dir, conf, now):
    """纯只读调用 weather.fresh_snapshot() 解析当地冷风/晴暖特征（使用 wind_speed 与 kind）。"""
    try:
        snap = weather_mod.fresh_snapshot(data_dir, conf, max_age_hours=3.0, now=now)
    except Exception:
        snap = None
    if not isinstance(snap, dict):
        return {'snap': None, 'is_chill': False, 'is_warm_sun': False, 'temp': None, 'wind_speed': 0.0, 'kind': ''}
    temp = _safe_float(snap.get('temp'), None)
    wind = _safe_float(snap.get('wind_speed'), 0.0) or 0.0
    kind = str(snap.get('kind') or '').strip().lower()
    is_chill = bool(
        (temp is not None and temp <= 12.0)
        or wind >= 20.0
        or kind in ('rain', 'snow', 'storm')
    )
    is_warm_sun = bool(
        kind == 'clear' and temp is not None and 18.0 <= temp <= 28.0 and wind < 20.0
    )
    return {
        'snap': snap,
        'is_chill': is_chill,
        'is_warm_sun': is_warm_sun,
        'temp': temp,
        'wind_speed': wind,
        'kind': kind,
    }


def relieve_somatic_traces(state, action_tag, now):
    """空间自救与缓解闭环：按当前动作主动消除、转化或加速衰减对应微体感（兼容 4 字段结构）。"""
    if not isinstance(state, dict):
        return []
    now = now or datetime.now()
    tag = str(action_tag or '').strip().lower()
    traces = [dict(t) for t in (state.get('somatic_traces') or []) if isinstance(t, dict)]
    changed_types = []

    if tag in ('warm_bath', 'warm_tea', 'hot_meal'):
        had_chill = any(t.get('type') == 'outdoor_chill' for t in traces)
        if had_chill:
            traces = [t for t in traces if t.get('type') != 'outdoor_chill']
            if tag == 'warm_bath':
                conv_type, conv_lbl, conv_h = 'bath_warm', '泡进热水澡里把寒气全驱散了，浑身暖融融的', 3.0
            elif tag == 'warm_tea':
                conv_type, conv_lbl, conv_h = 'warm_cozy', '捧着热茶慢悠悠喝完，刚才在外吹的寒气散开了', 2.5
            else:
                conv_type, conv_lbl, conv_h = 'warm_stomach', '吃完这顿热乎的，外面带回来的凉意也散了', 2.5
            traces = [t for t in traces if t.get('type') != conv_type]
            traces.append({
                'type': conv_type,
                'label': conv_lbl,
                'ts': _fmt_ts(now),
                'expires_at': _fmt_ts(now + timedelta(hours=conv_h)),
            })
            changed_types.extend(['outdoor_chill->' + conv_type])

    if tag in ('walk_stretch', 'sofa_rest', 'wash_fresh'):
        new_traces = []
        for t in traces:
            if t.get('type') == 'mild_fatigue':
                exp = _parse_ts(t.get('expires_at'))
                if exp is not None and exp > now:
                    rem_sec = (exp - now).total_seconds()
                    # 走动散步/伸懒腰/洗把脸：剩余疲惫时长加速缩至 1/3（最少留 2 分钟平滑收尾）
                    t['expires_at'] = _fmt_ts(now + timedelta(seconds=max(120.0, rem_sec / 3.0)))
                    changed_types.append('mild_fatigue_relieved')
            new_traces.append(t)
        traces = new_traces

    if tag in ('comfort_or_feed', 'pat_afterglow'):
        new_traces = []
        for t in traces:
            if t.get('type') == 'guarded_ruffled':
                exp = _parse_ts(t.get('expires_at'))
                if exp is not None and exp > now:
                    rem_sec = (exp - now).total_seconds()
                    t['expires_at'] = _fmt_ts(now + timedelta(seconds=max(60.0, rem_sec * 0.5)))
                    changed_types.append('guarded_ruffled_softened')
            new_traces.append(t)
        traces = new_traces

    # 只保留未过期条目并限制上限 6 条
    kept = []
    for t in traces:
        exp = _parse_ts(t.get('expires_at'))
        if exp is None or now < exp:
            kept.append(t)
    state['somatic_traces'] = kept[-6:]
    return changed_types


def _load_scene_interactions_for_place(data_dir, place_name):
    """纯本地读取 scenes_catalog.json 中对应地点的交互点列表（零 sqlite3 / 零网络）。"""
    pname = str(place_name or '').strip()
    if not pname:
        return []
    sc_path = os.path.join(data_dir or 'data', 'world_assets', 'scenes_catalog.json')
    try:
        items = io_util.load_json_safe(sc_path, list, expected_type=list)
    except Exception:
        items = []
    matched = None
    for s in items:
        if not isinstance(s, dict):
            continue
        sn = str(s.get('name') or '').strip()
        if sn and (sn == pname or sn in pname or pname in sn):
            matched = s
            break
    if matched and isinstance(matched.get('interactions'), list) and matched['interactions']:
        return [dict(x) for x in matched['interactions'] if isinstance(x, dict)]
    try:
        from . import world_svg_kit
        place_map = (
            (('河边', '水边', '钓鱼', '江边', '湖边'), 'river_spot'),
            (('商业街', '杂货', '小卖部'), 'commercial_street'),
            (('咖啡', '奶茶', '茶馆'), 'coffee_shop'),
            (('公园', '散步', '草坪'), 'park'),
            (('菜市场', '超市', '集市'), 'market'),
            (('书店', '图书馆'), 'bookstore'),
        )
        lid = ''
        for toks, cand in place_map:
            if any(t in pname for t in toks):
                lid = cand
                break
        return world_svg_kit.build_scene_interactions(None, place_name=pname, loc_id=lid)
    except Exception:
        return []


def _execute_outdoor_interaction_in_state(state, inter, place_name, now):
    """结算单次外部地图通用交互原语（gather_fish / buy_local / rest_soak / explore_view）。"""
    if not isinstance(inter, dict):
        return None
    _ensure_courtyard_schema(state)
    st = state['status']
    atype = str(inter.get('action_type') or 'explore_view').strip().lower()
    hs_id = str(inter.get('id') or '').strip()
    hs_name = str(inter.get('name') or place_name or '外面').strip()[:20]
    item_name = str(inter.get('item_name') or '').strip()[:20]
    cost = _safe_float(inter.get('cost', 0), 0.0, lo=0.0, hi=200.0)
    pname = str(place_name or (state.get('active_outing') or {}).get('place') or '外面').strip()

    energy = _safe_float(st.get('energy', 80.0), 80.0)
    hunger = _safe_float(st.get('hunger', 70.0), 70.0)
    clean = _safe_float(st.get('cleanliness', 85.0), 85.0)
    wallet = _safe_float(st.get('wallet_balance', 0.0), 0.0)

    act = ''
    story_line = ''
    prop_event = {'item_name': item_name or hs_name, 'category': 'item', 'pet_effect': 'gentle_bob'}
    highlight = ''

    if atype == 'gather_fish':
        fish_nm = item_name or '小鲫鱼'
        spec = _resolve_or_register_item(state, 'fish', fish_nm, hints={'category': 'edible'})
        pantry = state.setdefault('pantry', {})
        pantry[spec['fish_id']] = int(pantry.get(spec['fish_id'], 0)) + 1
        st['energy'] = round(_clamp(energy - 3.5), 1)
        st['mood'] = '开心'
        act = '在%s的%s甩竿垂钓，钓起一条新鲜%s收进了厨房食材袋' % (pname, hs_name, spec['name'])
        story_line = '在%s钓起了一条新鲜%s，准备带回厨房炖汤。' % (hs_name, spec['name'])
        prop_event = {'item_name': spec['name'], 'category': 'food', 'pet_effect': 'gentle_bob'}
        highlight = 'outdoor_gather'
    elif atype == 'buy_local':
        buy_nm = item_name or ('%s特产点心' % pname[:4])
        if cost > 0 and wallet < cost:
            # 余额不足自动平滑降级为逛逛观景，绝不负余额
            st['mood'] = '平静'
            act = '在%s的%s前看了看%s，盘算了下零花钱先忍住了' % (pname, hs_name, buy_nm)
            story_line = '路过%s看了看%s，决定先省着点花。' % (hs_name, buy_nm)
        else:
            if cost > 0:
                st['wallet_balance'] = round(max(0.0, wallet - cost), 2)
            cat = _infer_item_category(state, buy_nm, 'food' if any(k in buy_nm for k in ('大福', '拿铁', '饼', '茶', '奶', '面', '汤', '点心', '果', '咖啡')) else 'item')
            inv = state.setdefault('inventory', [])
            matched = next((i for i in inv if i.get('name') == buy_nm), None)
            if matched:
                matched['count'] = int(matched.get('count', 0)) + 1
                added = matched
            else:
                inv_ids = {i.get('id') for i in inv}
                added = {
                    'id': _next_id('inv', inv_ids),
                    'name': buy_nm,
                    'category': 'food' if cat == 'food' else 'item',
                    'effect': {'hunger': 24, 'mood': 8} if cat == 'food' else {},
                    'count': 1,
                    'origin': '%s买的' % pname,
                }
                inv.append(added)
            if cat == 'food' and hunger < 65.0:
                _consume_food(state, added, now)
                act = '在%s的%s花%.0f块买了%s，趁热当场吃掉了' % (pname, hs_name, cost, buy_nm)
                story_line = '在%s花%.0f块买了%s趁热吃掉，挺满足。' % (hs_name, cost, buy_nm)
                prop_event = {'item_name': buy_nm, 'category': 'food', 'pet_effect': 'eat_bounce'}
                highlight = 'consume_item'
            else:
                st['mood'] = '开心'
                act = '在%s的%s花%.0f块买了%s收进包里' % (pname, hs_name, cost, buy_nm)
                story_line = '在%s顺手花%.0f块买了个%s装回包里。' % (hs_name, cost, buy_nm)
                prop_event = {'item_name': buy_nm, 'category': cat, 'pet_effect': 'gentle_bob'}
                highlight = 'purchase_item'
    elif atype == 'rest_soak':
        st['energy'] = round(_clamp(energy + 12.0), 1)
        st['mood'] = '惬意'
        is_warm = bool(inter.get('warm_soak')) or any(k in (pname + hs_name) for k in ('温泉', '汤屋', '泡汤', '足浴', '热泉'))
        if is_warm:
            st['cleanliness'] = round(_clamp(clean + 15.0), 1)
            _add_somatic_trace(state, 'warm_cozy', '刚泡完%s浑身暖洋洋的' % hs_name, now, duration_hours=3.5)
            act = '在%s的%s舒舒服服泡了会儿汤，整个人暖洋洋的' % (pname, hs_name)
            story_line = '在%s泡得浑身暖融融的，疲惫散了不少。' % hs_name
        else:
            act = '在%s的%s安静歇了会儿，吹着风恢复了不少精力' % (pname, hs_name)
            story_line = '在%s歇脚发了会儿呆，整个人松弛下来。' % hs_name
        highlight = 'outdoor_rest'
    else:
        st['mood'] = '惬意'
        act = '在%s的%s慢悠悠看了一会儿风景' % (pname, hs_name)
        story_line = '在%s驻足看了会儿风景，心情舒坦了不少。' % hs_name
        highlight = 'outdoor_explore'

    st['current_location'] = 'outside'
    st['pose'] = 'sitting' if atype == 'rest_soak' else 'standing'
    st['active_outdoor_hotspot_id'] = hs_id
    st['current_action'] = act
    _append_timeline(state, act, now)

    ao = state.get('active_outing')
    if not isinstance(ao, dict) or ao.get('place') != pname:
        ao = {
            'outing_id': 'out_%s_%04d' % (now.strftime('%Y%m%d_%H%M%S'), random.randint(1000, 9999)),
            'place': pname,
            'trigger_mode': 'outdoor_walk',
            'started_ts': _fmt_ts(now),
            'story': '',
            'feeling': st['mood'],
            'recorded': False,
        }
        state['active_outing'] = ao
    old_story = str(ao.get('story') or '').strip()
    if story_line and story_line not in old_story:
        ao['story'] = ((old_story + ' ' + story_line).strip() if old_story else story_line)[:260]
        ao['recorded'] = False
    ao['feeling'] = st['mood']
    return {
        'hotspot_id': hs_id,
        'hotspot_name': hs_name,
        'action_type': atype,
        'action': act,
        'prop': prop_event,
        'highlight': highlight,
    }


def execute_outdoor_interaction(data_dir, interaction=None, place_name='', conf=None, now=None):
    """公开入口：对当前外出地点执行指定或自动挑选的户外交互并原子落盘。"""
    if not is_enabled(conf):
        return None
    now = now or datetime.now()
    with _LOCK:
        state = _load_unlocked(data_dir, now=now)
        pname = str(place_name or (state.get('active_outing') or {}).get('place') or '').strip()
        if not pname:
            return None
        inter = interaction
        if not isinstance(inter, dict):
            inters = _load_scene_interactions_for_place(data_dir, pname)
            if not inters:
                return None
            inter = random.choice(inters)
        res = _execute_outdoor_interaction_in_state(state, inter, pname, now)
        if not res:
            return None
        _clamp_vitals(state['status'])
        ts = _fmt_ts(now)
        state['meta']['last_activity_ts'] = ts
        state['meta']['last_updated'] = ts
        _atomic_write(_state_path(data_dir), state)
        state['_outdoor_interaction'] = res
        return state


def _advance_courtyard_growth(state, now):
    """纯时间戳推进庭院作物、花坛与水塘鱼苗生长阶段（零网络零数据库）。"""
    cy = _ensure_courtyard_schema(state)
    changed = False
    for p in cy['plots']:
        if not isinstance(p, dict):
            continue
        t0 = _parse_ts(p.get('planted_at'))
        t1 = _parse_ts(p.get('mature_at'))
        if t0 is None or t1 is None or t1 <= t0:
            continue
        frac = (now - t0).total_seconds() / (t1 - t0).total_seconds()
        new_stage = 'mature' if frac >= 1.0 else ('growing' if frac >= 0.35 else 'seed')
        if p.get('stage') != new_stage:
            p['stage'] = new_stage
            changed = True
    for fb in cy['flowerbeds']:
        if not isinstance(fb, dict):
            continue
        t0 = _parse_ts(fb.get('planted_at'))
        t1 = _parse_ts(fb.get('bloomed_at'))
        if t0 is None or t1 is None or t1 <= t0:
            continue
        frac = (now - t0).total_seconds() / (t1 - t0).total_seconds()
        new_stage = 'bloom' if frac >= 1.0 else ('bud' if frac >= 0.45 else 'seed')
        if fb.get('stage') != new_stage:
            fb['stage'] = new_stage
            changed = True
    for fish in cy['pond']['fish']:
        if not isinstance(fish, dict):
            continue
        t1 = _parse_ts(fish.get('grown_at'))
        if t1 is None:
            continue
        new_stage = 'grown' if now >= t1 else 'fry'
        if fish.get('stage') != new_stage:
            fish['stage'] = new_stage
            changed = True
    return changed


def _match_catalog_entry(catalog, key_field, query):
    q = str(query or '').strip()
    if not q:
        return None
    for e in catalog:
        if q == e[key_field] or q == e['name'] or e['name'] in q or q in e['name']:
            return e
    return None


def _deliver_to_mailbox(state, kind, name, now, prepaid=True, item_data=None, note=''):
    """统一投递至庭院小邮箱（已付款与获赠物品永不自动过期消失）。"""
    cy = _ensure_courtyard_schema(state)
    entry = {
        'id': 'mb_%s_%04d' % (now.strftime('%Y%m%d_%H%M%S'), random.randint(1000, 9999)),
        'kind': kind if kind in ('delivery', 'gift', 'online_order') else 'online_order',
        'name': str(name or '包裹').strip()[:28],
        'arrived_at': _fmt_ts(now),
        'prepaid': bool(prepaid),
        'item_data': dict(item_data) if isinstance(item_data, dict) else {},
        'note': str(note or '').strip()[:80],
    }
    cy['mailbox'].append(entry)
    return entry


def _plant_crop_in_state(state, spec, now, charge_wallet=False):
    cy = _ensure_courtyard_schema(state)
    empty_idx = next((i for i, p in enumerate(cy['plots']) if p is None), -1)
    if empty_idx < 0:
        return None
    cost = float(spec.get('cost', 6.0))
    st = state['status']
    if charge_wallet:
        bal = float(st.get('wallet_balance', 0.0))
        if bal < cost:
            return None
        st['wallet_balance'] = round(max(0.0, bal - cost), 2)
    mature_dt = now + timedelta(hours=float(spec.get('hours', 12.0)))
    entry = {
        'crop_id': spec['crop_id'],
        'name': spec['name'],
        'stage': 'seed',
        'planted_at': _fmt_ts(now),
        'mature_at': _fmt_ts(mature_dt),
        'watered_at': _fmt_ts(now),
    }
    if spec.get('color'):
        entry['color'] = spec['color']
    cy['plots'][empty_idx] = entry
    return empty_idx


def _plant_flower_in_state(state, spec, now, charge_wallet=False):
    cy = _ensure_courtyard_schema(state)
    empty_idx = next((i for i, fb in enumerate(cy['flowerbeds']) if fb is None), -1)
    if empty_idx < 0:
        return None
    cost = float(spec.get('cost', 8.0))
    st = state['status']
    if charge_wallet:
        bal = float(st.get('wallet_balance', 0.0))
        if bal < cost:
            return None
        st['wallet_balance'] = round(max(0.0, bal - cost), 2)
    bloom_dt = now + timedelta(hours=float(spec.get('hours', 18.0)))
    entry = {
        'flower_id': spec['flower_id'],
        'name': spec['name'],
        'stage': 'seed',
        'planted_at': _fmt_ts(now),
        'bloomed_at': _fmt_ts(bloom_dt),
    }
    if spec.get('color'):
        entry['color'] = list(spec['color']) if isinstance(spec['color'], (list, tuple)) else spec['color']
    cy['flowerbeds'][empty_idx] = entry
    return empty_idx


def _add_fish_in_state(state, spec, now, charge_wallet=False):
    cy = _ensure_courtyard_schema(state)
    fishes = cy['pond']['fish']
    if len(fishes) >= 6:
        return None
    cost = float(spec.get('cost', 12.0))
    st = state['status']
    if charge_wallet:
        bal = float(st.get('wallet_balance', 0.0))
        if bal < cost:
            return None
        st['wallet_balance'] = round(max(0.0, bal - cost), 2)
    grown_dt = now + timedelta(hours=float(spec.get('hours', 18.0)))
    entry = {
        'fish_id': spec['fish_id'],
        'name': spec['name'],
        'category': spec.get('category', 'ornamental'),
        'stage': 'fry',
        'added_at': _fmt_ts(now),
        'grown_at': _fmt_ts(grown_dt),
    }
    if spec.get('color'):
        entry['color'] = list(spec['color']) if isinstance(spec['color'], (list, tuple)) else spec['color']
    fishes.append(entry)
    return entry


def _resolve_or_register_recipe(state, ing_id):
    """查找或动态合成家常菜谱，并写入 custom_catalogs.recipes 持久化。"""
    _ensure_courtyard_schema(state)
    if ing_id in _COOK_RECIPES:
        return _COOK_RECIPES[ing_id]
    cc = state['custom_catalogs']
    for rec in cc['recipes']:
        if isinstance(rec, dict) and rec.get('ingredient_id') == ing_id:
            return (
                str(rec.get('ingredient_name') or ing_id),
                str(rec.get('dish_name') or '家常小炒'),
                float(_safe_float(rec.get('hunger_gain', 36.0), 36.0, lo=15.0, hi=60.0)),
            )
    fish_ent = next((f for f in cc['fish'] if isinstance(f, dict) and f.get('fish_id') == ing_id), None)
    if fish_ent:
        ing_name = fish_ent.get('name') or ing_id
        dish_name = '家常炖%s' % ing_name
        gain = 40.0
    else:
        crop_ent = next((c for c in cc['crops'] if isinstance(c, dict) and c.get('crop_id') == ing_id), None)
        ing_name = (crop_ent.get('name') if crop_ent else _ingredient_display_name(state, ing_id)) or ing_id
        is_aquatic = any(k in ing_name for k in ('鱼', '虾', '蟹', '泥鳅', '黄鳝'))
        dish_name = ('家常炖%s' % ing_name) if is_aquatic else ('清炒%s' % ing_name)
        gain = 40.0 if is_aquatic else 36.0
    cc['recipes'].append({
        'ingredient_id': ing_id,
        'ingredient_name': ing_name,
        'dish_name': dish_name,
        'hunger_gain': gain,
    })
    return ing_name, dish_name, gain


def _cook_from_pantry_in_state(state, now):
    """消耗厨房 pantry 食材做家常菜（不扣零花钱、大幅回饱腹、支持活图鉴自定义食材自动建菜谱）。"""
    _ensure_courtyard_schema(state)
    pantry = state['pantry']
    avail = [k for k, v in pantry.items() if int(v or 0) > 0]
    if not avail:
        return None
    ing_id = avail[0]
    pantry[ing_id] = int(pantry[ing_id]) - 1
    if pantry[ing_id] <= 0:
        del pantry[ing_id]
    ing_name, dish_name, gain = _resolve_or_register_recipe(state, ing_id)
    st = state['status']
    st['current_location'] = 'kitchen'
    st['interacting_object_id'] = 'obj_08'
    st['pose'] = 'standing'
    st['hunger'] = round(_clamp(float(st.get('hunger', 70.0)) + gain), 1)
    st['mood'] = '满足'
    action = '在厨房用新鲜%s做了%s，吃得热乎乎的' % (ing_name, dish_name)
    st['current_action'] = action
    _add_somatic_trace(state, 'warm_stomach', '刚在厨房做好%s热乎吃下，胃里暖烘烘的' % dish_name[:12], now, duration_hours=2.5)
    relieve_somatic_traces(state, 'hot_meal', now)
    _append_timeline(state, action, now)
    return {'ingredient': ing_name, 'dish': dish_name, 'action': action}


def _pick_room_for_decor(rooms, preferred_room):
    """为摆件/家具挑选合法室内房间（严禁 outside，且严格校验 max_decorations 上限，#96）。"""
    if not isinstance(rooms, dict):
        return None
    cand_order = []
    pref = str(preferred_room or '').strip()
    if pref and pref != 'outside' and pref in rooms:
        cand_order.append(pref)
    for rk in ('living_room', 'bedroom', 'kitchen', 'bathroom', 'courtyard'):
        if rk in rooms and rk not in cand_order:
            cand_order.append(rk)
    for rk in cand_order:
        room = rooms.get(rk) or {}
        max_dec = int(_safe_float(room.get('max_decorations', 10), 10, lo=0))
        cur_dec = sum(1 for o in (room.get('objects') or []) if isinstance(o, dict) and o.get('type') == 'decoration')
        if cur_dec < max_dec:
            return rk
    return None


def _add_to_inventory_in_state(state, name, category='item', origin='', extra=None):
    """统一往 inventory 写入物品（food -> 厨房小冰箱；非 food/非 device -> 收纳小木箱）。"""
    inv = state.setdefault('inventory', [])
    nm = str(name or '物品').strip()[:24]
    cat = str(category or 'item').strip() or 'item'
    ex = extra if isinstance(extra, dict) else {}
    matched = next(
        (i for i in inv if isinstance(i, dict) and i.get('name') == nm and i.get('category') == cat),
        None,
    )
    if matched:
        matched['count'] = int(matched.get('count', 0)) + 1
        for k in ('flower_id', 'crop_id', 'fish_id', 'color'):
            if ex.get(k) and not matched.get(k):
                matched[k] = ex[k]
        return matched
    inv_ids = {i.get('id') for i in inv if isinstance(i, dict)}
    entry = {
        'id': _next_id('inv', inv_ids),
        'name': nm,
        'category': cat,
        'effect': dict(ex.get('effect') or ({'hunger': 25, 'mood': 8} if cat == 'food' else {})),
        'count': 1,
        'origin': str(origin or '').strip(),
    }
    for k in ('flower_id', 'crop_id', 'fish_id', 'color', 'fish_category'):
        if ex.get(k):
            entry[k] = ex[k]
    inv.append(entry)
    return entry


def _consume_inventory_one(state, item):
    item['count'] = int(item.get('count', 1)) - 1
    state['inventory'] = [it for it in state.get('inventory', []) if int(it.get('count', 0)) > 0]


def _can_place_mailbox_pkg(state, pkg):
    """拆包前预检安置空间：仅室内家具/摆件需校验房间空位防蒸发（#72）；满位花籽/菜种/鱼苗安全转存收纳小木箱。"""
    _ensure_courtyard_schema(state)
    kind = str(pkg.get('kind') or 'online_order')
    name = str(pkg.get('name') or '')
    idata = pkg.get('item_data') if isinstance(pkg.get('item_data'), dict) else {}
    raw_cat = str(idata.get('category') or ('food' if kind == 'delivery' else 'item')).strip()
    cat = 'food' if kind == 'delivery' else _infer_item_category(state, name, raw_cat)
    if cat in ('decoration', 'furniture'):
        pref = str(idata.get('target_room') or idata.get('room') or 'living_room')
        return _pick_room_for_decor(state.get('rooms') or {}, pref) is not None
    return True


def _pickup_mailbox_in_state(state, now):
    """单趟批量取件 + 双容器分流存放（上限 6 件）：
    - 外卖：首份立刻吃（超 40 分钟热一下），同趟多余外卖 & 零食/饮品存入厨房小冰箱（inventory food）；
    - 种子/花籽/鱼苗：庭院有空位直接种/放塘，满位安全转存收纳小木箱（inventory 保留准确 category 与活图鉴 ID，绝不蒸发也不卡死邮箱）；
    - 家具/摆件：摆入目标房间并全部上报 new_furnitures；全屋满位时留在邮箱防蒸发；
    - 杂物/礼物：存入收纳小木箱（inventory item）。
    """
    cy = _ensure_courtyard_schema(state)
    mb = cy['mailbox']
    if not mb:
        return None
    st = state['status']
    eligible = [i for i, m in enumerate(mb) if isinstance(m, dict) and _can_place_mailbox_pkg(state, m)]
    if not eligible:
        return None
    # 若饥饿优先把外卖排到最前处理，保证第一份立刻热着吃
    if _safe_float(st.get('hunger', 70.0), 70.0) < 65.0:
        eligible.sort(key=lambda idx: (0 if mb[idx].get('kind') == 'delivery' else 1, idx))
    batch = eligible[:6]

    placed_indices = []
    new_furnitures = []
    first_pkg = mb[batch[0]]
    prop_event = {'item_name': str(first_pkg.get('name') or '包裹'), 'category': 'item', 'pet_effect': 'gentle_bob'}
    highlight = ''

    eaten_delivery = False
    eaten_phrases = []
    fridge_names = []
    box_names = []
    planted_crops = []
    planted_flowers = []
    added_fishes = []
    placed_decors = []

    for idx in batch:
        pkg = mb[idx]
        kind = str(pkg.get('kind') or 'online_order')
        name = str(pkg.get('name') or '包裹').strip()[:24]
        idata = pkg.get('item_data') if isinstance(pkg.get('item_data'), dict) else {}
        raw_cat = str(idata.get('category') or ('food' if kind == 'delivery' else 'item')).strip()
        cat = 'food' if kind == 'delivery' else _infer_item_category(state, name, raw_cat)
        origin_lbl = '他送的' if kind == 'gift' else ('外卖' if kind == 'delivery' else '自己网购的')

        if kind == 'delivery':
            if not eaten_delivery:
                arr_dt = _parse_ts(pkg.get('arrived_at'))
                wait_min = ((now - arr_dt).total_seconds() / 60.0) if arr_dt else 0.0
                st['hunger'] = round(_clamp(_safe_float(st.get('hunger', 70.0), 70.0) + 28.0), 1)
                st['mood'] = '满足'
                eaten_phrases.append(
                    ('外卖%s稍微热了一下再吃' % name) if wait_min > 40.0 else ('外卖%s趁热吃了' % name)
                )
                f_som = _classify_food_somatic(name, is_hot_cooked=(wait_min > 40.0))
                if f_som:
                    _add_somatic_trace(state, f_som[0], f_som[1], now, duration_hours=f_som[2])
                    if f_som[0] == 'warm_stomach':
                        relieve_somatic_traces(state, 'hot_meal', now)
                relieve_somatic_traces(state, 'comfort_or_feed', now)
                prop_event = {'item_name': name, 'category': 'food', 'pet_effect': 'eat_bounce'}
                highlight = 'consume_item'
                eaten_delivery = True
            else:
                _add_to_inventory_in_state(state, name, category='food', origin='外卖')
                fridge_names.append(name)
            placed_indices.append(idx)
        elif cat in ('decoration', 'furniture'):
            pref_room = str(idata.get('target_room') or idata.get('room') or 'living_room')
            rooms = state.get('rooms') or {}
            target_room = _pick_room_for_decor(rooms, pref_room)
            if target_room is None:
                continue
            room = rooms[target_room]
            all_ids = {o.get('id') for r in rooms.values() for o in (r.get('objects') or [])}
            new_oid = _next_id('obj', all_ids)
            room.setdefault('objects', []).append({
                'id': new_oid,
                'name': name,
                'type': 'decoration',
                'trigger_mode': _infer_trigger_mode(name, cat),
                'origin': origin_lbl,
                'visual_meta': {'sprite_key': '', 'slot': ''},
            })
            _resolve_or_register_item(state, 'decorations', name, hints={'target_room': target_room})
            rlabel = room.get('name') or target_room
            placed_decors.append('%s（摆进%s）' % (name, rlabel))
            new_furnitures.append({
                'name': name,
                'category': cat,
                'source': 'gift' if kind == 'gift' else 'self_bought',
                'target_room': target_room,
                'predraw_only': False,
            })
            if not highlight:
                highlight = 'purchase_item'
            placed_indices.append(idx)
        elif cat == 'seed_crop':
            spec = _resolve_or_register_item(state, 'crops', idata.get('crop_id') or name, hints=idata)
            pidx = _plant_crop_in_state(state, spec, now, charge_wallet=False)
            if pidx is not None:
                planted_crops.append(spec['name'])
            else:
                _add_to_inventory_in_state(
                    state, spec['name'] + '种子', category='seed_crop', origin=origin_lbl,
                    extra={'crop_id': spec['crop_id'], 'color': spec.get('color')},
                )
                box_names.append(spec['name'] + '种子')
            placed_indices.append(idx)
        elif cat == 'seed_flower':
            spec = _resolve_or_register_item(state, 'flowers', idata.get('flower_id') or name, hints=idata)
            fidx = _plant_flower_in_state(state, spec, now, charge_wallet=False)
            if fidx is not None:
                planted_flowers.append(spec['name'])
            else:
                _add_to_inventory_in_state(
                    state, spec['name'] + '花籽', category='seed_flower', origin=origin_lbl,
                    extra={'flower_id': spec['flower_id'], 'color': spec.get('color')},
                )
                box_names.append(spec['name'] + '花籽')
            placed_indices.append(idx)
        elif cat == 'fish_fry':
            spec = _resolve_or_register_item(state, 'fish', idata.get('fish_id') or name, hints=idata)
            added_f = _add_fish_in_state(state, spec, now, charge_wallet=False)
            if added_f is not None:
                added_fishes.append(spec['name'])
            else:
                _add_to_inventory_in_state(
                    state, spec['name'] + '鱼苗', category='fish_fry', origin=origin_lbl,
                    extra={'fish_id': spec['fish_id'], 'color': spec.get('color'), 'fish_category': spec.get('category')},
                )
                box_names.append(spec['name'] + '鱼苗')
            placed_indices.append(idx)
        elif cat == 'food':
            _add_to_inventory_in_state(state, name, category='food', origin=origin_lbl)
            fridge_names.append(name)
            if not highlight:
                highlight = 'purchase_item'
            placed_indices.append(idx)
        else:
            _add_to_inventory_in_state(state, name, category='item', origin=origin_lbl)
            box_names.append(name)
            if not highlight:
                highlight = 'purchase_item'
            placed_indices.append(idx)

    if not placed_indices:
        return None
    for rm_i in sorted(set(placed_indices), reverse=True):
        mb.pop(rm_i)

    segs = []
    if eaten_phrases:
        segs.append('把%s' % '、'.join(eaten_phrases))
    if fridge_names:
        segs.append('把%s收进了厨房小冰箱' % '、'.join(dict.fromkeys(fridge_names)))
    if planted_flowers:
        segs.append('把%s花籽种进了门口花坛' % '、'.join(dict.fromkeys(planted_flowers)))
    if planted_crops:
        segs.append('把%s种子播进了庭院菜地' % '、'.join(dict.fromkeys(planted_crops)))
    if added_fishes:
        segs.append('把%s苗放进了小水塘' % '、'.join(dict.fromkeys(added_fishes)))
    if placed_decors:
        segs.append('拆开%s' % '、'.join(placed_decors))
    if box_names:
        segs.append('把%s收进了收纳小木箱' % '、'.join(dict.fromkeys(box_names)))
    act = '去门口小邮箱取回包裹，' + '，'.join(segs) if segs else '去门口小邮箱取回了包裹'
    if not eaten_delivery:
        st['mood'] = '开心'
    st['current_location'] = 'courtyard'
    st['interacting_object_id'] = 'obj_14'
    st['pose'] = 'standing'
    st['current_action'] = act
    _append_timeline(state, act, now)
    return {
        'pkg': first_pkg,
        'action': act,
        'prop_event': prop_event,
        'highlight': highlight,
        'new_furniture': new_furnitures[0] if new_furnitures else None,
        'new_furnitures': new_furnitures,
        'picked_count': len(placed_indices),
    }

_MODE_ACTIONS = {
    'daydream_or_associate': [
        ('窝在{obj}上发会儿呆', 'lying'),
        ('靠在{obj}旁闭目养神', 'sitting'),
        ('缩在{obj}边上听歌放空', 'sitting'),
    ],
    'web_surfing': [
        ('坐在{obj}前随便刷刷网页', 'sitting'),
        ('在{obj}前翻看感兴趣的小帖子', 'sitting'),
    ],
    'item_memory': [
        ('顺手摆弄了一下{obj}', 'standing'),
        ('看着{obj}发了一小会儿呆', 'sitting'),
    ],
    'hobby_gardening': [
        ('去给{obj}浇了点水、看看长势', 'standing'),
        ('蹲在{obj}旁边修剪了一下小叶子', 'standing'),
    ],
    'hobby_gaming': [
        ('窝在沙发上拿{obj}打了一局小游戏', 'sitting'),
        ('捧着{obj}漫不经心地玩了两关', 'sitting'),
    ],
    'hobby_tea': [
        ('在{obj}给自己泡了杯热茶', 'standing'),
        ('守在{obj}旁等水烧开', 'standing'),
    ],
    'eat_snack': [
        ('拉开{obj}翻看有没有想吃的小点心', 'standing'),
    ],
    'storage_box': [
        ('打开{obj}翻了翻里面收着的小物件', 'standing'),
    ],
    'hygiene_wash': [
        ('在卫生间{obj}前用温水洗了把脸', 'busy_clean'),
        ('对着卫生间{obj}的镜子顺手理了理头发', 'standing'),
    ],
    'hygiene_bath': [
        ('在卫生间{obj}里放了热水慢慢泡澡放松', 'busy_clean'),
        ('去卫生间冲了个热水澡，整个人清爽了不少', 'busy_clean'),
    ],
    'outdoor_shop': [
        ('出门去{obj}随便逛了逛', 'walking'),
        ('去{obj}溜达了一圈看新鲜小物件', 'walking'),
    ],
    'outdoor_fishing': [
        ('拎着小板凳去{obj}吹风钓鱼', 'sitting'),
        ('在{obj}静静看着水面发呆', 'sitting'),
    ],
    'outdoor_walk': [
        ('去{obj}慢悠悠散了会儿步', 'walking'),
        ('在{obj}的长椅上坐着吹了会儿风', 'sitting'),
    ],
}


def is_enabled(conf):
    try:
        return bool((conf or {}).get('space', {}).get('enabled', True))
    except Exception:
        return True


def inject_in_chat(conf):
    if not is_enabled(conf):
        return False
    try:
        return bool((conf or {}).get('space', {}).get('inject_in_chat', True))
    except Exception:
        return True


def drive_solitary(conf):
    if not is_enabled(conf):
        return False
    try:
        return bool((conf or {}).get('space', {}).get('drive_solitary', True))
    except Exception:
        return True


def somatic_enabled(conf):
    if not is_enabled(conf):
        return False
    try:
        return bool((conf or {}).get('space', {}).get('somatic_on', True))
    except Exception:
        return True


def _state_path(data_dir):
    return os.path.join(data_dir or 'data', 'world_state.json')


def _clamp(v, lo=0.0, hi=100.0):
    return _safe_float(v, default=lo, lo=lo, hi=hi)


def _parse_ts(ts_str):
    if not ts_str:
        return None
    s = str(ts_str).strip()[:19].replace('T', ' ')
    try:
        return datetime.strptime(s, _TS_FMT)
    except ValueError:
        return None


def _fmt_ts(dt):
    return dt.strftime(_TS_FMT)


def _atomic_write(path, data):
    io_util.atomic_write_json(path, data)


def _make_initial_state(now=None):
    now = now or datetime.now()
    ts = _fmt_ts(now)
    st = copy.deepcopy(_DEFAULT_STATE)
    st['meta']['last_updated'] = ts
    st['meta']['last_decay_ts'] = ts
    st['meta']['last_activity_ts'] = ts
    return st


_MISSING_SENTINEL = object()


def _load_unlocked(data_dir, now=None, advance_growth=True):
    now = now or datetime.now()
    path = _state_path(data_dir)
    logger = io_util.get_storage_logger(data_dir, 'kawakaze.space')
    data = io_util.load_json_safe(
        path,
        lambda: _MISSING_SENTINEL,
        expected_type=dict,
        logger=logger,
    )
    if data is _MISSING_SENTINEL:
        data = _make_initial_state(now)
        _ensure_courtyard_schema(data)
        _atomic_write(path, data)
        return data
    if not (isinstance(data.get('status'), dict) and isinstance(data.get('rooms'), dict)):
        bak = io_util._backup_corrupt_file(path)
        msg = f'world_state.json 缺少有效的 status/rooms 字典: {path}（损坏备份: {bak or "无"}）'
        logger.error(msg)
        raise io_util.JsonStorageError(msg, path=path, corrupt_backup=bak)
    data.setdefault('meta', {})
    data.setdefault('inventory', [])
    data.setdefault('daily_timeline', [])
    data.setdefault('pending_thoughts', [])
    # 兼容旧存档：补齐通信设备标记与新增卫生间/小庭院房间
    rooms_d = data.setdefault('rooms', {})
    if 'bathroom' not in rooms_d:
        rooms_d['bathroom'] = copy.deepcopy(_DEFAULT_STATE['rooms']['bathroom'])
    if 'courtyard' not in rooms_d:
        rooms_d['courtyard'] = copy.deepcopy(_DEFAULT_STATE['rooms']['courtyard'])
    for obj in (rooms_d.get('bedroom', {}).get('objects') or []):
        if obj.get('id') == 'obj_02':
            obj.setdefault('can_message', True)
    for it in data['inventory']:
        if it.get('id') == 'inv_01' or it.get('category') == 'device':
            it.setdefault('can_message', True)
    _ensure_courtyard_schema(data)
    if advance_growth:
        _advance_courtyard_growth(data, now)
    return data


def load_state(data_dir, now=None):
    """线程安全读取空间状态；不存在或损坏时自动初始化并落盘。"""
    with _LOCK:
        return _load_unlocked(data_dir, now=now)


def save_state(data_dir, state):
    path = _state_path(data_dir)
    with _LOCK:
        _atomic_write(path, state)


def _find_object(state, obj_id):
    if not obj_id:
        return None, None
    for rk, room in (state.get('rooms') or {}).items():
        for obj in (room.get('objects') or []):
            if obj.get('id') == obj_id:
                return rk, obj
    for item in (state.get('inventory') or []):
        if item.get('id') == obj_id:
            return state['status'].get('current_location', 'bedroom'), item
    return None, None


def _clamp_vitals(st):
    """统一收口所有生理与经济数值边界（过滤 NaN/Inf/非法值，#96）。"""
    st['energy'] = round(_safe_float(st.get('energy', 80), 80.0, 0.0, 100.0), 1)
    st['hunger'] = round(_safe_float(st.get('hunger', 70), 70.0, 0.0, 100.0), 1)
    st['cleanliness'] = round(_safe_float(st.get('cleanliness', 85), 85.0, 0.0, 100.0), 1)
    st['wallet_balance'] = round(_safe_float(st.get('wallet_balance', 0.0), 0.0, 0.0, 1e8), 2)


def _append_timeline(state, text, now):
    if not text:
        return
    txt = str(text).strip()[:120]
    if not txt:
        return
    tl = state.setdefault('daily_timeline', [])
    today = now.strftime('%Y-%m-%d')
    tl[:] = [e for e in tl if str(e.get('date', '')) == today][-29:]
    if tl and tl[-1].get('date') == today and tl[-1].get('text') == txt:
        return
    tl.append({
        'date': today,
        'ts': now.strftime('%H:%M'),
        'text': txt,
    })


def _roll_next_step_minutes(conf):
    sec = (conf or {}).get('space', {})
    try:
        lo = max(5, int(sec.get('step_min_minutes', 25)))
        hi = max(lo, int(sec.get('step_max_minutes', 45)))
    except (TypeError, ValueError):
        lo, hi = 25, 45
    return random.randint(lo, hi)


def _can_go_outside(state, now):
    if not (8 <= now.hour < 21):
        return False
    st = state['status']
    return float(st.get('energy', 80)) >= 40 and float(st.get('hunger', 70)) >= 30


def _consume_food(state, item, now, from_fridge=False):
    eff = item.get('effect') or {}
    st = state['status']
    st['hunger'] = round(_clamp(float(st.get('hunger', 70)) + float(eff.get('hunger', 20))), 1)
    st['energy'] = round(_clamp(float(st.get('energy', 80)) + float(eff.get('energy', 0))), 1)
    if eff.get('mood', 0) > 0:
        st['mood'] = '满足'
    item['count'] = int(item.get('count', 1)) - 1
    state['inventory'] = [it for it in state.get('inventory', []) if int(it.get('count', 0)) > 0]
    fname = item.get('name', '点心')
    if from_fridge:
        is_drink = any(k in fname for k in ('茶', '奶', '咖啡', '水', '汁', '饮'))
        action = ('拉开厨房小冰箱拿了瓶%s喝' % fname) if is_drink else ('拉开厨房小冰箱拿了个%s吃' % fname)
    else:
        action = '吃掉了%s' % fname
    st['current_action'] = action
    f_som = _classify_food_somatic(fname)
    if f_som:
        _add_somatic_trace(state, f_som[0], f_som[1], now, duration_hours=f_som[2])
        if f_som[0] == 'warm_stomach':
            relieve_somatic_traces(state, 'hot_meal', now)
    relieve_somatic_traces(state, 'comfort_or_feed', now)
    _append_timeline(state, action, now)
    return action


def _offline_night_sleep_split(last_dt, now):
    """计算离线区间 (last_dt, now) 与最近夜间睡眠窗口 [00:00, 08:00] 的切分。

    仅在离线 >= 2 小时且跨越最近一个夜间睡眠窗口时生效，避免晚上未挂机
    （或睡前看手机/聊天切回 sitting）导致次日开机按通宵扣空精力。
    返回 (sleep_hours, pre_awake_hours, post_awake_hours, woke_up_morning)。
    """
    if (now - last_dt).total_seconds() < 7200.0:
        return 0.0, 0.0, 0.0, False
    win_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    win_end = win_start + timedelta(hours=8)
    if last_dt >= win_end:
        return 0.0, 0.0, 0.0, False
    ov_start = max(last_dt, win_start)
    ov_end = min(now, win_end)
    if ov_end <= ov_start:
        return 0.0, 0.0, 0.0, False
    sleep_h = (ov_end - ov_start).total_seconds() / 3600.0
    pre_awake_h = min(max(0.0, (ov_start - last_dt).total_seconds() / 3600.0), 6.0)
    post_awake_h = min(max(0.0, (now - ov_end).total_seconds() / 3600.0), 12.0)
    return sleep_h, pre_awake_h, post_awake_h, (now >= win_end)


def tick_decay(data_dir, conf=None, now=None):
    """按流逝时间自然衰减基础需求（上限补算 12 小时，防离线归零；跨夜离线自动补眠）。"""
    if not is_enabled(conf):
        return None
    now = now or datetime.now()
    with _LOCK:
        # advance_growth=False 消除与 _load_unlocked 的双调死代码，确保成长进度可靠落盘（#95）
        state = _load_unlocked(data_dir, now=now, advance_growth=False)
        meta = state['meta']
        st = state['status']
        parsed_last_dt = _parse_ts(meta.get('last_decay_ts'))
        ts_initialized = False
        if parsed_last_dt is None:
            last_dt = now
            meta['last_decay_ts'] = _fmt_ts(now)
            meta['last_updated'] = _fmt_ts(now)
            ts_initialized = True
        else:
            last_dt = parsed_last_dt
        elapsed_min = max(0.0, (now - last_dt).total_seconds() / 60.0)
        cy_grown = _advance_courtyard_growth(state, now)
        if elapsed_min < 1.0:
            today = now.strftime('%Y-%m-%d')
            tl = state.get('daily_timeline') or []
            tl_dirty = bool(tl and any(e.get('date') != today for e in tl))
            if ts_initialized or cy_grown or tl_dirty:
                if tl_dirty:
                    state['daily_timeline'] = [e for e in tl if e.get('date') == today]
                _atomic_write(_state_path(data_dir), state)
            return state

        today = now.strftime('%Y-%m-%d')
        sleep_h, pre_awake_h, post_awake_h, woke_up = _offline_night_sleep_split(last_dt, now)
        if sleep_h > 0.0:
            energy = _safe_float(st.get('energy', 80), 80.0)
            hunger = _safe_float(st.get('hunger', 70), 70.0)
            clean = _safe_float(st.get('cleanliness', 85), 85.0)
            # 1) 入睡前清醒段
            if pre_awake_h > 0.0:
                energy = _clamp(energy - 3.2 * pre_awake_h)
                hunger = _clamp(hunger - 4.0 * pre_awake_h)
                clean = _clamp(clean - 1.5 * pre_awake_h)
            # 2) 跨夜离线默认补眠段（无论关机前是否躺床）
            energy = _clamp(energy + 14.0 * sleep_h)
            hunger = _clamp(hunger - 1.5 * sleep_h)
            clean = _clamp(clean - 0.8 * sleep_h)
            # 3) 醒后清醒段
            if post_awake_h > 0.0:
                energy = _clamp(energy - 3.2 * post_awake_h)
                hunger = _clamp(hunger - 4.0 * post_awake_h)
                clean = _clamp(clean - 1.5 * post_awake_h)
            st['energy'] = round(energy, 1)
            st['hunger'] = round(hunger, 1)
            st['cleanliness'] = round(clean, 1)
            if woke_up:
                if st.get('sleep_mode') == 'night':
                    st['sleep_mode'] = ''
                if st.get('pose') == 'lying':
                    st['pose'] = 'sitting'
                if 6 <= now.hour < 12 and not meta.get('morning_wash_pending'):
                    meta['morning_wash_pending'] = today
        else:
            capped_hours = min(elapsed_min, 720.0) / 60.0
            loc = st.get('current_location')
            obj_id = st.get('interacting_object_id')
            in_bed = (loc == 'bedroom' and obj_id == 'obj_01' and st.get('pose') == 'lying')
            if in_bed:
                st['energy'] = round(_clamp(_safe_float(st.get('energy', 80), 80.0) + 20.0 * capped_hours), 1)
            else:
                st['energy'] = round(_clamp(_safe_float(st.get('energy', 80), 80.0) - 3.2 * capped_hours), 1)
            st['hunger'] = round(_clamp(_safe_float(st.get('hunger', 70), 70.0) - 4.0 * capped_hours), 1)
            st['cleanliness'] = round(_clamp(_safe_float(st.get('cleanliness', 85), 85.0) - 1.5 * capped_hours), 1)
        _clamp_vitals(st)

        state['daily_timeline'] = [
            e for e in (state.get('daily_timeline') or []) if e.get('date') == today
        ]
        if sleep_h >= 2.0 and woke_up:
            _add_somatic_trace(state, 'just_woke', '刚睡醒没多久，眼皮还带着一点懒洋洋的余倦', now, duration_hours=1.2)
            _append_timeline(state, '昨晚睡了一觉，醒来精神好多了', now)
        meta['last_decay_ts'] = _fmt_ts(now)
        meta['last_updated'] = _fmt_ts(now)
        _atomic_write(_state_path(data_dir), state)
        return state


_SNACK_CATALOG = (
    ('豆沙包', 18.0, {'hunger': 28, 'mood': 8}),
    ('抹茶大福', 22.0, {'hunger': 25, 'mood': 10}),
    ('热乌龙茶', 15.0, {'energy': 10, 'hunger': 18, 'mood': 6}),
    ('三角饭团', 20.0, {'hunger': 30, 'mood': 6}),
)

_EARN_ACTIVITIES = (
    ('bedroom', 'obj_02', 'sitting', '在电脑桌前接了个小私活，整理完资料赚了%d块', (60, 120), '电脑桌'),
    ('bedroom', 'obj_02', 'sitting', '在电脑桌前顺手画了两张小约稿，进账%d块', (50, 110), '电脑桌'),
    ('outside', 'out_02', 'sitting', '把河边钓到的新鲜鱼顺手转给了熟人摊位，赚了%d块', (35, 80), '河边钓鱼点'),
    ('outside', 'out_03', 'walking', '去商业街杂货铺把闲置小物寄卖掉，赚了%d块', (40, 85), '商业街杂货铺'),
)

_PHONE_SURF_ACTIONS = (
    ('窝着刷了会儿手机', 'sitting'),
    ('低头拿手机随便翻了翻', 'sitting'),
)


def _needs_web_surf(state, now, cooldown_min=60):
    last_surf = _parse_ts((state.get('meta') or {}).get('last_surf_ts'))
    if last_surf is None:
        return True
    return (now - last_surf).total_seconds() >= max(10, cooldown_min) * 60


_COMMON_FOOD_PREFS = (
    '牛肉汤', '淮南牛肉汤', '奶茶', '烤串', '炸鸡', '煎饼', '包子', '关东煮',
    '寿司', '蛋糕', '布丁', '绿豆糕', '米线', '拉面', '小笼包', '烧麦',
    '芋泥', '豆浆', '咖啡', '果茶', '冰淇淋', '曲奇', '薯片', '坚果',
    '草莓大福', '抹茶拿铁', '三明治', '饭团', '乌龙茶', '烤红薯', '糖炒栗子',
    '蛋挞', '麻薯', '酸奶', '凉皮', '螺蛳粉', '馄饨', '饺子',
)


def _pick_snack_with_prefs(affordable, wallet, food_prefs):
    """结合外部传入的饮食偏好词列表挑选合理价位零食，保持 space.py 零数据库耦合。"""
    if not affordable:
        return None
    prefs = [str(p or '').strip() for p in (food_prefs or []) if str(p or '').strip()]
    if prefs:
        # 1) 优先匹配默认零食目录中的偏好项
        matched_cat = [
            s for s in affordable
            if any((s[0] in p or p in s[0]) for p in prefs)
        ]
        if matched_cat:
            return random.choice(matched_cat)
        # 2) 次优从偏好文本里提取常见食物名（长词优先，避免“牛肉汤”抢先截断“淮南牛肉汤”），按合理价位购买
        if wallet >= 22.0:
            for p in prefs:
                for kw in sorted(_COMMON_FOOD_PREFS, key=len, reverse=True):
                    if kw in p:
                        return (kw, 22.0, {'hunger': 28, 'mood': 10})
                if 2 <= len(p) <= 10 and not any(c in p for c in '，。！？：； '):
                    return (p, 22.0, {'hunger': 28, 'mood': 10})
    return random.choice(affordable)


_TAKEOUT_MEAL_CATALOG = (
    ('淮南牛肉汤', 26.0, {'hunger': 45, 'mood': 12}),
    ('日式拉面', 34.0, {'hunger': 48, 'mood': 12}),
    ('番茄牛腩饭', 32.0, {'hunger': 50, 'mood': 12}),
    ('鲜虾馄饨', 24.0, {'hunger': 42, 'mood': 10}),
    ('烤肉拌饭', 28.0, {'hunger': 48, 'mood': 12}),
    ('菌菇鸡汤面', 26.0, {'hunger': 44, 'mood': 10}),
    ('鳗鱼盖饭', 38.0, {'hunger': 52, 'mood': 14}),
)


def _pick_takeout_meal_with_prefs(wallet, food_prefs):
    """结合近期饮食偏好与正餐外卖目录挑选合适正餐（22~38 元）。"""
    affordable = [m for m in _TAKEOUT_MEAL_CATALOG if wallet >= m[1]]
    if not affordable:
        return None
    prefs = [str(p or '').strip() for p in (food_prefs or []) if str(p or '').strip()]
    if prefs:
        matched_cat = [
            m for m in affordable
            if any((m[0] in p or p in m[0]) for p in prefs)
        ]
        if matched_cat:
            return random.choice(matched_cat)
        for p in prefs:
            for kw in sorted(_COMMON_FOOD_PREFS, key=len, reverse=True):
                if kw in p and wallet >= 26.0:
                    return (kw, 26.0, {'hunger': 46, 'mood': 12})
            if 2 <= len(p) <= 10 and not any(c in p for c in '，。！？：； ') and wallet >= 26.0:
                return (p, 26.0, {'hunger': 46, 'mood': 12})
    return random.choice(affordable)


_ACTIVITY_DURATIONS = {
    'outing': (35, 60),
    'cook_eat': (20, 30),
    'bath': (25, 25),
    'wash': (15, 15),
    'courtyard': (10, 15),
    'focus_leisure': (20, 35),
    'light_idle': (10, 15),
}


def _start_activity_window(state, kind, now, minutes=None):
    """统一写入当前活动类型与耗时锁 activity_until（非睡眠硬上限 <= 90 分钟防死锁）。"""
    st = state.get('status')
    if not isinstance(st, dict):
        return ''
    k = str(kind or '').strip() or 'light_idle'
    if k == 'sleep':
        st['activity_kind'] = 'sleep'
        st['activity_until'] = ''
        return ''
    if minutes is None:
        lo, hi = _ACTIVITY_DURATIONS.get(k, (10, 15))
        mins = random.randint(lo, hi) if hi > lo else lo
    else:
        try:
            mins = int(minutes)
        except (TypeError, ValueError):
            mins = 15
    mins = max(1, min(90, mins))
    until_ts = _fmt_ts(now + timedelta(minutes=mins))
    st['activity_kind'] = k
    st['activity_until'] = until_ts
    return until_ts


def _can_interrupt_current_activity(state, task_kind, now, is_mailbox_delivery=False):
    """统一防打断闸门：静默邮箱投递永远放行；其余约定/步进在 activity_until、playing_game 或夜间睡眠内一律顺延。"""
    if is_mailbox_delivery:
        return True
    st = (state or {}).get('status') or {}
    if st.get('sleep_mode') == 'night':
        return False
    if st.get('activity_kind') == 'playing_game':
        return False
    until_dt = _parse_ts(st.get('activity_until'))
    if until_dt is not None and now < until_dt:
        return False
    return True


def _leave_activity_cleanly(state, prev_loc, new_location, space_event=None, new_pose='',
                            data_dir=None, conf=None, now=None):
    """统一离场收尾钩子：
    1) 凡是从 outside 切回室内，清掉户外热点站位并把未落库的 active_outing 塞进 finish_outing；
    2) 外出归来切回室内时，结合当地气候记录微风微凉（outdoor_chill）或晴暖（sun_warm）；
    3) 凡是从睡眠状态切往非床/非躺卧状态，统一清理 sleep_mode，杜绝脏状态残留。"""
    st = state.get('status')
    if not isinstance(st, dict):
        return
    if prev_loc == 'outside' and new_location != 'outside':
        st['active_outdoor_hotspot_id'] = ''
        ao = state.get('active_outing')
        if isinstance(ao, dict) and not ao.get('recorded') and isinstance(space_event, dict):
            space_event['finish_outing'] = dict(ao)
        if data_dir and now is not None and somatic_enabled(conf):
            cli = _weather_climate_cue(data_dir, conf, now)
            if cli['is_chill']:
                _add_somatic_trace(state, 'outdoor_chill', '刚从外头吹了风回来，手背和耳朵还有点凉丝丝的', now, duration_hours=1.5)
            elif cli['is_warm_sun']:
                _add_somatic_trace(state, 'sun_warm', '刚在外面晒了会儿太阳吹着微风，身上暖洋洋的', now, duration_hours=1.5)
    if st.get('sleep_mode') and (new_location != 'bedroom' or (new_pose and new_pose != 'lying')):
        st['sleep_mode'] = ''


_DECOR_CATALOG = (
    ('小鱼缸', 120.0, 'living_room'),
    ('粗陶茶具', 85.0, 'kitchen'),
    ('便携钓具架', 110.0, 'bedroom'),
    ('蓝鲸抱枕', 65.0, 'living_room'),
    ('窗台多肉盆栽', 45.0, 'living_room'),
    ('复古小留声机', 140.0, 'bedroom'),
    ('手绘日历', 38.0, 'bedroom'),
)


def step_activity(data_dir, conf=None, now=None, force=False, food_prefs=None,
                  force_buy_decor=False, force_pickup_mailbox=False, force_courtyard_action='',
                  force_outdoor_interaction=False):
    """方案 B 普通切换（0 Token）：按 25~45 分钟节奏在空间里自主活动。
    food_prefs 为可选的饮食偏好词列表（由外部轻查记忆传入，保持本模块零 sqlite3 耦合）。
    返回 state（附带 _prop_event 与 _space_event）或 None。"""
    if not is_enabled(conf):
        return None
    now = now or datetime.now()
    with _LOCK:
        state = _load_unlocked(data_dir, now=now, advance_growth=False)
        meta = state['meta']
        st = state['status']
        cy = _ensure_courtyard_schema(state)
        cy_grown = _advance_courtyard_growth(state, now)

        hold_min = int((conf or {}).get('space', {}).get('chat_hold_minutes', 15))
        last_chat = _parse_ts(meta.get('last_chat_ts'))
        if not force and last_chat and (now - last_chat).total_seconds() < hold_min * 60:
            if cy_grown:
                _atomic_write(_state_path(data_dir), state)
            return None

        parsed_act = _parse_ts(meta.get('last_activity_ts'))
        act_ts_init = False
        if parsed_act is None:
            last_act = now
            meta['last_activity_ts'] = _fmt_ts(now)
            meta['last_updated'] = _fmt_ts(now)
            act_ts_init = True
        else:
            last_act = parsed_act
        wait_min = int(meta.get('next_step_minutes') or 30)
        until_dt = _parse_ts(st.get('activity_until'))
        if not force and (st.get('activity_kind') == 'playing_game'
                          or (now - last_act).total_seconds() < wait_min * 60
                          or (until_dt is not None and now < until_dt)):
            if act_ts_init or cy_grown:
                _atomic_write(_state_path(data_dir), state)
            return None

        prev_loc = st.get('current_location', 'bedroom')
        prop_event = None
        space_event = {
            'can_message': False,
            'highlight': '',
            'object_name': '',
            'action': '',
            'trigger_wander': False,
            'trigger_surf': False,
            'trigger_outing': False,
            'outing_id': '',
            'finish_outing': None,
        }
        st['prev_action'] = ''
        energy = float(st.get('energy', 80))
        hunger = float(st.get('hunger', 70))
        clean = float(st.get('cleanliness', 85))
        wallet = float(st.get('wallet_balance', 0.0))
        sleep_mode = str(st.get('sleep_mode') or '')
        is_night_hours = (now.hour >= 23 or now.hour < 8)
        foods = [it for it in state.get('inventory', [])
                 if it.get('category') == 'food' and int(it.get('count', 0)) > 0]
        pantry_avail = [k for k, v in (state.get('pantry') or {}).items() if int(v or 0) > 0]
        mailbox = cy.get('mailbox') or []
        mb_has_delivery = any(m.get('kind') == 'delivery' for m in mailbox)
        mb_prob = (0.85 if hunger < 65.0 else 0.65) if mb_has_delivery else 0.55
        can_pickup_mb = bool(mailbox) and (prev_loc != 'outside') and (not (1 <= now.hour < 6) or mb_has_delivery)
        is_mealtime = (11 <= now.hour < 14) or (17 <= now.hour < 20)
        needs_meal = (is_mealtime and hunger < 58.0) or (hunger < 42.0)
        has_pending_takeout = any(
            isinstance(t, dict) and t.get('kind') == 'meal'
            and (t.get('prepaid') or ((t.get('item') or {}).get('prepaid')))
            for t in (state.get('pending_tasks') or [])
        )

        # 0) 夜间睡眠锚点保护：严禁因精力达标提前唤醒
        if sleep_mode == 'night' and is_night_hours:
            st['current_location'] = 'bedroom'
            st['interacting_object_id'] = 'obj_01'
            st['pose'] = 'lying'
            st['current_action'] = '夜深了，窝在被窝里安稳睡觉'
            _start_activity_window(state, 'sleep', now)
            _append_timeline(state, st['current_action'], now)
            space_event.update({'object_name': '单人床', 'action': st['current_action']})
        # 0.5) 白天小憩滞回：精力未恢复至 45 继续歇着，不提前起床
        elif sleep_mode == 'nap' and energy < 45.0:
            st['current_location'] = 'bedroom'
            st['interacting_object_id'] = 'obj_01'
            st['pose'] = 'lying'
            st['current_action'] = '有点困了，躺在床上闭眼歇会儿'
            _start_activity_window(state, 'sleep', now)
            _append_timeline(state, st['current_action'], now)
            prop_event = {'item_name': '单人床', 'category': 'furniture', 'pet_effect': 'gentle_bob'}
            space_event.update({
                'object_name': '单人床',
                'action': st['current_action'],
                'trigger_wander': True,
            })
        else:
            if sleep_mode:
                st['sleep_mode'] = ''
            handled = False
            # 1) 清洁度闭环：低于 45 自动去卫生间洗漱/泡澡恢复至 90
            if clean < 45.0:
                is_bath = (now.hour >= 19 or clean < 30.0)
                st['current_location'] = 'bathroom'
                st['interacting_object_id'] = 'obj_10' if is_bath else 'obj_09'
                st['pose'] = 'busy_clean'
                st['cleanliness'] = 90.0
                st['current_action'] = (
                    '去卫生间冲了个热水澡、顺便洗漱清爽了一下'
                    if is_bath else '去卫生间洗漱整理了一下，整个人清爽多了'
                )
                if meta.get('morning_wash_pending') == now.strftime('%Y-%m-%d'):
                    meta['morning_wash_pending'] = ''
                if is_bath:
                    _add_somatic_trace(state, 'bath_warm', '刚洗完热水澡，皮肤还带着点温热和水汽', now, duration_hours=3.0)
                    relieve_somatic_traces(state, 'warm_bath', now)
                else:
                    _add_somatic_trace(state, 'wash_fresh', '刚用温水洗漱完，整个人神清气爽', now, duration_hours=1.5)
                    relieve_somatic_traces(state, 'wash_fresh', now)
                _start_activity_window(state, 'bath' if is_bath else 'wash', now)
                _append_timeline(state, st['current_action'], now)
                item_nm = '浴缸' if is_bath else '洗漱台'
                prop_event = {'item_name': item_nm, 'category': 'furniture', 'pet_effect': 'gentle_bob'}
                space_event.update({'object_name': item_nm, 'action': st['current_action']})
                handled = True
            # 1.2) 早安洗漱动线：睡醒发完早安后，下一次活动优先去卫生间刷牙洗脸
            elif (meta.get('morning_wash_pending') == now.strftime('%Y-%m-%d')
                  and 6 <= now.hour < 12):
                meta['morning_wash_pending'] = ''
                st['current_location'] = 'bathroom'
                st['interacting_object_id'] = 'obj_09'
                st['pose'] = 'busy_clean'
                st['cleanliness'] = max(clean, 92.0)
                st['current_action'] = '早起去卫生间刷牙洗脸，整个人彻底清醒过来'
                _add_somatic_trace(state, 'wash_fresh', '早起用凉水洗了把脸，眼皮清爽利落了不少', now, duration_hours=1.5)
                relieve_somatic_traces(state, 'wash_fresh', now)
                _start_activity_window(state, 'wash', now)
                _append_timeline(state, st['current_action'], now)
                prop_event = {'item_name': '洗漱台', 'category': 'furniture', 'pet_effect': 'gentle_bob'}
                space_event.update({'object_name': '洗漱台', 'action': st['current_action']})
                handled = True
            # 1.5) 庭院小邮箱自主取件（饥饿且邮箱已有外卖时 100% 前置防重取回开吃；其余按概率取件）
            elif can_pickup_mb and (force_pickup_mailbox or (needs_meal and mb_has_delivery) or random.random() < mb_prob):
                pk = _pickup_mailbox_in_state(state, now)
                if pk:
                    _start_activity_window(
                        state,
                        'cook_eat' if pk.get('highlight') == 'consume_item' else 'courtyard',
                        now,
                    )
                    prop_event = pk['prop_event']
                    space_event.update({
                        'highlight': pk['highlight'],
                        'object_name': pk['pkg'].get('name') or '庭院小邮箱',
                        'action': pk['action'],
                    })
                    if pk.get('new_furniture'):
                        space_event['new_furniture'] = pk['new_furniture']
                    if pk.get('new_furnitures'):
                        space_event['new_furnitures'] = pk['new_furnitures']
                    handled = True
            # 2) 4 级进食优先级阶梯：1.厨房现做 -> 2.自主点正餐外卖 -> 3.厨房小冰箱存货 -> 4.严锁救急保底
            elif needs_meal:
                if pantry_avail:
                    # 第 1 顺位：厨房现做家常菜（100% 优先）
                    cooked = _cook_from_pantry_in_state(state, now)
                    _start_activity_window(state, 'cook_eat', now)
                    prop_event = {
                        'item_name': cooked['dish'],
                        'category': 'food',
                        'pet_effect': 'eat_bounce',
                    }
                    space_event.update({
                        'can_message': False,
                        'highlight': 'consume_item',
                        'object_name': cooked['dish'],
                        'action': cooked['action'],
                    })
                    handled = True
                else:
                    # 第 2 顺位：自主点正餐外卖（7~22点、余额>=60、无在途外卖单、邮箱无待取外卖）
                    can_order_takeout = (
                        7 <= now.hour < 22
                        and wallet >= 60.0
                        and not has_pending_takeout
                        and not mb_has_delivery
                    )
                    takeout_prob = 0.75 if is_mealtime else 0.50
                    order_now = can_order_takeout and (not foods or random.random() < takeout_prob)
                    if order_now:
                        picked_meal = _pick_takeout_meal_with_prefs(wallet, food_prefs)
                        if picked_meal:
                            mname, mcost, meff = picked_meal
                            st['wallet_balance'] = round(max(0.0, wallet - mcost), 2)
                            if st.get('current_location') == 'outside':
                                st['current_location'] = 'living_room'
                            st['interacting_object_id'] = 'inv_01'
                            st['pose'] = 'sitting'
                            st['mood'] = '期待'
                            act_txt = '肚子饿了，花%.0f块点了份%s外卖，等骑手送到门口小邮箱' % (mcost, mname)
                            st['current_action'] = act_txt
                            _start_activity_window(state, 'light_idle', now)
                            _append_timeline(state, act_txt, now)
                            _add_pending_in_state(state, {
                                'action': '外卖%s送到门口小邮箱' % mname,
                                'kind': 'meal',
                                'mode': 'scheduled',
                                'delay_minutes': random.randint(25, 35),
                                'location': 'courtyard',
                                'prepaid': True,
                                'item': {
                                    'name': mname,
                                    'category': 'food',
                                    'cost': 0.0,
                                    'paid_cost': mcost,
                                    'prepaid': True,
                                    'effect': dict(meff),
                                },
                            }, now)
                            prop_event = {'item_name': mname, 'category': 'food', 'pet_effect': 'gentle_bob'}
                            space_event.update({
                                'can_message': False,
                                'highlight': 'purchase_item',
                                'object_name': mname,
                                'action': act_txt,
                            })
                            handled = True
                    if not handled and foods:
                        # 第 3 顺位：拉开厨房小冰箱吃存货零食
                        picked = random.choice(foods)
                        st['current_location'] = 'kitchen'
                        st['interacting_object_id'] = 'obj_07'
                        st['pose'] = 'standing'
                        _consume_food(state, picked, now, from_fridge=True)
                        _start_activity_window(state, 'light_idle', now)
                        prop_event = {
                            'item_name': picked.get('name', '点心'),
                            'category': 'food',
                            'pet_effect': 'eat_bounce',
                        }
                        space_event.update({
                            'can_message': False,
                            'highlight': 'consume_item',
                            'object_name': picked.get('name', '点心'),
                            'action': st['current_action'],
                        })
                        handled = True
                    elif not handled and (
                        wallet < 60.0
                        or (0 <= now.hour < 7)
                        or (has_pending_takeout and hunger < 20.0)
                    ):
                        # 第 4 顺位：保底食物严锁救急（仅无菜无存货，且点不起外卖/凌晨无外卖/等外卖实在饿极了）
                        affordable = [s for s in _SNACK_CATALOG if wallet >= s[1]]
                        if affordable and not (0 <= now.hour < 7):
                            picked_snack = _pick_snack_with_prefs(affordable, wallet, food_prefs)
                            name, cost, eff = picked_snack
                            st['wallet_balance'] = round(max(0.0, wallet - cost), 2)
                            origin_lbl = '救急买的'
                            _append_timeline(state, '肚子饿了，花%.0f块买了个%s垫肚子' % (cost, name), now)
                        else:
                            name, cost, eff = '热白水配应急苏打饼干', 0.0, {'hunger': 22, 'mood': 2}
                            origin_lbl = '家里备用的'
                            _append_timeline(state, '屋里没什么吃的了，先泡了杯热白水啃了点应急苏打饼干垫肚子', now)
                        inv = state.setdefault('inventory', [])
                        inv_ids = {i.get('id') for i in inv}
                        picked = {
                            'id': _next_id('inv', inv_ids),
                            'name': name,
                            'category': 'food',
                            'effect': dict(eff),
                            'count': 1,
                            'origin': origin_lbl,
                        }
                        inv.append(picked)
                        st['current_location'] = 'kitchen'
                        st['interacting_object_id'] = 'obj_07'
                        st['pose'] = 'standing'
                        _consume_food(state, picked, now, from_fridge=False)
                        _start_activity_window(state, 'light_idle', now)
                        prop_event = {
                            'item_name': picked.get('name', '点心'),
                            'category': 'food',
                            'pet_effect': 'eat_bounce',
                        }
                        space_event.update({
                            'can_message': False,
                            'highlight': 'consume_item',
                            'object_name': picked.get('name', '点心'),
                            'action': st['current_action'],
                        })
                        handled = True
            # 3) 低精力触发躺床休息（区分夜间深睡与白天小憩）
            if not handled and (energy < 28.0 or (1 <= now.hour < 6 and random.random() < 0.7)):
                st['current_location'] = 'bedroom'
                st['interacting_object_id'] = 'obj_01'
                st['pose'] = 'lying'
                is_deep = (1 <= now.hour < 6)
                st['sleep_mode'] = 'night' if is_deep else 'nap'
                st['current_action'] = '夜深了，躺在床上安心睡觉' if is_deep else '有点困了，躺在床上闭眼歇会儿'
                _start_activity_window(state, 'sleep', now)
                _append_timeline(state, st['current_action'], now)
                prop_event = {'item_name': '单人床', 'category': 'furniture', 'pet_effect': 'gentle_bob'}
                space_event.update({
                    'object_name': '单人床',
                    'action': st['current_action'],
                    'trigger_wander': (not is_deep),
                })
                handled = True
            # 3.8) 零花钱充裕时小概率自主网购家居小摆件（当场扣款 + 1~3h 同城快递投递邮箱 + 在途预画 SVG）
            elif not handled and (wallet >= 450.0 and not (1 <= now.hour < 6) and not force_courtyard_action and not force_outdoor_interaction
                  and (force_buy_decor or random.random() < 0.06)):
                owned_names = {
                    o.get('name') for r in (state.get('rooms') or {}).values()
                    for o in (r.get('objects') or [])
                }
                owned_names |= {m.get('name') for m in mailbox}
                owned_names |= {
                    (t.get('item') or {}).get('name')
                    for t in (state.get('pending_tasks') or [])
                }
                decor_pool = [d for d in _DECOR_CATALOG if d[0] not in owned_names and wallet >= d[1]]
                for cd in (state.get('custom_catalogs') or {}).get('decorations') or []:
                    if isinstance(cd, dict) and cd.get('name') and cd['name'] not in owned_names:
                        ccost = float(_safe_float(cd.get('cost', 55.0), 55.0, lo=10.0, hi=1000.0))
                        if wallet >= ccost:
                            decor_pool.append((cd['name'], ccost, str(cd.get('target_room') or 'living_room')))
                if decor_pool:
                    dname, dcost, droom = random.choice(decor_pool)
                    st['wallet_balance'] = round(max(0.0, wallet - dcost), 2)
                    if st.get('current_location') == 'outside':
                        st['current_location'] = 'living_room'
                    st['interacting_object_id'] = 'inv_01'
                    st['pose'] = 'sitting'
                    st['mood'] = '开心'
                    act_txt = '手头宽裕心情不错，花%.0f块网购了个%s，等快递送到门口邮箱' % (dcost, dname)
                    st['current_action'] = act_txt
                    _append_timeline(state, act_txt, now)
                    _add_pending_in_state(state, {
                        'action': '网购的%s快递到了门口邮箱' % dname,
                        'kind': 'online_order',
                        'mode': 'scheduled',
                        'delay_minutes': random.randint(60, 180),
                        'location': 'courtyard',
                        'prepaid': True,
                        'item': {
                            'name': dname,
                            'category': 'decoration',
                            'cost': 0.0,
                            'paid_cost': dcost,
                            'prepaid': True,
                            'target_room': droom,
                            'source': 'self_bought',
                        },
                    }, now)
                    prop_event = {'item_name': dname, 'category': 'decoration', 'pet_effect': 'gentle_bob'}
                    space_event.update({
                        'highlight': 'purchase_item',
                        'object_name': dname,
                        'action': act_txt,
                        'new_furniture': {
                            'name': dname,
                            'category': 'decoration',
                            'source': 'self_bought',
                            'target_room': droom,
                            'predraw_only': True,
                        },
                    })
                else:
                    st['current_action'] = '在屋里转了一圈，看看还缺什么小摆件'
                    _append_timeline(state, st['current_action'], now)
                    space_event.update({'object_name': '房间', 'action': st['current_action']})
                _start_activity_window(state, 'light_idle', now)
                handled = True
            # 3.9) 小庭院自主生态（采摘熟菜入厨房、捞食用鱼加餐、种菜/种花/放鱼苗、浇水/赏花/喂鱼）
            elif not handled and (not (1 <= now.hour < 6)) and not force_outdoor_interaction and (force_courtyard_action or (prev_loc != 'outside' and random.random() < 0.28)):
                plots = cy['plots']
                fbs = cy['flowerbeds']
                fishes = cy['pond']['fish']
                mature_idxs = [i for i, p in enumerate(plots) if isinstance(p, dict) and p.get('stage') == 'mature']
                edible_grown = [i for i, f in enumerate(fishes)
                                if isinstance(f, dict) and f.get('category') == 'edible' and f.get('stage') == 'grown']
                empty_plots = [i for i, p in enumerate(plots) if p is None]
                empty_fbs = [i for i, fb in enumerate(fbs) if fb is None]
                bloom_fbs = [i for i, fb in enumerate(fbs) if isinstance(fb, dict) and fb.get('stage') == 'bloom']
                growing_plots = [i for i, p in enumerate(plots) if isinstance(p, dict) and p.get('stage') != 'mature']

                want = str(force_courtyard_action or '').strip()
                cy_act = ''
                cy_obj = ''
                cy_item = ''
                if mature_idxs and (want in ('', 'harvest')):
                    pantry = state.setdefault('pantry', {})
                    picked_names = []
                    for midx in mature_idxs:
                        pl = plots[midx]
                        cid = pl.get('crop_id') or ''
                        cname = pl.get('name') or cid
                        spec = _resolve_or_register_item(state, 'crops', cid or cname, hints={'name': cname})
                        yld = int(spec.get('yield', 2))
                        real_cid = cid or spec['crop_id']
                        pantry[real_cid] = int(pantry.get(real_cid, 0)) + yld
                        picked_names.append(pl.get('name') or spec['name'])
                        plots[midx] = None
                    cy_act = '去小庭院把熟透的%s摘回来放进厨房啦' % '、'.join(dict.fromkeys(picked_names))
                    cy_obj, cy_item = 'obj_11', picked_names[0]
                    st['mood'] = '满足'
                elif edible_grown and (want == 'catch_fish' or (not want and not pantry_avail and random.random() < 0.45)):
                    fidx = edible_grown[0]
                    caught = fishes.pop(fidx)
                    fid = caught.get('fish_id') or ''
                    fname = caught.get('name') or fid or '小鲫鱼'
                    fspec = _resolve_or_register_item(state, 'fish', fid or fname, hints={'category': 'edible'})
                    real_fid = fid or fspec['fish_id']
                    pantry = state.setdefault('pantry', {})
                    pantry[real_fid] = int(pantry.get(real_fid, 0)) + 1
                    cy_act = '从小水塘捞了条肥嘟嘟的%s放进厨房，准备回头炖鱼汤' % fname
                    cy_obj, cy_item = 'obj_13', fname
                    st['mood'] = '开心'
                elif empty_plots and (
                    any(i.get('category') == 'seed_crop' and int(i.get('count', 0)) > 0 for i in (state.get('inventory') or []))
                    or wallet >= 120.0
                ) and (want == 'plant_crop' or (not want and (
                    any(i.get('category') == 'seed_crop' and int(i.get('count', 0)) > 0 for i in (state.get('inventory') or []))
                    or (len(empty_plots) >= 6 and random.random() < 0.55)
                ))):
                    box_seed = next(
                        (i for i in (state.get('inventory') or []) if i.get('category') == 'seed_crop' and int(i.get('count', 0)) > 0),
                        None,
                    )
                    if box_seed is not None:
                        spec = _resolve_or_register_item(state, 'crops', box_seed.get('crop_id') or box_seed.get('name'), hints=box_seed)
                        pidx = _plant_crop_in_state(state, spec, now, charge_wallet=False)
                        if pidx is not None:
                            _consume_inventory_one(state, box_seed)
                            cy_act = '从收纳小木箱翻出存着的%s种子，播进了小庭院菜地 #%d' % (spec['name'], pidx + 1)
                            cy_obj, cy_item = 'obj_11', spec['name']
                            st['mood'] = '惬意'
                    else:
                        crop_pool = list(_CROP_CATALOG) + [c for c in ((state.get('custom_catalogs') or {}).get('crops') or []) if isinstance(c, dict) and c.get('crop_id')]
                        spec = random.choice(crop_pool)
                        pidx = _plant_crop_in_state(state, spec, now, charge_wallet=True)
                        if pidx is not None:
                            cy_act = '花%.0f块买了点%s种子，在小庭院菜地 #%d 播了下去' % (spec['cost'], spec['name'], pidx + 1)
                            cy_obj, cy_item = 'obj_11', spec['name']
                            st['mood'] = '惬意'
                elif empty_fbs and (
                    any(i.get('category') == 'seed_flower' and int(i.get('count', 0)) > 0 for i in (state.get('inventory') or []))
                    or wallet >= 120.0
                ) and (want == 'plant_flower' or (not want and (
                    any(i.get('category') == 'seed_flower' and int(i.get('count', 0)) > 0 for i in (state.get('inventory') or []))
                    or random.random() < 0.40
                ))):
                    box_fl = next(
                        (i for i in (state.get('inventory') or []) if i.get('category') == 'seed_flower' and int(i.get('count', 0)) > 0),
                        None,
                    )
                    if box_fl is not None:
                        spec = _resolve_or_register_item(state, 'flowers', box_fl.get('flower_id') or box_fl.get('name'), hints=box_fl)
                        fidx = _plant_flower_in_state(state, spec, now, charge_wallet=False)
                        if fidx is not None:
                            _consume_inventory_one(state, box_fl)
                            side = '左花坛' if fidx == 0 else '右花坛'
                            cy_act = '从收纳小木箱翻出存着的%s花籽，种进了庭院门口的%s' % (spec['name'], side)
                            cy_obj, cy_item = 'obj_12', spec['name']
                            st['mood'] = '开心'
                    else:
                        flower_pool = list(_FLOWER_CATALOG) + [f for f in ((state.get('custom_catalogs') or {}).get('flowers') or []) if isinstance(f, dict) and f.get('flower_id')]
                        spec = random.choice(flower_pool)
                        fidx = _plant_flower_in_state(state, spec, now, charge_wallet=True)
                        if fidx is not None:
                            side = '左花坛' if fidx == 0 else '右花坛'
                            cy_act = '花%.0f块买了%s花籽，种进了庭院门口的%s' % (spec['cost'], spec['name'], side)
                            cy_obj, cy_item = 'obj_12', spec['name']
                            st['mood'] = '惬意'
                elif len(fishes) < 6 and (
                    any(i.get('category') == 'fish_fry' and int(i.get('count', 0)) > 0 for i in (state.get('inventory') or []))
                    or (len(fishes) < 4 and wallet >= 150.0)
                ) and (want == 'add_fish' or (not want and (
                    any(i.get('category') == 'fish_fry' and int(i.get('count', 0)) > 0 for i in (state.get('inventory') or []))
                    or random.random() < 0.35
                ))):
                    box_fi = next(
                        (i for i in (state.get('inventory') or []) if i.get('category') == 'fish_fry' and int(i.get('count', 0)) > 0),
                        None,
                    )
                    if box_fi is not None:
                        spec = _resolve_or_register_item(state, 'fish', box_fi.get('fish_id') or box_fi.get('name'), hints=box_fi)
                        if _add_fish_in_state(state, spec, now, charge_wallet=False) is not None:
                            _consume_inventory_one(state, box_fi)
                            cy_act = '从收纳小木箱拿出备用的%s苗，轻轻放进了小水塘' % spec['name']
                            cy_obj, cy_item = 'obj_13', spec['name']
                            st['mood'] = '开心'
                    else:
                        fish_pool = list(_FISH_CATALOG) + [f for f in ((state.get('custom_catalogs') or {}).get('fish') or []) if isinstance(f, dict) and f.get('fish_id')]
                        spec = random.choice(fish_pool)
                        if _add_fish_in_state(state, spec, now, charge_wallet=True) is not None:
                            cy_act = '花%.0f块挑了尾%s苗，轻轻放进小水塘养着' % (spec['cost'], spec['name'])
                            cy_obj, cy_item = 'obj_13', spec['name']
                            st['mood'] = '开心'
                elif bloom_fbs and (want == 'bloom' or (not want and random.random() < 0.45)):
                    bidx = bloom_fbs[0]
                    fb = fbs[bidx]
                    bl_dt = _parse_ts(fb.get('bloomed_at'))
                    bl_name = fb.get('name') or '小花'
                    if bl_dt is not None and (now - bl_dt).total_seconds() >= 24 * 3600:
                        fbs[bidx] = None
                        cy_act = '把庭院门口盛开满一天的%s剪下来插进屋里花瓶，顺手腾空花坛准备种新花' % bl_name
                    else:
                        cy_act = '在庭院门口看盛开的%s，顺手剪了一支打算插回屋里' % bl_name
                    cy_obj, cy_item = 'obj_12', bl_name
                    st['mood'] = '开心'
                elif growing_plots and (want == 'water' or (not want and random.random() < 0.50)):
                    pl = plots[growing_plots[0]]
                    pl['watered_at'] = _fmt_ts(now)
                    cy_act = '拎着小水壶去庭院给%s浇了浇水，长势挺不错' % (pl.get('name') or '菜地')
                    cy_obj, cy_item = 'obj_11', pl.get('name') or '菜地'
                    st['mood'] = '惬意'
                elif fishes and (want == 'feed_fish' or not want):
                    cy['pond']['last_fed_at'] = _fmt_ts(now)
                    cy_act = '蹲在小水塘边撒了把鱼食，看%s游来游去发了会儿呆' % (fishes[0].get('name') or '小鱼')
                    cy_obj, cy_item = 'obj_13', fishes[0].get('name') or '小水塘'
                    st['mood'] = '放松'

                if cy_act:
                    st['current_location'] = 'courtyard'
                    st['interacting_object_id'] = cy_obj
                    st['pose'] = 'standing'
                    st['current_action'] = cy_act
                    _start_activity_window(state, 'courtyard', now)
                    _append_timeline(state, cy_act, now)
                    prop_event = {'item_name': cy_item or '小庭院', 'category': 'item', 'pet_effect': 'gentle_bob'}
                    space_event.update({'object_name': cy_item or '小庭院', 'action': cy_act})
                    handled = True

            # 3.6) 外出状态下的场景自动交互闭环（从 scenes_catalog.json 读取当前地点 interactions 自主挑选执行）
            if not handled and prev_loc == 'outside' and not force_courtyard_action and not force_buy_decor:
                ao_cur = state.get('active_outing') if isinstance(state.get('active_outing'), dict) else {}
                out_place = str(ao_cur.get('place') or '').strip()
                if out_place and _can_go_outside(state, now) and (force_outdoor_interaction or random.random() < 0.55):
                    inters = _load_scene_interactions_for_place(data_dir, out_place)
                    if inters:
                        cur_hid = str(st.get('active_outdoor_hotspot_id') or '')
                        pool = [x for x in inters if x.get('id') != cur_hid] or inters
                        picked_inter = random.choice(pool)
                        oi_res = _execute_outdoor_interaction_in_state(state, picked_inter, out_place, now)
                        if oi_res:
                            _start_activity_window(state, 'outing', now, minutes=random.randint(20, 35))
                            prop_event = oi_res['prop']
                            space_event.update({
                                'highlight': oi_res['highlight'],
                                'object_name': oi_res['hotspot_name'],
                                'action': oi_res['action'],
                            })
                            handled = True

            # 4) 自主赚钱活动（余额 < 500 时显著提高触发概率，平时小概率顺手赚点）
            if not handled and ((wallet < 500.0 and random.random() < 0.35) or (wallet >= 500.0 and random.random() < 0.08)):
                allow_out = _can_go_outside(state, now)
                earn_pool = [e for e in _EARN_ACTIVITIES if e[0] != 'outside' or allow_out]
                erk, eoid, epose, etpl, erng, ename = random.choice(earn_pool)
                earned = random.randint(erng[0], erng[1])
                st['wallet_balance'] = round(wallet + earned, 2)
                st['current_location'] = erk
                st['interacting_object_id'] = eoid
                st['pose'] = epose
                st['energy'] = round(_clamp(energy - 4.0), 1)
                st['mood'] = '满足'
                action_text = etpl % earned
                st['current_action'] = action_text
                _start_activity_window(state, 'outing' if erk == 'outside' else 'focus_leisure', now)
                _append_timeline(state, action_text, now)
                prop_event = {'item_name': ename, 'category': 'item', 'pet_effect': 'gentle_bob'}
                space_event.update({
                    'can_message': (eoid == 'obj_02'),
                    'highlight': 'go_outside' if erk == 'outside' else '',
                    'object_name': ename,
                    'action': action_text,
                })
                handled = True
            elif not handled:
                # 空间自救温和权重偏移（仅作用于常规闲暇选点，严禁覆盖睡眠/滞回/紧急饥饿与清洁硬规则）
                active_types = set()
                for tr in (state.get('somatic_traces') or []):
                    if not isinstance(tr, dict):
                        continue
                    exp = _parse_ts(tr.get('expires_at'))
                    if exp is None or now < exp:
                        if tr.get('type'):
                            active_types.add(tr['type'])
                candidates = []
                allow_out = _can_go_outside(state, now)
                for rk, room in (state.get('rooms') or {}).items():
                    if rk == 'outside' and not allow_out:
                        continue
                    for obj in (room.get('objects') or []):
                        w = 1.0
                        mode = obj.get('trigger_mode', '')
                        if 1 <= now.hour < 6 and mode in ('web_surfing', 'daydream_or_associate'):
                            w = 3.0
                        elif mode in ('hygiene_wash', 'hygiene_bath'):
                            w = 0.25 if clean < 82.0 else 0.05
                        elif rk == 'outside':
                            w = 0.8
                        if 'outdoor_chill' in active_types and mode in ('hygiene_bath', 'hobby_tea'):
                            w *= 2.8
                        if active_types & {'warm_cozy', 'bath_warm', 'warm_stomach'} and mode == 'daydream_or_associate':
                            w *= 1.8
                        if 'mild_fatigue' in active_types and mode in ('daydream_or_associate', 'hygiene_wash'):
                            w *= 1.6
                        candidates.append((w, rk, obj))
                for it in (state.get('inventory') or []):
                    if it.get('category') == 'device':
                        dev_rk = st.get('current_location', 'bedroom')
                        if dev_rk == 'outside' and not allow_out:
                            dev_rk = 'bedroom'
                        candidates.append((1.2, dev_rk, it))

                if not candidates:
                    return None

                total_w = sum(c[0] for c in candidates)
                r = random.uniform(0, total_w)
                acc = 0.0
                chosen_rk, chosen_obj = candidates[0][1], candidates[0][2]
                for w, rk, obj in candidates:
                    acc += w
                    if r <= acc:
                        chosen_rk, chosen_obj = rk, obj
                        break

                mode = chosen_obj.get('trigger_mode', 'daydream_or_associate')
                obj_name = chosen_obj.get('name', '房间里')
                if mode == 'web_surfing' and (chosen_obj.get('id') == 'inv_01' or '手机' in obj_name):
                    tpl, pose = random.choice(_PHONE_SURF_ACTIONS)
                    action_text = tpl
                elif mode == 'storage_box':
                    box_items = [
                        i for i in (state.get('inventory') or [])
                        if isinstance(i, dict) and int(i.get('count', 0)) > 0
                        and i.get('category') not in ('device', 'food')
                    ]
                    pose = 'standing'
                    if box_items:
                        picked_b = random.choice(box_items)
                        action_text = '打开收纳小木箱翻看里面的%s，把玩了一会儿' % (picked_b.get('name') or '小物件')
                    else:
                        action_text = '打开收纳小木箱把里面理整齐了'
                else:
                    tpl, pose = random.choice(_MODE_ACTIONS.get(mode, [('待在{obj}旁边', 'standing')]))
                    action_text = tpl.format(obj=obj_name)

                st['current_location'] = chosen_rk
                st['interacting_object_id'] = chosen_obj.get('id', '')
                st['pose'] = pose
                st['current_action'] = action_text

                if mode in ('hobby_gardening', 'hobby_gaming', 'hobby_tea', 'outdoor_walk', 'outdoor_fishing'):
                    st['energy'] = round(_clamp(float(st.get('energy', 80)) - 2.0), 1)
                    st['mood'] = random.choice(['惬意', '放松', '平静', '开心'])
                elif mode == 'hygiene_wash':
                    st['cleanliness'] = round(_clamp(float(st.get('cleanliness', 85)) + 12.0), 1)
                    st['mood'] = '清爽'
                    _add_somatic_trace(state, 'wash_fresh', '刚用温水洗了把脸，整个人神清气爽', now, duration_hours=1.5)
                    relieve_somatic_traces(state, 'wash_fresh', now)
                elif mode == 'hygiene_bath':
                    st['cleanliness'] = max(float(st.get('cleanliness', 85)), 92.0)
                    st['mood'] = '放松'
                    _add_somatic_trace(state, 'bath_warm', '刚泡完热水澡，皮肤还带着点温热和水汽', now, duration_hours=3.0)
                    relieve_somatic_traces(state, 'warm_bath', now)
                if mode == 'hobby_tea':
                    _add_somatic_trace(state, 'warm_stomach', '刚捧着杯热茶抿了两口，手心和胃里都暖融融的', now, duration_hours=2.0)
                    relieve_somatic_traces(state, 'warm_tea', now)
                elif mode in ('outdoor_walk', 'outdoor_fishing'):
                    relieve_somatic_traces(state, 'walk_stretch', now)
                elif mode == 'daydream_or_associate':
                    relieve_somatic_traces(state, 'sofa_rest', now)
                _append_timeline(state, action_text, now)
                prop_event = {
                    'item_name': chosen_obj.get('name', '小物件'),
                    'category': chosen_obj.get('category') or chosen_obj.get('type') or 'item',
                    'pet_effect': 'gentle_bob',
                }
                hl = ''
                outing_id = ''
                trig_outing = False
                if chosen_rk == 'outside':
                    hl = 'go_outside'
                    _start_activity_window(state, 'outing', now)
                    cur_out = state.get('active_outing')
                    if not isinstance(cur_out, dict) or cur_out.get('recorded') or cur_out.get('place') != obj_name:
                        outing_id = 'out_%s_%04d' % (now.strftime('%Y%m%d_%H%M%S'), random.randint(1000, 9999))
                        state['active_outing'] = {
                            'outing_id': outing_id,
                            'place': obj_name,
                            'purpose': action_text[:40],
                            'trigger_mode': mode,
                            'started_ts': _fmt_ts(now),
                            'story': '',
                            'feeling': '',
                            'recorded': False,
                        }
                        trig_outing = True
                elif mode == 'hygiene_bath':
                    _start_activity_window(state, 'bath', now)
                elif mode == 'hygiene_wash':
                    _start_activity_window(state, 'wash', now)
                elif chosen_rk == 'courtyard' or mode == 'hobby_gardening':
                    _start_activity_window(state, 'courtyard', now)
                elif mode in ('web_surfing', 'hobby_gaming', 'hobby_tea', 'item_memory'):
                    _start_activity_window(state, 'focus_leisure', now)
                    if mode == 'item_memory':
                        hl = 'item_memory'
                else:
                    _start_activity_window(state, 'light_idle', now)

                trig_wander = (mode == 'daydream_or_associate' and not (1 <= now.hour < 6))
                trig_surf = (mode == 'web_surfing' and _needs_web_surf(state, now, cooldown_min=60))
                space_event.update({
                    'can_message': bool(chosen_obj.get('can_message', False)),
                    'highlight': hl,
                    'object_name': obj_name,
                    'action': action_text,
                    'trigger_wander': trig_wander,
                    'trigger_surf': trig_surf,
                    'trigger_outing': trig_outing,
                    'outing_id': outing_id,
                })

        # 统一离场收尾钩子：离开 outside 时带出 finish_outing；离开床位时清理 sleep_mode
        _leave_activity_cleanly(
            state, prev_loc, st.get('current_location'),
            space_event=space_event, new_pose=st.get('pose', ''),
            data_dir=data_dir, conf=conf, now=now,
        )

        _clamp_vitals(st)
        meta['last_activity_ts'] = _fmt_ts(now)
        meta['last_updated'] = _fmt_ts(now)
        meta['next_step_minutes'] = _roll_next_step_minutes(conf)
        _atomic_write(_state_path(data_dir), state)
        state['_prop_event'] = prop_event
        state['_space_event'] = space_event
        return state


def enter_sleep_anchor(data_dir, kind='morning', conf=None, now=None):
    """早晚固定作息空间锚点：早安切卧室摸手机；夜间入睡绑定卧室床 obj_01 以正常回血（#95）。"""
    if not is_enabled(conf):
        return None
    now = now or datetime.now()
    with _LOCK:
        state = _load_unlocked(data_dir, now=now)
        st = state['status']
        prev_loc = st.get('current_location', 'bedroom')
        st['current_location'] = 'bedroom'
        st['pose'] = 'lying'
        if kind == 'morning':
            st['interacting_object_id'] = 'inv_01'
            st['sleep_mode'] = ''
            st['energy'] = max(_safe_float(st.get('energy', 80), 80.0), 80.0)
            st['cleanliness'] = max(_safe_float(st.get('cleanliness', 85), 85.0), 85.0)
            st['current_action'] = '刚睡醒，窝在被窝里摸出手机看一眼'
            _start_activity_window(state, 'light_idle', now, minutes=10)
            state['meta']['morning_wash_pending'] = now.strftime('%Y-%m-%d')
        else:
            st['interacting_object_id'] = 'obj_01'
            st['sleep_mode'] = 'night'
            st['current_action'] = '夜深了，关灯躺回床上准备睡觉'
            _start_activity_window(state, 'sleep', now)
        if prev_loc == 'outside':
            st['active_outdoor_hotspot_id'] = ''
        _clamp_vitals(st)
        _append_timeline(state, st['current_action'], now)
        ts = _fmt_ts(now)
        state['meta']['last_activity_ts'] = ts
        state['meta']['last_updated'] = ts
        _atomic_write(_state_path(data_dir), state)
        return state


def _can_reach_phone_in_state(state, now=None):
    st = (state or {}).get('status') or {}
    if st.get('sleep_mode') in ('night', 'nap'):
        return False
    pose = str(st.get('pose') or '')
    act = str(st.get('current_action') or '')
    if pose in ('lying', 'busy_clean'):
        return False
    if any(k in act for k in ('洗漱', '洗澡', '泡澡', '洗头', '刷牙洗脸', '躺在床上', '准备睡觉', '安稳睡觉', '安心睡觉')):
        return False
    now = now or datetime.now()
    until_dt = _parse_ts(st.get('activity_until'))
    akind = str(st.get('activity_kind') or '')
    if until_dt is not None and now < until_dt:
        if akind in ('bath', 'wash', 'cook_eat', 'sleep'):
            return False
        if akind == 'outing':
            ao = (state or {}).get('active_outing') if isinstance((state or {}).get('active_outing'), dict) else {}
            start_dt = _parse_ts(ao.get('started_ts') or ao.get('started_at'))
            if start_dt is not None and (now - start_dt).total_seconds() < 20 * 60:
                return False
    return True


def can_reach_phone(data_dir, conf=None, now=None):
    """当前是否允许顺手摸出随身手机发主动消息（排除睡眠、小憩、洗漱、做饭及刚出门前 20 分钟）。"""
    if not is_enabled(conf):
        return True
    now = now or datetime.now()
    try:
        state = load_state(data_dir, now=now)
    except Exception:
        return True
    return _can_reach_phone_in_state(state, now=now)


def reach_for_phone(data_dir, conf=None, now=None):
    """空档主动发消息前，在锁内原子判睡并顺手摸出随身手机，杜绝 sitting 与 sleep_mode='night' 并存（#57）。"""
    if not is_enabled(conf):
        return None
    now = now or datetime.now()
    with _LOCK:
        state = _load_unlocked(data_dir, now=now)
        if not _can_reach_phone_in_state(state, now=now):
            return None
        st = state['status']
        st['interacting_object_id'] = 'inv_01'
        st['pose'] = 'sitting'
        st['current_action'] = '顺手摸出手机看了看'
        _append_timeline(state, st['current_action'], now)
        ts = _fmt_ts(now)
        state['meta']['last_updated'] = ts
        _atomic_write(_state_path(data_dir), state)
        return state


def low_wallet_hint(data_dir, conf=None, now=None, prob=0.75):
    """零花钱 < 500 时，下一次主动消息大概率提示她顺口找用户要点零花钱（每日最多触发 1 次）。"""
    if not is_enabled(conf):
        return ''
    now = now or datetime.now()
    with _LOCK:
        state = _load_unlocked(data_dir, now=now)
        bal = float((state.get('status') or {}).get('wallet_balance', 0.0))
        if bal >= 500.0:
            return ''
        today = now.strftime('%Y-%m-%d')
        meta = state.setdefault('meta', {})
        if meta.get('last_money_ask_date') == today:
            return ''
        if random.random() >= prob:
            return ''
        meta['last_money_ask_date'] = today
        meta['last_updated'] = _fmt_ts(now)
        _atomic_write(_state_path(data_dir), state)
        return (
            '你现在的零花钱只剩 %.0f 块了，有点快见底；这次顺口提一句零花钱不太够了、'
            '自然找他要点零花钱（保持你平时克制冷萌的语气，别太客套也别卑微）。' % bal
        )


def record_browsing(data_dir, items, now=None):
    """把真实联网冲浪见闻写入 world_state.json 与当日流水（单条摘要截断 <=150 字）。"""
    if not items:
        return False
    now = now or datetime.now()
    ts = _fmt_ts(now)
    with _LOCK:
        state = _load_unlocked(data_dir, now=now)
        buf = list(state.get('recent_browsing') or [])
        for it in items[:2]:
            title = str(it.get('title') or '').strip()[:60]
            summary = str(it.get('summary') or '').strip()[:150]
            topic = str(it.get('topic') or '').strip()[:24]
            if not (title or summary):
                continue
            buf.append({
                'ts': ts,
                'topic': topic,
                'title': title,
                'summary': summary,
            })
        state['recent_browsing'] = buf[-6:]
        first = items[0]
        brief = (first.get('title') or first.get('topic') or '几个帖子')[:30]
        _append_timeline(state, '刷网页翻到了「%s」' % brief, now)
        state['meta']['last_surf_ts'] = ts
        state['meta']['last_updated'] = ts
        _atomic_write(_state_path(data_dir), state)
        return True


def browsing_context_line(data_dir, conf=None, now=None, max_hours=2.0):
    """返回最近 2 小时内的真实冲浪见闻，供 context.py 注入短期上下文。"""
    if not is_enabled(conf):
        return ''
    now = now or datetime.now()
    try:
        state = load_state(data_dir, now=now)
    except Exception:
        return ''
    items = state.get('recent_browsing') or []
    fresh = []
    for it in reversed(items):
        dt = _parse_ts(it.get('ts'))
        if dt is None or (now - dt).total_seconds() > max_hours * 3600:
            continue
        title = (it.get('title') or '').strip()
        summ = (it.get('summary') or '').strip()[:100]
        piece = ('《%s》%s' % (title, ('：' + summ) if summ else '')) if title else summ
        if piece:
            fresh.append(piece)
        if len(fresh) >= 2:
            break
    if not fresh:
        return ''
    return '[刚刷到的网页见闻] ' + '；'.join(fresh)


# ---------- pending_thoughts 念头延续（上限 3 条、48h 过期、聊天入队节制） ----------

_THOUGHT_MAX = 3
_THOUGHT_TTL_HOURS = 48.0
_CHAT_THOUGHT_COOLDOWN_MIN = 90.0
_CHAT_THOUGHT_CUE_RE = re.compile(
    r'下次|改天|回头|好奇|研究|查查|试试|想去|想看|想吃|不知道|为什么|怎么会|挺有意思|有空'
)


def _prune_thoughts(thoughts, now):
    fresh = []
    for item in (thoughts or []):
        if not isinstance(item, dict):
            continue
        txt = str(item.get('text') or '').strip()
        if not txt:
            continue
        dt = _parse_ts(item.get('ts'))
        if dt is not None and (now - dt).total_seconds() > _THOUGHT_TTL_HOURS * 3600:
            continue
        fresh.append(item)
    return fresh


def add_pending_thought(data_dir, text, source='web', conf=None, now=None):
    """写入一条简短念头到 world_state.json['pending_thoughts']（上限 3 条、48h 过期）。
    聊天入队受 90 分钟节流保护，且绝不顶掉已有的 web/outing 高价值念头。"""
    if not is_enabled(conf):
        return None
    txt = str(text or '').strip().replace('\n', ' ')[:80]
    if len(txt) < 3:
        return None
    src = str(source or 'web').strip().lower()
    if src not in ('web', 'outing', 'chat'):
        src = 'web'
    now = now or datetime.now()
    ts = _fmt_ts(now)
    with _LOCK:
        state = _load_unlocked(data_dir, now=now)
        meta = state.setdefault('meta', {})
        thoughts = _prune_thoughts(state.get('pending_thoughts'), now)

        # 去重：避免相似念头反复占位
        for old in thoughts:
            old_txt = str(old.get('text') or '')
            if old_txt == txt or txt in old_txt or old_txt in txt or _shared_bigrams(old_txt, txt) >= 3:
                return None

        if src == 'chat':
            last_ct = _parse_ts(meta.get('last_chat_thought_ts'))
            if last_ct is not None and (now - last_ct).total_seconds() < _CHAT_THOUGHT_COOLDOWN_MIN * 60:
                return None
            if len(thoughts) >= _THOUGHT_MAX:
                # 聊天念头绝不顶掉 web/outing 高价值念头；仅替换最旧的 chat 念头
                chat_idx = next((i for i, t in enumerate(thoughts) if t.get('source') == 'chat'), -1)
                if chat_idx < 0:
                    return None
                thoughts.pop(chat_idx)
            meta['last_chat_thought_ts'] = ts
        else:
            if len(thoughts) >= _THOUGHT_MAX:
                # 高价值念头入队时优先淘汰最旧的 chat 念头，再淘汰最旧项
                chat_idx = next((i for i, t in enumerate(thoughts) if t.get('source') == 'chat'), -1)
                if chat_idx >= 0:
                    thoughts.pop(chat_idx)
                else:
                    thoughts.pop(0)

        entry = {
            'id': 'th_%s_%04d' % (now.strftime('%Y%m%d_%H%M%S'), random.randint(1000, 9999)),
            'text': txt,
            'source': src,
            'ts': ts,
        }
        thoughts.append(entry)
        state['pending_thoughts'] = thoughts[-_THOUGHT_MAX:]
        meta['last_updated'] = ts
        _atomic_write(_state_path(data_dir), state)
        return dict(entry)


def list_pending_thoughts(data_dir, conf=None, now=None):
    """返回当前未过期的 pending_thoughts 列表（只读视图，过期自动过滤）。"""
    if not is_enabled(conf):
        return []
    now = now or datetime.now()
    try:
        state = load_state(data_dir, now=now)
    except Exception:
        return []
    return _prune_thoughts(state.get('pending_thoughts'), now)


def pop_pending_thought(data_dir, conf=None, now=None):
    """放空消费：优先取出 1 条未过期念头并从队列移除，返回该条目 dict 或 None。"""
    if not is_enabled(conf):
        return None
    now = now or datetime.now()
    with _LOCK:
        state = _load_unlocked(data_dir, now=now)
        raw = list(state.get('pending_thoughts') or [])
        thoughts = _prune_thoughts(raw, now)
        if not thoughts:
            if len(raw) != len(thoughts):
                state['pending_thoughts'] = []
                state['meta']['last_updated'] = _fmt_ts(now)
                _atomic_write(_state_path(data_dir), state)
            return None
        # 优先消费 web/outing 高价值念头，其次消费 chat 念头
        pick_idx = next((i for i, t in enumerate(thoughts) if t.get('source') in ('web', 'outing')), 0)
        picked = thoughts.pop(pick_idx)
        state['pending_thoughts'] = thoughts
        state['meta']['last_updated'] = _fmt_ts(now)
        _atomic_write(_state_path(data_dir), state)
        return dict(picked)


def remove_pending_thought(data_dir, thought_id_or_text, conf=None, now=None):
    """按 id 或文本移除指定已消费念头（供主动消息发送成功后调用）。"""
    if not is_enabled(conf) or not thought_id_or_text:
        return False
    key = str(thought_id_or_text).strip()
    now = now or datetime.now()
    with _LOCK:
        state = _load_unlocked(data_dir, now=now)
        thoughts = _prune_thoughts(state.get('pending_thoughts'), now)
        kept = []
        removed = False
        for t in thoughts:
            if not removed and (t.get('id') == key or (key and key in str(t.get('text') or ''))):
                removed = True
                continue
            kept.append(t)
        if removed:
            state['pending_thoughts'] = kept
            state['meta']['last_updated'] = _fmt_ts(now)
            _atomic_write(_state_path(data_dir), state)
        return removed


def maybe_add_chat_thought(data_dir, user_text, assistant_text, inner_text='', conf=None, now=None):
    """聊天后轻量节制入队：仅当心声或对话里出现明显未展开小疑问/小念头时才记录（0 LLM）。"""
    if not is_enabled(conf):
        return None
    cand = ''
    itxt = str(inner_text or '').strip()
    if itxt and len(itxt) >= 6 and _CHAT_THOUGHT_CUE_RE.search(itxt):
        cand = itxt[:60]
    else:
        utxt = str(user_text or '').strip()
        if len(utxt) >= 12 and _CHAT_THOUGHT_CUE_RE.search(utxt) and ('?' in utxt or '？' in utxt or '下次' in utxt or '改天' in utxt):
            cand = '聊到「%s」，回头再细想一下' % utxt[:36]
    if not cand:
        return None
    return add_pending_thought(data_dir, cand, source='chat', conf=conf, now=now)


def _settle_outing_gains(state, gains, space_event=None, now=None):
    """通用外出收获分发结算器：按 dest 精准分流到 pantry / pond / fridge / storage_box / furniture / none。
    所有实体物品统一走活图鉴 _resolve_or_register_item()，绝不硬兜底；单趟最多处理 3 项。"""
    if not isinstance(gains, list) or not gains:
        return []
    now = now or datetime.now()
    _ensure_courtyard_schema(state)
    ev = space_event if isinstance(space_event, dict) else {}
    new_furnitures = list(ev.get('new_furnitures') or [])
    settled_notes = []

    for raw in gains[:3]:
        if not isinstance(raw, dict):
            continue
        name = str(raw.get('name') or '').strip()[:24]
        if not name:
            continue
        kind = str(raw.get('kind') or 'item').strip().lower()
        dest = str(raw.get('dest') or '').strip().lower()
        try:
            cnt = max(1, min(5, int(raw.get('count') or 1)))
        except (TypeError, ValueError):
            cnt = 1

        if dest == 'none':
            continue

        # 自动补全缺省 dest
        if dest not in ('pantry', 'pond', 'fridge', 'storage_box', 'furniture'):
            if kind == 'food':
                dest = 'fridge'
            elif kind == 'furniture':
                dest = 'furniture'
            elif kind == 'fish':
                dest = 'pantry'
            else:
                dest = 'storage_box'

        if dest == 'pantry':
            pantry = state.setdefault('pantry', {})
            is_fish = (kind == 'fish') or any(k in name for k in ('鱼', '虾', '蟹', '螺', '泥鳅', '黄鳝'))
            if is_fish:
                spec = _resolve_or_register_item(state, 'fish', name, hints={'name': name, 'category': 'edible'})
                pid = spec['fish_id']
                real_nm = spec['name']
            else:
                spec = _resolve_or_register_item(state, 'crops', name, hints={'name': name})
                pid = spec['crop_id']
                real_nm = spec['name']
            pantry[pid] = int(pantry.get(pid, 0)) + cnt
            settled_notes.append('%s×%d放进厨房小冰箱准备做菜' % (real_nm, cnt) if cnt > 1 else '%s放进厨房小冰箱准备做菜' % real_nm)
        elif dest == 'pond':
            spec = _resolve_or_register_item(state, 'fish', name, hints={'name': name})
            pond_added = 0
            box_added = 0
            for _ in range(cnt):
                if _add_fish_in_state(state, spec, now, charge_wallet=False) is not None:
                    pond_added += 1
                else:
                    _add_to_inventory_in_state(
                        state, spec['name'] + '鱼苗', category='fish_fry', origin='外出带回',
                        extra={'fish_id': spec['fish_id'], 'color': spec.get('color'), 'fish_category': spec.get('category')},
                    )
                    box_added += 1
            if pond_added:
                settled_notes.append('%s养进小庭院水塘' % spec['name'])
            if box_added:
                settled_notes.append('%s因水塘满位暂存收纳小木箱' % spec['name'])
        elif dest == 'fridge':
            for _ in range(cnt):
                _add_to_inventory_in_state(
                    state, name, category='food', origin='外出带回',
                    extra={'effect': {'hunger': 22, 'mood': 8}},
                )
            settled_notes.append('%s收进厨房小冰箱' % name)
        elif dest == 'furniture':
            rooms = state.get('rooms') or {}
            pref_room = str(raw.get('target_room') or 'living_room')
            target_room = _pick_room_for_decor(rooms, pref_room)
            if target_room is not None:
                room = rooms[target_room]
                all_ids = {o.get('id') for r in rooms.values() for o in (r.get('objects') or [])}
                new_oid = _next_id('obj', all_ids)
                room.setdefault('objects', []).append({
                    'id': new_oid,
                    'name': name,
                    'type': 'decoration',
                    'trigger_mode': _infer_trigger_mode(name, 'decoration'),
                    'origin': '外出带回',
                    'visual_meta': {'sprite_key': '', 'slot': ''},
                })
                _resolve_or_register_item(state, 'decorations', name, hints={'target_room': target_room})
                rlabel = room.get('name') or target_room
                new_furnitures.append({
                    'name': name,
                    'category': 'decoration',
                    'source': 'self_bought',
                    'target_room': target_room,
                    'predraw_only': False,
                })
                settled_notes.append('%s摆进%s' % (name, rlabel))
            else:
                _add_to_inventory_in_state(state, name, category='item', origin='外出带回')
                settled_notes.append('%s因屋里满位暂存收纳小木箱' % name)
        else:
            # storage_box：保留准确 category（花籽/菜种/鱼苗/杂物）并登记活图鉴
            extra = {}
            if kind == 'flower' or any(k in name for k in ('花籽', '花种')):
                cat = 'seed_flower'
                clean_nm = name.replace('花籽', '').replace('花种', '').strip() or name
                spec = _resolve_or_register_item(state, 'flowers', clean_nm, hints={'name': clean_nm})
                extra = {'flower_id': spec['flower_id'], 'color': spec.get('color')}
            elif kind == 'crop' or any(k in name for k in ('菜种', '种子')):
                cat = 'seed_crop'
                clean_nm = name.replace('菜种', '').replace('种子', '').strip() or name
                spec = _resolve_or_register_item(state, 'crops', clean_nm, hints={'name': clean_nm})
                extra = {'crop_id': spec['crop_id'], 'color': spec.get('color')}
            elif kind == 'fish':
                cat = 'fish_fry'
                spec = _resolve_or_register_item(state, 'fish', name, hints={'name': name})
                extra = {'fish_id': spec['fish_id'], 'color': spec.get('color'), 'fish_category': spec.get('category')}
            else:
                cat = 'item'
            for _ in range(cnt):
                _add_to_inventory_in_state(state, name, category=cat, origin='外出带回', extra=extra)
            settled_notes.append('%s收进收纳小木箱' % name)

    if new_furnitures and isinstance(space_event, dict):
        space_event['new_furnitures'] = new_furnitures
        space_event.setdefault('new_furniture', new_furnitures[0])
    if settled_notes:
        _append_timeline(state, '外出收获：%s' % '、'.join(settled_notes), now)
    return settled_notes


def update_outing_story(data_dir, outing_id, story, feeling='', delta_money=0.0,
                        item_acquired=None, gains=None, now=None):
    """异步外出见闻生成后，回写到 active_outing 并通过通用收获路由结算零花钱与各类物品。"""
    if not outing_id:
        return None
    now = now or datetime.now()
    with _LOCK:
        state = _load_unlocked(data_dir, now=now)
        ao = state.get('active_outing')
        if not isinstance(ao, dict) or ao.get('outing_id') != outing_id:
            return None
        ao['story'] = str(story or '').strip()[:260]
        ao['feeling'] = str(feeling or '').strip()[:60]
        st = state['status']
        dm = _safe_float(delta_money, 0.0, lo=-200.0, hi=0.0)
        if dm:
            st['wallet_balance'] = round(max(0.0, _safe_float(st.get('wallet_balance', 0.0), 0.0) + dm), 2)

        effective_gains = [g for g in (gains or []) if isinstance(g, dict)][:3]
        if not effective_gains and isinstance(item_acquired, dict) and str(item_acquired.get('name') or '').strip():
            cat = 'food' if item_acquired.get('category') == 'food' else 'item'
            effective_gains = [{
                'name': str(item_acquired['name']).strip()[:24],
                'kind': 'food' if cat == 'food' else 'item',
                'dest': 'fridge' if cat == 'food' else 'storage_box',
                'count': 1,
            }]
        space_event = {'new_furnitures': []}
        settled = _settle_outing_gains(state, effective_gains, space_event=space_event, now=now)
        if ao['story']:
            _append_timeline(state, '外出见闻：%s' % ao['story'][:60], now)
        _clamp_vitals(st)
        state['meta']['last_updated'] = _fmt_ts(now)
        _atomic_write(_state_path(data_dir), state)
        res = dict(ao)
        if settled:
            res['settled_gains'] = settled
        if space_event.get('new_furnitures'):
            res['new_furnitures'] = space_event['new_furnitures']
        return res


def mark_outing_recorded(data_dir, outing_id, now=None):
    """幂等标记某次外出已写入 memory.db，防止重启或重复步进写重。"""
    if not outing_id:
        return False
    now = now or datetime.now()
    with _LOCK:
        state = _load_unlocked(data_dir, now=now)
        ao = state.get('active_outing')
        if isinstance(ao, dict) and ao.get('outing_id') == outing_id:
            ao['recorded'] = True
            state['meta']['last_updated'] = _fmt_ts(now)
            _atomic_write(_state_path(data_dir), state)
            return True
        return False


def on_user_message(data_dir, conf=None, now=None):
    """收到用户消息：记下她刚才在干嘛，自然切到看手机或保持电脑桌前。"""
    if not is_enabled(conf):
        return None
    now = now or datetime.now()
    with _LOCK:
        state = _load_unlocked(data_dir, now=now)
        st = state['status']
        meta = state['meta']
        cur_act = (st.get('current_action') or '').strip()
        last_chat = _parse_ts(meta.get('last_chat_ts'))
        if last_chat is not None and (now - last_chat).total_seconds() < 300:
            st['prev_action'] = ''
        elif cur_act and '看手机' not in cur_act and '回复消息' not in cur_act and '发来的消息' not in cur_act:
            st['prev_action'] = cur_act

        if st.get('current_location') == 'bedroom' and st.get('interacting_object_id') == 'obj_02':
            st['current_action'] = '坐在电脑桌前看你发来的消息'
            st['pose'] = 'sitting'
        elif st.get('current_location') == 'outside':
            # 外出时不粗暴瞬移回客厅绕过 finish_outing，保持在外面拿手机回消息（#74）
            st['interacting_object_id'] = 'inv_01'
            st['current_action'] = '在外面顺手拿出手机看你发来的消息'
            st['pose'] = 'standing'
        else:
            st['interacting_object_id'] = 'inv_01'
            st['current_action'] = '拿起手机看你发来的消息'
            st['pose'] = 'sitting'
        if st.get('sleep_mode'):
            st['sleep_mode'] = ''

        ts = _fmt_ts(now)
        meta['last_chat_ts'] = ts
        meta['last_updated'] = ts
        _atomic_write(_state_path(data_dir), state)
        return state


def pick_deep_target(data_dir, conf=None, kind='a', now=None):
    """供 solitary.py 调用：彻底取代抽象抽签，返回当前空间深度事件上下文。"""
    if not is_enabled(conf):
        return None
    now = now or datetime.now()
    with _LOCK:
        state = _load_unlocked(data_dir, now=now)
        st = state['status']
        # 深夜（1-6点）或午后，若当前刚好在看手机/放空，优先挑选可展开的目标
        loc = st.get('current_location', 'bedroom')
        obj_id = st.get('interacting_object_id', '')
        rk, obj = _find_object(state, obj_id)

        # 如果是夜间刷网时段且当前不在电脑桌/手机上，自然切到电脑桌或手机
        if kind == 'night' and (not obj or obj.get('trigger_mode') != 'web_surfing'):
            if random.random() < 0.7:
                loc = 'bedroom'
                rk, obj = _find_object(state, 'obj_02')
                if obj:
                    st['current_location'] = loc
                    st['interacting_object_id'] = obj['id']
                    st['current_action'] = '夜深了，坐在电脑桌前随便翻翻网页'
                    st['pose'] = 'sitting'
                    _atomic_write(_state_path(data_dir), state)

        if obj is None:
            rk, obj = _find_object(state, 'obj_01')

        room_name = ((state.get('rooms') or {}).get(rk or loc) or {}).get('name', '房间')
        final_rk = rk or loc
        tmode = obj.get('trigger_mode', 'daydream_or_associate') if obj else 'daydream_or_associate'
        hl = 'go_outside' if final_rk == 'outside' else ('item_memory' if tmode == 'item_memory' else '')
        return {
            'location': final_rk,
            'room_name': room_name,
            'object_id': obj.get('id', '') if obj else '',
            'object_name': obj.get('name', '') if obj else '',
            'trigger_mode': tmode,
            'can_message': bool(obj.get('can_message', False)) if obj else False,
            'highlight': hl,
            'origin': obj.get('origin', '') if obj else '',
            'current_action': st.get('current_action', ''),
            'mood': st.get('mood', '平静'),
            'energy': st.get('energy', 80),
            'hunger': st.get('hunger', 70),
            'wallet_balance': st.get('wallet_balance', 1000.0),
        }


def proactive_hint(data_dir, conf=None, include_timeline=False, now=None):
    """为主动搭话生成 1~2 行自然空间背景（晚安锚点可附今日空间流水与此刻微体感）。"""
    if not is_enabled(conf):
        return ''
    now = now or datetime.now()
    try:
        state = load_state(data_dir, now=now)
    except Exception:
        return ''
    st = state.get('status') or {}
    loc_key = st.get('current_location', 'bedroom')
    room_name = ((state.get('rooms') or {}).get(loc_key) or {}).get('name', loc_key)
    line = (
        '她此刻的空间状态：在%s（%s），精力%.0f、饱腹%.0f、心情%s。'
        % (room_name, st.get('current_action') or '待着',
           float(st.get('energy', 80)), float(st.get('hunger', 70)),
           st.get('mood') or '平静')
    )
    som_line = somatic_lines(data_dir, conf, tier='full', now=now)
    if som_line:
        line += '\n' + som_line
    if include_timeline:
        today = now.strftime('%Y-%m-%d')
        tl = [e for e in (state.get('daily_timeline') or []) if e.get('date') == today]
        if tl:
            recent = '；'.join('[%s]%s' % (e.get('ts', ''), e.get('text', '')) for e in tl[-4:])
            line += '\n今天她在小空间里的日常流水：%s（晚安时可自然提一句，不必全念）' % recent
    return line


def _read_state_readonly(data_dir):
    """纯只读加载 world_state.json：文件不存在或读取异常返回 None，绝不新建或落盘。"""
    path = _state_path(data_dir)
    with _LOCK:
        if not os.path.isfile(path):
            return None
        try:
            with open(path, 'r', encoding='utf-8') as f:
                raw = json.load(f)
            return raw if isinstance(raw, dict) else None
        except Exception:
            return None


def somatic_snapshot(data_dir, conf=None, now=None):
    """纯只读结构化查询当前微体感快照（过滤过期条目、三段平滑衰减、生理/气候偏差提示，绝不写盘）。"""
    enabled = somatic_enabled(conf)
    base_ret = {
        'enabled': enabled,
        'traces': [],
        'vitals_cues': [],
        'climate_cues': [],
        'summary': '',
        'full_text': '',
        'lite_text': '',
    }
    if not enabled:
        return base_ret
    now = now or datetime.now()
    state = _read_state_readonly(data_dir)
    if not isinstance(state, dict):
        return base_ret

    active_traces = []
    for t in (state.get('somatic_traces') or []):
        if not isinstance(t, dict):
            continue
        lbl = str(t.get('label') or '').strip()
        ttype = str(t.get('type') or '').strip()
        if not lbl and not ttype:
            continue
        ts_dt = _parse_ts(t.get('ts'))
        exp_dt = _parse_ts(t.get('expires_at'))
        if exp_dt is not None and now >= exp_dt:
            continue
        # 计算经过进度与平滑衰减阶段（时钟回拨按 elapsed=0 处理）
        if ts_dt is not None and exp_dt is not None and exp_dt > ts_dt:
            span_sec = max(60.0, (exp_dt - ts_dt).total_seconds())
            elapsed_sec = max(0.0, (now - ts_dt).total_seconds())
            progress = min(1.0, elapsed_sec / span_sec)
        else:
            progress = 0.0
        rem_ratio = round(max(0.0, 1.0 - progress), 3)
        if progress < 0.45:
            stage = 'fresh'
            rendered = lbl or ttype
        elif progress < 0.80:
            stage = 'fading'
            rendered = '%s（已经过了一阵，这股感觉淡下来了，只剩一点轻余韵）' % (lbl or ttype)
        else:
            stage = 'tail'
            rendered = '%s（隔了挺久，这股体感基本散得差不多了，快回到平常状态）' % (lbl or ttype)
        active_traces.append({
            'type': ttype,
            'label': lbl,
            'ts': str(t.get('ts') or ''),
            'expires_at': str(t.get('expires_at') or ''),
            'stage': stage,
            'remaining_ratio': rem_ratio,
            'rendered': rendered,
        })

    st = state.get('status') if isinstance(state.get('status'), dict) else {}
    energy = _safe_float(st.get('energy', 80.0), 80.0)
    hunger = _safe_float(st.get('hunger', 70.0), 70.0)
    clean = _safe_float(st.get('cleanliness', 85.0), 85.0)
    sleeping = bool(st.get('sleep_mode') in ('night', 'nap') or st.get('pose') == 'lying')
    loc = str(st.get('current_location') or 'bedroom')

    vitals_cues = []
    if not sleeping:
        if energy < 22.0:
            vitals_cues.append('困意很浓，反应有点慢半拍，想窝回床上歇着')
        elif energy < 38.0:
            vitals_cues.append('眼皮有点发沉、肩膀微微发紧，精神有些跟不上')
    if hunger < 25.0:
        vitals_cues.append('胃里空得明显，有点想找点热乎东西垫肚子')
    elif hunger < 45.0:
        vitals_cues.append('肚子里有点空落落的，微微泛起饥饿感')
    if clean < 50.0:
        vitals_cues.append('觉得身上有点黏腻不太清爽，想去洗漱冲个澡')

    climate_cues = []
    cli = _weather_climate_cue(data_dir, conf, now)
    if cli['snap']:
        if loc == 'outside':
            if cli['is_chill']:
                climate_cues.append('人此刻就在外头吹着风，身上有点凉丝丝的')
            elif cli['is_warm_sun']:
                climate_cues.append('此刻在外头晒着暖阳吹微风，身上挺舒坦')
        else:
            if cli['temp'] is not None and cli['temp'] <= 8.0:
                climate_cues.append('窗外偏冷（约 %d°C），呆在屋里反倒想揣手窝着' % int(round(cli['temp'])))
            elif cli['kind'] in ('rain', 'storm'):
                climate_cues.append('窗外正下着雨，空气微湿微凉，窝在屋里安静待着挺舒服')

    picked_full = []
    for item in reversed(active_traces):
        if item['rendered'] not in picked_full:
            picked_full.append(item['rendered'])
        if len(picked_full) >= 2:
            break
    if len(picked_full) < 2:
        for cue in (vitals_cues + climate_cues):
            if cue not in picked_full:
                picked_full.append(cue)
                break

    summary = '；'.join(picked_full)
    full_text = (
        '[此刻微体感] %s（仅自然融进语气与态度，不要刻意输出括号动作描写，除非对方主动带动作互动）' % summary
    ) if summary else ''
    first_lite = picked_full[0] if picked_full else ''
    lite_text = (
        '[此刻微体感] %s（仅自然融进语气，不输出括号动作描写）' % first_lite
    ) if first_lite else ''

    return {
        'enabled': True,
        'traces': active_traces,
        'vitals_cues': vitals_cues,
        'climate_cues': climate_cues,
        'summary': summary,
        'full_text': full_text,
        'lite_text': lite_text,
    }


def somatic_lines(data_dir, conf=None, tier='full', now=None):
    """纯只读分级渲染当前微体感：tier='full' 用于主对话/主动搭话，tier='lite' 用于独处放空。"""
    snap = somatic_snapshot(data_dir, conf=conf, now=now)
    if not snap.get('enabled'):
        return ''
    return snap.get('lite_text', '') if tier == 'lite' else snap.get('full_text', '')


def diary_somatic_hint(data_dir, date_str, conf=None, now=None):
    """纯只读为每日日记提取当日记录到或此刻活跃的微体感轨迹（无则返回空串）。"""
    if not somatic_enabled(conf) or not date_str:
        return ''
    state = _read_state_readonly(data_dir)
    if not isinstance(state, dict):
        return ''
    seen = []
    for t in (state.get('somatic_traces') or []):
        if not isinstance(t, dict):
            continue
        ts_str = str(t.get('ts') or '')
        lbl = str(t.get('label') or '').strip()
        if ts_str.startswith(date_str) and lbl and lbl not in seen:
            seen.append(lbl)
    if not seen:
        snap = somatic_snapshot(data_dir, conf=conf, now=now)
        if snap.get('summary'):
            seen.append(snap['summary'])
    return '；'.join(seen[-3:]) if seen else ''


def record_touch(data_dir, source, action='pat', conf=None, now=None):
    """跨端互动触碰写入（桌宠 chibi / 小屋 room / 聊天 chat）：
    - 支持 touch_afterglow（28m）与 guarded_ruffled（36m）；
    - 内置 60s 连戳 >= 6 次自动反转为 guarded_ruffled 与 90s daily_timeline 防抖合并。
    """
    if not somatic_enabled(conf):
        return {'ok': False, 'reason': 'disabled'}
    now = now or datetime.now()
    src = str(source or 'room').strip().lower()
    if src not in ('chibi', 'room', 'chat'):
        src = 'room'
    act = 'poke' if str(action or 'pat').strip().lower() == 'poke' else 'pat'

    with _LOCK:
        state = _load_unlocked(data_dir, now=now, advance_growth=False)
        meta = state.setdefault('meta', {})
        tt = meta.get('touch_track')
        if not isinstance(tt, dict):
            tt = {}
        recent_raw = tt.get('recent_ts') if isinstance(tt.get('recent_ts'), list) else []
        recent_kept = []
        for rts in recent_raw:
            dt = _parse_ts(rts)
            if dt is not None and 0.0 <= (now - dt).total_seconds() <= 60.0:
                recent_kept.append(_fmt_ts(dt))
        recent_kept.append(_fmt_ts(now))
        tt['recent_ts'] = recent_kept[-12:]

        flipped = (act == 'pat' and len(recent_kept) >= 6)
        if act == 'poke' or flipped:
            trace_type = 'guarded_ruffled'
            label = (
                '刚才被连着戳/逗了好几下，耳朵压着带点小防备'
                if flipped else '刚被捏耳朵/戳了一下，心里带点炸毛小防备'
            )
            ttl_hours = 36.0 / 60.0
            tl_text = '被连着戳烦了，哼了一声往旁边挪开半步' if flipped else '被他闹着戳了一下，有点微炸毛地瞪了他一眼'
        else:
            trace_type = 'touch_afterglow'
            label = (
                '刚刚被他隔着屏幕顺了顺头发，发梢还带着点暖意'
                if src == 'chat' else '刚刚在屋里被轻轻揉了揉脑袋，心底软了一小块'
            )
            ttl_hours = 28.0 / 60.0
            relieve_somatic_traces(state, 'comfort_or_feed', now)
            tl_text = '在桌宠窗被他轻轻揉了揉脑袋' if src == 'chibi' else (
                '在小屋里被他顺手摸了摸头' if src == 'room' else '聊天时被他顺手揉了揉脑袋'
            )

        _add_somatic_trace(state, trace_type, label, now, duration_hours=ttl_hours)

        last_tl_dt = _parse_ts(tt.get('last_timeline_ts'))
        tl_logged = False
        if last_tl_dt is None or abs((now - last_tl_dt).total_seconds()) >= 90.0 or flipped:
            _append_timeline(state, tl_text, now)
            tt['last_timeline_ts'] = _fmt_ts(now)
            tl_logged = True
        meta['touch_track'] = tt
        meta['last_updated'] = _fmt_ts(now)
        _atomic_write(_state_path(data_dir), state)
        return {
            'ok': True,
            'source': src,
            'action': act,
            'trace_type': trace_type,
            'label': label,
            'flipped_to_ruffled': flipped,
            'timeline_logged': tl_logged,
            'state': state,
        }


_TOUCH_NEG_RE = re.compile(r'不摸|别摸|没摸|不要摸|不戳|别戳|不捏|别捏|不抱|别抱')
_TOUCH_PAT_RE = re.compile(r'摸摸头|摸了摸|揉揉头|揉了揉|揉脑袋|顺顺毛|顺毛|抱一下|抱抱你|贴贴|蹭蹭')
_TOUCH_POKE_RE = re.compile(r'捏耳朵|揪耳朵|拽耳朵|捏尾巴|拽尾巴|弹脑门|弹额头|戳脸|戳了戳|挠痒痒|挠痒')
_TOUCH_REFUSE_REPLY_RE = re.compile(r'把手拿开|别碰我|走开|离我远点|少碰')


def maybe_record_chat_touch(data_dir, user_text, reply_text='', conf=None, now=None):
    """聊天后处理极轻 0 Token 触碰钩子：仅识别明确触碰词，不误伤日常闲聊。"""
    if not data_dir or not user_text or not somatic_enabled(conf):
        return None
    u = str(user_text or '')
    if _TOUCH_NEG_RE.search(u):
        return None
    if _TOUCH_POKE_RE.search(u):
        return record_touch(data_dir, 'chat', action='poke', conf=conf, now=now)
    if _TOUCH_PAT_RE.search(u):
        if reply_text and _TOUCH_REFUSE_REPLY_RE.search(str(reply_text)):
            return None
        return record_touch(data_dir, 'chat', action='pat', conf=conf, now=now)
    return None


def context_line(data_dir, conf=None, now=None):
    """返回极简 1 行空间状态快照。"""
    if not inject_in_chat(conf):
        return ''
    try:
        state = load_state(data_dir, now=now)
    except Exception:
        return ''
    st = state.get('status') or {}
    loc_key = st.get('current_location', 'bedroom')
    room_name = ((state.get('rooms') or {}).get(loc_key) or {}).get('name', loc_key)
    _, obj = _find_object(state, st.get('interacting_object_id'))
    obj_name = obj.get('name', '') if obj else ''
    prev_act = (st.get('prev_action') or '').strip()
    inv_parts = [
        '%s×%s' % (it.get('name'), it.get('count', 1))
        for it in (state.get('inventory') or [])[:6]
        if int(it.get('count', 0)) > 0
    ]
    parts = [
        '[空间状态] 当前在「%s」%s' % (room_name, ('（%s）' % obj_name) if obj_name else ''),
        '动作：%s' % (st.get('current_action') or '待着'),
    ]
    if prev_act:
        parts.append('刚被打断前：%s' % prev_act)
    parts.append('精力%.0f 饱腹%.0f 清洁%.0f 零花钱%.1f' % (
        float(st.get('energy', 80)),
        float(st.get('hunger', 70)),
        float(st.get('cleanliness', 85)),
        float(st.get('wallet_balance', 0)),
    ))
    if inv_parts:
        parts.append('随身/库存：%s' % '、'.join(inv_parts))
    return '｜'.join(parts)


_TIMELINE_NOISE_RE = re.compile(r'^(?:顺手摸出手机看了看|拿起手机看你发来的消息|坐在电脑桌前看你发来的消息)$')


def timeline_context_line(data_dir, conf=None, now=None, limit=4):
    """提取今日最近 3~4 条带时间点的空间动线（过滤纯摸手机噪音，轻量不膨胀 Token）。"""
    if not inject_in_chat(conf):
        return ''
    now = now or datetime.now()
    try:
        state = load_state(data_dir, now=now)
    except Exception:
        return ''
    today = now.strftime('%Y-%m-%d')
    raw_tl = [
        e for e in (state.get('daily_timeline') or [])
        if isinstance(e, dict) and str(e.get('date') or '') == today and str(e.get('text') or '').strip()
    ]
    if not raw_tl:
        return ''
    meaningful = [e for e in raw_tl if not _TIMELINE_NOISE_RE.match(str(e.get('text') or '').strip())]
    picked = (meaningful or raw_tl)[-max(1, int(limit)):]
    segs = []
    for e in picked:
        ts = str(e.get('ts') or '').strip()[:5]
        txt = re.sub(r'\s+', ' ', str(e.get('text') or '').strip())
        if len(txt) > 32:
            txt = txt[:31].rstrip('，、：,:…') + '…'
        segs.append(('%s %s' % (ts, txt)) if ts else txt)
    return ('[刚才动线] ' + ' → '.join(segs)) if segs else ''


def live_state_block(data_dir, conf=None, now=None):
    """拼装置于 System Prompt 最末尾的高权重实时空间块（此刻位置 + 微体感 + 最近动线 + 庭院邮箱 + 约定 + 防穿帮强约束）。"""
    if not inject_in_chat(conf):
        return ''
    now = now or datetime.now()
    lines = []
    sp_line = context_line(data_dir, conf, now=now)
    if sp_line:
        lines.append(sp_line)
    som_line = somatic_lines(data_dir, conf, tier='full', now=now)
    if som_line:
        lines.append(som_line)
    tl_line = timeline_context_line(data_dir, conf, now=now, limit=4)
    if tl_line:
        lines.append(tl_line)
    cy_line = courtyard_context_line(data_dir, conf, now=now)
    if cy_line:
        lines.append(cy_line)
    tk_line = tasks_context_line(data_dir, conf, now=now)
    if tk_line:
        lines.append(tk_line)
    if not lines:
        return ''
    lines.append(
        '以上是你此刻真实所在的位置和刚才做过的事；如果聊天记录里是几小时前的旧对话，'
        '或对方顺着旧约定问“我来外边找你/去看你钓鱼”，必须以你此刻真实位置为准'
        '（人在屋里就如实说自己还在屋里或刚准备出门），绝不要顺着话头假装已经在外边穿帮。'
    )
    return '# 【此刻真实空间状态】\n' + '\n'.join(lines)


def _next_id(prefix, existing_ids):
    idx = 1
    while ('%s_%02d' % (prefix, idx)) in existing_ids:
        idx += 1
    return '%s_%02d' % (prefix, idx)


_DELIVERY_CUE_RE = re.compile(r'外卖|送餐|叫餐|点外卖|点份|点个|点杯|点碗|骑手|配送')
_HOME_FOOD_RE = re.compile(r'冰箱|背包|库存|家里|泡茶|泡杯|自己煮|自己做')


def apply_state_update(data_dir, payload, conf=None, now=None, context_text=''):
    """硬性校验并应用模型输出的 state_update（dict 或 JSON 字符串）。"""
    if not is_enabled(conf) or not payload:
        return False
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except Exception:
            return False
    if not isinstance(payload, dict):
        return False

    now = now or datetime.now()
    with _LOCK:
        state = _load_unlocked(data_dir, now=now)
        st = state['status']
        rooms = state['rooms']
        changed = False
        prop_event = None
        highlight = ''
        new_furniture = None

        # 1) 移动位置
        loc = str(payload.get('location') or '').strip()
        if loc and loc in rooms:
            st['current_location'] = loc
            changed = True

        # 2) 切换交互对象
        obj_id = str(payload.get('object_id') or '').strip()
        if obj_id:
            rk, obj = _find_object(state, obj_id)
            if obj is not None:
                st['interacting_object_id'] = obj_id
                if rk:
                    st['current_location'] = rk
                changed = True

        # 3) 动作描述与情绪
        act = str(payload.get('action') or '').strip()[:60]
        if act:
            st['current_action'] = act
            _append_timeline(state, act, now)
            changed = True

        mood = str(payload.get('mood') or '').strip()[:16]
        if mood:
            st['mood'] = mood
            changed = True

        # 4) 消耗背包食物（先精确匹配，再做子串兜底）
        consume_name = str(payload.get('consume') or '').strip()
        if consume_name:
            foods_avail = [
                it for it in (state.get('inventory') or [])
                if it.get('category') == 'food' and int(it.get('count', 0)) > 0
            ]
            target_food = next((it for it in foods_avail if it.get('name') == consume_name), None)
            if target_food is None:
                target_food = next(
                    (it for it in foods_avail
                     if consume_name in (it.get('name') or '') or (it.get('name') or '') in consume_name),
                    None,
                )
            if target_food is not None:
                real_name = target_food.get('name') or consume_name
                _consume_food(state, target_food, now)
                prop_event = {
                    'item_name': real_name,
                    'category': 'food',
                    'pet_effect': 'eat_bounce',
                }
                highlight = 'consume_item'
                changed = True

        # 4.5) 优先结算收到用户转的零花钱（add_money），避免同轮先 buy 后加钱误判余额不足（#96）
        add_money = _safe_float(payload.get('add_money'), 0.0)
        if 0.0 < add_money <= 10000.0:
            op_key = 'money:%.0f' % add_money
            # 仅做 15 秒短窗口防同轮双写，避免用户几分钟内连发同金额被误吞
            if not _is_recent_op(state, op_key, now, window_min=0.25):
                st['wallet_balance'] = round(_safe_float(st.get('wallet_balance', 0.0), 0.0) + add_money, 2)
                _append_timeline(state, '收到了他转的%.0f块零花钱' % add_money, now)
                _record_recent_op(state, op_key, now)
                changed = True

        # 5) 购买或获赠物品（支持单个 dict 或 list[dict] 单轮最多 4 件；智能分类纠偏；外卖 / 送礼 / 网购统一走庭院小邮箱闭环）
        new_furnitures = []
        raw_buys = []
        for field_key in ('buy', 'acquire'):
            val = payload.get(field_key)
            if isinstance(val, dict):
                raw_buys.append((field_key, val))
            elif isinstance(val, list):
                for entry in val:
                    if isinstance(entry, dict):
                        raw_buys.append((field_key, entry))
        for field_key, buy in raw_buys[:4]:
            if not str(buy.get('name') or '').strip():
                continue
            item_name = str(buy.get('name')).strip()[:24]
            raw_cat = str(buy.get('category') or ('item' if field_key == 'acquire' else 'food')).strip()
            cat = _infer_item_category(state, item_name, raw_cat)
            cost = _safe_float(buy.get('cost', 0), 0.0, lo=0.0, hi=100000.0)
            is_gift = bool(buy.get('gift', False)) or (field_key == 'acquire' and cost == 0.0)
            eat_now = bool(buy.get('eat_now', False) or payload.get('eat_now', False))
            is_online_order = bool(buy.get('online_order', payload.get('online_order', False)))
            raw_delivery = buy.get('delivery', payload.get('delivery', None))
            if raw_delivery is True:
                is_delivery = True
            elif raw_delivery is False:
                is_delivery = False
            else:
                cue_hay = '%s %s' % (str(context_text or ''), str(payload.get('action') or ''))
                is_delivery = bool(
                    cat == 'food' and not is_gift
                    and _DELIVERY_CUE_RE.search(cue_hay)
                    and not _HOME_FOOD_RE.search(cue_hay)
                )
            op_key = 'buy:%s' % item_name
            cur_wallet = _safe_float(st.get('wallet_balance', 0), 0.0)
            if not _is_recent_op(state, op_key, now, window_min=10) and (
                    is_gift or cur_wallet >= cost):
                if not is_gift and cost > 0:
                    st['wallet_balance'] = round(max(0.0, cur_wallet - cost), 2)
                if is_gift:
                    # 聊天送礼：通过拒绝闸门后统一投递进庭院小邮箱待取，禁止把家具放进 outside（#96）
                    pref_room = str(buy.get('room') or buy.get('target_room') or 'living_room')
                    target_room = _pick_room_for_decor(rooms, pref_room) or (
                        'living_room' if 'living_room' in rooms else 'bedroom'
                    )
                    gift_data = {
                        'name': item_name,
                        'category': cat,
                        'target_room': target_room,
                        'source': 'gift',
                    }
                    if cat == 'seed_flower':
                        fspec = _resolve_or_register_item(state, 'flowers', item_name, hints=buy)
                        gift_data['flower_id'] = fspec['flower_id']
                        item_name = fspec['name']
                        gift_data['name'] = item_name
                    elif cat == 'seed_crop':
                        cspec = _resolve_or_register_item(state, 'crops', item_name, hints=buy)
                        gift_data['crop_id'] = cspec['crop_id']
                        item_name = cspec['name']
                        gift_data['name'] = item_name
                    elif cat == 'fish_fry':
                        fispec = _resolve_or_register_item(state, 'fish', item_name, hints=buy)
                        gift_data['fish_id'] = fispec['fish_id']
                        item_name = fispec['name']
                        gift_data['name'] = item_name
                    _deliver_to_mailbox(
                        state, 'gift', item_name, now, prepaid=True,
                        item_data=gift_data,
                        note='他送的礼物',
                    )
                    _append_timeline(state, '他送的%s已经投递到门口小邮箱了，待会去取' % item_name, now)
                    _record_recent_op(state, op_key, now)
                    prop_event = {
                        'item_name': item_name,
                        'category': cat,
                        'pet_effect': 'gentle_bob',
                    }
                    highlight = 'purchase_item'
                    if cat in ('decoration', 'furniture'):
                        nf_item = {
                            'name': item_name,
                            'category': cat,
                            'source': 'gift',
                            'target_room': target_room,
                            'predraw_only': True,
                        }
                        new_furnitures.append(nf_item)
                        if new_furniture is None:
                            new_furniture = nf_item
                    changed = True
                elif is_delivery and cat == 'food':
                    wait_txt = '刚下单点了%s，正在等外卖送到门口邮箱' % item_name
                    st['current_action'] = wait_txt
                    _append_timeline(state, wait_txt, now)
                    delay_min = random.randint(25, 35)
                    _add_pending_in_state(state, {
                        'action': '外卖%s送到门口小邮箱' % item_name,
                        'kind': 'meal',
                        'mode': 'scheduled',
                        'delay_minutes': delay_min,
                        'location': 'courtyard',
                        'prepaid': True,
                        'item': {
                            'name': item_name,
                            'category': 'food',
                            'cost': 0.0,
                            'paid_cost': cost,
                            'prepaid': True,
                        },
                    }, now)
                    _record_recent_op(state, op_key, now)
                    prop_event = {
                        'item_name': item_name,
                        'category': 'food',
                        'pet_effect': 'gentle_bob',
                    }
                    highlight = 'order_delivery'
                    changed = True
                elif is_online_order or cat in ('decoration', 'furniture', 'seed_crop', 'seed_flower', 'fish_fry'):
                    # 线上网购：禁止家具/摆件落入 outside，校验目标房间（#96）
                    pref_room = str(buy.get('room') or buy.get('target_room') or 'living_room')
                    target_room = _pick_room_for_decor(rooms, pref_room) or (
                        'living_room' if 'living_room' in rooms else 'bedroom'
                    )
                    delay_min = random.randint(60, 180)
                    ord_item = {
                        'name': item_name,
                        'category': cat,
                        'cost': 0.0,
                        'paid_cost': cost,
                        'prepaid': True,
                        'target_room': target_room,
                        'source': 'self_bought',
                    }
                    if cat == 'seed_flower':
                        fspec = _resolve_or_register_item(state, 'flowers', item_name, hints=buy)
                        ord_item['flower_id'] = fspec['flower_id']
                        item_name = fspec['name']
                        ord_item['name'] = item_name
                    elif cat == 'seed_crop':
                        cspec = _resolve_or_register_item(state, 'crops', item_name, hints=buy)
                        ord_item['crop_id'] = cspec['crop_id']
                        item_name = cspec['name']
                        ord_item['name'] = item_name
                    elif cat == 'fish_fry':
                        fispec = _resolve_or_register_item(state, 'fish', item_name, hints=buy)
                        ord_item['fish_id'] = fispec['fish_id']
                        item_name = fispec['name']
                        ord_item['name'] = item_name
                    _add_pending_in_state(state, {
                        'action': '网购的%s快递到了门口邮箱' % item_name,
                        'kind': 'online_order',
                        'mode': 'scheduled',
                        'delay_minutes': delay_min,
                        'location': 'courtyard',
                        'prepaid': True,
                        'item': ord_item,
                    }, now)
                    _append_timeline(state, '网购下单了%s，等快递送到门口小邮箱' % item_name, now)
                    _record_recent_op(state, op_key, now)
                    prop_event = {
                        'item_name': item_name,
                        'category': cat,
                        'pet_effect': 'gentle_bob',
                    }
                    highlight = 'purchase_item'
                    if cat in ('decoration', 'furniture'):
                        nf_item = {
                            'name': item_name,
                            'category': cat,
                            'source': 'self_bought',
                            'target_room': target_room,
                            'predraw_only': True,
                        }
                        new_furnitures.append(nf_item)
                        if new_furniture is None:
                            new_furniture = nf_item
                    changed = True
                else:
                    inv = state.setdefault('inventory', [])
                    matched = next((i for i in inv if i.get('name') == item_name), None)
                    if matched:
                        matched['count'] = int(matched.get('count', 0)) + 1
                        added_item = matched
                    else:
                        inv_ids = {i.get('id') for i in inv}
                        added_item = {
                            'id': _next_id('inv', inv_ids),
                            'name': item_name,
                            'category': 'food' if cat == 'food' else 'item',
                            'effect': {'hunger': 24, 'mood': 8} if cat == 'food' else {},
                            'count': 1,
                            'origin': '自己买的',
                        }
                        inv.append(added_item)
                    if cost > 0:
                        _append_timeline(state, '花%.0f块买了%s' % (cost, item_name), now)
                    else:
                        _append_timeline(state, '买了个%s' % item_name, now)
                    _record_recent_op(state, op_key, now)
                    if eat_now and cat == 'food':
                        _consume_food(state, added_item, now)
                        prop_event = {
                            'item_name': item_name,
                            'category': 'food',
                            'pet_effect': 'eat_bounce',
                        }
                        highlight = 'consume_item'
                    else:
                        prop_event = {
                            'item_name': item_name,
                            'category': 'food' if cat == 'food' else 'item',
                            'pet_effect': 'gentle_bob',
                        }
                        highlight = 'purchase_item'
                    changed = True

        # 5.5) 聊天触发庭院种菜/种花/养鱼/浇水/喂鱼（兼容单个 dict 与 list[dict]，最多 4 项，走活图鉴绝不硬兜底）
        raw_cy_reqs = []
        cy_raw_val = payload.get('courtyard_action')
        if isinstance(cy_raw_val, dict):
            raw_cy_reqs.append(cy_raw_val)
        elif isinstance(cy_raw_val, list):
            raw_cy_reqs.extend(x for x in cy_raw_val if isinstance(x, dict))
        cy = _ensure_courtyard_schema(state)
        for cy_req in raw_cy_reqs[:4]:
            if not str(cy_req.get('type') or '').strip():
                continue
            cy_type = str(cy_req.get('type')).strip().lower()
            cy_name = str(cy_req.get('name') or '').strip()
            if cy_type == 'plant_crop':
                spec = _resolve_or_register_item(state, 'crops', cy_name, hints=cy_req)
                pidx = _plant_crop_in_state(state, spec, now, charge_wallet=True)
                if pidx is not None:
                    st['current_location'] = 'courtyard'
                    st['interacting_object_id'] = 'obj_11'
                    st['pose'] = 'standing'
                    st['current_action'] = '去小庭院菜地 #%d 种下了%s' % (pidx + 1, spec['name'])
                    _append_timeline(state, st['current_action'], now)
                    prop_event = {'item_name': spec['name'], 'category': 'item', 'pet_effect': 'gentle_bob'}
                    changed = True
            elif cy_type == 'plant_flower':
                spec = _resolve_or_register_item(state, 'flowers', cy_name, hints=cy_req)
                fidx = _plant_flower_in_state(state, spec, now, charge_wallet=True)
                if fidx is not None:
                    side = '左花坛' if fidx == 0 else '右花坛'
                    st['current_location'] = 'courtyard'
                    st['interacting_object_id'] = 'obj_12'
                    st['pose'] = 'standing'
                    st['current_action'] = '在庭院门口的%s种下了%s' % (side, spec['name'])
                    _append_timeline(state, st['current_action'], now)
                    prop_event = {'item_name': spec['name'], 'category': 'item', 'pet_effect': 'gentle_bob'}
                    changed = True
            elif cy_type == 'add_fish':
                spec = _resolve_or_register_item(state, 'fish', cy_name, hints=cy_req)
                if _add_fish_in_state(state, spec, now, charge_wallet=True) is not None:
                    st['current_location'] = 'courtyard'
                    st['interacting_object_id'] = 'obj_13'
                    st['pose'] = 'standing'
                    st['current_action'] = '往庭院小水塘里放了条%s' % spec['name']
                    _append_timeline(state, st['current_action'], now)
                    prop_event = {'item_name': spec['name'], 'category': 'item', 'pet_effect': 'gentle_bob'}
                    changed = True
            elif cy_type == 'water':
                for pl in cy['plots']:
                    if isinstance(pl, dict):
                        pl['watered_at'] = _fmt_ts(now)
                st['current_location'] = 'courtyard'
                st['interacting_object_id'] = 'obj_11'
                st['current_action'] = '去小庭院给菜地挨个浇了水'
                _append_timeline(state, st['current_action'], now)
                changed = True
            elif cy_type == 'feed_fish':
                cy['pond']['last_fed_at'] = _fmt_ts(now)
                st['current_location'] = 'courtyard'
                st['interacting_object_id'] = 'obj_13'
                st['current_action'] = '去小水塘边喂了会儿鱼'
                _append_timeline(state, st['current_action'], now)
                changed = True

        # 6) 取消已挂起的约定任务（cancel_task；add_money 已前置至 4.5 优先结算）
        cancel_kw = str(payload.get('cancel_task') or '').strip()
        if cancel_kw:
            if _cancel_pending_in_state(state, cancel_kw, now) > 0:
                changed = True

        # 8) 新增定时/看心情约定任务（同时兼容单条 task 与连环 tasks 数组，合并去重上限 3 条）
        raw_specs = []
        if isinstance(payload.get('task'), dict) and str(payload['task'].get('action') or '').strip():
            raw_specs.append(dict(payload['task']))
        if isinstance(payload.get('tasks'), list):
            for ts_item in payload['tasks']:
                if isinstance(ts_item, dict) and str(ts_item.get('action') or '').strip():
                    raw_specs.append(dict(ts_item))
        if raw_specs:
            # 合并去重（防模型同时吐出 task 与 tasks 导致同条重复入队），总上限 3 条
            merged_specs = []
            for sp in raw_specs:
                act_s = str(sp.get('action') or '').strip()
                if any(
                    str(m.get('action') or '').strip() == act_s
                    or _shared_bigrams(m.get('action') or '', act_s) >= 3
                    for m in merged_specs
                ):
                    continue
                merged_specs.append(sp)
                if len(merged_specs) >= 3:
                    break
            prev_earliest_dt = None
            for idx_sp, sp in enumerate(merged_specs):
                if (idx_sp > 0 and prev_earliest_dt is not None
                        and not sp.get('run_at') and not sp.get('earliest_at')
                        and sp.get('days_ahead') is None and sp.get('delay_minutes') is None):
                    sp['earliest_at'] = _fmt_ts(prev_earliest_dt + timedelta(minutes=15))
                added_tk = _add_pending_in_state(state, sp, now)
                if added_tk:
                    changed = True
                    prev_earliest_dt = _parse_ts(added_tk.get('earliest_at') or added_tk.get('run_at'))

        if changed:
            _clamp_vitals(st)
            state['meta']['last_updated'] = _fmt_ts(now)
            _atomic_write(_state_path(data_dir), state)
            out_res = {'changed': True, 'prop': prop_event, 'highlight': highlight}
            if new_furniture:
                out_res['new_furniture'] = new_furniture
            if new_furnitures:
                out_res['new_furnitures'] = new_furnitures
            return out_res
        return False


def _is_recent_op(state, key, now, window_min=10):
    ops = (state.get('meta') or {}).get('recent_ops') or []
    for op in ops:
        if op.get('key') == key:
            dt = _parse_ts(op.get('ts'))
            if dt is not None and (now - dt).total_seconds() < window_min * 60:
                return True
    return False


def _record_recent_op(state, key, now):
    meta = state.setdefault('meta', {})
    ops = list(meta.get('recent_ops') or [])
    ops = [op for op in ops if _parse_ts(op.get('ts')) and (now - _parse_ts(op.get('ts'))).total_seconds() < 3600]
    ops.append({'key': key, 'ts': _fmt_ts(now)})
    meta['recent_ops'] = ops[-12:]


def _shared_bigrams(a, b):
    a = re.sub(r'\s+', '', str(a or ''))
    b = re.sub(r'\s+', '', str(b or ''))
    if len(a) < 2 or len(b) < 2:
        return 0
    sa = {a[i:i + 2] for i in range(len(a) - 1)}
    sb = {b[i:i + 2] for i in range(len(b) - 1)}
    return len(sa & sb)


def _compute_task_window(spec, now):
    """计算 pending_tasks 的 earliest_at / run_at / expires_at（过期一律相对目标时间）。"""
    mode = str(spec.get('mode') or 'mood_driven').strip().lower()
    if mode not in ('scheduled', 'mood_driven'):
        mode = 'mood_driven'
    kind = str(spec.get('kind') or 'general').strip().lower()
    if kind not in ('meal', 'routine', 'outing', 'online_order', 'general'):
        kind = 'general'
    is_prepaid = bool(spec.get('prepaid') or (isinstance(spec.get('item'), dict) and spec['item'].get('prepaid')))

    max_future = now + timedelta(days=14)
    if mode == 'scheduled':
        run_dt = _parse_ts(spec.get('run_at'))
        if run_dt is None:
            delay_m = spec.get('delay_minutes')
            days_ahead = spec.get('days_ahead')
            target_h = spec.get('target_hour')
            if delay_m is not None:
                try:
                    run_dt = now + timedelta(minutes=max(1.0, float(delay_m)))
                except (TypeError, ValueError):
                    run_dt = None
            elif days_ahead is not None or target_h is not None:
                try:
                    da = max(0, min(14, int(days_ahead or 0)))
                    th = int(target_h if target_h is not None else 10)
                    th = max(0, min(23, th))
                    tm = max(0, min(59, int(spec.get('target_minute') or 0)))
                    run_dt = (now + timedelta(days=da)).replace(hour=th, minute=tm, second=0, microsecond=0)
                    if run_dt <= now and da == 0:
                        run_dt = run_dt + timedelta(days=1)
                except (TypeError, ValueError):
                    run_dt = None
        if run_dt is None:
            run_dt = now + timedelta(minutes=30)
        if run_dt > max_future:
            run_dt = max_future
        earliest_dt = run_dt
        exp_dt = _parse_ts(spec.get('expires_at'))
        if exp_dt is None or exp_dt <= run_dt:
            if is_prepaid or kind == 'online_order':
                # 已付款外卖/网购快递永不中途作废，延迟到点也会安全投递进邮箱
                exp_dt = run_dt + timedelta(days=30)
            elif kind == 'routine':
                exp_dt = run_dt + timedelta(minutes=90)
            elif kind == 'meal':
                exp_dt = run_dt + timedelta(hours=2)
            else:
                eod = run_dt.replace(hour=22, minute=0, second=0, microsecond=0)
                exp_dt = max(run_dt + timedelta(hours=6), eod)
        return mode, kind, _fmt_ts(run_dt), _fmt_ts(earliest_dt), _fmt_ts(exp_dt)

    # mood_driven
    earliest_dt = _parse_ts(spec.get('earliest_at'))
    exp_dt = _parse_ts(spec.get('expires_at'))
    days_ahead = spec.get('days_ahead')
    try:
        da = int(days_ahead) if days_ahead is not None else 0
    except (TypeError, ValueError):
        da = 0
    da = max(0, min(14, da))

    if earliest_dt is None:
        if da >= 2:
            earliest_dt = (now + timedelta(days=da)).replace(hour=9, minute=0, second=0, microsecond=0)
        elif da == 1:
            earliest_dt = (now + timedelta(days=1)).replace(hour=9, minute=0, second=0, microsecond=0)
        else:
            earliest_dt = now + timedelta(minutes=20)
    if earliest_dt > max_future:
        earliest_dt = max_future

    if exp_dt is None or exp_dt <= earliest_dt:
        if da >= 2:
            exp_dt = (now + timedelta(days=max(7, da + 3))).replace(hour=22, minute=0, second=0, microsecond=0)
        elif da == 1:
            exp_dt = earliest_dt.replace(hour=22, minute=0, second=0, microsecond=0)
        else:
            if now.hour > 21 or (now.hour == 21 and now.minute >= 30):
                exp_dt = (now + timedelta(days=1)).replace(hour=22, minute=0, second=0, microsecond=0)
            else:
                exp_dt = now + timedelta(hours=12)
    # 链式/延迟任务保护：expires_at 至少晚于 earliest_at + 2h，杜绝出生即过期（#96）
    min_exp = earliest_dt + timedelta(hours=2)
    if exp_dt < min_exp:
        exp_dt = min_exp
    return mode, kind, '', _fmt_ts(earliest_dt), _fmt_ts(exp_dt)


def _add_pending_in_state(state, spec, now):
    action = str(spec.get('action') or '').strip()[:60]
    if not action:
        return None
    mode, kind, run_at, earliest_at, expires_at = _compute_task_window(spec, now)
    item = spec.get('item') if isinstance(spec.get('item'), dict) else None
    prepaid = bool(spec.get('prepaid') or (isinstance(item, dict) and item.get('prepaid')))
    clean_item = None
    if item and str(item.get('name') or '').strip():
        clean_item = {
            'name': str(item['name']).strip()[:24],
            'category': str(item.get('category') or ('food' if kind == 'meal' else 'item')).strip(),
            'cost': 0.0 if prepaid else _safe_float(item.get('cost', 0), 0.0, lo=0.0, hi=100000.0),
            'prepaid': prepaid,
        }
        if prepaid and item.get('paid_cost') is not None:
            clean_item['paid_cost'] = _safe_float(item.get('paid_cost'), 0.0, lo=0.0, hi=100000.0)
        for extra_k in ('target_room', 'room', 'source', 'crop_id', 'flower_id', 'fish_id'):
            if item.get(extra_k):
                clean_item[extra_k] = str(item.get(extra_k)).strip()[:24]
    task = {
        'id': 'tsk_%s_%04d' % (now.strftime('%Y%m%d_%H%M%S'), random.randint(1000, 9999)),
        'action': action,
        'kind': kind,
        'mode': mode,
        'prepaid': prepaid,
        'location': str(spec.get('location') or '').strip(),
        'place': str(spec.get('place') or '').strip()[:24],
        'item': clean_item,
        'consume': str(spec.get('consume') or '').strip()[:24],
        'run_at': run_at,
        'earliest_at': earliest_at,
        'expires_at': expires_at,
        'created_at': _fmt_ts(now),
    }
    tasks = list(state.get('pending_tasks') or [])
    # 同类重复约定覆盖/去重（关键护栏：严禁后续普通约定静默覆盖已付款的 prepaid 外卖单）
    deduped = []
    for t in tasks:
        t_prepaid = bool(t.get('prepaid') or ((t.get('item') or {}).get('prepaid')))
        t_act = str(t.get('action') or '')
        t_item = ((t.get('item') or {}).get('name') or '')
        n_item = ((clean_item or {}).get('name') or '')
        same_item = bool(t_item and n_item and t_item == n_item)
        if t_prepaid:
            if prepaid and same_item:
                continue
            deduped.append(t)
            continue
        same_act = (t_act == action or action in t_act or t_act in action or _shared_bigrams(t_act, action) >= 2)
        if same_item or (t.get('kind') == kind and same_act):
            continue
        deduped.append(t)
    deduped.append(task)
    # 队列超 15 条截断时优先保护全部 prepaid: true 订单不被截断丢弃（#73）
    if len(deduped) > 15:
        prepaid_tks = [t for t in deduped if t.get('prepaid') or ((t.get('item') or {}).get('prepaid'))]
        normal_tks = [t for t in deduped if not (t.get('prepaid') or ((t.get('item') or {}).get('prepaid')))]
        keep_n = max(0, 15 - len(prepaid_tks))
        keep_ids = {id(t) for t in prepaid_tks} | {id(t) for t in (normal_tks[-keep_n:] if keep_n > 0 else [])}
        deduped = [t for t in deduped if id(t) in keep_ids]
    state['pending_tasks'] = deduped
    label = ('定时 %s' % run_at[5:16]) if mode == 'scheduled' and run_at else '看心情安排'
    _append_timeline(state, '记下了约定：%s（%s）' % (action, label), now)
    return task


def _cancel_pending_in_state(state, keyword, now):
    """取消待兑现约定：严禁二字模糊匹配误删 prepaid 预付单；精确取消预付单时必须原路退回 paid_cost（#73）。"""
    kw = str(keyword or '').strip()
    if not kw:
        return 0
    tasks = list(state.get('pending_tasks') or [])
    if not tasks:
        return 0
    st = state.get('status') or {}
    kept = []
    removed = []
    for t in tasks:
        t_prepaid = bool(t.get('prepaid') or ((t.get('item') or {}).get('prepaid')))
        act_str = str(t.get('action') or '')
        item_obj = t.get('item') if isinstance(t.get('item'), dict) else {}
        item_name = str(item_obj.get('name') or '').strip()
        if t_prepaid:
            # 预付单绝不响应模糊二字重叠或通配符，仅响应精确商品名/精确动作取消
            hit = bool(
                (item_name and (kw == item_name or item_name in kw))
                or (act_str and kw == act_str)
            )
        else:
            hay = '%s %s %s' % (act_str, t.get('place') or '', item_name)
            hit = (kw in ('*', 'all', '全部') or kw in hay or any(
                w in hay for w in re.split(r'[\s,，、]+', kw) if len(w) >= 2
            ) or _shared_bigrams(kw, hay) >= 2)
        if hit:
            if t_prepaid:
                refund = _safe_float(item_obj.get('paid_cost'), 0.0, lo=0.0, hi=100000.0)
                if refund > 0.0:
                    st['wallet_balance'] = round(_safe_float(st.get('wallet_balance', 0.0), 0.0) + refund, 2)
                    _append_timeline(state, '取消预付订单「%s」，退回%.0f块' % (item_name or act_str, refund), now)
            removed.append(t)
        else:
            kept.append(t)
    if removed:
        state['pending_tasks'] = kept
        for t in removed[:2]:
            _append_timeline(state, '取消了之前的约定：%s' % t.get('action', ''), now)
    return len(removed)


def add_pending_task(data_dir, task_spec, conf=None, now=None):
    """添加一条待兑现的空间约定任务（支持立即外的所有定时/跨天/看心情任务）。"""
    if not is_enabled(conf) or not isinstance(task_spec, dict):
        return None
    now = now or datetime.now()
    with _LOCK:
        state = _load_unlocked(data_dir, now=now)
        task = _add_pending_in_state(state, task_spec, now)
        if task:
            state['meta']['last_updated'] = _fmt_ts(now)
            _atomic_write(_state_path(data_dir), state)
        return task


def cancel_pending_task(data_dir, keyword, conf=None, now=None):
    """按关键词取消匹配的待兑现约定，返回移除条数。"""
    if not is_enabled(conf) or not keyword:
        return 0
    now = now or datetime.now()
    with _LOCK:
        state = _load_unlocked(data_dir, now=now)
        n = _cancel_pending_in_state(state, keyword, now)
        if n > 0:
            state['meta']['last_updated'] = _fmt_ts(now)
            _atomic_write(_state_path(data_dir), state)
        return n


def _is_bad_weather(data_dir, conf, now=None):
    """读取 weather.py 本地缓存判断是否雨雪雷暴（纯本地零网络）。"""
    try:
        from . import weather as weather_mod
        snap = weather_mod._fresh_cached_snap(data_dir, conf=conf, now=now)
        if isinstance(snap, dict):
            desc = str(snap.get('desc') or snap.get('cond') or '')
            return any(k in desc for k in ('雨', '雪', '雷', '暴'))
    except Exception:
        pass
    return False


def tick_pending_tasks(data_dir, conf=None, now=None, force_mood=False):
    """分钟级轻量巡检 pending_tasks：清理超时任务、准点兑现 scheduled、择机兑现 mood_driven。
    返回 {'executed': task, 'prop': prop_event, 'space_event': space_event} 或 None。"""
    if not is_enabled(conf):
        return None
    now = now or datetime.now()
    with _LOCK:
        state = _load_unlocked(data_dir, now=now)
        tasks = list(state.get('pending_tasks') or [])
        if not tasks:
            return None

        # 1) 清理已过期任务（严格基于 expires_at；若定时任务正被 activity_until/睡眠锁顺延，自动延展过期窗防误杀）
        st = state['status']
        sleep_mode = str(st.get('sleep_mode') or '')
        pose = str(st.get('pose') or '')
        cur_loc = str(st.get('current_location') or 'bedroom')
        cur_act = str(st.get('current_action') or '')
        until_dt = _parse_ts(st.get('activity_until'))
        lock_active = (
            (until_dt is not None and now < until_dt)
            or (sleep_mode == 'night')
            or (st.get('activity_kind') == 'playing_game')
        )
        valid = []
        pruned = False
        for t in tasks:
            exp = _parse_ts(t.get('expires_at'))
            if exp is not None and now > exp:
                earliest_t = _parse_ts(t.get('earliest_at'))
                if lock_active and (t.get('mode') == 'scheduled') and (earliest_t is None or now >= earliest_t):
                    ext_base = until_dt if (until_dt is not None and until_dt > now) else now
                    t['expires_at'] = _fmt_ts(ext_base + timedelta(minutes=30))
                    pruned = True
                    valid.append(t)
                    continue
                pruned = True
                continue
            valid.append(t)

        in_protected_state = (
            sleep_mode in ('night', 'nap')
            or pose in ('lying', 'busy_clean')
            or cur_loc == 'outside'
            or st.get('activity_kind') == 'playing_game'
            or any(k in cur_act for k in ('洗漱', '洗澡', '泡澡', '洗头', '刷牙洗脸', '躺在床上', '安稳睡觉', '安心睡觉', '准备睡觉'))
        )
        bad_weather = _is_bad_weather(data_dir, conf, now=now)

        # 1.5) 先批量结算所有已到点的静默邮箱投递（快递/外卖不占人物动作，不阻塞同轮次到期的普通约定）
        delivered_res = None
        remaining = []
        for t in valid:
            earliest = _parse_ts(t.get('earliest_at'))
            kind_t = t.get('kind') or 'general'
            t_item = t.get('item') if isinstance(t.get('item'), dict) else None
            t_prepaid = bool(t.get('prepaid') or (isinstance(t_item, dict) and t_item.get('prepaid')))
            is_mb_dlv = bool(
                (kind_t == 'online_order' or (kind_t == 'meal' and t_prepaid))
                and t_item and str(t_item.get('name') or '').strip()
            )
            if is_mb_dlv and (earliest is None or now >= earliest):
                iname = str(t_item['name']).strip()[:24]
                icat = str(t_item.get('category') or ('food' if kind_t == 'meal' else 'item')).strip()
                mb_kind = 'online_order' if kind_t == 'online_order' else 'delivery'
                _deliver_to_mailbox(
                    state, mb_kind, iname, now, prepaid=True,
                    item_data=dict(t_item),
                    note='同城快递送达' if mb_kind == 'online_order' else '外卖骑手投递',
                )
                arr_note = (
                    '网购的%s快递送到门口小邮箱了' % iname
                    if mb_kind == 'online_order'
                    else '外卖%s送到门口小邮箱了' % iname
                )
                _append_timeline(state, arr_note, now)
                done_list = list(state.get('recent_completed_tasks') or [])
                done_list.append({'action': arr_note, 'kind': kind_t, 'ts': _fmt_ts(now)})
                state['recent_completed_tasks'] = done_list[-5:]
                pruned = True
                delivered_res = {
                    'executed': t,
                    'prop': {'item_name': iname, 'category': icat, 'pet_effect': 'gentle_bob'},
                    'space_event': {
                        'can_message': False,
                        'highlight': 'mailbox_arrived',
                        'object_name': iname,
                        'action': arr_note,
                        'trigger_wander': False,
                        'trigger_surf': False,
                        'trigger_outing': False,
                        'outing_id': '',
                        'finish_outing': None,
                    },
                }
                continue
            remaining.append(t)
        valid = remaining

        chosen_idx = -1
        for idx, t in enumerate(valid):
            earliest = _parse_ts(t.get('earliest_at'))
            if earliest is not None and now < earliest:
                continue
            mode = t.get('mode') or 'mood_driven'
            kind = t.get('kind') or 'general'
            if not _can_interrupt_current_activity(state, kind, now, is_mailbox_delivery=False):
                if mode == 'scheduled' and until_dt is not None:
                    exp_t = _parse_ts(t.get('expires_at'))
                    min_exp = until_dt + timedelta(minutes=30)
                    if exp_t is not None and exp_t < min_exp:
                        t['expires_at'] = _fmt_ts(min_exp)
                        pruned = True
                continue
            if mode == 'scheduled':
                if kind == 'outing' and (1 <= now.hour < 6):
                    continue
                chosen_idx = idx
                break
            else:
                # 若本轮刚投递了静默邮箱包裹，仅允许同轮继续兑现到期的 scheduled 约定，不叠跑随机 mood_driven
                if delivered_res is not None:
                    continue
                # mood_driven 严格避开睡眠/小憩/洗漱/外出等高优状态
                if in_protected_state:
                    continue
                if kind == 'outing':
                    if bad_weather or not (8 <= now.hour < 21):
                        continue
                    if float(st.get('energy', 80)) < 35 or float(st.get('hunger', 70)) < 25:
                        continue
                if force_mood:
                    chosen_idx = idx
                    break
                prob = 0.20
                if kind == 'meal':
                    prob = 0.45 if float(st.get('hunger', 70)) < 65 else 0.12
                elif kind == 'routine':
                    prob = 0.40 if (float(st.get('energy', 80)) < 55 or now.hour >= 22) else 0.15
                elif kind == 'outing':
                    prob = 0.25
                if random.random() < prob:
                    chosen_idx = idx
                    break

        if chosen_idx < 0:
            if pruned:
                state['pending_tasks'] = valid
                _clamp_vitals(st)
                state['meta']['last_updated'] = _fmt_ts(now)
                _atomic_write(_state_path(data_dir), state)
            return delivered_res

        task = valid.pop(chosen_idx)
        state['pending_tasks'] = valid
        action = str(task.get('action') or '完成了约定')
        kind = task.get('kind') or 'general'
        loc = str(task.get('location') or '').strip()
        place = str(task.get('place') or '').strip()
        item = task.get('item') if isinstance(task.get('item'), dict) else None
        consume_name = str(task.get('consume') or '').strip()

        prop_event = None
        space_event = {
            'can_message': False,
            'highlight': '',
            'object_name': '',
            'action': action,
            'trigger_wander': False,
            'trigger_surf': False,
            'trigger_outing': False,
            'outing_id': '',
            'finish_outing': None,
        }

        # 结算物品购买/食用或投递进庭院邮箱（prepaid 外卖与网购快递到点投递邮箱、绝不二次扣款、绝不打断睡眠/洗漱）
        is_prepaid = bool(task.get('prepaid') or (isinstance(item, dict) and item.get('prepaid')))
        if (kind == 'online_order' or (kind == 'meal' and is_prepaid)) and item and str(item.get('name') or '').strip():
            iname = str(item['name']).strip()[:24]
            icat = str(item.get('category') or ('food' if kind == 'meal' else 'item')).strip()
            mb_kind = 'online_order' if kind == 'online_order' else 'delivery'
            _deliver_to_mailbox(
                state, mb_kind, iname, now, prepaid=True,
                item_data=dict(item),
                note='同城快递送达' if mb_kind == 'online_order' else '外卖骑手投递',
            )
            arr_note = (
                '网购的%s快递送到门口小邮箱了' % iname
                if mb_kind == 'online_order'
                else '外卖%s送到门口小邮箱了' % iname
            )
            _append_timeline(state, arr_note, now)
            done_list = list(state.get('recent_completed_tasks') or [])
            done_list.append({'action': arr_note, 'kind': kind, 'ts': _fmt_ts(now)})
            state['recent_completed_tasks'] = done_list[-5:]
            _clamp_vitals(st)
            state['meta']['last_updated'] = _fmt_ts(now)
            _atomic_write(_state_path(data_dir), state)
            prop_event = {'item_name': iname, 'category': icat, 'pet_effect': 'gentle_bob'}
            space_event.update({'object_name': iname, 'action': arr_note, 'highlight': 'mailbox_arrived'})
            return {'executed': task, 'prop': prop_event, 'space_event': space_event}

        if item and str(item.get('name') or '').strip():
            iname = str(item['name']).strip()[:24]
            icat = str(item.get('category') or ('food' if kind == 'meal' else 'item')).strip()
            icost = 0.0 if is_prepaid else max(0.0, float(item.get('cost', 0) or 0))
            bal = float(st.get('wallet_balance', 0.0))
            if is_prepaid or bal >= icost:
                if (not is_prepaid) and icost > 0:
                    st['wallet_balance'] = round(max(0.0, bal - icost), 2)
                inv = state.setdefault('inventory', [])
                matched = next((i for i in inv if i.get('name') == iname), None)
                if matched:
                    matched['count'] = int(matched.get('count', 0)) + 1
                    obj_it = matched
                else:
                    inv_ids = {i.get('id') for i in inv}
                    obj_it = {
                        'id': _next_id('inv', inv_ids),
                        'name': iname,
                        'category': 'food' if icat == 'food' else 'item',
                        'effect': {'hunger': 28, 'mood': 10} if (is_prepaid and icat == 'food') else ({'hunger': 25, 'mood': 8} if icat == 'food' else {}),
                        'count': 1,
                        'origin': '点的外卖' if is_prepaid else '自己买的',
                    }
                    inv.append(obj_it)
                if icat == 'food' or kind == 'meal':
                    _consume_food(state, obj_it, now)
                    prop_event = {'item_name': iname, 'category': 'food', 'pet_effect': 'eat_bounce'}
                    space_event['highlight'] = 'consume_item'
                else:
                    prop_event = {'item_name': iname, 'category': 'item', 'pet_effect': 'gentle_bob'}
                    space_event['highlight'] = 'purchase_item'
        elif consume_name:
            foods_avail = [i for i in (state.get('inventory') or [])
                           if i.get('category') == 'food' and int(i.get('count', 0)) > 0]
            tf = next((i for i in foods_avail if consume_name in (i.get('name') or '') or (i.get('name') or '') in consume_name), None)
            if tf is not None:
                _consume_food(state, tf, now)
                prop_event = {'item_name': tf.get('name', consume_name), 'category': 'food', 'pet_effect': 'eat_bounce'}
                space_event['highlight'] = 'consume_item'

        # 外出类约定：接入完整的 active_outing -> memory.db 闭环；离开床位同步清 sleep_mode（#57）
        prev_loc = cur_loc
        if kind == 'outing' or loc == 'outside':
            st['sleep_mode'] = ''
            st['current_location'] = 'outside'
            st['pose'] = 'walking'
            out_place = place or action
            for o in ((state.get('rooms') or {}).get('outside') or {}).get('objects') or []:
                if o.get('name') and (o['name'] in out_place or out_place in o['name']):
                    st['interacting_object_id'] = o['id']
                    out_place = o['name']
                    break
            outing_id = 'out_%s_%04d' % (now.strftime('%Y%m%d_%H%M%S'), random.randint(1000, 9999))
            state['active_outing'] = {
                'outing_id': outing_id,
                'place': out_place[:24],
                'purpose': action[:40],
                'trigger_mode': 'outdoor_fishing' if '钓' in out_place or '河' in out_place else 'outdoor_walk',
                'started_ts': _fmt_ts(now),
                'story': '',
                'feeling': '',
                'recorded': False,
            }
            st['current_action'] = action
            _start_activity_window(state, 'outing', now)
            prop_event = prop_event or {'item_name': out_place[:16], 'category': 'place', 'pet_effect': 'gentle_bob'}
            space_event.update({
                'highlight': 'go_outside',
                'object_name': out_place[:24],
                'trigger_outing': True,
                'outing_id': outing_id,
            })
        elif kind == 'routine':
            if any(k in action for k in ('洗漱', '洗澡', '泡澡', '洗头', '刷牙', '洗脸')):
                is_bath_act = any(k in action for k in ('洗澡', '泡澡', '洗头'))
                st['sleep_mode'] = ''
                st['current_location'] = 'bathroom'
                st['interacting_object_id'] = 'obj_10' if is_bath_act else 'obj_09'
                st['pose'] = 'busy_clean'
                st['cleanliness'] = 90.0
                st['current_action'] = action
                _start_activity_window(state, 'bath' if is_bath_act else 'wash', now)
            elif any(k in action for k in ('收拾', '打扫')):
                st['sleep_mode'] = ''
                st['current_location'] = loc if loc in (state.get('rooms') or {}) else 'bedroom'
                st['pose'] = 'busy_clean'
                st['cleanliness'] = max(_safe_float(st.get('cleanliness', 85), 85.0), 90.0)
                st['current_action'] = action
                _start_activity_window(state, 'wash', now)
            elif any(k in action for k in ('睡', '歇', '躺', '休息')):
                st['current_location'] = 'bedroom'
                st['interacting_object_id'] = 'obj_01'
                st['pose'] = 'lying'
                st['sleep_mode'] = 'night' if (now.hour >= 22 or now.hour < 6) else 'nap'
                st['current_action'] = action
                _start_activity_window(state, 'sleep', now)
            else:
                st['sleep_mode'] = ''
                if loc in (state.get('rooms') or {}):
                    st['current_location'] = loc
                st['current_action'] = action
                _start_activity_window(state, 'light_idle', now)
            prop_event = prop_event or {'item_name': action[:12], 'category': 'item', 'pet_effect': 'gentle_bob'}
        elif kind == 'game':
            gpayload = dict(task.get('game_payload') or {})
            gname = str(gpayload.get('game_name') or gpayload.get('game_id') or '游戏').strip()
            st['sleep_mode'] = ''
            st['current_location'] = 'bedroom'
            st['interacting_object_id'] = 'obj_02'
            st['pose'] = 'sitting'
            st['current_action'] = '坐在电脑桌前玩《%s》' % gname
            st['activity_kind'] = 'playing_game'
            st['activity_until'] = _fmt_ts(now + timedelta(minutes=30))
            st['game_started_at'] = _fmt_ts(now)
            prop_event = prop_event or {'item_name': gname[:14], 'category': 'item', 'pet_effect': 'gentle_bob'}
            space_event.update({
                'can_message': True,
                'highlight': 'playing_game',
                'object_name': '电脑桌',
                'action': st['current_action'],
                'start_game': gpayload,
            })
        else:
            st['sleep_mode'] = ''
            if loc in (state.get('rooms') or {}):
                st['current_location'] = loc
            elif prev_loc == 'outside':
                st['current_location'] = 'living_room'
            st['current_action'] = action
            _start_activity_window(state, 'cook_eat' if kind == 'meal' else 'light_idle', now)
            prop_event = prop_event or {'item_name': action[:12], 'category': 'item', 'pet_effect': 'gentle_bob'}

        _leave_activity_cleanly(
            state, prev_loc, st.get('current_location'),
            space_event=space_event, new_pose=st.get('pose', ''),
        )

        _append_timeline(state, '兑现约定：%s' % action, now)
        done_list = list(state.get('recent_completed_tasks') or [])
        done_list.append({'action': action, 'kind': kind, 'ts': _fmt_ts(now)})
        state['recent_completed_tasks'] = done_list[-5:]

        # 刷新活动计时器，防止 1 分钟后 step_activity 立刻把刚兑现的约定覆盖
        _clamp_vitals(st)
        ts_now = _fmt_ts(now)
        state['meta']['last_activity_ts'] = ts_now
        state['meta']['last_updated'] = ts_now
        state['meta']['next_step_minutes'] = _roll_next_step_minutes(conf)
        _atomic_write(_state_path(data_dir), state)
        return {'executed': task, 'prop': prop_event, 'space_event': space_event}


def tasks_context_line(data_dir, conf=None, now=None):
    """返回当前待兑现约定与最近刚兑现完的约定，注入 context.py 保证对话前后一致。"""
    if not is_enabled(conf):
        return ''
    now = now or datetime.now()
    try:
        state = load_state(data_dir, now=now)
    except Exception:
        return ''
    parts = []
    pend = []
    for t in (state.get('pending_tasks') or []):
        exp = _parse_ts(t.get('expires_at'))
        if exp is not None and now > exp:
            continue
        act = t.get('action') or ''
        if t.get('mode') == 'scheduled' and t.get('run_at'):
            pend.append('%s（约 %s）' % (act, str(t['run_at'])[5:16]))
        else:
            pend.append('%s（看心情）' % act)
    if pend:
        parts.append('待兑现的约定：' + '；'.join(pend[:4]))

    done = []
    for d in reversed(state.get('recent_completed_tasks') or []):
        dt = _parse_ts(d.get('ts'))
        if dt is not None and (now - dt).total_seconds() <= 6 * 3600:
            done.append('%s（%s）' % (d.get('action') or '', str(d.get('ts'))[11:16]))
        if len(done) >= 3:
            break
    if done:
        parts.append('刚兑现完的约定：' + '；'.join(done))
    return ('[空间约定] ' + '｜'.join(parts)) if parts else ''


def courtyard_context_line(data_dir, conf=None, now=None):
    """返回极简 1 行庭院生态、厨房食材与门口邮箱待取事实锚点，注入 context.py。"""
    if not is_enabled(conf):
        return ''
    now = now or datetime.now()
    try:
        state = load_state(data_dir, now=now)
    except Exception:
        return ''
    cy = _ensure_courtyard_schema(state)
    parts = []
    # 1) 门口小邮箱待取件（高优先级事实锚点）
    mb = cy.get('mailbox') or []
    if mb:
        kind_map = {'delivery': '外卖', 'gift': '礼物', 'online_order': '快递'}
        mb_txts = [
            '[%s]%s(%s)' % (
                kind_map.get(m.get('kind'), '包裹'),
                m.get('name') or '物品',
                str(m.get('arrived_at') or '')[11:16] or '刚到',
            )
            for m in mb[:4]
        ]
        parts.append('门口邮箱待取：' + '、'.join(mb_txts))
    # 2) 菜地简报
    planted = [p for p in (cy.get('plots') or []) if isinstance(p, dict)]
    if planted:
        mature = [p['name'] for p in planted if p.get('stage') == 'mature']
        growing = [p['name'] for p in planted if p.get('stage') != 'mature']
        seg = '菜地种了%d块' % len(planted)
        if mature:
            seg += '（已成熟：%s）' % '、'.join(dict.fromkeys(mature[:3]))
        elif growing:
            seg += '（生长中：%s）' % '、'.join(dict.fromkeys(growing[:3]))
        parts.append(seg)
    # 3) 花坛简报
    fbs = [fb for fb in (cy.get('flowerbeds') or []) if isinstance(fb, dict)]
    if fbs:
        fb_txts = [
            '%s(%s)' % (fb['name'], '盛开' if fb.get('stage') == 'bloom' else ('含苞' if fb.get('stage') == 'bud' else '嫩芽'))
            for fb in fbs
        ]
        parts.append('花坛：' + '、'.join(fb_txts))
    # 4) 水塘鱼
    fishes = (cy.get('pond') or {}).get('fish') or []
    if fishes:
        f_names = '、'.join(dict.fromkeys(f.get('name') or '小鱼' for f in fishes[:4]))
        parts.append('小水塘养着：%s（共%d条）' % (f_names, len(fishes)))
    # 5) 厨房庭院食材
    pantry = state.get('pantry') or {}
    p_items = ['%s×%d' % (_ingredient_display_name(state, k), int(v)) for k, v in pantry.items() if int(v or 0) > 0]
    if p_items:
        parts.append('厨房新鲜食材：' + '、'.join(p_items[:5]))
    return ('[庭院与邮箱] ' + '｜'.join(parts)) if parts else ''


_STATE_CUE_RE = re.compile(
    r'送你|送个|送给|给你带|带了.{0,4}给你|买给你|给你买|乔迁礼|'
    r'转你|给你转|转给你|打给你|零花钱|打钱|生活费|红包|补点钱|补点零花|充点钱|充钱|加点钱|给点钱|拿去花|'
    r'给你.{0,6}(?:\d+|几百|几十|一百|两百|二百|三百|四百|五百|六百|七百|八百|九百|一千|块|元|钱|红包)|'
    r'(?:\d+|几百|几十|一百|两百|二百|三百|五百|一千)\s*(?:块钱|块|元)|'
    r'吃|喝|点个|点份|点杯|点外卖|下单|买|网购|囤|备点|来一份|来杯|来个|尝尝|试试|煮|泡|冲|外卖|奶茶|咖啡|茶|零食|点心|水果|夜宵|宵夜|早饭|午饭|晚饭|'
    r'出门|出去|逛|散步|遛弯|转转|走走|吹风|河边|钓鱼|夜钓|菜市场|超市|商业街|书店|公园|咖啡馆|探店|买菜|'
    r'种菜|种花|菜地|花坛|养鱼|水塘|锦鲤|金鱼|鲫鱼|草鱼|番茄|青菜|草莓|土豆|青椒|向日葵|绣球|雏菊|月季|薰衣草|栀子|茉莉|郁金香|桂花|风信子|花籽|花种|鱼苗|浇水|喂鱼|邮箱|快递|'
    r'睡|午睡|歇会儿|躺会儿|休息|早点睡|起床|洗漱|洗澡|泡澡|泡脚|洗头|收拾|打扫|整理|刷手机|看剧|听歌|看书|玩电脑|放空|发呆|写日记|'
    r'待会|等会|过会儿|一会儿|稍后|过半小时|明天|后天|大后天|过几天|这几天|下周|周末|周[一二三四五六日天]|礼拜|今晚|明早|明晚|上午|中午|下午|傍晚|晚上|\d{1,2}\s*[点:：]|'
    r'记得|别忘了|答应|说好了|约好|安排|打算|准备|看心情|有空|抽空|顺便|改天|取消|不去了|算了不'
)
_PAST_RECOLLECT_RE = re.compile(r'昨天|昨晚|前天|上次|之前|以前|那天')
_ACTION_COMMIT_RE = re.compile(
    r'送你|送个|送给|转你|给你转|转给你|打给你|零花钱|红包|打钱|补点钱|充钱|收下了|收着|'
    r'给你.{0,6}(?:\d+|几百|几十|一百|两百|二百|三百|五百|一千|块|元|钱|红包)|'
    r'下单|买|点个|点份|点杯|来一份|来杯|吃个|喝杯|记得|别忘了|答应|说好了|约好|'
    r'安排|打算|准备|看心情|待会|等会|过会儿|稍后|明天|后天|大后天|过几天|下周|周末|今晚|明早|明晚|取消|不去|算了|那我|行吧|好吧|这就'
)
_STATE_REFUSE_RE = re.compile(
    r'不要(?!紧|太|怕|客气|担心|慌|急)|不用了|别送|不收|退回|不想吃|吃不下|吃饱了|算了不买|先别买|不想去|懒得动|懒得出门|才不要|不买了|不点了|没兴致|今天不去|还是算了|不去'
)
_TSUNDERE_ACCEPT_RE = re.compile(
    r'行吧|好吧|拿你没办法|那我就|那我点|那我买|那我下|那我去|记着了|听你的|依你|勉强|那就|下单了|这就去|这就下|安排上|说好了|算我答应'
)


def is_explicit_refusal(assistant_text):
    """区分真拒绝与傲娇式真答应：命中拒绝词且不含答应转折时返回 True。"""
    txt = str(assistant_text or '').strip()
    if not txt:
        return False
    return bool(_STATE_REFUSE_RE.search(txt) and not _TSUNDERE_ACCEPT_RE.search(txt))


def has_state_cue(user_text, assistant_text=''):
    """双向检测用户消息与她的回复是否包含 5 类空间变更/约定线索（过滤纯过去式闲聊）。"""
    u = str(user_text or '').strip()
    a = str(assistant_text or '').strip()
    combined = (u + '\n' + a).strip()
    if not combined or not _STATE_CUE_RE.search(combined):
        return False
    if _PAST_RECOLLECT_RE.search(u) and not _ACTION_COMMIT_RE.search(combined):
        return False
    return True


_CANCEL_CUE_RE = re.compile(r'取消|不去了|先不去|改天再说|算了不')


def filter_state_update_for_refusal(payload, assistant_text):
    """防手滑双保险：若她的回复属于明确拒绝，拦截所有扣钱/改动作/建任务，仅放行 cancel_task。"""
    if not is_explicit_refusal(assistant_text):
        return payload
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except Exception:
            return None
    if isinstance(payload, dict) and str(payload.get('cancel_task') or '').strip():
        return {'cancel_task': str(payload['cancel_task']).strip()}
    return None


def rescue_extract_state_update(client, user_text, assistant_text, conf=None,
                                recent_context='', now=None):
    """第二层三态语义提取（accepted / rejected / undecided）：
    仅当她真正同意时才返回可执行的状态变更或 pending_tasks 约定；拒绝/未定一律返回 None。"""
    if not is_enabled(conf) or not assistant_text:
        return None
    if not has_state_cue(user_text, assistant_text):
        return None
    refused = is_explicit_refusal(assistant_text)
    is_cancel_turn = bool(_CANCEL_CUE_RE.search(str(user_text or '') + '\n' + str(assistant_text or '')))
    if refused and not is_cancel_turn:
        return None
    if not client or not hasattr(client, '_post'):
        return None

    now = now or datetime.now()
    sys_prompt = (
        '你是虚拟空间状态与约定提取器。当前时间：%s。\n'
        '请结合“最近前情”“用户的话”和“她的回复”，严格做三态判定并仅输出 JSON，不要解释：\n'
        '1. decision 必须是 "accepted" | "rejected" | "undecided" 之一：\n'
        '   - 真拒绝（如“不想去”“吃饱了”“才不要，下雨懒得动”）：{"decision":"rejected"}\n'
        '   - 傲娇式真答应（如“真拿你没办法，行吧那我点一份”）：属于 "accepted"！\n'
        '   - 随口聊、推脱、反问或没表态：{"decision":"undecided"}\n'
        '2. 仅当 decision=="accepted" 时才填以下字段（否则绝不填任何变更字段）：\n'
        '   - 立即兑现（没提未来时间且非看心情）：\n'
        '     * 买物品或点餐：{"decision":"accepted","buy":{"name":"物品名(<=12字)","category":"food|item|decoration|seed_flower|seed_crop|fish_fry","cost":合理估价,"gift":false,"eat_now":true或false,"delivery":true或false}}\n'
        '     * 用户送任何礼物（花/菜种/鱼苗/零食/家具）必须统一用 acquire 投递进庭院邮箱，严禁用 courtyard_action 绕过邮箱直接种；一次送多件用数组：\n'
        '       {"decision":"accepted","acquire":[{"name":"月季花","category":"seed_flower","cost":0,"gift":true},{"name":"栀子花","category":"seed_flower","cost":0,"gift":true}]}\n'
        '       （注意：点外卖/叫送餐则用 buy 且 gift:false, delivery:true, 填合理估价如 25；堂食或买回立刻吃填 delivery:false, eat_now:true）\n'
        '     * 吃已有食物：{"decision":"accepted","consume":"食物名"}\n'
        '     * 收到他给的钱/转账/红包/零花钱（如“给你300块”“转你200”“补点零花钱”且她表示收下）：{"decision":"accepted","add_money":金额}\n'
        '     * 立刻切位置/动作：{"decision":"accepted","location":"bedroom|living_room|kitchen|bathroom|courtyard|outside","action":"简短动作"}\n'
        '     * 她自己主动在庭院种菜/种花/养鱼/浇水/喂鱼（非用户送礼）：{"decision":"accepted","courtyard_action":{"type":"plant_crop|plant_flower|add_fish|water|feed_fish","name":"真实品种名"}}\n'
        '   - 未来定时或看心情的约定（不要立刻扣钱/切状态，改写 task）：\n'
        '     {"decision":"accepted","task":{"action":"简短约定动作","kind":"meal|routine|outing|general",'
        '"mode":"scheduled或mood_driven","run_at":"YYYY-MM-DD HH:MM:SS(仅scheduled可选)","days_ahead":0或1或2,'
        '"location":"可选房间","place":"可选外出地点","item":{"name":"可选物品","category":"food或item","cost":25}}}\n'
        '     （若一次约了多件先后连环安排，可用 "tasks":[{...},{...}]，最多 3 条）\n'
        '   - 取消之前约好的某件事（用户取消或她反悔不去了）：{"decision":"accepted","cancel_task":"要取消的关键词"}\n'
        % _fmt_ts(now)
    )
    parts = []
    if recent_context:
        parts.append('最近前情：\n%s' % str(recent_context).strip()[:400])
    parts.append('用户的话：%s' % str(user_text or '').strip()[:400])
    parts.append('她的回复：%s' % str(assistant_text or '').strip()[:400])
    user_prompt = '\n'.join(parts)

    model_name = getattr(client, 'chat_model', '') or getattr(client, 'distill_model', '') or ''
    try:
        raw = client._post(
            {
                'messages': [
                    {'role': 'system', 'content': sys_prompt},
                    {'role': 'user', 'content': user_prompt},
                ],
                'temperature': 0,
                'max_tokens': 220,
                'response_format': {'type': 'json_object'},
                'thinking': {'type': 'disabled'},
            },
            model_name,
            timeout=8,
            retry=0,
        )
    except Exception:
        return None
    if not raw:
        return None
    data = io_util.extract_json_obj(raw)
    if not isinstance(data, dict) or not data:
        return None
    # 严格 fail-closed 硬闸门：缺失 decision 或 decision != 'accepted' 一律拦截不放行（#96）
    dec = str(data.get('decision') or '').strip().lower()
    if dec != 'accepted':
        return None
    if not any(k in data for k in ('acquire', 'buy', 'consume', 'location', 'add_money', 'task', 'tasks', 'cancel_task', 'courtyard_action')):
        return None
    if refused:
        return filter_state_update_for_refusal(data, assistant_text)
    return data


# ---------- 游戏模式在场联动（纯文件态，零 sqlite3 / 零网络耦合） ----------


def request_game_session(data_dir, game_id, game_name, mode='', conf=None, now=None,
                         policy='auto', game_config=None):
    """申请让江风坐到卧室电脑桌（obj_02）进入 playing_game 状态。

    - 在家且非强保护态（非睡眠/洗漱/泡澡且 energy >= 20）：立即切到 bedroom/obj_02，挂 30 分钟 playing_game 锁；
    - 在外面（outside）或强保护态：严禁瞬移回家；按 policy / 剩余时间返回 deferred（写入 pending_tasks）或 refused。
    """
    if not is_enabled(conf):
        return {'status': 'accepted', 'state': None}
    now = now or datetime.now()
    gname = str(game_name or game_id or '游戏').strip()[:24]
    pol = str(policy or 'auto').strip().lower()
    with _LOCK:
        state = _load_unlocked(data_dir, now=now)
        st = state['status']
        cur_loc = str(st.get('current_location') or 'bedroom')
        cur_act = str(st.get('current_action') or '')
        sleep_mode = str(st.get('sleep_mode') or '')
        act_kind = str(st.get('activity_kind') or '')
        pose = str(st.get('pose') or '')
        energy = _safe_float(st.get('energy', 80.0), 80.0)
        until_dt = _parse_ts(st.get('activity_until'))

        is_night_sleep = (sleep_mode == 'night')
        is_sleep = (sleep_mode in ('night', 'nap') or act_kind in ('sleep', 'nap') or pose == 'lying')
        is_bath_wash = (
            act_kind in ('bath', 'wash')
            or pose == 'busy_clean'
            or any(k in cur_act for k in ('洗澡', '泡澡', '洗漱', '洗头', '刷牙', '洗脸'))
        )
        is_outside = (cur_loc == 'outside')
        is_low_energy = (energy < 20.0)

        # 1) 在家且非强保护态（或本就处于 playing_game）-> 立即落位电脑桌开玩
        if act_kind == 'playing_game' or (not is_outside and not is_sleep and not is_bath_wash and not is_low_energy):
            _leave_activity_cleanly(state, cur_loc, 'bedroom', space_event=None, new_pose='sitting')
            st['current_location'] = 'bedroom'
            st['interacting_object_id'] = 'obj_02'
            st['pose'] = 'sitting'
            st['current_action'] = '坐在电脑桌前玩《%s》' % gname
            st['activity_kind'] = 'playing_game'
            st['activity_until'] = _fmt_ts(now + timedelta(minutes=30))
            if not st.get('game_started_at'):
                st['game_started_at'] = _fmt_ts(now)
            _append_timeline(state, '坐到电脑桌前开始玩《%s》' % gname, now)
            _clamp_vitals(st)
            ts_now = _fmt_ts(now)
            state['meta']['last_activity_ts'] = ts_now
            state['meta']['last_updated'] = ts_now
            _atomic_write(_state_path(data_dir), state)
            return {'status': 'accepted', 'state': state}

        # 2) 外出或强保护态：严禁瞬移回家，构造贴合状态的中文理由
        ao = state.get('active_outing') if isinstance(state.get('active_outing'), dict) else {}
        out_place = str(ao.get('place') or '').strip()
        if is_outside:
            where = out_place or (cur_act[:16] if cur_act else '外面')
            reason = '我现在还在%s呢，得等逛完回家坐到电脑桌前才能玩《%s》。' % (where, gname)
        elif is_night_sleep:
            reason = '大晚上的我正睡着呢，等明天睡醒缓过来再陪你玩《%s》吧。' % gname
        elif is_sleep:
            reason = '我这会儿正小憩躺着呢，等歇完这会儿再回电脑桌玩《%s》吧。' % gname
        elif is_bath_wash:
            reason = '我正在浴室洗漱泡澡呢，等我洗完擦干就回电脑桌玩《%s》。' % gname
        else:
            reason = '我现在精力见底太困了（精力 %.0f），先缓一会儿再玩《%s》吧。' % (energy, gname)

        rem_min = ((until_dt - now).total_seconds() / 60.0) if (until_dt is not None and until_dt > now) else None
        can_defer = (not is_night_sleep) and (not is_low_energy)
        should_auto_defer = (
            can_defer
            and (
                pol == 'defer'
                or (pol == 'auto' and is_outside and rem_min is not None and rem_min < 20.0)
            )
        )
        if should_auto_defer:
            run_dt = until_dt if (until_dt is not None and until_dt > now) else (now + timedelta(minutes=15))
            tasks = [t for t in (state.get('pending_tasks') or []) if t.get('kind') != 'game']
            existing_ids = {t.get('id') for t in tasks if isinstance(t, dict)}
            task = {
                'id': _next_id('task', existing_ids),
                'kind': 'game',
                'mode': 'scheduled',
                'action': '回到电脑桌前玩《%s》' % gname,
                'location': 'bedroom',
                'earliest_at': _fmt_ts(run_dt),
                'run_at': _fmt_ts(run_dt),
                'expires_at': _fmt_ts(run_dt + timedelta(minutes=60)),
                'game_payload': {
                    'game_id': str(game_id or ''),
                    'game_name': gname,
                    'mode': str(mode or ''),
                    'config': dict(game_config) if isinstance(game_config, dict) else {},
                },
            }
            tasks.append(task)
            state['pending_tasks'] = tasks
            _append_timeline(state, '约好回电脑桌玩《%s》（约 %s）' % (gname, run_dt.strftime('%H:%M')), now)
            state['meta']['last_updated'] = _fmt_ts(now)
            _atomic_write(_state_path(data_dir), state)
            defer_msg = '%s已经约好了，大概 %s 回到电脑桌就自动开玩。' % (reason, run_dt.strftime('%H:%M'))
            return {
                'status': 'deferred',
                'run_at': _fmt_ts(run_dt),
                'reason': defer_msg,
                'state': state,
            }

        return {
            'status': 'refused',
            'reason': reason,
            'can_defer': can_defer,
            'state': state,
        }


def refresh_game_session(data_dir, game_name='', conf=None, now=None):
    """游戏运行期间由守护进程定时续期 activity_until，防止长局超时解锁。"""
    if not is_enabled(conf):
        return None
    now = now or datetime.now()
    with _LOCK:
        state = _load_unlocked(data_dir, now=now, advance_growth=False)
        st = state['status']
        if st.get('activity_kind') != 'playing_game':
            return None
        st['activity_until'] = _fmt_ts(now + timedelta(minutes=30))
        if game_name:
            st['current_action'] = '坐在电脑桌前玩《%s》' % str(game_name).strip()[:24]
        state['meta']['last_updated'] = _fmt_ts(now)
        _atomic_write(_state_path(data_dir), state)
        return state


def leave_game_session(data_dir, game_name='', conf=None, now=None):
    """停玩或游戏断连时释放 playing_game 锁；连玩超 60 分钟轻量触发 mild_fatigue 体感。"""
    if not is_enabled(conf):
        return None
    now = now or datetime.now()
    with _LOCK:
        state = _load_unlocked(data_dir, now=now, advance_growth=False)
        st = state['status']
        if st.get('activity_kind') != 'playing_game':
            return None
        gname = str(game_name or '').strip()[:24]
        started_dt = _parse_ts(st.pop('game_started_at', ''))
        st['activity_kind'] = ''
        st['activity_until'] = ''
        act = ('刚打完《%s》，在电脑桌前伸了个懒腰' % gname) if gname else '刚打完游戏，在电脑桌前伸了个懒腰'
        st['current_action'] = act
        st['pose'] = 'sitting'
        if started_dt is not None and (now - started_dt).total_seconds() >= 3600:
            _add_somatic_trace(
                state,
                'mild_fatigue',
                ('连着打了会儿《%s》，眼睛和肩膀有点微微发酸' % gname) if gname else '连着打了会儿游戏，眼睛和肩膀有点微微发酸',
                now,
                duration_hours=2.0,
            )
        _append_timeline(state, act, now)
        _clamp_vitals(st)
        ts_now = _fmt_ts(now)
        state['meta']['last_activity_ts'] = ts_now
        state['meta']['last_updated'] = ts_now
        _atomic_write(_state_path(data_dir), state)
        return state

