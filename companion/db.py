"""建库与基础读写。DDL 与《陪伴应用表结构定稿.md》一致。

分词器：SQLite >= 3.34 用 trigram（任意 >=3 字子串可命中），
更旧则退回 unicode61（损失子串能力，别名层与 LIKE 兜底不受影响）。

连接为自动提交模式（isolation_level=None），单条语句即写即落；
多语句原子写由调用方显式 BEGIN/COMMIT（见 distill.run_for_session）。
"""
import contextlib
import os
import sqlite3
import threading

_WRITE_VER_LOCK = threading.Lock()
_WRITE_VER = 0
_IN_CHUNK_SIZE = 400


def get_write_version():
    """返回全局单调递增的情景记忆写版本号，供检索缓存精准失效。"""
    with _WRITE_VER_LOCK:
        return _WRITE_VER


def bump_write_version():
    """在 episodic_memories 发生写入/更新后递增写版本号。"""
    global _WRITE_VER
    with _WRITE_VER_LOCK:
        _WRITE_VER += 1
        return _WRITE_VER


def get_db_path(conn):
    """获取连接对应的主数据库规范路径（内存库按连接标识区分）。"""
    try:
        for row in conn.execute("PRAGMA database_list").fetchall():
            name = row[1] if not isinstance(row, sqlite3.Row) else row['name']
            fpath = row[2] if not isinstance(row, sqlite3.Row) else row['file']
            if name == 'main':
                if fpath:
                    return os.path.normcase(os.path.abspath(fpath))
                return f':memory:{id(conn)}'
    except Exception:
        pass
    return f':conn:{id(conn)}'


_DDL = """
CREATE TABLE IF NOT EXISTS messages (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    role        TEXT    NOT NULL CHECK (role IN ('user', 'assistant')),
    content     TEXT    NOT NULL,
    emotion     TEXT,
    ts          TEXT    NOT NULL DEFAULT (datetime('now', 'localtime')),
    session_id  INTEGER NOT NULL,
    distilled   INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_messages_session   ON messages(session_id, id);
CREATE INDEX IF NOT EXISTS idx_messages_ts        ON messages(ts);
CREATE INDEX IF NOT EXISTS idx_messages_distilled ON messages(distilled, session_id);
CREATE INDEX IF NOT EXISTS idx_messages_role_id   ON messages(role, id DESC);

CREATE TABLE IF NOT EXISTS episodic_memories (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    content     TEXT    NOT NULL,
    ts          TEXT    NOT NULL,
    importance  REAL    NOT NULL DEFAULT 0.5 CHECK (importance BETWEEN 0.0 AND 1.0),
    hits        INTEGER NOT NULL DEFAULT 0,
    last_hit_ts TEXT,
    created_at  TEXT    NOT NULL DEFAULT (datetime('now', 'localtime')),
    source_ids  TEXT    NOT NULL DEFAULT '',
    feeling     TEXT    NOT NULL DEFAULT '',   -- 她当时的感受（蒸馏产出）
    confused    INTEGER NOT NULL DEFAULT 0,    -- 与新信息矛盾，存有疑惑
    superseded_by INTEGER,                     -- 被合并淡化的 low 条指向新条
    embedding   BLOB,                          -- L2 归一化 float32 向量
    embed_model TEXT    NOT NULL DEFAULT ''    -- 产出该向量的模型名
);
CREATE INDEX IF NOT EXISTS idx_epi_ts  ON episodic_memories(ts);
CREATE INDEX IF NOT EXISTS idx_epi_imp ON episodic_memories(importance DESC);

CREATE TABLE IF NOT EXISTS profile_facts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    key         TEXT    NOT NULL,
    value       TEXT    NOT NULL,
    confidence  REAL    NOT NULL DEFAULT 0.6 CHECK (confidence BETWEEN 0.0 AND 1.0),
    updated_at  TEXT    NOT NULL DEFAULT (datetime('now', 'localtime')),
    UNIQUE(key)
);

CREATE TABLE IF NOT EXISTS profile_revisions (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    key             TEXT    NOT NULL,
    old_value       TEXT,
    old_confidence  REAL,
    new_value       TEXT,
    new_confidence  REAL,
    op              TEXT    NOT NULL,
    source_quote    TEXT    NOT NULL DEFAULT '',
    changed_at      TEXT    NOT NULL DEFAULT (datetime('now', 'localtime'))
);
CREATE INDEX IF NOT EXISTS idx_profile_rev_key_id
    ON profile_revisions(key, id DESC);

CREATE TABLE IF NOT EXISTS upcoming_events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    event       TEXT    NOT NULL,
    target_date TEXT    NOT NULL,
    kind        TEXT    NOT NULL DEFAULT 'event',
    source_ids  TEXT    NOT NULL DEFAULT '',
    reminded    INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT    NOT NULL DEFAULT (datetime('now', 'localtime'))
);
CREATE INDEX IF NOT EXISTS idx_upcoming_date_rem
    ON upcoming_events(target_date, reminded);
"""

