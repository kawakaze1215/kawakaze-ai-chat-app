# -*- coding: utf-8 -*-
"""江风（Kawakaze）无界面核心大脑（方案 A · Headless Daemon）。

职责：
- 完全无 tkinter 依赖，100% 复用 companion/ 全部 19 个核心模块；
- 独立托管：SQLite 记忆库、单线程串行 worker、60s 心跳（主动搭话/全屏避让/
  独处快照/90min 定时蒸馏/夜间睡眠态）、BCD 接话茬判定、退出限时蒸馏；
- 暴露本地 HTTP + SSE 推送服务（<5ms 实时同步给 Electron 聊天主窗与 Live2D 桌宠窗，
  彻底摆脱 bridge/*.json 文件轮询）；
- 同步托管 companion/mobile_server.py 手机局域网服务（同一套核心管道）；
- 支持 --parent-pid 守护：宿主 Electron 异常退出时自动收尾，绝不留僵尸进程。
"""
import argparse
import copy
import ctypes
import ctypes.wintypes as wt
import faulthandler
import hashlib
import json
import os
import queue
import random
import re
import secrets
import signal
import socket
import sqlite3
import sys
import threading
import time
import traceback
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

_BASE = (os.path.dirname(os.path.abspath(sys.executable))
         if getattr(sys, 'frozen', False)
         else os.path.dirname(os.path.abspath(__file__)))
if _BASE not in sys.path:
    sys.path.insert(0, _BASE)

from companion import backup as backup_mod, chat as chat_mod
from companion import config, daily_arc as daily_arc_mod, db, diary as diary_mod, douyin_bridge as douyin_bridge_mod, embed as embed_mod, game_manager as game_manager_mod, model, persona
from companion import emotion as emotion_mod
from companion import evolve as evolve_mod
from companion import image_gen as image_gen_mod
from companion import interests as interests_mod
from companion import io_util
from companion import local_openai_bridge
from companion import media_watch as media_mod
from companion import mobile_server
from companion import pet as pet_mod
from companion import pet_bridge as pet2_mod
from companion import presence as presence_mod
from companion import proactive as proactive_mod
from companion import prop_artist as prop_mod
from companion import secret
from companion import solitary as solitary_mod
from companion import space as space_mod
from companion import upcoming as upcoming_mod
from companion import vision as vision_mod
from companion import weather as weather_mod
from companion import world_assets as world_assets_mod


# ---------- 接话茬判定（与 ui.py 100% 一致，独立零 tkinter 依赖） ----------

_REPLY_STOP = set('的了吗呢吧啊哈嗯哦哼行好在是我你他她它这那又也就还都和跟对')
_REPLY_STOP_SINGLE = set(
    '到会儿着过样么什怎些个位次点时候得一下上来去说想看拿给出进开走回做用'
    '有无不态很挺真就才又把被让从向于比如因所但而或且虽然嘛啦呀哇昂哎唉喂嘿嗨')
_WORD_RUN_RE = re.compile(r'[0-9A-Za-z\u4e00-\u9fff]{2,}')
_ALNUM_CJK_RE = re.compile(r'[0-9A-Za-z\u4e00-\u9fff]')


def is_reply_to_proactive(text, proactive_text):
    """过滤停用词后仅按至少 2 字词元（2-gram / >=2 英文数字词）匹配，消除单字重叠误判（#90）。"""
    if not text or not proactive_text:
        return False
    pwords = set()
    for run in _WORD_RUN_RE.findall(proactive_text):
        if len(run) == 2:
            if not (set(run) & _REPLY_STOP):
                pwords.add(run)
        else:
            for i in range(len(run) - 1):
                bg = run[i:i + 2]
                if not (set(bg) & _REPLY_STOP):
                    pwords.add(bg)
    text_low = text.lower()
    for bg in pwords:
        if bg in text or (bg.isascii() and bg.lower() in text_low):
            return True
    return False


# ---------- 供 mobile_server 复用的轻量适配器 ----------

class _MobileAppAdapter:
    """线程安全移动端适配器：严禁暴露 _worker 独占的 self._d.conn。"""

    def __init__(self, daemon):
        self._d = daemon

    @property
    def db_path(self):
        return self._d.db_path

    @property
    def chat(self):
        return self._d.chat

    @property
    def _awaiting_reply(self):
        return self._d.busy

    def is_busy(self):
        return self._d.busy

    def submit_external(self, text):
        return self._d.submit_user_message(text, source='mobile')

    def _send_external(self, text):
        return self.submit_external(text)


class _SseSub:
    """单个 SSE 订阅通道（带显式断开标记，防止队列溢出后沦为僵尸保活连接）。"""

    def __init__(self, maxsize=256):
        self.q = queue.Queue(maxsize=maxsize)
        self.closed = threading.Event()

    def close(self):
        self.closed.set()
        try:
            self.q.put_nowait(None)
        except queue.Full:
            try:
                self.q.get_nowait()
            except queue.Empty:
                pass
            try:
                self.q.put_nowait(None)
            except queue.Full:
                pass


# ---------- 核心大脑 ----------

