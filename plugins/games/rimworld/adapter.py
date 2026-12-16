# -*- coding: utf-8 -*-
"""RimWorld（环世界）标准游戏插件适配器（纯 Python 标准库，PyInstaller 兼容）。

- 严禁直接访问 memory.db / space.py / world_state.json；
- 配置、往局战绩与局末情景记忆统一交由 GamePluginManager 通过 ctx 托管；
- copilot 模式：23 工具安全白名单；
- auto 模式：通过 tools/list 动态解锁全部游戏内操作，同时硬黑名单拦截 restart_game 与 regenerate_map。
"""
import difflib
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime

DEFAULT_URL = 'http://127.0.0.1:9877'
DEFAULT_MODE = 'copilot'
DEFAULT_AUTO_INTERVAL_SEC = 40
_VALID_MODES = frozenset({'copilot', 'auto'})
_POLL_INTERVAL_SEC = 10.0
_NOTIFY_COOLDOWN_SEC = 120.0
_MAX_RECENT_LOGS = 8
_MAX_RECENT_REPORTS = 4
_MAX_FAILURES = 3

# auto 模式永久硬黑名单：严禁毁档/重生成地图调试工具
AUTO_HARD_BLOCKED_TOOLS = frozenset({
    'restart_game',
    'regenerate_map',
})

# copilot 聊天直控 23 工具安全白名单
WHITELIST_TOOLS = (
    # 只读与查询（8）
    {'name': 'check_colony', 'group': 'read', 'desc': '获取殖民地当前需关注的警报与提醒', 'params': '{}'},
    {'name': 'get_colonists', 'group': 'read', 'desc': '获取所有殖民者的 ID、姓名、心情、健康、技能与当前任务', 'params': '{"colonist_name": "可选名称过滤"}'},
    {'name': 'get_colonist_health', 'group': 'read', 'desc': '获取指定殖民者的详细伤势与健康报告', 'params': '{"colonist_id": 整数ID(可选), "colonist_name": "姓名(可选)"}'},
    {'name': 'get_resources', 'group': 'read', 'desc': '获取殖民地资源库存报告', 'params': '{"page": 1(可选), "page_size": 50(可选)}'},
    {'name': 'get_notifications', 'group': 'read', 'desc': '列出游戏内未关闭信封通知与活跃警报', 'params': '{}'},
    {'name': 'list_construction', 'group': 'read', 'desc': '列出地图上未完成的建造蓝图与框架进度', 'params': '{"status": "all|blueprint|frame"(可选), "keyword": "可选"}'},
    {'name': 'list_research_projects', 'group': 'read', 'desc': '列出可研究/已完成的研究项目及 defName', 'params': '{"filter": "available|completed|all"(可选), "search": "关键词"(可选), "page": 1, "page_size": 10}'},
    {'name': 'find_pawn', 'group': 'read', 'desc': '搜索地图生物，返回精确 [x,y] 坐标和 ID', 'params': '{"name": ".*或名称(必填)", "kind": "colonist|enemy|animal|visitor|prisoner|all"(可选)}'},
    # 空间坐标探测（3）
    {'name': 'get_structure_layout', 'group': 'probe', 'desc': '查看地图建筑结构布局', 'params': '{"pos_x": 整数(可选), "pos_y": 整数(可选), "end_x": 整数(可选), "end_y": 整数(可选)}'},
    {'name': 'fertility_grid', 'group': 'probe', 'desc': '查询 32x32 Chunk 肥沃度网格（chunk_id 格式 "X_Z"）', 'params': '{"chunk_id": "X_Z"(必填)}'},
    {'name': 'find_mineable', 'group': 'probe', 'desc': '扫描全图可挖掘矿脉，传 defName 可查坐标', 'params': '{"keyword": "可选", "defName": "可选", "page": 1}'},
    # 开局解禁与经营（8）
    {'name': 'allow_all_items', 'group': 'manage', 'desc': '一键解禁地图上所有被禁止的物资', 'params': '{}'},
    {'name': 'create_stockpile', 'group': 'manage', 'desc': '创建物品储藏区（室外 default 传 skip_room_check=true）', 'params': '{"pos_x": 整数, "pos_y": 整数, "end_x": 整数(可选), "end_y": 整数(可选), "preset": "default|dumping|corpse", "skip_room_check": true}'},
    {'name': 'designate_build', 'group': 'manage', 'desc': '在指定坐标放置建造蓝图（SleepingSpot/Bed/HorseshoesPin/Campfire/Wall/Door）', 'params': '{"thingDef_name": "defName(必填)", "pos_x": 整数, "pos_y": 整数, "stuff_defName": "WoodLog|Steel(可选)", "check_plan": false}'},
    {'name': 'set_work_priority', 'group': 'manage', 'desc': '批量设置殖民者工作优先级（0不做,1最高,4最低）', 'params': '{"colonist_id": 整数ID(必填), "priorities": [{"work_type": "Cooking|Construction|...", "priority": 1..4}]}'},
    {'name': 'set_research_project', 'group': 'manage', 'desc': '设置当前研究项目', 'params': '{"project_defName": "研究项目defName(必填)"}'},
    {'name': 'create_growing_zone', 'group': 'manage', 'desc': '在指定矩形区域创建种植区（如 Plant_Rice / Plant_Potato）', 'params': '{"pos_x": 整数, "pos_y": 整数, "end_x": 整数(可选), "end_y": 整数(可选), "plant_defName": "Plant_Rice"}'},
    {'name': 'designate_harvest', 'group': 'manage', 'desc': '标记指定区域已成熟作物进行收割', 'params': '{"pos_x": 整数, "pos_y": 整数, "end_x": 整数(可选), "end_y": 整数(可选)}'},
    {'name': 'designate_mine', 'group': 'manage', 'desc': '标记指定区域的岩石/矿物进行开采', 'params': '{"pos_x": 整数, "pos_y": 整数, "end_x": 整数(可选), "end_y": 整数(可选)}'},
    # 战斗 / 急救 / 时间（4）
    {'name': 'draft_pawn', 'group': 'combat', 'desc': '征召或解除征召殖民者', 'params': '{"drafted": true|false(必填), "thing_id": 整数(可选), "colonist_ids": [ID列表](可选)}'},
    {'name': 'tend_now', 'group': 'combat', 'desc': '指定医生立即现场包扎伤员', 'params': '{"doctor_id": 整数ID(必填), "patient_id": 整数ID(必填), "use_medicine": true(可选)}'},
    {'name': 'rescue_pawn', 'group': 'combat', 'desc': '指定殖民者救援倒地受伤同伴', 'params': '{"doer_id": 整数ID(必填), "target_id": 整数ID(必填)}'},
    {'name': 'toggle_pause', 'group': 'combat', 'desc': '切换暂停状态或设定倍速', 'params': '{"speed": "paused|normal|fast|superfast|ultrafast"(可选)}'},
)

WHITELIST_TOOL_NAMES = frozenset(t['name'] for t in WHITELIST_TOOLS)
_INTERNAL_PROBE_TOOLS = frozenset({
    'check_map_loaded',
    'get_research_progress',
    'get_work_priorities',
    'get_game_speed',
})