_FTS_DDL = """
CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
    content, content='messages', content_rowid='id', tokenize='%s'
);
CREATE TRIGGER IF NOT EXISTS messages_ai AFTER INSERT ON messages BEGIN
    INSERT INTO messages_fts(rowid, content) VALUES (new.id, new.content);
END;
CREATE TRIGGER IF NOT EXISTS messages_ad AFTER DELETE ON messages BEGIN
    INSERT INTO messages_fts(messages_fts, rowid, content) VALUES ('delete', old.id, old.content);
END;
CREATE TRIGGER IF NOT EXISTS messages_au AFTER UPDATE OF content ON messages BEGIN
    INSERT INTO messages_fts(messages_fts, rowid, content) VALUES ('delete', old.id, old.content);
    INSERT INTO messages_fts(rowid, content) VALUES (new.id, new.content);
END;

CREATE VIRTUAL TABLE IF NOT EXISTS episodic_fts USING fts5(
    content, content='episodic_memories', content_rowid='id', tokenize='%s'
);
CREATE TRIGGER IF NOT EXISTS epi_ai AFTER INSERT ON episodic_memories BEGIN
    INSERT INTO episodic_fts(rowid, content) VALUES (new.id, new.content);
END;
CREATE TRIGGER IF NOT EXISTS epi_ad AFTER DELETE ON episodic_memories BEGIN
    INSERT INTO episodic_fts(episodic_fts, rowid, content) VALUES ('delete', old.id, old.content);
END;
CREATE TRIGGER IF NOT EXISTS epi_au AFTER UPDATE OF content ON episodic_memories BEGIN
    INSERT INTO episodic_fts(episodic_fts, rowid, content) VALUES ('delete', old.id, old.content);
    INSERT INTO episodic_fts(rowid, content) VALUES (new.id, new.content);
END;
"""


def _tokenizer():
    return 'trigram' if sqlite3.sqlite_version_info >= (3, 34, 0) else 'unicode61'


def connect(db_path):
    d = os.path.dirname(db_path)
    if d:
        os.makedirs(d, exist_ok=True)
    # check_same_thread=False：UI 版里数据库统一在后台线程访问，
    # 单工作线程串行使用，不会并发
    conn = sqlite3.connect(db_path, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = NORMAL")
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


@contextlib.contextmanager
def open_readonly(db_path, timeout=3.0):
    """短生命周期只读 SQLite 连接上下文管理器；finally 显式 close() 立即释放句柄，不阻塞 WAL 检查点。"""
    conn = sqlite3.connect(db_path, isolation_level=None, timeout=timeout)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only = ON")
        conn.execute("PRAGMA busy_timeout = %d" % max(500, int(float(timeout) * 1000)))
        yield conn
    finally:
        try:
            conn.close()
        except Exception:
            pass


def init_db(conn):
    conn.executescript(_DDL)
    # 旧库升级：仅忽略已知的幂等迁移错误（duplicate column / already exists），绝不吞噬锁库/只读/I/O 错误
    for col, ddl in (
            ('feeling', "ALTER TABLE episodic_memories ADD COLUMN feeling "
                        "TEXT NOT NULL DEFAULT ''"),
            ('confused', "ALTER TABLE episodic_memories ADD COLUMN confused "
                         "INTEGER NOT NULL DEFAULT 0"),
            ('superseded_by', "ALTER TABLE episodic_memories ADD COLUMN "
                              "superseded_by INTEGER"),
            ('embedding', "ALTER TABLE episodic_memories ADD COLUMN "
                          "embedding BLOB"),
            ('embed_model', "ALTER TABLE episodic_memories ADD COLUMN "
                            "embed_model TEXT NOT NULL DEFAULT ''"),
            ('source', "ALTER TABLE episodic_memories ADD COLUMN "
                       "source TEXT NOT NULL DEFAULT ''"),
            ('category', "ALTER TABLE episodic_memories ADD COLUMN "
                         "category TEXT NOT NULL DEFAULT ''"),
            ('pinned', "ALTER TABLE episodic_memories ADD COLUMN "
                       "pinned INTEGER NOT NULL DEFAULT 0")):
        try:
            conn.execute(ddl)
        except sqlite3.OperationalError as exc:
            msg = str(exc).lower()
            if 'duplicate column' in msg or 'already exists' in msg:
                continue
            raise

    had_epi_au = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='trigger' AND name='epi_au'"
    ).fetchone() is not None
    tok = _tokenizer()
    conn.executescript(_FTS_DDL % (tok, tok))
    if not had_epi_au:
        has_rows = conn.execute("SELECT 1 FROM episodic_memories LIMIT 1").fetchone()
        if has_rows:
            conn.execute("INSERT INTO episodic_fts(episodic_fts) VALUES('rebuild')")

    # 唯一索引与历史去重：包在同一显式事务中，按 importance DESC, hits DESC, id DESC 保留最优记录
    has_uniq = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='index' "
        "AND name='idx_epi_content_uniq'").fetchone()
    if not has_uniq:
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute(
                "DELETE FROM episodic_memories WHERE id NOT IN ("
                "  SELECT id FROM ("
                "    SELECT id, ROW_NUMBER() OVER ("
                "      PARTITION BY content "
                "      ORDER BY importance DESC, hits DESC, id DESC"
                "    ) AS rn FROM episodic_memories"
                "  ) WHERE rn = 1"
                ")"
            )
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_epi_content_uniq "
                "ON episodic_memories(content)"
            )
            conn.execute("COMMIT")
            bump_write_version()
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
    return tok