class CoreDaemon:
    def __init__(self, base_dir=None, token=None):
        self.base_dir = os.path.abspath(base_dir or _BASE)
        self.token = token or secrets.token_hex(16)
        self.conf_path = os.path.join(self.base_dir, 'config.toml')
        self.conf = config.load(self.conf_path)
        app_conf = self.conf.get('app', {})
        self.data_dir = os.path.join(
            self.base_dir, app_conf.get('data_dir', 'data'))
        os.makedirs(self.data_dir, exist_ok=True)
        self.db_path = os.path.join(self.data_dir, 'memory.db')

        # 工作线程专属连接（所有写操作在 _worker 串行）
        self.conn = db.connect(self.db_path)
        db.init_db(self.conn)
        proactive_mod.ensure_table(self.conn)

        self._load_api_key()
        self.client = model.make_client(self.conf)

        persona_path = os.path.join(
            self.data_dir, app_conf.get('persona_file', 'soul.md'))
        if not persona.find(persona_path):
            raise FileNotFoundError(
                '找不到人设文件：%s（及加密版本）' % persona_path)
        persona_text = persona.load(persona_path)

        self.chat = chat_mod.Chat(
            self.conn, self.client, persona_text, self.conf,
            debug_log=os.path.join(self.data_dir, 'distill_debug.log'),
            data_dir=self.data_dir)

        # 状态与调度（全面受 self._lock / self._conf_lock / self._shutdown_lock 保护）
        self.closing = False
        self._lock = threading.RLock()
        self._conf_lock = threading.RLock()
        self._shutdown_lock = threading.Lock()
        self._shutdown_started = False
        self._worker_thread = None
        self._inflight_turns = 0
        self._peeking = False
        self._talking = False
        self.sleeping = pet_mod.in_quiet(self.conf.get('proactive', {}))
        self._fsm_state = 'SLEEP' if self.sleeping else 'IDLE'
        self._jobs = queue.Queue()
        self._sse_lock = threading.Lock()
        self._sse_subs = []
        self._shutdown_done = threading.Event()
        self._shutdown_lines = []
        self._stop_event = threading.Event()
        self._logger = io_util.get_rotating_logger(
            'kawakaze.core_daemon',
            os.path.join(self.data_dir, 'core_daemon.log'),
        )

        self._dec_state = {}
        self._sol_state = {
            'a_next': None, 'b_next': None,
            'boot': datetime.now(), 'last_snap': None,
            'night_next': None, 'afternoon_next': None,
        }
        self._last_distill_try = datetime.now()
        self._daily_arc_tried_date = ''
        self._diary_tried_dates = set()
        self._last_backup_check_date = ''
        self._diary_manual_lock = threading.Lock()
        self._evolve_lock = threading.Lock()
        self._mem_write_lock = threading.Lock()
        self._backfill_lock = threading.Lock()
        self._backfill_state = {
            'running': False, 'done': 0, 'total': 0,
            'updated': 0, 'skipped': 0, 'error': '',
        }
        self._last_neglect_check_date = ''
        self._last_evolve_check_ts = 0.0
        self._last_skip_line = 0.0
        self._last_prop = None
        self._mobile_state = None
        self.mobile_url = ''
        self._douyin = douyin_bridge_mod.DouyinBridge(self)
        self._last_game_space_refresh_ts = 0.0
        self._had_running_game = False
        self._games = game_manager_mod.GamePluginManager(
            base_dir=self.base_dir,
            data_dir=self.data_dir,
            db_path=self.db_path,
            conf=self.conf,
            on_state_change=self._on_game_state_change,
            on_chat_event=lambda payload: self.broadcast('game_chat', payload),
            get_client_persona=self._snapshot_game_llm_context,
        )
        self.httpd = None

        # #1 窥屏 / #3 前台白名单感知 / #4 极简听歌追踪
        pconf = self.conf.get('peek') or {}
        self.peek_on = bool(pconf.get('on', True))
        self.peek_hotkey = str(pconf.get('hotkey') or 'Alt+Shift+K').strip()
        try:
            self.peek_prob = max(0.0, min(1.0, float(pconf.get('prob', 0.10))))
        except (TypeError, ValueError):
            self.peek_prob = 0.10
        self._presence = presence_mod.PresenceTracker()
        self._media = media_mod.MediaWatcher()
        self._weather = weather_mod.WeatherTracker(self.data_dir)
        self._late_night_tired = False
        self.chat.extra_context_fn = self._extra_context_lines

        # 启动前单线程做一次冷落衰减检查（在 _worker 启动前安全访问 self.conn）
        try:
            last_u = solitary_mod.last_user_ts(self.conn)
            emotion_mod.decay_impression_if_neglected(self.data_dir, last_u, self.conf)
            self._last_neglect_check_date = datetime.now().strftime('%Y-%m-%d')
        except Exception:
            pass

        # 读取初始情绪
        self._emo_tag = '平静'
        self._state_text = ''
        self._live2d_emo = 'calm'
        self._refresh_emotion_cache(broadcast=False)

    # ---------- 密钥与模型 ----------

    @staticmethod
    def _clear_config_toml_key(conf_path, section_name, key_name='api_key'):
        """原子清空 config.toml 指定节中的明文密钥字段（保留全部注释与排版）。"""
        if not conf_path or not os.path.isfile(conf_path):
            return False
        try:
            with open(conf_path, 'r', encoding='utf-8') as f:
                lines = f.readlines()
            cur_sec = ''
            changed = False
            key_re = re.compile(
                r'^(\s*' + re.escape(key_name) + r'\s*=\s*)(["\'])(.*?)\2(.*)$'
            )
            out = []
            for raw in lines:
                body = raw.rstrip('\r\n')
                nl = raw[len(body):]
                stripped = body.strip()
                if stripped.startswith('[') and ']' in stripped and not stripped.startswith('#'):
                    sec = stripped[1:stripped.index(']')].strip()
                    cur_sec = sec
                    out.append(raw)
                    continue
                if cur_sec == section_name and not stripped.startswith('#'):
                    m = key_re.match(body)
                    if m and m.group(3).strip():
                        out.append(f'{m.group(1)}""{m.group(4)}{nl}')
                        changed = True
                        continue
                out.append(raw)
            if changed:
                io_util.atomic_write_text(conf_path, ''.join(out), encoding='utf-8')
                config.clear_cache(conf_path)
            return changed
        except Exception:
            return False

    def _load_api_key(self):
        """密钥加载优先级：DPAPI 托管状态优先于 config.toml 明文；迁移自检通过后清空明文残留。"""
        m = self.conf.setdefault('model', {})
        plain = str(m.get('api_key', '') or '').strip()
        saved = secret.load_api_key(self.data_dir)
        if saved:
            m['api_key'] = saved
            if plain:
                self._clear_config_toml_key(self.conf_path, 'model', 'api_key')
        elif plain:
            if secret.save_api_key(self.data_dir, plain) and secret.load_api_key(self.data_dir) == plain:
                self._clear_config_toml_key(self.conf_path, 'model', 'api_key')
            m['api_key'] = plain

        v = self.conf.setdefault('vision', {})
        vplain = str(v.get('api_key', '') or '').strip()
        if secret.is_vision_key_cleared(self.data_dir):
            v['api_key'] = ''
            if vplain:
                self._clear_config_toml_key(self.conf_path, 'vision', 'api_key')
        else:
            vsaved = secret.load_vision_key(self.data_dir)
            if vsaved:
                v['api_key'] = vsaved
                if vplain:
                    self._clear_config_toml_key(self.conf_path, 'vision', 'api_key')
            elif vplain:
                if secret.save_vision_key(self.data_dir, vplain) and secret.load_vision_key(self.data_dir) == vplain:
                    self._clear_config_toml_key(self.conf_path, 'vision', 'api_key')
                v['api_key'] = vplain

    @property
    def busy(self):
        with self._lock:
            return (self._inflight_turns > 0) or self._peeking

    @property
    def talking(self):
        with self._lock:
            return self._talking

    @talking.setter
    def talking(self, val):
        with self._lock:
            self._talking = bool(val)

    @property
    def fsm_state(self):
        with self._lock:
            return self._fsm_state

    @fsm_state.setter
    def fsm_state(self, val):
        with self._lock:
            self._fsm_state = val

    def _snapshot_conf_client(self):
        with self._conf_lock:
            return self.conf, self.client

    def set_api_keys(self, key='', vision_key=None, clear_vision=False):
        """保存 DeepSeek（必填）与火山方舟视觉（选填）API Key，并同步清理 config.toml 明文残留。"""
        key = str(key or '').strip()
        with self._conf_lock:
            has_existing = self.client.name != 'stub'
            if not key and not has_existing:
                return False, '请填写 DeepSeek API Key（必填）'

            new_conf = copy.deepcopy(self.conf)
            new_client = self.client

            if key:
                if secret.save_api_key(self.data_dir, key):
                    self._clear_config_toml_key(self.conf_path, 'model', 'api_key')
                new_conf.setdefault('model', {})['api_key'] = key
                new_client = model.make_client(new_conf)

            vconf = new_conf.setdefault('vision', {})
            if clear_vision:
                secret.clear_vision_key(self.data_dir)
                self._clear_config_toml_key(self.conf_path, 'vision', 'api_key')
                vconf['api_key'] = ''
            elif vision_key is not None:
                vk = str(vision_key or '').strip()
                if vk:
                    if secret.save_vision_key(self.data_dir, vk):
                        self._clear_config_toml_key(self.conf_path, 'vision', 'api_key')
                    vconf['api_key'] = vk

            self.conf = new_conf
            self.client = new_client
            self.chat.conf = new_conf
            self.chat.client = new_client

            meta_payload = {
                'mode': self.mode_label(),
                'has_key': new_client.name != 'stub',
                'vision_on': vision_mod.is_enabled(new_conf),
                'vision_mode': vision_mod.get_mode(new_conf),
                'peek_on': self.peek_on,
                'peek_hotkey': self.peek_hotkey,
                'peek_prob': self.peek_prob,
            }

        self.broadcast('meta', meta_payload)
        return True, ''

    def set_api_key(self, key):
        ok, _err = self.set_api_keys(key=key)
        return ok

    def mode_label(self):
        return ('占位回复模式' if self.client.name == 'stub'
                else '模型 %s' % self.client.chat_model)

    def bubble_secs(self):
        try:
            return max(3, int(float(
                self.conf.get('pet2', {}).get('bubble_secs', 12) or 12)))
        except (TypeError, ValueError):
            return 12

    # ---------- 短生命周期只读连接 ----------

    def open_read_conn(self):
        """返回短生命周期只读 SQLite 连接上下文（with 结束立即 close()，零句柄泄漏）。"""
        return db.open_readonly(self.db_path, timeout=3.0)

    # ---------- SSE 广播总线 ----------

    def subscribe_sse(self):
        sub = _SseSub(maxsize=256)
        with self._sse_lock:
            self._sse_subs.append(sub)
        return sub

    def unsubscribe_sse(self, sub):
        with self._sse_lock:
            if sub in self._sse_subs:
                self._sse_subs.remove(sub)

    def broadcast(self, event, data):
        payload = json.dumps(data, ensure_ascii=False)
        msg = 'event: %s\ndata: %s\n\n' % (event, payload)
        with self._sse_lock:
            dead = []
            for sub in self._sse_subs:
                if sub.closed.is_set():
                    dead.append(sub)
                    continue
                try:
                    sub.q.put_nowait(msg)
                except queue.Full:
                    dead.append(sub)
            for sub in dead:
                if sub in self._sse_subs:
                    self._sse_subs.remove(sub)
                sub.close()

    def _refresh_emotion_cache(self, broadcast=True):
        try:
            st = emotion_mod.read_state(self.data_dir)
        except Exception:
            st = {'state': '平静', 'emotion': '平静'}
        tag = st.get('emotion') or '平静'
        note = (st.get('state') or '').strip()
        l2d = pet2_mod.emotion_to_live2d(tag, note)
        self._emo_tag = tag
        self._state_text = note
        self._live2d_emo = l2d
        if broadcast:
            self._broadcast_pet_state()

    def _extra_context_lines(self):
        lines = []
        try:
            pl = self._presence.context_line(self.conf)
            if pl:
                lines.append(pl)
        except Exception:
            pass
        try:
            ml = self._media.context_line(self.data_dir, self.conf)
            if ml:
                lines.append(ml)
        except Exception:
            pass
        try:
            wl = self._weather.context_line(self.conf)
            if wl:
                lines.append(wl)
        except Exception:
            pass
        try:
            gl = self._games.chat_context_line() if getattr(self, '_games', None) else ''
            if gl:
                lines.append(gl)
        except Exception:
            pass
        return lines

    def _snapshot_game_llm_context(self):
        conf_snap, client_snap = self._snapshot_conf_client()
        persona_txt = getattr(self.chat, 'persona', '') if getattr(self, 'chat', None) else ''
        return client_snap, persona_txt, conf_snap

    def _active_somatics_payload(self):
        """纯只读构建瞬时 active_somatics 摘要供 SSE 附带（绝不写回 world_state.json）。"""
        try:
            snap = space_mod.somatic_snapshot(self.data_dir, self.conf)
            items = [
                {
                    'type': t.get('type', ''),
                    'label': t.get('label', ''),
                    'stage': t.get('stage', 'fresh'),
                    'remaining_ratio': t.get('remaining_ratio', 1.0),
                    'rendered': t.get('rendered', ''),
                }
                for t in (snap.get('traces') or [])
            ]
            return items, str(snap.get('summary') or '')
        except Exception:
            return [], ''

    def _broadcast_space_state(self, state_obj):
        items, summary = self._active_somatics_payload()
        self.broadcast('space_state', {
            'state': state_obj,
            'active_somatics': items,
            'somatic_summary': summary,
        })

    def space_somatic_payload(self):
        snap = space_mod.somatic_snapshot(self.data_dir, self.conf)
        out = {'ok': True}
        out.update(snap)
        return out

    def space_touch_payload(self, source='room', action='pat'):
        res = space_mod.record_touch(self.data_dir, source, action=action, conf=self.conf)
        if not res.get('ok'):
            return {'ok': False, 'error': res.get('reason') or 'touch_disabled'}
        st_obj = res.get('state')
        if st_obj is not None:
            self._broadcast_space_state(st_obj)
        items, summary = self._active_somatics_payload()
        return {
            'ok': True,
            'source': res.get('source', source),
            'action': res.get('action', action),
            'trace_type': res.get('trace_type', ''),
            'label': res.get('label', ''),
            'flipped_to_ruffled': bool(res.get('flipped_to_ruffled')),
            'active_somatics': items,
            'somatic_summary': summary,
        }

    def _on_game_state_change(self, payload):
        self.broadcast('game_state', payload)
        try:
            any_run = bool(isinstance(payload, dict) and payload.get('any_running'))
            if any_run:
                self._had_running_game = True
            elif self._had_running_game:
                self._had_running_game = False
                st_obj = payload.get('state') if isinstance(payload, dict) else {}
                gname = str((st_obj or {}).get('name') or '')
                left = space_mod.leave_game_session(self.data_dir, game_name=gname, conf=self.conf)
                if left is not None:
                    self._broadcast_space_state(left)
        except Exception:
            pass

    def games_status_payload(self, probe=True):
        gm = getattr(self, '_games', None)
        if not gm:
            return {'ok': True, 'any_running': False, 'plugins': [], 'games': {}}
        return gm.status_payload(probe=probe)

    def games_start(self, game='', mode=None, config=None, space_policy='auto'):
        gm = getattr(self, '_games', None)
        if not gm:
            return {'ok': False, 'error': '游戏插件管家未初始化'}
        pol = str(space_policy or 'auto').strip().lower()
        if pol not in ('auto', 'defer', 'bypass'):
            pol = 'auto'

        # 1) 先做游戏端口探活，避免未开游戏却让江风白坐电脑桌或入队预约
        ok_p, err_p, gname, st_p = gm.probe_game(game)
        if not ok_p:
            return {'ok': False, 'error': err_p, 'state': st_p}

        # 2) 协调虚拟空间在场状态（bypass 跳过小屋联动直接开玩）
        entered_space = False
        if pol != 'bypass':
            try:
                sp_res = space_mod.request_game_session(
                    self.data_dir,
                    game_id=game,
                    game_name=gname,
                    mode=mode or '',
                    conf=self.conf,
                    policy=pol,
                    game_config=config,
                )
            except Exception:
                sp_res = {'status': 'accepted', 'state': None}
            sp_status = (sp_res or {}).get('status', 'accepted')
            if sp_status == 'deferred':
                if sp_res.get('state') is not None:
                    self._broadcast_space_state(sp_res['state'])
                return {
                    'ok': True,
                    'deferred': True,
                    'run_at': sp_res.get('run_at', ''),
                    'message': sp_res.get('reason', ''),
                    'state': st_p,
                    'any_running': gm.any_running(),
                }
            if sp_status == 'refused':
                return {
                    'ok': False,
                    'refused': True,
                    'can_defer': bool(sp_res.get('can_defer', False)),
                    'message': sp_res.get('reason', ''),
                    'error': sp_res.get('reason', ''),
                    'state': st_p,
                    'any_running': gm.any_running(),
                }
            if sp_res.get('state') is not None:
                entered_space = True
                self._broadcast_space_state(sp_res['state'])

        res = gm.start_game(game, mode=mode, config=config)
        if res.get('ok'):
            self._had_running_game = True
            self._last_game_space_refresh_ts = time.monotonic()
        elif entered_space:
            try:
                left = space_mod.leave_game_session(self.data_dir, game_name=gname, conf=self.conf)
                if left is not None:
                    self._broadcast_space_state(left)
            except Exception:
                pass
        return res

    def games_stop(self, game=''):
        gm = getattr(self, '_games', None)
        if not gm:
            return {'ok': False, 'error': '游戏插件管家未初始化'}
        st_before = gm.status_payload(probe=False).get('games', {}).get(str(game or '').strip().lower(), {})
        gname = str(st_before.get('name') or game or '')
        res = gm.stop_game(game, generate_digest=True)
        if not gm.any_running():
            self._had_running_game = False
            try:
                left = space_mod.leave_game_session(self.data_dir, game_name=gname, conf=self.conf)
                if left is not None:
                    self._broadcast_space_state(left)
            except Exception:
                pass
        return res

    def games_config(self, game='', patch=None):
        gm = getattr(self, '_games', None)
        if not gm:
            return {'ok': False, 'error': '游戏插件管家未初始化'}
        return gm.update_config(game, patch=patch)

    def games_chat(self, game='', text=''):
        gm = getattr(self, '_games', None)
        if not gm:
            return {'ok': False, 'error': '游戏插件管家未初始化'}
        return gm.handle_chat_message(game, text)

    def _emit_prop(self, prop_event):
        if not prop_event:
            return
        def _send(payload):
            if isinstance(payload, dict) and payload.get('svg'):
                dur = max(5.0, float(payload.get('duration_ms', 90000) or 90000) / 1000.0)
                self._last_prop = (time.time() + dur, payload)
                self.broadcast('show_prop', payload)
        try:
            prop_mod.dispatch_prop(
                self.client, self.data_dir, self.conf, prop_event, _send,
            )
        except Exception:
            pass

    def _broadcast_pet_state(self):
        l2d = self._live2d_emo
        if self._late_night_tired and l2d == 'calm' and not self.sleeping:
            l2d = 'speechless'
        self.broadcast('pet_state', {
            'emotion': self._emo_tag,
            'live2d_emotion': l2d,
            'state_text': self._state_text,
            'talking': self.talking,
            'sleeping': self.sleeping,
            'fsm_state': self.fsm_state,
            'busy': self.busy,
            'late_night_tired': self._late_night_tired,
        })

    # ---------- 状态快照与记忆查询 ----------

    def init_payload(self, limit=60):
        conf_snap, client_snap = self._snapshot_conf_client()
        with self.open_read_conn() as conn:
            rows = conn.execute(
                'SELECT id, role, content, ts, emotion FROM messages '
                'ORDER BY id DESC LIMIT ?', (limit,)).fetchall()
        msgs = [{
            'id': r['id'],
            'role': r['role'],
            'content': r['content'],
            'ts': str(r['ts'])[:16],
            'emotion': r['emotion'] or '',
        } for r in reversed(rows)]
        try:
            imp = emotion_mod.read_impression(self.data_dir)
        except Exception:
            imp = {'label': '熟稔', 'value': 0.5}
        return {
            'ok': True,
            'messages': msgs,
            'emotion': self._emo_tag,
            'live2d_emotion': self._live2d_emo,
            'state_text': self._state_text,
            'impression': imp.get('label', ''),
            'talking': self.talking,
            'sleeping': self.sleeping,
            'fsm_state': self.fsm_state,
            'busy': self.busy,
            'mode': ('占位回复模式' if client_snap.name == 'stub'
                     else '模型 %s' % client_snap.chat_model),
            'has_key': client_snap.name != 'stub',
            'mobile_url': self.mobile_url,
            'bubble_secs': self.bubble_secs(),
            'close_action': (conf_snap.get('ui', {}) or {}).get(
                'close_action', 'ask'),
            'pet_default_on': bool(
                (conf_snap.get('pet2', {}) or {}).get('on', True)),
            'debounce_ms': int(
                (conf_snap.get('chat', {}) or {}).get('debounce_ms', 2200)),
            'vision_on': vision_mod.is_enabled(conf_snap),
            'vision_mode': vision_mod.get_mode(conf_snap),
            'peek_on': self.peek_on,
            'peek_hotkey': self.peek_hotkey,
            'peek_prob': self.peek_prob,
            'weather': self._weather.current(conf_snap),
            'current_prop': (
                self._last_prop[1]
                if (self._last_prop and time.time() < self._last_prop[0])
                else None
            ),
            'dev_mode': (not getattr(sys, 'frozen', False)) and bool(
                (conf_snap.get('ui') or {}).get('dev_tools', False)),
        }

    def memory_payload(self, include_retired=False):
        conf_snap, _ = self._snapshot_conf_client()
        retired_episodic = []
        deleted_profiles = []
        with self.open_read_conn() as conn:
            profiles = [{
                'key': p['key'],
                'value': p['value'],
                'confidence': round(float(p['confidence']), 2),
                'updated_at': str(p['updated_at'] or '')[:16],
            } for p in db.all_profiles(conn)]
            episodic = [{
                'id': e['id'],
                'ts': str(e['ts'])[:16],
                'content': e['content'],
                'feeling': e['feeling'] or '',
                'confused': bool(e['confused']),
                'pinned': bool(e['pinned']) if 'pinned' in e.keys() else False,
                'source_ids': str(e['source_ids'] or ''),
                'importance': round(float(e['importance']), 2),
            } for e in db.all_episodic(conn, limit=80)]
            if include_retired:
                ret_rows = conn.execute(
                    "SELECT * FROM episodic_memories WHERE superseded_by IS NOT NULL "
                    "ORDER BY ts DESC LIMIT 50"
                ).fetchall()
                retired_episodic = [{
                    'id': e['id'],
                    'ts': str(e['ts'])[:16],
                    'content': e['content'],
                    'feeling': e['feeling'] or '',
                    'superseded_by': e['superseded_by'],
                    'importance': round(float(e['importance']), 2),
                } for e in ret_rows]
                active_keys = {p['key'] for p in profiles}
                rev_rows = conn.execute(
                    "SELECT * FROM profile_revisions WHERE op='delete' "
                    "ORDER BY id DESC LIMIT 60"
                ).fetchall()
                seen_dk = set()
                for rv in rev_rows:
                    k = str(rv['key'] or '')
                    if not k or k in active_keys or k in seen_dk:
                        continue
                    seen_dk.add(k)
                    deleted_profiles.append({
                        'key': k,
                        'old_value': rv['old_value'] or '',
                        'old_confidence': round(float(rv['old_confidence'] or 0.6), 2),
                        'source_quote': rv['source_quote'] or '',
                        'changed_at': str(rv['changed_at'] or '')[:16],
                    })
                    if len(deleted_profiles) >= 30:
                        break
        solitary = [{
            'ts': str(s.get('ts', ''))[:16],
            'thought': s.get('thought', ''),
            'mood': s.get('mood', ''),
            'drift': s.get('drift', ''),
        } for s in solitary_mod.read_all(self.data_dir)[-10:]]
        interests = []
        try:
            for it in interests_mod.load(self.data_dir):
                tier = interests_mod.tier_of(it)
                if tier != 'dormant':
                    interests.append({
                        'topic': it.get('topic', ''),
                        'tier': tier,
                        'stance': it.get('stance', ''),
                        'notes': it.get('notes') or [],
                    })
        except Exception:
            pass
        try:
            imp = emotion_mod.read_impression(self.data_dir)
        except Exception:
            imp = {'label': '', 'value': 0.5}
        try:
            arc = daily_arc_mod.read_today(self.data_dir)
        except Exception:
            arc = None
        try:
            diaries = diary_mod.list_diaries(self.data_dir, limit=60)
            today_str = datetime.now().strftime('%Y-%m-%d')
            diary_has_today = diary_mod.has_date(self.data_dir, today_str)
        except Exception:
            diaries = []
            diary_has_today = False
        return {
            'ok': True,
            'impression': imp,
            'state': {
                'emotion': self._emo_tag,
                'state_text': self._state_text,
            },
            'profiles': profiles,
            'episodic': episodic,
            'retired_episodic': retired_episodic,
            'deleted_profiles': deleted_profiles,
            'solitary': list(reversed(solitary)),
            'interests': interests,
            'daily_arc': arc,
            'diaries': diaries,
            'diary_on': diary_mod.is_enabled(self.conf),
            'diary_has_today': diary_has_today,
        }

    # ---------- Phase 4.1：记忆管理台写操作（保留原话与修订留痕） ----------

    def _reembed_episodic_async(self, epi_id, content, ts='', feeling='', source_ids=''):
        conf_snap, _ = self._snapshot_conf_client()
        if not embed_mod.is_enabled(conf_snap):
            return
        def _job():
            try:
                with self.open_read_conn() as rconn:
                    uq = embed_mod._lookup_source_quote(rconn, source_ids)
                emb_txt = embed_mod.build_embedding_text(content, ts=ts, feeling=feeling, user_quote=uq)
                vec = embed_mod.embed_text(emb_txt, conf_snap)
                blob = embed_mod.pack_vector(vec) if vec is not None else b''
                if blob:
                    model_name = embed_mod.get_model(conf_snap)
                    with self._mem_write_lock:
                        wconn = db.connect(self.db_path)
                        try:
                            db.set_episodic_embedding(wconn, epi_id, blob, model_name)
                        finally:
                            wconn.close()
            except Exception:
                pass
        threading.Thread(target=_job, daemon=True, name='reembed-epi').start()

    def memory_update(self, kind, payload):
        kind = str(kind or '').strip().lower()
        reason = str((payload or {}).get('reason') or '').strip()[:160]
        if not reason:
            return {'ok': False, 'error': '请填写修改原因'}
        with self._mem_write_lock:
            wconn = db.connect(self.db_path)
            try:
                if kind == 'profile':
                    key = str((payload or {}).get('key') or '').strip()
                    val = str((payload or {}).get('value') or '').strip()
                    if not key or not val:
                        return {'ok': False, 'error': '画像名称与内容不能为空'}
                    old = db.get_profile(wconn, key)
                    old_val = old['value'] if old is not None else None
                    old_conf = float(old['confidence']) if old is not None else None
                    try:
                        new_conf = float((payload or {}).get('confidence', old_conf if old_conf is not None else 0.9))
                        new_conf = max(0.0, min(1.0, new_conf))
                    except (TypeError, ValueError):
                        new_conf = 0.9
                    wconn.execute('BEGIN')
                    try:
                        db.insert_profile_revision(
                            wconn, key,
                            old_value=old_val, old_confidence=old_conf,
                            new_value=val, new_confidence=new_conf,
                            op='manual_update', source_quote='手动编辑：' + reason,
                        )
                        db.upsert_profile(wconn, key, val, new_conf)
                        wconn.execute('COMMIT')
                    except Exception:
                        if wconn.in_transaction:
                            wconn.execute('ROLLBACK')
                        raise
                    return {'ok': True, 'kind': 'profile', 'key': key}

                if kind == 'episodic':
                    try:
                        eid = int((payload or {}).get('id'))
                    except (TypeError, ValueError):
                        return {'ok': False, 'error': '无效的记忆 ID'}
                    content = str((payload or {}).get('content') or '').strip()
                    feeling = (payload or {}).get('feeling')
                    if not content:
                        return {'ok': False, 'error': '记忆内容不能为空'}
                    old = wconn.execute(
                        "SELECT id, ts, content, feeling, source_ids FROM episodic_memories WHERE id=?",
                        (eid,),
                    ).fetchone()
                    if not old:
                        return {'ok': False, 'error': '记忆不存在'}
                    wconn.execute('BEGIN')
                    try:
                        ok = db.update_episodic_content(wconn, eid, content, feeling=feeling)
                        if not ok:
                            wconn.execute('ROLLBACK')
                            return {'ok': False, 'error': '更新失败（可能与现有记忆内容重复）'}
                        db.insert_profile_revision(
                            wconn, 'episodic:#%d' % eid,
                            old_value=old['content'], old_confidence=None,
                            new_value=content, new_confidence=None,
                            op='manual_update', source_quote='手动编辑：' + reason,
                        )
                        wconn.execute('COMMIT')
                    except Exception:
                        if wconn.in_transaction:
                            wconn.execute('ROLLBACK')
                        raise
                    new_feel = str(feeling if feeling is not None else (old['feeling'] or ''))
                    self._reembed_episodic_async(
                        eid, content, ts=str(old['ts'] or ''),
                        feeling=new_feel, source_ids=str(old['source_ids'] or ''),
                    )
                    return {'ok': True, 'kind': 'episodic', 'id': eid}
                return {'ok': False, 'error': '未知类型'}
            finally:
                wconn.close()

    def memory_delete(self, kind, payload):
        """软退役（绝不删除 messages 原话表）：情景记 superseded_by=-1，画像删前留痕 profile_revisions。"""
        kind = str(kind or '').strip().lower()
        reason = str((payload or {}).get('reason') or '').strip()[:160]
        if not reason:
            return {'ok': False, 'error': '请填写退役/删除原因'}
        with self._mem_write_lock:
            wconn = db.connect(self.db_path)
            try:
                if kind == 'episodic':
                    try:
                        eid = int((payload or {}).get('id'))
                    except (TypeError, ValueError):
                        return {'ok': False, 'error': '无效的记忆 ID'}
                    old = wconn.execute(
                        "SELECT id, content FROM episodic_memories WHERE id=? AND superseded_by IS NULL",
                        (eid,),
                    ).fetchone()
                    if not old:
                        return {'ok': False, 'error': '记忆不存在或已退役'}
                    wconn.execute('BEGIN')
                    try:
                        wconn.execute(
                            "UPDATE episodic_memories SET superseded_by=-1 WHERE id=?",
                            (eid,),
                        )
                        db.insert_profile_revision(
                            wconn, 'episodic:#%d' % eid,
                            old_value=old['content'], old_confidence=None,
                            new_value=None, new_confidence=None,
                            op='manual_retire', source_quote='手动退役：' + reason,
                        )
                        wconn.execute('COMMIT')
                        db.bump_write_version()
                    except Exception:
                        if wconn.in_transaction:
                            wconn.execute('ROLLBACK')
                        raise
                    return {'ok': True, 'kind': 'episodic', 'id': eid}

                if kind == 'profile':
                    key = str((payload or {}).get('key') or '').strip()
                    if not key:
                        return {'ok': False, 'error': '画像名称不能为空'}
                    old = db.get_profile(wconn, key)
                    if not old:
                        return {'ok': False, 'error': '画像不存在'}
                    wconn.execute('BEGIN')
                    try:
                        db.insert_profile_revision(
                            wconn, key,
                            old_value=old['value'], old_confidence=float(old['confidence']),
                            new_value=None, new_confidence=None,
                            op='delete', source_quote='手动退役：' + reason,
                        )
                        wconn.execute("DELETE FROM profile_facts WHERE key=?", (key,))
                        wconn.execute('COMMIT')
                    except Exception:
                        if wconn.in_transaction:
                            wconn.execute('ROLLBACK')
                        raise
                    return {'ok': True, 'kind': 'profile', 'key': key}
                return {'ok': False, 'error': '未知类型'}
            finally:
                wconn.close()

    def memory_restore(self, kind, payload):
        """一键恢复已软退役的情景记忆或已删除的画像事实。"""
        kind = str(kind or '').strip().lower()
        with self._mem_write_lock:
            wconn = db.connect(self.db_path)
            try:
                if kind == 'episodic':
                    try:
                        eid = int((payload or {}).get('id'))
                    except (TypeError, ValueError):
                        return {'ok': False, 'error': '无效的记忆 ID'}
                    old = wconn.execute(
                        "SELECT id, content FROM episodic_memories WHERE id=? AND superseded_by IS NOT NULL",
                        (eid,),
                    ).fetchone()
                    if not old:
                        return {'ok': False, 'error': '未找到已退役记录'}
                    wconn.execute('BEGIN')
                    try:
                        wconn.execute(
                            "UPDATE episodic_memories SET superseded_by=NULL WHERE id=?",
                            (eid,),
                        )
                        db.insert_profile_revision(
                            wconn, 'episodic:#%d' % eid,
                            old_value=None, old_confidence=None,
                            new_value=old['content'], new_confidence=None,
                            op='manual_restore', source_quote='一键恢复',
                        )
                        wconn.execute('COMMIT')
                        db.bump_write_version()
                    except Exception:
                        if wconn.in_transaction:
                            wconn.execute('ROLLBACK')
                        raise
                    return {'ok': True, 'kind': 'episodic', 'id': eid}

                if kind == 'profile':
                    key = str((payload or {}).get('key') or '').strip()
                    if not key:
                        return {'ok': False, 'error': '画像名称不能为空'}
                    rev = wconn.execute(
                        "SELECT * FROM profile_revisions WHERE key=? AND op='delete' ORDER BY id DESC LIMIT 1",
                        (key,),
                    ).fetchone()
                    if not rev or not rev['old_value']:
                        return {'ok': False, 'error': '未找到可恢复的历史记录'}
                    val = str(rev['old_value'])
                    conf_v = float(rev['old_confidence'] if rev['old_confidence'] is not None else 0.7)
                    wconn.execute('BEGIN')
                    try:
                        db.upsert_profile(wconn, key, val, conf_v)
                        db.insert_profile_revision(
                            wconn, key,
                            old_value=None, old_confidence=None,
                            new_value=val, new_confidence=conf_v,
                            op='manual_restore', source_quote='一键恢复',
                        )
                        wconn.execute('COMMIT')
                    except Exception:
                        if wconn.in_transaction:
                            wconn.execute('ROLLBACK')
                        raise
                    return {'ok': True, 'kind': 'profile', 'key': key}
                return {'ok': False, 'error': '未知类型'}
            finally:
                wconn.close()

    def memory_pin(self, epi_id, pinned):
        with self._mem_write_lock:
            wconn = db.connect(self.db_path)
            try:
                ok = db.set_episodic_pinned(wconn, epi_id, bool(pinned))
                return {'ok': ok, 'id': epi_id, 'pinned': bool(pinned)}
            finally:
                wconn.close()

    def memory_revisions(self, kind='profile', key=None, epi_id=None, limit=30):
        with self.open_read_conn() as conn:
            sources = []
            rev_key = str(key or '').strip()
            if kind == 'episodic' and epi_id is not None:
                try:
                    eid = int(epi_id)
                except (TypeError, ValueError):
                    return {'ok': False, 'error': 'invalid_id', 'revisions': [], 'sources': []}
                rev_key = 'episodic:#%d' % eid
                erow = conn.execute(
                    "SELECT source_ids, ts FROM episodic_memories WHERE id=?",
                    (eid,),
                ).fetchone()
                if erow:
                    sids = str(erow['source_ids'] or '').strip()
                    if sids.startswith('outing:'):
                        sources.append({'role': 'outing', 'ts': str(erow['ts'] or '')[:16], 'content': '外出经历记录（' + sids + '）'})
                    else:
                        mids = [int(x.strip()) for x in sids.split(',') if x.strip().isdigit()][:12]
                        if mids:
                            ph = ','.join('?' for _ in mids)
                            mrows = conn.execute(
                                "SELECT id, role, ts, content FROM messages WHERE id IN (%s) ORDER BY id ASC" % ph,
                                mids,
                            ).fetchall()
                            for m in mrows:
                                sources.append({
                                    'id': m['id'],
                                    'role': m['role'],
                                    'ts': str(m['ts'] or '')[:16],
                                    'content': str(m['content'] or ''),
                                })
            revs = db.list_profile_revisions(conn, key=rev_key or None, limit=limit)
            rev_list = [{
                'id': r['id'],
                'key': r['key'],
                'old_value': r['old_value'],
                'old_confidence': r['old_confidence'],
                'new_value': r['new_value'],
                'new_confidence': r['new_confidence'],
                'op': r['op'],
                'source_quote': r['source_quote'] or '',
                'changed_at': str(r['changed_at'] or '')[:19],
            } for r in revs]
            return {'ok': True, 'revisions': rev_list, 'sources': sources}

    # ---------- Phase 4.2：本轮大脑透视镜（读取最近 15 轮脱敏快照） ----------

    def last_contexts_payload(self, limit=15):
        snap_path = os.path.join(self.data_dir, 'last_contexts.jsonl')
        cap = min(max(1, int(limit or 15)), 20)
        entries = []
        if os.path.isfile(snap_path):
            try:
                with open(snap_path, 'r', encoding='utf-8') as f:
                    for raw in f:
                        ln = raw.strip()
                        if not ln:
                            continue
                        try:
                            obj = json.loads(ln)
                            if isinstance(obj, dict):
                                entries.append(obj)
                        except Exception:
                            continue
            except Exception:
                entries = []
        recent = list(reversed(entries[-cap:]))
        return {'ok': True, 'items': recent, 'count': len(recent)}

    # ---------- Phase 4.3：多通道连通性状态中心与后台向量补齐 ----------

    def providers_status_payload(self):
        conf_snap, client_snap = self._snapshot_conf_client()
        mconf = conf_snap.get('model') or {}
        vconf = conf_snap.get('vision') or {}
        ig_st = image_gen_mod.proactive_status(self.data_dir, conf_snap)
        with self.open_read_conn() as conn:
            cov = embed_mod.embedding_coverage(conn, conf_snap)
        with self._backfill_lock:
            bf = dict(self._backfill_state)
        return {
            'ok': True,
            'channels': {
                'chat': {
                    'ok': client_snap.name != 'stub',
                    'model': str(getattr(client_snap, 'chat_model', '') or mconf.get('chat_model') or ''),
                    'label': '主对话模型',
                },
                'embed': {
                    'ok': embed_mod.is_enabled(conf_snap),
                    'model': cov.get('model') or '',
                    'embedded': cov.get('embedded', 0),
                    'total': cov.get('total', 0),
                    'backfill': bf,
                    'label': '向量 Embedding',
                },
                'vision': {
                    'ok': vision_mod.is_enabled(conf_snap),
                    'model': str(vconf.get('model') or ''),
                    'mode': vision_mod.get_mode(conf_snap),
                    'label': '视觉看图',
                },
                'image_gen': {
                    'ok': image_gen_mod.is_enabled(conf_snap),
                    'model': str(ig_st.get('model') or ''),
                    'mode': str(ig_st.get('mode') or ''),
                    'label': '生图通道',
                },
            },
        }

    def test_provider(self, channel):
        ch = str(channel or '').strip().lower()
        conf_snap, client_snap = self._snapshot_conf_client()
        t0 = time.monotonic()
        try:
            if ch == 'chat':
                if client_snap.name == 'stub':
                    return {'ok': False, 'channel': ch, 'latency_ms': 0, 'detail': '尚未配置主对话 API Key'}
                resp = client_snap._post({
                    'messages': [{'role': 'user', 'content': 'ping'}],
                    'max_tokens': 8,
                    'temperature': 0.0,
                    'thinking': {'type': 'disabled'},
                }, client_snap.chat_model, timeout=10, retry=0)
                ms = int((time.monotonic() - t0) * 1000)
                return {'ok': bool(resp is not None), 'channel': ch, 'latency_ms': ms, 'detail': '连通正常' if resp is not None else '返回为空'}
            if ch == 'embed':
                if not embed_mod.is_enabled(conf_snap):
                    return {'ok': False, 'channel': ch, 'latency_ms': 0, 'detail': '向量通道未配置或已关闭'}
                vec = embed_mod.embed_text('连通性测试文本', conf_snap)
                ms = int((time.monotonic() - t0) * 1000)
                if vec:
                    return {'ok': True, 'channel': ch, 'latency_ms': ms, 'detail': '连通正常（%d 维）' % len(vec)}
                return {'ok': False, 'channel': ch, 'latency_ms': ms, 'detail': '接口无响应或模型未开通'}
            if ch == 'vision':
                if not vision_mod.is_enabled(conf_snap):
                    return {'ok': False, 'channel': ch, 'latency_ms': 0, 'detail': '未配置火山方舟 Key'}
                vconf = conf_snap.get('vision') or {}
                test_url = str(vconf.get('base_url') or '').rstrip('/') + '/chat/completions'
                res = embed_mod._post_json(
                    test_url,
                    {'model': vconf.get('model'), 'messages': [{'role': 'user', 'content': 'hi'}], 'max_tokens': 4},
                    vconf.get('api_key'), 10.0,
                )
                ms = int((time.monotonic() - t0) * 1000)
                ok = isinstance(res, dict) and bool(res.get('choices'))
                return {'ok': ok, 'channel': ch, 'latency_ms': ms, 'detail': '连通正常' if ok else '请求失败或模型未开通'}
            if ch == 'image_gen':
                if not image_gen_mod.is_enabled(conf_snap):
                    return {'ok': False, 'channel': ch, 'latency_ms': 0, 'detail': '生图通道未开启或未填 Key'}
                ms = int((time.monotonic() - t0) * 1000)
                return {'ok': True, 'channel': ch, 'latency_ms': ms, 'detail': '配置就绪（按需生图）'}
            return {'ok': False, 'channel': ch, 'latency_ms': 0, 'detail': '未知通道'}
        except Exception as e:
            ms = int((time.monotonic() - t0) * 1000)
            return {'ok': False, 'channel': ch, 'latency_ms': ms, 'detail': str(e)[:120]}

    def start_backfill_embeddings(self, force_upgrade=False):
        conf_snap, _ = self._snapshot_conf_client()
        if not embed_mod.is_enabled(conf_snap):
            return {'ok': False, 'error': '向量通道未配置或已关闭'}
        with self._backfill_lock:
            if self._backfill_state.get('running'):
                return {'ok': True, 'already_running': True, 'state': dict(self._backfill_state)}
            self._backfill_state = {
                'running': True, 'done': 0, 'total': 0,
                'updated': 0, 'skipped': 0, 'error': '',
            }

        def _worker_bf():
            try:
                wconn = db.connect(self.db_path)
                try:
                    def _on_prog(done, total, updated, skipped):
                        with self._backfill_lock:
                            self._backfill_state.update({
                                'done': done, 'total': total,
                                'updated': updated, 'skipped': skipped,
                            })
                        self.broadcast('embed_backfill', dict(self._backfill_state))

                    res = embed_mod.backfill_embeddings(
                        wconn, conf_snap, batch_size=16,
                        force_upgrade=bool(force_upgrade),
                        on_progress=_on_prog,
                        cancel_event=self._stop_event,
                    )
                    with self._backfill_lock:
                        self._backfill_state.update({
                            'running': False,
                            'done': res.get('total', 0),
                            'total': res.get('total', 0),
                            'updated': res.get('updated', 0),
                            'skipped': res.get('skipped', 0),
                            'error': '',
                        })
                finally:
                    wconn.close()
            except Exception as exc:
                with self._backfill_lock:
                    self._backfill_state.update({'running': False, 'error': str(exc)[:160]})
            self.broadcast('embed_backfill', dict(self._backfill_state))

        threading.Thread(target=_worker_bf, daemon=True, name='embed-backfill').start()
        return {'ok': True, 'started': True, 'state': dict(self._backfill_state)}

    # ---------- 统一用户消息入口 ----------

    def _pending_proactive(self, conn, hours):
        try:
            row = conn.execute(
                "SELECT id, ts, content FROM proactive_log "
                "WHERE kind NOT LIKE 'skip:%' AND replied = 0 "
                "ORDER BY id DESC LIMIT 1").fetchone()
        except Exception:
            return None
        if not row:
            return None
        try:
            t0 = datetime.strptime(row['ts'][:19], '%Y-%m-%d %H:%M:%S')
        except Exception:
            return None
        if (datetime.now() - t0).total_seconds() > hours * 3600:
            return None
        return row

    def submit_user_message(self, text, source='chat', image_data_url=None,
                            reply_callback=None):
        text = (text or '').strip()[:4000]
        image_data_url = (image_data_url or '').strip()
        conf_snap, client_snap = self._snapshot_conf_client()
        if (not text and not image_data_url) or self.closing:
            return False, 'empty'
        if client_snap.name == 'stub':
            return False, '请先填写 DeepSeek API Key 才能开始聊天'
        image_file = None
        packed_url = None
        if image_data_url:
            if not vision_mod.is_enabled(conf_snap):
                return False, '未填写火山方舟 API Key，看图功能已禁用'
            try:
                image_file, packed_url = vision_mod.save_image(
                    self.data_dir, image_data_url, conf_snap)
            except Exception as e:
                return False, '图片处理失败：%s' % e
        display = text
        if image_file:
            display = ('[img:%s]\n%s' % (image_file, text)) if text else ('[img:%s]' % image_file)
        with self._lock:
            if self.closing:
                return False, 'closing'
            self._inflight_turns += 1
            self._fsm_state = 'THINKING'
            self._talking = False
        # 立即广播给所有窗口，让桌宠/手机/贴图秒同步进聊天主窗
        self.broadcast('user_msg', {
            'content': display,
            'image_file': image_file or '',
            'ts': datetime.now().strftime('%Y-%m-%d %H:%M'),
            'source': source,
        })
        self._broadcast_pet_state()
        self._jobs.put(('turn', text, source, image_file, packed_url, reply_callback))
        return True, ''

    def trigger_peek_now(self):
        """手动热键看屏（Alt+Shift+K）：原子占坑防并发 TOCTOU，内存截当前活动窗口。"""
        conf_snap, client_snap = self._snapshot_conf_client()
        if client_snap.name == 'stub':
            return False, '请先填写 DeepSeek API Key'
        if not vision_mod.is_enabled(conf_snap):
            return False, '未填写火山方舟 API Key，看屏功能已禁用'
        with self._lock:
            if self.closing:
                return False, 'closing'
            if self._inflight_turns > 0 or self._peeking:
                return False, '她正在回复中，稍等一下'
            self._peeking = True
        try:
            fg = presence_mod.get_foreground_info()
            img_url = presence_mod.capture_active_window_jpeg(
                max_side=1024, hwnd=(fg or {}).get('hwnd'))
            if not img_url:
                with self._lock:
                    self._peeking = False
                return False, '截取当前窗口失败（请先切到要给她看的窗口）'
            exe = str((fg or {}).get('exe') or '').lower()
            wl_hit = presence_mod.DEFAULT_WHITELIST.get(exe)
            app_label = wl_hit[0] if wl_hit else ''
            with self._lock:
                self._fsm_state = 'THINKING'
                self._talking = False
            self._broadcast_pet_state()
            self.broadcast('peek_notice', {'app': app_label, 'manual': True})
            self._jobs.put(('peek_now', img_url, app_label))
            return True, ''
        except Exception as e:
            with self._lock:
                self._peeking = False
            return False, '看屏失败：%s' % e

    def set_peek_enabled(self, on):
        with self._conf_lock:
            self.peek_on = bool(on)
            new_conf = copy.deepcopy(self.conf)
            new_conf.setdefault('peek', {})['on'] = self.peek_on
            self.conf = new_conf
            self.chat.conf = new_conf
            val = self.peek_on
        self.broadcast('meta', {'peek_on': val})
        return val

    def refresh_weather_now(self):
        """手动刷新当地实时天气并广播至前端画布（受天气模块自身 10s 内超时保护）。"""
        conf_snap, _ = self._snapshot_conf_client()
        if not weather_mod.is_enabled(conf_snap):
            return False, None, '天气功能已关闭'
        try:
            snap = self._weather.refresh(conf_snap, force=True)
            if not snap:
                return False, None, '获取当地天气失败，稍后再试'
            self.broadcast('weather', snap)
            return True, snap, ''
        except Exception as e:
            return False, None, '获取天气失败：%s' % e

    def write_today_diary(self):
        """手动触发写今日日记（幂等；使用短生命周期只读库连接收集素材，不阻塞主对话 worker）。"""
        conf_snap, client_snap = self._snapshot_conf_client()
        if self.closing:
            return False, None, '正在退出中'
        if client_snap.name == 'stub':
            return False, None, '请先填写 DeepSeek API Key'
        if not diary_mod.is_enabled(conf_snap):
            return False, None, '每日日记功能已关闭'
        today_str = datetime.now().strftime('%Y-%m-%d')
        if not self._diary_manual_lock.acquire(blocking=False):
            return False, None, '她正在写日记，请稍等几秒'
        try:
            with self.open_read_conn() as rconn:
                entry = diary_mod.generate_for_date(
                    rconn, client_snap, conf_snap,
                    self.chat.persona, self.data_dir, today_str, force=False)
            if not entry:
                return False, None, '今天日记生成失败，请稍后再试'
            self._diary_tried_dates.add(today_str)
            return True, entry, ''
        except Exception as e:
            return False, None, '生成日记失败：%s' % e
        finally:
            self._diary_manual_lock.release()

    def evolve_payload(self):
        """读取成长札记面板数据快照（纯读文件，线程安全）。"""
        conf_snap, _ = self._snapshot_conf_client()
        return evolve_mod.api_payload(self.data_dir, conf_snap, history_limit=10)

    def run_evolve_sync(self, bootstrap=False, force=True, reason='manual'):
        """手动或同步触发关系札记复盘（独立只读连接 + 非阻塞互斥锁，绝不阻塞主对话 worker）。"""
        conf_snap, client_snap = self._snapshot_conf_client()
        if self.closing:
            return False, None, '正在退出中'
        if client_snap.name == 'stub':
            return False, None, '请先填写 DeepSeek API Key'
        if not force and not evolve_mod.is_enabled(conf_snap):
            return False, None, '成长札记功能已关闭'
        if not self._evolve_lock.acquire(blocking=False):
            return False, None, '她正在整理关系札记，请稍等几秒'
        try:
            with self.open_read_conn() as rconn:
                res = evolve_mod.run_reflect(
                    rconn, client_snap, conf_snap, self.data_dir,
                    bootstrap=bool(bootstrap), force=bool(force), reason=reason,
                )
            if not isinstance(res, dict):
                return False, None, '整理关系札记失败，请稍后再试'
            res_out = dict(res)
            res_out['payload'] = self.evolve_payload()
            return bool(res_out.get('ok')), res_out, str(res_out.get('error') or '')
        except Exception as e:
            return False, None, '整理关系札记失败：%s' % e
        finally:
            self._evolve_lock.release()

    def _maybe_schedule_evolve_bg(self, delay=0.0, force_check=False):
        """后台静默检查并执行成长札记复盘（独立只读连接 + 非阻塞锁，绝不阻塞主对话 worker）。"""
        if delay > 0 and (self._stop_event.wait(delay) or self.closing):
            return
        if self.closing:
            return
        conf_snap, client_snap = self._snapshot_conf_client()
        if client_snap.name == 'stub':
            return
        if not evolve_mod.is_enabled(conf_snap):
            return
        if not self._evolve_lock.acquire(blocking=False):
            return
        try:
            with self.open_read_conn() as rconn:
                should_run, reason, is_boot = evolve_mod.should_auto_reflect(
                    rconn, self.data_dir, conf_snap)
                if should_run:
                    evolve_mod.run_reflect(
                        rconn, client_snap, conf_snap, self.data_dir,
                        bootstrap=bool(is_boot), force=False, reason=str(reason or ''),
                    )
        except Exception:
            pass
        finally:
            self._evolve_lock.release()

    def _handle_user_pre_turn(self, text):
        """在 worker 线程内执行 stfu 解封 + BCD 接话茬判定 + 独处重抽（单线程写库）。"""
        try:
            proactive_mod.reopen_after_reply(
                self.conn, self.conf, self._dec_state)
        except Exception:
            pass
        try:
            hours = float(self.conf.get('proactive', {}).get(
                'reply_window_hours', 24) or 24)
            pending = self._pending_proactive(self.conn, hours)
            if pending:
                hit = False
                grace = float(self.conf.get('proactive', {}).get(
                    'reply_grace_minutes', 30) or 0)
                try:
                    t0 = datetime.strptime(
                        pending['ts'][:19], '%Y-%m-%d %H:%M:%S')
                    age = (datetime.now() - t0).total_seconds()
                except Exception:
                    age = None
                if grace > 0 and age is not None and age <= grace * 60:
                    hit = True
                elif is_reply_to_proactive(text, pending['content']):
                    hit = True
                if hit:
                    proactive_mod.mark_replied(self.conn, pending['id'])
        except Exception:
            pass
        try:
            solitary_mod.on_user_message(self._sol_state, self.conf)
        except Exception:
            pass
        try:
            space_mod.on_user_message(self.data_dir, self.conf)
        except Exception:
            pass

    # ---------- 后台串行 Worker ----------

    def _worker(self):
        """串行工作线程主循环：外层异常兜底保活，仅在收到 exit 后于 finally 内释放 self.conn。"""
        try:
            while True:
                job = self._jobs.get()
                try:
                    keep = self._dispatch_job(job)
                    if keep is False:
                        break
                except Exception:
                    kind = job[0] if (isinstance(job, (tuple, list)) and job) else None
                    self._logger.error(
                        'worker unhandled exception on job=%r:\n%s',
                        kind,
                        traceback.format_exc(),
                    )
                    with self._lock:
                        self._talking = False
                        if self._inflight_turns == 0 and not self._peeking and self._fsm_state == 'TALKING':
                            self._fsm_state = ('SLEEP' if self.sleeping else 'IDLE')
                    time.sleep(0.5)
        finally:
            try:
                self.conn.close()
            except Exception:
                pass

    def _dispatch_job(self, job):
        kind = job[0]
        if True:
            if kind == 'turn':
                text = job[1]
                image_file = job[3] if len(job) > 3 else None
                image_data_url = job[4] if len(job) > 4 else None
                reply_callback = job[5] if len(job) > 5 else None
                self._handle_user_pre_turn(text or '图片')
                first_chunk = {'seen': False}

                def on_chunk(piece):
                    if not first_chunk['seen']:
                        first_chunk['seen'] = True
                        with self._lock:
                            self._talking = True
                            self._fsm_state = 'TALKING'
                        self._broadcast_pet_state()
                    self.broadcast('chunk', {'text': piece})

                err_caught = None
                content = ''
                flags = {}
                try:
                    content, _emo, _, flags = self.chat.turn(
                        text, on_chunk,
                        image_file=image_file, image_data_url=image_data_url)
                except Exception as e:
                    err_caught = e
                finally:
                    with self._lock:
                        self._talking = False
                        self._inflight_turns = max(0, self._inflight_turns - 1)
                        still_busy = (self._inflight_turns > 0) or self._peeking
                        if err_caught is not None:
                            self._fsm_state = 'THINKING' if still_busy else 'OFFLINE'
                        else:
                            self._fsm_state = 'THINKING' if still_busy else ('SLEEP' if self.sleeping else 'IDLE')

                if err_caught is not None:
                    self._broadcast_pet_state()
                    self.broadcast('sysline', {
                        'kind': 'err', 'text': '出错了：%s' % err_caught})
                    return True

                self._refresh_emotion_cache(broadcast=False)

                if flags.get('refuse'):
                    self.broadcast('sysline', {
                        'kind': 'refuse', 'text': '（她不想回你）'})
                elif flags.get('noreply'):
                    self.broadcast('sysline', {
                        'kind': 'noreply', 'text': '（她没再说话）'})

                self.broadcast('her_done', {
                    'content': (content or '').strip(),
                    'emotion': self._emo_tag,
                    'live2d_emotion': self._live2d_emo,
                    'state_text': self._state_text,
                    'bubble_secs': self.bubble_secs(),
                    'refuse': bool(flags.get('refuse')),
                    'noreply': bool(flags.get('noreply')),
                    'image_file': flags.get('image_file') or '',
                    'ts': datetime.now().strftime('%Y-%m-%d %H:%M'),
                })
                self._broadcast_pet_state()
                if callable(reply_callback):
                    try:
                        threading.Thread(
                            target=reply_callback, args=(content, flags), daemon=True
                        ).start()
                    except Exception:
                        pass
                for sp_prop in (flags.get('state_props') or []):
                    self._emit_prop(sp_prop)
                for nf in (flags.get('new_furnitures') or []):
                    self._handle_space_asset_triggers({'new_furniture': nf})
                try:
                    self._broadcast_space_state(space_mod.load_state(self.data_dir))
                except Exception:
                    pass

                # 满 40 轮中途蒸馏
                try:
                    note = self.chat.maybe_distill_mid()
                    if note:
                        self.broadcast('sysline', {'kind': 'note', 'text': note})
                        threading.Thread(
                            target=self._maybe_schedule_evolve_bg, args=(0.0,), daemon=True
                        ).start()
                except Exception as e:
                    self.broadcast('sysline', {
                        'kind': 'note',
                        'text': '蒸馏失败（不影响聊天，退出时会重试）：%s' % e,
                    })

            elif kind == 'solitary':
                prev = self.fsm_state
                if prev == 'IDLE':
                    self.fsm_state = 'OBSERVE'
                    self._broadcast_pet_state()
                snap = None
                try:
                    snap = solitary_mod.run(
                        self.conn, self.client, self.conf,
                        self.chat.persona, self.chat.data_dir,
                        kind=job[1] if len(job) > 1 else 'a',
                        state=self._sol_state)
                except Exception:
                    snap = None
                self._refresh_emotion_cache(broadcast=False)
                if self.fsm_state == 'OBSERVE':
                    self.fsm_state = 'SLEEP' if self.sleeping else 'IDLE'
                self._broadcast_pet_state()
                if isinstance(snap, dict):
                    if snap.get('_prop_event'):
                        self._emit_prop(snap['_prop_event'])
                    ev = snap.get('_space_event')
                    pconf = self.conf.get('proactive', {})
                    if (ev and (ev.get('can_message') or ev.get('highlight'))
                            and pconf.get('enabled', False)
                            and pconf.get('require_device_or_highlight', True)
                            and not proactive_mod.skip_backoff_active(self._dec_state)
                            and not proactive_mod.foreground_is_fullscreen()):
                        ok, _why = proactive_mod.space_cooldown_ok(
                            self.conn, self.conf, self._dec_state)
                        if ok:
                            hl = ev.get('highlight') or ''
                            act_hint = ev.get('action') or ''
                            sp_hint = ('你刚才正在：%s。顺手拿手机发消息聊聊。' % act_hint) if act_hint else ''
                            self._jobs.put(('proactive', 'gap', hl, sp_hint))

            elif kind == 'space_surf':
                try:
                    solitary_mod.run_web_surf(
                        self.conn, self.client, self.conf, self.data_dir)
                except Exception:
                    pass

            elif kind == 'space_outing_story':
                try:
                    oid = job[1] if len(job) > 1 else ''
                    st_now = space_mod.load_state(self.data_dir)
                    ao = st_now.get('active_outing')
                    if isinstance(ao, dict) and ao.get('outing_id') == oid:
                        upd_ao = solitary_mod.run_outing_story(
                            self.conn, self.client, self.conf,
                            self.chat.persona, self.data_dir, ao)
                        if isinstance(upd_ao, dict) and upd_ao.get('new_furnitures'):
                            self._handle_space_asset_triggers({'new_furnitures': upd_ao['new_furnitures']})
                            self._broadcast_space_state(space_mod.load_state(self.data_dir))
                except Exception:
                    pass

            elif kind == 'space_outing_commit':
                try:
                    ao = job[1] if len(job) > 1 else None
                    if isinstance(ao, dict):
                        solitary_mod.commit_outing_to_memory(
                            self.conn, self.conf, self.data_dir, ao)
                except Exception:
                    pass

            elif kind == 'distill_timer':
                try:
                    notes = self.chat.maybe_distill_timer()
                    for note in notes:
                        self.broadcast('sysline', {'kind': 'note', 'text': note})
                    if notes:
                        threading.Thread(
                            target=self._maybe_schedule_evolve_bg, args=(0.0,), daemon=True
                        ).start()
                except Exception as e:
                    self.broadcast('sysline', {
                        'kind': 'note',
                        'text': '定时蒸馏失败（下次重试）：%s' % e,
                    })

            elif kind == 'proactive':
                source, label = job[1], job[2]
                extra_hint = job[3] if len(job) > 3 else ''
                log_kind = ('clock:%s' % label) if source == 'clock' else 'gap'
                upcoming_cand = None
                if not extra_hint:
                    upcoming_cand = upcoming_mod.proactive_candidate(
                        self.conn, self.conf)
                    if upcoming_cand:
                        extra_hint = upcoming_cand['hint']
                # #1 主动空档搭话 10% 概率白名单窥屏（严格三重安全闸，内存即焚不落盘）
                peek_img = None
                peek_app = ''
                if (source == 'gap' and not extra_hint and self.peek_on
                        and vision_mod.is_enabled(self.conf)
                        and random.random() < self.peek_prob):
                    allowed, app_label, hwnd = self._presence.can_peek(self.conf)
                    if allowed:
                        peek_img = presence_mod.capture_active_window_jpeg(
                            max_side=768, hwnd=hwnd, allow_fullscreen=False)
                        if peek_img:
                            peek_app = app_label
                try:
                    planned_angle = ''
                    matched_thought_id = ''
                    if (source == 'gap' and not peek_img
                            and proactive_mod.is_two_step_enabled(self.conf)):
                        if proactive_mod.skip_backoff_active(self._dec_state):
                            return True
                        plan = proactive_mod.plan_proactive_topic(
                            self.conn, self.client, self.conf,
                            data_dir=self.chat.data_dir,
                            kind=source, label=label, extra_hint=extra_hint,
                        )
                        if isinstance(plan, dict) and plan.get('action') == 'skip':
                            proactive_mod.arm_skip_backoff(self._dec_state)
                            return True
                        if isinstance(plan, dict) and plan.get('action') == 'send':
                            planned_angle = plan.get('angle') or ''
                            matched_thought_id = plan.get('thought_id') or ''
                    allow_img = (
                        source == 'gap'
                        and bool(label)
                        and image_gen_mod.can_proactive_image(self.data_dir, self.conf)
                    )
                    content, urge = proactive_mod.generate(
                        self.conn, self.client, self.conf,
                        self.chat.persona, source, label,
                        data_dir=self.chat.data_dir,
                        extra_hint=extra_hint,
                        peek_image_data_url=peek_img,
                        peek_app=peek_app,
                        allow_send_image=allow_img,
                        planned_angle=planned_angle)
                    content = (content or '').strip()
                    content, send_img_prompt = image_gen_mod.split_send_image(content)
                    if not content:
                        return True
                    if proactive_mod.urge_blocked(self.conf, source, urge):
                        proactive_mod.log_fired(
                            self.conn, 'skip:%s' % log_kind, content, urge)
                        now_ts = time.time()
                        if now_ts - self._last_skip_line >= 3600:
                            self._last_skip_line = now_ts
                            self.broadcast('sysline', {
                                'kind': 'skip_line',
                                'text': '（她不想找你聊）',
                            })
                    else:
                        her_img_file = ''
                        if allow_img and send_img_prompt:
                            reserved_img = False
                            try:
                                reserved_img = image_gen_mod.reserve_proactive_image(
                                    self.data_dir, self.conf)
                                if reserved_img:
                                    her_img_file = image_gen_mod.generate_and_save(
                                        self.conf, self.data_dir, send_img_prompt) or ''
                                    if her_img_file:
                                        try:
                                            interests_mod.add_sight(
                                                self.data_dir, '拍给他的小画面',
                                                send_img_prompt[:200])
                                        except Exception:
                                            pass
                                    else:
                                        image_gen_mod.release_proactive_image(self.data_dir)
                            except Exception:
                                if reserved_img:
                                    image_gen_mod.release_proactive_image(self.data_dir)
                                her_img_file = ''
                        if upcoming_cand:
                            upcoming_mod.mark_reminded(
                                self.conn, upcoming_cand['id'])
                        proactive_mod.log_fired(
                            self.conn, log_kind, content, urge)
                        if source == 'gap':
                            proactive_mod.mark_gap_fired(
                                self._dec_state, data_dir=self.data_dir)
                        if her_img_file:
                            note_part = '（图意：她主动拍发的画面：%s）' % send_img_prompt[:120].replace('\n', ' ')
                            db_content = ('[img:%s]%s\n%s' % (her_img_file, note_part, content)).strip()
                        else:
                            db_content = content
                        db.add_message(
                            self.conn, 'assistant', db_content,
                            self.chat.session_id)
                        if matched_thought_id:
                            try:
                                space_mod.remove_pending_thought(
                                    self.data_dir, matched_thought_id, conf=self.conf)
                            except Exception:
                                pass
                        self._refresh_emotion_cache(broadcast=False)
                        self.fsm_state = 'GREET'
                        self._broadcast_pet_state()
                        self.broadcast('proactive', {
                            'content': content,
                            'ts': datetime.now().strftime('%Y-%m-%d %H:%M'),
                            'bubble_secs': self.bubble_secs(),
                            'emotion': self._emo_tag,
                            'live2d_emotion': self._live2d_emo,
                            'image_file': her_img_file,
                            'peeked': bool(peek_img),
                            'peek_app': peek_app,
                        })
                        # 8 秒后从 GREET 回到 IDLE（加锁防并发覆盖与退出后误写）
                        def _back_idle():
                            changed_back = False
                            with self._lock:
                                if not self.closing and self._fsm_state == 'GREET' and not self.busy:
                                    self._fsm_state = (
                                        'SLEEP' if self.sleeping else 'IDLE')
                                    changed_back = True
                            if changed_back:
                                self._broadcast_pet_state()
                        t = threading.Timer(8.0, _back_idle)
                        t.daemon = True
                        t.start()
                except Exception as e:
                    self.broadcast('sysline', {
                        'kind': 'note',
                        'text': '主动搭话失败（下次再试）：%s' % e,
                    })

            elif kind == 'peek_now':
                img_url = job[1]
                app_label = job[2] if len(job) > 2 else ''
                first_chunk = {'seen': False}

                def on_peek_chunk(piece):
                    if not first_chunk['seen']:
                        first_chunk['seen'] = True
                        self.talking = True
                        self.fsm_state = 'TALKING'
                        self._broadcast_pet_state()
                    self.broadcast('chunk', {'text': piece})

                try:
                    from companion import context as ctx_mod
                    msgs, _ = ctx_mod.build_messages(
                        self.conn, self.chat.persona,
                        '看看我现在的屏幕', self.conf, self.data_dir,
                        extra_lines=self._extra_context_lines())
                    app_note = ('（当前窗口：%s）' % app_label) if app_label else ''
                    msgs[0]['content'] += (
                        '\n\n# 探头看屏（仅本轮有效）\n'
                        '他刚按热键叫你看一眼他现在的电脑画面' + app_note
                        + '。直接就画面里显眼或好玩的地方用你自己的口吻自然说 1~3 句'
                        + '（别说"我看到图片里"这种机械开场）。\n'
                        + '回复末尾附带隐形备忘 [img_note]一句话概括画面要点[/img_note]。'
                    )
                    msgs.append({'role': 'user', 'content': '（他叫你看了一眼他的当前屏幕）'})
                    inner_parts = []
                    note_parts = []
                    filt = chat_mod.make_emotion_filter(
                        on_peek_chunk, inner_sink=inner_parts.append,
                        img_note_sink=note_parts.append)
                    raw = vision_mod.chat_stream(
                        self.conf, msgs, img_url, on_chunk=filt)
                    try:
                        filt.flush()
                    except Exception:
                        pass
                    spoken, inner = chat_mod.split_inner(raw)
                    spoken, note = vision_mod.split_img_note(spoken)
                    if not note and note_parts:
                        note = ''.join(note_parts).strip().replace('\n', ' ')[:220]
                    spoken = chat_mod.EMOTION_RE.sub('', spoken).strip()
                    if note:
                        db.add_message(
                            self.conn, 'user',
                            '（他给你看了当前屏幕：%s）' % note,
                            self.chat.session_id)
                    msg_id = None
                    if spoken:
                        msg_id = db.add_message(
                            self.conn, 'assistant', spoken,
                            self.chat.session_id)
                    if inner:
                        chat_mod.append_inner_log(self.data_dir, '看屏', inner)
                    try:
                        emotion_mod.update_after_turn(
                            self.client, self.data_dir, self.conf,
                            '给你看当前屏幕', spoken, inner,
                            conn=self.conn, msg_id=msg_id)
                    except Exception:
                        pass
                    with self._lock:
                        self._talking = False
                        self._peeking = False
                        self._fsm_state = ('THINKING' if self._inflight_turns > 0
                                           else ('SLEEP' if self.sleeping else 'IDLE'))
                    self._refresh_emotion_cache(broadcast=False)
                    self.broadcast('her_done', {
                        'content': spoken,
                        'emotion': self._emo_tag,
                        'live2d_emotion': self._live2d_emo,
                        'state_text': self._state_text,
                        'bubble_secs': self.bubble_secs(),
                        'refuse': False,
                        'noreply': False,
                        'peeked': True,
                        'ts': datetime.now().strftime('%Y-%m-%d %H:%M'),
                    })
                    self._broadcast_pet_state()
                except Exception as e:
                    with self._lock:
                        self._talking = False
                        self._peeking = False
                        self._fsm_state = ('THINKING' if self._inflight_turns > 0
                                           else ('SLEEP' if self.sleeping else 'IDLE'))
                    self._broadcast_pet_state()
                    self.broadcast('sysline', {
                        'kind': 'err', 'text': '看屏失败：%s' % e})

            elif kind == 'daily_arc':
                try:
                    daily_arc_mod.ensure_today(
                        self.client, self.conf, self.chat.data_dir)
                except Exception:
                    pass

            elif kind == 'diary_check':
                self._maybe_schedule_diary()

            elif kind == 'diary':
                target_date = job[1] if len(job) > 1 else ''
                if target_date and self._diary_manual_lock.acquire(blocking=False):
                    entry = None
                    try:
                        entry = diary_mod.generate_for_date(
                            self.conn, self.client, self.conf,
                            self.chat.persona, self.chat.data_dir,
                            target_date, force=False)
                    except Exception:
                        entry = None
                    finally:
                        if entry is None:
                            # 异常或模型拒答不锁定幂等标记，允许后续重试（#75）
                            self._diary_tried_dates.discard(target_date)
                        self._diary_manual_lock.release()

            elif kind == 'heartbeat_tick':
                self._run_heartbeat_checks()

            elif kind == 'exit':
                try:
                    _t = self.conf.get('distill', {}).get(
                        'exit_timeout_seconds', 25)
                    _tmo = float(_t) if _t else None
                except (TypeError, ValueError):
                    _tmo = 25.0
                try:
                    lines = self.chat.distill_pending(timeout=_tmo, retry=0)
                except Exception as e:
                    lines = ['蒸馏失败：%s' % e]
                self._shutdown_lines = lines
                self._shutdown_done.set()
                return False
        return True

    def _maybe_schedule_daily_arc(self, now=None):
        """安全检查是否投递当日生活线生成任务（带内存日期防抖避免每分钟重复投递）。"""
        try:
            if not daily_arc_mod.is_enabled(self.conf):
                return
            if self.client.name == 'stub':
                return
            now = now or datetime.now()
            if now.hour < daily_arc_mod.wake_hour(self.conf):
                return
            today = now.strftime('%Y-%m-%d')
            if self._daily_arc_tried_date == today:
                return
            if daily_arc_mod.read_today(self.data_dir, now=now) is not None:
                self._daily_arc_tried_date = today
                return
            self._daily_arc_tried_date = today
            self._jobs.put(('daily_arc',))
        except Exception:
            pass

    def _maybe_schedule_diary(self, now=None):
        """在 worker 线程内检查今日 23 点后或昨日漏写日记，幂等投递生成任务。"""
        try:
            if not diary_mod.is_enabled(self.conf):
                return
            if self.client.name == 'stub':
                return
            now = now or datetime.now()
            target = diary_mod.pick_pending_date(
                self.conn, self.data_dir, self.conf, now=now)
            if not target or target in self._diary_tried_dates:
                return
            self._diary_tried_dates.add(target)
            self._jobs.put(('diary', target))
        except Exception:
            pass

    def _broadcast_world_assets(self, reason=''):
        try:
            self.broadcast('world_assets_updated', {'reason': str(reason or '')})
        except Exception:
            pass

    def _handle_space_asset_triggers(self, ev):
        """响应外出开图（战争迷雾）与新增家具异步绘制（原子落盘后再广播 SSE）。"""
        if not isinstance(ev, dict):
            return
        try:
            if ev.get('trigger_outing'):
                place = str(ev.get('object_name') or '').strip()
                if not place:
                    st_now = space_mod.load_state(self.data_dir)
                    place = str((st_now.get('active_outing') or {}).get('place') or '').strip()
                if place:
                    world_assets_mod.ensure_scene_async(
                        self.data_dir, place, self.conf,
                        on_ready=lambda _r: self._broadcast_world_assets('scene'),
                    )
        except Exception:
            pass
        try:
            nfs = ev.get('new_furnitures')
            if not isinstance(nfs, list) or not nfs:
                nf_single = ev.get('new_furniture')
                nfs = [nf_single] if isinstance(nf_single, dict) else []
            any_placed = False
            for nf in nfs:
                if isinstance(nf, dict) and str(nf.get('name') or '').strip():
                    world_assets_mod.register_and_draw_furniture_async(
                        self.data_dir,
                        nf['name'],
                        category=nf.get('category') or 'decoration',
                        source=nf.get('source') or 'self_bought',
                        conf=self.conf,
                        on_ready=lambda _r: self._broadcast_world_assets('furniture'),
                        target_room=nf.get('target_room') or None,
                        predraw_only=bool(nf.get('predraw_only', False)),
                    )
                    if not nf.get('predraw_only'):
                        any_placed = True
            if any_placed:
                self._broadcast_world_assets('furniture_registered')
        except Exception:
            pass

    def _query_recent_food_prefs(self, limit=6, conn=None):
        """从 memory.db 轻量检索近期饮食相关记忆片段；未传 conn 时使用短生命周期只读连接，绝不跨线程复用 self.conn。"""
        kws = ('吃', '好吃', '零食', '点心', '外卖', '奶茶', '牛肉汤', '咖啡', '喝')
        where = ' OR '.join('content LIKE ?' for _ in kws)
        sql = (
            "SELECT content FROM episodic_memories "
            "WHERE superseded_by IS NULL AND (%s) "
            "ORDER BY ts DESC LIMIT ?" % where
        )
        params = tuple('%' + k + '%' for k in kws) + (max(1, int(limit)),)
        try:
            if conn is not None:
                rows = conn.execute(sql, params).fetchall()
            else:
                with self.open_read_conn() as rconn:
                    rows = rconn.execute(sql, params).fetchall()
            return [str(r['content'] or '').strip() for r in rows if r['content']]
        except Exception:
            return []

    def _run_heartbeat_checks(self):
        """在 worker 线程内跑每分钟巡检（所有 DB 访问单线程零竞态）。"""
        try:
            p = self.conf.get('proactive', {})
            now = datetime.now()
            # 0) 当日生活线（#8）：起床点后当日首次心跳安全生成，幂等防抖
            self._maybe_schedule_daily_arc(now=now)
            # 0.2) 每日日记（23 点后自动写 + 次日补写昨日，幂等防抖）
            self._maybe_schedule_diary(now=now)
            # 0.3) 每周自动滚存备份（每日首次心跳轻量检查，后台独立线程热备）
            today_key = now.strftime('%Y-%m-%d')
            if today_key != self._last_backup_check_date:
                self._last_backup_check_date = today_key
                if backup_mod.needs_backup(self.data_dir, self.conf, now=now):
                    threading.Thread(
                        target=self._run_backup_bg, args=(0.0,), daemon=True
                    ).start()
            # 0.35) 每日冷落衰减检查（单线程安全访问 self.conn）
            if today_key != self._last_neglect_check_date:
                self._last_neglect_check_date = today_key
                try:
                    last_u = solitary_mod.last_user_ts(self.conn)
                    emotion_mod.decay_impression_if_neglected(
                        self.data_dir, last_u, self.conf, now=now)
                except Exception:
                    pass
            # 0.38) 成长札记后台定时巡检（10 分钟节流，独立线程非阻塞）
            now_ts_ev = time.time()
            if now_ts_ev - self._last_evolve_check_ts >= 600.0:
                self._last_evolve_check_ts = now_ts_ev
                threading.Thread(
                    target=self._maybe_schedule_evolve_bg, args=(0.0,), daemon=True
                ).start()
            # 0.5) 前台白名单感知（#3）与极简听歌追踪（#4）：纯本地 Win32，零开销
            self._presence.tick(self.conf, now=now)
            self._media.tick(self.data_dir, self.conf, now=now)
            if self._weather.needs_refresh(self.conf, now=now):
                threading.Thread(
                    target=self._refresh_weather_bg, args=(0.0, False), daemon=True
                ).start()
            tired_now = self._presence.late_night_tired()
            tired_changed = (tired_now != self._late_night_tired)
            self._late_night_tired = tired_now
            # 0.8) 虚拟数字空间（2026-11-29）：时间衰减 + 方案 B 普通自主切换（0 Token）
            space_ev = None
            try:
                space_mod.tick_decay(self.data_dir, self.conf, now=now)
                food_prefs = self._query_recent_food_prefs(conn=self.conn)
                st_res = space_mod.step_activity(
                    self.data_dir, self.conf, now=now, food_prefs=food_prefs)
                if isinstance(st_res, dict):
                    if st_res.get('_prop_event'):
                        self._emit_prop(st_res['_prop_event'])
                    space_ev = st_res.get('_space_event')
                    if isinstance(space_ev, dict):
                        if space_ev.get('trigger_wander') and self.conf.get('solitary', {}).get('on', True):
                            last_sn = self._sol_state.get('last_snap')
                            if last_sn is None or (now - last_sn).total_seconds() >= 2700:
                                self._jobs.put(('solitary', 'wander'))
                        if space_ev.get('trigger_surf'):
                            self._jobs.put(('space_surf',))
                        if space_ev.get('trigger_outing') and space_ev.get('outing_id'):
                            self._jobs.put(('space_outing_story', space_ev['outing_id']))
                        if space_ev.get('finish_outing'):
                            self._jobs.put(('space_outing_commit', space_ev['finish_outing']))
                        self._handle_space_asset_triggers(space_ev)
                    self._broadcast_space_state(st_res)
                # 0.85) 分钟级轻量检查聊天约定队列（pending_tasks）：定时准点兑现 + 看心情择机兑现
                tk_res = space_mod.tick_pending_tasks(self.data_dir, self.conf, now=now)
                if isinstance(tk_res, dict):
                    if tk_res.get('prop'):
                        self._emit_prop(tk_res['prop'])
                    tk_ev = tk_res.get('space_event')
                    if isinstance(tk_ev, dict):
                        if tk_ev.get('trigger_outing') and tk_ev.get('outing_id'):
                            self._jobs.put(('space_outing_story', tk_ev['outing_id']))
                        if tk_ev.get('finish_outing'):
                            self._jobs.put(('space_outing_commit', tk_ev['finish_outing']))
                        if isinstance(tk_ev.get('start_game'), dict) and getattr(self, '_games', None):
                            sg = tk_ev['start_game']
                            sg_id = str(sg.get('game_id') or '').strip()
                            sg_name = str(sg.get('game_name') or sg_id or '游戏').strip()
                            if sg_id:
                                g_res = self._games.start_game(
                                    sg_id,
                                    mode=sg.get('mode') or None,
                                    config=sg.get('config') if isinstance(sg.get('config'), dict) else None,
                                )
                                if g_res.get('ok'):
                                    self._had_running_game = True
                                    self._last_game_space_refresh_ts = time.monotonic()
                                    self._games.emit_system_note(sg_id, f'我回来坐到电脑桌前啦，这就开玩《{sg_name}》！')
                                else:
                                    space_mod.leave_game_session(self.data_dir, game_name=sg_name, conf=self.conf, now=now)
                                    self._games.emit_system_note(sg_id, f'我回电脑桌前啦，不过《{sg_name}》好像已经关了，下次再一起玩吧。')
                        self._handle_space_asset_triggers(tk_ev)
                        if space_ev is None:
                            space_ev = tk_ev
                    self._broadcast_space_state(space_mod.load_state(self.data_dir))
                # 0.86) 游戏运行中每 10 分钟续期一次 playing_game 活动锁，防止长局超时解锁
                if getattr(self, '_games', None):
                    run_names = self._games.running_game_names()
                    if run_names and (time.monotonic() - self._last_game_space_refresh_ts) >= 600.0:
                        self._last_game_space_refresh_ts = time.monotonic()
                        space_mod.refresh_game_session(self.data_dir, game_name=run_names[0], conf=self.conf, now=now)
            except Exception:
                pass
            # 1) 独处快照（纯后台，不受全屏避让限制）
            if self.conf.get('solitary', {}).get('on', True):
                sk = solitary_mod.should_fire(
                    self.conn, self.conf, self._sol_state,
                    data_dir=self.chat.data_dir)
                if sk:
                    self._jobs.put(('solitary', sk))
            # 2) 定时蒸馏兜底
            d = self.conf.get('distill', {})
            try:
                interval = float(d.get('interval_minutes', 90))
            except (TypeError, ValueError):
                interval = 90.0
            if interval > 0 and (now - self._last_distill_try
                                 ).total_seconds() >= interval * 60:
                self._last_distill_try = now
                self._jobs.put(('distill_timer',))
            # 3) 主动搭话（全屏避让 + 空间因果驱动）
            if p.get('enabled', False) and not \
                    proactive_mod.foreground_is_fullscreen():
                proactive_queued = False
                label, _why = proactive_mod.clock_should_fire(
                    self.conn, self.conf, self._dec_state, now=now)
                if label is not None:
                    if label in ('morning', 'night'):
                        try:
                            space_mod.enter_sleep_anchor(
                                self.data_dir, kind=label, conf=self.conf, now=now)
                        except Exception:
                            pass
                    self._jobs.put(('proactive', 'clock', label))
                    proactive_queued = True
                elif p.get('require_device_or_highlight', True) and space_mod.is_enabled(self.conf):
                    # 空间因果驱动：1) 刚选中通信设备或发生 4 类高光事件
                    if (space_ev and (space_ev.get('can_message') or space_ev.get('highlight'))
                            and not proactive_mod.skip_backoff_active(self._dec_state, now=now)):
                        ok, _why = proactive_mod.space_cooldown_ok(
                            self.conn, self.conf, self._dec_state, now=now)
                        if ok:
                            hl = space_ev.get('highlight') or ''
                            act_hint = space_ev.get('action') or ''
                            sp_hint = ('你刚才正在：%s。顺手拿手机发消息聊聊。' % act_hint) if act_hint else ''
                            self._jobs.put(('proactive', 'gap', hl, sp_hint))
                            proactive_queued = True
                    # 2) 空档到点（20~45 分钟）且未在睡眠/小憩/洗漱时，先顺手摸出随身手机再发消息
                    if (not proactive_queued
                            and not proactive_mod.skip_backoff_active(self._dec_state, now=now)
                            and proactive_mod.gap_should_fire(
                                self.conn, self.conf, self._dec_state,
                                now=now, data_dir=self.data_dir)):
                        ok, _why = proactive_mod.space_cooldown_ok(
                            self.conn, self.conf, self._dec_state, now=now)
                        if ok and space_mod.can_reach_phone(self.data_dir, self.conf, now=now):
                            space_mod.reach_for_phone(self.data_dir, self.conf, now=now)
                            self._jobs.put((
                                'proactive', 'gap', 'phone_gap',
                                '你刚才顺手摸出手机看了一眼，想起他便随口发条消息。',
                            ))
                            proactive_queued = True
                elif proactive_mod.gap_should_fire(
                        self.conn, self.conf, self._dec_state,
                        now=now, data_dir=self.data_dir):
                    ok, _why = proactive_mod.decide(
                        self.conn, self.conf, self._dec_state)
                    if ok:
                        self._jobs.put(('proactive', 'gap', None))
                        proactive_queued = True

                if not proactive_queued:
                    # 刚退全屏游戏回桌面（2 分钟内）：受 stfu 与冷却约束的精准接话
                    ge_hint = self._presence.consume_game_exit_hint(now=now)
                    if ge_hint:
                        ok, _why = proactive_mod.decide(
                            self.conn, self.conf, self._dec_state)
                        if ok:
                            self._jobs.put(('proactive', 'gap', 'game_exit', ge_hint))
                    else:
                        # 窗外下雨/下雪/寒风突变提醒（受 6h 冷却与每日 1 次约束）
                        w_hint = self._weather.consume_alert_hint(self.conf, now=now)
                        if w_hint:
                            ok, _why = proactive_mod.decide(
                                self.conn, self.conf, self._dec_state)
                            if ok:
                                self._jobs.put(('proactive', 'gap', 'weather', w_hint))
            # 4) 睡眠态 + OFFLINE 自动恢复 + 情绪巡检（受 self._lock 保护）
            quiet = pet_mod.in_quiet(p)
            with self._lock:
                changed = (quiet != self.sleeping) or tired_changed
                self.sleeping = quiet
                if self._fsm_state == 'OFFLINE' and not self.busy:
                    self._fsm_state = ('SLEEP' if quiet else 'IDLE')
                    changed = True
                elif quiet and self._fsm_state == 'IDLE':
                    self._fsm_state = 'SLEEP'
                    changed = True
                elif not quiet and self._fsm_state == 'SLEEP':
                    self._fsm_state = 'IDLE'
                    changed = True
            old_emo = (self._emo_tag, self._state_text)
            self._refresh_emotion_cache(broadcast=False)
            if changed or (self._emo_tag, self._state_text) != old_emo:
                self._broadcast_pet_state()
        except Exception:
            pass

    def _heartbeat_loop(self):
        while not self._stop_event.wait(60.0):
            if self.closing:
                break
            self._jobs.put(('heartbeat_tick',))

    # ---------- 手机服务与生命周期 ----------

    def _backfill_embeddings_bg(self):
        """启动后 3 秒后台增量补全历史记忆向量（独立短连接，失败静默绝不卡启动）。"""
        if self._stop_event.wait(3.0) or self.closing:
            return
        conf_snap, _ = self._snapshot_conf_client()
        if not embed_mod.is_enabled(conf_snap):
            return
        bconn = None
        try:
            bconn = db.connect(self.db_path)
            embed_mod.backfill_embeddings(bconn, conf_snap, batch_size=20)
        except Exception:
            pass
        finally:
            if bconn is not None:
                try:
                    bconn.close()
                except Exception:
                    pass

    def _run_backup_bg(self, delay=8.0):
        """延迟执行每周本地自动滚存热备（SQLite 在线 backup()，绝不锁表卡启动）。"""
        if delay > 0 and (self._stop_event.wait(delay) or self.closing):
            return
        if self.closing:
            return
        conf_snap, _ = self._snapshot_conf_client()
        try:
            backup_mod.maybe_backup(self.db_path, self.data_dir, conf_snap)
        except Exception:
            pass

    def _refresh_weather_bg(self, delay=0.0, force=False):
        if delay > 0 and (self._stop_event.wait(delay) or self.closing):
            return
        if self.closing:
            return
        conf_snap, _ = self._snapshot_conf_client()
        try:
            snap = self._weather.refresh(conf_snap, force=force)
            if snap:
                self.broadcast('weather', snap)
        except Exception:
            pass

    def start_background(self):
        self._worker_thread = threading.Thread(target=self._worker, daemon=True)
        self._worker_thread.start()
        self._maybe_schedule_daily_arc()
        self._jobs.put(('diary_check',))
        threading.Thread(target=self._heartbeat_loop, daemon=True).start()
        threading.Thread(target=self._backfill_embeddings_bg, daemon=True).start()
        self._last_backup_check_date = datetime.now().strftime('%Y-%m-%d')
        threading.Thread(target=self._run_backup_bg, args=(8.0,), daemon=True).start()
        self._last_evolve_check_ts = time.time()
        threading.Thread(
            target=self._maybe_schedule_evolve_bg, args=(12.0,), daemon=True
        ).start()
        threading.Thread(
            target=self._refresh_weather_bg, args=(2.0, False), daemon=True
        ).start()
        try:
            conf_snap, _ = self._snapshot_conf_client()
            adapter = _MobileAppAdapter(self)
            ret = mobile_server.start(adapter, conf_snap, self.data_dir)
            if ret:
                self._mobile_state, self.mobile_url = ret
        except Exception:
            self._mobile_state = None
            self.mobile_url = ''
        try:
            self._douyin.start()
        except Exception:
            pass
        try:
            self._openai_bridge = local_openai_bridge.start_bridge(self)
        except Exception:
            self._openai_bridge = None

    def graceful_shutdown(self):
        """互斥防重入优雅关闭；仅由 _worker 自身退出 finally 释放 self.conn，绝不跨线程强关活跃连接。"""
        with self._shutdown_lock:
            if self._shutdown_started:
                already_started = True
            else:
                self._shutdown_started = True
                self.closing = True
                already_started = False
        if already_started:
            self._shutdown_done.wait(timeout=30.0)
            return self._shutdown_lines

        self._stop_event.set()
        self.broadcast('sysline', {'kind': 'note', 'text': '蒸馏中…'})
        with self._sse_lock:
            subs = list(self._sse_subs)
            self._sse_subs.clear()
        for sub in subs:
            sub.close()
        try:
            mobile_server.stop(self._mobile_state)
        except Exception:
            pass
        try:
            self._douyin.stop()
        except Exception:
            pass
        try:
            if getattr(self, '_openai_bridge', None) is not None:
                self._openai_bridge.stop()
        except Exception:
            pass
        try:
            if getattr(self, '_games', None):
                self._games.stop_all(generate_digest=False)
        except Exception:
            pass
        if self._worker_thread is not None and self._worker_thread.is_alive():
            self._jobs.put(('exit',))
            self._worker_thread.join(timeout=30.0)
            self._shutdown_done.wait(timeout=0.5)
        else:
            # 未启动工作线程时（如离线单测）安全释放连接
            self._shutdown_done.set()
            try:
                self.conn.close()
            except Exception:
                pass
        return self._shutdown_lines


