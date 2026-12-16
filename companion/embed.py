"""纯标准库轻量 Embedding 客户端与向量工具（方案 #4）。

仅依赖 Python 标准库（array / json / math / re / urllib.request），零重第三方依赖。
特性：
- 支持标准 OpenAI /embeddings（如火山方舟 doubao-embedding-large-text-250515、硅基流动 BAAI/bge-m3）
  以及火山方舟多模态 /embeddings/multimodal（如 doubao-embedding-vision-251215）；
- 若 [retrieve] embed_api_key 留空且端点为火山方舟（volces.com），自动复用 [vision] api_key；
- 短句硬闸（有效字符 < 4 字跳过网络向量请求，省延迟、防语义漂移）；
- 任何网络、超时或未开通异常一律静默降级返回 None，绝不阻塞主对话或蒸馏。
"""
import array
import json
import math
import re
import threading
import time
import urllib.parse

from . import db, io_util, model as model_mod, timemark

_MAX_HTTP_BYTES = 10 * 1024 * 1024
_BACKFILL_CONSECUTIVE_FAIL_LIMIT = 3

_DEFAULT_MODEL = 'doubao-embedding-large-text-250515'
_DEFAULT_FG_TIMEOUT = 2.5
_DEFAULT_BATCH_TIMEOUT = 12.0
_DEFAULT_TIMEOUT = _DEFAULT_BATCH_TIMEOUT

# 前台 embed_text 轻量熔断器：连续失败/超时 2 次后冷却 90 秒走 FTS5，冷却后自动恢复探测
_CB_FAIL_THRESHOLD = 2
_CB_COOLDOWN_SEC = 90.0
_cb_lock = threading.Lock()
_cb_state = {'failures': 0, 'open_until': 0.0}


def reset_circuit_breaker():
    """重置前台 Embedding 熔断状态（供单测或恢复使用）。"""
    with _cb_lock:
        _cb_state['failures'] = 0
        _cb_state['open_until'] = 0.0


def get_circuit_breaker_state():
    """只读返回前台 Embedding 熔断器当前状态。"""
    now = time.monotonic()
    with _cb_lock:
        rem = max(0.0, _cb_state['open_until'] - now)
        return {
            'failures': int(_cb_state['failures']),
            'open': rem > 0.0,
            'cooldown_remaining': round(rem, 2),
        }


def _cb_allow_request():
    now = time.monotonic()
    with _cb_lock:
        return now >= _cb_state['open_until']


def _cb_record_success():
    with _cb_lock:
        _cb_state['failures'] = 0
        _cb_state['open_until'] = 0.0


def _cb_record_failure():
    now = time.monotonic()
    tripped = False
    with _cb_lock:
        _cb_state['failures'] += 1
        if _cb_state['failures'] >= _CB_FAIL_THRESHOLD:
            _cb_state['open_until'] = now + _CB_COOLDOWN_SEC
            tripped = True
    if tripped:
        try:
            logger = io_util.get_storage_logger(None, 'kawakaze.embed')
            logger.warning(
                'foreground embedding tripped circuit breaker after %d failures; '
                'falling back to FTS5 for %.0fs',
                _CB_FAIL_THRESHOLD, _CB_COOLDOWN_SEC,
            )
        except Exception:
            pass
_MEANINGFUL_RE = re.compile(r'[0-9A-Za-z\u4e00-\u9fff]')
_FILLER_ONLY_RE = re.compile(
    r'^[嗯唔哦啊哈嘿哇嘛啦呢吧呀喔噢行好是哦okOK好的嗯嗯哈哈呵呵额呃]+$'
)


