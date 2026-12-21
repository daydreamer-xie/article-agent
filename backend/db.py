"""SQLite 数据访问层：建表、迁移、预置平台写入。"""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

from .config import DB_PATH, ROOT

SCHEMA = """
CREATE TABLE IF NOT EXISTS platforms (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    key         TEXT NOT NULL UNIQUE,
    name        TEXT NOT NULL,
    category    TEXT DEFAULT '图文',
    icon        TEXT DEFAULT '',
    color       TEXT DEFAULT '#4f6ef7',
    login_url   TEXT DEFAULT '',
    editor_url  TEXT DEFAULT '',
    steps       TEXT DEFAULT '[]',
    rules       TEXT DEFAULT '{}',
    builtin     INTEGER DEFAULT 0,
    enabled     INTEGER DEFAULT 1,
    sort        INTEGER DEFAULT 100,
    notes       TEXT DEFAULT '',
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS accounts (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    platform_id   INTEGER NOT NULL,
    name          TEXT NOT NULL,
    remark        TEXT DEFAULT '',
    profile_dir   TEXT DEFAULT '',
    status        TEXT DEFAULT 'offline',
    last_login_at TEXT,
    extra         TEXT DEFAULT '{}',
    created_at    TEXT NOT NULL,
    FOREIGN KEY(platform_id) REFERENCES platforms(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS articles (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    title      TEXT DEFAULT '',
    raw_text   TEXT DEFAULT '',
    images     TEXT DEFAULT '[]',
    source     TEXT DEFAULT 'manual',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS drafts (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    article_id   INTEGER,
    platform_id  INTEGER NOT NULL,
    account_id   INTEGER,
    title        TEXT DEFAULT '',
    summary      TEXT DEFAULT '',
    tags         TEXT DEFAULT '[]',
    body_md      TEXT DEFAULT '',
    body_html    TEXT DEFAULT '',
    warnings     TEXT DEFAULT '[]',
    status       TEXT DEFAULT 'pending_review',
    review_stage TEXT DEFAULT 'human',
    score        INTEGER,
    meta         TEXT DEFAULT '{}',
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL,
    approved_at  TEXT,
    published_at TEXT,
    FOREIGN KEY(article_id) REFERENCES articles(id) ON DELETE SET NULL,
    FOREIGN KEY(platform_id) REFERENCES platforms(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS review_records (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    draft_id      INTEGER NOT NULL,
    reviewer_type TEXT NOT NULL,           -- human | llm
    decision      TEXT NOT NULL,           -- approve | edit | reject
    before_data   TEXT DEFAULT '{}',
    after_data    TEXT DEFAULT '{}',
    diff          TEXT DEFAULT '[]',
    changed_chars INTEGER DEFAULT 0,
    total_chars   INTEGER DEFAULT 0,
    edit_ratio    REAL DEFAULT 0,
    score         INTEGER,
    issues        TEXT DEFAULT '[]',
    notes         TEXT DEFAULT '',
    duration_ms   INTEGER DEFAULT 0,
    created_at    TEXT NOT NULL,
    FOREIGN KEY(draft_id) REFERENCES drafts(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS publish_records (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    draft_id    INTEGER NOT NULL,
    account_id  INTEGER,
    platform_key TEXT DEFAULT '',
    status      TEXT DEFAULT 'queued',      -- queued | running | success | unknown | failed | manual
    url         TEXT DEFAULT '',
    error       TEXT DEFAULT '',
    attempts    INTEGER DEFAULT 0,
    verified    INTEGER DEFAULT 0,          -- 1=页面校验通过；0=未校验或待人工确认
    error_code  TEXT DEFAULT '',            -- login_expired | selector_changed | network | ...
    logs        TEXT DEFAULT '[]',
    started_at  TEXT,
    finished_at TEXT,
    FOREIGN KEY(draft_id) REFERENCES drafts(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS stage_events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    from_stage  TEXT,
    to_stage    TEXT,
    reason      TEXT DEFAULT '',
    metrics     TEXT DEFAULT '{}',
    created_at  TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_drafts_status ON drafts(status);
CREATE INDEX IF NOT EXISTS idx_drafts_platform ON drafts(platform_id);
CREATE INDEX IF NOT EXISTS idx_review_draft ON review_records(draft_id);
CREATE INDEX IF NOT EXISTS idx_review_created ON review_records(created_at);
CREATE INDEX IF NOT EXISTS idx_publish_draft ON publish_records(draft_id);
"""