# ---------- HTTP + SSE 服务 ----------

class _DaemonServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False


def make_handler(daemon):
    MAX_BODY = 12 * 1024 * 1024  # 支持 base64 图片上传（上限 12MB）

    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def setup(self):
            super().setup()
            try:
                self.request.settimeout(30.0)
            except Exception:
                pass

        def log_message(self, *a):
            pass

        def _authed(self, qs):
            hdr = self.headers.get('X-Kawakaze-Token') or ''
            qtok = (qs.get('token') or [''])[0]
            cand = hdr or qtok
            return bool(cand) and secrets.compare_digest(cand, daemon.token)

        def _json(self, code, obj):
            body = json.dumps(obj, ensure_ascii=False).encode('utf-8')
            self.send_response(code)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            u = urlparse(self.path)
            qs = parse_qs(u.query)
            if u.path == '/api/health':
                self._json(200, {'ok': True})
                return
            if not self._authed(qs):
                self._json(403, {'ok': False, 'error': 'forbidden'})
                return
            if u.path == '/api/init':
                self._json(200, daemon.init_payload())
                return
            if u.path == '/api/memory':
                inc_ret = ((qs.get('include_retired') or [''])[0] in ('1', 'true', 'yes'))
                self._json(200, daemon.memory_payload(include_retired=inc_ret))
                return
            if u.path == '/api/memory/revisions':
                kind = (qs.get('kind') or ['profile'])[0]
                key = (qs.get('key') or [''])[0]
                epi_id = (qs.get('id') or [None])[0]
                self._json(200, daemon.memory_revisions(kind=kind, key=key or None, epi_id=epi_id))
                return
            if u.path == '/api/debug/last_contexts':
                try:
                    lim = int((qs.get('limit') or ['15'])[0])
                except (TypeError, ValueError):
                    lim = 15
                self._json(200, daemon.last_contexts_payload(limit=lim))
                return
            if u.path == '/api/providers/status':
                self._json(200, daemon.providers_status_payload())
                return
            if u.path == '/api/games/status':
                probe = ((qs.get('probe') or ['1'])[0] not in ('0', 'false', 'no'))
                self._json(200, daemon.games_status_payload(probe=probe))
                return
            if u.path == '/api/evolve':
                try:
                    self._json(200, daemon.evolve_payload())
                except Exception as e:
                    self._json(200, {'ok': False, 'error': str(e)})
                return
            if u.path == '/api/space/state':
                try:
                    st = space_mod.load_state(daemon.data_dir)
                    ig_st = image_gen_mod.proactive_status(daemon.data_dir, daemon.conf)
                    w_cur = daemon._weather.current(daemon.conf)
                    items, summary = daemon._active_somatics_payload()
                    self._json(200, {
                        'ok': True, 'state': st,
                        'image_gen': ig_st, 'weather': w_cur,
                        'active_somatics': items, 'somatic_summary': summary,
                    })
                except Exception as e:
                    self._json(200, {'ok': False, 'error': str(e)})
                return
            if u.path == '/api/space/somatic':
                try:
                    self._json(200, daemon.space_somatic_payload())
                except Exception as e:
                    self._json(200, {'ok': False, 'error': str(e)})
                return
            if u.path == '/api/world/assets':
                try:
                    bundle = world_assets_mod.bundle_payload(daemon.data_dir)
                    # Phase 4.4：为静态房间/家具/场景 SVG 附加内容哈希，并支持 X-Asset-Hashes 增量下发
                    def _svg_hash(s):
                        return hashlib.sha1(str(s or '').encode('utf-8')).hexdigest()[:10] if s else ''
                    known = {}
                    raw_kh = self.headers.get('X-Asset-Hashes') or ''
                    if raw_kh:
                        try:
                            parsed_kh = json.loads(raw_kh)
                            if isinstance(parsed_kh, dict):
                                known = parsed_kh
                        except Exception:
                            known = {}
                    hashes = {}
                    if bundle.get('room_svg'):
                        h = _svg_hash(bundle['room_svg'])
                        hashes['room_svg'] = h
                        if known.get('room_svg') == h:
                            bundle['room_svg'] = None
                    if bundle.get('panorama_svg'):
                        h = _svg_hash(bundle['panorama_svg'])
                        hashes['panorama_svg'] = h
                        if known.get('panorama_svg') == h:
                            bundle['panorama_svg'] = None
                    for map_key in ('room_svgs', 'furniture_svgs', 'scene_svgs'):
                        src_map = bundle.get(map_key)
                        if isinstance(src_map, dict):
                            h_map = {}
                            diff_map = {}
                            k_map = known.get(map_key) if isinstance(known.get(map_key), dict) else {}
                            for ak, av in src_map.items():
                                hv = _svg_hash(av)
                                h_map[ak] = hv
                                if k_map.get(ak) != hv:
                                    diff_map[ak] = av
                            hashes[map_key] = h_map
                            if known:
                                bundle[map_key] = diff_map
                    bundle['asset_hashes'] = hashes
                    bundle['incremental'] = bool(known)
                    bundle['state'] = space_mod.load_state(daemon.data_dir)
                    items, summary = daemon._active_somatics_payload()
                    bundle['active_somatics'] = items
                    bundle['somatic_summary'] = summary
                    bundle['weather'] = daemon._weather.current(daemon.conf)
                    bundle['emotion'] = daemon._live2d_emo
                    bundle['emotion_label'] = daemon._emo_tag
                    self._json(200, bundle)
                except Exception as e:
                    self._json(200, {'ok': False, 'error': str(e)})
                return
            if u.path == '/api/events':
                # SSE 长连接豁免普通请求超时，并显式标记 HTTP/1.1 退出时关闭连接
                try:
                    self.request.settimeout(None)
                except Exception:
                    pass
                self.close_connection = True
                self.send_response(200)
                self.send_header('Content-Type', 'text/event-stream; charset=utf-8')
                self.send_header('Cache-Control', 'no-cache')
                self.send_header('Connection', 'close')
                self.end_headers()
                sub = daemon.subscribe_sse()
                try:
                    hello = json.dumps(daemon.init_payload(), ensure_ascii=False)
                    self.wfile.write(('event: hello\ndata: %s\n\n' % hello).encode('utf-8'))
                    self.wfile.flush()
                    while not daemon.closing and not sub.closed.is_set():
                        try:
                            chunk = sub.q.get(timeout=15.0)
                            if chunk is None:
                                break
                            self.wfile.write(chunk.encode('utf-8'))
                            self.wfile.flush()
                        except queue.Empty:
                            if sub.closed.is_set() or daemon.closing:
                                break
                            self.wfile.write(b': keepalive\n\n')
                            self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                    pass
                finally:
                    sub.close()
                    daemon.unsubscribe_sse(sub)
                return
            self._json(404, {'ok': False, 'error': 'not_found'})

        def do_POST(self):
            u = urlparse(self.path)
            qs = parse_qs(u.query)
            if not self._authed(qs):
                self._json(403, {'ok': False, 'error': 'forbidden'})
                return
            data = {}
            try:
                n = int(self.headers.get('Content-Length') or 0)
                if n > MAX_BODY or n < 0:
                    self._json(400, {'ok': False, 'error': 'bad_length'})
                    return
                if n > 0:
                    data = json.loads(self.rfile.read(n).decode('utf-8'))
            except Exception:
                self._json(400, {'ok': False, 'error': 'bad_json'})
                return
            if not isinstance(data, dict):
                self._json(400, {'ok': False, 'error': 'json_object_required'})
                return

            if u.path == '/api/send':
                text = str(data.get('text') or '').strip()
                image = str(data.get('image') or '').strip()
                source = str(data.get('source') or 'chat')[:16]
                if not text and not image:
                    self._json(400, {'ok': False, 'error': 'empty'})
                    return
                ok, err = daemon.submit_user_message(
                    text, source=source, image_data_url=image or None)
                if not ok:
                    self._json(200, {'ok': False, 'error': err or 'failed'})
                    return
                self._json(200, {'ok': True})
                return

            if u.path == '/api/memory/update':
                self._json(200, daemon.memory_update(data.get('kind'), data))
                return

            if u.path == '/api/memory/delete':
                self._json(200, daemon.memory_delete(data.get('kind'), data))
                return

            if u.path == '/api/memory/restore':
                self._json(200, daemon.memory_restore(data.get('kind'), data))
                return

            if u.path == '/api/memory/pin':
                self._json(200, daemon.memory_pin(data.get('id'), data.get('pinned')))
                return

            if u.path == '/api/memory/backfill_embeddings':
                self._json(200, daemon.start_backfill_embeddings(force_upgrade=bool(data.get('force_upgrade'))))
                return

            if u.path == '/api/providers/test':
                self._json(200, daemon.test_provider(data.get('channel')))
                return

            if u.path == '/api/games/start':
                cfg = dict(data.get('config')) if isinstance(data.get('config'), dict) else {}
                for k in ('url', 'auto_interval_sec', 'poll_interval_sec', 'node_bin', 'extra_args'):
                    if k in data and data[k] is not None and k not in cfg:
                        cfg[k] = data[k]
                self._json(200, daemon.games_start(
                    game=data.get('game', ''),
                    mode=data.get('mode'),
                    config=cfg or None,
                    space_policy=data.get('space_policy', 'auto'),
                ))
                return

            if u.path == '/api/games/stop':
                self._json(200, daemon.games_stop(game=data.get('game', '')))
                return

            if u.path == '/api/games/config':
                patch = dict(data.get('config')) if isinstance(data.get('config'), dict) else {}
                for k, v in data.items():
                    if k not in ('game', 'config') and v is not None and k not in patch:
                        patch[k] = v
                self._json(200, daemon.games_config(
                    game=data.get('game', ''),
                    patch=patch,
                ))
                return

            if u.path == '/api/games/chat':
                self._json(200, daemon.games_chat(
                    game=data.get('game', ''),
                    text=data.get('text', ''),
                ))
                return

            if u.path == '/api/set_key':
                ok, err = daemon.set_api_keys(
                    key=data.get('api_key') or '',
                    vision_key=data.get('vision_key'),
                    clear_vision=bool(data.get('clear_vision')),
                )
                self._json(200, {
                    'ok': ok,
                    'error': err,
                    'mode': daemon.mode_label(),
                    'has_key': daemon.client.name != 'stub',
                    'vision_on': vision_mod.is_enabled(daemon.conf),
                    'vision_mode': vision_mod.get_mode(daemon.conf),
                })
                return

            if u.path == '/api/peek_now':
                ok, err = daemon.trigger_peek_now()
                self._json(200, {'ok': ok, 'error': err})
                return

            if u.path == '/api/set_peek':
                on = daemon.set_peek_enabled(bool(data.get('on', True)))
                self._json(200, {'ok': True, 'peek_on': on})
                return

            if u.path == '/api/diary/write':
                ok, entry, err = daemon.write_today_diary()
                self._json(200, {'ok': ok, 'entry': entry, 'error': err})
                return

            if u.path == '/api/evolve/run':
                bootstrap = bool(data.get('bootstrap', False))
                force = bool(data.get('force', True))
                ok, res, err = daemon.run_evolve_sync(
                    bootstrap=bootstrap, force=force, reason='manual')
                payload = (
                    res.get('payload')
                    if isinstance(res, dict) and isinstance(res.get('payload'), dict)
                    else daemon.evolve_payload()
                )
                self._json(200, {
                    'ok': ok,
                    'result': res,
                    'payload': payload,
                    'error': err,
                })
                return

            if u.path == '/api/evolve/drop':
                section = str(data.get('section') or '').strip()
                item_id = str(data.get('id') or '').strip()
                if not section or not item_id:
                    self._json(400, {'ok': False, 'error': 'missing_section_or_id'})
                    return
                try:
                    with daemon._evolve_lock:
                        res = evolve_mod.drop_item(
                            daemon.data_dir, section, item_id, reason='manual_drop')
                        payload = daemon.evolve_payload()
                    self._json(200, {
                        'ok': bool(res.get('ok', False)) if isinstance(res, dict) else False,
                        'changed': bool(res.get('changed', False)) if isinstance(res, dict) else False,
                        'payload': payload,
                        'error': str((res or {}).get('error') or ''),
                    })
                except Exception as e:
                    self._json(200, {
                        'ok': False,
                        'changed': False,
                        'payload': daemon.evolve_payload(),
                        'error': str(e),
                    })
                return

            if u.path == '/api/evolve/rollback':
                try:
                    with daemon._evolve_lock:
                        res = evolve_mod.rollback_last(daemon.data_dir)
                        payload = daemon.evolve_payload()
                    self._json(200, {
                        'ok': bool(res.get('ok', False)) if isinstance(res, dict) else False,
                        'restored_from': str((res or {}).get('restored_from') or ''),
                        'payload': payload,
                        'error': str((res or {}).get('error') or ''),
                    })
                except Exception as e:
                    self._json(200, {
                        'ok': False,
                        'restored_from': '',
                        'payload': daemon.evolve_payload(),
                        'error': str(e),
                    })
                return

            if u.path == '/api/weather/refresh':
                ok, snap, err = daemon.refresh_weather_now()
                self._json(200, {'ok': ok, 'weather': snap, 'error': err})
                return

            if u.path == '/api/space/step_now':
                if not (bool((daemon.conf.get('ui') or {}).get('dev_tools', False))
                        and not getattr(sys, 'frozen', False)):
                    self._json(403, {'ok': False, 'error': 'dev_tools disabled'})
                    return
                try:
                    food_prefs = daemon._query_recent_food_prefs()
                    res = space_mod.step_activity(
                        daemon.data_dir, daemon.conf, force=True, food_prefs=food_prefs)
                    prop = (res or {}).get('_prop_event') if isinstance(res, dict) else None
                    if prop:
                        daemon._emit_prop(prop)
                    if isinstance(res, dict):
                        if isinstance(res.get('_space_event'), dict):
                            daemon._handle_space_asset_triggers(res['_space_event'])
                        daemon._broadcast_space_state(res)
                    self._json(200, {'ok': True, 'prop': prop})
                except Exception as e:
                    self._json(200, {'ok': False, 'error': str(e)})
                return

            if u.path == '/api/space/touch':
                try:
                    src = str(data.get('source') or 'room').strip().lower()
                    if src not in ('chibi', 'room'):
                        self._json(400, {'ok': False, 'error': 'invalid source'})
                        return
                    act = str(data.get('action') or 'pat').strip().lower()
                    if act not in ('pat', 'poke'):
                        act = 'pat'
                    self._json(200, daemon.space_touch_payload(source=src, action=act))
                except Exception as e:
                    self._json(200, {'ok': False, 'error': str(e)})
                return

            if u.path == '/api/world/layout':
                try:
                    layout = world_assets_mod.update_layout(daemon.data_dir, data)
                    daemon.broadcast('world_layout', {'layout': layout})
                    self._json(200, {'ok': True, 'layout': layout})
                except Exception as e:
                    self._json(200, {'ok': False, 'error': str(e)})
                return

            if u.path == '/api/world/regenerate_asset':
                try:
                    kind = str(data.get('kind') or '').strip()
                    aid = str(data.get('id') or '').strip()
                    res = world_assets_mod.regenerate_asset_async(
                        daemon.data_dir, kind, aid, conf=daemon.conf,
                        on_ready=lambda _r: daemon._broadcast_world_assets('regenerate'),
                    )
                    self._json(200, res)
                except Exception as e:
                    self._json(200, {'ok': False, 'error': str(e)})
                return

            if u.path == '/api/space/test_svg':
                if not (bool((daemon.conf.get('ui') or {}).get('dev_tools', False))
                        and not getattr(sys, 'frozen', False)):
                    self._json(403, {'ok': False, 'error': 'dev_tools disabled'})
                    return
                raw_prompt = data.get('prompt')
                if raw_prompt is not None and len(str(raw_prompt)) > 4000:
                    self._json(400, {'ok': False, 'error': 'prompt too long (max 4000 chars)'})
                    return
                try:
                    prompt = str(raw_prompt or '当前房间的手账简笔画').strip()
                    fname = image_gen_mod.generate_svg_scene(
                        daemon.client, daemon.conf, daemon.data_dir, prompt)
                    self._json(200, {'ok': bool(fname), 'filename': fname or ''})
                except Exception as e:
                    self._json(200, {'ok': False, 'error': str(e)})
                return

            if u.path == '/api/shutdown':
                lines = daemon.graceful_shutdown()
                self._json(200, {'ok': True, 'lines': lines})
                # 响应写完后异步停 HTTP 服务
                def _stop():
                    time.sleep(0.08)
                    try:
                        if daemon.httpd:
                            daemon.httpd.shutdown()
                    except Exception:
                        pass
                threading.Thread(target=_stop, daemon=True).start()
                return

            self._json(404, {'ok': False, 'error': 'not_found'})

    return Handler


