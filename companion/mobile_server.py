# -*- coding: utf-8 -*-
"""手机服务（2026-11-20 路线①，最小验证版：同 Wi-Fi 局域网直连）。

架构（用户拍板"数据全存电脑，手机只是屏幕"）：
- HTTP 服务跑在电脑端江风进程内（独立线程，http.server 标准库，
  零第三方依赖，打包体积不变），与托盘/桌宠并列。
- 手机浏览器直接访问 http://<电脑IP>:<port>/?key=xxx → 聊天页面
  （PWA 风格，可"添加到主屏幕"当 App 用）。
- 手机消息 → root.after(0) marshal 到 tkinter 主线程 → App._send_external
  （桌宠输入同款入口：记忆/蒸馏/情绪/解封/接话茬管道一个不少）。
- 她的回复照常落 messages 表 → 手机页面 2 秒轮询拉新消息。
  数据零落手机：手机只缓存当前页面上屏的气泡。

认证：URL key（data\\mobile_key.txt 首次自动生成，24 位随机）。
局域网内明文 HTTP——key 防的是同网段其他设备乱连，不防嗅探
（穿透/Tailscale 是二期，届时再上 TLS）。

已知边界（一期不处理）：
- 电脑关机/江风没开 = 手机端无响应（她的"活着"全在电脑进程）
- 通知推送：PWA 加到主屏幕后无系统级推送（安卓限制），只页面内提示
- 模型请求全部从电脑端发出，token 消耗与电脑版同一账号
"""
import contextlib
import json
import os
import queue
import re
import secrets
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

import sqlite3

from . import db as db_mod, emotion, io_util

PORT_DEFAULT = 8787
_KEY_NAME = 'mobile_key.txt'
_KEY_RE = re.compile(r'^[A-Za-z0-9_-]{8,128}$')
_AUTH_MAX_FAILS = 5
_AUTH_LOCK_SECS = 60.0


def _key_path(data_dir):
    return os.path.join(data_dir, _KEY_NAME)


def load_key(data_dir):
    """读/首次生成 24 位随机 key；非法字符或损坏自动重置并原子落盘。返回 None = 服务未启用。"""
    p = _key_path(data_dir)
    try:
        with open(p, encoding='utf-8') as f:
            k = f.read().strip()
        if k and _KEY_RE.fullmatch(k):
            return k
    except OSError:
        pass
    k = secrets.token_hex(12)
    try:
        io_util.atomic_write_text(p, k, encoding='utf-8')
    except OSError:
        return None
    return k


def lan_ip():
    """本机局域网 IP（拿不到返回 '127.0.0.1'；with 上下文确保异常不泄漏 UDP Socket）。"""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.settimeout(0.5)
            s.connect(('8.8.8.8', 80))          # 不真发包，只为路由表选网卡
            return s.getsockname()[0]
    except OSError:
        return '127.0.0.1'


# ---------- 页面（冷萌气质：深灰底/省字/无装饰） ----------

