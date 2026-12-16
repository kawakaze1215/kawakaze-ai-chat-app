# -*- coding: utf-8 -*-
"""统一暖棕日系绘本风纯 SVG 资产库与确定性积木拼装引擎（100% 纯矢量）。

包含三大能力：
1. 高频精绘固化资产：
   - 6 个高频户外外出场景（800x560）：river_spot / commercial_street / coffee_shop /
     park / market / bookstore（全部预留 y=375~480 开阔前景站位区与 #window-sky-pane）。
   - 7 个高频自主网购/日常摆件（200x200，底部中心 (100, 180) 接地锚点）：
     窗台多肉盆栽 / 小鱼缸 / 粗陶茶具 / 便携钓具架 / 蓝鲸抱枕 / 复古小留声机 / 手绘日历。
2. 冷门户外地点「SVG 积木模板拼装」：
   - 5 套同源暖棕绘本底板（waterfront / street / park / indoor_shop / hillside）
   - 标准中景/前景矢量积木（tree / willow / lamp / bench / awning / signpost / bushes / lantern）
   - 仅接收极简 JSON（template / palette / props / sign_text），确定性拼装 800x560 合法 SVG。
3. 冷门家具/礼物「2.5D 矢量模板 + 配色/铭牌定制」：
   - 6 套 200x200 通用 2.5D 等轴测摆件模板（plant / plush / teaware / shelf / lamp_audio / gift_stand）
   - 7 套暖色调绘本配色盘 + 可选短铭牌，保证透视、暖棕描边与落地阴影 100% 一致。
"""
import html
import json
import os
import re

from . import io_util

STROKE = '#5a4332'

# ==================== 1. 配色盘（暖棕绘本低饱和马卡龙） ====================

SCENE_PALETTES = {
    'fresh_day': {
        'sky_top': '#bfe4f7', 'sky_mid': '#e4f4fc', 'sky_bot': '#fbf4e6',
        'hill_far': '#bfd7c3', 'hill_near': '#9ec4a3',
        'ground': '#ead8ba', 'ground_alt': '#dec69f',
        'water_a': '#9ad0e8', 'water_b': '#7ab7d4',
        'wall': '#fbf3e4', 'roof': '#c98866', 'accent': '#e9a988', 'leaf': '#8ec293',
    },
    'warm_sunset': {
        'sky_top': '#f2c7a8', 'sky_mid': '#fae1c8', 'sky_bot': '#fdf4e4',
        'hill_far': '#c9bca8', 'hill_near': '#b1b99a',
        'ground': '#ebd3b0', 'ground_alt': '#ddbe93',
        'water_a': '#c5cfd6', 'water_b': '#9cb4c7',
        'wall': '#fdf1de', 'roof': '#c47b5c', 'accent': '#efae7d', 'leaf': '#a5be8b',
    },
    'spring_sakura': {
        'sky_top': '#cde6f7', 'sky_mid': '#eaf5fb', 'sky_bot': '#fdf3f0',
        'hill_far': '#c6dec7', 'hill_near': '#a5cca8',
        'ground': '#eee0c8', 'ground_alt': '#e2cfa9',
        'water_a': '#a7d6ea', 'water_b': '#83bed9',
        'wall': '#fff7ee', 'roof': '#d6978d', 'accent': '#f3bac4', 'leaf': '#f5c6cf',
    },
    'cozy_wood': {
        'sky_top': '#d4e8f4', 'sky_mid': '#edf5f8', 'sky_bot': '#faf1e2',
        'hill_far': '#c5d4c2', 'hill_near': '#a3be9f',
        'ground': '#e6d0b0', 'ground_alt': '#d4b892',
        'water_a': '#9ccad9', 'water_b': '#7db0c4',
        'wall': '#f7ecd9', 'roof': '#b57b57', 'accent': '#d9a46c', 'leaf': '#8db88a',
    },
    'mist_blue': {
        'sky_top': '#c5deed', 'sky_mid': '#e1eef5', 'sky_bot': '#f4f5f0',
        'hill_far': '#b7ccd0', 'hill_near': '#96b4b3',
        'ground': '#e2d8c5', 'ground_alt': '#d1c2aa',
        'water_a': '#94c5dc', 'water_b': '#73a9c4',
        'wall': '#f5f0e6', 'roof': '#7e9bb0', 'accent': '#8fb8cc', 'leaf': '#8bb59b',
    },
}

FURN_PALETTES = {
    'sage': {'main': '#9ec89f', 'dark': '#7cab7e', 'light': '#cfe6cc', 'accent': '#f3c68f', 'wood': '#d8b084', 'wood_d': '#be9366'},
    'cream': {'main': '#f6ecd9', 'dark': '#e2d0b3', 'light': '#fffaf0', 'accent': '#d99a74', 'wood': '#d4aa7d', 'wood_d': '#ba8e61'},
    'sky': {'main': '#9ecbe6', 'dark': '#78accb', 'light': '#d5ecf8', 'accent': '#ffe099', 'wood': '#d9b489', 'wood_d': '#c0976a'},
    'peach': {'main': '#f2b8a2', 'dark': '#da977f', 'light': '#fbe0d5', 'accent': '#a5cfa6', 'wood': '#d8b186', 'wood_d': '#be9569'},
    'terracotta': {'main': '#d68c6c', 'dark': '#b96f50', 'light': '#efb89f', 'accent': '#e8d7b7', 'wood': '#cda074', 'wood_d': '#b18358'},
    'lavender': {'main': '#c8bddb', 'dark': '#a598bd', 'light': '#e5dff0', 'accent': '#f5d293', 'wood': '#d8b48b', 'wood_d': '#be966c'},
    'amber': {'main': '#ebc07e', 'dark': '#cf9f58', 'light': '#fae2b8', 'accent': '#89b498', 'wood': '#c99765', 'wood_d': '#ad7b4b'},
}


def _esc(text, limit=10):
    s = re.sub(r'[\r\n\t]+', ' ', str(text or '')).strip()[:limit]
    return html.escape(s, quote=True)


def _wrap_scene(body, sky_top='#bfe4f7', sky_mid='#e4f4fc', sky_bot='#fbf4e6', extra_defs=''):
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 560" width="800" height="560">'
        '<defs>'
        '<linearGradient id="outSkyGrad" x1="0" y1="0" x2="0" y2="1">'
        f'<stop offset="0%" stop-color="{sky_top}"/>'
        f'<stop offset="62%" stop-color="{sky_mid}"/>'
        f'<stop offset="100%" stop-color="{sky_bot}"/>'
        '</linearGradient>'
        '<linearGradient id="outWaterGrad" x1="0" y1="0" x2="0" y2="1">'
        '<stop offset="0%" stop-color="#a6d7ec"/><stop offset="100%" stop-color="#7ebad6"/>'
        '</linearGradient>'
        f'{extra_defs}'
        '</defs>'
        '<rect id="window-sky-pane" x="0" y="0" width="800" height="560" fill="url(#outSkyGrad)"/>'
        f'{body}'
        '</svg>'
    )


def _wrap_furn(body, shadow_rx=48, shadow_ry=13):
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 200" width="200" height="200">'
        f'<ellipse cx="100" cy="176" rx="{shadow_rx}" ry="{shadow_ry}" fill="#6f533b" opacity="0.18"/>'
        f'{body}'
        '</svg>'
    )


# ==================== 2. 高频 6 大户外精绘固化场景（800x560） ====================

def _scene_river_spot():
    """河边钓鱼点 / 水边：远山、垂柳、木栈桥、波光水面、系泊小舟、石子河岸。"""
    body = (
        # 云朵
        '<path d="M96,104 Q114,82 146,88 Q170,74 198,90 Q218,95 210,112 Q150,122 96,104 Z" fill="#fffdf8" opacity="0.9"/>'
        '<path d="M540,90 Q560,72 590,78 Q614,66 640,82 Q658,88 648,102 Q592,110 540,90 Z" fill="#fffdf8" opacity="0.86"/>'
        # 柔光太阳
        '<circle cx="688" cy="96" r="28" fill="#ffe6a3" opacity="0.85"/>'
        '<circle cx="688" cy="96" r="20" fill="#fff3cc" opacity="0.9"/>'
        # 远山层次
        '<path d="M0,248 Q125,172 275,218 Q410,158 585,208 Q705,176 800,214 L800,285 L0,285 Z" fill="#c6dec8" stroke="#5a4332" stroke-width="2" stroke-linejoin="round"/>'
        '<path d="M0,262 Q180,212 370,246 Q575,204 800,248 L800,300 L0,300 Z" fill="#a8cca9" stroke="#5a4332" stroke-width="2.2" stroke-linejoin="round"/>'
        # 对岸草坡与小树林
        '<ellipse cx="118" cy="242" rx="34" ry="26" fill="#8ec092" stroke="#5a4332" stroke-width="2.2"/>'
        '<rect x="113" y="258" width="10" height="22" rx="3" fill="#b48358" stroke="#5a4332" stroke-width="2"/>'
        '<ellipse cx="164" cy="248" rx="24" ry="19" fill="#9ecc9e" stroke="#5a4332" stroke-width="2"/>'
        '<ellipse cx="662" cy="236" rx="38" ry="28" fill="#89bc8d" stroke="#5a4332" stroke-width="2.2"/>'
        '<rect x="656" y="256" width="12" height="24" rx="3" fill="#b48358" stroke="#5a4332" stroke-width="2"/>'
        '<ellipse cx="716" cy="246" rx="28" ry="22" fill="#9bc99d" stroke="#5a4332" stroke-width="2"/>'
        # 清澈河面
        '<path d="M0,276 Q210,268 420,278 Q620,286 800,274 L800,398 Q560,384 360,394 Q170,404 0,386 Z" fill="url(#outWaterGrad)" stroke="#5a4332" stroke-width="2.4" stroke-linejoin="round"/>'
        # 水面柔和波光
        '<path d="M90,308 Q135,302 180,308" fill="none" stroke="#e9f8ff" stroke-width="2.6" stroke-linecap="round" opacity="0.8"/>'
        '<path d="M295,296 Q350,290 405,296" fill="none" stroke="#e9f8ff" stroke-width="2.4" stroke-linecap="round" opacity="0.75"/>'
        '<path d="M510,316 Q575,308 635,316" fill="none" stroke="#e9f8ff" stroke-width="2.6" stroke-linecap="round" opacity="0.82"/>'
        '<path d="M440,348 Q490,342 542,348" fill="none" stroke="#e9f8ff" stroke-width="2.2" stroke-linecap="round" opacity="0.7"/>'
        # 靠岸系泊小木舟（右上河湾）
        '<g transform="translate(565,312)">'
        '<path d="M0,18 Q36,36 96,18 L86,32 Q38,44 10,30 Z" fill="#d9ad7c" stroke="#5a4332" stroke-width="2.2" stroke-linejoin="round"/>'
        '<path d="M8,19 Q46,11 88,18" fill="none" stroke="#5a4332" stroke-width="2"/>'
        '<line x1="34" y1="16" x2="36" y2="27" stroke="#5a4332" stroke-width="2"/>'
        '<line x1="62" y1="16" x2="60" y2="27" stroke="#5a4332" stroke-width="2"/>'
        '</g>'
        # 前景开阔河岸草坡与石子小径（y=375~560，江风站立于 400,424 稳踩地面）
        '<path d="M0,382 Q210,362 430,378 Q620,390 800,368 L800,560 L0,560 Z" fill="#cbe0b8" stroke="#5a4332" stroke-width="2.4" stroke-linejoin="round"/>'
        '<path d="M0,418 Q220,394 420,404 Q615,414 800,396 L800,516 Q590,536 390,520 Q185,506 0,524 Z" fill="#eddabf" stroke="#5a4332" stroke-width="2.2" stroke-linejoin="round"/>'
        # 河边平缓木栈台（位于水岸交界左侧，不遮挡中心站位）
        '<polygon points="150,376 286,364 316,386 176,400" fill="#dfc097" stroke="#5a4332" stroke-width="2.4" stroke-linejoin="round"/>'
        '<polygon points="150,376 176,400 176,412 150,388" fill="#c39d72" stroke="#5a4332" stroke-width="2.2" stroke-linejoin="round"/>'
        '<polygon points="176,400 316,386 316,398 176,412" fill="#b48c61" stroke="#5a4332" stroke-width="2.2" stroke-linejoin="round"/>'
        '<line x1="196" y1="372" x2="222" y2="395" stroke="#8a684a" stroke-width="1.6"/>'
        '<line x1="240" y1="368" x2="268" y2="390" stroke="#8a684a" stroke-width="1.6"/>'
        # 栈台旁斜靠的小钓竿与竹篓
        '<line x1="210" y1="376" x2="262" y2="322" stroke="#5a4332" stroke-width="2.4" stroke-linecap="round"/>'
        '<path d="M262,322 Q272,346 270,368" fill="none" stroke="#eef7fb" stroke-width="1.4" stroke-dasharray="3,2"/>'
        '<ellipse cx="192" cy="382" rx="13" ry="9" fill="#d9b27c" stroke="#5a4332" stroke-width="2"/>'
        # 左侧垂柳（画框边缘，层次丰富）
        '<path d="M56,418 Q62,345 78,274" fill="none" stroke="#9e724c" stroke-width="14" stroke-linecap="round"/>'
        '<path d="M56,418 Q62,345 78,274" fill="none" stroke="#5a4332" stroke-width="2.4" stroke-linecap="round"/>'
        '<ellipse cx="82" cy="248" rx="68" ry="44" fill="#98c998" stroke="#5a4332" stroke-width="2.4"/>'
        '<path d="M36,274 Q32,318 40,356 M60,280 Q56,328 64,364 M94,280 Q98,322 92,354 M124,274 Q130,312 122,342" fill="none" stroke="#6ea072" stroke-width="2.4" stroke-linecap="round"/>'
        # 河岸木质小路牌（右侧）
        '<rect x="652" y="348" width="10" height="58" rx="3" fill="#b98a5f" stroke="#5a4332" stroke-width="2.2"/>'
        '<rect x="612" y="330" width="90" height="32" rx="7" fill="#f5e6cc" stroke="#5a4332" stroke-width="2.2"/>'
        '<text x="657" y="351" text-anchor="middle" font-size="13" font-weight="700" fill="#5a4332">河畔钓点</text>'
        # 前景鹅卵石与芦苇灌木点缀
        '<ellipse cx="326" cy="442" rx="14" ry="7" fill="#dfd2bc" stroke="#5a4332" stroke-width="1.8"/>'
        '<ellipse cx="496" cy="454" rx="12" ry="6" fill="#dfd2bc" stroke="#5a4332" stroke-width="1.8"/>'
        '<ellipse cx="524" cy="448" rx="9" ry="5" fill="#e8decb" stroke="#5a4332" stroke-width="1.6"/>'
        '<path d="M68,488 Q82,462 104,484 Q122,468 136,492 Z" fill="#8ec293" stroke="#5a4332" stroke-width="2.2" stroke-linejoin="round"/>'
        '<path d="M674,474 Q692,448 714,470 Q736,454 754,482 Z" fill="#89bd8f" stroke="#5a4332" stroke-width="2.2" stroke-linejoin="round"/>'
        '<circle cx="96" cy="482" r="4" fill="#ffe08a"/><circle cx="712" cy="472" r="4" fill="#f7b7c4"/>'
    )
    return _wrap_scene(body)