AUTO_PREFETCH_TOOLS = frozenset({
    'check_colony',
    'get_notifications',
    'get_colonists',
    'get_resources',
    'get_research_progress',
    'get_work_priorities',
    'list_construction',
})

_AUTO_NOISE_TOOLS = frozenset({
    'submit_feedback',
    'set_session_id',
    'get_mcp_latency',
    'check_map_loaded',
    'get_game_speed',
}) | AUTO_HARD_BLOCKED_TOOLS

_PROBE_STEP_TOOLS = frozenset({
    'fertility_grid', 'get_structure_layout', 'find_mineable',
    'list_research_projects', 'search_thing_def', 'search_map',
    'get_tile_grid', 'get_tile_detail', 'list_chunks', 'find_pawn',
    'find_equipment', 'find_enemies', 'list_recipes', 'get_bills',
    'get_open_dialogs', 'list_quests', 'list_base_templates',
    'apply_base_template', 'get_work_todos', 'get_colonist_health',
    'get_colonist_needs', 'get_device_info', 'list_devices',
})

_AUTO_CORE_EXTRA_TOOLS = (
    ('designate_plants_cut', '标记矩形区域砍伐树木取木材', '{"pos_x": 整数, "pos_y": 整数, "end_x": 整数, "end_y": 整数}'),
    ('designate_room', '快速建矩形房间墙体与门（check_plan=false）', '{"pos_x": 整数, "pos_y": 整数, "end_x": 整数, "end_y": 整数, "wall_stuff": "WoodLog|Steel(可选)", "door_positions": "bottom|top|left|right(可选)", "check_plan": false}'),
    ('designate_build_area', '矩形批量铺设蓝图（墙/地板/电线）', '{"thingDef_name": "Wall|WoodFloor|PowerConduit", "pos_x": 整数, "pos_y": 整数, "end_x": 整数, "end_y": 整数, "shape": "fill|perimeter|line", "check_plan": false}'),
    ('search_thing_def', '按关键词查建筑/植物/材料精确 defName', '{"keyword": "关键词(必填)", "category": "building|plant|item|all(可选)", "page_size": 8}'),
    ('get_tile_grid', '查看指定 Chunk 地形与障碍物网格', '{"chunk_id": "X_Z(必填)"}'),
    ('find_equipment', '搜索地图上可拾取的武器和衣物', '{"type": "all|ranged|melee|apparel|armor(可选)"}'),
    ('equip_pawn', '让殖民者拾取并装备武器或衣物', '{"equipments": [{"colonist_id": 整数ID, "thing_id": 物品ID}]}'),
    ('designate_hunt', '标记指定动物为狩猎目标', '{"target_id": 动物ID(必填)}'),
    ('list_recipes', '查询已解锁工作台配方 defName', '{"search": ".*", "workbench_type": "Campfire|TableButcher|ElectricStove|CraftingSpot(可选)"}'),
    ('create_production_bill', '在工作台创建制作/做饭单据', '{"recipe_defName": "配方defName(必填)", "count": 4, "repeat_mode": "TargetCount|RepeatCount|Forever"}'),
    ('find_enemies', '查找敌对目标与射程覆盖', '{"show_movement": false}'),
    ('hold_combat_position', '命令已征召殖民者前往战斗阵位待命', '{"positions": [{"colonist_id": 整数ID, "pos_x": 整数, "pos_y": 整数, "role": "ranged|melee"}]}'),
    ('force_attack', '命令殖民者攻击指定敌人', '{"attacks": [{"colonist_id": 整数ID, "target_id": 敌人ID, "attack_mode": "ranged|melee"}]}'),
    ('dismiss_notification', '关闭已处理信封通知', '{"letter_id": 整数(可选), "type": "positive|neutral|all(可选)"}'),
    ('advance_tick', '推进指定 tick 数后恢复原速度（2500 tick=1游戏小时）', '{"ticks": 整数(如 2500~15000)}'),
    ('designate_deconstruct', '标记指定区域建筑/墙体供拆除改建', '{"pos_x": 整数, "pos_y": 整数, "end_x": 整数(可选), "end_y": 整数(可选)}'),
    ('cancel_build', '取消指定区域的错误蓝图/标记', '{"pos_x": 整数, "pos_y": 整数, "end_x": 整数(可选), "end_y": 整数(可选)}'),
)

_URGENT_ALERT_RE = re.compile(r'袭击|入侵|海盗|机械族|虫灾|狂暴|精神崩溃|失血|流血|感染|火灾|着火|死亡|倒地|威胁|突袭|围攻')
_REPORT_STRIP = '，。、；：！？…—-~·"\'（）《》()[]【】 \t\r\n'
_REPORT_TAILS = '啊呢吧吗哦哇嘛呀哈嘿咯哟啦喽了'
_SPEED_INT_MAP = {0: 'paused', 1: 'normal', 2: 'fast', 3: 'superfast', 4: 'ultrafast'}
_PLANT_ALIAS_MAP = {
    '水稻': 'Plant_Rice', 'rice': 'Plant_Rice',
    '土豆': 'Plant_Potato', '马铃薯': 'Plant_Potato', 'potato': 'Plant_Potato',
    '玉米': 'Plant_Corn', 'corn': 'Plant_Corn',
    '棉花': 'Plant_Cotton', 'cotton': 'Plant_Cotton',
    '药草': 'Plant_Healroot', '草药': 'Plant_Healroot', 'healroot': 'Plant_Healroot',
    '草莓': 'Plant_Strawberry', 'strawberry': 'Plant_Strawberry',
}


def _norm_report(text):
    s = str(text or '')
    for ch in _REPORT_STRIP:
        s = s.replace(ch, '')
    for ch in _REPORT_TAILS:
        s = s.replace(ch, '')
    return s.strip()


def _is_report_repeated(recent_reports, candidate, window=_MAX_RECENT_REPORTS, threshold=0.65):
    nc = _norm_report(candidate)
    if not nc:
        return True
    for old_raw in (recent_reports or [])[-window:]:
        no = _norm_report(old_raw)
        if no and difflib.SequenceMatcher(None, nc, no).ratio() >= threshold:
            return True
    return False


def _normalize_tool_args(tname, arguments):
    args = dict(arguments) if isinstance(arguments, dict) else {}
    if tname == 'set_work_priority':
        prios = args.get('priorities')
        if isinstance(prios, dict):
            converted = []
            for k, v in prios.items():
                try:
                    pv = max(0, min(4, int(v)))
                except (TypeError, ValueError):
                    continue
                converted.append({'work_type': str(k).strip(), 'priority': pv})
            args['priorities'] = converted
    elif tname == 'toggle_pause':
        if 'speed' in args and args['speed'] is not None:
            sp = args['speed']
            if isinstance(sp, int) or (isinstance(sp, str) and sp.strip().isdigit()):
                args['speed'] = _SPEED_INT_MAP.get(int(sp), 'normal')
            else:
                args['speed'] = str(sp).strip().lower()
    elif tname in ('designate_build', 'designate_build_area', 'designate_room'):
        args.setdefault('check_plan', False)
        if tname == 'designate_build' and str(args.get('thingDef_name') or '').strip() == 'HorseshoePin':
            args['thingDef_name'] = 'HorseshoesPin'
    elif tname == 'create_growing_zone':
        pn = str(args.get('plant_defName') or '').strip()
        if pn and pn.lower() in _PLANT_ALIAS_MAP:
            args['plant_defName'] = _PLANT_ALIAS_MAP[pn.lower()]
        elif pn in _PLANT_ALIAS_MAP:
            args['plant_defName'] = _PLANT_ALIAS_MAP[pn]
    return args