_PAGE = '''<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,
      maximum-scale=1,user-scalable=no">
<meta name="theme-color" content="#23252a">
<title>江风</title>
<style>
* { margin:0; padding:0; box-sizing:border-box; -webkit-tap-highlight-color:transparent; }
html,body { height:100%; }
body { font-family:-apple-system,"PingFang SC","Microsoft YaHei",sans-serif;
       background:#1b1d21; display:flex; flex-direction:column; }
header { padding:10px 16px; background:#23252a; color:#9aa0a8; font-size:12px;
         border-bottom:1px solid #2e3138; display:flex; justify-content:space-between; }
header .dot { color:#7ec9c1; }
#chat { flex:1; overflow-y:auto; padding:14px 12px 8px; }
.b { max-width:78%; padding:8px 12px; margin:6px 0; font-size:15px;
     line-height:1.55; word-break:break-word; white-space:pre-wrap; }
.u { margin-left:auto; background:#3a4b5c; color:#e8ecf1; border-radius:14px
     14px 4px 14px; }
.a { margin-right:auto; background:#2a2d33; color:#cdd2d8; border-radius:14px
     14px 14px 4px; }
#bar { display:flex; padding:8px; background:#23252a; border-top:1px solid #2e3138; }
#inp { flex:1; background:#1b1d21; color:#e8ecf1; border:1px solid #2e3138;
      border-radius:10px; padding:10px 12px; font-size:16px; outline:none; }
#btn { margin-left:8px; background:#3a4b5c; color:#e8ecf1; border:none;
      border-radius:10px; padding:0 18px; font-size:15px; }
#btn:disabled { opacity:.45; }
.ts { font-size:11px; color:#6b7076; margin:2px 8px; }
.ts.u { text-align:right; }
</style>
</head>
<body>
<header><span>江风 · <span id="emo">…</span></span><span id="st"></span></header>
<div id="chat"></div>
<div id="bar">
  <input id="inp" placeholder="…" autocomplete="off">
  <button id="btn">发</button>
</div>
<script>
var KEY = %KEY_JSON%;
var chat = document.getElementById('chat');
var inp = document.getElementById('inp');
var btn = document.getElementById('btn');
var emo = document.getElementById('emo');
var st = document.getElementById('st');
var lastId = 0, sending = false, polling = false;

function add(m, ts){
  var b=document.createElement('div');
  b.className='b '+m.role;
  b.textContent=m.content;
  chat.appendChild(b);
  var t=document.createElement('div');
  t.className='ts '+m.role;
  t.textContent=(m.role=='u'?'你':'江风')+' · '+ts;
  chat.appendChild(t);
  if(m.id>lastId) lastId=m.id;
  chat.scrollTop=chat.scrollHeight;
}
function poll(){
  if(polling) return;
  polling=true;
  var x=new XMLHttpRequest();
  x.open('GET','/api/poll?after='+lastId);
  x.setRequestHeader('X-Mobile-Key', KEY);
  x.onload=function(){
    polling=false;
    try{ var r=JSON.parse(x.responseText); }catch(e){ return; }
    if(!r.ok) return;
    for(var i=0;i<r.messages.length;i++) add(r.messages[i], r.messages[i].ts);
    if(r.busy){ st.textContent='她在想…'; }
    else if(sending){ st.textContent=''; sending=false; }
    else { st.textContent=''; }
    if(r.emotion) emo.textContent=r.emotion;
    btn.disabled = r.busy;
  };
  x.onerror=function(){ polling=false; };
  x.send();
}
btn.onclick=send;
inp.addEventListener('keydown',function(e){
  if(e.isComposing||e.keyCode===229) return;
  if(e.key=='Enter') send(); });
function send(){
  if(sending) return;
  var t=inp.value.trim(); if(!t) return;
  sending=true;
  btn.disabled=true;
  st.textContent='发送中…';
  fetch('/api/send',{
    method:'POST',
    headers:{'Content-Type':'application/json','X-Mobile-Key':KEY},
    body:JSON.stringify({text:t})
  }).then(function(resp){
    if(!resp.ok) throw new Error('HTTP '+resp.status);
    return resp.json().catch(function(){ return {ok:true}; });
  }).then(function(r){
    if(r && r.ok===false) throw new Error(r.error||'发送失败');
    inp.value='';
    poll();
  }).catch(function(err){
    sending=false;
    btn.disabled=false;
    st.textContent='发送失败：'+(err&&err.message?err.message:'网络异常');
  });
}
(function init(){
  var x=new XMLHttpRequest();
  x.open('GET','/api/init');
  x.setRequestHeader('X-Mobile-Key', KEY);
  x.onload=function(){
    try{ var r=JSON.parse(x.responseText); }catch(e){ return; }
    if(!r.ok){ document.body.innerHTML='<div style="color:#c66;padding:20px">'
      +'key 不对，检查链接</div>'; return; }
    for(var i=0;i<r.messages.length;i++) add(r.messages[i], r.messages[i].ts);
    if(r.emotion) emo.textContent=r.emotion;
    setInterval(poll,2000);
  };
  x.send();
})();
</script>
</body>
</html>'''


_MAX_BODY = 65536