# ---------- 父进程存活看门狗（私有 64 位 WinDLL，防宿主崩掉留孤儿进程与权限误自杀） ----------

_WATCHDOG_K32_LOCK = threading.Lock()
_WATCHDOG_K32 = None
_ERROR_ACCESS_DENIED = 5
_WAIT_OBJECT_0 = 0
_WAIT_FAILED = 0xFFFFFFFF


def _get_watchdog_k32():
    global _WATCHDOG_K32
    if _WATCHDOG_K32 is not None:
        return _WATCHDOG_K32
    with _WATCHDOG_K32_LOCK:
        if _WATCHDOG_K32 is not None:
            return _WATCHDOG_K32
        k32 = ctypes.WinDLL('kernel32', use_last_error=True)
        k32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
        k32.OpenProcess.restype = wt.HANDLE
        k32.WaitForSingleObject.argtypes = [wt.HANDLE, wt.DWORD]
        k32.WaitForSingleObject.restype = wt.DWORD
        k32.CloseHandle.argtypes = [wt.HANDLE]
        k32.CloseHandle.restype = wt.BOOL
        _WATCHDOG_K32 = k32
        return _WATCHDOG_K32


def _get_crash_logger(data_dir):
    """创建或复用 data/daemon_crash.log 轮转日志（2MB × 3 份，严禁记录 token/API Key）。"""
    log_path = os.path.join(os.path.abspath(data_dir), 'daemon_crash.log')
    tag = hashlib.md5(os.path.normcase(os.path.abspath(log_path)).encode('utf-8')).hexdigest()[:8]
    return io_util.get_rotating_logger(
        f'kawakaze.daemon_crash.{tag}',
        log_path,
        max_bytes=2 * 1024 * 1024,
        backup_count=3,
    )