def _embed_conf(conf):
    r = (conf or {}).get('retrieve') or {}
    v = (conf or {}).get('vision') or {}
    try:
        timeout = float(r.get('embed_timeout', _DEFAULT_FG_TIMEOUT))
        if not math.isfinite(timeout) or timeout <= 0:
            timeout = _DEFAULT_FG_TIMEOUT
    except (TypeError, ValueError):
        timeout = _DEFAULT_FG_TIMEOUT
    try:
        batch_timeout = float(r.get('embed_batch_timeout', _DEFAULT_BATCH_TIMEOUT))
        if not math.isfinite(batch_timeout) or batch_timeout <= 0:
            batch_timeout = _DEFAULT_BATCH_TIMEOUT
    except (TypeError, ValueError):
        batch_timeout = _DEFAULT_BATCH_TIMEOUT

    base_url = str(r.get('embed_base_url', '') or '').strip()
    api_key = str(r.get('embed_api_key', '') or '').strip()
    model = str(r.get('embed_model', _DEFAULT_MODEL) or '').strip()

    # 若未单填 embed_api_key 且配置了火山方舟官方域名（或显式 reuse_vision_key），自动复用 [vision] api_key
    parsed_base = urllib.parse.urlparse(base_url) if base_url else None
    host = ((parsed_base.hostname or '').lower() if parsed_base else '')
    scheme_ok = bool(parsed_base and parsed_base.scheme.lower() in ('http', 'https'))
    is_volces = scheme_ok and (host == 'volces.com' or host.endswith('.volces.com'))
    if not api_key and (
        is_volces
        or bool(r.get('reuse_vision_key', False))
    ):
        api_key = str(v.get('api_key', '') or '').strip()
        if not base_url:
            base_url = str(v.get('base_url', '') or '').strip()

    return {
        'vector_on': bool(r.get('vector_on', False)),
        'base_url': base_url,
        'api_key': api_key,
        'model': model,
        'timeout': timeout,
        'batch_timeout': batch_timeout,
    }


def get_model(conf):
    """返回当前配置的 embedding 模型名。"""
    return _embed_conf(conf)['model']


def is_enabled(conf):
    """vector_on 为 True 且 base_url / api_key / model 均非空时启用。"""
    cfg = _embed_conf(conf)
    return bool(
        cfg['vector_on']
        and cfg['base_url']
        and cfg['api_key']
        and cfg['model']
    )


def should_embed_query(text):
    """短句/纯语气词硬闸：有效字符 < 4 字或纯语气词不发向量请求（降延迟、防漂移）。"""
    s = str(text or '').strip()
    if not s:
        return False
    chars = ''.join(_MEANINGFUL_RE.findall(s))
    if len(chars) < 4:
        return False
    if _FILLER_ONLY_RE.fullmatch(chars):
        return False
    return True


def _normalize_array(vec):
    """将数字序列 L2 归一化并转为 float32 array；空/零/非法返回 None。"""
    if vec is None:
        return None
    try:
        vals = [float(x) for x in vec]
    except (TypeError, ValueError):
        return None
    if not vals:
        return None
    sq = 0.0
    for x in vals:
        if not math.isfinite(x):
            return None
        sq += x * x
    norm = math.sqrt(sq)
    if not math.isfinite(norm) or norm <= 0.0:
        return None
    return array.array('f', (x / norm for x in vals))


def pack_vector(vec):
    """L2 归一化后打包为 compact float32 BLOB；空或零向量返回 b''。"""
    arr = _normalize_array(vec)
    if arr is None:
        return b''
    return arr.tobytes()


def unpack_vector(blob):
    """从 float32 BLOB 极速解包为 array('f')；空或损坏返回空数组。"""
    arr = array.array('f')
    if not blob:
        return arr
    try:
        if len(blob) % arr.itemsize != 0:
            return arr
        arr.frombytes(blob)
    except Exception:
        return array.array('f')
    return arr


def dot(a, b):
    """两个已归一化向量的余弦相似度（点积）；维数不等或为空返回 0.0。"""
    if not a or not b or len(a) != len(b):
        return 0.0
    return float(sum(x * y for x, y in zip(a, b)))


def _is_multimodal_model(model_name, base_url):
    low_m = (model_name or '').lower()
    low_u = (base_url or '').lower()
    return ('/embeddings/multimodal' in low_u) or ('embedding-vision' in low_m)


def _post_json(url, payload, api_key, timeout):
    parsed_u = urllib.parse.urlparse(str(url or '').strip())
    if parsed_u.scheme.lower() not in ('http', 'https') or not parsed_u.netloc:
        return None
    body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    headers = {
        'Content-Type': 'application/json',
        'Authorization': 'Bearer %s' % api_key,
        'User-Agent': 'Kawakaze/1.0',
    }
    try:
        raw_bytes = model_mod.DEFAULT_HTTP_POOL.post(
            url, body, headers, timeout=timeout, max_bytes=_MAX_HTTP_BYTES)
        raw = raw_bytes.decode('utf-8', errors='replace')
        return json.loads(raw)
    except Exception:
        return None