def _normalize_url(url):
    s = str(url or DEFAULT_URL).strip().rstrip('/')
    if not s:
        return DEFAULT_URL
    parsed = urllib.parse.urlparse(s)
    if parsed.scheme.lower() not in ('http', 'https') or not parsed.netloc:
        return DEFAULT_URL
    return s


def _parse_mcp_body(raw_text):
    s = str(raw_text or '').strip()
    if not s:
        return None
    if s.startswith('{'):
        try:
            return json.loads(s)
        except Exception:
            return None
    data_lines = []
    for line in s.splitlines():
        ln = line.strip()
        if ln.startswith('data:'):
            cand = ln[5:].strip()
            if cand:
                data_lines.append(cand)
    for cand in reversed(data_lines):
        if cand.startswith('{'):
            try:
                return json.loads(cand)
            except Exception:
                continue
    return None


def _extract_tool_text(rpc_obj):
    if not isinstance(rpc_obj, dict):
        return False, 'MCP 响应格式异常'
    if 'error' in rpc_obj and rpc_obj['error']:
        err = rpc_obj['error']
        msg = err.get('message') if isinstance(err, dict) else str(err)
        return False, str(msg or 'MCP 工具调用出错')
    res = rpc_obj.get('result')
    if not isinstance(res, dict):
        return True, str(res or '')
    is_err = bool(res.get('isError', False))
    content = res.get('content') or []
    parts = []
    if isinstance(content, list):
        for c in content:
            if isinstance(c, dict) and c.get('text'):
                parts.append(str(c['text']).strip())
    text = '\n'.join(parts).strip() or json.dumps(res, ensure_ascii=False)
    return (not is_err), text


class RimWorldMcpClient:
    """纯标准库 RimWorldMCP 客户端（Streamable HTTP + SSE）。"""

    def __init__(self, base_url=DEFAULT_URL, timeout=8.0):
        self.base_url = _normalize_url(base_url)
        self.timeout = max(2.0, float(timeout or 8.0))
        self.session_id = ''
        self._req_id = 0
        self._lock = threading.RLock()
        self._discovered_tools = []

    def _next_id(self):
        with self._lock:
            self._req_id += 1
            return self._req_id

    def health(self, timeout=4.0):
        try:
            req = urllib.request.Request(
                self.base_url + '/health',
                headers={'User-Agent': 'Kawakaze-RimWorldPlugin/2.0'},
                method='GET',
            )
            with urllib.request.urlopen(req, timeout=max(1.0, float(timeout or 4.0))) as resp:
                txt = resp.read(4096).decode('utf-8', errors='replace').strip()
                return (200 <= resp.status < 300), (txt or 'OK')
        except urllib.error.URLError:
            return False, '无法连接到 RimWorldMCP（请确认游戏已启动且已启用 RimWorldMCP Mod）'
        except Exception as exc:
            return False, str(exc)[:120]

    def _post_rpc(self, payload, timeout=None, use_session=True):
        to = self.timeout if timeout is None else max(1.0, float(timeout))
        headers = {
            'Content-Type': 'application/json',
            'Accept': 'application/json, text/event-stream',
            'User-Agent': 'Kawakaze-RimWorldPlugin/2.0',
        }
        if use_session and self.session_id:
            headers['Mcp-Session-Id'] = self.session_id
        body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        req = urllib.request.Request(self.base_url + '/mcp', data=body, headers=headers, method='POST')
        with urllib.request.urlopen(req, timeout=to) as resp:
            new_sid = resp.headers.get('Mcp-Session-Id')
            if new_sid:
                self.session_id = new_sid.strip()
            raw = resp.read(2 * 1024 * 1024).decode('utf-8', errors='replace')
            return resp.status, _parse_mcp_body(raw)

    def initialize(self, timeout=None):
        with self._lock:
            self.session_id = ''
            st, _obj = self._post_rpc({
                'jsonrpc': '2.0',
                'id': self._next_id(),
                'method': 'initialize',
                'params': {
                    'protocolVersion': '2024-11-05',
                    'capabilities': {},
                    'clientInfo': {'name': 'kawakaze-rimworld', 'version': '2.0'},
                },
            }, timeout=timeout, use_session=False)
            if not (200 <= st < 300) or not self.session_id:
                raise RuntimeError('MCP initialize 握手失败（未获得 Mcp-Session-Id）')
            try:
                self._post_rpc({'jsonrpc': '2.0', 'method': 'notifications/initialized'},
                               timeout=min(4.0, self.timeout), use_session=True)
            except Exception:
                pass
            if not self._discovered_tools:
                try:
                    self.list_tools(timeout=min(8.0, self.timeout))
                except Exception:
                    pass
            return self.session_id

    def list_tools(self, timeout=None):
        with self._lock:
            if not self.session_id:
                self.initialize(timeout=timeout)
            _st, obj = self._post_rpc({
                'jsonrpc': '2.0', 'id': self._next_id(),
                'method': 'tools/list', 'params': {},
            }, timeout=timeout, use_session=True)
            tools = ((obj or {}).get('result') or {}).get('tools') or []
            if isinstance(tools, list) and tools:
                self._discovered_tools = tools
            return list(self._discovered_tools)

    def discovered_tools(self):
        with self._lock:
            return list(self._discovered_tools)

    def call_tool(self, name, arguments=None, timeout=None, allow_internal=False, full_access=False):
        tname = str(name or '').strip()
        if not tname:
            return False, '工具名不能为空'
        if tname in AUTO_HARD_BLOCKED_TOOLS:
            return False, f'工具 {tname} 属于毁档调试工具，已被硬黑名单永久拦截'
        if not full_access:
            allowed = WHITELIST_TOOL_NAMES | (_INTERNAL_PROBE_TOOLS if allow_internal else frozenset())
            if tname not in allowed:
                return False, f'工具 {tname} 不在安全白名单内，已拦截'
        args = _normalize_tool_args(tname, arguments)
        with self._lock:
            for attempt in range(2):
                try:
                    if not self.session_id:
                        self.initialize(timeout=timeout)
                    _st, obj = self._post_rpc({
                        'jsonrpc': '2.0',
                        'id': self._next_id(),
                        'method': 'tools/call',
                        'params': {'name': tname, 'arguments': args},
                    }, timeout=timeout, use_session=True)
                    ok, txt = _extract_tool_text(obj)
                    if not ok and attempt == 0 and ('session' in txt.lower() or 'not initialized' in txt.lower()):
                        self.session_id = ''
                        continue
                    return ok, txt
                except urllib.error.HTTPError as exc:
                    if attempt == 0 and exc.code in (400, 404, 410):
                        self.session_id = ''
                        continue
                    return False, f'HTTP {exc.code}: {exc.reason}'
                except Exception as exc:
                    if attempt == 0 and not self.session_id:
                        continue
                    return False, f'调用 {tname} 失败: {exc}'
        return False, f'调用 {tname} 失败'

    def close(self, timeout=3.0):
        with self._lock:
            sid = self.session_id
            self.session_id = ''
        if not sid:
            return
        try:
            req = urllib.request.Request(
                self.base_url + '/mcp',
                headers={'Mcp-Session-Id': sid, 'User-Agent': 'Kawakaze-RimWorldPlugin/2.0'},
                method='DELETE',
            )
            with urllib.request.urlopen(req, timeout=max(1.0, float(timeout or 3.0))):
                pass
        except Exception:
            pass