def _enable_crash_faulthandler(data_dir, crash_log):
    """开启 faulthandler 指向 data/daemon_crash.log 独立句柄，捕捉致命崩溃堆栈。"""
    log_path = os.path.join(os.path.abspath(data_dir), 'daemon_crash.log')
    try:
        os.makedirs(os.path.dirname(log_path), exist_ok=True)
        fh = open(log_path, 'a', encoding='utf-8', errors='replace')
        faulthandler.enable(file=fh, all_threads=True)
        return fh
    except Exception as e:
        try:
            crash_log.warning('pid=%d faulthandler enable failed: %s', os.getpid(), e)
        except Exception:
            pass
        return None


def _install_crash_hooks(crash_log, parent_pid=0):
    """安装 sys.excepthook 与 threading.excepthook，记录未捕获异常完整 traceback。"""
    orig_sys_hook = sys.excepthook

    def _sys_hook(exc_type, exc_value, exc_tb):
        try:
            tb_text = ''.join(traceback.format_exception(exc_type, exc_value, exc_tb))
            crash_log.error(
                '[python:sys.excepthook] pid=%d parent_pid=%s unhandled exception:\n%s',
                os.getpid(), parent_pid, tb_text.rstrip(),
            )
        except Exception:
            pass
        try:
            orig_sys_hook(exc_type, exc_value, exc_tb)
        except Exception:
            pass

    sys.excepthook = _sys_hook

    if hasattr(threading, 'excepthook'):
        orig_th_hook = threading.excepthook

        def _th_hook(args):
            try:
                th_name = getattr(args.thread, 'name', '<unknown>')
                tb_text = ''.join(traceback.format_exception(
                    args.exc_type, args.exc_value, args.exc_traceback))
                crash_log.error(
                    '[python:threading.excepthook] pid=%d parent_pid=%s thread=%s unhandled exception:\n%s',
                    os.getpid(), parent_pid, th_name, tb_text.rstrip(),
                )
            except Exception:
                pass
            try:
                orig_th_hook(args)
            except Exception:
                pass

        threading.excepthook = _th_hook


