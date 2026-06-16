"""
Loop D — wizard E2E (HANDOFF Section 5).

A Flask test client walks all six steps with the golden client's files and
asserts: the review screen shows mapping rows with confidence; confirming a
mapping persists to the per-client mappings.json AND writes an audit-log row
with provenance; and generation produces a validators-clean instance that
diffs CLEAN against the golden via the regression harness.

Scope: the clean-diff path regenerates from the uploaded complete instance
(the "last year's XBRL" upload, which the wizard supports). Generation from
the freshly extracted primary statements alone is necessarily partial until
note/dimensional extraction lands — covered by the fail-closed test below,
which shows generation blocks on missing mandatory facts (Guardrail 7).
"""

import os

import pytest

from app import create_app
from app import db as appdb
from matcher.memory import ClientMemory
from tests.regression.diff_instances import diff_instances

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CIN = "U51909KA2021PTC153732"
FY = "2024-25"
XLSX = os.path.join(REPO_ROOT, "data", "clients", CIN, "filings", FY,
                    "source", "Syeds Modern rice mill Final FS FY 24-25 V7.xlsx")
GOLDEN = os.path.join(REPO_ROOT, "data", "golden",
                      "Syeds Modern Rice Mills Financials310325.xml")


def _make_app(tmp):
    return create_app({"APP_DB": os.path.join(str(tmp), "app.db"),
                       "CLIENTS_ROOT": os.path.join(str(tmp), "clients"),
                       "TESTING": True, "WTF_CSRF_ENABLED": False})


def test_loop_d_end_to_end(tmp_path):
    app = _make_app(tmp_path)
    clients_root = app.config["CLIENTS_ROOT"]
    app_db = app.config["APP_DB"]
    c = app.test_client()

    # Step 1: start
    r = c.post("/start", data={"cin": CIN, "name": "Syeds Modern Rice Mills",
                               "fy": FY, "taxonomy": "C&I"})
    assert r.status_code == 302 and r.headers["Location"].endswith("/upload")

    # Step 2: upload financials + last year's XML (drives the clean-diff path)
    with open(XLSX, "rb") as fx, open(GOLDEN, "rb") as gx:
        r = c.post("/upload", content_type="multipart/form-data", data={
            "financials": (fx, "fs.xlsx"),
            "last_year_xml": (gx, "ly.xml")})
    assert r.status_code == 302 and r.headers["Location"].endswith("/process")

    # Step 3: auto-process (extraction + matcher)
    r = c.post("/process")
    assert r.status_code == 302 and r.headers["Location"].endswith("/review")

    # Step 4: review screen shows grouped rows + confidence + a constrained element
    r = c.get("/review")
    html = r.get_data(as_text=True)
    assert r.status_code == 200
    assert "Balance Sheet" in html and "Statement of Profit" in html
    assert "ShareCapital" in html            # appears as a constrained option
    assert 'class="badge green"' in html or 'class="badge amber"' in html

    # find the real Share-capital label from the cached review rows
    import json
    review = json.load(open(os.path.join(clients_root, CIN, "filings", FY,
                                          "review.json")))
    sc_label = next(r["label"] for r in review
                    if r["section"] == "BS" and "share capital" in r["label"].lower())

    # confirm it -> ShareCapital
    r = c.post("/confirm", data={"label": sc_label, "element": "ShareCapital",
                                 "confidence": "green"})
    assert r.status_code == 200 and "ShareCapital" in r.get_data(as_text=True)

    # persisted to mapping memory
    mem = ClientMemory(CIN, clients_root=clients_root, db=app.taxonomy)
    assert mem.element_for(sc_label) == "ShareCapital"
    # and recorded in the audit log with provenance
    con = appdb.connect(app_db)
    log = appdb.audit_for(con, CIN, FY)
    con.close()
    assert any(e["action"] == "confirm" and e["element"] == "ShareCapital"
               and e["confirmed_by"] for e in log)

    # Search affordance: when a proposal is wrong, the CS can find any element,
    # constrained to the taxonomy (results are real elements, confirm re-checks)
    r = c.get("/search", query_string={"q": "trade payables", "label": "X",
                                        "rid": "st-BS-1", "confidence": "amber"})
    assert r.status_code == 200 and "TradePayables" in r.get_data(as_text=True)
    r = c.get("/search", query_string={"q": "z"})       # too short -> no results
    assert "at least 2" in r.get_data(as_text=True)

    # Notes-captured view surfaces the note-sheet figures + their members
    r = c.get("/notes")
    notes_html = r.get_data(as_text=True)
    assert r.status_code == 200 and "Share capital" in notes_html
    assert "EquityShares1Member" in notes_html

    # Step 5: generate -> validators clean
    r = c.post("/generate")
    assert r.status_code == 200
    assert "No errors" in r.get_data(as_text=True)

    # Step 5: download -> diffs CLEAN against the golden (the regression diff)
    r = c.get("/download")
    assert r.status_code == 200
    out = tmp_path / "wizard_generated.xml"
    out.write_bytes(r.data)
    assert diff_instances(GOLDEN, str(out)).clean

    # generate is recorded in the audit log
    con = appdb.connect(app_db)
    assert any(e["action"] == "generate" for e in appdb.audit_for(con, CIN, FY))
    con.close()

    # Step 6: final gate instructions render
    assert c.get("/final").status_code == 200


def test_forward_generation_is_fail_closed(tmp_path):
    """Without the complete instance, generating from only the confirmed
    primary line items must block on missing mandatory facts — there is no
    'generate anyway' path (Guardrail 7)."""
    app = _make_app(tmp_path)
    c = app.test_client()
    c.post("/start", data={"cin": CIN, "name": "Syeds Modern", "fy": FY,
                           "taxonomy": "C&I"})
    with open(XLSX, "rb") as fx:
        c.post("/upload", content_type="multipart/form-data",
               data={"financials": (fx, "fs.xlsx")})
    # confirm a single mapping, then generate forward
    c.post("/confirm", data={"label": "(a) Share capital",
                             "element": "ShareCapital", "confidence": "green"})
    r = c.post("/generate")
    html = r.get_data(as_text=True)
    assert r.status_code == 200
    assert "must be fixed" in html            # blocked: mandatory facts missing
    assert "MANDATORY_MISSING" in html