def _scene_coffee_shop():
    """街角咖啡店 / 奶茶馆：暖木咖啡屋、绿白条纹遮阳篷、手写黑板、露天圆桌与暖石板路。"""
    body = (
        '<path d="M110,88 Q132,68 164,74 Q188,62 214,78 Q232,84 222,98 Q164,106 110,88 Z" fill="#fffdf8" opacity="0.88"/>'
        '<path d="M565,80 Q585,64 614,70 Q636,60 660,74 Q676,80 668,94 Q614,102 565,80 Z" fill="#fffdf8" opacity="0.85"/>'
        # 远景淡色屋顶剪影
        '<path d="M0,255 L85,205 L180,255 L180,350 L0,350 Z" fill="#e8dcc8" stroke="#5a4332" stroke-width="2"/>'
        '<path d="M635,245 L725,192 L800,235 L800,350 L635,350 Z" fill="#e6d7c1" stroke="#5a4332" stroke-width="2"/>'
        # 街角咖啡店主建筑（居中偏后，y=120~368）
        '<rect x="176" y="168" width="448" height="198" rx="6" fill="#fcf3e3" stroke="#5a4332" stroke-width="2.6"/>'
        '<polygon points="154,174 400,104 646,174 630,186 170,186" fill="#c7815d" stroke="#5a4332" stroke-width="2.6" stroke-linejoin="round"/>'
        # 招牌匾额
        '<rect x="308" y="146" width="184" height="36" rx="8" fill="#fdf6e7" stroke="#5a4332" stroke-width="2.4"/>'
        '<text x="400" y="170" text-anchor="middle" font-size="16" font-weight="700" fill="#5a4332">街角咖啡馆 · CAFE</text>'
        # 绿白条纹遮阳篷
        '<path d="M196,226 L604,226 L618,256 L182,256 Z" fill="#89b995" stroke="#5a4332" stroke-width="2.4" stroke-linejoin="round"/>'
        '<path d="M236,226 L226,256 M282,226 L276,256 M328,226 L325,256 M374,226 L374,256 M426,226 L426,256 M472,226 L475,256 M518,226 L524,256 M564,226 L574,256" stroke="#fbf5e9" stroke-width="11" opacity="0.88"/>'
        '<path d="M182,256 L618,256" stroke="#5a4332" stroke-width="2.4"/>'
        # 橱窗与木门
        '<rect x="210" y="264" width="146" height="82" rx="6" fill="#d9eef7" stroke="#5a4332" stroke-width="2.4"/>'
        '<rect x="218" y="272" width="130" height="66" rx="4" fill="#fff6e3" opacity="0.55"/>'
        '<line x1="283" y1="264" x2="283" y2="346" stroke="#5a4332" stroke-width="2"/>'
        # 木门（中间偏右）
        '<rect x="380" y="264" width="84" height="102" rx="5" fill="#d5a679" stroke="#5a4332" stroke-width="2.4"/>'
        '<rect x="392" y="276" width="60" height="44" rx="4" fill="#d9eef7" stroke="#5a4332" stroke-width="2"/>'
        '<circle cx="450" cy="326" r="4" fill="#ffe194" stroke="#5a4332" stroke-width="1.6"/>'
        # 右侧橱窗与咖啡杯装饰
        '<rect x="488" y="264" width="106" height="82" rx="6" fill="#d9eef7" stroke="#5a4332" stroke-width="2.4"/>'
        '<line x1="541" y1="264" x2="541" y2="346" stroke="#5a4332" stroke-width="2"/>'
        # 暖黄壁灯
        '<circle cx="192" cy="210" r="9" fill="#ffe599" stroke="#5a4332" stroke-width="2"/>'
        '<circle cx="608" cy="210" r="9" fill="#ffe599" stroke="#5a4332" stroke-width="2"/>'
        # 温暖石板人行道前景（y=364~560，江风站立于 400,424 开阔处）
        '<rect x="0" y="364" width="800" height="196" fill="#ebdcc4" stroke="#5a4332" stroke-width="2.4"/>'
        '<line x1="0" y1="410" x2="800" y2="410" stroke="#cbb89c" stroke-width="1.6"/>'
        '<line x1="0" y1="464" x2="800" y2="464" stroke="#cbb89c" stroke-width="1.6"/>'
        '<line x1="0" y1="518" x2="800" y2="518" stroke="#cbb89c" stroke-width="1.6"/>'
        # 左侧露天圆桌与双椅
        '<ellipse cx="144" cy="442" rx="46" ry="18" fill="#f9f0e0" stroke="#5a4332" stroke-width="2.2"/>'
        '<line x1="144" y1="460" x2="144" y2="496" stroke="#5a4332" stroke-width="3.2"/>'
        '<ellipse cx="144" cy="496" rx="22" ry="7" fill="#c69c72" stroke="#5a4332" stroke-width="2"/>'
        '<rect x="134" y="424" width="14" height="12" rx="3" fill="#fffaf0" stroke="#5a4332" stroke-width="1.8"/>'
        '<path d="M148,427 Q154,427 154,432 Q154,436 148,435" fill="none" stroke="#5a4332" stroke-width="1.6"/>'
        # 右侧手写菜单小黑板与盆栽
        '<polygon points="628,402 678,402 686,474 620,474" fill="#4f5d56" stroke="#5a4332" stroke-width="2.4" stroke-linejoin="round"/>'
        '<rect x="632" y="410" width="42" height="52" rx="3" fill="#5e6f67"/>'
        '<text x="653" y="432" text-anchor="middle" font-size="11" fill="#fff5d9">今日拿铁</text>'
        '<text x="653" y="449" text-anchor="middle" font-size="10" fill="#d9efe0">抹茶大福</text>'
        # 门口两盆饱满绿植
        '<path d="M342,356 L364,356 L360,382 L346,382 Z" fill="#d88f6a" stroke="#5a4332" stroke-width="2"/>'
        '<circle cx="353" cy="346" r="16" fill="#8fc294" stroke="#5a4332" stroke-width="2"/>'
        '<path d="M472,356 L494,356 L490,382 L476,382 Z" fill="#d88f6a" stroke="#5a4332" stroke-width="2"/>'
        '<circle cx="483" cy="346" r="16" fill="#9bc99e" stroke="#5a4332" stroke-width="2"/>'
    )
    return _wrap_scene(body, sky_top='#cde6f7', sky_mid='#ebf5fb', sky_bot='#fdf4e5')


def _scene_commercial_street():
    """商业街杂货铺 / 小卖部：三连排日系暖棕商铺、彩色遮阳棚、暖灯笼串与宽阔步行街。"""
    body = (
        '<path d="M128,84 Q150,64 184,72 Q212,58 238,76 Q254,84 242,98 Q182,106 128,84 Z" fill="#fffdf8" opacity="0.88"/>'
        '<path d="M530,78 Q554,60 584,68 Q610,56 634,74 Q650,82 638,94 Q582,102 530,78 Z" fill="#fffdf8" opacity="0.85"/>'
        # 左店：文具与点心铺
        '<rect x="34" y="176" width="212" height="190" rx="4" fill="#fbf0dc" stroke="#5a4332" stroke-width="2.4"/>'
        '<polygon points="24,178 254,178 244,142 34,142" fill="#d99373" stroke="#5a4332" stroke-width="2.4" stroke-linejoin="round"/>'
        '<rect x="54" y="246" width="172" height="96" rx="5" fill="#d8edf7" stroke="#5a4332" stroke-width="2.2"/>'
        '<path d="M44,224 L236,224 L244,250 L36,250 Z" fill="#f0b695" stroke="#5a4332" stroke-width="2.2"/>'
        '<rect x="78" y="190" width="124" height="26" rx="6" fill="#fffaf0" stroke="#5a4332" stroke-width="2"/>'
        '<text x="140" y="208" text-anchor="middle" font-size="13" font-weight="700" fill="#5a4332">点心小卖部</text>'
        # 中央主店：日系生活杂货铺
        '<rect x="260" y="148" width="280" height="218" rx="5" fill="#fff6e6" stroke="#5a4332" stroke-width="2.6"/>'
        '<polygon points="246,152 400,104 554,152 544,162 256,162" fill="#7ea4b8" stroke="#5a4332" stroke-width="2.6" stroke-linejoin="round"/>'
        '<rect x="316" y="172" width="168" height="32" rx="7" fill="#fdf8ec" stroke="#5a4332" stroke-width="2.2"/>'
        '<text x="400" y="193" text-anchor="middle" font-size="15" font-weight="700" fill="#5a4332">商业街杂货铺</text>'
        '<path d="M276,220 L524,220 L534,248 L266,248 Z" fill="#8dc09a" stroke="#5a4332" stroke-width="2.4"/>'
        '<rect x="288" y="256" width="96" height="84" rx="5" fill="#d8edf7" stroke="#5a4332" stroke-width="2.2"/>'
        '<rect x="402" y="256" width="76" height="110" rx="5" fill="#d5a678" stroke="#5a4332" stroke-width="2.4"/>'
        '<rect x="412" y="266" width="56" height="46" rx="4" fill="#d8edf7" stroke="#5a4332" stroke-width="2"/>'
        # 右店：花艺与手作小铺
        '<rect x="554" y="176" width="212" height="190" rx="4" fill="#f8eedc" stroke="#5a4332" stroke-width="2.4"/>'
        '<polygon points="546,178 776,178 766,142 556,142" fill="#c98e68" stroke="#5a4332" stroke-width="2.4" stroke-linejoin="round"/>'
        '<path d="M564,224 L756,224 L764,250 L556,250 Z" fill="#ebc684" stroke="#5a4332" stroke-width="2.2"/>'
        '<rect x="574" y="254" width="172" height="88" rx="5" fill="#d8edf7" stroke="#5a4332" stroke-width="2.2"/>'
        '<rect x="598" y="190" width="124" height="26" rx="6" fill="#fffaf0" stroke="#5a4332" stroke-width="2"/>'
        '<text x="660" y="208" text-anchor="middle" font-size="13" font-weight="700" fill="#5a4332">手作小物屋</text>'
        # 商店街暖黄灯笼串
        '<path d="M40,148 Q220,174 400,148 Q580,174 760,148" fill="none" stroke="#5a4332" stroke-width="2"/>'
        '<circle cx="145" cy="161" r="9" fill="#ffe18c" stroke="#5a4332" stroke-width="1.8"/>'
        '<circle cx="268" cy="160" r="9" fill="#f7b7a3" stroke="#5a4332" stroke-width="1.8"/>'
        '<circle cx="532" cy="160" r="9" fill="#ffe18c" stroke="#5a4332" stroke-width="1.8"/>'
        '<circle cx="655" cy="161" r="9" fill="#f7b7a3" stroke="#5a4332" stroke-width="1.8"/>'
        # 宽阔青石砖步行街前景（y=366~560）
        '<rect x="0" y="366" width="800" height="194" fill="#e9dcc7" stroke="#5a4332" stroke-width="2.4"/>'
        '<rect x="0" y="408" width="800" height="96" fill="#f2e7d5" stroke="#cbb99e" stroke-width="1.8"/>'
        # 路边复古路灯与花箱（两侧）
        '<rect x="86" y="314" width="8" height="114" rx="3" fill="#6f6a63" stroke="#5a4332" stroke-width="2"/>'
        '<circle cx="90" cy="306" r="14" fill="#fff0b5" stroke="#5a4332" stroke-width="2.2"/>'
        '<rect x="706" y="314" width="8" height="114" rx="3" fill="#6f6a63" stroke="#5a4332" stroke-width="2"/>'
        '<circle cx="710" cy="306" r="14" fill="#fff0b5" stroke="#5a4332" stroke-width="2.2"/>'
        '<rect x="122" y="438" width="66" height="28" rx="6" fill="#d4a679" stroke="#5a4332" stroke-width="2"/>'
        '<ellipse cx="155" cy="434" rx="30" ry="14" fill="#8ec293" stroke="#5a4332" stroke-width="2"/>'
        '<circle cx="144" cy="432" r="4" fill="#f7b2c0"/><circle cx="166" cy="430" r="4" fill="#ffe18c"/>'
        '<rect x="612" y="438" width="66" height="28" rx="6" fill="#d4a679" stroke="#5a4332" stroke-width="2"/>'
        '<ellipse cx="645" cy="434" rx="30" ry="14" fill="#8ec293" stroke="#5a4332" stroke-width="2"/>'
        '<circle cx="635" cy="431" r="4" fill="#ffe18c"/><circle cx="658" cy="433" r="4" fill="#f7b2c0"/>'
    )
    return _wrap_scene(body, sky_top='#c7e4f6', sky_mid='#e8f4fc', sky_bot='#fbf3e4')


