"""SQLite persistence for reels and the single-user YouTube OAuth token."""
import sqlite3
import time
import uuid
from contextlib import contextmanager
from typing import Any, Iterator

from .config import settings

SCHEMA = """
CREATE TABLE IF NOT EXISTS reels (
    id TEXT PRIMARY KEY,
    handle TEXT NOT NULL,
    platform TEXT NOT NULL,
    niche TEXT NOT NULL,
    style TEXT NOT NULL,
    stage TEXT NOT NULL DEFAULT 'making',
    title TEXT NOT NULL,
    hook TEXT NOT NULL,
    script TEXT NOT NULL,
    visual_cues TEXT NOT NULL,
    caption TEXT NOT NULL,
    qc_score INTEGER NOT NULL DEFAULT 0,
    video_path TEXT,
    youtube_video_id TEXT,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS oauth_tokens (
    provider TEXT PRIMARY KEY,
    access_token TEXT NOT NULL,
    refresh_token TEXT,
    expires_at REAL NOT NULL
);
"""

VALID_STAGES = ("making", "scheduled", "posted")


@contextmanager
def get_conn() -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(settings.db_path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db() -> None:
    with get_conn() as c:
        c.executescript(SCHEMA)


def insert_reel(data: dict[str, Any]) -> dict[str, Any]:
    reel = {
        "id": "reel-" + uuid.uuid4().hex[:12],
        "stage": "making",
        "video_path": None,
        "youtube_video_id": None,
        "created_at": time.time(),
        **data,
    }
    cols = ", ".join(reel)
    marks = ", ".join("?" for _ in reel)
    with get_conn() as c:
        c.execute(f"INSERT INTO reels ({cols}) VALUES ({marks})", tuple(reel.values()))
    return reel


def list_reels() -> list[dict[str, Any]]:
    with get_conn() as c:
        rows = c.execute("SELECT * FROM reels ORDER BY created_at DESC").fetchall()
    return [dict(r) for r in rows]


def get_reel(reel_id: str) -> dict[str, Any] | None:
    with get_conn() as c:
        row = c.execute("SELECT * FROM reels WHERE id = ?", (reel_id,)).fetchone()
    return dict(row) if row else None


def update_reel(reel_id: str, **fields: Any) -> None:
    if not fields:
        return
    sets = ", ".join(f"{k} = ?" for k in fields)
    with get_conn() as c:
        c.execute(f"UPDATE reels SET {sets} WHERE id = ?", (*fields.values(), reel_id))


def save_token(provider: str, access_token: str, refresh_token: str | None, expires_at: float) -> None:
    with get_conn() as c:
        c.execute(
            """INSERT INTO oauth_tokens (provider, access_token, refresh_token, expires_at)
               VALUES (?, ?, ?, ?)
               ON CONFLICT(provider) DO UPDATE SET
                 access_token = excluded.access_token,
                 refresh_token = COALESCE(excluded.refresh_token, oauth_tokens.refresh_token),
                 expires_at = excluded.expires_at""",
            (provider, access_token, refresh_token, expires_at),
        )


def get_token(provider: str) -> dict[str, Any] | None:
    with get_conn() as c:
        row = c.execute("SELECT * FROM oauth_tokens WHERE provider = ?", (provider,)).fetchone()
    return dict(row) if row else None