# ---------- messages ----------

def next_session_id(conn):
    row = conn.execute("SELECT MAX(session_id) AS m FROM messages").fetchone()
    return (row['m'] or 0) + 1


def add_message(conn, role, content, session_id, emotion=None):
    cur = conn.execute(
        "INSERT INTO messages(role, content, emotion, session_id) VALUES(?,?,?,?)",
        (role, content, emotion, session_id))
    return cur.lastrowid


def recent_messages(conn, k):
    rows = conn.execute(
        "SELECT * FROM messages ORDER BY id DESC LIMIT ?", (k,)).fetchall()
    return rows[::-1]


def session_turns(conn, session_id):
    row = conn.execute(
        "SELECT COUNT(*) AS c FROM messages WHERE session_id=? AND distilled=0",
        (session_id,)).fetchone()
    return row['c']


def undistilled_sessions(conn):
    return [r['session_id'] for r in conn.execute(
        "SELECT DISTINCT session_id FROM messages WHERE distilled=0 "
        "ORDER BY session_id")]


def session_messages(conn, session_id, only_undistilled=True):
    q = "SELECT * FROM messages WHERE session_id=?"
    if only_undistilled:
        q += " AND distilled=0"
    q += " ORDER BY id"
    return conn.execute(q, (session_id,)).fetchall()


def mark_distilled(conn, session_id, msg_ids=None):
    """将指定会话消息标为已蒸馏；传入 msg_ids 时仅精确标记该批消息（不误标并发新消息）。"""
    if msg_ids is not None:
        clean = []
        seen = set()
        for raw in msg_ids:
            if type(raw) is int and raw > 0 and raw not in seen:
                seen.add(raw)
                clean.append(raw)
        if not clean:
            return
        for i in range(0, len(clean), _IN_CHUNK_SIZE):
            batch = clean[i:i + _IN_CHUNK_SIZE]
            ph = ','.join('?' for _ in batch)
            conn.execute(
                "UPDATE messages SET distilled=1 "
                "WHERE session_id=? AND id IN (%s) AND distilled=0" % ph,
                [session_id] + batch)
        return
    conn.execute(
        "UPDATE messages SET distilled=1 WHERE session_id=? AND distilled=0",
        (session_id,))


# ---------- episodic ----------

def insert_episodic(conn, content, ts, importance, source_ids, feeling='',
                    source='', category=''):
    """原子去重插入情景记忆；已有精确同文或同 outing source_ids 时跳过，返回新 id 或 None。"""
    if source_ids and str(source_ids).startswith('outing:'):
        row2 = conn.execute(
            "SELECT 1 FROM episodic_memories WHERE source_ids=? LIMIT 1",
            (str(source_ids),)).fetchone()
        if row2:
            return None
    try:
        cur = conn.execute(
            "INSERT OR IGNORE INTO episodic_memories(content, ts, importance, source_ids, "
            "feeling, source, category) VALUES(?,?,?,?,?,?,?)",
            (content, ts, importance, source_ids, feeling or '',
             str(source or ''), str(category or '')))
    except sqlite3.IntegrityError:
        return None
    if cur.rowcount == 0:
        return None
    bump_write_version()
    return cur.lastrowid


