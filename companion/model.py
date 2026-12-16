"""模型抽象层：OpenAI 兼容协议（先接 DeepSeek）+ 占位客户端。

api_key 留空时用 StubClient 假回复，不花钱跑通全流程；
填上 key 自动切真实模型。
流式：chat_stream 逐 chunk 回调；Stub 用假流式模拟节奏。
"""
import http.client
import io
import json
import socket
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

_MAX_HTTP_BYTES = 10 * 1024 * 1024

_RECONNECT_ERRORS = (
    http.client.RemoteDisconnected,
    http.client.BadStatusLine,
    http.client.CannotSendRequest,
    http.client.ResponseNotReady,
    BrokenPipeError,
    ConnectionResetError,
    ConnectionAbortedError,
    ssl.SSLError,
)


def _has_proxy_for(scheme, host):
    """检测当前环境是否对目标 scheme/host 配置了代理；有代理时回退 urllib 处理。"""
    try:
        proxies = urllib.request.getproxies() or {}
        if not proxies:
            return False
        if urllib.request.proxy_bypass(host):
            return False
        return bool(proxies.get(scheme) or proxies.get('all'))
    except Exception:
        return False


class KeepAliveHttpPool:
    """纯标准库线程安全 HTTP/HTTPS Keep-Alive 连接池（异常自动重连）。"""

    def __init__(self, max_idle_per_host=4, idle_ttl=55.0):
        self._lock = threading.Lock()
        self._idle = {}  # (scheme, host, port) -> [(conn, last_used_monotonic), ...]
        self._max_idle = max(1, int(max_idle_per_host))
        self._idle_ttl = float(idle_ttl)
        self._ssl_ctx = ssl.create_default_context()

    def _acquire(self, key, timeout):
        now = time.monotonic()
        with self._lock:
            bucket = self._idle.get(key)
            while bucket:
                conn, ts = bucket.pop()
                if now - ts <= self._idle_ttl:
                    if conn.sock is not None:
                        try:
                            conn.sock.settimeout(timeout)
                        except Exception:
                            self._safe_close(conn)
                            continue
                    conn.timeout = timeout
                    return conn, True
                self._safe_close(conn)
        return self._make_conn(key, timeout), False

    def _make_conn(self, key, timeout):
        scheme, host, port = key
        if scheme == 'https':
            return http.client.HTTPSConnection(
                host, port, timeout=timeout, context=self._ssl_ctx)
        return http.client.HTTPConnection(host, port, timeout=timeout)

    @staticmethod
    def _safe_close(conn):
        try:
            conn.close()
        except Exception:
            pass

    def _release(self, key, conn):
        if conn is None or conn.sock is None:
            self._safe_close(conn)
            return
        now = time.monotonic()
        with self._lock:
            bucket = self._idle.setdefault(key, [])
            alive = []
            for c, ts in bucket:
                if now - ts <= self._idle_ttl:
                    alive.append((c, ts))
                else:
                    self._safe_close(c)
            if len(alive) >= self._max_idle:
                old_c, _ = alive.pop(0)
                self._safe_close(old_c)
            alive.append((conn, now))
            self._idle[key] = alive

    @staticmethod
    def _parse_url(url):
        u = _validate_http_url(url)
        p = urllib.parse.urlparse(u)
        scheme = p.scheme.lower()
        host = p.hostname
        if not host:
            raise ValueError(f'不允许的接口协议或地址: {u!r}')
        port = p.port or (443 if scheme == 'https' else 80)
        path = p.path or '/'
        if p.query:
            path += '?' + p.query
        return (scheme, host, port), path, u

    def post(self, url, body_bytes, headers, timeout=30.0, max_bytes=_MAX_HTTP_BYTES):
        """发送 POST 并返回响应字节；4xx/5xx 抛出 urllib.error.HTTPError。"""
        key, path, full_url = self._parse_url(url)
        req_headers = dict(headers or {})
        req_headers.setdefault('Connection', 'keep-alive')

        if _has_proxy_for(key[0], key[1]):
            req = urllib.request.Request(
                full_url, data=body_bytes, headers=req_headers, method='POST')
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return _read_bounded(resp, max_bytes)

        for attempt in range(2):
            conn, reused = self._acquire(key, timeout)
            try:
                conn.request('POST', path, body=body_bytes, headers=req_headers)
                resp = conn.getresponse()
                raw = _read_bounded(resp, max_bytes)
                status = resp.status
                reason = resp.reason
                resp_headers = resp.headers
                can_reuse = (
                    not resp.will_close
                    and str(resp.getheader('Connection', '')).lower() != 'close'
                )
                if can_reuse:
                    self._release(key, conn)
                else:
                    self._safe_close(conn)
                if status >= 400:
                    raise urllib.error.HTTPError(
                        full_url, status, reason, resp_headers,
                        io.BytesIO(raw))
                return raw
            except _RECONNECT_ERRORS:
                self._safe_close(conn)
                if reused and attempt == 0:
                    continue
                raise
            except urllib.error.HTTPError:
                raise
            except Exception:
                self._safe_close(conn)
                raise

    def post_stream(self, url, body_bytes, headers, on_line, timeout=60.0):
        """发送流式 POST 并逐行回调 on_line(raw_bytes)；支持 Keep-Alive 复用与陈旧连接重连。"""
        key, path, full_url = self._parse_url(url)
        req_headers = dict(headers or {})
        req_headers.setdefault('Connection', 'keep-alive')

        if _has_proxy_for(key[0], key[1]):
            req = urllib.request.Request(
                full_url, data=body_bytes, headers=req_headers, method='POST')
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                for raw_line in resp:
                    if on_line(raw_line) is False:
                        break
            return

        for attempt in range(2):
            conn, reused = self._acquire(key, timeout)
            got_response = False
            try:
                conn.request('POST', path, body=body_bytes, headers=req_headers)
                resp = conn.getresponse()
                got_response = True
                if resp.status >= 400:
                    err_raw = _read_bounded(resp, 1024 * 1024)
                    self._safe_close(conn)
                    raise urllib.error.HTTPError(
                        full_url, resp.status, resp.reason, resp.headers,
                        io.BytesIO(err_raw))
                eof = False
                while True:
                    raw_line = resp.readline()
                    if not raw_line:
                        eof = True
                        break
                    if on_line(raw_line) is False:
                        try:
                            tail = resp.read(4096)
                            eof = (len(tail) < 4096)
                        except Exception:
                            eof = False
                        break
                can_reuse = (
                    eof
                    and not resp.will_close
                    and str(resp.getheader('Connection', '')).lower() != 'close'
                )
                if can_reuse:
                    self._release(key, conn)
                else:
                    self._safe_close(conn)
                return
            except _RECONNECT_ERRORS:
                self._safe_close(conn)
                if reused and not got_response and attempt == 0:
                    continue
                raise
            except urllib.error.HTTPError:
                raise
            except Exception:
                self._safe_close(conn)
                raise


