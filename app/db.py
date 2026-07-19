"""
App database (clients, filings, audit log) — SQLite, separate from
taxonomy.db. The audit log records every mapping confirmation with full
provenance (Guardrail 8): who confirmed what, when, from which source, with
which model/prompt.
"""

import os
import sqlite3
from datetime import datetime, timezone

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_APP_DB = os.path.join(REPO_ROOT, "data", "app.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS clients (
    cin       TEXT PRIMARY KEY,
    name      TEXT NOT NULL,
    taxonomy  TEXT NOT NULL DEFAULT 'C&I',
    created   TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS filings (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    cin       TEXT NOT NULL,
    fy        TEXT NOT NULL,
    status    TEXT NOT NULL DEFAULT 'started',
    created   TEXT NOT NULL,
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
    con.commit()


# ---- clients / filings -------------------------------------------------
def upsert_client(con, cin, name, taxonomy="C&I"):
    con.execute(
        "INSERT INTO clients(cin,name,taxonomy,created) VALUES(?,?,?,?) "
        "ON CONFLICT(cin) DO UPDATE SET name=excluded.name, "
        "taxonomy=excluded.taxonomy",
        (cin, name, taxonomy, _utc()))
    con.commit()


def get_client(con, cin):
    r = con.execute("SELECT * FROM clients WHERE cin=?", (cin,)).fetchone()
    return dict(r) if r else None


def list_clients(con):
    """All known clients (cin + name) for the Start screen's returning-client
    dropdown, ordered by name."""
    rows = con.execute("SELECT cin, name FROM clients ORDER BY name").fetchall()
    return [dict(r) for r in rows]


def start_filing(con, cin, fy):
    con.execute(
        "INSERT INTO filings(cin,fy,status,created) VALUES(?,?,?,?) "
        "ON CONFLICT(cin,fy) DO NOTHING", (cin, fy, "started", _utc()))
    con.commit()
    r = con.execute("SELECT * FROM filings WHERE cin=? AND fy=?",
                    (cin, fy)).fetchone()
    return dict(r)


def set_filing_status(con, cin, fy, status):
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