def _post_embeddings(payload_input, conf, timeout_override=None):
    cfg = _embed_conf(conf)
    if not (cfg['vector_on'] and cfg['base_url'] and cfg['api_key'] and cfg['model']):
        return None
    req_timeout = cfg['timeout'] if timeout_override is None else float(timeout_override)

    url = cfg['base_url'].rstrip('/')
    if _is_multimodal_model(cfg['model'], url):
        if not url.endswith('/embeddings/multimodal'):
            if url.endswith('/embeddings'):
                url += '/multimodal'
            else:
                url += '/embeddings/multimodal'
        texts = [payload_input] if isinstance(payload_input, str) else list(payload_input)
        out_items = []
        logger = io_util.get_storage_logger(None, 'kawakaze.embed')
        for idx, t in enumerate(texts):
            parsed = _post_json(
                url,
                {'model': cfg['model'], 'input': [{'type': 'text', 'text': str(t)}]},
                cfg['api_key'], req_timeout,
            )
            if not isinstance(parsed, dict):
                logger.warning('multimodal embedding item %d failed; keeping earlier items', idx)
                continue
            d = parsed.get('data')
            vec = None
            if isinstance(d, dict):
                vec = d.get('embedding')
            elif isinstance(d, list) and d and isinstance(d[0], dict):
                vec = d[0].get('embedding')
            if vec:
                out_items.append({'index': idx, 'embedding': vec})
        return out_items if out_items else None

    if not url.endswith('/embeddings'):
        url += '/embeddings'
    parsed = _post_json(
        url,
        {'model': cfg['model'], 'input': payload_input},
        cfg['api_key'], req_timeout,
    )
    if not isinstance(parsed, dict):
        return None
    data = parsed.get('data')
    if not isinstance(data, list):
        return None
    return data


def embed_text(text, conf):
    """单条前台文本向量化，返回归一化 array('f')；带短超时止损与熔断，异常静默返回 None。"""
    if text is None or not str(text).strip() or not is_enabled(conf):
        return None
    if not _cb_allow_request():
        return None
    cfg = _embed_conf(conf)
    try:
        data = _post_embeddings(str(text), conf, timeout_override=cfg['timeout'])
        if not data or not isinstance(data[0], dict):
            _cb_record_failure()
            return None
        vec = _normalize_array(data[0].get('embedding'))
        if vec is None:
            _cb_record_failure()
            return None
        _cb_record_success()
        return vec
    except Exception:
        _cb_record_failure()
        return None


def embed_batch(texts, conf):
    """批量后台文本向量化（保持 12s 超时、不受前台熔断影响），返回与 texts 等长的 list[array('f') | None]。"""
    if not texts:
        return []
    n = len(texts)
    out = [None] * n
    if not is_enabled(conf):
        return out
    valid_idx = []
    valid_texts = []
    for i, t in enumerate(texts):
        s = '' if t is None else str(t)
        if s.strip():
            valid_idx.append(i)
            valid_texts.append(s)
    if not valid_texts:
        return out
    cfg = _embed_conf(conf)
    try:
        data = _post_embeddings(
            valid_texts, conf, timeout_override=cfg['batch_timeout'])
        if not data:
            return out
        for pos, item in enumerate(data):
            if not isinstance(item, dict):
                continue
            idx = item.get('index', pos)
            if type(idx) is int and 0 <= idx < len(valid_idx):
                out[valid_idx[idx]] = _normalize_array(item.get('embedding'))
    except Exception:
        return [None] * n
    return out


def _period_label_from_hour(hour):
    if 0 <= hour < 5:
        return '凌晨'
    if 5 <= hour < 11:
        return '上午'
    if 11 <= hour < 14:
        return '中午'
    if 14 <= hour < 18:
        return '下午'
    if 18 <= hour < 23:
        return '晚上'
    return '深夜'


def build_embedding_text(content, ts='', feeling='', user_quote=''):
    """构造语境增强向量文本：年月/时段 + 正文 + 当时感受 + 关联原话碎片（零改表，兼容旧纯正文向量）。"""
    body = str(content or '').strip()
    if not body:
        return ''
    parts = []
    ts_s = str(ts or '').strip()
    if ts_s:
        dt = timemark.parse_ts(ts_s)
        if dt is not None:
            parts.append('%d年%02d月 %s' % (dt.year, dt.month, _period_label_from_hour(dt.hour)))
        elif len(ts_s) >= 7:
            parts.append(ts_s[:7])
    parts.append(body)
    feel = str(feeling or '').strip()
    if feel and feel != '（合并概要）':
        parts.append('感受：%s' % feel[:60])
    uq = str(user_quote or '').strip().replace('\n', ' ')
    if uq:
        parts.append('原话：%s' % uq[:80])
    return ' | '.join(parts)


