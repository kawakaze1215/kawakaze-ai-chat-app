"""检索层：别名展开 + 中文滑窗（停用词精滤）+ FTS（trigram 子串）+ 短词 LIKE 兜底
+ 词法命中覆盖度打分（#6 精度升级）
+ 轻量向量语义路（BLOB 余弦内存缓存 + 短句硬闸 + RRF 融合，#4）
+ 时间×重要度加权 + 本地知识库（data/knowledge/*.md 的段落级检索）。

对外接口固定为 search(conn, query, conf, data_dir=None, before_id=None) -> [dict]。
"""
import math
import os
import re
import threading
from datetime import datetime

try:
    import numpy as _np
except Exception:
    _np = None

from . import db, embed, io_util, timemark


# ---------- 本地知识库 ----------

_PARA_SPLIT_RE = re.compile(r'\n\s*\n')
_TERM_RE = re.compile(r'\w{2,}')
_IN_CHUNK_SIZE = 400
_kb_lock = threading.Lock()
_kb_cache = {'key': None, 'paras': []}


def _load_knowledge(data_dir):
    """读 data/knowledge/*.md，按段落切块缓存（线程安全，单文件编码/I/O 异常不崩检索）。"""
    kdir = os.path.join(data_dir, 'knowledge')
    if not os.path.isdir(kdir):
        return []
    md_files = []
    mtimes = []
    try:
        names = sorted(os.listdir(kdir))
    except OSError:
        return []
    for fn in names:
        if not fn.endswith('.md'):
            continue
        p = os.path.join(kdir, fn)
        try:
            mt = os.path.getmtime(p)
        except OSError:
            continue
        md_files.append((fn, p))
        mtimes.append((fn, mt))
    key = (os.path.abspath(kdir), tuple(mtimes))
    with _kb_lock:
        if _kb_cache['key'] == key:
            return list(_kb_cache['paras'])
    paras = []
    for fn, p in md_files:
        title = fn[:-3]
        try:
            with open(p, encoding='utf-8', errors='replace') as f:
                text = f.read()
        except Exception:
            continue
        for block in _PARA_SPLIT_RE.split(text):
            block = block.strip()
            if len(block) >= 8:
                paras.append({'file': title, 'text': block})
    with _kb_lock:
        _kb_cache['key'] = key
        _kb_cache['paras'] = paras
    return list(paras)


def search_knowledge(data_dir, terms):
    """知识库段落检索：长词加权（≥3字的专有词更有区分度）。"""
    paras = _load_knowledge(data_dir)
    if not paras or not terms:
        return []
    scored = []
    for para in paras:
        score = 0
        for t in terms:
            if t in para['text']:
                # 长词（专有名词）权重高：养蚕学(3字)=3分，科技(2字)=1分
                score += len(t)
        if score:
            scored.append((score, para))
    scored.sort(key=lambda x: -x[0])
    return [p for _, p in scored[:3]]


# 口语尾语气字（2026-11-11）：查询词几乎总带尾巴（"卫戍协议啊"），
# trigram 整串匹配对尾巴零容忍——剥尾后另成一个查询词并入，
# 原词与剥尾词 OR 起来查。剥到 2 字自然走 LIKE 短词路径。
_TAIL_CHARS = '啊呢吧吗哦哇嘛呀哈嘿咯哟啦'

# 方案 #6：中文无分词 2/3-gram 滑窗 + 扩充高频虚词/时间泛词过滤（防 OR 泛命中）
_CN_SEG_RE = re.compile(r'[\u4e00-\u9fff]{4,}')
_CN_STOP = frozenset(
    '的了呢吧吗啊哦嗯唔是在有我你他她它这那就都和跟也还很挺真说想看去来要会能把被让给'
)
_CN_STOP_WORDS = frozenset({
    '今天', '昨天', '明天', '前天', '后天', '刚才', '刚刚', '现在', '目前',
    '早上', '上午', '中午', '下午', '晚上', '深夜', '凌晨', '最近', '以前', '之后', '以后',
    '一下', '一点', '一个', '一些', '这种', '那种', '这个', '那个', '这里', '那里',
    '什么', '怎么', '怎样', '为什么', '哪里', '哪个', '多少', '是不是', '有没有',
    '感觉', '觉得', '好像', '应该', '可能', '大概', '其实', '确实', '反正', '肯定',
    '时候', '东西', '事情', '问题', '地方', '办法', '样子', '意思', '情况',
    '可以', '不能', '不要', '不用', '没有', '已经', '还是', '不过', '但是', '因为',
    '所以', '然后', '就是', '只是', '虽然', '如果', '或者', '而且', '另外', '除了',
    '比较', '有点', '非常', '特别', '一直', '一起', '一样', '自己', '知道', '明白',
    '出来', '起来', '过来', '过去', '下来', '上去', '回来', '回去', '开始', '继续',
    '一下儿', '为什么', '怎么样', '差不多', '不知道',
})
_CN_STOP_WORD_RE = re.compile(
    '|'.join(re.escape(w) for w in sorted(_CN_STOP_WORDS, key=len, reverse=True))
)
_CN_NGRAM_LIMIT = 24