def _scene_park():
    """附近公园 / 散步草坪：绿丘树荫、复古路灯、木长椅、曲线鹅卵石步道与远景凉亭。"""
    body = (
        '<path d="M104,92 Q128,70 162,78 Q190,64 218,82 Q236,88 224,102 Q162,110 104,92 Z" fill="#fffdf8" opacity="0.9"/>'
        '<path d="M522,82 Q548,64 580,72 Q606,58 634,76 Q650,82 640,96 Q580,104 522,82 Z" fill="#fffdf8" opacity="0.86"/>'
        # 远丘与公园凉亭
        '<path d="M0,266 Q180,196 390,236 Q610,186 800,240 L800,340 L0,340 Z" fill="#c3dec1" stroke="#5a4332" stroke-width="2.2"/>'
        # 远景小木亭
        '<g transform="translate(556,174)">'
        '<polygon points="0,34 52,6 104,34" fill="#c98763" stroke="#5a4332" stroke-width="2.2" stroke-linejoin="round"/>'
        '<rect x="16" y="34" width="8" height="40" fill="#d4a679" stroke="#5a4332" stroke-width="2"/>'
        '<rect x="80" y="34" width="8" height="40" fill="#d4a679" stroke="#5a4332" stroke-width="2"/>'
        '<rect x="8" y="70" width="88" height="10" rx="3" fill="#e2c49c" stroke="#5a4332" stroke-width="2"/>'
        '</g>'
        # 开阔阳光大草坪
        '<path d="M0,308 Q240,280 460,302 Q650,318 800,292 L800,560 L0,560 Z" fill="#b4d9ad" stroke="#5a4332" stroke-width="2.4"/>'
        # 曲线暖米色散步小径（居中横穿 y=395~485，江风稳站步道上）
        '<path d="M0,450 Q200,390 400,404 Q600,418 800,376 L800,468 Q600,502 400,488 Q200,474 0,522 Z" fill="#efe0c6" stroke="#5a4332" stroke-width="2.2"/>'
        # 左右大树荫
        '<rect x="108" y="256" width="22" height="114" rx="6" fill="#b08056" stroke="#5a4332" stroke-width="2.4"/>'
        '<circle cx="118" cy="222" r="56" fill="#8cc090" stroke="#5a4332" stroke-width="2.4"/>'
        '<circle cx="80" cy="242" r="34" fill="#9ecc9e" stroke="#5a4332" stroke-width="2.2"/>'
        '<circle cx="156" cy="240" r="32" fill="#9ecc9e" stroke="#5a4332" stroke-width="2.2"/>'
        '<rect x="670" y="252" width="22" height="118" rx="6" fill="#b08056" stroke="#5a4332" stroke-width="2.4"/>'
        '<circle cx="680" cy="218" r="54" fill="#92c595" stroke="#5a4332" stroke-width="2.4"/>'
        '<circle cx="642" cy="238" r="32" fill="#a5d1a5" stroke="#5a4332" stroke-width="2.2"/>'
        # 公园木质长椅（步道上方左侧）
        '<rect x="218" y="346" width="114" height="16" rx="4" fill="#d9ad7c" stroke="#5a4332" stroke-width="2.2"/>'
        '<rect x="214" y="366" width="122" height="14" rx="4" fill="#e5be91" stroke="#5a4332" stroke-width="2.2"/>'
        '<line x1="228" y1="380" x2="228" y2="398" stroke="#5a4332" stroke-width="3.2" stroke-linecap="round"/>'
        '<line x1="322" y1="380" x2="322" y2="398" stroke="#5a4332" stroke-width="3.2" stroke-linecap="round"/>'
        # 复古公园路灯（步道上方右侧）
        '<rect x="498" y="274" width="8" height="118" rx="3" fill="#6b6761" stroke="#5a4332" stroke-width="2.2"/>'
        '<circle cx="502" cy="264" r="15" fill="#fff0b5" stroke="#5a4332" stroke-width="2.2"/>'
        # 花丛与小木牌
        '<path d="M56,472 Q74,442 98,468 Q122,448 140,480 Z" fill="#89bd8f" stroke="#5a4332" stroke-width="2.2"/>'
        '<circle cx="88" cy="466" r="4.5" fill="#f7b7c4"/><circle cx="114" cy="470" r="4.5" fill="#ffe18c"/>'
        '<path d="M642,484 Q666,454 692,478 Q716,460 738,492 Z" fill="#89bd8f" stroke="#5a4332" stroke-width="2.2"/>'
        '<circle cx="678" cy="478" r="4.5" fill="#ffe18c"/><circle cx="708" cy="482" r="4.5" fill="#f7b7c4"/>'
        '<rect x="576" y="346" width="9" height="44" rx="3" fill="#b98a5f" stroke="#5a4332" stroke-width="2"/>'
        '<rect x="544" y="328" width="74" height="26" rx="6" fill="#f8ecd4" stroke="#5a4332" stroke-width="2"/>'
        '<text x="581" y="346" text-anchor="middle" font-size="12" font-weight="700" fill="#5a4332">林荫公园</text>'
    )
    return _wrap_scene(body)


def _scene_market():
    """菜市场 / 集市 / 超市：暖色遮阳帆布摊位、果蔬木箱、小彩旗与砖石通道。"""
    body = (
        '<path d="M116,86 Q138,68 170,74 Q194,62 220,78 Q236,84 226,96 Q168,104 116,86 Z" fill="#fffdf8" opacity="0.88"/>'
        # 市场大棚顶与彩旗
        '<rect x="56" y="138" width="688" height="232" rx="8" fill="#fbf3e4" stroke="#5a4332" stroke-width="2.6"/>'
        '<polygon points="36,144 400,88 764,144 748,158 52,158" fill="#d68b67" stroke="#5a4332" stroke-width="2.6" stroke-linejoin="round"/>'
        '<rect x="308" y="124" width="184" height="36" rx="8" fill="#fff9eb" stroke="#5a4332" stroke-width="2.4"/>'
        '<text x="400" y="148" text-anchor="middle" font-size="16" font-weight="700" fill="#5a4332">新鲜早市 · 集市</text>'
        # 左侧蔬果摊
        '<path d="M84,206 L362,206 L372,236 L74,236 Z" fill="#8dc098" stroke="#5a4332" stroke-width="2.4"/>'
        '<rect x="94" y="284" width="258" height="84" rx="5" fill="#d9ad7c" stroke="#5a4332" stroke-width="2.4"/>'
        # 木箱番茄/柑橘/青菜
        '<rect x="110" y="258" width="68" height="34" rx="5" fill="#e8c79b" stroke="#5a4332" stroke-width="2"/>'
        '<circle cx="128" cy="264" r="9" fill="#e56b5d" stroke="#5a4332" stroke-width="1.6"/>'
        '<circle cx="145" cy="262" r="9" fill="#ea7b68" stroke="#5a4332" stroke-width="1.6"/>'
        '<circle cx="162" cy="265" r="9" fill="#e56b5d" stroke="#5a4332" stroke-width="1.6"/>'
        '<rect x="190" y="258" width="68" height="34" rx="5" fill="#e8c79b" stroke="#5a4332" stroke-width="2"/>'
        '<circle cx="208" cy="264" r="9" fill="#f3b659" stroke="#5a4332" stroke-width="1.6"/>'
        '<circle cx="225" cy="262" r="9" fill="#f7c86d" stroke="#5a4332" stroke-width="1.6"/>'
        '<circle cx="242" cy="265" r="9" fill="#f3b659" stroke="#5a4332" stroke-width="1.6"/>'
        '<rect x="270" y="258" width="68" height="34" rx="5" fill="#e8c79b" stroke="#5a4332" stroke-width="2"/>'
        '<ellipse cx="304" cy="262" rx="24" ry="11" fill="#82bd85" stroke="#5a4332" stroke-width="1.8"/>'
        # 右侧熟食与鲜花摊
        '<path d="M438,206 L716,206 L726,236 L428,236 Z" fill="#efb384" stroke="#5a4332" stroke-width="2.4"/>'
        '<rect x="448" y="284" width="258" height="84" rx="5" fill="#d9ad7c" stroke="#5a4332" stroke-width="2.4"/>'
        '<rect x="466" y="258" width="106" height="34" rx="5" fill="#fff5e2" stroke="#5a4332" stroke-width="2"/>'
        '<ellipse cx="496" cy="264" rx="14" ry="8" fill="#e3a668" stroke="#5a4332" stroke-width="1.6"/>'
        '<ellipse cx="536" cy="264" rx="14" ry="8" fill="#e3a668" stroke="#5a4332" stroke-width="1.6"/>'
        '<rect x="590" y="254" width="96" height="38" rx="5" fill="#e8c79b" stroke="#5a4332" stroke-width="2"/>'
        '<circle cx="614" cy="256" r="10" fill="#f5b7c6" stroke="#5a4332" stroke-width="1.6"/>'
        '<circle cx="638" cy="252" r="10" fill="#ffe18c" stroke="#5a4332" stroke-width="1.6"/>'
        '<circle cx="662" cy="256" r="10" fill="#a8d1a8" stroke="#5a4332" stroke-width="1.6"/>'
        # 温暖市场砖石通道（y=368~560）
        '<rect x="0" y="368" width="800" height="192" fill="#ecdec6" stroke="#5a4332" stroke-width="2.4"/>'
        '<line x1="0" y1="422" x2="800" y2="422" stroke="#cbb89c" stroke-width="1.6"/>'
        '<line x1="0" y1="478" x2="800" y2="478" stroke="#cbb89c" stroke-width="1.6"/>'
    )
    return _wrap_scene(body, sky_top='#cde6f7', sky_mid='#eaf5fb', sky_bot='#fdf4e5')