def embedding_coverage(conn, conf):
    """只读统计有效情景记忆的当前模型向量化覆盖率（供 Phase 4.3 状态灯使用）。"""
    model = get_model(conf)
    if not conn:
        return {'embedded': 0, 'total': 0, 'model': model}
    try:
        tot = int(conn.execute(
            "SELECT COUNT(*) FROM episodic_memories WHERE superseded_by IS NULL"
        ).fetchone()[0] or 0)
        emb = int(conn.execute(
            "SELECT COUNT(*) FROM episodic_memories "
            "WHERE superseded_by IS NULL AND embedding IS NOT NULL "
            "AND length(embedding) > 0 AND embed_model=?",
            (model,),
        ).fetchone()[0] or 0)
        return {'embedded': emb, 'total': tot, 'model': model}
    except Exception:
        return {'embedded': 0, 'total': 0, 'model': model}


def _lookup_source_quote(conn, source_ids):
    """从 source_ids 捞取第一条关联用户原话碎片（只读兜底，供旧记忆升级增强向量用）。"""
    if not conn or not source_ids:
        return ''
    s = str(source_ids or '').strip()
    if not s or s.startswith('outing:'):
        return ''
    mids = []
    for tok in s.split(','):
        tok = tok.strip()
        if tok.isdigit():
            mids.append(int(tok))
            if len(mids) >= 4:
                break
    if not mids:
        return ''
    try:
        ph = ','.join('?' for _ in mids)
        row = conn.execute(
            "SELECT content FROM messages WHERE id IN (%s) AND role='user' "
            "ORDER BY id ASC LIMIT 1" % ph,
            mids,
        ).fetchone()
        return str(row['content'] or '').strip()[:80] if row else ''
    except Exception:
        return ''


def backfill_embeddings(conn, conf, batch_size=20, limit=None,
                        force_upgrade=False, on_progress=None, cancel_event=None):
    """显式/低频增量扫描并补齐或升级历史有效 episodic_memories 的语境增强向量（带连续失败熔断）。

    - force_upgrade=False：仅处理 superseded_by IS NULL 且缺失向量或模型名不匹配的条目；
    - force_upgrade=True：全量分批升级所有有效条目的向量为语境增强向量（供手动一键升级按钮调用）。
    返回 {'updated': int, 'skipped': int, 'total': int, 'cancelled': bool}。
    """
    if not conn or not is_enabled(conf):
        return {'updated': 0, 'skipped': 0, 'total': 0, 'cancelled': False}
    if limit is not None and limit <= 0:
        return {'updated': 0, 'skipped': 0, 'total': 0, 'cancelled': False}
    model = get_model(conf)
    if force_upgrade:
        sql = (
            "SELECT id, content, ts, feeling, source_ids FROM episodic_memories "
            "WHERE superseded_by IS NULL ORDER BY id ASC"
        )
        params = []
    else:
        sql = (
            "SELECT id, content, ts, feeling, source_ids FROM episodic_memories "
            "WHERE superseded_by IS NULL "
            "AND (embedding IS NULL OR length(embedding) = 0 OR embed_model != ?) "
            "ORDER BY id ASC"
        )
        params = [model]
    if limit is not None:
        sql += " LIMIT ?"
        params.append(int(limit))
    rows = conn.execute(sql, params).fetchall()
    total = len(rows)
    if not total:
        return {'updated': 0, 'skipped': 0, 'total': 0, 'cancelled': False}

    step = max(1, int(batch_size or 20))
    updated = 0
    skipped = 0
    cancelled = False
    consecutive_failures = 0
    for i in range(0, total, step):
        if cancel_event is not None and cancel_event.is_set():
            cancelled = True
            break
        chunk = rows[i:i + step]
        texts = [
            build_embedding_text(
                r['content'],
                ts=r['ts'] if 'ts' in r.keys() else '',
                feeling=r['feeling'] if 'feeling' in r.keys() else '',
                user_quote=_lookup_source_quote(
                    conn, r['source_ids'] if 'source_ids' in r.keys() else ''),
            )
            for r in chunk
        ]
        vecs = embed_batch(texts, conf)
        batch_ok = 0
        for row, vec in zip(chunk, vecs):
            blob = pack_vector(vec) if vec is not None else b''
            if blob:
                db.set_episodic_embedding(conn, row['id'], blob, model)
                updated += 1
                batch_ok += 1
            else:
                skipped += 1
        if callable(on_progress):
            try:
                on_progress(min(i + len(chunk), total), total, updated, skipped)
            except Exception:
                pass
        if batch_ok == 0:
            consecutive_failures += 1
            if consecutive_failures >= _BACKFILL_CONSECUTIVE_FAIL_LIMIT:
                break
        else:
            consecutive_failures = 0
    return {'updated': updated, 'skipped': skipped, 'total': total, 'cancelled': cancelled}