def _strip_tail(word):
    out = []
    w = word
    while len(w) > 2 and w[-1] in _TAIL_CHARS:
        w = w[:-1]
    if len(w) != len(word) and len(w) >= 2:
        out.append(w)
    return out


def _cn_ngrams(text, limit=_CN_NGRAM_LIMIT):
    """对纯中文片段先以高频虚词/时间泛词切段（防止跨词边界产生"天晚/今天晚"等垃圾词），
    再切 2-gram 和 3-gram 滑窗词，并限制单次追加上限避免 SQL 过长。"""
    if not text or limit <= 0:
        return []
    # 先把高频时间/虚词替换成空格边界，彻底消除 "今天晚上" -> "天晚/今天晚/天晚上" 假阳性
    cleaned = _CN_STOP_WORD_RE.sub(' ', text)
    g2 = []
    g3 = []
    seen2 = set()
    seen3 = set()
    for seg in re.findall(r'[\u4e00-\u9fff]{2,}', cleaned):
        n = len(seg)
        for i in range(n - 1):
            w2 = seg[i:i + 2]
            if (w2 not in seen2
                    and w2 not in _CN_STOP_WORDS
                    and not any(c in _CN_STOP for c in w2)):
                seen2.add(w2)
                g2.append(w2)
        for i in range(n - 2):
            w3 = seg[i:i + 3]
            if (w3 not in seen3
                    and w3 not in _CN_STOP_WORDS
                    and not any(c in _CN_STOP for c in w3)):
                seen3.add(w3)
                g3.append(w3)
    if len(g2) + len(g3) <= limit:
        return g2 + g3
    # 超上限时优先保高精度 3-gram，再配 2-gram 召回
    cap3 = min(len(g3), max(limit - len(g2), limit // 2))
    cap2 = min(len(g2), limit - cap3)
    return g3[:cap3] + g2[:cap2]


def _extract_terms(text):
    # \w 覆盖汉字、字母、数字、下划线；取长度 >=2 的段
    return _TERM_RE.findall(text)


def _expand_aliases(text, aliases):
    """双向：查询里有昵称补全称，有全称补昵称。"""
    extra = set()
    for alias, canon in aliases.items():
        if alias in text and canon not in text:
            extra.add(canon)
        if canon in text and alias not in text:
            extra.add(alias)
    return extra


def _query_fts(conn, table, terms):
    """trigram 下 >=3 字词走 FTS；返回命中的 rowid 集合。"""
    if not terms:
        return set()
    expr = ' OR '.join('"%s"' % t.replace('"', '""') for t in terms)
    rows = conn.execute(
        "SELECT rowid FROM %s WHERE %s MATCH ?" % (table, table),
        (expr,)).fetchall()
    return {r[0] for r in rows}


def _escape_like(term):
    """转义 SQL LIKE 通配符 \\、%、_，避免 '__' 等下划线词误扫全表。"""
    return str(term).replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')


def _query_like(conn, sql_base, short_terms):
    """1~2 字短词（V3、EU5 之类）trigram 索引不了，降级 LIKE 扫表（带 ESCAPE '\\'）。"""
    clean_terms = [t for t in (short_terms or []) if t]
    if not clean_terms:
        return set()
    where = ' OR '.join("content LIKE ? ESCAPE '\\'" for _ in clean_terms)
    rows = conn.execute(
        sql_base % where,
        tuple('%' + _escape_like(t) + '%' for t in clean_terms),
    ).fetchall()
    return {r[0] for r in rows}


def _fetch_by_id_chunks(conn, sql_template, id_list, extra_params=(), chunk_size=_IN_CHUNK_SIZE):
    """按 chunk_size 分块执行 WHERE id IN (?, ...) 避免超出 SQLite 变量上限。"""
    out = []
    for i in range(0, len(id_list), chunk_size):
        batch = id_list[i:i + chunk_size]
        ph = ','.join('?' for _ in batch)
        out.extend(conn.execute(sql_template % ph, list(batch) + list(extra_params)).fetchall())
    return out


def _score(row, now, decay_days):
    imp = row['importance'] if 'importance' in row.keys() else 0.5
    # importance >= 0.9 的重大记忆/核心名场面免时间衰减（对齐设计定案）
    if imp >= 0.9:
        return float(imp)
    ts = timemark.parse_ts(row['ts'])
    if ts is not None:
        days = max((now - ts).total_seconds() / 86400.0, 0.0)
    else:
        days = 999.0
    if 'hits' in row.keys():
        try:
            hits = max(0, int(row['hits'] or 0))
        except (TypeError, ValueError):
            hits = 0
    else:
        hits = 0
    effective_decay = max(decay_days, 1) * (1.0 + 0.35 * math.log1p(hits))
    return imp * math.exp(-days / effective_decay)


def _lex_match_score(content, primary_terms, ngram_terms):
    """#6 词法命中覆盖度打分：区分原词/别名（高权）与滑窗词（中低权），
    防止单条无关记忆仅凭 1 个偶然 2-gram 顶掉多词精准命中的老记忆。"""
    if not content:
        return 0.0
    raw = 0.0
    for t in primary_terms:
        if t in content:
            raw += 2.6 if len(t) >= 3 else 1.4
    for t in ngram_terms:
        if t in primary_terms:
            continue
        if t in content:
            raw += 1.2 if len(t) >= 3 else 0.55
    if raw <= 0.0:
        return 0.15
    # 温和对数饱和：多词精准命中显著领先单薄擦边命中
    return math.log(1.0 + raw)


# ---------- #4 轻量向量内存缓存（线程安全 + 写版本号精准失效 + NumPy 矩阵加速） ----------

_vec_lock = threading.Lock()
_vec_cache = {'key': None, 'items': [], 'matrix': None, 'dim': 0}


def invalidate_vector_cache():
    """供单测或外部写入后按需清缓存。"""
    with _vec_lock:
        _vec_cache['key'] = None
        _vec_cache['items'] = []
        _vec_cache['matrix'] = None
        _vec_cache['dim'] = 0


def _build_vec_matrix(items):
    """检测有 numpy 且维度一致时拼成 float32 (N x D) 矩阵，否则返回 (None, 0)。"""
    if _np is None or not items:
        return None, 0
    dim = len(items[0][0])
    if dim <= 0:
        return None, 0
    if any(len(v) != dim for v, _row in items):
        return None, 0
    try:
        mat = _np.asarray([v for v, _row in items], dtype=_np.float32)
        if mat.ndim == 2 and mat.shape == (len(items), dim):
            return mat, dim
    except Exception:
        pass
    return None, 0


def _load_cached_vectors(conn, model_name):
    """按 (db_path, model_name, write_version, count, max_id) 缓存已解包的 float32 向量及可选 NumPy 矩阵。"""
    try:
        stat = conn.execute(
            "SELECT COUNT(*), COALESCE(MAX(id), 0) FROM episodic_memories "
            "WHERE superseded_by IS NULL AND embedding IS NOT NULL "
            "AND length(embedding) > 0 AND embed_model=?",
            (model_name,),
        ).fetchone()
    except Exception:
        return [], None, 0
    cnt = int(stat[0]) if stat else 0
    max_id = int(stat[1]) if stat else 0
    if cnt <= 0:
        return [], None, 0
    cache_key = (db.get_db_path(conn), model_name, db.get_write_version(), cnt, max_id)
    with _vec_lock:
        if _vec_cache['key'] == cache_key:
            return list(_vec_cache['items']), _vec_cache['matrix'], _vec_cache['dim']
    rows = db.episodic_embeddings(conn, model_name)
    items = []
    for row in rows:
        v = embed.unpack_vector(row['embedding'])
        if v:
            items.append((v, row))
    matrix, dim = _build_vec_matrix(items)
    with _vec_lock:
        _vec_cache['key'] = cache_key
        _vec_cache['items'] = items
        _vec_cache['matrix'] = matrix
        _vec_cache['dim'] = dim
    return list(items), matrix, dim


def search_knowledge_for_query(data_dir, query, conf=None):
    """纯本地知识库段落检索（不碰 SQLite、不碰网络），供并发路由前快速获取本地知识命中。"""
    if not data_dir or not query:
        return []
    aliases = (conf or {}).get('aliases', {})
    primary_terms = set(_extract_terms(query)) | _expand_aliases(query, aliases)
    for t in list(primary_terms):
        primary_terms.update(_strip_tail(t))
    ngram_terms = set(_cn_ngrams(query))
    return search_knowledge(data_dir, list(primary_terms | ngram_terms))


def _search_vector(conn, query, conf, min_sim, top_n,
                   query_vec=None, query_vec_provided=False):
    """语义向量路：短句跳过 + 内存缓存扫描（支持复用外部预计算 query_vec，避免重复请求 Embedding）。"""
    if not conn or not embed.is_enabled(conf):
        return []
    if not query_vec_provided and not embed.should_embed_query(query):
        return []
    try:
        model_name = embed.get_model(conf)
        items, matrix, dim = _load_cached_vectors(conn, model_name)
        if not items:
            return []
        q_vec = query_vec if query_vec_provided else embed.embed_text(query, conf)
        if not q_vec:
            return []
        scored = []
        if _np is not None and matrix is not None and len(q_vec) == dim:
            q_arr = _np.asarray(q_vec, dtype=_np.float32)
            sims = matrix @ q_arr
            for idx, sim_val in enumerate(sims.tolist()):
                if sim_val >= min_sim:
                    scored.append((float(sim_val), items[idx][1]))
        else:
            for v, row in items:
                sim = embed.dot(q_vec, v)
                if sim >= min_sim:
                    scored.append((sim, row))
        scored.sort(key=lambda p: p[0], reverse=True)
        return scored[:top_n]
    except Exception:
        return []


def search(conn, query, conf, data_dir=None, before_id=None,
           query_vec=None, query_vec_provided=False):
    """返回按权重排序的条目：episodic 记忆优先，附带旧对话原文与知识库段落。

    before_id（2026-11-11 加，修"卫戍协议没听过"案例）：主对话传入
    fresh 窗口最老一条的 id——旧对话原文只捞**已滚出上下文窗口**
    的消息（id < before_id），窗口内的本来就在对话里，再注入=重复。
    旧对话查询同时放开 distilled=1 过滤（原过滤造成信息断层）。
    """
    query = query or ''
    conf = conf or {}
    aliases = conf.get('aliases', {})
    r = conf.get('retrieve', {}) or {}
    top_k = r.get('top_k', 6)
    decay = r.get('decay_days', 30)
    vector_min_sim = float(r.get('vector_min_sim', 0.30))
    vector_top_k = max(1, int(r.get('vector_top_k', 20)))
    rrf_k = float(r.get('rrf_k', 60))
    w_lex = float(r.get('w_lex', 1.0))
    w_vec = float(r.get('w_vec', 1.2))

    primary_terms = set(_extract_terms(query)) | _expand_aliases(query, aliases)
    for t in list(primary_terms):
        primary_terms.update(_strip_tail(t))  # 带语气尾巴的另查剥尾词
    ngram_terms = set(_cn_ngrams(query))      # #6 中文长句 2/3-gram 滑窗（已滤高频泛词）
    terms = primary_terms | ngram_terms

    long_terms = sorted(t for t in terms if len(t) >= 3)
    short_terms = sorted(t for t in terms if len(t) == 2)

    epi_ids = _query_fts(conn, 'episodic_fts', long_terms) if conn else set()
    if conn:
        epi_ids |= _query_like(
            conn, "SELECT id FROM episodic_memories WHERE %s", short_terms)
    msg_ids = _query_fts(conn, 'messages_fts', long_terms) if conn else set()
    if conn:
        msg_ids |= _query_like(
            conn, "SELECT id FROM messages WHERE %s", short_terms)

    now = datetime.now()
    lex_ranked = []
    if epi_ids:
        id_list = sorted(int(i) for i in epi_ids)
        rows = _fetch_by_id_chunks(
            conn,
            "SELECT * FROM episodic_memories WHERE id IN (%s) AND superseded_by IS NULL",
            id_list,
        )
        scored_lex = []
        for x in rows:
            time_imp = _score(x, now, decay)
            match_sc = _lex_match_score(x['content'], primary_terms, ngram_terms)
            combined = match_sc * (0.50 + 0.50 * time_imp)
            scored_lex.append((combined, time_imp, x))
        scored_lex.sort(key=lambda p: p[0], reverse=True)
        lex_ranked = [(c, x, ti) for c, ti, x in scored_lex]

    vec_ranked = _search_vector(
        conn, query, conf, vector_min_sim, vector_top_k,
        query_vec=query_vec, query_vec_provided=query_vec_provided,
    )

    results = []
    if vec_ranked:
        # #4 RRF 融合：词法候选集 ∪ 语义候选集，乘以温和时间×重要度调节因子
        rank_lex = {}
        row_map = {}
        lex_time_imp = {}
        for idx, (_sc, x, ti) in enumerate(lex_ranked, 1):
            eid = x['id']
            rank_lex[eid] = idx
            row_map[eid] = x
            lex_time_imp[eid] = ti
        rank_vec = {}
        for idx, (_, x) in enumerate(vec_ranked, 1):
            eid = x['id']
            rank_vec[eid] = idx
            if eid not in row_map:
                row_map[eid] = x
        fused = []
        for eid, x in row_map.items():
            rrf = 0.0
            if eid in rank_lex:
                rrf += w_lex / (rrf_k + rank_lex[eid])
            if eid in rank_vec:
                rrf += w_vec / (rrf_k + rank_vec[eid])
            time_imp = lex_time_imp[eid] if eid in lex_time_imp else _score(x, now, decay)
            final_sc = rrf * (0.5 + 0.5 * time_imp)
            fused.append((final_sc, x))
        fused.sort(key=lambda p: p[0], reverse=True)
        scored = fused[:top_k]
    else:
        # 向量未启用/失败/无命中：走 #6 相关性+时间重要度排序
        scored = [(sc, x) for sc, x, _ti in lex_ranked[:top_k]]

    if scored:
        results = [{'type': 'memory', 'id': x['id'], 'ts': x['ts'],
                    'text': x['content'],
                    'importance': float(x['importance'] if x['importance'] is not None else 0.5),
                    'hits': int(x['hits'] or 0),
                    'feeling': x['feeling'], 'confused': x['confused'],
                    'pinned': int(x['pinned'] or 0) if 'pinned' in x.keys() else 0,
                    'score': round(sc, 4)} for sc, x in scored]

    old_msgs = []
    if msg_ids:
        # 先捞最多 30 条近期候选（分块防超出 SQLite 参数上限），再按词法命中度 + 近因取 Top 3
        mid_list = sorted(int(i) for i in msg_ids)
        if before_id is not None:
            mrows = _fetch_by_id_chunks(
                conn,
                "SELECT * FROM messages WHERE id IN (%s) AND id < ?",
                mid_list,
                extra_params=(before_id,),
            )
        else:
            mrows = _fetch_by_id_chunks(
                conn,
                "SELECT * FROM messages WHERE id IN (%s)",
                mid_list,
            )
        mrows.sort(key=lambda r: r['id'], reverse=True)
        mrows = mrows[:30]
        ranked_msgs = []
        for rank_i, m in enumerate(mrows):
            msc = _lex_match_score(m['content'], primary_terms, ngram_terms)
            recency = 1.0 - rank_i * 0.015
            ranked_msgs.append((msc * recency, m['id'], m))
        ranked_msgs.sort(key=lambda p: (p[0], p[1]), reverse=True)
        old_msgs = [{'type': 'old_chat', 'ts': m['ts'], 'score': round(sc, 3),
                     'text': '%s: %s' % (m['role'], m['content']),
                     'id': m['id']}
                    for sc, _mid, m in ranked_msgs[:3]]

    kb_hits = []
    if data_dir:
        # 知识库检索用原始词+别名展开词（EU5/维多利亚3 等专有词直接命中）
        for para in search_knowledge(data_dir, list(primary_terms | ngram_terms)):
            kb_hits.append({'type': 'knowledge', 'ts': '', 'score': 0.0,
                            'text': para['text']})
    return results + old_msgs + kb_hits


# ---------- Phase 3.2：受控两步有界二次补查（Two-Read Controller） ----------

_GREETING_ONLY_RE = re.compile(
    r'^(?:早安|晚安|早上好|晚上好|午安|中午好|下午好|早啊|晚安啦|晚安咯|早|睡了|我去睡了|'
    r'在吗|在不在|你好|嗨|哈喽|hello|hi|hey|ok|okay|好的|好呀|好滴|好嘞|好|行|可以|收到|'
    r'嗯|嗯嗯|哦|哦哦|啊|哈哈|哈哈哈|哈哈哈哈|嘿嘿|谢谢|谢了|多谢|拜拜|88|6|666|牛|'
    r'笑死|绷不住|没啥|没事|算了|随便)+$',
    re.I,
)
_LOOKUP_CUE_RE = re.compile(
    r'上次|之前|以前|那天|那次|那会儿|那时候|上个月|上周|前几天|前阵子|去年|上回|'
    r'记得|记不记得|还记得|忘了|忘没忘|后来咋样|后来怎么|具体说了|原话|当时|聊过|提过|说过|约了|约定'
)
_LOOKUP_QUESTION_RE = re.compile(r'[?？]|什么|啥|哪|怎么|咋样|多少|为什么|几点|周几|几号')
_YMD_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')
_LOOKUP_MEANINGFUL_RE = re.compile(r'[0-9A-Za-z\u4e00-\u9fff]')


def follow_up_lookup_enabled(conf):
    """[retrieve] follow_up_lookup 扁平开关（默认开启）。"""
    r = (conf or {}).get('retrieve') or {}
    val = r.get('follow_up_lookup', True)
    return bool(val)


def should_trigger_follow_up(user_text, initial_hits, conf,
                             route_memory_lookup=False):
    """精准触发门控：跳过极短寒暄；仅在命中显式回忆线索（_LOOKUP_CUE_RE）
    或并发前置路由判定 need_memory_lookup == True 时进入二次补查，避免误伤日常闲聊。"""
    if not follow_up_lookup_enabled(conf):
        return False, 'disabled'
    raw = str(user_text or '').strip()
    if not raw:
        return False, 'empty'
    chars = ''.join(_LOOKUP_MEANINGFUL_RE.findall(raw))
    if len(chars) < 3 or _GREETING_ONLY_RE.fullmatch(chars):
        return False, 'greeting'
    if _LOOKUP_CUE_RE.search(raw):
        return True, 'memory_cue'
    if route_memory_lookup:
        return True, 'route_memory_lookup'
    return False, 'no_cue'


def temporal_lookup(conn, start_date, end_date, before_id=None, limit=12):
    """按日期区间 [start_date, end_date] 查情景记忆与历史原话（硬上限 <= 12 条）。"""
    if not conn:
        return []
    sd = str(start_date or '').strip()[:10]
    ed = str(end_date or '').strip()[:10]
    if not _YMD_RE.match(sd) or not _YMD_RE.match(ed):
        return []
    if sd > ed:
        sd, ed = ed, sd
    cap = min(max(1, int(limit or 12)), 12)
    start_ts = sd + ' 00:00:00'
    end_ts = ed + ' 23:59:59'

    out = []
    try:
        epi_rows = conn.execute(
            "SELECT id, ts, content, importance, hits, feeling, confused, pinned "
            "FROM episodic_memories "
            "WHERE superseded_by IS NULL AND ts >= ? AND ts <= ? "
            "ORDER BY importance DESC, ts DESC LIMIT ?",
            (start_ts, end_ts, cap),
        ).fetchall()
        for x in epi_rows:
            out.append({
                'type': 'memory',
                'id': x['id'],
                'ts': str(x['ts'] or ''),
                'text': str(x['content'] or ''),
                'importance': float(x['importance'] if x['importance'] is not None else 0.5),
                'hits': int(x['hits'] or 0),
                'feeling': str(x['feeling'] or ''),
                'confused': int(x['confused'] or 0),
                'pinned': int(x['pinned'] or 0) if 'pinned' in x.keys() else 0,
                'source': 'temporal_lookup',
            })
    except Exception:
        pass

    rem = cap - len(out)
    if rem > 0:
        msg_cap = min(rem, 4)
        try:
            if before_id is not None:
                mrows = conn.execute(
                    "SELECT id, ts, role, content FROM messages "
                    "WHERE ts >= ? AND ts <= ? AND id < ? "
                    "ORDER BY id DESC LIMIT ?",
                    (start_ts, end_ts, int(before_id), msg_cap),
                ).fetchall()
            else:
                mrows = conn.execute(
                    "SELECT id, ts, role, content FROM messages "
                    "WHERE ts >= ? AND ts <= ? ORDER BY id DESC LIMIT ?",
                    (start_ts, end_ts, msg_cap),
                ).fetchall()
            for m in reversed(mrows):
                who = '他' if m['role'] == 'user' else '她'
                out.append({
                    'type': 'old_chat',
                    'id': m['id'],
                    'ts': str(m['ts'] or ''),
                    'text': '%s：%s' % (who, str(m['content'] or '').replace('\n', ' ')[:120]),
                    'source': 'temporal_lookup',
                })
        except Exception:
            pass
    return out[:cap]


def expand_episodic_context(conn, epi_ids, seen_epi_ids, before_id=None, radius=2, max_expand=3):
    """按白名单 seen_epi_ids 展开命中情景记忆的 source_ids 原始对话及前后各 radius 轮原话（最多 3 条）。"""
    if not conn or not epi_ids or not seen_epi_ids:
        return []
    whitelist = {int(x) for x in seen_epi_ids if not isinstance(x, bool)}
    picked = []
    for raw in epi_ids:
        if isinstance(raw, bool):
            continue
        try:
            eid = int(raw)
        except (TypeError, ValueError):
            continue
        if eid in whitelist and eid not in picked:
            picked.append(eid)
        if len(picked) >= min(max(1, int(max_expand or 3)), 3):
            break
    if not picked:
        return []

    rad = max(0, min(int(radius if radius is not None else 2), 4))
    snippets = []
    for eid in picked:
        try:
            erow = conn.execute(
                "SELECT id, ts, content, source_ids FROM episodic_memories "
                "WHERE id=? AND superseded_by IS NULL",
                (eid,),
            ).fetchone()
            if not erow:
                continue
            sids_raw = str(erow['source_ids'] or '').strip()
            if not sids_raw or sids_raw.startswith('outing:'):
                continue
            mids = [int(tok.strip()) for tok in sids_raw.split(',') if tok.strip().isdigit()]
            if not mids:
                continue
            ph = ','.join('?' for _ in mids)
            anchor_rows = conn.execute(
                "SELECT id, session_id, ts FROM messages WHERE id IN (%s) ORDER BY id ASC" % ph,
                mids,
            ).fetchall()
            if not anchor_rows:
                continue
            sid = anchor_rows[0]['session_id']
            sess_rows = conn.execute(
                "SELECT id, ts, role, content FROM messages WHERE session_id=? ORDER BY id ASC",
                (sid,),
            ).fetchall()
            anchor_set = set(mids)
            idxs = [i for i, r in enumerate(sess_rows) if r['id'] in anchor_set]
            if not idxs:
                continue
            lo_i = max(0, min(idxs) - rad)
            hi_i = min(len(sess_rows) - 1, max(idxs) + rad)
            lines = []
            for r in sess_rows[lo_i:hi_i + 1]:
                if before_id is not None and r['id'] >= int(before_id):
                    continue
                who = '他' if r['role'] == 'user' else '她'
                txt = str(r['content'] or '').replace('\n', ' ').strip()[:120]
                if txt:
                    lines.append('%s：%s' % (who, txt))
            if lines:
                snippets.append({
                    'epi_id': eid,
                    'session_id': sid,
                    'ts': str(erow['ts'] or '')[:10],
                    'lines': lines,
                    'text': '[原话展开 #%d (%s)] %s' % (eid, str(erow['ts'] or '')[:10], ' / '.join(lines)),
                })
        except Exception:
            continue
    return snippets


def run_follow_up_lookup(conn, client, user_text, initial_hits, conf,
                         before_id=None, now=None, max_steps=2, timeout=6,
                         route_memory_lookup=False):
    """受控两步有界二次补查规划器：
    - 硬上限 max_steps <= 2，非 thinking + 短超时；
    - 仅允许 finish / temporal(<=12) / expand(白名单 seen_epi_ids, <=3)；
    - 查询签名去重防原地打转；任何超时/异常静默 break 保底。
    """
    result = {
        'triggered': False,
        'reason': '',
        'steps': [],
        'extra_memories': [],
        'extra_snippets': [],
    }
    if not conn or not client or not hasattr(client, '_post'):
        return result
    should, reason = should_trigger_follow_up(
        user_text, initial_hits, conf,
        route_memory_lookup=route_memory_lookup,
    )
    if not should:
        result['reason'] = reason
        return result

    result['triggered'] = True
    result['reason'] = reason
    now_dt = now or datetime.now()
    step_limit = min(max(1, int(max_steps or 2)), 2)

    seen_epi_ids = {
        int(h['id']) for h in (initial_hits or [])
        if isinstance(h, dict) and h.get('type') == 'memory'
        and h.get('id') is not None and not isinstance(h.get('id'), bool)
    }
    existing_mem_ids = set(seen_epi_ids)
    existing_msg_ids = {
        int(h['id']) for h in (initial_hits or [])
        if isinstance(h, dict) and h.get('type') == 'old_chat'
        and h.get('id') is not None and not isinstance(h.get('id'), bool)
    }
    seen_queries = set()

    def _summarize_initial():
        lines = []
        for h in (initial_hits or []):
            if not isinstance(h, dict):
                continue
            if h.get('type') == 'memory':
                lines.append('#%s [%s] %s' % (
                    h.get('id'), str(h.get('ts') or '')[:10], str(h.get('text') or '')[:70]))
            elif h.get('type') == 'old_chat':
                lines.append('[旧话 %s] %s' % (
                    str(h.get('ts') or '')[:10], str(h.get('text') or '')[:60]))
        return '\n'.join(lines[:10]) or '（初筛未命中记忆）'

    sys_prompt = (
        '你是江风记忆系统的轻量二次补查控制器（只做检索决策，不写对话回复）。\n'
        '根据当前日期、用户本轮发言与初筛命中的记忆，判断是否需要补查更多细节：\n'
        '- 若初筛已足够回答，或本轮无需翻旧账，立刻返回 {"action":"finish"}\n'
        '- 若用户提到明确或大致时间段（如上周/上个月/某天）且初筛没捞全，返回 '
        '{"action":"temporal","start_date":"YYYY-MM-DD","end_date":"YYYY-MM-DD"}\n'
        '- 若初筛已命中某几条记忆（只能选初筛列表里真实存在的 #id，最多3个）但需要看当时原话上下文，返回 '
        '{"action":"expand","ids":[12,34]}\n'
        '严格只输出一个 JSON 对象，不要多余文字。'
    )
    model_name = getattr(client, 'chat_model', '') or ''
    extra_notes = []

    for step_i in range(1, step_limit + 1):
        user_msg = (
            '今天是：%s\n'
            '用户本轮说：%s\n'
            '初筛已命中记忆：\n%s\n'
            '%s'
            '当前是第 %d/%d 步，请输出下一步 JSON 动作。'
        ) % (
            now_dt.strftime('%Y-%m-%d'),
            str(user_text or '')[:300],
            _summarize_initial(),
            ('已完成补查记录：\n' + '\n'.join(extra_notes) + '\n') if extra_notes else '',
            step_i,
            step_limit,
        )
        try:
            raw = client._post({
                'messages': [
                    {'role': 'system', 'content': sys_prompt},
                    {'role': 'user', 'content': user_msg},
                ],
                'temperature': 0.1,
                'max_tokens': 160,
                'response_format': {'type': 'json_object'},
                'thinking': {'type': 'disabled'},
            }, model_name, timeout=timeout, retry=0)
        except Exception:
            break
        if not raw:
            break
        data = io_util.extract_json_obj(raw)
        if not isinstance(data, dict):
            break
        act = str(data.get('action') or '').strip().lower()
        if act == 'finish':
            result['steps'].append({'step': step_i, 'action': 'finish'})
            break
        if act == 'temporal':
            sd = str(data.get('start_date') or '').strip()[:10]
            ed = str(data.get('end_date') or '').strip()[:10]
            if not _YMD_RE.match(sd) or not _YMD_RE.match(ed):
                break
            if sd > ed:
                sd, ed = ed, sd
            sig = ('temporal', sd, ed)
            if sig in seen_queries:
                break
            seen_queries.add(sig)
            found = temporal_lookup(conn, sd, ed, before_id=before_id, limit=12)
            added = 0
            for item in found:
                if item.get('type') == 'memory' and item.get('id') not in existing_mem_ids:
                    existing_mem_ids.add(item['id'])
                    result['extra_memories'].append(item)
                    added += 1
                elif item.get('type') == 'old_chat' and item.get('id') not in existing_msg_ids:
                    existing_msg_ids.add(item['id'])
                    result['extra_memories'].append(item)
                    added += 1
            result['steps'].append({
                'step': step_i, 'action': 'temporal',
                'start_date': sd, 'end_date': ed, 'found': len(found), 'added': added,
            })
            extra_notes.append('temporal(%s~%s): 新增 %d 条' % (sd, ed, added))
        elif act == 'expand':
            raw_ids = data.get('ids')
            if not isinstance(raw_ids, list):
                break
            valid_ids = []
            for x in raw_ids:
                if isinstance(x, bool):
                    continue
                try:
                    eid = int(x)
                except (TypeError, ValueError):
                    continue
                if eid in seen_epi_ids and eid not in valid_ids:
                    valid_ids.append(eid)
                if len(valid_ids) >= 3:
                    break
            if not valid_ids:
                break
            sig = ('expand', tuple(sorted(valid_ids)))
            if sig in seen_queries:
                break
            seen_queries.add(sig)
            snips = expand_episodic_context(
                conn, valid_ids, seen_epi_ids, before_id=before_id, radius=2, max_expand=3)
            result['extra_snippets'].extend(snips)
            result['steps'].append({
                'step': step_i, 'action': 'expand',
                'ids': valid_ids, 'snippets': len(snips),
            })
            extra_notes.append('expand(%s): 展开 %d 段原话' % (valid_ids, len(snips)))
        else:
            break

    return result