def mark_confused(conn, epi_id):
    """冲突处理：旧条标疑惑+降一档权重（不删，检索自然让位新条）。"""
    cur = conn.execute(
        "UPDATE episodic_memories SET confused=1, "
        "importance=MAX(0.1, importance-0.3) WHERE id=?", (epi_id,))
    if cur.rowcount:
        bump_write_version()


def supersede(conn, old_ids, new_id):
    """low 合并淡化：旧条指向新条（不删，底稿保留可查；检索过滤）。"""
    if not old_ids:
        return
    conn.executemany(
        "UPDATE episodic_memories SET superseded_by=? WHERE id=?",
        [(new_id, oid) for oid in old_ids])
    bump_write_version()


def all_episodic(conn, limit=50):
    return conn.execute(
        "SELECT * FROM episodic_memories WHERE superseded_by IS NULL "
        "ORDER BY ts DESC LIMIT ?",
        (limit,)).fetchall()


def set_episodic_embedding(conn, epi_id, blob, embed_model):
    """写入或更新情景记忆的向量 BLOB 与对应模型名。"""
    cur = conn.execute(
        "UPDATE episodic_memories SET embedding=?, embed_model=? WHERE id=?",
        (bytes(blob) if blob else None, str(embed_model or ''), epi_id))
    if cur.rowcount:
        bump_write_version()


def set_episodic_pinned(conn, epi_id, pinned=True):
    """切换情景记忆钉选状态（钉选后清晰度恒为 high，免模糊衰减），变更后递增写版本号。"""
    if isinstance(epi_id, bool):
        return False
    try:
        eid = int(epi_id)
    except (TypeError, ValueError):
        return False
    if eid <= 0:
        return False
    flag = 1 if pinned else 0
    cur = conn.execute(
        "UPDATE episodic_memories SET pinned=? WHERE id=?",
        (flag, eid))
    if cur.rowcount:
        bump_write_version()
        return True
    return False


def update_episodic_content(conn, epi_id, content, feeling=None):
    """更新情景记忆正文（及可选感受），变更后递增写版本号（触发器自动同步 FTS）。"""
    if isinstance(epi_id, bool):
        return False
    try:
        eid = int(epi_id)
    except (TypeError, ValueError):
        return False
    txt = str(content or '').strip()
    if eid <= 0 or not txt:
        return False
    try:
        if feeling is None:
            cur = conn.execute(
                "UPDATE episodic_memories SET content=? WHERE id=?",
                (txt, eid))
        else:
            cur = conn.execute(
                "UPDATE episodic_memories SET content=?, feeling=? WHERE id=?",
                (txt, str(feeling or '').strip(), eid))
    except sqlite3.IntegrityError:
        return False
    if cur.rowcount:
        bump_write_version()
        return True
    return False


def bump_episodic_hits(conn, ids):
    """检索命中强化：为实际注入 Prompt 的情景记忆分批累加 hits 并刷新 last_hit_ts。
    只读连接（PRAGMA query_only = ON）或异常时静默忽略，不阻塞主对话与只读评测。"""
    if not conn or not ids:
        return
    clean = []
    seen = set()
    for raw in ids:
        if isinstance(raw, bool):
            continue
        try:
            i = int(raw)
        except (TypeError, ValueError):
            continue
        if i > 0 and i not in seen:
            seen.add(i)
            clean.append(i)
    if not clean:
        return
    updated_any = False
    try:
        for idx in range(0, len(clean), _IN_CHUNK_SIZE):
            batch = clean[idx:idx + _IN_CHUNK_SIZE]
            ph = ','.join('?' for _ in batch)
            cur = conn.execute(
                "UPDATE episodic_memories "
                "SET hits = hits + 1, last_hit_ts = datetime('now', 'localtime') "
                "WHERE id IN (%s)" % ph,
                batch)
            if cur.rowcount:
                updated_any = True
    except Exception:
        pass
    if updated_any:
        bump_write_version()


def episodic_embeddings(conn, embed_model=None):
    """查询有效情景记忆的向量；传入 embed_model 时仅匹配同模型条目。"""
    sql = (
        "SELECT id, ts, content, importance, hits, feeling, confused, pinned, embedding "
        "FROM episodic_memories "
        "WHERE superseded_by IS NULL AND embedding IS NOT NULL "
        "AND length(embedding) > 0"
    )
    if embed_model:
        return conn.execute(
            sql + " AND embed_model=?", (embed_model,)).fetchall()
    return conn.execute(sql).fetchall()


