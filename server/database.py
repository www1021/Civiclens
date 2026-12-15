"""SQLite 数据库连接与建表：用户、任务、任务明细、应用元信息。"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DB_PATH = PROJECT_ROOT / "server" / "data.db"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    salt TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('admin', 'operator', 'reviewer')),
    created_at TEXT NOT NULL,
    -- 账号生命周期（P7 真实账号）：手机号只存掩码与加密值，不存明文
    phone_masked TEXT NOT NULL DEFAULT '',
    -- 手机号 HMAC（确定性）：支持「用手机号登录」。只存哈希，仍不存明文；
    -- 建号时从申请单带过来，老账号由 scripts/backfill_user_phone_hash.py 回填
    phone_hash TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'disabled')),
    -- 1 = 首次登录必须先改密（服务端强制，不靠前端跳转）
    must_change_password INTEGER NOT NULL DEFAULT 0,
    last_login_at TEXT NOT NULL DEFAULT '',
    password_changed_at TEXT NOT NULL DEFAULT '',
    -- 改密/停用时自增，令旧 token 立即失效
    token_version INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS app_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS jobs (
    job_id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    uploader TEXT NOT NULL DEFAULT '',
    file_count INTEGER NOT NULL DEFAULT 0,
    zip_path TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS job_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT NOT NULL REFERENCES jobs(job_id),
    filename TEXT NOT NULL,
    department TEXT NOT NULL DEFAULT '',
    classification_code TEXT NOT NULL DEFAULT '',
    topic_name TEXT NOT NULL DEFAULT '',
    risk_level TEXT NOT NULL DEFAULT '',
    suggest_manual_review INTEGER NOT NULL DEFAULT 0,
    review_status TEXT NOT NULL DEFAULT '无需复核'
        CHECK (review_status IN ('无需复核', '待复核', '已复核', '已归档')),
    reviewer TEXT NOT NULL DEFAULT '',
    reviewed_at TEXT NOT NULL DEFAULT '',
    UNIQUE (job_id, filename)
);

CREATE TABLE IF NOT EXISTS async_tasks (
    task_id TEXT PRIMARY KEY,
    task_type TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'processing', 'succeeded', 'failed')),
    params_json TEXT NOT NULL DEFAULT '',
    progress_current INTEGER NOT NULL DEFAULT 0,
    progress_total INTEGER NOT NULL DEFAULT 0,
    result_json TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    owner TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    started_at TEXT NOT NULL DEFAULT '',
    finished_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS block_corrections (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL,
    filename TEXT NOT NULL,
    block_id TEXT NOT NULL,
    original_text TEXT NOT NULL DEFAULT '',
    corrected_text TEXT NOT NULL DEFAULT '',
    operator TEXT NOT NULL DEFAULT '',
    corrected_at TEXT NOT NULL DEFAULT '',
    UNIQUE (task_id, filename, block_id)
);

CREATE TABLE IF NOT EXISTS block_type_annotations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL,
    filename TEXT NOT NULL,
    block_id TEXT NOT NULL,
    corrected_type TEXT NOT NULL DEFAULT '',
    operator TEXT NOT NULL DEFAULT '',
    annotated_at TEXT NOT NULL DEFAULT '',
    UNIQUE (task_id, filename, block_id)
);

CREATE TABLE IF NOT EXISTS field_annotations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL,
    filename TEXT NOT NULL,
    field_name TEXT NOT NULL,
    field_value TEXT NOT NULL DEFAULT '',
    operator TEXT NOT NULL DEFAULT '',
    annotated_at TEXT NOT NULL DEFAULT '',
    UNIQUE (task_id, filename, field_name)
);

CREATE TABLE IF NOT EXISTS classification_corrections (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL,
    filename TEXT NOT NULL,
    original_department TEXT NOT NULL DEFAULT '',
    corrected_department TEXT NOT NULL DEFAULT '',
    original_topic_name TEXT NOT NULL DEFAULT '',
    corrected_topic_name TEXT NOT NULL DEFAULT '',
    operator TEXT NOT NULL DEFAULT '',
    corrected_at TEXT NOT NULL DEFAULT '',
    UNIQUE (task_id, filename)
);

CREATE TABLE IF NOT EXISTS table_cell_corrections (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL,
    filename TEXT NOT NULL,
    table_index INTEGER NOT NULL DEFAULT 0,
    cell_index INTEGER NOT NULL DEFAULT 0,
    original_text TEXT NOT NULL DEFAULT '',
    corrected_text TEXT NOT NULL DEFAULT '',
    operator TEXT NOT NULL DEFAULT '',
    corrected_at TEXT NOT NULL DEFAULT '',
    UNIQUE (task_id, filename, table_index, cell_index)
);

-- P4 第二步：语义检索的向量缓存。按 (模型, 文本哈希) 复用，跨任务共享；
-- 只缓存向量（由本机模型计算），不改变任何业务数据。
CREATE TABLE IF NOT EXISTS assistant_embeddings (
    model TEXT NOT NULL,
    text_hash TEXT NOT NULL,
    dim INTEGER NOT NULL DEFAULT 0,
    vector BLOB NOT NULL,
    created_at TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (model, text_hash)
);

-- P4：问答审计。记录谁在什么时候问了什么、答案、引用、路由与耗时。
-- 只读审计，不参与检索；普通用户只能看自己的记录。
CREATE TABLE IF NOT EXISTS assistant_qa_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL,
    task_id TEXT NOT NULL DEFAULT '',
    scope TEXT NOT NULL DEFAULT '',
    question TEXT NOT NULL,
    resolved_question TEXT NOT NULL DEFAULT '',
    answer TEXT NOT NULL DEFAULT '',
    route TEXT NOT NULL DEFAULT '',
    retrieval_mode TEXT NOT NULL DEFAULT '',
    -- RAG 提示词版本（v1/v2），便于事后定位答案由哪版 prompt 产生
    prompt_version TEXT NOT NULL DEFAULT '',
    citations_json TEXT NOT NULL DEFAULT '[]',
    -- Agent 版问答的逐步工具轨迹（确定性路由 / RAG 恒为空数组）
    trace_json TEXT NOT NULL DEFAULT '[]',
    grounded INTEGER NOT NULL DEFAULT 0,
    degraded INTEGER NOT NULL DEFAULT 0,
    model TEXT NOT NULL DEFAULT '',
    elapsed_ms REAL NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_assistant_logs_user
    ON assistant_qa_logs (username, created_at);

-- P5：标注样本人工复核结果。源表只读，复核结论单独落库，可撤销、可审计。
CREATE TABLE IF NOT EXISTS label_review_decisions (
    sample_id TEXT PRIMARY KEY,
    department TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT '',
    action TEXT NOT NULL DEFAULT 'confirm',
    reason TEXT NOT NULL DEFAULT '',
    operator TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT ''
);

-- P7：注册申请。审批通过才写入 users，因此 pending 不是账号（注册≠授权）。
-- 手机号三列分工：hash 查重（唯一索引）、masked 展示、enc 供管理员核验时解密。
CREATE TABLE IF NOT EXISTS registration_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    request_no TEXT UNIQUE NOT NULL,
    username TEXT NOT NULL,
    real_name TEXT NOT NULL,
    employee_no TEXT NOT NULL DEFAULT '',
    department TEXT NOT NULL DEFAULT '',
    phone_hash TEXT NOT NULL,
    phone_masked TEXT NOT NULL DEFAULT '',
    phone_enc TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'approved', 'rejected', 'cancelled')),
    submitted_at TEXT NOT NULL,
    submit_ip TEXT NOT NULL DEFAULT '',
    decided_by TEXT NOT NULL DEFAULT '',
    decided_at TEXT NOT NULL DEFAULT '',
    decision_note TEXT NOT NULL DEFAULT '',
    granted_role TEXT NOT NULL DEFAULT '',
    user_id INTEGER,
    -- P7：审批时生成的初始密码密文（Fernet，与手机号同一密钥）。用于申请人在
    -- 查询进度页凭「申请时的手机号」自助查看，改密后清空。
    initial_password_enc TEXT NOT NULL DEFAULT ''
);
-- 同一手机号只允许一条待审申请；已驳回的可以重新申请
CREATE UNIQUE INDEX IF NOT EXISTS idx_reg_pending_phone
    ON registration_requests (phone_hash) WHERE status = 'pending';
-- 同一账号名也只允许一条待审申请，避免重复占位
CREATE UNIQUE INDEX IF NOT EXISTS idx_reg_pending_username
    ON registration_requests (username) WHERE status = 'pending';
CREATE INDEX IF NOT EXISTS idx_reg_submitted
    ON registration_requests (submitted_at);

-- P7：认证事件（append-only）。注册、审批、登录成败、改密、停用都写这里，
-- 供审计追溯；不参与任何业务查询，删除账号也不删事件。
CREATE TABLE IF NOT EXISTS auth_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    event TEXT NOT NULL,
    username TEXT NOT NULL DEFAULT '',
    actor TEXT NOT NULL DEFAULT '',
    ip TEXT NOT NULL DEFAULT '',
    detail TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_auth_events_at ON auth_events (at);
CREATE INDEX IF NOT EXISTS idx_auth_events_user ON auth_events (username, at);
"""