def _scene_bookstore():
    """书店 / 图书馆：暖木拱门橱窗、错落书架、壁灯与安静石板路。"""
    body = (
        '<path d="M122,86 Q146,66 178,74 Q204,60 230,78 Q246,84 234,98 Q174,106 122,86 Z" fill="#fffdf8" opacity="0.88"/>'
        # 书店主建筑
        '<rect x="132" y="142" width="536" height="226" rx="6" fill="#f9efdd" stroke="#5a4332" stroke-width="2.6"/>'
        '<polygon points="114,148 400,92 686,148 672,162 128,162" fill="#829ab0" stroke="#5a4332" stroke-width="2.6" stroke-linejoin="round"/>'
        '<rect x="304" y="168" width="192" height="36" rx="8" fill="#fff9ec" stroke="#5a4332" stroke-width="2.4"/>'
        '<text x="400" y="192" text-anchor="middle" font-size="16" font-weight="700" fill="#5a4332">街角旧书店 · BOOKS</text>'
        # 左右落地书窗（可见书脊色块）
        '<rect x="162" y="220" width="174" height="128" rx="8" fill="#d9eef7" stroke="#5a4332" stroke-width="2.4"/>'
        '<rect x="174" y="246" width="150" height="8" fill="#c99b6d" stroke="#5a4332" stroke-width="1.6"/>'
        '<rect x="182" y="224" width="14" height="22" fill="#d98b78" stroke="#5a4332" stroke-width="1.4"/>'
        '<rect x="198" y="226" width="12" height="20" fill="#89b898" stroke="#5a4332" stroke-width="1.4"/>'
        '<rect x="212" y="222" width="15" height="24" fill="#ebc278" stroke="#5a4332" stroke-width="1.4"/>'
        '<rect x="230" y="226" width="13" height="20" fill="#8cb4cc" stroke="#5a4332" stroke-width="1.4"/>'
        '<rect x="174" y="294" width="150" height="8" fill="#c99b6d" stroke="#5a4332" stroke-width="1.6"/>'
        '<rect x="186" y="270" width="14" height="24" fill="#8cb4cc" stroke="#5a4332" stroke-width="1.4"/>'
        '<rect x="202" y="274" width="14" height="20" fill="#d98b78" stroke="#5a4332" stroke-width="1.4"/>'
        '<rect x="218" y="272" width="16" height="22" fill="#9bc79c" stroke="#5a4332" stroke-width="1.4"/>'
        # 中央温暖木门
        '<rect x="356" y="222" width="88" height="146" rx="8" fill="#c99464" stroke="#5a4332" stroke-width="2.4"/>'
        '<rect x="368" y="236" width="64" height="62" rx="5" fill="#fff2cc" stroke="#5a4332" stroke-width="2"/>'
        '<circle cx="432" cy="312" r="4" fill="#ffe194" stroke="#5a4332" stroke-width="1.6"/>'
        # 右侧书窗
        '<rect x="464" y="220" width="174" height="128" rx="8" fill="#d9eef7" stroke="#5a4332" stroke-width="2.4"/>'
        '<rect x="476" y="246" width="150" height="8" fill="#c99b6d" stroke="#5a4332" stroke-width="1.6"/>'
        '<rect x="486" y="224" width="14" height="22" fill="#ebc278" stroke="#5a4332" stroke-width="1.4"/>'
        '<rect x="502" y="226" width="13" height="20" fill="#c7b5d8" stroke="#5a4332" stroke-width="1.4"/>'
        '<rect x="518" y="222" width="14" height="24" fill="#89b898" stroke="#5a4332" stroke-width="1.4"/>'
        '<rect x="476" y="294" width="150" height="8" fill="#c99b6d" stroke="#5a4332" stroke-width="1.6"/>'
        '<rect x="492" y="272" width="15" height="22" fill="#d98b78" stroke="#5a4332" stroke-width="1.4"/>'
        '<rect x="510" y="274" width="14" height="20" fill="#8cb4cc" stroke="#5a4332" stroke-width="1.4"/>'
        # 暖黄壁灯
        '<circle cx="344" cy="216" r="8" fill="#ffe79e" stroke="#5a4332" stroke-width="1.8"/>'
        '<circle cx="456" cy="216" r="8" fill="#ffe79e" stroke="#5a4332" stroke-width="1.8"/>'
        # 前景安静石板街与门口阶梯书箱（两侧）
        '<rect x="0" y="368" width="800" height="192" fill="#e9decb" stroke="#5a4332" stroke-width="2.4"/>'
        '<rect x="176" y="374" width="76" height="44" rx="4" fill="#d9ae80" stroke="#5a4332" stroke-width="2.2"/>'
        '<rect x="184" y="358" width="14" height="18" fill="#d98b78" stroke="#5a4332" stroke-width="1.6"/>'
        '<rect x="200" y="360" width="14" height="16" fill="#8cb4cc" stroke="#5a4332" stroke-width="1.6"/>'
        '<rect x="216" y="356" width="14" height="20" fill="#9bc79c" stroke="#5a4332" stroke-width="1.6"/>'
        '<path d="M558,366 L584,366 L579,396 L563,396 Z" fill="#d68b67" stroke="#5a4332" stroke-width="2"/>'
        '<circle cx="571" cy="354" r="18" fill="#8fc294" stroke="#5a4332" stroke-width="2.2"/>'
    )
    return _wrap_scene(body, sky_top='#c7dfee', sky_mid='#e6f1f8', sky_bot='#faf3e6')


PRESET_SCENE_BUILDERS = {
    'river_spot': _scene_river_spot,
    'commercial_street': _scene_commercial_street,
    'coffee_shop': _scene_coffee_shop,
    'park': _scene_park,
    'market': _scene_market,
    'bookstore': _scene_bookstore,
}

# 5 套户外 SVG 积木底板固定交互槽位（含点击热点框与小人安全站位 char_spot）
OUTDOOR_TEMPLATE_SLOTS = {
    'waterfront': [
        {'slot_id': 'wf_1', 'x': 230, 'y': 378, 'w': 140, 'h': 72, 'char_spot': {'x': 248, 'y': 416}},
        {'slot_id': 'wf_2', 'x': 610, 'y': 336, 'w': 130, 'h': 72, 'char_spot': {'x': 560, 'y': 420}},
        {'slot_id': 'wf_3', 'x': 122, 'y': 416, 'w': 120, 'h': 72, 'char_spot': {'x': 176, 'y': 444}},
    ],
    'street': [
        {'slot_id': 'st_1', 'x': 170, 'y': 286, 'w': 150, 'h': 96, 'char_spot': {'x': 200, 'y': 424}},
        {'slot_id': 'st_2', 'x': 416, 'y': 286, 'w': 160, 'h': 96, 'char_spot': {'x': 416, 'y': 420}},
        {'slot_id': 'st_3', 'x': 642, 'y': 286, 'w': 150, 'h': 96, 'char_spot': {'x': 608, 'y': 424}},
    ],
    'park': [
        {'slot_id': 'pk_1', 'x': 272, 'y': 366, 'w': 140, 'h': 76, 'char_spot': {'x': 278, 'y': 424}},
        {'slot_id': 'pk_2', 'x': 596, 'y': 240, 'w': 140, 'h': 96, 'char_spot': {'x': 560, 'y': 418}},
        {'slot_id': 'pk_3', 'x': 418, 'y': 428, 'w': 140, 'h': 68, 'char_spot': {'x': 412, 'y': 438}},
    ],
    'indoor_shop': [
        {'slot_id': 'sh_1', 'x': 200, 'y': 204, 'w': 170, 'h': 110, 'char_spot': {'x': 234, 'y': 426}},
        {'slot_id': 'sh_2', 'x': 520, 'y': 224, 'w': 200, 'h': 110, 'char_spot': {'x': 518, 'y': 424}},
        {'slot_id': 'sh_3', 'x': 378, 'y': 336, 'w': 140, 'h': 72, 'char_spot': {'x': 386, 'y': 432}},
    ],
    'hillside': [
        {'slot_id': 'hs_1', 'x': 184, 'y': 352, 'w': 140, 'h': 82, 'char_spot': {'x': 222, 'y': 430}},
        {'slot_id': 'hs_2', 'x': 420, 'y': 330, 'w': 150, 'h': 82, 'char_spot': {'x': 414, 'y': 424}},
        {'slot_id': 'hs_3', 'x': 634, 'y': 348, 'w': 140, 'h': 82, 'char_spot': {'x': 590, 'y': 428}},
    ],
}

# 高频 6 大外出地点预置精绘交互点
PRESET_SCENE_INTERACTIONS = {
    'river_spot': [
        {
            'id': 'river_dock_fish', 'name': '河畔木栈钓位', 'action_type': 'gather_fish',
            'item_name': '小鲫鱼', 'cost': 0, 'desc': '支起钓竿垂钓，有机会钓起新鲜小鲫鱼或草鱼带回厨房。',
            'x': 232, 'y': 380, 'w': 146, 'h': 66, 'char_spot': {'x': 248, 'y': 412},
        },
        {
            'id': 'river_boat_view', 'name': '河湾小木舟', 'action_type': 'explore_view',
            'item_name': '', 'cost': 0, 'desc': '看着水波轻拍岸边与系泊小木舟，吹吹风发会儿呆。',
            'x': 612, 'y': 332, 'w': 126, 'h': 64, 'char_spot': {'x': 564, 'y': 418},
        },
        {
            'id': 'river_willow_rest', 'name': '垂柳树荫岸边', 'action_type': 'rest_soak',
            'item_name': '', 'cost': 0, 'desc': '在柳树荫下歇口气、听听水声恢复精力。',
            'x': 102, 'y': 362, 'w': 110, 'h': 86, 'char_spot': {'x': 162, 'y': 442},
        },
    ],
    'commercial_street': [
        {
            'id': 'street_snack_stall', 'name': '点心小卖部', 'action_type': 'buy_local',
            'item_name': '抹茶大福', 'cost': 16, 'desc': '挑点新鲜手作点心或零食装进背包。',
            'x': 140, 'y': 282, 'w': 156, 'h': 96, 'char_spot': {'x': 186, 'y': 424},
        },
        {
            'id': 'street_general_shop', 'name': '商业街杂货铺', 'action_type': 'buy_local',
            'item_name': '手账胶带', 'cost': 18, 'desc': '顺手淘些可爱日用小物带回小屋。',
            'x': 400, 'y': 282, 'w': 170, 'h': 104, 'char_spot': {'x': 410, 'y': 418},
        },
        {
            'id': 'street_craft_window', 'name': '手作小物橱窗', 'action_type': 'explore_view',
            'item_name': '', 'cost': 0, 'desc': '在暖色灯光橱窗前慢悠悠逛一圈，放松心情。',
            'x': 660, 'y': 286, 'w': 156, 'h': 96, 'char_spot': {'x': 612, 'y': 424},
        },
    ],
    'coffee_shop': [
        {
            'id': 'cafe_counter', 'name': '街角咖啡馆吧台', 'action_type': 'buy_local',
            'item_name': '热燕麦拿铁', 'cost': 22, 'desc': '点一杯现磨热拿铁或小甜点解解馋。',
            'x': 420, 'y': 296, 'w': 140, 'h': 100, 'char_spot': {'x': 418, 'y': 418},
        },
        {
            'id': 'cafe_patio_table', 'name': '露天双人圆桌', 'action_type': 'rest_soak',
            'item_name': '', 'cost': 0, 'desc': '在遮阳篷下的露天圆桌坐着吹风歇脚，慢慢回血。',
            'x': 144, 'y': 452, 'w': 118, 'h': 74, 'char_spot': {'x': 214, 'y': 452},
        },
        {
            'id': 'cafe_menu_board', 'name': '手写今日菜单', 'action_type': 'explore_view',
            'item_name': '', 'cost': 0, 'desc': '看看门口小黑板今天新上了什么季节限定饮品。',
            'x': 652, 'y': 438, 'w': 90, 'h': 86, 'char_spot': {'x': 584, 'y': 444},
        },
    ],
    'park': [
        {
            'id': 'park_bench', 'name': '林荫木长椅', 'action_type': 'rest_soak',
            'item_name': '', 'cost': 0, 'desc': '在树荫木椅上坐一会儿晒晒太阳，放松肩颈恢复精力。',
            'x': 274, 'y': 368, 'w': 132, 'h': 64, 'char_spot': {'x': 278, 'y': 424},
        },
        {
            'id': 'park_pavilion', 'name': '绿丘小木亭', 'action_type': 'explore_view',
            'item_name': '', 'cost': 0, 'desc': '远眺草坪与微风吹过的树梢，记录一段轻松好心情。',
            'x': 608, 'y': 224, 'w': 124, 'h': 92, 'char_spot': {'x': 566, 'y': 414},
        },
        {
            'id': 'park_stroll_path', 'name': '鹅卵石林荫道', 'action_type': 'explore_view',
            'item_name': '', 'cost': 0, 'desc': '沿着开满野花的鹅卵石小路散散步。',
            'x': 420, 'y': 438, 'w': 146, 'h': 62, 'char_spot': {'x': 412, 'y': 438},
        },
    ],
    'market': [
        {
            'id': 'market_veggie_stall', 'name': '新鲜果蔬摊', 'action_type': 'buy_local',
            'item_name': '新鲜番茄', 'cost': 10, 'desc': '挑点刚摘下来的新鲜蔬果带回去做菜。',
            'x': 224, 'y': 296, 'w': 210, 'h': 96, 'char_spot': {'x': 244, 'y': 424},
        },
        {
            'id': 'market_deli_stall', 'name': '熟食鲜花摊', 'action_type': 'buy_local',
            'item_name': '热葱油饼', 'cost': 14, 'desc': '顺手买份香气扑鼻的集市小吃。',
            'x': 576, 'y': 296, 'w': 210, 'h': 96, 'char_spot': {'x': 554, 'y': 424},
        },
        {
            'id': 'market_banner', 'name': '集市热闹街口', 'action_type': 'explore_view',
            'item_name': '', 'cost': 0, 'desc': '感受早市热热闹闹的烟火气。',
            'x': 400, 'y': 200, 'w': 160, 'h': 80, 'char_spot': {'x': 400, 'y': 416},
        },
    ],
    'bookstore': [
        {
            'id': 'book_window_left', 'name': '旧书落地橱窗', 'action_type': 'explore_view',
            'item_name': '', 'cost': 0, 'desc': '隔着玻璃挑挑书脊，看看有没有感兴趣的新书。',
            'x': 248, 'y': 284, 'w': 170, 'h': 110, 'char_spot': {'x': 266, 'y': 424},
        },
        {
            'id': 'book_crate', 'name': '门口阶梯书箱', 'action_type': 'buy_local',
            'item_name': '口袋散文集', 'cost': 24, 'desc': '从特价木书箱里淘一本合眼缘的小册子。',
            'x': 214, 'y': 386, 'w': 96, 'h': 64, 'char_spot': {'x': 286, 'y': 434},
        },
        {
            'id': 'book_porch', 'name': '暖灯木门廊', 'action_type': 'rest_soak',
            'item_name': '', 'cost': 0, 'desc': '在安静的旧书店门廊下翻两页书歇会儿。',
            'x': 400, 'y': 296, 'w': 110, 'h': 120, 'char_spot': {'x': 406, 'y': 420},
        },
    ],
}