# ---------- profile ----------

def get_profile(conn, key):
    return conn.execute(
        "SELECT * FROM profile_facts WHERE key=?", (key,)).fetchone()


def upsert_profile(conn, key, value, confidence):
    conn.execute(
        "INSERT INTO profile_facts(key, value, confidence, updated_at) "
        "VALUES(?,?,?, datetime('now','localtime')) "
        "ON CONFLICT(key) DO UPDATE SET "
        "value=excluded.value, confidence=excluded.confidence, "
        "updated_at=excluded.updated_at",
        (key, value, confidence))


def all_profiles(conn):
    return conn.execute(
        "SELECT * FROM profile_facts ORDER BY key").fetchall()


def insert_profile_revision(conn, key, old_value=None, old_confidence=None,
                            new_value=None, new_confidence=None, op='upsert',
                            source_quote='', changed_at=None):
    """写入一条画像删改审计记录到 profile_revisions，返回新记录 id 或 None。"""
    k = str(key or '').strip()
    if not k:
        return None
    op_s = str(op or 'upsert').strip()[:32] or 'upsert'
    sq = str(source_quote or '').strip()[:200]
    if changed_at:
        cur = conn.execute(
            "INSERT INTO profile_revisions("
            "key, old_value, old_confidence, new_value, new_confidence, "
            "op, source_quote, changed_at"
            ") VALUES(?,?,?,?,?,?,?,?)",
            (k, old_value, old_confidence, new_value, new_confidence,
             op_s, sq, str(changed_at)[:19]))
    else:
        cur = conn.execute(
            "INSERT INTO profile_revisions("
            "key, old_value, old_confidence, new_value, new_confidence, "
            "op, source_quote"
            ") VALUES(?,?,?,?,?,?,?)",
            (k, old_value, old_confidence, new_value, new_confidence,
             op_s, sq))
    bump_write_version()
    return cur.lastrowid


def list_profile_revisions(conn, key=None, limit=50):
    """按时间倒序查询画像修订历史（可选按 key 过滤）。"""
    try:
        lim = max(1, int(limit))
    except (TypeError, ValueError):
        lim = 50
    if key is not None and str(key).strip():
        return conn.execute(
            "SELECT * FROM profile_revisions WHERE key=? "
            "ORDER BY id DESC LIMIT ?",
            (str(key).strip(), lim)).fetchall()
    return conn.execute(
        "SELECT * FROM profile_revisions ORDER BY id DESC LIMIT ?",
        (lim,)).fetchall()


# ---------- upcoming_events（#5 小约定跨周回响） ----------

def add_upcoming(conn, event, target_date, kind='event', source_ids=''):
    """插入跨周小约定/待办；同日同义/包含去重，返回新 id 或 None。"""
    ev = str(event or '').strip()[:60]
    td = str(target_date or '').strip()[:10]
    if not ev or len(td) != 10:
        return None
    existing = conn.execute(
        "SELECT id, event FROM upcoming_events WHERE target_date=?",
        (td,)).fetchall()
    ev_low = ev.lower()
    for row in existing:
        old = str(row['event'] or '').strip().lower()
        if old == ev_low or (len(old) >= 4 and (old in ev_low or ev_low in old)):
            return None
    cur = conn.execute(
        "INSERT INTO upcoming_events(event, target_date, kind, source_ids) "
        "VALUES(?,?,?,?)",
        (ev, td, str(kind or 'event')[:16], str(source_ids or '')[:80]))
    return cur.lastrowid


def due_upcoming(conn, start_date, end_date, include_reminded=False):
    sql = (
        "SELECT * FROM upcoming_events "
        "WHERE target_date >= ? AND target_date <= ?"
    )
    if not include_reminded:
        sql += " AND reminded = 0"
    sql += " ORDER BY target_date ASC, id ASC"
    return conn.execute(sql, (start_date, end_date)).fetchall()


def mark_upcoming_reminded(conn, event_id):
    conn.execute(
        "UPDATE upcoming_events SET reminded = 1 WHERE id = ?",
        (int(event_id),))


def prune_expired_upcoming(conn, before_date):
    cur = conn.execute(
        "DELETE FROM upcoming_events WHERE target_date < ?",
        (before_date,))
    return cur.rowcount or 0


def all_upcoming(conn, limit=30):
    return conn.execute(
        "SELECT * FROM upcoming_events ORDER BY target_date ASC, id ASC LIMIT ?",
        (int(limit),)).fetchall()
