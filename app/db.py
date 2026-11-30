"""SQLite storage. Each call opens its own connection, so the web app and the
background sender can share the database safely."""
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from .config import settings

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    email TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS campaigns (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    template_name TEXT NOT NULL,
    language TEXT NOT NULL,
    header_image TEXT,          -- stored file name in the uploads folder
    header_media_id TEXT,       -- WhatsApp media id for the image
    source_file TEXT,
    status TEXT NOT NULL,       -- draft, sending, paused, done, cancelled
    note TEXT,                  -- why the campaign is waiting or paused
    created_by TEXT,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    rows_read INTEGER DEFAULT 0,
    invalid_count INTEGER DEFAULT 0,
    duplicate_count INTEGER DEFAULT 0,
    suppressed_count INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS recipients (
    id INTEGER PRIMARY KEY,
    campaign_id INTEGER NOT NULL REFERENCES campaigns(id),
    phone TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending', -- pending, sent, delivered, read, failed, skipped
    wamid TEXT,
    error_code TEXT,
    error_title TEXT,
    sent_at TEXT,
    updated_at TEXT,
    UNIQUE (campaign_id, phone)
);
CREATE INDEX IF NOT EXISTS idx_recipients_status ON recipients (campaign_id, status);
CREATE INDEX IF NOT EXISTS idx_recipients_wamid ON recipients (wamid);
CREATE INDEX IF NOT EXISTS idx_recipients_sent_at ON recipients (sent_at);

CREATE TABLE IF NOT EXISTS rejected_rows (
    id INTEGER PRIMARY KEY,
    campaign_id INTEGER NOT NULL REFERENCES campaigns(id),
    row_number INTEGER,
    value TEXT,
    reason TEXT
);

CREATE TABLE IF NOT EXISTS suppressions (
    phone TEXT PRIMARY KEY,
    reason TEXT,
    source TEXT,               -- whatsapp_reply, manual, upload
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect() -> sqlite3.Connection:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(settings.db_path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


@contextmanager
def db():
    conn = connect()
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db() -> None:
    settings.upload_dir.mkdir(parents=True, exist_ok=True)
    with db() as conn:
        conn.executescript(SCHEMA)


# ---- settings stored in the database -------------------------------------

def get_setting(key: str, default):
    with db() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    if row is None:
        return default
    return type(default)(row["value"])


def set_setting(key: str, value) -> None:
    with db() as conn:
        conn.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, str(value)),
        )


def daily_limit() -> int:
    return get_setting("daily_limit", settings.default_daily_limit)


def send_rate() -> float:
    return get_setting("send_rate", settings.default_send_rate)


def sent_last_24h(conn: sqlite3.Connection) -> int:
    since = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat(timespec="seconds")
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM recipients WHERE sent_at IS NOT NULL AND sent_at >= ?",
        (since,),
    ).fetchone()
    return row["n"]


# ---- suppression list -----------------------------------------------------

def is_suppressed(conn: sqlite3.Connection, phone: str) -> bool:
    return conn.execute("SELECT 1 FROM suppressions WHERE phone = ?", (phone,)).fetchone() is not None


def suppress(conn: sqlite3.Connection, phone: str, reason: str, source: str) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO suppressions (phone, reason, source, created_at) VALUES (?, ?, ?, ?)",
        (phone, reason, source, now()),
    )


def unsuppress(conn: sqlite3.Connection, phone: str) -> None:
    conn.execute("DELETE FROM suppressions WHERE phone = ?", (phone,))


def campaign_counts(conn: sqlite3.Connection, campaign_id: int) -> dict:
    counts = {s: 0 for s in ("pending", "sent", "delivered", "read", "failed", "skipped")}
    for row in conn.execute(
        "SELECT status, COUNT(*) AS n FROM recipients WHERE campaign_id = ? GROUP BY status",
        (campaign_id,),
    ):
        counts[row["status"]] = row["n"]
    counts["total"] = sum(counts.values())
    return counts