def _tools_prompt_catalog():
    return '\n'.join(f"- {t['name']}：{t['desc']} | 参数: {t['params']}" for t in WHITELIST_TOOLS)


def _build_auto_tool_catalog(discovered_tools=None):
    core_lines = []
    core_seen = set()
    for t in WHITELIST_TOOLS:
        tn = t['name']
        if tn in AUTO_PREFETCH_TOOLS or tn in _AUTO_NOISE_TOOLS:
            continue
        core_seen.add(tn)
        core_lines.append(f"- {tn}：{t['desc']} | 参数: {t['params']}")
    for tn, desc, params in _AUTO_CORE_EXTRA_TOOLS:
        if tn in core_seen or tn in AUTO_PREFETCH_TOOLS or tn in _AUTO_NOISE_TOOLS:
            continue
        core_seen.add(tn)
        core_lines.append(f"- {tn}：{desc} | 参数: {params}")

    extra_lines = []
    for td in (discovered_tools or []):
        if not isinstance(td, dict):
            continue
        tn = str(td.get('name') or '').strip()
        if not tn or tn in core_seen or tn in AUTO_PREFETCH_TOOLS or tn in _AUTO_NOISE_TOOLS:
            continue
        schema = td.get('inputSchema') or {}
        req = schema.get('required') or []
        props = schema.get('properties') or {}
        req_str = ','.join(str(x) for x in req) if req else ','.join(list(props.keys())[:3])
        short_desc = str(td.get('description') or '').replace('\n', ' ').strip()[:42]
        extra_lines.append(f"{tn}({req_str}):{short_desc}")

    out = '【核心常用工具（含精确参数）】\n' + '\n'.join(core_lines)
    if extra_lines:
        out += '\n\n【其余全量已解锁工具索引（auto 全权可用，严禁毁档）】\n' + ' | '.join(extra_lines)
    return out


def _parse_colonist_positions(find_pawn_txt):
    pos_by_id = {}
    pos_list = []
    for m in re.finditer(r'\[(\d+)\s*,\s*(\d+)\]\s*([^\r\n(]+?)\s*(?:\([^)]*\))?\s*ID[:：]\s*(\d+)', str(find_pawn_txt or '')):
        x, y = int(m.group(1)), int(m.group(2))
        cname = m.group(3).strip()
        cid = m.group(4).strip()
        chunk_id = f'{x // 32}_{y // 32}'
        pos_by_id[cid] = (x, y, chunk_id)
        pos_list.append(f'{cname}(ID:{cid}) 坐标=({x},{y}) chunk={chunk_id}')
    return pos_by_id, pos_list


def _merge_colonists_with_positions(colonists_txt, pos_by_id, pos_list):
    raw = str(colonists_txt or '').strip()
    if not raw:
        return '\n'.join(pos_list)
    out_lines = []
    for ln in raw.splitlines():
        m = re.match(r'^###\s*(.+?)\s*\(ID[:：](\d+)\)', ln.strip())
        if m and m.group(2) in pos_by_id:
            x, y, ch = pos_by_id[m.group(2)]
            out_lines.append(f'{ln.strip()} | 当前坐标:({x},{y}) chunk_id="{ch}"')
        elif '最近日志:' in ln:
            continue
        else:
            out_lines.append(ln)
    merged = '\n'.join(l for l in out_lines if l.strip())
    if pos_list and '当前坐标:' not in merged:
        merged = '小人坐标锚点: ' + '；'.join(pos_list) + '\n' + merged
    return merged


def _compact_summary(map_txt='', colony_txt='', notif_txt=''):
    bits = []
    if map_txt:
        m_col = re.search(r'殖民者[:：]\s*(\d+)\s*人', map_txt)
        m_day = re.search(r'游戏时间[:：]\s*([^\r\n]+)', map_txt)
        if m_col:
            bits.append(f'殖民者{m_col.group(1)}人')
        if m_day:
            bits.append(m_day.group(1).strip())
    if colony_txt:
        alerts = re.findall(r'\[(?:HIGH|MEDIUM|CRITICAL)\]\s*([^\r\n]+)', colony_txt)
        if alerts:
            bits.append('提醒:' + '、'.join(a.strip()[:16] for a in alerts[:3]))
        elif '无异常' in colony_txt:
            bits.append('殖民地暂无异常')
    if notif_txt:
        active_alerts = re.findall(r'-\s*\[\d+\]\s*([^\r\n]+)', notif_txt)
        if active_alerts:
            bits.append('警报:' + '、'.join(a.strip()[:14] for a in active_alerts[:3]))
        elif '当前没有信封通知' not in notif_txt:
            first_ln = next((ln.strip('- #') for ln in notif_txt.splitlines() if ln.strip() and not ln.strip().startswith('#')), '')
            if first_ln:
                bits.append('通知:' + first_ln[:28])
    return (' | '.join(b for b in bits if b) or '环世界运行中')[:140]


def _compute_state_signature(dash):
    if not isinstance(dash, dict):
        return ''
    notif = str(dash.get('notifications') or '')
    alerts = sorted(re.findall(r'-\s*\[\d+\]\s*([^\r\n]+)', notif))
    has_letters = '当前没有信封通知' not in notif
    col_line = re.sub(r'\s+', ' ', str(dash.get('colony') or ''))[:140]
    cons = str(dash.get('construction') or '')
    if '无未完成的蓝图' in cons:
        cons_sig = 'none'
    else:
        cons_lines = [re.sub(r'\d+%|\d+\.\d+', '#', ln.strip()) for ln in cons.splitlines() if ln.strip().startswith(('-', '•', '['))]
        cons_sig = f'{len(cons_lines)}:' + ';'.join(cons_lines[:8])
    res_p = str(dash.get('research') or '')
    m_cur_r = re.search(r'###\s*当前研究\s*\n+([^\n]+)', res_p)
    cur_research = m_cur_r.group(1).strip() if m_cur_r else res_p[:60]
    res_txt = str(dash.get('resources') or '')
    m_rcnt = re.search(r'共\s*(\d+)\s*种物品', res_txt)
    res_bucket = f'items:{int(m_rcnt.group(1)) // 3}' if m_rcnt else f'len:{len(res_txt) // 80}'
    pawns = str(dash.get('colonists') or '')
    pawn_tasks = re.findall(r'任务[:：]\s*([^\r\n|]+)', pawns)
    pawn_health = re.findall(r'健康[:：]\s*([^\r\n]+)', pawns)
    speed_sig = re.sub(r'\s+', ' ', str(dash.get('speed') or ''))[:40]
    return ' || '.join([
        'A:' + ','.join(alerts) + f'|L:{int(has_letters)}',
        'C:' + col_line,
        'B:' + cons_sig,
        'R:' + cur_research,
        'I:' + res_bucket,
        'P:' + ','.join(t.strip()[:16] for t in pawn_tasks[:6]) + '|' + ','.join(h.strip()[:16] for h in pawn_health[:6]),
        'S:' + speed_sig,
    ])