def _run_http_server_loop(httpd, daemon, crash_log, parent_pid=0,
                          sleep_fn=time.sleep, monotonic_fn=time.monotonic,
                          max_errors=5, window_sec=10.0):
    """HTTP 主循环容错 + 连续异常熔断（10s 内连续 5 次 OSError 立即返回非零退出码交由宿主重启）。"""
    err_times = []
    while True:
        try:
            httpd.serve_forever()
            try:
                crash_log.info(
                    '[python:serve_forever] pid=%d parent_pid=%s serve_forever returned normally (closing=%s)',
                    os.getpid(), parent_pid, bool(getattr(daemon, 'closing', False)),
                )
            except Exception:
                pass
            return 0
        except OSError as e:
            now_m = monotonic_fn()
            closing = bool(getattr(daemon, 'closing', False))
            tb_text = traceback.format_exc().rstrip()
            try:
                crash_log.error(
                    '[python:serve_forever] pid=%d parent_pid=%s OSError (closing=%s, errno=%s, winerror=%s):\n%s',
                    os.getpid(), parent_pid, closing,
                    getattr(e, 'errno', None), getattr(e, 'winerror', None), tb_text,
                )
            except Exception:
                pass
            if closing:
                return 0
            err_times = [t for t in err_times if (now_m - t) <= window_sec]
            err_times.append(now_m)
            if len(err_times) >= max_errors:
                try:
                    crash_log.error(
                        '[python:serve_forever] pid=%d parent_pid=%s circuit breaker tripped: '
                        '%d OSErrors within %.1fs; exiting with code=1 for host auto-restart',
                        os.getpid(), parent_pid, len(err_times), window_sec,
                    )
                except Exception:
                    pass
                return 1
            try:
                sleep_fn(0.5)
            except Exception:
                pass
        except Exception as e:
            closing = bool(getattr(daemon, 'closing', False))
            tb_text = traceback.format_exc().rstrip()
            try:
                crash_log.error(
                    '[python:serve_forever] pid=%d parent_pid=%s unexpected exception (closing=%s): %s\n%s',
                    os.getpid(), parent_pid, closing, e, tb_text,
                )
            except Exception:
                pass
            return 0 if closing else 1


