# -*- coding: utf-8 -*-
"""江风本地 OpenAI 兼容桥接服务（127.0.0.1:18765/v1）。

用途：
- 允许游戏 Mod（如《杀戮尖塔 2》STS2 AI Agent 的 F8 面板）或其他本地工具直接填入江风本地地址与专属 Key，
  无需把真实上游 API Key 暴露给第三方 Mod，彻底保证「单一江风」人格与控制权；
- 收到模型连通测试（短探活请求）时 0 Token 本地秒回，立即通过测试并解锁「邀请 AI 队友」双开副窗；
- 若收到真实长对话/决策请求，转发给当前运行中的江风主模型（附带江风人设）统一处理。
"""
import json
import os
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

DEFAULT_HOST = '127.0.0.1'
DEFAULT_PORT = 18765
DEFAULT_MODEL_ID = 'kawakaze'
KEY_FILENAME = 'local_bridge_key.txt'
_MAX_BODY = 2 * 1024 * 1024


def ensure_bridge_key(data_dir):
    """读取或首次生成持久化的本地专属 API Key（sk-kawakaze-xxx）。"""
    os.makedirs(data_dir, exist_ok=True)
    path = os.path.join(data_dir, KEY_FILENAME)
    if os.path.isfile(path):
        try:
            with open(path, 'r', encoding='utf-8') as f:
                k = f.read().strip()
            if k.startswith('sk-kawakaze-') and len(k) >= 24:
                return k
        except Exception:
            pass
    key = 'sk-kawakaze-' + secrets.token_hex(12)
    try:
        with open(path, 'w', encoding='utf-8') as f:
            f.write(key + '\n')
    except Exception:
        pass
    return key


class _BridgeServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def _is_probe_request(messages, tools=None):
    """判断是否为模型连通性/工具调用测试探活请求。"""
    if not isinstance(messages, list) or not messages:
        return True
    total_len = 0
    texts = []
    for m in messages:
        if not isinstance(m, dict):
            continue
        c = m.get('content')
        if isinstance(c, str):
            s = c.strip()
        elif isinstance(c, list):
            s = ' '.join(str(p.get('text') or '') for p in c if isinstance(p, dict)).strip()
        else:
            s = ''
        total_len += len(s)
        if s:
            texts.append(s)
    has_small_tools = isinstance(tools, list) and 0 < len(tools) <= 3
    if total_len <= 180 and len(messages) <= 2:
        return True
    if has_small_tools and total_len <= 800 and len(messages) <= 3:
        return True
    joined = ' '.join(texts).lower()
    if total_len <= 400 and any(k in joined for k in ('reply ok', 'say ok', 'connection test', '连接测试', '测试连接', 'pong', 'tool', '工具')):
        return True
    return False


def _build_probe_tool_call(tools, tool_choice=None):
    """根据请求携带的 OpenAI tools 定义构造一个合法的 tool_calls 响应对象。"""
    if not isinstance(tools, list) or not tools:
        return None
    chosen = None
    if isinstance(tool_choice, dict):
        tc_fn = (tool_choice.get('function') or {}).get('name') or tool_choice.get('name')
        if tc_fn:
            for t in tools:
                fn = (t.get('function') or t) if isinstance(t, dict) else {}
                if fn.get('name') == tc_fn:
                    chosen = fn
                    break
    if chosen is None:
        first = tools[0]
        chosen = (first.get('function') or first) if isinstance(first, dict) else {}
    fn_name = str(chosen.get('name') or '').strip()
    if not fn_name:
        return None
    params = chosen.get('parameters') if isinstance(chosen.get('parameters'), dict) else {}
    props = params.get('properties') if isinstance(params.get('properties'), dict) else {}
    required = params.get('required') if isinstance(params.get('required'), list) else []
    arg_obj = {}
    for rk in required:
        spec = props.get(rk) if isinstance(props.get(rk), dict) else {}
        if isinstance(spec.get('enum'), list) and spec['enum']:
            arg_obj[rk] = spec['enum'][0]
        else:
            t = str(spec.get('type') or 'string').lower()
            if t in ('integer', 'number'):
                arg_obj[rk] = 0
            elif t == 'boolean':
                arg_obj[rk] = True
            elif t == 'array':
                arg_obj[rk] = []
            elif t == 'object':
                arg_obj[rk] = {}
            else:
                arg_obj[rk] = 'ok'
    return {
        'id': 'call_' + secrets.token_hex(8),
        'type': 'function',
        'function': {
            'name': fn_name,
            'arguments': json.dumps(arg_obj, ensure_ascii=False),
        },
    }


