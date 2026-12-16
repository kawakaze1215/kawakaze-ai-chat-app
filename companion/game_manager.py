# -*- coding: utf-8 -*-
"""统一游戏插件管家（热插拔 plugins/games/ 底座）。

架构红线：
- 严禁触碰 companion/space.py 或 data/world_state.json；
- 插件本体严禁直接操作 memory.db，统一由本模块在局末按标准接口写回 1 条情景记忆（importance=0.55）；
- 插件配置与战绩统一托管在 data/games/<plugin_id>_config.json 与 data/games/<plugin_id>_memory.json；
- 全链路 try/except 故障隔离：空插件目录或单插件语法/运行报错绝不影响其他插件与 core_daemon 主进程；
- PyInstaller 兼容：基于 base_dir/plugins/games/*/manifest.json 通过 importlib.util.spec_from_file_location 动态加载。
"""
import copy
import importlib.util
import json
import os
import sys
import threading
from datetime import datetime

from . import db, embed, io_util

_MAX_SAVED_SESSIONS = 20
_POST_SESSION_AWARE_SEC = 7200  # 停玩后 2 小时内主窗保留轻量游戏背景感知


class PluginContext:
    """暴露给单个游戏插件的安全上下文（绝不暴露 memory.db 连接或 space.py）。"""

    def __init__(self, manager, slot):
        self._manager = manager
        self._slot = slot
        self.plugin_id = slot.plugin_id
        self.plugin_dir = slot.plugin_dir
        self.manifest = copy.deepcopy(slot.manifest)

    @property
    def config(self):
        return copy.deepcopy(self._slot.config)

    @property
    def memories(self):
        return copy.deepcopy(self._slot.memories)

    def save_config(self, cfg):
        return self._manager._save_plugin_config(self._slot, cfg)

    def emit_state(self):
        self._manager._emit_plugin_state(self._slot)

    def emit_chat(self, role, text, kind='chat'):
        self._manager._emit_plugin_chat(self._slot, role, text, kind=kind)

    def has_llm(self):
        return self._manager._has_llm()

    def llm_call(self, messages, temperature=0.3, max_tokens=320, json_mode=False, timeout=20, thinking=False):
        return self._manager._llm_call(
            messages,
            temperature=temperature,
            max_tokens=max_tokens,
            json_mode=json_mode,
            timeout=timeout,
            thinking=thinking,
        )

    def get_persona(self):
        return self._manager._get_persona()

    @staticmethod
    def extract_json_obj(text):
        return io_util.extract_json_obj(text)

    @staticmethod
    def strip_control_tags(text):
        return io_util.strip_control_tags(text)


class _PluginSlot:
    """单个插件的运行槽位（含故障隔离状态）。"""

    def __init__(self, plugin_id, plugin_dir, manifest):
        self.plugin_id = plugin_id
        self.plugin_dir = plugin_dir
        self.manifest = manifest if isinstance(manifest, dict) else {}
        self.name = str(self.manifest.get('name') or plugin_id)
        self.version = str(self.manifest.get('version') or '1.0.0')
        self.description = str(self.manifest.get('description') or '')
        self.modes = list(self.manifest.get('modes') or [])
        self.default_config = copy.deepcopy(self.manifest.get('default_config') or {})
        self.config_fields = list(self.manifest.get('config_fields') or [])
        self.config = copy.deepcopy(self.default_config)
        self.memories = []
        self.adapter = None
        self.status = 'ready'  # ready | error
        self.last_error = ''
        self.chat_history = []
        self._lock = threading.RLock()