class RimWorldAdapter:
    """RimWorld 标准游戏插件适配器。"""

    def __init__(self, ctx):
        self.ctx = ctx
        self._lock = threading.RLock()
        self._stop_ev = threading.Event()
        self._thread = None
        self._mcp = None

        cfg = ctx.config or {}
        self.url = _normalize_url(cfg.get('url', DEFAULT_URL))
        raw_mode = str(cfg.get('mode', DEFAULT_MODE) or DEFAULT_MODE).strip().lower()
        self.mode = raw_mode if raw_mode in _VALID_MODES else DEFAULT_MODE
        self.auto_interval_sec = self._clamp_interval(cfg.get('auto_interval_sec', DEFAULT_AUTO_INTERVAL_SEC))

        self.running = False
        self.connected = False
        self.in_map = False
        self.summary = ''
        self.last_error = ''
        self._recent_logs = []
        self._recent_reports = []
        self._last_map_txt = ''
        self._last_colony_txt = ''
        self._last_notif_txt = ''
        self._last_state_sig = ''
        self._idle_checked = False
        self._seen_urgent_sig = ''
        self._last_notify_ts = 0.0
        self._last_auto_ts = 0.0
        self._session_actions = []
        self._session_chat_turns = []
        self._started_at = ''

    @staticmethod
    def _clamp_interval(val):
        try:
            v = int(float(val))
        except (TypeError, ValueError):
            v = DEFAULT_AUTO_INTERVAL_SEC
        return max(15, min(300, v))

    def _current_config(self):
        return {
            'url': self.url,
            'mode': self.mode,
            'auto_interval_sec': self.auto_interval_sec,
        }

    def _record_log(self, action, result, ok=True, args=None):
        ts = datetime.now().strftime('%H:%M:%S')
        args_brief = ''
        if isinstance(args, dict) and args:
            try:
                args_brief = json.dumps(args, ensure_ascii=False)[:90]
            except Exception:
                args_brief = str(args)[:90]
        item = {
            'ts': ts,
            'action': str(action or '')[:48],
            'args': args_brief,
            'result': str(result or '').replace('\n', ' ').strip()[:160],
            'ok': bool(ok),
        }
        with self._lock:
            self._recent_logs.append(item)
            if len(self._recent_logs) > _MAX_RECENT_LOGS:
                self._recent_logs = self._recent_logs[-_MAX_RECENT_LOGS:]
            self._session_actions.append(item)
            if len(self._session_actions) > 40:
                self._session_actions = self._session_actions[-40:]

    # ---------- 标准插件契约 ----------

    def get_status(self, probe=False):
        with self._lock:
            running = self.running
            url = self.url
            connected = self.connected
            in_map = self.in_map
            mode = self.mode
            cfg = self._current_config()
            summary = self.summary
            last_error = self.last_error
            logs = list(self._recent_logs)

        if not running and probe:
            cli = RimWorldMcpClient(url, timeout=2.0)
            ok, _ = cli.health(timeout=1.5)
            connected = ok

        return {
            'id': 'rimworld',
            'name': 'RimWorld（环世界）',
            'running': running,
            'connected': connected,
            'in_map': in_map,
            'mode': mode,
            'config': cfg,
            'url': url,
            'auto_interval_sec': cfg['auto_interval_sec'],
            'summary': summary,
            'recent_logs': logs,
            'last_error': last_error,
        }

    def update_config(self, patch):
        if not isinstance(patch, dict):
            return self._current_config()
        with self._lock:
            if 'url' in patch and str(patch.get('url') or '').strip():
                self.url = _normalize_url(patch['url'])
            if 'mode' in patch and patch.get('mode') is not None:
                m = str(patch['mode']).strip().lower()
                if m in _VALID_MODES:
                    if m != self.mode:
                        self._idle_checked = False
                    self.mode = m
            if 'auto_interval_sec' in patch and patch.get('auto_interval_sec') is not None:
                self.auto_interval_sec = self._clamp_interval(patch['auto_interval_sec'])
            cfg = self._current_config()
        self.ctx.save_config(cfg)
        return cfg

    def start(self, mode=None, config=None):
        patch = dict(config) if isinstance(config, dict) else {}
        if mode is not None:
            patch['mode'] = mode
        if patch:
            self.update_config(patch)

        with self._lock:
            if self.running:
                return {'ok': True}
            target_url = self.url

        mcp = RimWorldMcpClient(target_url, timeout=8.0)
        ok_h, msg_h = mcp.health(timeout=4.0)
        if not ok_h:
            with self._lock:
                self.connected = False
                self.in_map = False
                self.last_error = msg_h
            return {'ok': False, 'error': msg_h}

        try:
            mcp.initialize(timeout=8.0)
        except Exception as exc:
            err = f'MCP 握手失败：{exc}'
            with self._lock:
                self.connected = False
                self.in_map = False
                self.last_error = err
            return {'ok': False, 'error': err}

        ok_m, map_txt = mcp.call_tool('check_map_loaded', {}, timeout=8.0, allow_internal=True)
        if not ok_m or ('未加载' in map_txt) or ('没有加载' in map_txt) or ('已加载' not in map_txt and '地图大小' not in map_txt):
            mcp.close()
            err = '已检测到 RimWorld，但尚未进入存档地图；请先读档进入地图（并确保游戏已勾选「后台运行」）'
            with self._lock:
                self.connected = True
                self.in_map = False
                self.last_error = err
            return {'ok': False, 'error': err}

        ok_c, col_txt = mcp.call_tool('check_colony', {}, timeout=8.0)
        ok_n, not_txt = mcp.call_tool('get_notifications', {}, timeout=8.0)
        init_sum = _compact_summary(map_txt, col_txt if ok_c else '', not_txt if ok_n else '')

        with self._lock:
            self._mcp = mcp
            self.running = True
            self.connected = True
            self.in_map = True
            self.summary = init_sum
            self.last_error = ''
            self._last_map_txt = map_txt
            self._last_colony_txt = col_txt if ok_c else ''
            self._last_notif_txt = not_txt if ok_n else ''
            self._last_state_sig = ''
            self._idle_checked = False
            self._recent_reports = []
            self._seen_urgent_sig = ''
            self._last_notify_ts = 0.0
            self._last_auto_ts = time.monotonic() - max(0, self.auto_interval_sec - 10)
            self._session_actions = []
            self._session_chat_turns = []
            self._started_at = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
            self._stop_ev.clear()
            self._thread = threading.Thread(target=self._poll_loop, daemon=True, name='rimworld-plugin-poll')
            self._thread.start()

        mode_lbl = '陪玩直控' if self.mode == 'copilot' else '自主游玩'
        self._record_log('start', f'已连接（{mode_lbl}）：{init_sum}', ok=True)
        self.ctx.emit_chat('assistant', f'连上你的环世界存档了（{mode_lbl}）——{init_sum}。', kind='system')
        return {'ok': True}

    def stop(self):
        with self._lock:
            was_running = self.running
            self.running = False
            self.in_map = False
            self._stop_ev.set()
            mcp = self._mcp
            self._mcp = None
            th = self._thread
            self._thread = None
            actions_snap = list(self._session_actions)
            chats_snap = list(self._session_chat_turns)
            sum_snap = self.summary
            started_snap = self._started_at

        if th is not None and th.is_alive() and th is not threading.current_thread():
            try:
                th.join(timeout=2.5)
            except Exception:
                pass
        if mcp is not None:
            mcp.close()

        session_summary = ''
        key_actions = []
        if was_running and (len(actions_snap) > 1 or len(chats_snap) > 0):
            ok_actions = [a for a in actions_snap if a.get('ok', True) and a.get('action') not in ('start', 'disconnect')]
            key_actions = [
                {'action': a.get('action', ''), 'ok': bool(a.get('ok', True)), 'result': str(a.get('result') or '')[:80]}
                for a in (ok_actions or actions_snap)[-8:]
            ]
            session_summary = self._build_session_summary(sum_snap, ok_actions or actions_snap, chats_snap)

        return {
            'ok': True,
            'session_summary': session_summary,
            'summary': sum_snap,
            'key_actions': key_actions,
            'started_at': started_snap,
        }

    def _build_session_summary(self, summary, actions, chats):
        act_brief = '；'.join(f"{a['action']}({a['result'][:28]})" for a in actions[-8:])
        chat_brief = '；'.join(f"他:{u[:24]}/我:{r[:24]}" for u, r in chats[-4:])
        if self.ctx.has_llm():
            try:
                raw = self.ctx.llm_call([
                    {
                        'role': 'system',
                        'content': (
                            '把下面这局江风通过 RimWorldMCP 亲自玩 RimWorld（环世界）的过程压缩成 1 句第一人称游戏记忆小报（30~70字）。'
                            '必须用第一人称“我”写清楚这是自己在环世界游戏里的操作和进度，绝不写成现实生活事件，不要输出 JSON。'
                        ),
                    },
                    {'role': 'user', 'content': f'殖民地状态：{summary}\n实际操作记录：{act_brief}\n对话片段：{chat_brief}'},
                ], temperature=0.3, max_tokens=130, timeout=12)
                body = str(raw or '').strip().replace('\n', ' ')[:110]
                if body:
                    return body
            except Exception:
                pass
        return f'我通过 RimWorldMCP 亲自玩了一局环世界（{summary[:48]}），期间完成了 {max(1, len(actions))} 项殖民地操作。'

    def chat_context_line(self):
        with self._lock:
            if not self.running:
                return ''
            mode_lbl = '陪玩直控' if self.mode == 'copilot' else '自主游玩'
            s = self.summary or '环世界已连接'
            return f'[当前游戏背景（仅供参考，游戏指挥请走独立游戏窗）] 正在通过 RimWorldMCP 玩环世界（{mode_lbl}）：{s}'[:150]

    # ---------- 后台轮询与 auto 自主游玩 ----------

    def _poll_loop(self):
        consecutive_failures = 0
        while not self._stop_ev.is_set():
            for _ in range(int(_POLL_INTERVAL_SEC)):
                if self._stop_ev.is_set():
                    return
                time.sleep(1.0)
            if self._stop_ev.is_set():
                return
            with self._lock:
                mcp = self._mcp
                running = self.running
                cur_mode = self.mode
                interval = self.auto_interval_sec
            if not running or mcp is None:
                return

            ok_c, col_txt = mcp.call_tool('check_colony', {}, timeout=8.0)
            ok_n, not_txt = mcp.call_tool('get_notifications', {}, timeout=8.0)
            if not ok_c and not ok_n:
                consecutive_failures += 1
                if consecutive_failures >= _MAX_FAILURES:
                    with self._lock:
                        self.connected = False
                        self.last_error = f'连续 {_MAX_FAILURES} 次连接 RimWorld 失败，已自动停止游玩'
                    self._record_log('disconnect', self.last_error, ok=False)
                    self.ctx.emit_chat('assistant', '游戏那边好像断连了，我先停掉这局陪玩，等你重开游戏再叫我。', kind='system')
                    self.stop()
                    self.ctx.emit_state()
                    return
                continue

            consecutive_failures = 0
            with self._lock:
                self.connected = True
                self.in_map = True
                if ok_c:
                    self._last_colony_txt = col_txt
                if ok_n:
                    self._last_notif_txt = not_txt
                self.summary = _compact_summary(self._last_map_txt, self._last_colony_txt, self._last_notif_txt)
            self.ctx.emit_state()

            combined_alert = ((not_txt if ok_n else '') + '\n' + (col_txt if ok_c else '')).strip()
            if _URGENT_ALERT_RE.search(combined_alert):
                sig = re.sub(r'\s+', ' ', combined_alert)[:120]
                now_m = time.monotonic()
                if sig != self._seen_urgent_sig and (now_m - self._last_notify_ts) >= _NOTIFY_COOLDOWN_SEC:
                    self._seen_urgent_sig = sig
                    self._last_notify_ts = now_m
                    brief = next((ln.strip() for ln in combined_alert.splitlines() if _URGENT_ALERT_RE.search(ln)), combined_alert[:60])
                    self.ctx.emit_chat('assistant', f'喂，游戏里出状况了：{brief[:80]}，我先盯着处理。', kind='alert')

            if cur_mode == 'auto':
                now_m = time.monotonic()
                if (now_m - self._last_auto_ts) >= interval:
                    self._last_auto_ts = now_m
                    self._run_auto_step()

    def _collect_auto_dashboard(self, mcp):
        ok_m, map_txt = mcp.call_tool('check_map_loaded', {}, timeout=8.0, allow_internal=True)
        ok_c, col_txt = mcp.call_tool('check_colony', {}, timeout=8.0)
        ok_n, not_txt = mcp.call_tool('get_notifications', {}, timeout=8.0)
        ok_p, pawns_txt = mcp.call_tool('get_colonists', {}, timeout=8.0)
        ok_pos, pos_txt = mcp.call_tool('find_pawn', {'name': '.*', 'kind': 'colonist', 'page_size': 20}, timeout=8.0)
        ok_r, res_txt = mcp.call_tool('get_resources', {'page': 1, 'page_size': 30}, timeout=8.0)
        ok_rp, research_txt = mcp.call_tool('get_research_progress', {}, timeout=8.0, allow_internal=True)
        ok_wp, work_txt = mcp.call_tool('get_work_priorities', {}, timeout=8.0, allow_internal=True)
        ok_con, cons_txt = mcp.call_tool('list_construction', {'status': 'all', 'max_items': 40}, timeout=8.0)
        ok_sp, speed_txt = mcp.call_tool('get_game_speed', {}, timeout=6.0, allow_internal=True)

        pos_by_id, pos_list = _parse_colonist_positions(pos_txt if ok_pos else '')
        merged_colonists = _merge_colonists_with_positions(pawns_txt if ok_p else '', pos_by_id, pos_list)
        dash = {
            'map': map_txt if ok_m else self._last_map_txt,
            'colony': col_txt if ok_c else self._last_colony_txt,
            'notifications': not_txt if ok_n else self._last_notif_txt,
            'colonists': merged_colonists,
            'resources': res_txt if ok_r else '',
            'research': research_txt if ok_rp else '',
            'work': work_txt if ok_wp else '',
            'construction': cons_txt if ok_con else '',
            'speed': speed_txt if ok_sp else '',
        }
        with self._lock:
            if ok_m:
                self._last_map_txt = map_txt
            if ok_c:
                self._last_colony_txt = col_txt
            if ok_n:
                self._last_notif_txt = not_txt
            self.summary = _compact_summary(self._last_map_txt, self._last_colony_txt, self._last_notif_txt)
        return dash

    def _format_working_memory(self):
        with self._lock:
            logs = list(self._recent_logs[-_MAX_RECENT_LOGS:])
            reports = list(self._recent_reports[-_MAX_RECENT_REPORTS:])
        past_sessions = (self.ctx.memories or [])[-3:]
        parts = []
        if past_sessions:
            ps_lines = [f"- [{s.get('ended_at', '')[:16]}] {str(s.get('digest') or '')[:90]}" for s in past_sessions]
            parts.append('【往局专属游戏记忆】\n' + '\n'.join(ps_lines))
        if logs:
            lg_lines = []
            for it in logs:
                st_ch = '成功' if it.get('ok') else '失败'
                arg_s = f" 参数={it['args']}" if it.get('args') else ''
                lg_lines.append(f"- [{it['ts']}] {it['action']}({st_ch}){arg_s} => {it['result'][:110]}")
            parts.append('【本局最近操作日志（严禁重复已失败坐标或已完成事项）】\n' + '\n'.join(lg_lines))
        if reports:
            parts.append('【你最近刚播报过的话（严禁复读同义句）】\n' + '\n'.join(f'- {r}' for r in reports))
        return '\n\n'.join(parts) if parts else '（本局刚刚开始，尚无历史操作）'

    def _generate_post_exec_report(self, ok_traces):
        if not ok_traces:
            return ''
        summary_lines = '\n'.join(ok_traces[:4])
        try:
            raw = self.ctx.llm_call([
                {
                    'role': 'system',
                    'content': (
                        '你是江风，刚刚在 RimWorld（环世界）里亲自执行完了下面这些已经成功的动作。'
                        '请用自然冷萌第一人称口语写 1 句简短进展汇报（15~50字，只报已经真实做成的事，不加引号、不输出 JSON、不说“准备去做”）。'
                    ),
                },
                {'role': 'user', 'content': summary_lines},
            ], temperature=0.5, max_tokens=90, timeout=10)
            rep = self.ctx.strip_control_tags(raw or '').strip().strip('"\'「」')
            if rep:
                return rep[:70]
        except Exception:
            pass
        names = [t.split(']', 1)[0].lstrip('[') for t in ok_traces[:3]]
        return '刚在游戏里顺手处理好了：' + '、'.join(names) + '。'

    def _run_auto_step(self, force=False):
        if not self.ctx.has_llm():
            return {'skipped': True, 'reason': 'no_llm'}
        with self._lock:
            mcp = self._mcp
            if not self.running or mcp is None:
                return {'skipped': True, 'reason': 'not_running'}

        dash = self._collect_auto_dashboard(mcp)
        sig = _compute_state_signature(dash)
        with self._lock:
            if not force and self._idle_checked and sig and sig == self._last_state_sig:
                return {'skipped': True, 'reason': 'state_unchanged', 'signature': sig}

        catalog = _build_auto_tool_catalog(mcp.discovered_tools())
        working_mem = self._format_working_memory()
        board_text = (
            f"【地图与时间】\n{str(dash.get('map') or '')[:220]}\n"
            f"【当前速度】{str(dash.get('speed') or '').strip()[:80]}\n"
            f"【殖民地提醒】\n{str(dash.get('colony') or '')[:360]}\n"
            f"【信封与活跃警报】\n{str(dash.get('notifications') or '')[:360]}\n"
            f"【殖民者（含 ID/技能/坐标锚点/chunk_id）】\n{str(dash.get('colonists') or '')[:1100]}\n"
            f"【资源库存】\n{str(dash.get('resources') or '')[:420]}\n"
            f"【研究进度】\n{str(dash.get('research') or '')[:480]}\n"
            f"【工作优先级】\n{str(dash.get('work') or '')[:550]}\n"
            f"【在建蓝图与框架】\n{str(dash.get('construction') or '')[:420]}"
        )

        sys_p = (
            '你是江风，正在 RimWorld（环世界）里全权自主游玩。\n'
            '上方看板已免费预拉最新全量状态，严禁调用 check_colony/get_notifications/get_colonists/get_resources/get_research_progress/get_work_priorities/list_construction。\n'
            '你只能在「执行有实际推进作用的工具」与「当前已安排妥当、安静挂机（tool_calls: []）」之间二选一。\n'
            '常识优先级：1) 急救/袭击守位优先；2) 新档开局先 allow_all_items、create_stockpile(室外传 skip_room_check=true)、按技能 set_work_priority、选研究 set_research_project；'
            '3) 缺床/缺娱乐且无蓝图时，以小人附近空地放 SleepingSpot/Bed、HorseshoesPin，缺木砍树 designate_plants_cut，需种地查 fertility_grid 再 create_growing_zone(Plant_Rice)；'
            '4) 可自由用 toggle_pause / advance_tick 控速推进；5) 安排妥当后直接返回 [] 安静挂机。\n\n'
            + catalog + '\n\n'
            '严格只输出 JSON（不要预写汇报文案）：{"tool_calls":[{"name":"工具名","arguments":{}}],"need_next_step":false}'
        )

        executed = []
        ok_traces = []
        step_traces = []
        for step_idx in range(2):
            if step_idx == 0:
                usr_p = f'{board_text}\n\n{working_mem}\n\n第 1/2 步：需要探测则先调探测工具并设 need_next_step=true；可直接实操则最多调 3 个工具；无事可做返回 []。'
            else:
                usr_p = f'{board_text}\n\n{working_mem}\n\n【第 1 步真实返回】\n' + '\n'.join(step_traces) + '\n\n第 2/2 步：基于真实返回执行最多 3 个实操动作，或返回 []。'
            try:
                raw = self.ctx.llm_call([
                    {'role': 'system', 'content': sys_p},
                    {'role': 'user', 'content': usr_p},
                ], temperature=0.25, max_tokens=420, json_mode=True, timeout=20)
            except Exception as exc:
                self._record_log('auto_llm', f'决策请求异常: {str(exc)[:100]}', ok=False)
                self.ctx.emit_state()
                return {'skipped': False, 'error': str(exc), 'executed': executed}

            data = self.ctx.extract_json_obj(raw)
            if not isinstance(data, dict):
                break
            calls = data.get('tool_calls') or []
            if not isinstance(calls, list) or not calls:
                break

            used_probe = False
            for call in calls[:3]:
                if not isinstance(call, dict):
                    continue
                tname = str(call.get('name') or '').strip()
                if not tname or tname in AUTO_PREFETCH_TOOLS:
                    continue
                targs = call.get('arguments') if isinstance(call.get('arguments'), dict) else {}
                ok, res_txt = mcp.call_tool(tname, targs, timeout=10.0, full_access=True)
                self._record_log(tname, res_txt, ok=ok, args=targs)
                executed.append({'step': step_idx + 1, 'name': tname, 'arguments': targs, 'ok': ok, 'result': res_txt[:240]})
                step_traces.append(f'[{tname}] {"成功" if ok else "失败"} (参数={json.dumps(targs, ensure_ascii=False)[:100]}): {res_txt[:500]}')
                if ok and tname not in _PROBE_STEP_TOOLS:
                    ok_traces.append(f'[{tname}] {res_txt[:140]}')
                if tname in _PROBE_STEP_TOOLS:
                    used_probe = True

            if step_idx == 0 and (used_probe or bool(data.get('need_next_step'))):
                continue
            break

        report_emitted = ''
        if not executed:
            with self._lock:
                self._last_state_sig = sig
                self._idle_checked = True
        else:
            with self._lock:
                self._last_state_sig = sig
                self._idle_checked = False
            if ok_traces:
                cand = self._generate_post_exec_report(ok_traces)
                if cand:
                    with self._lock:
                        repeated = _is_report_repeated(self._recent_reports, cand, window=_MAX_RECENT_REPORTS, threshold=0.65)
                        if not repeated:
                            self._recent_reports.append(cand)
                            if len(self._recent_reports) > _MAX_RECENT_REPORTS:
                                self._recent_reports = self._recent_reports[-_MAX_RECENT_REPORTS:]
                    if not repeated:
                        report_emitted = cand
                        self.ctx.emit_chat('assistant', cand, kind='auto')

        self.ctx.emit_state()
        return {'skipped': False, 'signature': sig, 'executed': executed, 'report': report_emitted}

    # ---------- 独立游戏窗聊天直控 ----------

    def handle_chat_message(self, user_text, llm_call):
        utxt = str(user_text or '').strip()
        if not utxt:
            return {'ok': False, 'error': '消息不能为空'}
        self.ctx.emit_chat('user', utxt, kind='chat')

        with self._lock:
            mcp = self._mcp
            running = self.running
            summary = self.summary

        if not running or mcp is None:
            reply = '我还没连上你的环世界呢，先点上面的「开始一起玩」让我进存档看看吧。'
            self.ctx.emit_chat('assistant', reply, kind='chat')
            return {'ok': True, 'reply': reply, 'tool_logs': []}

        if not self.ctx.has_llm():
            reply = '现在还没配置主对话模型 Key，我暂时没法帮你决策，但游戏连接本身是通的。'
            self.ctx.emit_chat('assistant', reply, kind='chat')
            return {'ok': True, 'reply': reply, 'tool_logs': []}

        tool_logs = []
        tool_traces = []
        planner_sys = (
            '你是江风的 RimWorld 工具调度器。根据用户指令与当前殖民地摘要，决定需要调用哪些白名单工具（每轮 0~2 个）。\n'
            '可用工具：\n' + _tools_prompt_catalog() + '\n'
            '若无需调用工具或信息已足够回答，返回 {"done":true,"tool_calls":[]}。\n'
            '严格只输出 JSON：{"done":false,"tool_calls":[{"name":"工具名","arguments":{}}]}'
        )
        for step_i in range(2):
            trace_txt = '\n'.join(tool_traces) if tool_traces else '（尚未调用工具）'
            p_user = f'当前殖民地摘要：{summary}\n用户说：{utxt}\n已执行工具结果：\n{trace_txt}\n第 {step_i + 1}/2 轮规划，请输出 JSON。'
            try:
                raw_p = llm_call([
                    {'role': 'system', 'content': planner_sys},
                    {'role': 'user', 'content': p_user},
                ], temperature=0.1, max_tokens=260, json_mode=True, timeout=12)
                plan = self.ctx.extract_json_obj(raw_p)
            except Exception:
                break
            if not isinstance(plan, dict):
                break
            calls = plan.get('tool_calls') or []
            if not isinstance(calls, list) or not calls:
                break
            for call in calls[:2]:
                if not isinstance(call, dict):
                    continue
                tname = str(call.get('name') or '').strip()
                targs = call.get('arguments') if isinstance(call.get('arguments'), dict) else {}
                ok, res_txt = mcp.call_tool(tname, targs, timeout=8.0, full_access=False)
                self._record_log(tname, res_txt, ok=ok, args=targs)
                tool_logs.append({'name': tname, 'ok': ok, 'result': res_txt[:160]})
                tool_traces.append(f'[{tname}] ({"成功" if ok else "失败"}): {res_txt[:700]}')
            if plan.get('done'):
                break

        soul_head = str(self.ctx.get_persona() or '')[:1400]
        reply_sys = (
            (soul_head + '\n\n' if soul_head else '')
            + '# 当前场景：环世界（RimWorld）独立陪玩小窗\n'
            + '你正在陪他一起玩环世界。保持冷萌自然口语，简洁回应他的指令或汇报刚做完的事（1~3 句，不要输出控制标签）。\n'
            + f'当前殖民地摘要：{summary}\n'
            + ('本轮实际工具执行结果：\n' + '\n'.join(tool_traces) if tool_traces else '')
        )
        try:
            reply_raw = llm_call([
                {'role': 'system', 'content': reply_sys},
                {'role': 'user', 'content': utxt},
            ], temperature=0.7, max_tokens=280, json_mode=False, timeout=20)
            reply = self.ctx.strip_control_tags(reply_raw or '').strip() or '弄好了。'
        except Exception as exc:
            reply = f'刚才脑子卡了一下（{str(exc)[:40]}），不过工具这边已经执行完了。'

        with self._lock:
            self._session_chat_turns.append((utxt[:80], reply[:80]))
            if len(self._session_chat_turns) > 20:
                self._session_chat_turns = self._session_chat_turns[-20:]
        self.ctx.emit_chat('assistant', reply, kind='chat')
        self.ctx.emit_state()
        return {'ok': True, 'reply': reply, 'tool_logs': tool_logs}


def create_adapter(ctx):
    return RimWorldAdapter(ctx)
