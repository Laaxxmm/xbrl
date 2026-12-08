"""Every real client filing in data/app.db, rebuilt from its own workbook.

Client data is gitignored, so this skips cleanly on a fresh checkout. The
point is the regression it catches: a filing the tool has marked 'generated'
must still build with ZERO errors after any change to extraction, proposals,
generation or validators. Filings with open decisions are still exercised
(they must not crash); their errors are the CS's next decisions, not a test
failure.

Run it alone with:
    python3 -m pytest -q tests/test_client_filings.py
"""

import json
import os
import sqlite3

import pytest

from app import db as appdb
from app.services import generate_from_confirmed
from matcher.memory import ClientMemory

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP_DB = os.path.join(REPO_ROOT, "data", "app.db")
CLIENTS = os.path.join(REPO_ROOT, "data", "clients")


def _filings() -> list:
    if not os.path.exists(APP_DB):
        return []
    con = sqlite3.connect(APP_DB)
    con.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in con.execute(
            "SELECT f.cin, f.fy, f.nature, f.status, c.name "
            "FROM filings f JOIN clients c ON c.cin = f.cin "
            "ORDER BY c.name, f.fy")]
    finally:
        con.close()


FILINGS = _filings()
IDS = [f"{f['name']} {f['fy']}" for f in FILINGS]


def _paths(filing) -> dict:
    base = appdb.filing_dir(CLIENTS, filing["cin"], filing["fy"], filing["nature"])
    up = os.path.join(base, "uploads")
    files = sorted(os.listdir(up)) if os.path.isdir(up) else []
    xlsx = next((os.path.join(up, x) for want in (".xlsx", ".xls") for x in files
                 if x.startswith("financials_") and x.lower().endswith(want)), None)
    last_year = next((os.path.join(up, x) for x in files
                      if x.startswith("last_year_xml_") and x.lower().endswith(".xml")),
                     None)
    docs = {}
    for x in files:
        for src in ("directors_report", "auditors_report"):
            if src not in docs and x.startswith(src + "_") and x.lower().endswith(".docx"):
                docs[src] = os.path.join(up, x)
    sheet = os.path.join(base, "sheet_config.json")
    notes = os.path.join(base, "review_notes.json")
    overrides = note_lines = None
    if os.path.exists(sheet):
        with open(sheet) as fh:
            overrides = json.load(fh)
    if os.path.exists(notes):
        with open(notes) as fh:
            note_lines = json.load(fh)
    return {
        "xlsx": xlsx,
        "last_year_xml": last_year,
        "report_docx": docs or None,
        "overrides": overrides,
        "note_lines": note_lines,
    }


def _adopted(filing) -> bool:
    """True when this filing's XML is an accepted reference the CS adopted
    and no workbook generation has replaced it since."""
    if not os.path.exists(APP_DB):
        return False
    con = sqlite3.connect(APP_DB)
    con.row_factory = sqlite3.Row
    try:
        rows = list(con.execute(
            "SELECT action FROM audit_log WHERE cin=? AND fy=? AND nature=? "
            "AND action IN ('adopt_reference', 'generate') ORDER BY id DESC LIMIT 1",
            (filing["cin"], filing["fy"], filing["nature"])))
    except sqlite3.OperationalError:
        return False
    finally:
        con.close()
    return bool(rows) and rows[0]["action"] == "adopt_reference"


@pytest.mark.skipif(not FILINGS, reason="no client filings on this machine")
@pytest.mark.parametrize("filing", FILINGS, ids=IDS)
def test_a_real_filing_still_builds_from_its_workbook(filing, db):
    paths = _paths(filing)
    if paths["xlsx"] is None:
        pytest.skip("no workbook uploaded")
    mem = ClientMemory(filing["cin"], clients_root=CLIENTS, db=db,
                       nature=filing["nature"])
    out = generate_from_confirmed(
        paths["xlsx"], filing["fy"], filing["cin"], mem, db,
        report_docx=paths["report_docx"], overrides=paths["overrides"],
        last_year_xml=paths["last_year_xml"], note_lines=paths["note_lines"])
    report = out["report"]
    if _adopted(filing):
        # the filing on disk is an accepted reference the CS adopted, so
        # 'generated' says nothing about the workbook path: it may still have
        # decisions open. It must still build a report.
        assert out["fact_count"] >= 0
    elif filing["status"] == "generated":
        assert report.errors == [], (
            f"{filing['name']} {filing['fy']} was generated but now reports "
            f"{len(report.errors)} errors: "
            + "; ".join(f"{e.code} {e.element or ''}" for e in report.errors[:5]))
    else:
        # open decisions or a known blocker: it must still build a report
        assert out["fact_count"] >= 0