# ==================== 3. 高频 7 大 2.5D 精绘固化家具/摆件（200x200） ====================

def _furn_succulent():
    """窗台多肉盆栽：2.5D 暖陶花盆 + 饱满莲座多肉与小卵石。"""
    body = (
        '<path d="M62,118 L138,118 L128,168 Q100,178 72,168 Z" fill="#d98e6a" stroke="#5a4332" stroke-width="2.6" stroke-linejoin="round"/>'
        '<ellipse cx="100" cy="118" rx="40" ry="13" fill="#e8a786" stroke="#5a4332" stroke-width="2.6"/>'
        '<ellipse cx="100" cy="118" rx="32" ry="9" fill="#8b694c"/>'
        # 多肉层叠叶片
        '<ellipse cx="78" cy="108" rx="16" ry="10" transform="rotate(-24 78 108)" fill="#89bd8f" stroke="#5a4332" stroke-width="2.2"/>'
        '<ellipse cx="122" cy="108" rx="16" ry="10" transform="rotate(24 122 108)" fill="#89bd8f" stroke="#5a4332" stroke-width="2.2"/>'
        '<ellipse cx="86" cy="96" rx="15" ry="10" transform="rotate(-14 86 96)" fill="#9fd0a1" stroke="#5a4332" stroke-width="2.2"/>'
        '<ellipse cx="114" cy="96" rx="15" ry="10" transform="rotate(14 114 96)" fill="#9fd0a1" stroke="#5a4332" stroke-width="2.2"/>'
        '<ellipse cx="100" cy="90" rx="12" ry="14" fill="#b4deb2" stroke="#5a4332" stroke-width="2.2"/>'
        '<circle cx="100" cy="88" r="5" fill="#d8f0cf" stroke="#5a4332" stroke-width="1.6"/>'
        # 花盆暖色饰带
        '<path d="M66,136 Q100,146 134,136" fill="none" stroke="#f7e8d0" stroke-width="3.2" stroke-linecap="round"/>'
    )
    return _wrap_furn(body, shadow_rx=42, shadow_ry=11)


def _furn_fish_tank():
    """小鱼缸：2.5D 等轴测木底座 + 清透玻璃缸、水草、两只小金鱼。"""
    body = (
        # 等轴测原木底座
        '<polygon points="48,150 100,128 152,150 100,172" fill="#e5c397" stroke="#5a4332" stroke-width="2.4" stroke-linejoin="round"/>'
        '<polygon points="48,150 100,172 100,180 48,158" fill="#c99f72" stroke="#5a4332" stroke-width="2.4" stroke-linejoin="round"/>'
        '<polygon points="100,172 152,150 152,158 100,180" fill="#b68c60" stroke="#5a4332" stroke-width="2.4" stroke-linejoin="round"/>'
        # 玻璃水体（2.5D 立方体）
        '<polygon points="56,96 100,78 144,96 100,114" fill="#dff4fc" stroke="#5a4332" stroke-width="2.2" stroke-linejoin="round"/>'
        '<polygon points="56,96 100,114 100,164 56,146" fill="#a8daf0" stroke="#5a4332" stroke-width="2.4" stroke-linejoin="round" opacity="0.88"/>'
        '<polygon points="100,114 144,96 144,146 100,164" fill="#89c5e2" stroke="#5a4332" stroke-width="2.4" stroke-linejoin="round" opacity="0.88"/>'
        # 水草与小卵石
        '<path d="M74,146 Q70,132 76,120 M82,150 Q86,134 80,124" fill="none" stroke="#6aa374" stroke-width="3" stroke-linecap="round"/>'
        '<path d="M124,146 Q128,132 122,122" fill="none" stroke="#5b9466" stroke-width="3" stroke-linecap="round"/>'
        # 两只小金鱼与泡泡
        '<ellipse cx="86" cy="126" rx="8" ry="4.5" fill="#f3976c" stroke="#5a4332" stroke-width="1.6"/>'
        '<polygon points="78,126 72,122 72,130" fill="#f3976c" stroke="#5a4332" stroke-width="1.4"/>'
        '<ellipse cx="118" cy="118" rx="7" ry="4" fill="#ffd478" stroke="#5a4332" stroke-width="1.6"/>'
        '<polygon points="125,118 130,114 130,122" fill="#ffd478" stroke="#5a4332" stroke-width="1.4"/>'
        '<circle cx="94" cy="112" r="2.2" fill="#ffffff" opacity="0.9"/>'
        '<circle cx="112" cy="106" r="1.8" fill="#ffffff" opacity="0.9"/>'
    )
    return _wrap_furn(body, shadow_rx=52, shadow_ry=14)


def _furn_tea_set():
    """粗陶茶具：2.5D 实木茶盘 + 粗陶茶壶 + 两只小茶杯 + 轻袅热气。"""
    body = (
        # 等轴测木茶盘
        '<polygon points="44,148 100,124 156,148 100,172" fill="#e4c194" stroke="#5a4332" stroke-width="2.5" stroke-linejoin="round"/>'
        '<polygon points="44,148 100,172 100,180 44,156" fill="#c79e70" stroke="#5a4332" stroke-width="2.4" stroke-linejoin="round"/>'
        '<polygon points="100,172 156,148 156,156 100,180" fill="#b48b5f" stroke="#5a4332" stroke-width="2.4" stroke-linejoin="round"/>'
        # 粗陶圆茶壶
        '<ellipse cx="90" cy="132" rx="22" ry="18" fill="#b99679" stroke="#5a4332" stroke-width="2.5"/>'
        '<ellipse cx="90" cy="116" rx="12" ry="5" fill="#d3b296" stroke="#5a4332" stroke-width="2.2"/>'
        '<circle cx="90" cy="110" r="3.8" fill="#a27d60" stroke="#5a4332" stroke-width="1.8"/>'
        '<path d="M68,128 Q54,122 56,112" fill="none" stroke="#5a4332" stroke-width="3.4" stroke-linecap="round"/>'
        '<path d="M110,122 Q124,124 122,136 Q120,144 108,142" fill="none" stroke="#5a4332" stroke-width="2.8" stroke-linecap="round"/>'
        # 两只粗陶小茶杯
        '<path d="M114,142 L130,142 L127,154 Q122,158 117,154 Z" fill="#efe2cd" stroke="#5a4332" stroke-width="2"/>'
        '<ellipse cx="122" cy="142" rx="8" ry="3" fill="#a9c99e" stroke="#5a4332" stroke-width="1.6"/>'
        '<path d="M88,150 L104,150 L101,162 Q96,166 91,162 Z" fill="#efe2cd" stroke="#5a4332" stroke-width="2"/>'
        '<ellipse cx="96" cy="150" rx="8" ry="3" fill="#a9c99e" stroke="#5a4332" stroke-width="1.6"/>'
        # 轻袅热气
        '<path d="M84,96 Q80,86 86,78 M98,98 Q102,88 96,80" fill="none" stroke="#b5a594" stroke-width="2.2" stroke-linecap="round"/>'
    )
    return _wrap_furn(body, shadow_rx=54, shadow_ry=14)


def _furn_fishing_rack():
    """便携钓具架：2.5D 原木立架 + 两根台钓竿 + 小渔线轮与装备箱。"""
    body = (
        # 木底座
        '<polygon points="56,158 100,140 144,158 100,176" fill="#dfb98c" stroke="#5a4332" stroke-width="2.4" stroke-linejoin="round"/>'
        '<polygon points="56,158 100,176 100,183 56,165" fill="#c39a6d" stroke="#5a4332" stroke-width="2.2"/>'
        '<polygon points="100,176 144,158 144,165 100,183" fill="#b0875b" stroke="#5a4332" stroke-width="2.2"/>'
        # 竖立木架支柱与横托
        '<rect x="74" y="84" width="10" height="72" rx="3" fill="#cfa476" stroke="#5a4332" stroke-width="2.2"/>'
        '<rect x="116" y="84" width="10" height="72" rx="3" fill="#c49769" stroke="#5a4332" stroke-width="2.2"/>'
        '<rect x="68" y="96" width="64" height="10" rx="3" fill="#e5c397" stroke="#5a4332" stroke-width="2.2"/>'
        # 两根台钓竿
        '<line x1="88" y1="158" x2="72" y2="38" stroke="#4d687d" stroke-width="3.6" stroke-linecap="round"/>'
        '<line x1="112" y1="158" x2="128" y2="42" stroke="#6c8d74" stroke-width="3.6" stroke-linecap="round"/>'
        '<circle cx="84" cy="126" r="6" fill="#f3d69b" stroke="#5a4332" stroke-width="1.8"/>'
        '<circle cx="116" cy="124" r="6" fill="#f3d69b" stroke="#5a4332" stroke-width="1.8"/>'
        # 底部便携钓具盒
        '<rect x="82" y="138" width="36" height="22" rx="4" fill="#89b7ce" stroke="#5a4332" stroke-width="2.2"/>'
        '<line x1="82" y1="146" x2="118" y2="146" stroke="#5a4332" stroke-width="1.8"/>'
        '<rect x="96" y="143" width="8" height="6" rx="1.5" fill="#ffe194" stroke="#5a4332" stroke-width="1.4"/>'
    )
    return _wrap_furn(body, shadow_rx=46, shadow_ry=12)