DEFAULT_HTTP_POOL = KeepAliveHttpPool()


def _validate_http_url(url):
    """仅允许 http:// 与 https://（兼容自建中转站），严格拦截 file:// 等非法协议。"""
    u = str(url or '').strip()
    parsed = urllib.parse.urlparse(u)
    if parsed.scheme.lower() not in ('http', 'https') or not parsed.netloc:
        raise ValueError(f'不允许的接口协议或地址: {u!r}')
    return u


def _read_bounded(resp, max_bytes=_MAX_HTTP_BYTES):
    chunks = []
    total = 0
    while True:
        chunk = resp.read(65536)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise ValueError(f'HTTP 响应体超出上限 ({max_bytes} bytes)')
        chunks.append(chunk)
    return b''.join(chunks)


def _is_transient_network_error(e):
    """是否值得自动重试的瞬时网络错误。

    只重试 DNS 解析失败（getaddrinfo/gaierror）、连接中断（ConnectionError）、
    超时这类"抖一下就好"的网络瞬时故障；HTTP 业务错误（4xx/5xx）不重试，
    避免对服务端问题做无意义重试。"""
    if isinstance(e, urllib.error.HTTPError):
        return False
    if isinstance(e, urllib.error.URLError):
        reason = getattr(e, 'reason', None)
        if isinstance(reason, (socket.gaierror, socket.timeout, TimeoutError,
                               ConnectionError)):
            return True
        return False
    if isinstance(e, (socket.gaierror, socket.timeout, TimeoutError,
                      ConnectionError, http.client.HTTPException)):
        return True
    return False