def _watch_parent_nt(daemon, parent_pid, k32=None, get_last_error=None, exit_fn=None, crash_log=None):
    """Windows 父进程监控：ERROR_ACCESS_DENIED (5) 视父进程仍存活绝不误自杀。"""
    SYNCHRONIZE = 0x00100000
    k32 = k32 or _get_watchdog_k32()
    get_err = get_last_error or ctypes.get_last_error
    do_exit = exit_fn or os._exit
    clog = crash_log or getattr(daemon, '_crash_logger', None) or getattr(daemon, '_logger', None)
    h = k32.OpenProcess(SYNCHRONIZE, False, int(parent_pid))
    if not h:
        err = int(get_err() or 0)
        if err == _ERROR_ACCESS_DENIED:
            # 父进程仍存活但权限受限（例如提权宿主），绝不误判死亡自杀
            try:
                if clog:
                    clog.warning(
                        '[python:watchdog] pid=%d parent_pid=%s OpenProcess got ERROR_ACCESS_DENIED(5); assuming parent alive',
                        os.getpid(), parent_pid,
                    )
            except Exception:
                pass
            return 'access_denied_alive'
        try:
            if clog:
                clog.warning(
                    '[python:watchdog] pid=%d parent_pid=%s OpenProcess failed (last_error=%d); reason=parent_gone -> graceful_shutdown & exit(0)',
                    os.getpid(), parent_pid, err,
                )
        except Exception:
            pass
        daemon.graceful_shutdown()
        do_exit(0)
        return 'parent_gone'
    try:
        while not daemon.closing:
            res = int(k32.WaitForSingleObject(h, 2000))
            if res == _WAIT_OBJECT_0:   # 父进程已退出
                try:
                    if clog:
                        clog.warning(
                            '[python:watchdog] pid=%d parent_pid=%s WaitForSingleObject returned WAIT_OBJECT_0; reason=parent_exited -> graceful_shutdown & exit(0)',
                            os.getpid(), parent_pid,
                        )
                except Exception:
                    pass
                daemon.graceful_shutdown()
                do_exit(0)
                return 'parent_exited'
            if res == _WAIT_FAILED:
                err = int(get_err() or 0)
                try:
                    if clog:
                        clog.warning(
                            '[python:watchdog] pid=%d parent_pid=%s WaitForSingleObject returned WAIT_FAILED (last_error=%d)',
                            os.getpid(), parent_pid, err,
                        )
                except Exception:
                    pass
                time.sleep(2.0)
    finally:
        k32.CloseHandle(h)
    return 'stopped'