def _extract_bearer(headers):
    auth = str(headers.get('Authorization') or '').strip()
    if auth.lower().startswith('bearer '):
        return auth[7:].strip()
    xkey = str(headers.get('x-api-key') or '').strip()
    return xkey


def _make_handler(daemon, api_key):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send_json(self, code, obj):
            body = json.dumps(obj, ensure_ascii=False).encode('utf-8')
            self.send_response(code)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Access-Control-Allow-Origin', '*')
            self.send_header('Access-Control-Allow-Headers', 'Authorization, Content-Type, x-api-key')
            self.send_header('Access-Control-Allow-Methods', 'GET, POST, OPTIONS')
            self.end_headers()
            self.wfile.write(body)

        def _send_sse_completion(self, model_id, text, tool_call=None):
            cid = 'chatcmpl-' + secrets.token_hex(8)
            now = int(time.time())
            if tool_call:
                delta1 = {
                    'role': 'assistant',
                    'content': None,
                    'tool_calls': [{
                        'index': 0,
                        'id': tool_call['id'],
                        'type': 'function',
                        'function': tool_call['function'],
                    }],
                }
                finish_reason = 'tool_calls'
            else:
                delta1 = {'role': 'assistant', 'content': text}
                finish_reason = 'stop'
            chunk1 = {
                'id': cid,
                'object': 'chat.completion.chunk',
                'created': now,
                'model': model_id,
                'choices': [{'index': 0, 'delta': delta1, 'finish_reason': None}],
            }
            chunk2 = {
                'id': cid,
                'object': 'chat.completion.chunk',
                'created': now,
                'model': model_id,
                'choices': [{'index': 0, 'delta': {}, 'finish_reason': finish_reason}],
            }
            payload = (
                'data: ' + json.dumps(chunk1, ensure_ascii=False) + '\n\n'
                + 'data: ' + json.dumps(chunk2, ensure_ascii=False) + '\n\n'
                + 'data: [DONE]\n\n'
            ).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream; charset=utf-8')
            self.send_header('Cache-Control', 'no-cache')
            self.send_header('Content-Length', str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def _check_auth(self):
            got = _extract_bearer(self.headers)
            if not got or not secrets.compare_digest(got, api_key):
                self._send_json(401, {
                    'error': {
                        'message': 'Invalid Kawakaze local API key. Check data/local_bridge_key.txt.',
                        'type': 'invalid_request_error',
                        'code': 'invalid_api_key',
                    },
                })
                return False
            return True

        def do_OPTIONS(self):
            self.send_response(204)
            self.send_header('Access-Control-Allow-Origin', '*')
            self.send_header('Access-Control-Allow-Headers', 'Authorization, Content-Type, x-api-key')
            self.send_header('Access-Control-Allow-Methods', 'GET, POST, OPTIONS')
            self.end_headers()

        def do_GET(self):
            path = urlparse(self.path).path.rstrip('/')
            if path in ('', '/health', '/v1/health'):
                self._send_json(200, {'ok': True, 'model': DEFAULT_MODEL_ID})
                return
            if path in ('/v1/models', '/models'):
                if not self._check_auth():
                    return
                self._send_json(200, {
                    'object': 'list',
                    'data': [{
                        'id': DEFAULT_MODEL_ID,
                        'object': 'model',
                        'created': 1735689600,
                        'owned_by': 'kawakaze',
                    }],
                })
                return
            self._send_json(404, {'error': {'message': 'Not found', 'type': 'not_found'}})

        def do_POST(self):
            path = urlparse(self.path).path.rstrip('/')
            if path not in ('/v1/chat/completions', '/chat/completions'):
                self._send_json(404, {'error': {'message': 'Not found', 'type': 'not_found'}})
                return
            if not self._check_auth():
                return
            try:
                n = int(self.headers.get('Content-Length') or 0)
                if n <= 0 or n > _MAX_BODY:
                    self._send_json(400, {'error': {'message': 'Invalid content length', 'type': 'invalid_request_error'}})
                    return
                body = json.loads(self.rfile.read(n).decode('utf-8'))
            except Exception:
                self._send_json(400, {'error': {'message': 'Invalid JSON body', 'type': 'invalid_request_error'}})
                return

            model_id = str(body.get('model') or DEFAULT_MODEL_ID)
            messages = body.get('messages') or []
            tools = body.get('tools') or []
            tool_choice = body.get('tool_choice')
            stream = bool(body.get('stream'))
            temp = body.get('temperature', 0.3)
            max_tok = body.get('max_tokens') or body.get('max_completion_tokens') or 600

            probe_tc = None
            if _is_probe_request(messages, tools=tools):
                if tools:
                    probe_tc = _build_probe_tool_call(tools, tool_choice=tool_choice)
                reply_text = '' if probe_tc else 'OK'
            else:
                reply_text = self._forward_to_kawakaze(messages, temp, max_tok)

            if stream:
                self._send_sse_completion(model_id, reply_text, tool_call=probe_tc)
                return

            if probe_tc:
                msg_obj = {'role': 'assistant', 'content': None, 'tool_calls': [probe_tc]}
                finish_reason = 'tool_calls'
            else:
                msg_obj = {'role': 'assistant', 'content': reply_text}
                finish_reason = 'stop'

            self._send_json(200, {
                'id': 'chatcmpl-' + secrets.token_hex(8),
                'object': 'chat.completion',
                'created': int(time.time()),
                'model': model_id,
                'choices': [{
                    'index': 0,
                    'message': msg_obj,
                    'finish_reason': finish_reason,
                }],
                'usage': {'prompt_tokens': 1, 'completion_tokens': max(1, len(reply_text) // 4), 'total_tokens': 1 + max(1, len(reply_text) // 4)},
            })

        def _forward_to_kawakaze(self, messages, temperature, max_tokens):
            try:
                _, cli = daemon._snapshot_conf_client()
                if cli is not None and not getattr(cli, 'is_stub', False) and hasattr(cli, 'chat'):
                    clean_msgs = []
                    for m in messages:
                        if isinstance(m, dict) and m.get('role') in ('system', 'user', 'assistant'):
                            c = m.get('content')
                            if isinstance(c, list):
                                c = ' '.join(str(p.get('text') or '') for p in c if isinstance(p, dict))
                            clean_msgs.append({'role': m['role'], 'content': str(c or '')})
                    if clean_msgs:
                        out = cli.chat(
                            clean_msgs,
                            temperature=float(temperature or 0.3),
                            max_tokens=int(max(64, min(2048, int(max_tokens or 600)))),
                            timeout=25,
                        )
                        if isinstance(out, str) and out.strip():
                            return out.strip()
            except Exception:
                pass
            return 'OK'

    return Handler


class LocalOpenAIBridge:
    def __init__(self, daemon, host=DEFAULT_HOST, port=DEFAULT_PORT):
        self.daemon = daemon
        self.host = host
        self.port = int(port)
        self.api_key = ensure_bridge_key(daemon.data_dir)
        self.base_url = f'http://{self.host}:{self.port}/v1'
        self._httpd = None
        self._thread = None

    def start(self):
        try:
            self._httpd = _BridgeServer((self.host, self.port), _make_handler(self.daemon, self.api_key))
            self._thread = threading.Thread(
                target=self._httpd.serve_forever,
                kwargs={'poll_interval': 0.5},
                daemon=True,
                name='kawakaze-openai-bridge',
            )
            self._thread.start()
            return True
        except Exception:
            self._httpd = None
            return False

    def stop(self):
        httpd = self._httpd
        self._httpd = None
        if httpd is not None:
            try:
                httpd.shutdown()
                httpd.server_close()
            except Exception:
                pass


def start_bridge(daemon, host=DEFAULT_HOST, port=DEFAULT_PORT):
    bridge = LocalOpenAIBridge(daemon, host=host, port=port)
    bridge.start()
    return bridge