class StubClient:
    name = 'stub'

    def chat(self, messages, thinking=None):
        return "（占位回复）……嗯，我在。[emotion:calm]"

    def chat_stream(self, messages, on_chunk, thinking=None):
        """假流式：把回复切片回调，模拟真实节奏。"""
        full = "（占位回复）……嗯，我在。[emotion:calm]"
        for i in range(len(full)):
            on_chunk(full[i])
            time.sleep(0.02)
        return full

    def distill(self, prompt, timeout=None, retry=None):
        # 假蒸馏结果：走一遍解析与落库链路，内容带 stub 标记，方便识别删除
        return json.dumps({
            "episodic": [{
                "content": "（stub）他跑通了骨架流程，测试了记忆链路。",
                "ts": None, "importance": 0.4, "source_ids": []
            }],
            "profile_ops": []
        }, ensure_ascii=False)


class OpenAICompatClient:
    def __init__(self, base_url, api_key, chat_model, distill_model,
                 timeout=60, chat_thinking=False, distill_thinking=False,
                 web_search=False, search_count=3, retry_count=1,
                 retry_delay=2):
        cleaned = str(base_url or '').strip().rstrip('/')
        if cleaned:
            _validate_http_url(cleaned)
        self.base_url = cleaned
        self.api_key = api_key
        self.chat_model = chat_model
        self.distill_model = distill_model
        self.timeout = timeout
        self.chat_thinking = chat_thinking
        self.distill_thinking = distill_thinking
        self.web_search = web_search
        self.search_count = search_count
        self.retry_count = retry_count
        self.retry_delay = retry_delay
        self.name = 'openai-compat'

    def search(self, query):
        """DeepSeek Search API：返回摘要文本拼接，失败/空结果返回 ''。

        计费：仅成功且有结果才计费（约 5 厘/次）；本方法永远不抛异常，
        调用方拿空串即静默降级为不搜。
        """
        if not self.web_search:
            return ''
        try:
            url = _validate_http_url(self.base_url + '/tools/search')
            body = json.dumps({
                'query': query[:128],
                'count': self.search_count,
                'need_content': False,
            }).encode('utf-8')
            headers = {
                'Content-Type': 'application/json',
                'Authorization': 'Bearer ' + self.api_key,
            }
            raw = DEFAULT_HTTP_POOL.post(url, body, headers, timeout=20)
            data = json.loads(raw.decode('utf-8', errors='replace'))
            parts = []
            for r in (data.get('results') or []):
                s = (r.get('summary') or r.get('snippet') or '').strip()
                if s:
                    title = (r.get('title') or '').strip()
                    date = (r.get('date') or '')[:10]
                    parts.append('- %s（%s%s）： %s' % (
                        title, date, '' if date else '', s[:400]))
            return '\n'.join(parts)
        except Exception:
            return ''  # 静默降级：搜索挂了不碰聊天

    def _post(self, payload, model, timeout=None, retry=None):
        """timeout/retry：临时覆盖 self.timeout / self.retry_count。
        退出蒸馏用短超时 + 0 重试，卡住快速放弃（下次启动自动补蒸馏）。"""
        payload = dict(payload, model=model)
        raw_retry = self.retry_count if retry is None else retry
        try:
            attempts = max(1, int(raw_retry) + 1)
        except (TypeError, ValueError):
            attempts = 1
        to = self.timeout if timeout is None else timeout
        url = _validate_http_url(self.base_url + '/chat/completions')
        body = json.dumps(payload).encode('utf-8')
        headers = {
            'Content-Type': 'application/json',
            'Authorization': 'Bearer ' + self.api_key,
        }
        for attempt in range(attempts):
            try:
                raw = DEFAULT_HTTP_POOL.post(url, body, headers, timeout=to)
                data = json.loads(raw.decode('utf-8', errors='replace'))
                choices = data.get('choices') if isinstance(data, dict) else None
                if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
                    return ''
                msg = choices[0].get('message') or {}
                if not isinstance(msg, dict):
                    return ''
                return str(msg.get('content') or '')
            except Exception as e:
                if (attempt + 1 < attempts
                        and _is_transient_network_error(e)):
                    time.sleep(self.retry_delay)  # 瞬时抖动，等一会重试
                    continue
                raise

    def _post_stream(self, payload, model, on_chunk):
        """SSE 流式：逐 chunk 回调，返回完整文本。

        自动重试：仅当连接建立前失败（还没收到任何 chunk）才重试，
        避免已输出一半后重试导致重复内容。"""
        payload = dict(payload, model=model, stream=True)
        try:
            attempts = max(1, int(self.retry_count) + 1)
        except (TypeError, ValueError):
            attempts = 1
        url = _validate_http_url(self.base_url + '/chat/completions')
        body = json.dumps(payload).encode('utf-8')
        headers = {
            'Content-Type': 'application/json',
            'Authorization': 'Bearer ' + self.api_key,
            'Accept': 'text/event-stream',
        }
        full = ''
        for attempt in range(attempts):
            full = ''
            parts = []

            def _handle_line(raw_line):
                line = raw_line.decode('utf-8', errors='replace').strip()
                if not line.startswith('data:'):
                    return True
                data_str = line[len('data:'):].strip()
                if data_str == '[DONE]':
                    return False
                try:
                    chunk = json.loads(data_str)
                except Exception:
                    return True
                if not isinstance(chunk, dict):
                    return True
                choices = chunk.get('choices') or []
                if not choices or not isinstance(choices[0], dict):
                    return True
                delta = choices[0].get('delta') or {}
                if not isinstance(delta, dict):
                    return True
                piece = delta.get('content') or ''
                if piece:
                    parts.append(piece)
                    on_chunk(piece)
                return True

            try:
                DEFAULT_HTTP_POOL.post_stream(
                    url, body, headers, _handle_line, timeout=self.timeout)
                full = ''.join(parts)
                return full
            except Exception as e:
                full = ''.join(parts)
                # 已输出部分内容：重试会重复，不重试直接抛
                if full:
                    raise
                if (attempt + 1 < attempts
                        and _is_transient_network_error(e)):
                    time.sleep(self.retry_delay)
                    continue
                raise

    def chat(self, messages, thinking=None):
        payload = {'messages': messages, 'temperature': 0.8}
        use_thinking = self.chat_thinking if thinking is None else bool(thinking)
        if not use_thinking:
            # 关思考模式：回复快数倍，且 temperature 真正生效
            payload['thinking'] = {'type': 'disabled'}
        return self._post(payload, self.chat_model)

    def judge(self, prompt):
        """搜索判定：小请求、温度 0（关死抖动）、JSON 输出。"""
        return self._post({
            'messages': [{'role': 'user', 'content': prompt}],
            'temperature': 0,
            'response_format': {'type': 'json_object'},
            'thinking': {'type': 'disabled'},
        }, self.chat_model)

    def chat_stream(self, messages, on_chunk, thinking=None):
        payload = {'messages': messages, 'temperature': 0.8}
        use_thinking = self.chat_thinking if thinking is None else bool(thinking)
        if not use_thinking:
            payload['thinking'] = {'type': 'disabled'}
        return self._post_stream(payload, self.chat_model, on_chunk)

    def distill(self, prompt, timeout=None, retry=None):
        payload = {
            'messages': [{'role': 'user', 'content': prompt}],
            'temperature': 0.1,
            'response_format': {'type': 'json_object'},
        }
        if not self.distill_thinking:
            payload['thinking'] = {'type': 'disabled'}
        return self._post(payload, self.distill_model,
                          timeout=timeout, retry=retry)


def make_client(conf):
    m = conf.get('model', {})
    if m.get('api_key'):
        return OpenAICompatClient(
            m.get('base_url', ''), m['api_key'],
            m.get('chat_model'), m.get('distill_model'),
            m.get('timeout', 60),
            m.get('chat_thinking', False),
            m.get('distill_thinking', False),
            m.get('web_search', False),
            m.get('search_count', 3),
            m.get('retry_count', 1),
            m.get('retry_delay', 2))
    return StubClient()