def get_conn() -> sqlite3.Connection:
    """建立连接并应用 PRAGMA。

    多人共用一台服务器时，写锁竞争是首要故障源：
    - ``journal_mode=WAL``：读不阻塞写、写不阻塞读（默认的 delete 模式会整库互斥）；
    - ``busy_timeout=5000``：抢不到写锁时等 5 秒再报错，而不是立刻抛
      ``database is locked``（默认 0 秒，并发下必然失败）；
    - ``synchronous=NORMAL``：WAL 下已能保证崩溃一致性，不必每次写都 fsync，
      OCR 逐页上报进度时差距明显。
    这三项都不改变任何业务语义，可随时退回默认值。
    """
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    # timeout 参数与 busy_timeout 作用相同，显式传参让意图更清楚
    conn = sqlite3.connect(DB_PATH, timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = NORMAL")
    return conn


def init_db() -> None:
    with get_conn() as conn:
        conn.executescript(_SCHEMA)
        _migrate(conn)


def day_from_created_at(created_at: str) -> str:
    """ISO 时间串 → YYYYMMDD，供展示编号按天分组。

    历史补录的 created_at 来自目录 mtime，格式可能与新任务不同；解析失败时
    退回本地今天，宁可日期不精确也不能让编号生成失败。
    """
    digits = str(created_at or "")[:10].replace("-", "")
    if len(digits) == 8 and digits.isdigit():
        return digits
    return datetime.now().astimezone().strftime("%Y%m%d")


def _backfill_display_no(conn: sqlite3.Connection) -> None:
    """给老库里没有展示编号的批次补号：按创建时间排序、按天分组递增。

    同时把序号表推进到已分配的最大值，否则升级后第一个新批次会从 001 重新开始，
    和刚补完的历史批次撞号。函数是幂等的（只处理空值行）。
    """
    rows = conn.execute(
        "SELECT job_id, created_at FROM jobs "
        "WHERE display_no IS NULL OR display_no = '' ORDER BY created_at, job_id"
    ).fetchall()
    if not rows:
        return
    counters: dict[str, int] = {
        row["day"]: int(row["last_no"])
        for row in conn.execute("SELECT day, last_no FROM job_display_sequence")
    }
    for row in rows:
        day = day_from_created_at(row["created_at"])
        counters[day] = counters.get(day, 0) + 1
        conn.execute(
            "UPDATE jobs SET display_no = ? WHERE job_id = ?",
            (f"{day}-{counters[day]:03d}", row["job_id"]),
        )
    for day, last_no in counters.items():
        conn.execute(
            "INSERT INTO job_display_sequence (day, last_no) VALUES (?, ?) "
            "ON CONFLICT(day) DO UPDATE SET last_no = MAX(last_no, excluded.last_no)",
            (day, last_no),
        )


def _migrate(conn: sqlite3.Connection) -> None:
    """轻量列迁移：老库缺列时补上（SQLite 不支持 ADD COLUMN IF NOT EXISTS）。"""
    needed = {
        "assistant_qa_logs": {
            "resolved_question": "TEXT NOT NULL DEFAULT ''",
            "trace_json": "TEXT NOT NULL DEFAULT '[]'",
            "prompt_version": "TEXT NOT NULL DEFAULT ''",
            # 通用回答 / 材料回答分流标记；老记录一律按材料回答解释。
            "answer_channel": "TEXT NOT NULL DEFAULT 'material'",
        },
        # P7 真实账号：老库补列。全部带默认值，老用户自动是 active 且不强制改密，
        # 避免升级后把自己锁在门外。
        "users": {
            "phone_masked": "TEXT NOT NULL DEFAULT ''",
            "phone_hash": "TEXT NOT NULL DEFAULT ''",
            "status": "TEXT NOT NULL DEFAULT 'active'",
            "must_change_password": "INTEGER NOT NULL DEFAULT 0",
            "last_login_at": "TEXT NOT NULL DEFAULT ''",
            "password_changed_at": "TEXT NOT NULL DEFAULT ''",
            "token_version": "INTEGER NOT NULL DEFAULT 0",
        },
        # 初始密码密文：老库没有这列时补上，空串表示「没有可查看的初始密码」
        # （老申请单审批时没存，用户只能找管理员重置）。
        "registration_requests": {
            "initial_password_enc": "TEXT NOT NULL DEFAULT ''",
        },
        # 任务阶段文案：进度条要说清「停在哪一步」，而不只是一个百分比。
        # 只走 _migrate 补列，不写进 _SCHEMA —— 老库启动时先 CREATE TABLE IF NOT EXISTS
        # （不含此列），再在这里 ALTER；写进 _SCHEMA 会让新库有列、老库反而漏掉。
        "async_tasks": {
            "stage": "TEXT NOT NULL DEFAULT ''",
        },
        # 展示用批次编号（YYYYMMDD-NNN）。与主键 job_id 彻底分离：
        # job_id 仍是目录名 / ZIP 名 / URL 段 / 外键，一个字符都不改。
        "jobs": {
            "display_no": "TEXT NOT NULL DEFAULT ''",
        },
    }
    for table, columns in needed.items():
        existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
        for name, ddl in columns.items():
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")

    # 手机号登录用的索引放在补列之后建：老库上 phone_hash 这一列要等 ALTER 才有，
    # 写在 _SCHEMA 里会让整个 executescript 在索引语句处报错中断。
    # 不设 UNIQUE：老库可能存在同一手机号的历史账号（删号后重建），
    # 串行查「最新一条」比升级时因唯一冲突启动失败更稳。
    conn.execute("CREATE INDEX IF NOT EXISTS idx_users_phone ON users (phone_hash)")

    # 展示编号的当日序号表。用「一行一天 + 原子自增」而不是 SELECT MAX(jobs)，
    # 后者在并发上传时会取到同一个号；ON CONFLICT ... RETURNING 由 SQLite 保证原子。
    conn.execute(
        "CREATE TABLE IF NOT EXISTS job_display_sequence ("
        "day TEXT PRIMARY KEY, last_no INTEGER NOT NULL DEFAULT 0)"
    )
    _backfill_display_no(conn)
    # 刻意不加 UNIQUE 索引：老库若已有脏数据，加唯一索引会让整个服务启动失败；
    # 唯一性由序号表 + 回填的幂等逻辑保证，并在单测里断言。


def get_meta(key: str, default: str = "") -> str:
    with get_conn() as conn:
        row = conn.execute("SELECT value FROM app_meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_meta(key: str, value: str) -> None:
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO app_meta (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
