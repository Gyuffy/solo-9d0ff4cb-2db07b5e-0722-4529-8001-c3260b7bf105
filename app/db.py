"""SQLite 持久化层。

数据保存在挂载卷里的单个 SQLite 文件中，服务重启后「公开过的标注」
依旧保留（撤下只改 active 标志，不删行）。
"""

from __future__ import annotations

import os
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterator

DB_PATH = os.environ.get("REVIEW_DB_PATH", "/data/reviews.db")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS groups_table (
    gid          TEXT PRIMARY KEY,
    name         TEXT NOT NULL,
    created_at   TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS members (
    member_id    TEXT NOT NULL,
    gid          TEXT NOT NULL,
    ord          INTEGER NOT NULL,
    name         TEXT NOT NULL,
    grade        TEXT NOT NULL,
    club         TEXT NOT NULL,
    PRIMARY KEY (gid, member_id),
    FOREIGN KEY (gid) REFERENCES groups_table(gid)
);
CREATE TABLE IF NOT EXISTS assignments (
    gid          TEXT NOT NULL,
    reviewer_id  TEXT NOT NULL,
    author_id    TEXT NOT NULL,
    comment      TEXT NOT NULL,
    PRIMARY KEY (gid, author_id),
    FOREIGN KEY (gid) REFERENCES groups_table(gid)
);
CREATE TABLE IF NOT EXISTS labels (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    gid          TEXT NOT NULL,
    author_id    TEXT NOT NULL,
    kind         TEXT NOT NULL CHECK (kind IN ('grade', 'club')),
    value        TEXT NOT NULL,
    active       INTEGER NOT NULL DEFAULT 1,
    created_at   TEXT NOT NULL,
    removed_at   TEXT,
    UNIQUE (gid, author_id, kind),
    FOREIGN KEY (gid) REFERENCES groups_table(gid)
);
"""

_lock = threading.RLock()


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


@contextmanager
def get_conn() -> Iterator[sqlite3.Connection]:
    conn = _connect()
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db() -> None:
    os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
    with _lock, get_conn() as conn:
        conn.executescript(_SCHEMA)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# ---------- 读取 ----------


def get_group(conn: sqlite3.Connection, gid: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT gid, name, created_at FROM groups_table WHERE gid = ?", (gid,)
    ).fetchone()
    return dict(row) if row else None


def list_groups(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT gid, name, created_at FROM groups_table ORDER BY created_at, gid"
    ).fetchall()
    return [dict(r) for r in rows]


def get_members(conn: sqlite3.Connection, gid: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT member_id, ord, name, grade, club "
        "FROM members WHERE gid = ? ORDER BY ord",
        (gid,),
    ).fetchall()
    return [dict(r) for r in rows]


def get_assignments(conn: sqlite3.Connection, gid: str) -> list[dict[str, Any]]:
    """实际分工（含评语）。注意：仅编辑接口可返回。"""
    rows = conn.execute(
        "SELECT reviewer_id, author_id, comment "
        "FROM assignments WHERE gid = ? ORDER BY author_id",
        (gid,),
    ).fetchall()
    return [dict(r) for r in rows]


def get_labels(conn: sqlite3.Connection, gid: str) -> list[dict[str, Any]]:
    """全部标注（含撤下的历史标注），active=0 也算公开过。"""
    rows = conn.execute(
        "SELECT id, author_id, kind, value, active, created_at, removed_at "
        "FROM labels WHERE gid = ? ORDER BY id",
        (gid,),
    ).fetchall()
    return [dict(r) for r in rows]


def find_label(
    conn: sqlite3.Connection, gid: str, author_id: str, kind: str
) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT id, author_id, kind, value, active, created_at, removed_at "
        "FROM labels WHERE gid = ? AND author_id = ? AND kind = ?",
        (gid, author_id, kind),
    ).fetchone()
    return dict(row) if row else None


# ---------- 写入 ----------


def create_group(
    conn: sqlite3.Connection,
    gid: str,
    name: str,
    members: list[dict[str, Any]],
    assignments: list[dict[str, Any]],
) -> None:
    now = utc_now_iso()
    conn.execute(
        "INSERT INTO groups_table (gid, name, created_at) VALUES (?, ?, ?)",
        (gid, name, now),
    )
    conn.executemany(
        "INSERT INTO members (gid, member_id, ord, name, grade, club) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        [
            (gid, m["member_id"], m["ord"], m["name"], m["grade"], m["club"])
            for m in members
        ],
    )
    conn.executemany(
        "INSERT INTO assignments (gid, reviewer_id, author_id, comment) "
        "VALUES (?, ?, ?, ?)",
        [
            (gid, a["reviewer_id"], a["author_id"], a["comment"])
            for a in assignments
        ],
    )


def insert_label(
    conn: sqlite3.Connection, gid: str, author_id: str, kind: str, value: str
) -> dict[str, Any]:
    now = utc_now_iso()
    cur = conn.execute(
        "INSERT INTO labels (gid, author_id, kind, value, active, created_at) "
        "VALUES (?, ?, ?, ?, 1, ?)",
        (gid, author_id, kind, value, now),
    )
    return {
        "id": cur.lastrowid,
        "author_id": author_id,
        "kind": kind,
        "value": value,
        "active": 1,
        "created_at": now,
        "removed_at": None,
    }


def reactivate_label(conn: sqlite3.Connection, label_id: int) -> dict[str, Any]:
    conn.execute(
        "UPDATE labels SET active = 1, removed_at = NULL WHERE id = ?",
        (label_id,),
    )
    row = conn.execute(
        "SELECT id, author_id, kind, value, active, created_at, removed_at "
        "FROM labels WHERE id = ?",
        (label_id,),
    ).fetchone()
    return dict(row)


def deactivate_label(conn: sqlite3.Connection, label_id: int) -> None:
    conn.execute(
        "UPDATE labels SET active = 0, removed_at = ? WHERE id = ?",
        (utc_now_iso(), label_id),
    )


def delete_label(conn: sqlite3.Connection, label_id: int) -> None:
    """硬删除：仅用于提交即被拒绝、从未公开过的标注。"""
    conn.execute("DELETE FROM labels WHERE id = ?", (label_id,))