def _furn_whale_pillow():
    """蓝鲸抱枕 / 鲸鱼玩偶：圆滚滚柔和天蓝毛绒鲸鱼 + 奶白肚皮 + 豆豆眼。"""
    body = (
        # 圆润鲸鱼身
        '<path d="M46,144 C46,98 84,84 122,94 C146,100 156,120 154,142 C152,162 128,172 96,172 C66,172 46,162 46,144 Z" fill="#8bbcd9" stroke="#5a4332" stroke-width="2.6" stroke-linejoin="round"/>'
        # 翘起的小尾巴
        '<path d="M148,128 Q168,116 172,102 Q158,108 150,118 Q164,124 172,134 Q156,136 146,132 Z" fill="#7aaac8" stroke="#5a4332" stroke-width="2.2" stroke-linejoin="round"/>'
        # 奶白条纹肚皮
        '<path d="M52,148 C68,164 114,168 144,152 C136,168 112,172 92,172 C68,172 54,162 52,148 Z" fill="#fbf5e8" stroke="#5a4332" stroke-width="2"/>'
        # 侧鳍
        '<ellipse cx="94" cy="148" rx="16" ry="8" transform="rotate(18 94 148)" fill="#78a9c7" stroke="#5a4332" stroke-width="2.2"/>'
        # 豆豆眼、腮红与小微笑
        '<circle cx="72" cy="126" r="3.6" fill="#5a4332"/>'
        '<ellipse cx="66" cy="134" rx="5.5" ry="3.2" fill="#f3b2b8" opacity="0.72"/>'
        '<path d="M58,136 Q66,142 75,138" fill="none" stroke="#5a4332" stroke-width="2" stroke-linecap="round"/>'
        # 头顶小水花装饰
        '<path d="M98,86 Q94,74 86,74 M98,86 Q104,74 112,74" fill="none" stroke="#a6d5ec" stroke-width="2.6" stroke-linecap="round"/>'
    )
    return _wrap_furn(body, shadow_rx=54, shadow_ry=13)


def _furn_gramophone():
    """复古小留声机：2.5D 胡桃木底座 + 黑胶唱片 + 暖金色大喇叭。"""
    body = (
        # 2.5D 胡桃木音箱底座
        '<polygon points="56,144 100,124 144,144 100,164" fill="#d8a978" stroke="#5a4332" stroke-width="2.5" stroke-linejoin="round"/>'
        '<polygon points="56,144 100,164 100,180 56,160" fill="#bd8c5c" stroke="#5a4332" stroke-width="2.5" stroke-linejoin="round"/>'
        '<polygon points="100,164 144,144 144,160 100,180" fill="#a67749" stroke="#5a4332" stroke-width="2.5" stroke-linejoin="round"/>'
        # 摇柄
        '<path d="M132,162 L146,166 L146,156" fill="none" stroke="#5a4332" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/>'
        # 黑胶唱片
        '<ellipse cx="98" cy="140" rx="24" ry="11" fill="#4f4844" stroke="#5a4332" stroke-width="2"/>'
        '<ellipse cx="98" cy="140" rx="7" ry="3.5" fill="#e89a78"/>'
        # 黄铜支架与大喇叭
        '<path d="M120,136 Q134,116 116,96" fill="none" stroke="#c99b52" stroke-width="5" stroke-linecap="round"/>'
        '<path d="M120,136 Q134,116 116,96" fill="none" stroke="#5a4332" stroke-width="2" stroke-linecap="round"/>'
        '<path d="M114,98 L72,62 Q64,84 74,108 L114,104 Z" fill="#ebd088" stroke="#5a4332" stroke-width="2.5" stroke-linejoin="round"/>'
        '<ellipse cx="72" cy="85" rx="14" ry="24" transform="rotate(-10 72 85)" fill="#f7e2a8" stroke="#5a4332" stroke-width="2.5"/>'
        '<ellipse cx="74" cy="85" rx="6" ry="11" transform="rotate(-10 74 85)" fill="#c99f57"/>'
    )
    return _wrap_furn(body, shadow_rx=48, shadow_ry=13)


def _furn_calendar():
    """手绘日历：2.5D 桌面原木三角台历 + 柔和月份彩插 + 金属双环。"""
    body = (
        # 三角支架背面
        '<polygon points="74,98 134,106 146,168 88,162" fill="#cfa578" stroke="#5a4332" stroke-width="2.4" stroke-linejoin="round"/>'
        # 台历正面卡纸
        '<polygon points="56,102 126,92 138,164 66,174" fill="#fffaf0" stroke="#5a4332" stroke-width="2.6" stroke-linejoin="round"/>'
        # 顶部月历色条
        '<polygon points="58,102 126,92 129,112 61,122" fill="#e89f84" stroke="#5a4332" stroke-width="2.2" stroke-linejoin="round"/>'
        # 装订金属环
        '<circle cx="76" cy="98" r="4" fill="#f3d69b" stroke="#5a4332" stroke-width="1.8"/>'
        '<circle cx="94" cy="95" r="4" fill="#f3d69b" stroke="#5a4332" stroke-width="1.8"/>'
        '<circle cx="112" cy="93" r="4" fill="#f3d69b" stroke="#5a4332" stroke-width="1.8"/>'
        # 手绘网格与小红圈标记
        '<line x1="72" y1="134" x2="124" y2="126" stroke="#cbbba6" stroke-width="1.8"/>'
        '<line x1="75" y1="148" x2="127" y2="140" stroke="#cbbba6" stroke-width="1.8"/>'
        '<line x1="78" y1="162" x2="130" y2="154" stroke="#cbbba6" stroke-width="1.8"/>'
        '<circle cx="106" cy="144" r="6.5" fill="none" stroke="#e27a68" stroke-width="2.2"/>'
    )
    return _wrap_furn(body, shadow_rx=44, shadow_ry=11)


PRESET_FURNITURE_MATCHERS = (
    (('多肉', '盆栽', '仙人掌'), 'succulent', _furn_succulent),
    (('鱼缸', '水族'), 'fish_tank', _furn_fish_tank),
    (('茶具', '茶壶', '茶杯'), 'tea_set', _furn_tea_set),
    (('钓具', '钓竿', '鱼竿'), 'fishing_rack', _furn_fishing_rack),
    (('蓝鲸', '鲸鱼', '抱枕'), 'whale_pillow', _furn_whale_pillow),
    (('留声机', '唱片机', '黑胶'), 'gramophone', _furn_gramophone),
    (('日历', '台历'), 'calendar', _furn_calendar),
)


# ==================== 4. 冷门户外地点「SVG 积木拼装」（5 模板 + 8 积木） ====================

def _scene_prop_svg(prop_name, slot_idx, pal, sign_text=''):
    """将标准前景/中景矢量积木放置在安全左右侧槽位（绝不挡住中央 (400, 424) 小人站位）。"""
    # 左右侧安全锚点，slot_idx 0=左中景, 1=右中景, 2=左下/右下点缀
    coords = ((122, 344), (668, 344), (218, 366), (578, 366))
    cx, cy = coords[slot_idx % len(coords)]
    p = str(prop_name or '').strip().lower()

    if p == 'tree':
        return (
            f'<g transform="translate({cx},{cy})">'
            '<rect x="-8" y="-26" width="16" height="58" rx="4" fill="#b48358" stroke="#5a4332" stroke-width="2.2"/>'
            f'<circle cx="0" cy="-54" r="38" fill="{pal["leaf"]}" stroke="#5a4332" stroke-width="2.4"/>'
            f'<circle cx="-24" cy="-38" r="22" fill="{pal["leaf"]}" stroke="#5a4332" stroke-width="2"/>'
            '</g>'
        )
    if p == 'willow':
        return (
            f'<g transform="translate({cx},{cy})">'
            '<path d="M-4,34 Q0,-22 8,-66" fill="none" stroke="#9e724c" stroke-width="11" stroke-linecap="round"/>'
            f'<ellipse cx="6" cy="-74" rx="48" ry="30" fill="{pal["leaf"]}" stroke="#5a4332" stroke-width="2.2"/>'
            '<path d="M-24,-54 Q-28,-16 -22,12 M0,-50 Q-4,-10 2,18 M24,-54 Q28,-18 22,8" fill="none" stroke="#6ea072" stroke-width="2.2" stroke-linecap="round"/>'
            '</g>'
        )
    if p == 'lamp':
        return (
            f'<g transform="translate({cx},{cy})">'
            '<rect x="-4" y="-76" width="8" height="106" rx="3" fill="#6b6761" stroke="#5a4332" stroke-width="2"/>'
            '<circle cx="0" cy="-84" r="14" fill="#fff0b5" stroke="#5a4332" stroke-width="2.2"/>'
            '</g>'
        )
    if p == 'bench':
        return (
            f'<g transform="translate({cx},{cy + 14})">'
            '<rect x="-44" y="-14" width="88" height="12" rx="3" fill="#d9ad7c" stroke="#5a4332" stroke-width="2"/>'
            '<rect x="-48" y="2" width="96" height="11" rx="3" fill="#e6c093" stroke="#5a4332" stroke-width="2"/>'
            '<line x1="-36" y1="13" x2="-36" y2="28" stroke="#5a4332" stroke-width="2.8" stroke-linecap="round"/>'
            '<line x1="36" y1="13" x2="36" y2="28" stroke="#5a4332" stroke-width="2.8" stroke-linecap="round"/>'
            '</g>'
        )
    if p == 'awning':
        return (
            f'<g transform="translate({cx},{cy - 34})">'
            f'<path d="M-54,-12 L54,-12 L62,14 L-62,14 Z" fill="{pal["accent"]}" stroke="#5a4332" stroke-width="2.2" stroke-linejoin="round"/>'
            '<line x1="-46" y1="14" x2="-46" y2="66" stroke="#5a4332" stroke-width="2.4"/>'
            '<line x1="46" y1="14" x2="46" y2="66" stroke="#5a4332" stroke-width="2.4"/>'
            '</g>'
        )
    if p == 'lantern':
        return (
            f'<g transform="translate({cx},{cy - 20})">'
            '<rect x="-4" y="-44" width="8" height="86" rx="3" fill="#9c724d" stroke="#5a4332" stroke-width="2"/>'
            '<line x1="0" y1="-38" x2="24" y2="-38" stroke="#5a4332" stroke-width="2.4"/>'
            '<ellipse cx="24" cy="-22" rx="11" ry="14" fill="#ffe299" stroke="#5a4332" stroke-width="2"/>'
            '</g>'
        )
    if p == 'signpost':
        lbl = _esc(sign_text or '小憩之处', limit=6)
        return (
            f'<g transform="translate({cx},{cy + 10})">'
            '<rect x="-4" y="-20" width="8" height="52" rx="3" fill="#b98a5f" stroke="#5a4332" stroke-width="2"/>'
            '<rect x="-44" y="-36" width="88" height="28" rx="6" fill="#f7ead2" stroke="#5a4332" stroke-width="2.2"/>'
            f'<text x="0" y="-17" text-anchor="middle" font-size="12" font-weight="700" fill="#5a4332">{lbl}</text>'
            '</g>'
        )
    # bushes default
    return (
        f'<g transform="translate({cx},{cy + 34})">'
        f'<path d="M-38,10 Q-22,-18 0,4 Q20,-12 38,12 Z" fill="{pal["leaf"]}" stroke="#5a4332" stroke-width="2.2" stroke-linejoin="round"/>'
        '<circle cx="-12" cy="4" r="3.6" fill="#ffe18c"/><circle cx="14" cy="5" r="3.6" fill="#f7b7c4"/>'
        '</g>'
    )