# 轻量迁移登记表：新增字段时在此追加一行即可，老库启动时自动补齐。
# 注意：只做「加列」这类向后兼容的变更；删改列需单独写迁移脚本。
COLUMN_MIGRATIONS: tuple[tuple[str, str, str], ...] = (
    ("publish_records", "verified", "INTEGER DEFAULT 0"),
    ("publish_records", "error_code", "TEXT DEFAULT ''"),
    ("publish_records", "logs", "TEXT DEFAULT '[]'"),
)


def now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


_local = threading.local()


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=20)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 20000")
    return conn


@contextmanager
def get_db() -> Iterator[sqlite3.Connection]:
    """按线程复用长连接。

    说明：每个操作都新建/关闭连接时，最后一个连接关闭会触发 SQLite 回收
    WAL/SHM 文件；若此刻其他线程正在写入，会偶发 SQLITE_READONLY
    （写入被误判为只读库）。改为线程内复用连接后，WAL 文件始终存在，
    该竞态消失。journal_mode 为持久化属性，仅在 init_db 中设置一次。
    """
    conn = getattr(_local, "conn", None)
    if conn is None:
        conn = _connect()
        _local.conn = conn
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def row_to_dict(row: sqlite3.Row | None) -> dict[str, Any]:
    if row is None:
        return {}
    d = dict(row)
    for field in ("steps", "rules", "extra", "images", "tags", "warnings", "meta",
                  "before_data", "after_data", "diff", "issues", "metrics", "logs"):
        if field in d and isinstance(d[field], str):
            try:
                d[field] = json.loads(d[field])
            except Exception:
                d[field] = [] if field in ("steps", "images", "tags", "warnings", "diff", "issues", "logs") else {}
    return d


def init_db() -> None:
    with get_db() as conn:
        # WAL 是持久化属性，只需在建库/启动时设置一次
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.executescript(SCHEMA)
        _migrate(conn)
    _seed_platforms()


def _migrate(conn: sqlite3.Connection) -> None:
    """按登记表补列，幂等；老库升级时不丢数据。"""
    for table, column, ddl in COLUMN_MIGRATIONS:
        cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        if column not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")


def _seed_platforms() -> None:
    seed_file = ROOT / "backend" / "seed" / "platforms.json"
    if not seed_file.exists():
        return
    try:
        items = json.loads(seed_file.read_text("utf-8"))
    except Exception:
        return
    ts = now()
    with get_db() as conn:
        for item in items:
            exists = conn.execute(
                "SELECT id, rules, builtin FROM platforms WHERE key=?", (item["key"],)
            ).fetchone()
            if exists:
                # 内置平台升级：补入新增的配置项（仅补缺失，不覆盖用户已有改动）
                seed_login = (item.get("rules") or {}).get("login_check")
                if exists["builtin"] and seed_login:
                    rules = json.loads(exists["rules"] or "{}")
                    if "login_check" not in rules:
                        rules["login_check"] = seed_login
                        conn.execute(
                            "UPDATE platforms SET rules=?, updated_at=? WHERE id=?",
                            (json.dumps(rules, ensure_ascii=False), ts, exists["id"]),
                        )
                continue
            conn.execute(
                """INSERT INTO platforms (key,name,category,icon,color,login_url,editor_url,steps,rules,
                   builtin,enabled,sort,notes,created_at,updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    item["key"], item["name"], item.get("category", "图文"), item.get("icon", ""),
                    item.get("color", "#4f6ef7"), item.get("login_url", ""), item.get("editor_url", ""),
                    json.dumps(item.get("steps", []), ensure_ascii=False),
                    json.dumps(item.get("rules", {}), ensure_ascii=False),
                    1, 1, item.get("sort", 100), item.get("notes", ""), ts, ts,
                ),
            )