class _State:
    """服务共享句柄（App 侧启动时传入；不再缓存 threading.local SQLite 连接）。"""
    def __init__(self, app, key, db_path=None):
        self.app = app
        self.key = key
        self.db_path = db_path or getattr(app, 'db_path', None)
        self.httpd = None
        self.inbox = queue.Queue(maxsize=256)
        self._auth_lock = threading.Lock()
        self._auth_fails = {}

    def is_locked(self, ip):
        now = time.monotonic()
        with self._auth_lock:
            rec = self._auth_fails.get(ip)
            if not rec:
                return False
            if rec['lock_until'] > now:
                return True
            if rec['lock_until'] > 0:
                rec['lock_until'] = 0.0
                rec['count'] = 0
            return False

    def record_auth_fail(self, ip):
        """记录单 IP 认证失败；连续达 5 次触发 60 秒锁定并返回 True。"""
        now = time.monotonic()
        with self._auth_lock:
            rec = self._auth_fails.setdefault(ip, {'count': 0, 'lock_until': 0.0})
            if rec['lock_until'] > now:
                return True
            rec['count'] += 1
            if rec['count'] >= _AUTH_MAX_FAILS:
                rec['count'] = 0
                rec['lock_until'] = now + _AUTH_LOCK_SECS
                return True
            return False

    def clear_auth_fail(self, ip):
        with self._auth_lock:
            self._auth_fails.pop(ip, None)

    @contextlib.contextmanager
    def open_read_conn(self):
        """短生命周期只读连接（请求结束立即 close()）；无 db_path 时安全降级 yield None，绝不跨线程回退共享 app.conn。"""
        if not self.db_path or not os.path.exists(self.db_path):
            yield None
            return
        with db_mod.open_readonly(self.db_path, timeout=3.0) as conn:
            yield conn


def _messages_after(conn, after_id, limit=40):
    """messages 表增量：after_id 之后（含起始满页）最新 limit 条。"""
    if conn is None:
        return []
    try:
        rows = conn.execute(
            "SELECT id, ts, role, content FROM messages "
            "WHERE id > ? ORDER BY id ASC LIMIT ?",
            (after_id, limit)).fetchall()
    except sqlite3.Error:
        return []
    out = []
    for r in rows:
        out.append({'id': r['id'], 'ts': str(r['ts'])[11:16],
                    'role': 'u' if r['role'] == 'user' else 'a',
                    'content': r['content']})
    return out