def _scene_base_template(tpl, pal, sign_text=''):
    lbl = _esc(sign_text or '街角小店', limit=8)
    clouds = (
        '<path d="M104,92 Q128,70 162,78 Q190,64 218,82 Q234,88 224,102 Q162,110 104,92 Z" fill="#fffdf8" opacity="0.88"/>'
        '<path d="M538,84 Q560,66 592,74 Q616,62 642,78 Q658,84 648,98 Q590,106 538,84 Z" fill="#fffdf8" opacity="0.84"/>'
    )
    if tpl == 'waterfront':
        return (
            clouds
            + f'<path d="M0,248 Q160,180 360,224 Q580,174 800,226 L800,290 L0,290 Z" fill="{pal["hill_far"]}" stroke="#5a4332" stroke-width="2"/>'
            + f'<path d="M0,276 Q240,264 480,278 Q660,286 800,272 L800,390 L0,390 Z" fill="{pal["water_a"]}" stroke="#5a4332" stroke-width="2.4"/>'
            + '<path d="M160,316 Q230,308 300,316 M470,334 Q545,326 620,334" fill="none" stroke="#eef9ff" stroke-width="2.4" stroke-linecap="round" opacity="0.8"/>'
            + f'<path d="M0,384 Q220,364 420,378 Q620,390 800,370 L800,560 L0,560 Z" fill="{pal["ground"]}" stroke="#5a4332" stroke-width="2.4"/>'
        )
    if tpl == 'street':
        return (
            clouds
            + f'<rect x="74" y="168" width="212" height="198" rx="5" fill="{pal["wall"]}" stroke="#5a4332" stroke-width="2.4"/>'
            + f'<polygon points="62,172 296,172 284,136 74,136" fill="{pal["roof"]}" stroke="#5a4332" stroke-width="2.4" stroke-linejoin="round"/>'
            + f'<rect x="304" y="152" width="224" height="214" rx="5" fill="{pal["wall"]}" stroke="#5a4332" stroke-width="2.6"/>'
            + f'<polygon points="292,156 416,108 540,156" fill="{pal["accent"]}" stroke="#5a4332" stroke-width="2.6" stroke-linejoin="round"/>'
            + f'<rect x="344" y="176" width="144" height="30" rx="6" fill="#fffaf0" stroke="#5a4332" stroke-width="2"/>'
            + f'<text x="416" y="196" text-anchor="middle" font-size="14" font-weight="700" fill="#5a4332">{lbl}</text>'
            + '<rect x="378" y="256" width="76" height="110" rx="5" fill="#d5a678" stroke="#5a4332" stroke-width="2.2"/>'
            + f'<rect x="546" y="172" width="180" height="194" rx="5" fill="{pal["wall"]}" stroke="#5a4332" stroke-width="2.4"/>'
            + f'<polygon points="536,176 736,176 724,142 546,142" fill="{pal["roof"]}" stroke="#5a4332" stroke-width="2.4" stroke-linejoin="round"/>'
            + f'<rect x="0" y="366" width="800" height="194" fill="{pal["ground"]}" stroke="#5a4332" stroke-width="2.4"/>'
        )
    if tpl == 'indoor_shop':
        return (
            f'<rect x="0" y="0" width="800" height="368" fill="{pal["wall"]}"/>'
            + '<rect x="0" y="314" width="800" height="54" fill="#e6cfa9" stroke="#5a4332" stroke-width="2"/>'
            + '<rect x="86" y="88" width="212" height="148" rx="8" fill="#d7eef8" stroke="#5a4332" stroke-width="2.6"/>'
            + '<line x1="192" y1="88" x2="192" y2="236" stroke="#5a4332" stroke-width="2.2"/>'
            + '<line x1="86" y1="162" x2="298" y2="162" stroke="#5a4332" stroke-width="2.2"/>'
            + '<rect x="354" y="122" width="354" height="164" rx="8" fill="#efe2cb" stroke="#5a4332" stroke-width="2.4"/>'
            + '<line x1="370" y1="176" x2="692" y2="176" stroke="#c79e70" stroke-width="6"/>'
            + '<line x1="370" y1="232" x2="692" y2="232" stroke="#c79e70" stroke-width="6"/>'
            + f'<rect x="444" y="64" width="174" height="34" rx="8" fill="#fffaf0" stroke="#5a4332" stroke-width="2.2"/>'
            + f'<text x="531" y="86" text-anchor="middle" font-size="14" font-weight="700" fill="#5a4332">{lbl}</text>'
            + f'<rect x="0" y="368" width="800" height="192" fill="{pal["ground"]}" stroke="#5a4332" stroke-width="2.4"/>'
        )
    if tpl == 'hillside':
        return (
            clouds
            + f'<path d="M0,254 Q170,152 380,210 Q590,144 800,218 L800,340 L0,340 Z" fill="{pal["hill_far"]}" stroke="#5a4332" stroke-width="2.2"/>'
            + f'<path d="M0,310 Q220,248 450,290 Q660,260 800,298 L800,560 L0,560 Z" fill="{pal["hill_near"]}" stroke="#5a4332" stroke-width="2.4"/>'
            + f'<path d="M0,456 Q240,382 430,404 Q620,424 800,384 L800,486 Q600,516 410,492 Q210,472 0,534 Z" fill="{pal["ground"]}" stroke="#5a4332" stroke-width="2.2"/>'
        )
    # park default
    return (
        clouds
        + f'<path d="M0,264 Q190,196 410,238 Q620,190 800,244 L800,340 L0,340 Z" fill="{pal["hill_far"]}" stroke="#5a4332" stroke-width="2.2"/>'
        + f'<path d="M0,312 Q240,286 480,308 Q660,320 800,294 L800,560 L0,560 Z" fill="{pal["hill_near"]}" stroke="#5a4332" stroke-width="2.4"/>'
        + f'<path d="M0,446 Q210,386 410,402 Q610,418 800,380 L800,472 Q600,504 400,488 Q200,472 0,522 Z" fill="{pal["ground"]}" stroke="#5a4332" stroke-width="2.2"/>'
    )


def guess_scene_spec(place_name):
    """离线/无模型时的确定性关键词选模板兜底（同样产出统一暖棕绘本风 SVG）。"""
    name = str(place_name or '').strip()
    tpl = 'park'
    pal = 'fresh_day'
    props = ['tree', 'bench', 'signpost']
    if any(k in name for k in ('水', '河', '湖', '海', '溪', '桥', '港', '池')):
        tpl, pal, props = 'waterfront', 'fresh_day', ['willow', 'signpost', 'bushes']
    elif any(k in name for k in ('店', '馆', '厅', '室', '吧', '铺', '屋', '坊')):
        tpl, pal, props = 'indoor_shop', 'cozy_wood', ['lamp', 'bushes']
    elif any(k in name for k in ('街', '巷', '路', '广场', '城', '站', '集')):
        tpl, pal, props = 'street', 'cozy_wood', ['lamp', 'lantern', 'signpost']
    elif any(k in name for k in ('山', '岭', '坡', '林', '谷', '郊', '田', '寺', '神社')):
        tpl, pal, props = 'hillside', 'warm_sunset', ['tree', 'signpost', 'bushes']
    elif any(k in name for k in ('樱', '花', '春')):
        tpl, pal, props = 'park', 'spring_sakura', ['tree', 'bench', 'signpost']
    return {'template': tpl, 'palette': pal, 'props': props, 'sign_text': name[:6] or '外面'}


def compose_scene_svg(spec, place_name=''):
    """根据极简 JSON 规格确定性拼装 800x560 绘本风户外 SVG（零模型坐标生成）。"""
    fallback = guess_scene_spec(place_name)
    d = spec if isinstance(spec, dict) else {}
    tpl = str(d.get('template') or fallback['template']).strip().lower()
    if tpl not in ('waterfront', 'street', 'park', 'indoor_shop', 'hillside'):
        tpl = fallback['template']
    pal_key = str(d.get('palette') or fallback['palette']).strip().lower()
    pal = SCENE_PALETTES.get(pal_key) or SCENE_PALETTES[fallback['palette']]
    raw_props = d.get('props')
    if not isinstance(raw_props, list) or not raw_props:
        raw_props = fallback['props']
    allowed_props = {'tree', 'willow', 'lamp', 'bench', 'awning', 'signpost', 'bushes', 'lantern'}
    props = []
    for p in raw_props:
        pk = str(p or '').strip().lower()
        if pk in allowed_props and pk not in props:
            props.append(pk)
        if len(props) >= 3:
            break
    if not props:
        props = fallback['props'][:3]
    sign_text = str(d.get('sign_text') or place_name or fallback['sign_text']).strip()[:8]

    base = _scene_base_template(tpl, pal, sign_text=sign_text)
    prop_layers = ''.join(_scene_prop_svg(pr, idx, pal, sign_text=sign_text) for idx, pr in enumerate(props))
    return _wrap_scene(base + prop_layers, sky_top=pal['sky_top'], sky_mid=pal['sky_mid'], sky_bot=pal['sky_bot'])


# ==================== 5. 冷门家具/礼物「2.5D 矢量模板 + 配色/铭牌定制」（6 套模板） ====================

def guess_furniture_spec(item_name, category='decoration'):
    name = str(item_name or '').strip()
    tpl = 'gift_stand'
    pal = 'cream'
    if any(k in name for k in ('花', '草', '植', '树', '盆', '竹', '蕨', '叶', '仙人')):
        tpl, pal = 'plant', 'sage'
    elif any(k in name for k in ('偶', '熊', '猫', '兔', '狗', '枕', '毛绒', '娃娃', '公仔', '手办')):
        tpl, pal = 'plush', 'peach'
    elif any(k in name for k in ('杯', '壶', '茶', '碗', '盘', '咖啡', '餐', '瓶', '酒')):
        tpl, pal = 'teaware', 'cream'
    elif any(k in name for k in ('书', '架', '柜', '盒', '箱', '画', '相框', '本', '谱')):
        tpl, pal = 'shelf', 'amber'
    elif any(k in name for k in ('灯', '音', '机', '钟', '表', '香薰', '蜡烛', '风铃')):
        tpl, pal = 'lamp_audio', 'amber'
    elif any(k in name for k in ('蓝', '海', '星', '云', '水', '冰')):
        pal = 'sky'
    elif any(k in name for k in ('紫', '梦', '夜')):
        pal = 'lavender'
    return {'template': tpl, 'palette': pal, 'label': name[:4]}


