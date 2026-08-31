"""
App database (users, clients, filings, audit log) — SQLite, separate from
taxonomy.db. The audit log records every mapping confirmation with full
provenance (Guardrail 8): who confirmed what, when, from which source, with
which model/prompt.
"""

import os
import sqlite3
import uuid
from datetime import datetime, timezone

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_APP_DB = os.path.join(REPO_ROOT, "data", "app.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    username      TEXT NOT NULL UNIQUE,
    email         TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    firm_name     TEXT NOT NULL,
    firm_id       TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    is_active     INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS clients (
    cin       TEXT PRIMARY KEY,
    name      TEXT NOT NULL,
    taxonomy  TEXT NOT NULL DEFAULT 'C&I',
    created   TEXT NOT NULL,
    firm_id   TEXT
);
CREATE TABLE IF NOT EXISTS filings (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    cin         TEXT NOT NULL,
    fy          TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'started',
    created     TEXT NOT NULL,
    firm_id     TEXT,
    filing_date TEXT,
    UNIQUE(cin, fy)
);
CREATE TABLE IF NOT EXISTS audit_log (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    cin          TEXT NOT NULL,
    fy           TEXT,
    action       TEXT NOT NULL,           -- confirm | remove | generate
    label        TEXT,
    element      TEXT,
    source       TEXT,                    -- memory | matcher | manual
    confidence   TEXT,
    model        TEXT,
    prompt_hash  TEXT,
    confirmed_by TEXT,
    ts           TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audit_cin ON audit_log(cin, fy);
"""


# Schema version migration: add firm_id columns to existing tables
_MIGRATION_ADD_FIRM_ID = """
ALTER TABLE clients ADD COLUMN firm_id TEXT;
ALTER TABLE filings ADD COLUMN firm_id TEXT;
"""

# F5: migration to add filing_date column
_MIGRATION_ADD_FILING_DATE = """
ALTER TABLE filings ADD COLUMN filing_date TEXT;
"""


def _utc() -> str:
    return datetime.now(timezone.utc).isoformat()


def connect(db_path: str = DEFAULT_APP_DB) -> sqlite3.Connection:
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    return con


def init_db(con: sqlite3.Connection):
    con.executescript(SCHEMA)
    # Migration: add firm_id if it doesn't exist yet
    col_info = con.execute("PRAGMA table_info(clients)").fetchall()
    col_names = [c[1] for c in col_info]
    if "firm_id" not in col_names:
        for stmt in _MIGRATION_ADD_FIRM_ID.strip().split(";"):
            stmt = stmt.strip()
            if stmt:
                try:
                    con.execute(stmt)
                except sqlite3.OperationalError:
                    pass  # column already exists
        con.commit()
    # F5: migration to add filing_date
    filing_cols = con.execute("PRAGMA table_info(filings)").fetchall()
    filing_col_names = [c[1] for c in filing_cols]
    if "filing_date" not in filing_col_names:
        for stmt in _MIGRATION_ADD_FILING_DATE.strip().split(";"):
            stmt = stmt.strip()
            if stmt:
                try:
                    con.execute(stmt)
                except sqlite3.OperationalError:
                    pass
        con.commit()
    con.commit()


# ---- users -------------------------------------------------------------
def create_user(con, username, email, password_hash, firm_name):
    """Insert a new user with an auto-generated firm_id UUID."""
    firm_id = str(uuid.uuid4())
    con.execute(
        "INSERT INTO users(username, email, password_hash, firm_name, "
        "firm_id, created_at, is_active) VALUES(?,?,?,?,?,?,1)",
        (username, email, password_hash, firm_name, firm_id, _utc()))
    con.commit()
    return get_user_by_username(con, username)


def get_user_by_username(con, username):
    r = con.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
    return dict(r) if r else None


def get_user_by_id(con, user_id):
    r = con.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    return dict(r) if r else None


def authenticate_user(con, username, password):
    """Verify bcrypt hash. Returns user dict on success, None on failure."""
    user = get_user_by_username(con, username)
    if user is None:
        return None
    if not user["is_active"]:
        return None
    import bcrypt
    if not bcrypt.checkpw(password.encode("utf-8"), user["password_hash"].encode("utf-8")):
        return None
    return user


# ---- clients / filings -------------------------------------------------
def upsert_client(con, cin, name, taxonomy="C&I", firm_id=None):
    con.execute(
        "INSERT INTO clients(cin,name,taxonomy,created,firm_id) VALUES(?,?,?,?,?) "
        "ON CONFLICT(cin) DO UPDATE SET name=excluded.name, "
        "taxonomy=excluded.taxonomy, firm_id=excluded.firm_id",
        (cin, name, taxonomy, _utc(), firm_id))
    con.commit()


def get_client(con, cin, firm_id=None):
    if firm_id:
        r = con.execute("SELECT * FROM clients WHERE cin=? AND firm_id=?",
                        (cin, firm_id)).fetchone()
    else:
        r = con.execute("SELECT * FROM clients WHERE cin=?", (cin,)).fetchone()
    return dict(r) if r else None


def start_filing(con, cin, fy, firm_id=None):
    con.execute(
        "INSERT INTO filings(cin,fy,status,created,firm_id) VALUES(?,?,?,?,?) "
        "ON CONFLICT(cin,fy) DO NOTHING", (cin, fy, "started", _utc(), firm_id))
    con.commit()
    if firm_id:
        r = con.execute("SELECT * FROM filings WHERE cin=? AND fy=? AND firm_id=?",
                        (cin, fy, firm_id)).fetchone()
    else:
        r = con.execute("SELECT * FROM filings WHERE cin=? AND fy=?",
                        (cin, fy)).fetchone()
    return dict(r)


def set_filing_status(con, cin, fy, status, firm_id=None):
    if firm_id:
        con.execute("UPDATE filings SET status=? WHERE cin=? AND fy=? AND firm_id=?",
                    (status, cin, fy, firm_id))
    else:
        con.execute("UPDATE filings SET status=? WHERE cin=? AND fy=?",
                    (status, cin, fy))
    con.commit()


# ---- audit log ---------------------------------------------------------
def log_audit(con, cin, fy, action, *, label=None, element=None, source=None,
              confidence=None, model=None, prompt_hash=None, confirmed_by=None):
    con.execute(
        "INSERT INTO audit_log(cin,fy,action,label,element,source,confidence,"
        "model,prompt_hash,confirmed_by,ts) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (cin, fy, action, label, element, source, confidence, model,
         prompt_hash, confirmed_by, _utc()))
    con.commit()


def audit_for(con, cin, fy=None):
    if fy is None:
        rows = con.execute("SELECT * FROM audit_log WHERE cin=? ORDER BY id",
                           (cin,)).fetchall()
    else:
        rows = con.execute(
            "SELECT * FROM audit_log WHERE cin=? AND fy=? ORDER BY id",
            (cin, fy)).fetchall()
    return [dict(r) for r in rows]