def _recent(conn, limit=30):
    if conn is None:
        return []
    try:
        rows = conn.execute(
            "SELECT id, ts, role, content FROM messages "
            "ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    except sqlite3.Error:
        return []
    return [{'id': r['id'], 'ts': str(r['ts'])[11:16],
             'role': 'u' if r['role'] == 'user' else 'a',
             'content': r['content']}
            for r in reversed(rows)]


def _emotion_of(app):
    """当前表情标签（B 线脸同款）读 state_short。"""
    try:
        return emotion.read_state(app.chat.data_dir).get('emotion')
    except Exception:
        return None


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    # Windows 上 SO_REUSEADDR 允许两个 socket 同端口双绑不报错
    # （Linux 语义才抛 EADDRINUSE）——关掉，占用即 OSError
    allow_reuse_address = False


def make_handler(state):
    app = state.app

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            try:
                self.request.settimeout(30.0)
            except Exception:
                pass

        def log_message(self, *a):
            pass                       # 静默：不刷控制台

        def _send_sec_headers(self):
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Referrer-Policy', 'no-referrer')
            self.send_header('X-Content-Type-Options', 'nosniff')

        def _ok(self, obj):
            body = json.dumps(obj, ensure_ascii=False).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self._send_sec_headers()
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _code(self, code, text):
            body = text.encode('utf-8')
            self.send_response(code)
            self.send_header('Content-Type', 'text/plain; charset=utf-8')
            self._send_sec_headers()
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _client_ip(self):
            addr = getattr(self, 'client_address', None)
            return str(addr[0]) if addr else 'unknown'

        def _check_key(self, qs):
            """校验 X-Mobile-Key 请求头或查询参数 key，叠加按 IP 错密限速。
            返回 (ok, http_status)。"""
            ip = self._client_ip()
            if state.is_locked(ip):
                return False, 429
            hdr = (self.headers.get('X-Mobile-Key') or '').strip()
            k = hdr if hdr else (qs.get('key') or [''])[0]
            if k and secrets.compare_digest(k, state.key):
                state.clear_auth_fail(ip)
                return True, 200
            locked = state.record_auth_fail(ip)
            return False, (429 if locked else 403)

        def _check_same_origin(self):
            """校验 POST 请求 Origin 与 Host 同源一致性，防跨站伪造。"""
            origin = (self.headers.get('Origin') or '').strip()
            if not origin:
                return True
            host = (self.headers.get('Host') or '').strip().lower()
            if not host:
                return False
            parsed = urlparse(origin)
            return bool(parsed.netloc) and parsed.netloc.lower() == host

        def do_GET(self):
            u = urlparse(self.path)
            qs = parse_qs(u.query)
            if u.path == '/' or u.path == '/index.html':
                ok, status = self._check_key(qs)
                if not ok:
                    self._code(status, '尝试次数过多，请稍后再试' if status == 429 else 'key 不对')
                    return
                safe_key_js = json.dumps(state.key).replace('</', '<\\/')
                html = _PAGE.replace('%KEY_JSON%', safe_key_js).encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'text/html; charset=utf-8')
                self._send_sec_headers()
                self.send_header('Content-Length', str(len(html)))
                self.end_headers()
                self.wfile.write(html)
                return
            ok, status = self._check_key(qs)
            if not ok:
                self._code(status, '尝试次数过多，请稍后再试' if status == 429 else 'key 不对')
                return
            if u.path == '/api/init':
                with state.open_read_conn() as rconn:
                    msgs = _recent(rconn)
                self._ok({'ok': True, 'messages': msgs,
                          'emotion': _emotion_of(app)})
                return
            if u.path == '/api/poll':
                try:
                    after = int((qs.get('after') or ['0'])[0])
                except ValueError:
                    after = 0
                with state.open_read_conn() as rconn:
                    msgs = _messages_after(rconn, after)
                is_busy_fn = getattr(app, 'is_busy', None)
                busy_val = bool(is_busy_fn()) if callable(is_busy_fn) else bool(getattr(app, '_awaiting_reply', False))
                self._ok({'ok': True, 'messages': msgs, 'emotion': _emotion_of(app),
                          'busy': busy_val})
                return
            self._code(404, 'no')

        def do_POST(self):
            u = urlparse(self.path)
            qs = parse_qs(u.query)
            if not self._check_same_origin():
                self._code(403, 'bad origin')
                return
            ok, status = self._check_key(qs)
            if not ok:
                self._code(status, '尝试次数过多，请稍后再试' if status == 429 else 'key 不对')
                return
            if u.path != '/api/send':
                self._code(404, 'no')
                return
            try:
                n = int(self.headers.get('Content-Length') or 0)
                if n <= 0 or n > _MAX_BODY:
                    self._code(400, 'bad body')
                    return
                data = json.loads(self.rfile.read(n).decode('utf-8'))
            except Exception:
                self._code(400, 'bad body')
                return
            if not isinstance(data, dict):
                self._code(400, 'bad body')
                return
            text = str(data.get('text') or '').strip()[:2000]
            if not text:
                self._code(400, 'empty')
                return
            # 线程安全投递：优先显式 submit_external / 宿主线程安全队列，绝不在 HTTP 线程直接跨线程调用 Tkinter root.after
            try:
                submit_fn = getattr(app, 'submit_external', None)
                ext_q = getattr(app, 'external_queue', None)
                if callable(submit_fn):
                    submit_fn(text)
                elif ext_q is not None and hasattr(ext_q, 'put_nowait'):
                    ext_q.put_nowait(text)
                else:
                    state.inbox.put_nowait(text)
            except Exception:
                self._code(503, 'ui busy')
                return
            self._ok({'ok': True})

    return Handler


def start(app, conf, data_dir):
    """App 侧入口。返回 (server, url) 或 None（未启用/失败）。"""
    m = conf.get('mobile', {})
    if not m.get('on', False):
        return None
    key = load_key(data_dir)
    if not key:
        return None
    try:
        port = int(m.get('port', PORT_DEFAULT))
    except (TypeError, ValueError):
        port = PORT_DEFAULT
    db_path = os.path.join(data_dir, 'memory.db') if data_dir else None
    state = _State(app, key, db_path=db_path)
    try:
        httpd = _Server(('0.0.0.0', port), make_handler(state))
    except OSError:
        return None                 # 端口被占等：服务静默不开，主程序照常
    state.httpd = httpd
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    url = 'http://%s:%d/?key=%s' % (lan_ip(), port, key)
    return state, url


def stop(state):
    """App 退出时收尾（daemon 线程进程死也停，这里只是干净点）。"""
    try:
        if state and state.httpd:
            state.httpd.shutdown()
            state.httpd.server_close()
    except Exception:
        pass
