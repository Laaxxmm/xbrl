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
    nature    TEXT NOT NULL DEFAULT 'standalone',   -- standalone | consolidated
    status    TEXT NOT NULL DEFAULT 'started',
    created   TEXT NOT NULL,
    UNIQUE(cin, fy, nature)
);
CREATE TABLE IF NOT EXISTS audit_log (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    cin          TEXT NOT NULL,
    fy           TEXT,
    nature       TEXT NOT NULL DEFAULT 'standalone',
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
    migrate(con)


def _columns(con, table) -> set:
    return {r[1] for r in con.execute(f"PRAGMA table_info({table})")}


def migrate(con: sqlite3.Connection):
    """Bring an app.db written before filings had a nature up to SCHEMA, in
    one transaction (all or nothing). Every existing filing and audit row
    becomes standalone — all of them were. `filings` is rebuilt because its
    old UNIQUE(cin, fy) would refuse a company's consolidated filing for a
    year it already has a standalone one, and SQLite cannot drop a table
    constraint in place; the rows keep their ids."""
    if "nature" in _columns(con, "filings") and "nature" in _columns(con, "audit_log"):
        return                                   # the usual case: no lock taken
    ddl = SCHEMA.split("CREATE TABLE IF NOT EXISTS filings", 1)[1].split(";", 1)[0]
    con.execute("BEGIN IMMEDIATE")
    try:
        # read again under the lock: another process starting at the same
        # moment may have migrated between the check above and BEGIN
        old_filings = "nature" not in _columns(con, "filings")
        old_audit = "nature" not in _columns(con, "audit_log")
        if old_filings:
            con.execute("CREATE TABLE filings_new" + ddl)
            con.execute("INSERT INTO filings_new(id, cin, fy, nature, status, created) "
                        "SELECT id, cin, fy, ?, status, created FROM filings", (STANDALONE,))
            con.execute("DROP TABLE filings")
            con.execute("ALTER TABLE filings_new RENAME TO filings")
        if old_audit:
            con.execute("ALTER TABLE audit_log ADD COLUMN nature TEXT NOT NULL "
                        f"DEFAULT '{STANDALONE}'")
        con.commit()
    except BaseException:
        con.rollback()
        raise


# ---- which filing: (CIN, fy, nature) ------------------------------------
# MCA takes a company's standalone and consolidated statements as two
# AOC-4 XBRL instances for the same year: two filings, each with its own
# folder. The standalone one keeps the folder every filing had before
# filings had a nature, so nothing on disk moves.
from matcher.memory import NATURES, STANDALONE   # noqa: E402 - one list of natures
CONSOLIDATED = NATURES[1]


def filing_dir(clients_root: str, cin: str, fy: str, nature: str = STANDALONE) -> str:
    """The ONE place a filing's folder is named: <CIN>/filings/<fy> for the
    standalone filing, <CIN>/filings/<fy>-consolidated for the consolidated."""
    if nature not in NATURES:
        raise ValueError(f"unknown nature of report {nature!r}")
    return os.path.join(clients_root, cin, "filings",
                        fy if nature == STANDALONE else f"{fy}-{nature}")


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
    natures = {}
    for r in con.execute("SELECT DISTINCT cin, nature FROM filings"):
        natures.setdefault(r["cin"], set()).add(r["nature"])
    # one entry per nature the client has filed (a client with no filing
    # row yet: standalone, the default)
    return [{**dict(r), "nature": n} for r in rows
            for n in NATURES if n in natures.get(r["cin"], {STANDALONE})]


def start_filing(con, cin, fy, nature=STANDALONE):
    if nature not in NATURES:
        raise ValueError(f"unknown nature of report {nature!r}")
    con.execute(
        "INSERT INTO filings(cin,fy,nature,status,created) VALUES(?,?,?,?,?) "
        "ON CONFLICT(cin,fy,nature) DO NOTHING", (cin, fy, nature, "started", _utc()))
    con.commit()
    r = con.execute("SELECT * FROM filings WHERE cin=? AND fy=? AND nature=?",
                    (cin, fy, nature)).fetchone()
    return dict(r)


def set_filing_status(con, cin, fy, status, nature=STANDALONE):
    con.execute("UPDATE filings SET status=? WHERE cin=? AND fy=? AND nature=?",
                (status, cin, fy, nature))
    con.commit()


def reconcile_generated(con, clients_root: str) -> int:
    """Keep a filing's status true to the file on disk. A filing marked
    'generated' with no generated.xml (deleted, or a regeneration that was
    blocked) would promise a download that isn't there; a filing with a
    generated.xml is 'generated'. Called at app startup. Returns how many
    rows changed."""
    changed = 0
    for r in con.execute("SELECT cin, fy, nature, status FROM filings").fetchall():
        has_xml = os.path.exists(os.path.join(
            filing_dir(clients_root, r["cin"], r["fy"], r["nature"]),
            "generated.xml"))
        if has_xml and r["status"] != "generated":
            want = "generated"
        elif not has_xml and r["status"] == "generated":
            want = "has_errors"
        else:
            continue
        con.execute("UPDATE filings SET status=? WHERE cin=? AND fy=? AND nature=?",
                    (want, r["cin"], r["fy"], r["nature"]))
        changed += 1
    if changed:
        con.commit()
    return changed


# ---- audit log ---------------------------------------------------------
def log_audit(con, cin, fy, action, *, label=None, element=None, source=None,
              confidence=None, model=None, prompt_hash=None, confirmed_by=None,
              nature=STANDALONE):
    con.execute(
        "INSERT INTO audit_log(cin,fy,nature,action,label,element,source,confidence,"
        "model,prompt_hash,confirmed_by,ts) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        (cin, fy, nature, action, label, element, source, confidence, model,
         prompt_hash, confirmed_by, _utc()))
    con.commit()


def audit_for(con, cin, fy=None, nature=None):
    """A client's audit rows, optionally for one year and one nature."""
    sql, args = "SELECT * FROM audit_log WHERE cin=?", [cin]
    for col, v in (("fy", fy), ("nature", nature)):
        if v is not None:
            sql += f" AND {col}=?"
            args.append(v)
    return [dict(r) for r in con.execute(sql + " ORDER BY id", args).fetchall()]