def _start_parent_watchdog(daemon, parent_pid, crash_log=None):
    if not parent_pid or parent_pid <= 0:
        return
    clog = crash_log or getattr(daemon, '_crash_logger', None) or getattr(daemon, '_logger', None)

    def _watch():
        if os.name == 'nt':
            _watch_parent_nt(daemon, parent_pid, crash_log=clog)
        else:
            while not daemon.closing:
                time.sleep(2.0)
                try:
                    os.kill(int(parent_pid), 0)
                except OSError as e:
                    try:
                        if clog:
                            clog.warning(
                                '[python:watchdog] pid=%d parent_pid=%s os.kill(0) failed (%s); reason=parent_exited -> graceful_shutdown & exit(0)',
                                os.getpid(), parent_pid, e,
                            )
                    except Exception:
                        pass
                    daemon.graceful_shutdown()
                    os._exit(0)

    threading.Thread(target=_watch, daemon=True).start()


def main():
    ap = argparse.ArgumentParser(description='Kawakaze headless core daemon')
    ap.add_argument('--port', type=int, default=0,
                    help='Local HTTP port (0 = auto free port)')
    ap.add_argument('--token', type=str, default='',
                    help='Auth token (empty = auto generate)')
    ap.add_argument('--parent-pid', type=int, default=0,
                    help='Host Electron PID to watch for exit')
    ap.add_argument('--base-dir', type=str, default=_BASE,
                    help='Kawakaze project root')
    args = ap.parse_args()

    token = args.token or os.environ.get('KAWAKAZE_TOKEN') or secrets.token_hex(16)
    daemon = CoreDaemon(base_dir=args.base_dir, token=token)
    crash_log = _get_crash_logger(daemon.data_dir)
    daemon._crash_logger = crash_log
    fault_fh = _enable_crash_faulthandler(daemon.data_dir, crash_log)
    _install_crash_hooks(crash_log, parent_pid=args.parent_pid)
    daemon.start_background()

    httpd = _DaemonServer(('127.0.0.1', args.port), make_handler(daemon))
    daemon.httpd = httpd
    port = httpd.server_address[1]

    if args.parent_pid:
        _start_parent_watchdog(daemon, args.parent_pid, crash_log=crash_log)

    def _on_sig(sig, _frame):
        try:
            sig_name = signal.Signals(sig).name
        except Exception:
            sig_name = str(sig)
        try:
            crash_log.warning(
                '[python:signal] pid=%d parent_pid=%s received signal %s (%s) -> graceful_shutdown & httpd.shutdown',
                os.getpid(), args.parent_pid, sig_name, sig,
            )
        except Exception:
            pass
        threading.Thread(target=lambda: (
            daemon.graceful_shutdown(),
            httpd.shutdown(),
        ), daemon=True).start()

    try:
        signal.signal(signal.SIGINT, _on_sig)
        signal.signal(signal.SIGTERM, _on_sig)
    except Exception:
        pass

    # 握手行：Electron 读取这一行立即得知端口与令牌
    sys.stdout.write('READY %d %s\n' % (port, token))
    sys.stdout.flush()

    exit_code = 0
    try:
        exit_code = _run_http_server_loop(
            httpd, daemon, crash_log, parent_pid=args.parent_pid,
            max_errors=5, window_sec=10.0,
        )
    finally:
        try:
            httpd.server_close()
        except Exception:
            pass
        if fault_fh is not None:
            try:
                faulthandler.disable()
            except Exception:
                pass
            try:
                fault_fh.close()
            except Exception:
                pass
    if exit_code:
        sys.exit(exit_code)


if __name__ == '__main__':
    main()