def compose_furniture_svg(spec, item_name='', category='decoration'):
    """根据极简 JSON 规格确定性生成 200x200 底部锚点 (100,180) 的 2.5D 绘本摆件 SVG。"""
    fb = guess_furniture_spec(item_name, category)
    d = spec if isinstance(spec, dict) else {}
    tpl = str(d.get('template') or fb['template']).strip().lower()
    if tpl not in ('plant', 'plush', 'teaware', 'shelf', 'lamp_audio', 'gift_stand'):
        tpl = fb['template']
    pal_key = str(d.get('palette') or fb['palette']).strip().lower()
    c = FURN_PALETTES.get(pal_key) or FURN_PALETTES[fb['palette']]
    lbl = _esc(d.get('label') or item_name or '', limit=4)

    if tpl == 'plant':
        body = (
            f'<path d="M64,118 L136,118 L126,168 Q100,178 74,168 Z" fill="{c["wood"]}" stroke="#5a4332" stroke-width="2.6" stroke-linejoin="round"/>'
            f'<ellipse cx="100" cy="118" rx="38" ry="12" fill="{c["light"]}" stroke="#5a4332" stroke-width="2.5"/>'
            '<ellipse cx="100" cy="118" rx="30" ry="8" fill="#8b694c"/>'
            '<path d="M100,118 Q98,92 100,66" fill="none" stroke="#5a4332" stroke-width="2.6" stroke-linecap="round"/>'
            f'<ellipse cx="78" cy="96" rx="22" ry="12" transform="rotate(-24 78 96)" fill="{c["main"]}" stroke="#5a4332" stroke-width="2.4"/>'
            f'<ellipse cx="122" cy="94" rx="22" ry="12" transform="rotate(24 122 94)" fill="{c["dark"]}" stroke="#5a4332" stroke-width="2.4"/>'
            f'<ellipse cx="100" cy="70" rx="16" ry="20" fill="{c["main"]}" stroke="#5a4332" stroke-width="2.4"/>'
            f'<circle cx="100" cy="64" r="6" fill="{c["accent"]}" stroke="#5a4332" stroke-width="1.8"/>'
        )
        return _wrap_furn(body, shadow_rx=42, shadow_ry=11)

    if tpl == 'plush':
        body = (
            f'<circle cx="72" cy="86" r="15" fill="{c["main"]}" stroke="#5a4332" stroke-width="2.4"/>'
            f'<circle cx="128" cy="86" r="15" fill="{c["main"]}" stroke="#5a4332" stroke-width="2.4"/>'
            f'<ellipse cx="100" cy="136" rx="40" ry="36" fill="{c["main"]}" stroke="#5a4332" stroke-width="2.6"/>'
            f'<ellipse cx="100" cy="146" rx="22" ry="18" fill="{c["light"]}"/>'
            f'<circle cx="100" cy="102" r="28" fill="{c["main"]}" stroke="#5a4332" stroke-width="2.6"/>'
            '<circle cx="90" cy="100" r="3.4" fill="#5a4332"/><circle cx="110" cy="100" r="3.4" fill="#5a4332"/>'
            '<ellipse cx="82" cy="108" rx="4.8" ry="2.8" fill="#f3a9b0" opacity="0.72"/>'
            '<ellipse cx="118" cy="108" rx="4.8" ry="2.8" fill="#f3a9b0" opacity="0.72"/>'
            '<path d="M95,108 Q100,113 105,108" fill="none" stroke="#5a4332" stroke-width="2" stroke-linecap="round"/>'
            f'<path d="M84,128 Q100,136 116,128" fill="none" stroke="{c["accent"]}" stroke-width="5" stroke-linecap="round"/>'
        )
        return _wrap_furn(body, shadow_rx=44, shadow_ry=12)

    if tpl == 'teaware':
        body = (
            f'<polygon points="48,150 100,128 152,150 100,172" fill="{c["wood"]}" stroke="#5a4332" stroke-width="2.4" stroke-linejoin="round"/>'
            f'<polygon points="48,150 100,172 100,180 48,158" fill="{c["wood_d"]}" stroke="#5a4332" stroke-width="2.2"/>'
            f'<polygon points="100,172 152,150 152,158 100,180" fill="#a87e54" stroke="#5a4332" stroke-width="2.2"/>'
            f'<path d="M74,114 L118,114 L114,152 Q96,162 78,152 Z" fill="{c["main"]}" stroke="#5a4332" stroke-width="2.5" stroke-linejoin="round"/>'
            f'<ellipse cx="96" cy="114" rx="22" ry="7" fill="{c["light"]}" stroke="#5a4332" stroke-width="2.2"/>'
            '<path d="M117,122 Q132,124 130,138 Q128,146 115,144" fill="none" stroke="#5a4332" stroke-width="2.8" stroke-linecap="round"/>'
            '<path d="M90,98 Q86,88 92,80 M104,98 Q108,88 102,80" fill="none" stroke="#b5a594" stroke-width="2.2" stroke-linecap="round"/>'
        )
        return _wrap_furn(body, shadow_rx=50, shadow_ry=13)

    if tpl == 'shelf':
        body = (
            f'<polygon points="52,96 100,76 148,96 100,116" fill="{c["wood"]}" stroke="#5a4332" stroke-width="2.4" stroke-linejoin="round"/>'
            f'<polygon points="52,96 100,116 100,178 52,158" fill="{c["light"]}" stroke="#5a4332" stroke-width="2.4" stroke-linejoin="round"/>'
            f'<polygon points="100,116 148,96 148,158 100,178" fill="{c["wood_d"]}" stroke="#5a4332" stroke-width="2.4" stroke-linejoin="round"/>'
            '<line x1="56" y1="128" x2="98" y2="146" stroke="#5a4332" stroke-width="2.4"/>'
            f'<polygon points="62,108 72,112 72,134 62,130" fill="{c["main"]}" stroke="#5a4332" stroke-width="1.8"/>'
            f'<polygon points="74,112 84,116 84,138 74,134" fill="{c["accent"]}" stroke="#5a4332" stroke-width="1.8"/>'
            f'<polygon points="86,118 96,122 96,144 86,140" fill="{c["dark"]}" stroke="#5a4332" stroke-width="1.8"/>'
        )
        return _wrap_furn(body, shadow_rx=50, shadow_ry=14)

    if tpl == 'lamp_audio':
        body = (
            f'<ellipse cx="100" cy="164" rx="28" ry="11" fill="{c["wood"]}" stroke="#5a4332" stroke-width="2.5"/>'
            '<rect x="94" y="114" width="12" height="48" rx="4" fill="#c99f72" stroke="#5a4332" stroke-width="2.4"/>'
            f'<path d="M62,118 L76,72 L124,72 L138,118 Q100,128 62,118 Z" fill="{c["light"]}" stroke="#5a4332" stroke-width="2.6" stroke-linejoin="round"/>'
            f'<path d="M68,104 Q100,112 132,104" fill="none" stroke="{c["accent"]}" stroke-width="4"/>'
            '<circle cx="100" cy="96" r="14" fill="#ffe9a3" opacity="0.55"/>'
        )
        return _wrap_furn(body, shadow_rx=38, shadow_ry=11)

    # gift_stand default: 2.5D 温暖原木展示台 + 精致丝带礼盒/小摆件 + 短铭牌
    body = (
        f'<polygon points="52,144 100,124 148,144 100,164" fill="{c["wood"]}" stroke="#5a4332" stroke-width="2.5" stroke-linejoin="round"/>'
        f'<polygon points="52,144 100,164 100,178 52,158" fill="{c["wood_d"]}" stroke="#5a4332" stroke-width="2.4" stroke-linejoin="round"/>'
        f'<polygon points="100,164 148,144 148,158 100,178" fill="#a87e54" stroke="#5a4332" stroke-width="2.4" stroke-linejoin="round"/>'
        f'<polygon points="68,104 100,90 132,104 100,118" fill="{c["light"]}" stroke="#5a4332" stroke-width="2.4" stroke-linejoin="round"/>'
        f'<polygon points="68,104 100,118 100,148 68,134" fill="{c["main"]}" stroke="#5a4332" stroke-width="2.4" stroke-linejoin="round"/>'
        f'<polygon points="100,118 132,104 132,134 100,148" fill="{c["dark"]}" stroke="#5a4332" stroke-width="2.4" stroke-linejoin="round"/>'
        f'<path d="M84,96 L116,110 M116,96 L84,110" stroke="{c["accent"]}" stroke-width="3.6" stroke-linecap="round"/>'
        f'<ellipse cx="92" cy="90" rx="9" ry="5" transform="rotate(-20 92 90)" fill="{c["accent"]}" stroke="#5a4332" stroke-width="1.8"/>'
        f'<ellipse cx="108" cy="90" rx="9" ry="5" transform="rotate(20 108 90)" fill="{c["accent"]}" stroke="#5a4332" stroke-width="1.8"/>'
        + (f'<rect x="64" y="150" width="72" height="18" rx="4" fill="#fffaf0" stroke="#5a4332" stroke-width="1.6"/>'
           f'<text x="100" y="163" text-anchor="middle" font-size="10" font-weight="700" fill="#5a4332">{lbl}</text>' if lbl else '')
    )
    return _wrap_furn(body, shadow_rx=50, shadow_ry=13)


# ==================== 6. 公共查找、JSON 提取与预置资产落盘 ====================

def extract_json_object(raw_text):
    """从模型响应中容错提取首个 JSON 对象（兼容 markdown 代码块或短说明）。"""
    s = str(raw_text or '').strip()
    if not s:
        return None
    m = re.search(r'\{[\s\S]*\}', s)
    if not m:
        return None
    try:
        obj = json.loads(m.group(0))
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


def get_preset_scene_svg(loc_id):
    builder = PRESET_SCENE_BUILDERS.get(str(loc_id or '').strip())
    return builder() if callable(builder) else None


def build_scene_interactions(spec, place_name='', loc_id=''):
    """为高频地点返回预置精绘交互点，或将冷门地点的 JSON 交互绑定到对应底板固定槽位。"""
    lid = str(loc_id or '').strip()
    if lid in PRESET_SCENE_INTERACTIONS:
        return [dict(item, char_spot=dict(item['char_spot'])) for item in PRESET_SCENE_INTERACTIONS[lid]]

    fb = guess_scene_spec(place_name)
    d = spec if isinstance(spec, dict) else {}
    tpl = str(d.get('template') or fb['template']).strip().lower()
    if tpl not in OUTDOOR_TEMPLATE_SLOTS:
        tpl = fb['template']
    slots = OUTDOOR_TEMPLATE_SLOTS[tpl]
    pname = str(place_name or fb['sign_text'] or '外面').strip()[:16]
    is_hot_spring = any(k in pname for k in ('温泉', '汤屋', '泡汤', '热泉', '浴场'))

    allowed_types = ('gather_fish', 'buy_local', 'rest_soak', 'explore_view')
    raw_list = d.get('interactions') if isinstance(d.get('interactions'), list) else []
    cleaned = []
    for idx, it in enumerate(raw_list[:len(slots)]):
        if not isinstance(it, dict):
            continue
        atype = str(it.get('action_type') or 'explore_view').strip().lower()
        if atype not in allowed_types:
            atype = 'explore_view'
        sl = slots[idx]
        nm = str(it.get('name') or '').strip()[:16] or ('%s角落' % pname)
        iid = re.sub(r'[^a-zA-Z0-9_-]+', '_', str(it.get('id') or f'{tpl}_pt_{idx + 1}')).strip('_')[:28] or f'{tpl}_pt_{idx + 1}'
        try:
            cost = max(0.0, min(80.0, float(it.get('cost', 0) or 0)))
        except (TypeError, ValueError):
            cost = 0.0
        entry = {
            'id': iid,
            'name': nm,
            'action_type': atype,
            'item_name': str(it.get('item_name') or '').strip()[:16],
            'cost': round(cost, 1) if atype == 'buy_local' else 0,
            'desc': str(it.get('desc') or '').strip()[:60] or ('在%s附近逛逛体验一下。' % nm),
            'x': sl['x'],
            'y': sl['y'],
            'w': sl['w'],
            'h': sl['h'],
            'char_spot': dict(sl['char_spot']),
        }
        if is_hot_spring and atype == 'rest_soak':
            entry['warm_soak'] = True
        cleaned.append(entry)

    if len(cleaned) >= 2:
        return cleaned

    # 离线或模型未提供足够交互点时，按底板类型确定性生成 2~3 个贴合场景的真实交互点
    defaults = []
    if is_hot_spring:
        defaults = [
            {'id': f'{tpl}_soak', 'name': f'{pname}露天汤池', 'action_type': 'rest_soak', 'item_name': '', 'cost': 0,
             'desc': '泡一泡暖融融的汤池，放松身心并留下一身暖意。', 'warm_soak': True},
            {'id': f'{tpl}_drink', 'name': '汤屋小卖部', 'action_type': 'buy_local', 'item_name': '冰牛奶', 'cost': 12,
             'desc': '泡完汤来一瓶冰冰凉凉的小饮料。'},
            {'id': f'{tpl}_view', 'name': '檐下观景廊', 'action_type': 'explore_view', 'item_name': '', 'cost': 0,
             'desc': '坐在木廊下吹吹凉风、看看水汽袅袅升起。'},
        ]
    elif tpl == 'waterfront':
        defaults = [
            {'id': f'{tpl}_fish', 'name': f'{pname}垂钓位', 'action_type': 'gather_fish', 'item_name': '小鲫鱼', 'cost': 0,
             'desc': '在水岸边甩竿垂钓，顺手带条新鲜鱼回厨房。'},
            {'id': f'{tpl}_view', 'name': f'{pname}水岸风光', 'action_type': 'explore_view', 'item_name': '', 'cost': 0,
             'desc': '看着水面波光发会儿呆，吹吹水边微风。'},
            {'id': f'{tpl}_rest', 'name': '岸边树荫石凳', 'action_type': 'rest_soak', 'item_name': '', 'cost': 0,
             'desc': '在水边树荫下坐着歇歇脚，恢复一点精力。'},
        ]
    elif tpl in ('street', 'indoor_shop'):
        defaults = [
            {'id': f'{tpl}_buy', 'name': f'{pname}特色柜台', 'action_type': 'buy_local', 'item_name': f'{pname[:4]}点心', 'cost': 18,
             'desc': '挑一份当地特色小吃或手作小物带回去。'},
            {'id': f'{tpl}_view', 'name': f'{pname}橱窗角落', 'action_type': 'explore_view', 'item_name': '', 'cost': 0,
             'desc': '慢悠悠看看店里和街角的精致陈设。'},
            {'id': f'{tpl}_rest', 'name': '门口休憩小座', 'action_type': 'rest_soak', 'item_name': '', 'cost': 0,
             'desc': '在安静的小座位上歇口气看看来往风景。'},
        ]
    else:
        defaults = [
            {'id': f'{tpl}_rest', 'name': f'{pname}休憩亭椅', 'action_type': 'rest_soak', 'item_name': '', 'cost': 0,
             'desc': '在树荫或小亭里坐着吹风歇息，慢慢恢复精力。'},
            {'id': f'{tpl}_view', 'name': f'{pname}观景处', 'action_type': 'explore_view', 'item_name': '', 'cost': 0,
             'desc': '驻足看看远处的云与绿意，记下一段好心情。'},
        ]
    out = []
    for idx, df in enumerate(defaults[:len(slots)]):
        sl = slots[idx]
        item = dict(df, x=sl['x'], y=sl['y'], w=sl['w'], h=sl['h'], char_spot=dict(sl['char_spot']))
        out.append(item)
    return out


def get_preset_furniture_key_and_svg(item_name):
    name = str(item_name or '').strip()
    for tokens, key, builder in PRESET_FURNITURE_MATCHERS:
        if any(t in name for t in tokens):
            return key, builder()
    return None, None


def ensure_preset_files(data_dir):
    """将 6 个高频户外场景与 7 个高频摆件精绘 SVG 固化落盘到 data/world_assets/presets/。"""
    base = os.path.join(data_dir or 'data', 'world_assets', 'presets')
    sc_dir = os.path.join(base, 'scenes')
    fn_dir = os.path.join(base, 'furniture')
    written = {'scenes': [], 'furniture': []}
    for sid, builder in PRESET_SCENE_BUILDERS.items():
        fp = os.path.join(sc_dir, f'{sid}.svg')
        io_util.atomic_write_text(fp, builder())
        written['scenes'].append(fp)
    for _tokens, fkey, builder in PRESET_FURNITURE_MATCHERS:
        fp = os.path.join(fn_dir, f'{fkey}.svg')
        io_util.atomic_write_text(fp, builder())
        written['furniture'].append(fp)
    return written