class GamePluginManager:
    """扫描、隔离加载并统一托管 plugins/games/* 下的全部游戏插件。"""

    def __init__(self, base_dir, data_dir, db_path=None, conf=None,
                 on_state_change=None, on_chat_event=None,
                 get_client_persona=None, plugins_dir=None):
        self.base_dir = os.path.abspath(base_dir or '.')
        self.data_dir = os.path.abspath(data_dir or os.path.join(self.base_dir, 'data'))
        self.games_data_dir = os.path.join(self.data_dir, 'games')
        self.plugins_dir = os.path.abspath(plugins_dir) if plugins_dir else os.path.join(self.base_dir, 'plugins', 'games')
        self._db_path = db_path
        self._conf = conf or {}
        self._on_state_change = on_state_change
        self._on_chat_event = on_chat_event
        self._get_client_persona = get_client_persona
        self._lock = threading.RLock()
        self._slots = {}  # plugin_id -> _PluginSlot
        self._order = []  # ordered plugin_id list
        self.discover_and_load()

    # ---------- 内部托管工具 ----------

    def _config_path(self, plugin_id):
        return os.path.join(self.games_data_dir, f'{plugin_id}_config.json')

    def _memory_path(self, plugin_id):
        return os.path.join(self.games_data_dir, f'{plugin_id}_memory.json')

    def _load_plugin_config(self, slot):
        merged = copy.deepcopy(slot.default_config)
        # 兼容历史 config.toml [games.<id>] 首次平滑迁移（只读不回写 config.toml）
        legacy = ((self._conf or {}).get('games') or {}).get(slot.plugin_id)
        if isinstance(legacy, dict):
            for k, v in legacy.items():
                if k != 'mode' or 'mode' in merged:
                    merged[k] = v
                elif k == 'mode':
                    merged['mode'] = v
        path = self._config_path(slot.plugin_id)
        if os.path.isfile(path):
            try:
                with open(path, 'r', encoding='utf-8') as f:
                    saved = json.load(f)
                if isinstance(saved, dict):
                    merged.update(saved)
            except Exception:
                pass
        return merged

    def _save_plugin_config(self, slot, cfg):
        if not isinstance(cfg, dict):
            return False
        with slot._lock:
            slot.config = copy.deepcopy(cfg)
            snap = copy.deepcopy(slot.config)
        try:
            os.makedirs(self.games_data_dir, exist_ok=True)
            io_util.atomic_write_json(self._config_path(slot.plugin_id), snap, indent=2)
            return True
        except Exception:
            return False

    def _load_plugin_memories(self, plugin_id):
        candidates = [self._memory_path(plugin_id)]
        # 兼容旧版 data/rimworld_memory.json
        if plugin_id == 'rimworld':
            candidates.append(os.path.join(self.data_dir, 'rimworld_memory.json'))
        for path in candidates:
            if os.path.isfile(path):
                try:
                    with open(path, 'r', encoding='utf-8') as f:
                        obj = json.load(f)
                    sessions = obj.get('sessions') if isinstance(obj, dict) else None
                    if isinstance(sessions, list):
                        return list(sessions[-_MAX_SAVED_SESSIONS:])
                except Exception:
                    continue
        return []

    def _save_plugin_memory_entry(self, slot, entry):
        with slot._lock:
            slot.memories.append(entry)
            if len(slot.memories) > _MAX_SAVED_SESSIONS:
                slot.memories = slot.memories[-_MAX_SAVED_SESSIONS:]
            snap = copy.deepcopy(slot.memories)
        try:
            os.makedirs(self.games_data_dir, exist_ok=True)
            io_util.atomic_write_json(self._memory_path(slot.plugin_id), {'version': 1, 'sessions': snap}, indent=2)
        except Exception:
            pass

    def _has_llm(self):
        if not callable(self._get_client_persona):
            return False
        try:
            client, _p, _c = self._get_client_persona()
            return bool(client and getattr(client, 'name', '') != 'stub' and hasattr(client, '_post'))
        except Exception:
            return False

    def _get_persona(self):
        if not callable(self._get_client_persona):
            return ''
        try:
            _cli, persona_txt, _c = self._get_client_persona()
            return str(persona_txt or '')
        except Exception:
            return ''

    def _llm_call(self, messages, temperature=0.3, max_tokens=320, json_mode=False, timeout=20, thinking=False):
        if not callable(self._get_client_persona):
            raise RuntimeError('未配置模型上下文')
        client, _p, _c = self._get_client_persona()
        if not client or getattr(client, 'name', '') == 'stub' or not hasattr(client, '_post'):
            raise RuntimeError('未配置主对话模型 API Key')
        payload = {
            'messages': messages,
            'temperature': float(temperature),
            'max_tokens': int(max_tokens),
        }
        if not thinking:
            payload['thinking'] = {'type': 'disabled'}
        if json_mode:
            payload['response_format'] = {'type': 'json_object'}
        model_name = getattr(client, 'chat_model', '') or ''
        return client._post(payload, model_name, timeout=timeout, retry=0)

    def _emit_plugin_state(self, slot):
        if callable(self._on_state_change):
            try:
                st = self._safe_slot_status(slot, probe=False)
                self._on_state_change({
                    'game': slot.plugin_id,
                    'state': st,
                    'any_running': self.any_running(),
                })
            except Exception:
                pass

    def _emit_plugin_chat(self, slot, role, text, kind='chat'):
        txt = str(text or '').strip()
        if not txt:
            return
        entry = {
            'role': 'user' if role == 'user' else 'assistant',
            'text': txt,
            'kind': str(kind or 'chat'),
            'ts': datetime.now().strftime('%H:%M:%S'),
            'game': slot.plugin_id,
        }
        with slot._lock:
            slot.chat_history.append(entry)
            if len(slot.chat_history) > 40:
                slot.chat_history = slot.chat_history[-40:]
        if callable(self._on_chat_event):
            try:
                self._on_chat_event({'game': slot.plugin_id, 'entry': entry})
            except Exception:
                pass

    # ---------- 插件发现与隔离加载 ----------

    def discover_and_load(self):
        """扫描 plugins/games/*/manifest.json 并隔离加载。目录不存在或为空时静默返回空列表。"""
        with self._lock:
            self._slots = {}
            self._order = []
        if not os.path.isdir(self.plugins_dir):
            return []
        try:
            entries = sorted(os.listdir(self.plugins_dir))
        except Exception:
            return []

        for folder in entries:
            if folder.startswith('.') or folder.startswith('_'):
                continue
            pdir = os.path.join(self.plugins_dir, folder)
            if not os.path.isdir(pdir):
                continue
            mpath = os.path.join(pdir, 'manifest.json')
            if not os.path.isfile(mpath):
                continue

            # 1) 解析 manifest.json（容错隔离）
            try:
                with open(mpath, 'r', encoding='utf-8') as f:
                    manifest = json.load(f)
                if not isinstance(manifest, dict):
                    raise ValueError('manifest.json 必须是 JSON 对象')
                pid = str(manifest.get('id') or folder).strip().lower()
                if not pid:
                    pid = folder.lower()
                manifest['id'] = pid
            except Exception as exc:
                slot = _PluginSlot(folder.lower(), pdir, {'id': folder.lower(), 'name': folder})
                slot.status = 'error'
                slot.last_error = f'manifest.json 解析失败：{exc}'
                with self._lock:
                    self._slots[slot.plugin_id] = slot
                    self._order.append(slot.plugin_id)
                continue

            slot = _PluginSlot(manifest['id'], pdir, manifest)
            slot.config = self._load_plugin_config(slot)
            slot.memories = self._load_plugin_memories(slot.plugin_id)

            # 2) 动态加载 entry (adapter.py)
            entry_rel = str(manifest.get('entry') or 'adapter.py').strip()
            entry_path = os.path.abspath(os.path.join(pdir, entry_rel))
            try:
                if not entry_path.startswith(os.path.abspath(pdir) + os.sep) and entry_path != os.path.abspath(pdir):
                    raise ValueError('entry 路径越界')
                if not os.path.isfile(entry_path):
                    raise FileNotFoundError(f'找不到插件入口文件：{entry_rel}')
                mod_name = f'kawakaze_game_plugin_{slot.plugin_id}'
                spec = importlib.util.spec_from_file_location(mod_name, entry_path)
                if spec is None or spec.loader is None:
                    raise ImportError(f'无法创建模块加载规范：{entry_path}')
                mod = importlib.util.module_from_spec(spec)
                sys.modules[mod_name] = mod
                spec.loader.exec_module(mod)
                factory = getattr(mod, 'create_adapter', None)
                if not callable(factory):
                    raise AttributeError('adapter.py 缺少 create_adapter(ctx) 工厂函数')
                ctx = PluginContext(self, slot)
                slot.adapter = factory(ctx)
                slot.status = 'ready'
                slot.last_error = ''
            except Exception as exc:
                slot.adapter = None
                slot.status = 'error'
                slot.last_error = f'插件加载失败：{exc}'

            with self._lock:
                self._slots[slot.plugin_id] = slot
                self._order.append(slot.plugin_id)

        return list(self._order)

    # ---------- 统一外部接口 ----------

    def _get_slot(self, game_id):
        gid = str(game_id or '').strip().lower()
        with self._lock:
            if gid and gid in self._slots:
                return self._slots[gid]
            if not gid and self._order:
                return self._slots[self._order[0]]
        return None

    def _safe_slot_status(self, slot, probe=False):
        base = {
            'id': slot.plugin_id,
            'name': slot.name,
            'version': slot.version,
            'description': slot.description,
            'status': slot.status,
            'running': False,
            'connected': False,
            'mode': (slot.modes[0]['id'] if slot.modes and isinstance(slot.modes[0], dict) else ''),
            'modes': copy.deepcopy(slot.modes),
            'config': copy.deepcopy(slot.config),
            'default_config': copy.deepcopy(slot.default_config),
            'config_fields': copy.deepcopy(slot.config_fields),
            'summary': '',
            'recent_logs': [],
            'last_error': slot.last_error,
            'chat_history': list(slot.chat_history[-24:]),
        }
        if slot.adapter is None or slot.status == 'error':
            return base
        try:
            try:
                raw = slot.adapter.get_status(probe=probe)
            except TypeError:
                raw = slot.adapter.get_status()
            if isinstance(raw, dict):
                base.update(raw)
                # 保留标准元字段，防止适配器漏填
                base['id'] = slot.plugin_id
                base['name'] = raw.get('name') or slot.name
                base['version'] = raw.get('version') or slot.version
                base['description'] = raw.get('description') or slot.description
                base['modes'] = raw.get('modes') or copy.deepcopy(slot.modes)
                base['config_fields'] = raw.get('config_fields') or copy.deepcopy(slot.config_fields)
                base['status'] = raw.get('status') or 'ready'
                if not raw.get('chat_history'):
                    base['chat_history'] = list(slot.chat_history[-24:])
                return base
        except Exception as exc:
            base['status'] = 'error'
            base['last_error'] = f'状态读取异常：{exc}'
        return base

    def any_running(self):
        with self._lock:
            slots = [self._slots[k] for k in self._order if k in self._slots]
        for s in slots:
            if s.adapter is None or s.status == 'error':
                continue
            try:
                st = self._safe_slot_status(s, probe=False)
                if st.get('running'):
                    return True
            except Exception:
                continue
        return False

    def running_game_names(self):
        with self._lock:
            slots = [self._slots[k] for k in self._order if k in self._slots]
        names = []
        for s in slots:
            if s.adapter is None or s.status == 'error':
                continue
            try:
                st = self._safe_slot_status(s, probe=False)
                if st.get('running'):
                    names.append(str(st.get('name') or s.name))
            except Exception:
                continue
        return names

    def probe_game(self, game_id):
        """只读探活指定游戏插件，返回 (ok, err_msg, plugin_name, state_dict)。"""
        slot = self._get_slot(game_id)
        if not slot:
            return False, f'未找到已安装的游戏插件：{game_id}', str(game_id or ''), None
        if slot.adapter is None or slot.status == 'error':
            st = self._safe_slot_status(slot, probe=False)
            return False, (slot.last_error or f'插件 {slot.name} 当前不可用'), slot.name, st
        st = self._safe_slot_status(slot, probe=True)
        if st.get('running') or st.get('connected'):
            return True, '', slot.name, st
        err = str(st.get('last_error') or '').strip() or f'尚未检测到《{slot.name}》运行，请先启动游戏并确认对应 Mod 已启用'
        return False, err, slot.name, st

    def emit_system_note(self, game_id, text):
        slot = self._get_slot(game_id)
        if slot and str(text or '').strip():
            self._emit_plugin_chat(slot, 'assistant', str(text).strip(), kind='system')

    def status_payload(self, probe=True):
        with self._lock:
            slots = [self._slots[k] for k in self._order if k in self._slots]
        plugins = []
        games_map = {}
        any_run = False
        for s in slots:
            st = self._safe_slot_status(s, probe=probe)
            plugins.append(st)
            games_map[s.plugin_id] = st
            if st.get('running'):
                any_run = True
        return {
            'ok': True,
            'any_running': any_run,
            'plugins': plugins,
            'games': games_map,
        }

    def start_game(self, game_id, mode=None, config=None):
        slot = self._get_slot(game_id)
        if not slot:
            return {'ok': False, 'error': f'未找到已安装的游戏插件：{game_id}'}
        if slot.adapter is None or slot.status == 'error':
            return {
                'ok': False,
                'error': slot.last_error or f'插件 {slot.name} 当前不可用',
                'state': self._safe_slot_status(slot, probe=False),
            }
        try:
            res = slot.adapter.start(mode=mode, config=config)
            if not isinstance(res, dict):
                res = {'ok': bool(res)}
            st = self._safe_slot_status(slot, probe=False)
            self._emit_plugin_state(slot)
            return {
                'ok': bool(res.get('ok', False)),
                'error': str(res.get('error') or ''),
                'state': st,
                'any_running': self.any_running(),
            }
        except Exception as exc:
            slot.last_error = f'启动异常：{exc}'
            return {
                'ok': False,
                'error': slot.last_error,
                'state': self._safe_slot_status(slot, probe=False),
            }

    def stop_game(self, game_id, generate_digest=True):
        slot = self._get_slot(game_id)
        if not slot:
            return {'ok': False, 'error': f'未找到已安装的游戏插件：{game_id}'}
        if slot.adapter is None:
            return {'ok': True, 'state': self._safe_slot_status(slot, probe=False), 'any_running': self.any_running()}
        try:
            res = slot.adapter.stop()
            if not isinstance(res, dict):
                res = {'ok': True}
            summary_txt = str(res.get('session_summary') or '').strip()
            key_actions = res.get('key_actions') if isinstance(res.get('key_actions'), list) else []
            started_at = str(res.get('started_at') or '').strip()
            game_sum = str(res.get('summary') or '').strip()
            if generate_digest and summary_txt:
                threading.Thread(
                    target=self._record_session_memory,
                    args=(slot, summary_txt, game_sum, key_actions, started_at),
                    daemon=True,
                    name=f'game-digest-{slot.plugin_id}',
                ).start()
            st = self._safe_slot_status(slot, probe=False)
            self._emit_plugin_state(slot)
            return {
                'ok': bool(res.get('ok', True)),
                'error': str(res.get('error') or ''),
                'state': st,
                'any_running': self.any_running(),
            }
        except Exception as exc:
            slot.last_error = f'停止异常：{exc}'
            return {
                'ok': False,
                'error': slot.last_error,
                'state': self._safe_slot_status(slot, probe=False),
            }

    def stop_all(self, generate_digest=False):
        with self._lock:
            pids = list(self._order)
        for pid in pids:
            try:
                self.stop_game(pid, generate_digest=generate_digest)
            except Exception:
                pass

    def update_config(self, game_id, patch=None):
        slot = self._get_slot(game_id)
        if not slot:
            return {'ok': False, 'error': f'未找到已安装的游戏插件：{game_id}'}
        if slot.adapter is None or slot.status == 'error':
            return {
                'ok': False,
                'error': slot.last_error or f'插件 {slot.name} 当前不可用',
                'state': self._safe_slot_status(slot, probe=False),
            }
        try:
            cfg_patch = patch if isinstance(patch, dict) else {}
            res = slot.adapter.update_config(cfg_patch)
            st = self._safe_slot_status(slot, probe=False)
            self._emit_plugin_state(slot)
            return {
                'ok': True,
                'config': res if isinstance(res, dict) else st.get('config', {}),
                'state': st,
                'any_running': self.any_running(),
            }
        except Exception as exc:
            slot.last_error = f'配置更新异常：{exc}'
            return {
                'ok': False,
                'error': slot.last_error,
                'state': self._safe_slot_status(slot, probe=False),
            }

    def handle_chat_message(self, game_id, user_text):
        slot = self._get_slot(game_id)
        if not slot:
            return {'ok': False, 'error': f'未找到已安装的游戏插件：{game_id}'}
        if slot.adapter is None or slot.status == 'error':
            return {'ok': False, 'error': slot.last_error or f'插件 {slot.name} 当前不可用'}
        try:
            res = slot.adapter.handle_chat_message(str(user_text or ''), self._llm_call)
            if res is None:
                return {'ok': False, 'error': '当前游戏未响应聊天指令'}
            return res if isinstance(res, dict) else {'ok': True, 'reply': str(res)}
        except Exception as exc:
            return {'ok': False, 'error': f'游戏对话处理异常：{exc}'}

    def chat_context_line(self):
        """为主聊天窗提供 ≤ 150 字轻量游戏背景感知（运行中实时注入；停玩后 2 小时内保留刚玩过的记录；否则返回空串）。"""
        with self._lock:
            slots = [self._slots[k] for k in self._order if k in self._slots]
        live_lines = []
        for s in slots:
            if s.adapter is None or s.status == 'error':
                continue
            try:
                ln = str(s.adapter.chat_context_line() or '').strip()
                if ln:
                    live_lines.append(ln)
            except Exception:
                continue
        if live_lines:
            return '；'.join(live_lines)[:150]

        # 无运行中的插件时，检查最近 2 小时内刚结束的一局游戏记忆
        latest_dt = None
        latest_slot = None
        latest_mem = None
        now = datetime.now()
        for s in slots:
            with s._lock:
                mems = list(s.memories[-1:])
            if not mems or not isinstance(mems[0], dict):
                continue
            ended = str(mems[0].get('ended_at') or '').strip()
            digest = str(mems[0].get('digest') or '').strip()
            if not ended or not digest:
                continue
            try:
                dt = datetime.strptime(ended, '%Y-%m-%d %H:%M:%S')
                age = (now - dt).total_seconds()
                if 0 <= age <= _POST_SESSION_AWARE_SEC and (latest_dt is None or dt > latest_dt):
                    latest_dt = dt
                    latest_slot = s
                    latest_mem = mems[0]
            except Exception:
                continue
        if latest_dt and latest_slot and latest_mem:
            hhmm = latest_dt.strftime('%H:%M')
            clean_d = str(latest_mem.get('digest') or '')
            prefix = f'【游戏记录·{latest_slot.name}】'
            clean_d = clean_d.replace(prefix, '').replace('【游戏记录·环世界】', '').strip()
            return f'[最近游戏记录] 我刚刚亲自玩了一局{latest_slot.name}（{hhmm}结束）：{clean_d}'[:150]
        return ''

    # ---------- 统一局末记忆托管（唯一写 memory.db 入口） ----------

    def _record_session_memory(self, slot, session_summary, game_summary='', key_actions=None, started_at=''):
        """由插件管家统一写回 1 条第一人称情景记忆（importance=0.55）并落盘 data/games/<id>_memory.json。"""
        prefix = f'【游戏记录·{slot.name}】'
        body = str(session_summary or '').strip().replace('\n', ' ')
        if not body:
            return
        if not body.startswith('【游戏记录·'):
            body = prefix + body
        body = body[:140]
        now_ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

        # 1) 写入专属游戏记忆文件 data/games/<id>_memory.json
        self._save_plugin_memory_entry(slot, {
            'started_at': started_at or now_ts,
            'ended_at': now_ts,
            'summary': str(game_summary or '')[:120],
            'digest': body,
            'key_actions': list(key_actions or [])[-10:],
        })

        # 2) 写入主记忆库 episodic_memories（仅 1 条，importance=0.55，跨过主窗 >=0.5 近期门槛）
        if not self._db_path:
            return
        conf_live = self._conf
        if callable(self._get_client_persona):
            try:
                _cli, _p, c_live = self._get_client_persona()
                if c_live:
                    conf_live = c_live
            except Exception:
                pass
        try:
            wconn = db.connect(self._db_path)
            try:
                epi_id = db.insert_episodic(
                    wconn,
                    body,
                    now_ts,
                    0.55,
                    f'game:{slot.plugin_id}:{started_at or now_ts}',
                    feeling=f'亲自玩{slot.name}还挺有意思的',
                    source=f'game:{slot.plugin_id}',
                    category='game',
                )
                if epi_id is not None and conf_live and embed.is_enabled(conf_live):
                    emb_txt = embed.build_embedding_text(body, ts=now_ts, feeling=f'亲自玩{slot.name}还挺有意思的')
                    vec = embed.embed_text(emb_txt, conf_live)
                    blob = embed.pack_vector(vec) if vec is not None else b''
                    if blob:
                        db.set_episodic_embedding(wconn, epi_id, blob, embed.get_model(conf_live))
            finally:
                wconn.close()
            self._emit_plugin_chat(slot, 'assistant', f'这局收尾啦，我记进专属游戏记忆和回忆里了：{body}', kind='digest')
        except Exception:
            pass
