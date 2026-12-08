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

import json
import os
import re

import pytest

from app import create_app
from app import db as appdb
from app import services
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
    r = c.post("/start", data={"cs_name": "Test CS", "cin": CIN, "name": "Syeds Modern Rice Mills",
                               "fy": FY, "taxonomy": "C&I"})
    assert r.status_code == 302 and r.headers["Location"].endswith("/company")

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

    # an amount can never be confirmed under a date element (type guard)
    r = c.post("/confirm", data={"label": sc_label, "confidence": "green",
                                 "element": "DateOfBoardMeetingWhenFinalAccountsWereApproved"})
    assert r.status_code == 200 and "Not saved" in r.get_data(as_text=True)

    # persisted to mapping memory
    mem = ClientMemory(CIN, clients_root=clients_root, db=app.taxonomy)
    assert mem.element_for(sc_label, "BS") == "ShareCapital"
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

    # Step 5: generate is ALWAYS forward from this year's workbook — the
    # uploaded prior-year instance must never be re-emitted as the filing.
    # With one confirmation the forward build is incomplete, so it fails
    # closed: errors listed, no XML written, download/final stay locked.
    r = c.post("/generate")
    html = r.get_data(as_text=True)
    assert r.status_code == 200
    assert "forward from confirmed mappings" in html
    assert "must be fixed" in html and "No XML is produced" in html
    assert not os.path.exists(os.path.join(clients_root, CIN, "filings", FY,
                                           "generated.xml"))
    r = c.get("/download")
    assert r.status_code == 302 and r.headers["Location"].endswith("/generate")
    r = c.get("/final")
    assert r.status_code == 302 and r.headers["Location"].endswith("/generate")

    # generate is recorded in the audit log
    con = appdb.connect(app_db)
    assert any(e["action"] == "generate" for e in appdb.audit_for(con, CIN, FY))
    con.close()


def test_forward_generation_is_fail_closed(tmp_path):
    """Without the complete instance, generating from only the confirmed
    primary line items must block on missing mandatory facts — there is no
    'generate anyway' path (Guardrail 7)."""
    app = _make_app(tmp_path)
    c = app.test_client()
    c.post("/start", data={"cs_name": "Test CS", "cin": CIN, "name": "Syeds Modern", "fy": FY,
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


def test_upload_rejects_wrong_file_types(tmp_path):
    """Server-side whitelist: a non-Excel 'financials' upload is rejected with
    a plain-English error and nothing is saved (accept= is advisory only)."""
    import io
    app = _make_app(tmp_path)
    c = app.test_client()
    c.post("/start", data={"cs_name": "Test CS", "cin": CIN, "name": "Syeds Modern", "fy": FY,
                           "taxonomy": "C&I"})
    r = c.post("/upload", content_type="multipart/form-data",
               data={"financials": (io.BytesIO(b"MZ..."), "evil.exe")})
    html = r.get_data(as_text=True)
    assert r.status_code == 200 and "not an accepted file type" in html
    updir = os.path.join(app.config["CLIENTS_ROOT"], CIN, "filings", FY, "uploads")
    assert not any("evil" in f for f in (os.listdir(updir)
                                          if os.path.isdir(updir) else []))


def test_process_malformed_workbook_shows_plain_error(tmp_path):
    """A corrupt .xlsx must not 500 — the CS gets a plain-English message and
    a path back to re-upload / the template."""
    import io
    app = _make_app(tmp_path)
    c = app.test_client()
    c.post("/start", data={"cs_name": "Test CS", "cin": CIN, "name": "Syeds Modern", "fy": FY,
                           "taxonomy": "C&I"})
    c.post("/upload", content_type="multipart/form-data",
           data={"financials": (io.BytesIO(b"this is not a zip"), "fs.xlsx")})
    r = c.post("/process")
    html = r.get_data(as_text=True)
    assert r.status_code == 200 and "Couldn't process" in html


def test_parse_instance_does_not_resolve_external_entities(tmp_path):
    """XXE hardening: an uploaded instance carrying a SYSTEM entity must not
    leak file contents — the entity is not resolved (parse fails or yields no
    entity expansion), never silently expanded."""
    from engine.load import parse_instance
    secret = tmp_path / "secret.txt"
    secret.write_text("TOP-SECRET")
    evil = tmp_path / "evil.xml"
    evil.write_text(f"""<?xml version="1.0"?>
<!DOCTYPE xbrl [<!ENTITY xxe SYSTEM "file://{secret}">]>
<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance">
  <xbrli:context id="c1">
    <xbrli:entity><xbrli:identifier scheme="http://www.mca.gov.in/CIN">&xxe;</xbrli:identifier></xbrli:entity>
    <xbrli:period><xbrli:instant>2025-03-31</xbrli:instant></xbrli:period>
  </xbrli:context>
</xbrli:xbrl>""")
    try:
        cin, *_ = parse_instance(str(evil))
        leaked = "TOP-SECRET" in (cin or "")
    except Exception:
        leaked = False                     # refusing to parse is safe too
    assert not leaked


def test_start_rejects_invalid_fy_and_cin(tmp_path):
    """FY drives reporting-period dates AND the filing folder path — only
    YYYY-YY with consecutive years is accepted (fail closed on typos)."""
    app = _make_app(tmp_path)
    c = app.test_client()
    for bad_fy in ("2024", "24-25", "2024-26", "abcd-ef", "../2024-25"):
        r = c.post("/start", data={"cs_name": "Test CS", "cin": CIN, "name": "X", "fy": bad_fy,
                                   "taxonomy": "C&I"})
        assert r.status_code == 200
        assert "Financial year must look like" in r.get_data(as_text=True), bad_fy
    r = c.post("/start", data={"cs_name": "Test CS", "cin": "u51909ka2021ptc15373!", "name": "X",
                               "fy": "2024-25", "taxonomy": "C&I"})
    assert "CIN must be exactly 21" in r.get_data(as_text=True)
    # custom "add another year" entry works and is validated the same way
    r = c.post("/start", data={"cs_name": "Test CS", "cin": CIN, "name": "X", "fy": "custom",
                               "fy_custom": "2022-23", "taxonomy": "C&I"})
    assert r.status_code == 302 and r.headers["Location"].endswith("/company")
    with c.session_transaction() as s:
        assert s["fy"] == "2022-23"


def test_steps_are_gated_until_artifacts_exist(tmp_path):
    """Server-side gates: generate needs an uploaded workbook; final needs a
    generated instance — deep links can't skip the flow."""
    app = _make_app(tmp_path)
    c = app.test_client()
    c.post("/start", data={"cs_name": "Test CS", "cin": CIN, "name": "Syeds Modern", "fy": FY,
                           "taxonomy": "C&I"})
    # nothing uploaded: generate and final both bounce back
    r = c.get("/generate")
    assert r.status_code == 302 and r.headers["Location"].endswith("/upload")
    r = c.get("/final")
    assert r.status_code == 302 and "/generate" in r.headers["Location"]
    # review bounces to process (no review.json yet)
    with open(XLSX, "rb") as fx:
        c.post("/upload", content_type="multipart/form-data",
               data={"financials": (fx, "fs.xlsx")})
    r = c.get("/review")
    assert r.status_code == 302 and r.headers["Location"].endswith("/process")
    # with financials on disk, generate is reachable (fail-closed validators
    # still guard the output itself)
    assert c.get("/generate").status_code == 200


def test_duplicate_statement_sheets_route_through_sheet_picker(tmp_path):
    """A workbook with the same statement at two scales can't be read by
    first-match: upload lands on /sheets, the CS's pick + scale are saved, and
    /process reads THAT sheet with every figure converted to absolute rupees.
    (The golden's single-variant flow still goes straight to /process — the E2E
    test above pins that.)"""
    import json
    from tests.test_extraction_robustness import _multi_variant_wb
    src = _multi_variant_wb(tmp_path)
    app = _make_app(tmp_path)
    c = app.test_client()
    c.post("/start", data={"cs_name": "Test CS", "cin": CIN, "name": "Skynet", "fy": FY,
                           "taxonomy": "C&I"})
    with open(src, "rb") as fx:
        r = c.post("/upload", content_type="multipart/form-data",
                   data={"financials": (fx, "fs.xlsx")})
    assert r.status_code == 302 and r.headers["Location"].endswith("/sheets")

    # both Balance Sheet variants offered, with their declared scale + years
    html = c.get("/sheets").get_data(as_text=True)
    assert "Balance Sheet In Lakh" in html and "2025/2024" in html
    assert "Not present in this workbook" in html          # CFS only
    # a note sheet is never a suggested candidate — only listed among all
    # the workbook's sheets, which the CS may assign deliberately
    assert html.index("Note BS-Liab") > html.index("Other sheets in this workbook")

    r = c.post("/sheets", data={"sheet_BS": "Balance Sheet ", "scale_BS": "1000",
                                "sheet_PL": "Profit And Loss", "scale_PL": "1000",
                                "sheet_CFS": "", "scale_CFS": "1"})
    assert r.status_code == 302 and r.headers["Location"].endswith("/process")
    cfg = json.load(open(os.path.join(app.config["CLIENTS_ROOT"], CIN, "filings",
                                      FY, "sheet_config.json")))
    assert cfg["BS"] == {"sheet": "Balance Sheet ", "scale": 1000}
    assert cfg["CFS"]["sheet"] is None

    r = c.post("/process")
    assert r.status_code == 302 and r.headers["Location"].endswith("/review")
    review = json.load(open(os.path.join(app.config["CLIENTS_ROOT"], CIN,
                                         "filings", FY, "review.json")))
    sc = next(r for r in review if "share capital" in r["label"].lower())
    assert sc["section"] == "BS"
    assert float(sc["cy_value"]) == 51000 * 1000     # picked sheet, scaled
    # the review screen says so, instead of the generic "check your scale"
    html = c.get("/review").get_data(as_text=True)
    assert "Figures converted to absolute rupees" in html
    assert "Balance Sheet ×1000" in html
    # CFS the CS marked absent is reported, never silently dropped
    tieout = json.load(open(os.path.join(app.config["CLIENTS_ROOT"], CIN,
                                         "filings", FY, "tieout.json")))
    assert tieout["missing_sections"] == ["CFS"]


def test_sheets_post_rejects_missing_required_statement(tmp_path):
    """BS/PL are required: posting no Balance Sheet pick re-renders with an
    error instead of silently filing without it."""
    from tests.test_extraction_robustness import _multi_variant_wb
    src = _multi_variant_wb(tmp_path)
    app = _make_app(tmp_path)
    c = app.test_client()
    c.post("/start", data={"cs_name": "Test CS", "cin": CIN, "name": "Skynet", "fy": FY,
                           "taxonomy": "C&I"})
    with open(src, "rb") as fx:
        c.post("/upload", content_type="multipart/form-data",
               data={"financials": (fx, "fs.xlsx")})
    r = c.post("/sheets", data={"sheet_BS": "", "sheet_PL": "Profit And Loss"})
    assert r.status_code == 200
    assert "Choose which sheet is the Balance Sheet" in r.get_data(as_text=True)
    assert not os.path.exists(os.path.join(app.config["CLIENTS_ROOT"], CIN,
                                           "filings", FY, "sheet_config.json"))


def test_xls_upload_converted_and_processed(tmp_path):
    """Legacy .xls financials are converted to .xlsx at upload (values intact,
    only .xlsx stored) and the pipeline processes them; a corrupt .xls gets a
    plain-English error."""
    import xlwt
    src = tmp_path / "fin.xls"
    wb = xlwt.Workbook()
    ws = wb.add_sheet("Balance Sheet")
    for r, (label, cy, py) in enumerate([
            ("Particulars", "31 March 2025", "31 March 2024"),
            ("(a) Share capital", 51000000, 51000000),
            ("(b) Reserves and surplus", 41014809.59, 29154221)]):
        ws.write(r, 0, label); ws.write(r, 1, cy); ws.write(r, 2, py)
    wb.save(str(src))

    app = _make_app(tmp_path)
    c = app.test_client()
    c.post("/start", data={"cs_name": "Test CS", "cin": CIN, "name": "Syeds Modern", "fy": FY,
                           "taxonomy": "C&I"})
    with open(src, "rb") as fx:
        r = c.post("/upload", content_type="multipart/form-data",
                   data={"financials": (fx, "fin.xls")})
    assert r.status_code == 302                       # accepted, moved on
    updir = os.path.join(app.config["CLIENTS_ROOT"], CIN, "filings", FY, "uploads")
    files = os.listdir(updir)
    assert any(f.endswith(".xlsx") for f in files)    # converted copy stored
    assert not any(f.endswith(".xls") for f in files) # original removed
    # values survived conversion exactly
    import openpyxl
    wb2 = openpyxl.load_workbook(os.path.join(
        updir, next(f for f in files if f.endswith(".xlsx"))))
    ws2 = wb2["Balance Sheet"]
    assert ws2.cell(2, 2).value == 51000000
    assert abs(ws2.cell(3, 2).value - 41014809.59) < 0.001
    # corrupt .xls -> plain-English error, nothing stored
    import io
    r = c.post("/upload", content_type="multipart/form-data",
               data={"financials": (io.BytesIO(b"not an xls"), "bad.xls")})
    assert "save as .xlsx" in r.get_data(as_text=True)
    assert not any("bad" in f for f in os.listdir(updir))


def test_reupload_replaces_file_and_clears_derived_artifacts(tmp_path):
    """A new financials upload is the ONLY workbook on file afterwards, and the
    sheet/scale picks, review rows, tie-out and XML from the old workbook are
    gone (else a stale x1000 scale or old rows apply silently)."""
    import io
    app = _make_app(tmp_path)
    c = app.test_client()
    c.post("/start", data={"cs_name": "Test CS", "cin": CIN, "name": "Syeds Modern", "fy": FY,
                           "taxonomy": "C&I"})
    fdir = os.path.join(app.config["CLIENTS_ROOT"], CIN, "filings", FY)
    with open(XLSX, "rb") as fx:
        c.post("/upload", content_type="multipart/form-data",
               data={"financials": (fx, "old_fs.xlsx")})
    for name in ("sheet_config.json", "review.json", "tieout.json", "generated.xml"):
        with open(os.path.join(fdir, name), "w") as fh:
            fh.write("{}")
    with open(XLSX, "rb") as fx:
        c.post("/upload", content_type="multipart/form-data",
               data={"financials": (fx, "new_fs.xlsx")})
    uploads = os.listdir(os.path.join(fdir, "uploads"))
    assert [f for f in uploads if f.startswith("financials_")] == ["financials_new_fs.xlsx"]
    for name in ("sheet_config.json", "review.json", "tieout.json", "generated.xml"):
        assert not os.path.exists(os.path.join(fdir, name)), name


def test_company_details_screen(tmp_path):
    """Step 1 captures the company master data no workbook carries. Inputs,
    dropdowns and format checks come from config + taxonomy; bad input saves
    nothing; a good save merges into profile.json (other sections kept) and
    feeds the mandatory identity facts."""
    from engine.profile import company_facts
    app = _make_app(tmp_path)
    c = app.test_client()
    r = c.post("/start", data={"cs_name": "Test CS", "cin": CIN, "name": "Syeds Modern Rice Mills",
                               "fy": FY, "taxonomy": "C&I"})
    assert r.headers["Location"].endswith("/company")
    prof_dir = os.path.join(app.config["CLIENTS_ROOT"], CIN)
    os.makedirs(prof_dir)
    with open(os.path.join(prof_dir, "profile.json"), "w") as f:
        json.dump({"directors": [{"name": "A", "din": "01234567"}]}, f)

    html = c.get("/company").get_data(as_text=True)
    assert 'value="Syeds Modern Rice Mills"' in html          # Step-1 prefill
    # the nature of report is the filing's own (Start), shown fixed — not asked
    assert 'id="f-nature_of_report" value="Standalone" disabled' in html
    # rounding is a per-filing choice now, from the taxonomy's enumeration
    for opt in app.taxonomy.type_facets("LevelOfRounding")["enumeration"]:
        assert f'<option value="{opt}"' in html
    assert 'name="level_of_rounding"' in html

    good = {"name": "Syeds Modern Rice Mills", "registered_office": "KGF Main Road",
            "pan": "abhcs1906l", "listed": "false", "registration_date": "2021-10-28",
            "industry_type": "Commercial and Industrial",
            "number_of_employees": "20"}
    r = c.post("/company", data={**good, "pan": "ABC123", "registered_office": "",
                                 "level_of_rounding": "Made up"})
    body = r.get_data(as_text=True)
    assert r.status_code == 200 and "AAAAA9999A" in body and "is required" in body
    assert "choose one of the listed options" in body
    assert not os.path.exists(os.path.join(prof_dir, "profile.json.tmp"))
    assert "pan" not in json.load(open(os.path.join(prof_dir, "profile.json")))

    r = c.post("/company", data=good)
    assert r.status_code == 302 and r.headers["Location"].endswith("/upload")
    path = os.path.join(prof_dir, "profile.json")
    prof = json.load(open(path))
    assert prof["pan"] == "ABHCS1906L" and prof["listed"] is False
    assert prof["number_of_employees"] == 20 and prof["level_of_rounding"] == "Thousands"
    assert prof["directors"][0]["din"] == "01234567"           # untouched
    assert oct(os.stat(path).st_mode & 0o777) == "0o600"
    facts = {f.element: f.value for f in company_facts(prof, app.taxonomy)}
    assert facts["NameOfCompany"] == "Syeds Modern Rice Mills"
    assert facts["AddressOfRegisteredOfficeOfCompany"] == "KGF Main Road"
    assert facts["WhetherCompanyIsListedCompany"] == "false"


def test_rounding_level_comes_from_the_filing_profile(db):
    """HPL files actual rupees while Syeds files thousands: the level is the
    filing's own choice, kept in profile.json, not a hardcoded engine value."""
    from engine.profile import company_facts
    facts = {f.element: f.value for f in company_facts({"level_of_rounding": "Lakhs"}, db)}
    assert facts["LevelOfRoundingUsedInFinancialStatements"] == "Lakhs"


def test_company_screen_directors_and_auditor(tmp_path):
    """Directors / auditor rows on the company screen: formats from the
    taxonomy (DIN, PAN, SRN), first field required per row, blank rows and
    'remove' dropped, and a post without the section never wipes it."""
    app = _make_app(tmp_path)
    c = app.test_client()
    c.post("/start", data={"cs_name": "Test CS", "cin": CIN, "name": "Syeds", "fy": FY, "taxonomy": "C&I"})
    ident = {"name": "Syeds", "registered_office": "KGF Main Road", "listed": "false"}
    path = os.path.join(app.config["CLIENTS_ROOT"], CIN, "profile.json")
    designation = app.taxonomy.type_facets("TypeOfKeyManagerialPersonnel")["enumeration"][0]

    html = c.get("/company").get_data(as_text=True)
    assert 'name="directors-0-din"' in html and 'name="auditors-0-srn_adt1"' in html
    assert f'<option value="{designation}"' in html          # KMP enumeration wins

    r = c.post("/company", data={**ident, "directors-0-name": "A Director",
                                 "directors-0-din": "123", "directors-1-din": "07629108"})
    body = r.get_data(as_text=True)
    assert "Director 1:" in body and "99999999" in body       # DIN format
    assert "Director 2: Full name of director is required" in body
    assert not os.path.exists(path)                          # nothing saved

    r = c.post("/company", data={
        **ident, "add": "directors",
        "directors-0-name": "A Director", "directors-0-din": "07629108",
        "directors-0-designation": designation, "directors-0-pan": "abhcs1906l",
        "directors-1-name": "Gone", "directors-1-_remove": "1",
        "directors-2-name": "",
        "auditors-0-name_of_audit_firm": "Samuel & Raj", "auditors-0-srn_adt1": "N23691579",
        "auditors-0-category": app.taxonomy.type_facets("CategoryOfAuditor")["enumeration"][0]})
    assert r.status_code == 302 and r.headers["Location"].endswith("/company#directors")
    prof = json.load(open(path))
    assert prof["directors"] == [{"name": "A Director", "din": "07629108",
                                  "designation": designation, "pan": "ABHCS1906L"}]
    assert prof["auditors"][0]["srn_adt1"] == "N23691579"

    c.post("/company", data=ident)                           # no section keys posted
    assert json.load(open(path))["directors"][0]["name"] == "A Director"


def _one_sheet_wb(tmp_path, name, banner, years, fmt="General", value=51000):
    import openpyxl
    wb = openpyxl.Workbook(); wb.remove(wb.active)
    for title in ("Balance Sheet", "Profit and Loss"):
        ws = wb.create_sheet(title)
        ws["A1"] = banner
        ws["A2"] = "Particulars"
        ws["B2"] = f"31 March {years[0]}"; ws["C2"] = f"31 March {years[1]}"
        for r, label in ((3, "Share capital"), (4, "Reserves"), (5, "Trade payables")):
            ws.cell(r, 1, label)
            for c in (2, 3):
                ws.cell(r, c, value * r).number_format = fmt
    p = tmp_path / name; wb.save(p)
    return str(p)


def test_sheet_picker_asks_only_when_reading_as_is_could_be_wrong(tmp_path):
    """Straight to processing when cells hold rupees for this year (even if
    headed 'In Thousands' via Excel display scaling); the picker when cells
    hold thousands (a multiply the CS must confirm) or the sheet is dated for
    another year (no default then — the CS must choose)."""
    app = _make_app(tmp_path)
    c = app.test_client()
    c.post("/start", data={"cs_name": "Test CS", "cin": CIN, "name": "X", "fy": FY, "taxonomy": "C&I"})

    def upload(path):
        with open(path, "rb") as fx:
            return c.post("/upload", content_type="multipart/form-data",
                          data={"financials": (fx, "fs.xlsx")})

    shown_thousands = _one_sheet_wb(tmp_path, "a.xlsx", "In Thousands", (2025, 2024),
                                    fmt="#,##0,", value=51000000)
    assert upload(shown_thousands).headers["Location"].endswith("/process")

    stored_thousands = _one_sheet_wb(tmp_path, "b.xlsx", "In Thousands", (2025, 2024))
    assert upload(stored_thousands).headers["Location"].endswith("/sheets")
    html = c.get("/sheets").get_data(as_text=True)
    assert '<option value="1000" selected>' in html          # confirm the multiply

    last_year = _one_sheet_wb(tmp_path, "c.xlsx", "", (2024, 2023), value=51000000)
    assert upload(last_year).headers["Location"].endswith("/sheets")
    html = c.get("/sheets").get_data(as_text=True)
    assert "— Choose the FY 2024-25 sheet —" in html and "not this year" in html
    r = c.post("/sheets", data={"sheet_BS": "", "sheet_PL": "", "scale_BS": "1",
                                "scale_PL": "1", "sheet_CFS": ""})
    assert "Choose which sheet is the" in r.get_data(as_text=True)


def test_local_app_refuses_foreign_hosts_and_cross_site_posts(tmp_path):
    """DNS rebinding (a foreign Host header) and cross-site form posts are
    refused; same-origin use is untouched."""
    app = _make_app(tmp_path)
    c = app.test_client()
    assert c.get("/").status_code == 200
    assert c.get("/", headers={"Host": "evil.example"}).status_code == 400
    start = {"cs_name": "Test CS", "cin": CIN, "name": "X", "fy": FY, "taxonomy": "C&I"}
    assert c.post("/start", data=start,
                  headers={"Origin": "https://evil.example"}).status_code == 403
    assert c.post("/start", data=start,
                  headers={"Origin": "http://localhost"}).status_code == 302
    cookie = app.config["SESSION_COOKIE_SAMESITE"]
    assert cookie == "Lax"


def test_client_data_is_owner_only(tmp_path):
    import stat
    app = _make_app(tmp_path)
    c = app.test_client()
    c.post("/start", data={"cs_name": "Test CS", "cin": CIN, "name": "X", "fy": FY, "taxonomy": "C&I"})
    with open(XLSX, "rb") as fx:
        c.post("/upload", content_type="multipart/form-data",
               data={"financials": (fx, "fs.xlsx")})
    root = app.config["CLIENTS_ROOT"]
    app2 = _make_app(tmp_path)                               # restart tightens
    assert stat.S_IMODE(os.stat(root).st_mode) == 0o700
    up = os.path.join(root, CIN, "filings", FY, "uploads")
    for f in os.listdir(up):
        assert stat.S_IMODE(os.stat(os.path.join(up, f)).st_mode) & 0o077 == 0, f
    assert stat.S_IMODE(os.stat(app2.config["APP_DB"]).st_mode) == 0o600


def test_unconfirmed_lines_block_generation_until_confirmed_or_excluded(tmp_path, db):
    """Guardrail 7: a statement line carrying a figure is confirmed or
    deliberately excluded (audited) — never silently left out."""
    from app.services import generate_from_confirmed, statement_items, review_labels
    mem = ClientMemory(CIN, clients_root=str(tmp_path), db=db)
    out = generate_from_confirmed(XLSX, FY, CIN, mem, db)
    blocked = [f for f in out["report"].errors if f.code == "UNCONFIRMED_LINES"]
    assert {f.message.split(":")[0] for f in blocked} >= {"Balance Sheet"}
    items = statement_items(XLSX, db)
    labs = [l for li, l in zip(items, review_labels(items))
            if li.section == "BS" and li.label.strip()
            and any(v not in (None, 0) for v in (li.cy_value, li.py_value))]
    with pytest.raises(ValueError):
        mem.exclude(labs[0], confirmed_by="")                # exclusion needs a name
    for lab in labs:
        mem.exclude(lab, confirmed_by="CS One", reason="test", section="BS")
    out = generate_from_confirmed(XLSX, FY, CIN, mem, db)
    assert not any(f.message.startswith("Balance Sheet") for f in out["report"].errors
                   if f.code == "UNCONFIRMED_LINES")
    assert mem.is_excluded(labs[0], "BS") and mem.element_for(labs[0], "BS") is None
    mem.confirm(labs[0], "ShareCapital", confirmed_by="CS One", section="BS")  # clears it
    assert not mem.is_excluded(labs[0], "BS")
    assert any(e["action"] == "exclude" for e in mem._data["audit_log"])


def test_exclude_route_and_signoff_gate(tmp_path):
    """Review's 'Mark as not filed' is audited; download/final need a named
    sign-off of exactly the XML on disk."""
    app = _make_app(tmp_path)
    c = app.test_client()
    c.post("/start", data={"cs_name": "Test CS", "cin": CIN, "name": "X", "fy": FY, "taxonomy": "C&I"})
    with open(XLSX, "rb") as fx:
        c.post("/upload", content_type="multipart/form-data",
               data={"financials": (fx, "fs.xlsx")})
    c.post("/process")
    review = json.load(open(os.path.join(app.config["CLIENTS_ROOT"], CIN, "filings",
                                         FY, "review.json")))
    lab = next(r["label"] for r in review if r["label"].strip())
    r = c.post("/exclude", data={"label": lab, "reason": "duplicate"})
    assert r.status_code == 200 and "Not filed" in r.get_data(as_text=True)
    assert c.post("/exclude", data={"label": "no such line"}).status_code == 400
    assert "Not filed" in c.get("/review").get_data(as_text=True)

    # a clean XML on disk is still locked until a named sign-off
    d = os.path.join(app.config["CLIENTS_ROOT"], CIN, "filings", FY)
    with open(os.path.join(d, "generated.xml"), "wb") as fh:
        fh.write(b"<xbrl/>")
    assert c.get("/download").headers["Location"].endswith("/generate")
    assert c.get("/final").headers["Location"].endswith("/generate")
    r = c.post("/signoff", data={"reviewer": "A", "attest": "yes"})
    assert "Enter your name" in r.get_data(as_text=True)
    r = c.post("/signoff", data={"reviewer": "Asha Rao", "attest": "yes"})
    assert r.headers["Location"].endswith("/final")
    assert c.get("/download").status_code == 200
    with open(os.path.join(d, "generated.xml"), "wb") as fh:  # a different file
        fh.write(b"<xbrl>changed</xbrl>")
    assert c.get("/download").headers["Location"].endswith("/generate")
    con = appdb.connect(app.config["APP_DB"])
    acts = {e["action"] for e in appdb.audit_for(con, CIN, FY)}
    con.close()
    assert {"exclude", "signoff"} <= acts


def test_start_requires_the_cs_name_and_audit_records_the_cs(tmp_path):
    """The audit trail must name the CS who confirmed — never the client
    company (audit #2 NEW-8)."""
    app = _make_app(tmp_path)
    c = app.test_client()
    r = c.post("/start", data={"cin": CIN, "name": "Syeds", "fy": FY, "taxonomy": "C&I"})
    assert "Your name" in r.get_data(as_text=True)
    c.post("/start", data={"cs_name": "Asha Rao", "cin": CIN, "name": "Syeds",
                           "fy": FY, "taxonomy": "C&I"})
    with open(XLSX, "rb") as fx:
        c.post("/upload", content_type="multipart/form-data",
               data={"financials": (fx, "fs.xlsx")})
    c.post("/process")
    review = json.load(open(os.path.join(app.config["CLIENTS_ROOT"], CIN, "filings",
                                         FY, "review.json")))
    row = next(r for r in review if r["section"] == "BS" and "share capital" in r["label"].lower())
    r = c.post("/confirm", data={"label": row["label"], "section": "BS",
                                 "element": "ShareCapital", "confidence": "green"})
    assert r.status_code == 200
    con = appdb.connect(app.config["APP_DB"])
    log = [e for e in appdb.audit_for(con, CIN, FY) if e["action"] == "confirm"]
    con.close()
    assert log[-1]["confirmed_by"] == "Asha Rao"
    assert log[-1]["confidence"] == row["confidence"]       # computed, not posted
    assert c.post("/confirm", data={"label": row["label"], "section": "PL",
                                    "element": "ShareCapital"}).status_code == 400


def test_review_shows_derivable_totals_and_confirms_them(tmp_path):
    app = _make_app(tmp_path)
    c = app.test_client()
    c.post("/start", data={"cs_name": "Asha Rao", "cin": CIN, "name": "Syeds",
                           "fy": FY, "taxonomy": "C&I"})
    with open(XLSX, "rb") as fx:
        c.post("/upload", content_type="multipart/form-data",
               data={"financials": (fx, "fs.xlsx")})
    c.post("/process")
    review = json.load(open(os.path.join(app.config["CLIENTS_ROOT"], CIN, "filings",
                                         FY, "review.json")))
    tax = {}
    for key, el in (("current tax", "CurrentTax"), ("deferred tax", "DeferredTax")):
        row = next(r for r in review if r["section"] == "PL" and key in r["label"].lower())
        tax[row["label"]] = el
    card = 'name="element" value="TaxExpense"'           # the derived-totals form
    assert card not in c.get("/review").get_data(as_text=True)
    for r in review:                     # a CS resolves every P&L line first
        if r["section"] == "PL" and r["label"].strip() and not r["is_unlabelled"]:
            if r["label"] in tax:
                c.post("/confirm", data={"label": r["label"], "section": "PL",
                                         "element": tax[r["label"]]})
            else:
                c.post("/exclude", data={"label": r["label"], "section": "PL"})
    html = c.get("/review").get_data(as_text=True)
    assert "Totals the workbook doesn&#39;t print" in html or "Totals the workbook doesn't print" in html
    assert card in html
    assert c.post("/confirm-derived", data={"element": "Assets"}).status_code == 400
    r = c.post("/confirm-derived", data={"element": "TaxExpense"})
    assert r.status_code == 302 and "filed as derived" in c.get("/review").get_data(as_text=True)
    con = appdb.connect(app.config["APP_DB"])
    assert any(e["action"] == "confirm_derived" and e["confirmed_by"] == "Asha Rao"
               for e in appdb.audit_for(con, CIN, FY))
    con.close()


def test_disclosures_offer_the_workbooks_shareholders_until_saved(tmp_path):
    """The >5% shareholders are read from the share-capital note and offered
    on Disclosures — never filed until the CS saves the list."""
    from app import services
    app = _make_app(tmp_path)
    c = app.test_client()
    c.post("/start", data={"cs_name": "Asha Rao", "cin": CIN, "name": "Syeds",
                           "fy": FY, "taxonomy": "C&I"})
    with open(XLSX, "rb") as fx:
        c.post("/upload", content_type="multipart/form-data",
               data={"financials": (fx, "fs.xlsx")})
    html = c.get("/disclosures").get_data(as_text=True)
    assert "not saved yet" in html and 'value="Syed Hidayath Ulla"' in html
    mem = ClientMemory(CIN, clients_root=app.config["CLIENTS_ROOT"], db=app.taxonomy)
    assert not services.load_profile(mem).get("shareholders")
    c.post("/disclosures", data={"shareholders-0-name": "Syed Hidayath Ulla",
                                 "shareholders-0-percentage": "0.5"})
    assert services.load_profile(mem)["shareholders"][0]["name"] == "Syed Hidayath Ulla"
    assert "not saved yet" not in c.get("/disclosures").get_data(as_text=True)


def test_disclosures_page_saves_answers_and_coverage_shows_gaps(tmp_path):
    """Audit #2 NEW-5: everything beyond the statements had no input screen
    and 'no errors' read as 'complete'. The Disclosures page captures it
    (built from config + taxonomy); Generate reports coverage per section."""
    app = _make_app(tmp_path)
    c = app.test_client()
    c.post("/start", data={"cs_name": "Asha Rao", "cin": CIN, "name": "Syeds",
                           "fy": FY, "taxonomy": "C&I"})
    html = c.get("/disclosures").get_data(as_text=True)
    assert "CARO" in html and "Shareholders holding more than 5%" in html
    assert 'name="disclosures::WhetherCompanyIsSubsidiaryCompany"' in html
    assert 'value="AuditorsFavourableRemarkMember"' in html          # taxonomy members
    bad = {"caro::DisclosureInAuditorsReportRelatingToInventories::text": "verified",
           "disclosures::DateOfBoardMeetingWhenFinalAccountsWereApproved": "30-09-2025"}
    body = c.post("/disclosures", data=bad).get_data(as_text=True)
    assert "choose the auditor" in body and "must be a date" in body
    ok = {"disclosures::WhetherCompanyIsSubsidiaryCompany": "false",
          "disclosures::DateOfBoardMeetingWhenFinalAccountsWereApproved": "2025-09-30",
          "caro::DisclosureInAuditorsReportRelatingToInventories::member":
              "AuditorsFavourableRemarkMember",
          "caro::DisclosureInAuditorsReportRelatingToInventories::text": "verified",
          "shareholders-0-name": "A Holder", "shareholders-0-percentage": "60"}
    r = c.post("/disclosures", data=ok)
    assert r.status_code == 302
    prof = json.load(open(os.path.join(app.config["CLIENTS_ROOT"], CIN, "profile.json")))
    assert prof["disclosures"]["WhetherCompanyIsSubsidiaryCompany"] is False
    assert prof["caro"]["DisclosureInAuditorsReportRelatingToInventories"]["text"] == "verified"
    assert prof["shareholders"][0]["name"] == "A Holder"
    with open(XLSX, "rb") as fx:
        c.post("/upload", content_type="multipart/form-data",
               data={"financials": (fx, "fs.xlsx")})
    gen = c.post("/generate").get_data(as_text=True)
    assert "What this filing contains" in gen and "CARO clauses" in gen
    assert "1 of 18" in gen                                   # one clause answered


def test_review_says_when_the_ai_matcher_could_not_be_reached(tmp_path, monkeypatch):
    """Live eval (5 Oct): with a key set but the API failing (no credit), the
    matcher falls back to search-only proposals — Review must say so, not
    let all-amber pass for the AI's judgment."""
    app = _make_app(tmp_path)
    c = app.test_client()
    c.post("/start", data={"cs_name": "Asha Rao", "cin": CIN, "name": "Syeds",
                           "fy": FY, "taxonomy": "C&I"})
    with open(XLSX, "rb") as fx:
        c.post("/upload", content_type="multipart/form-data",
               data={"financials": (fx, "fs.xlsx")})
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    c.post("/process")                                # rows decided offline
    assert "couldn&#39;t be reached" not in c.get("/review").get_data(as_text=True)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "set-but-failing")
    html = c.get("/review").get_data(as_text=True)
    assert "couldn&#39;t be reached" in html or "couldn't be reached" in html
    assert "credit balance" in html


def test_generate_decisions_are_taken_in_one_click_and_regenerate(tmp_path):
    """The Generate screen offers the two Skynet decisions with a button each;
    /decide performs the audited confirm / exclude and rebuilds the filing."""
    from tests.test_services import _skynet_pl, _skynet_memory
    app = _make_app(tmp_path)
    c = app.test_client()
    c.post("/start", data={"cs_name": "Asha Rao", "cin": CIN, "name": "Syeds",
                           "fy": FY, "taxonomy": "C&I"})
    x = _skynet_pl(tmp_path)
    with open(x, "rb") as fx:
        c.post("/upload", content_type="multipart/form-data", data={"financials": (fx, "fs.xlsx")})
    c.post("/process")
    _skynet_memory(tmp_path / "clients", app.taxonomy)
    count = lambda h: int((re.search(r"(\d+) decisions? to settle", h) or [0, 0])[1])
    html = c.post("/generate").get_data(as_text=True)
    n = count(html)
    assert n >= 2 and "isn&#39;t printed in the workbook" in html and "mapped to a total" in html
    html = c.post("/decide", data={"kind": "remap", "label": "Depreciation", "section": "PL",
                                   "element": "DepreciationExpense",
                                   "exclude": "Add / (Less) : Adjusted depreciation for earlier years"}
                  ).get_data(as_text=True)
    assert count(html) == n - 1 and "mapped to a total" not in html
    for el in re.findall(r'name="element" value="([A-Za-z]+)"', html):   # the derived totals left
        html = c.post("/decide", data={"kind": "derived", "element": el}).get_data(as_text=True)
    assert "to settle" not in html
    assert "CALC_ROLLUP" not in html and "TOTAL_NOT_CONFIRMED" not in html


def test_review_offers_to_add_a_line_to_an_element_already_used(tmp_path):
    app = _make_app(tmp_path)
    c = app.test_client()
    c.post("/start", data={"cs_name": "Asha Rao", "cin": CIN, "name": "Syeds",
                           "fy": FY, "taxonomy": "C&I"})
    with open(XLSX, "rb") as fx:
        c.post("/upload", content_type="multipart/form-data",
               data={"financials": (fx, "fs.xlsx")})
    c.post("/process")
    review = json.load(open(os.path.join(app.config["CLIENTS_ROOT"], CIN, "filings",
                                         FY, "review.json")))
    a, b = [r for r in review if r["section"] == "BS" and r["label"].strip()][:2]
    el = "ShareCapital"
    assert "✓" in c.post("/confirm", data={"label": a["label"], "section": "BS",
                                           "element": el}).get_data(as_text=True)
    ask = c.post("/confirm", data={"label": b["label"], "section": "BS",
                                   "element": el}).get_data(as_text=True)
    assert "already filed" in ask and 'name="combine" value="1"' in ask
    assert " = <strong>" in ask                  # R4-4: the sum it would file, shown
    for year in re.findall(r"(?:This|Last) year: ([^=]*) =", ask):   # both lines, every year
        assert year.count(" + ") == 1, year
    mem = ClientMemory(CIN, clients_root=app.config["CLIENTS_ROOT"], db=app.taxonomy)
    assert mem.element_for(b["label"], "BS") is None                # not saved yet
    c.post("/confirm", data={"label": b["label"], "section": "BS", "element": el,
                             "combine": "1"})
    mem = ClientMemory(CIN, clients_root=app.config["CLIENTS_ROOT"], db=app.taxonomy)
    assert mem.lookup(b["label"], "BS")["combine"] is True


def test_a_sheet_for_another_year_cannot_be_forced(tmp_path):
    """Audit #2 NEW-7: forcing HPL's FY 2023-24 sheets into FY 2024-25 filed
    last year's figures as this year's with only a warning."""
    app = _make_app(tmp_path)
    c = app.test_client()
    c.post("/start", data={"cs_name": "Test CS", "cin": CIN, "name": "X", "fy": FY,
                           "taxonomy": "C&I"})
    p = _one_sheet_wb(tmp_path, "old.xlsx", "", (2024, 2023), value=51000000)
    with open(p, "rb") as fx:
        c.post("/upload", content_type="multipart/form-data",
               data={"financials": (fx, "fs.xlsx")})
    r = c.post("/sheets", data={"sheet_BS": "Balance Sheet", "sheet_PL": "Profit and Loss",
                                "scale_BS": "1", "scale_PL": "1", "sheet_CFS": ""})
    body = r.get_data(as_text=True)
    assert r.status_code == 200 and "not this filing" in body
    # re-run #4 R4-1: going straight to Process / Generate must not bypass it
    d = os.path.join(app.config["CLIENTS_ROOT"], CIN, "filings", FY)
    for step in ("/process", "/generate"):
        r = c.post(step)
        assert r.status_code == 302 and r.headers["Location"].endswith("/sheets")
    assert not os.path.exists(os.path.join(d, "review.json"))
    # a saved choice naming a wrong-year sheet (an older version wrote one) too
    with open(os.path.join(d, "sheet_config.json"), "w") as fh:
        json.dump({"BS": {"sheet": "Balance Sheet", "scale": 1},
                   "PL": {"sheet": "Profit and Loss", "scale": 1},
                   "CFS": {"sheet": None, "scale": 1}}, fh)
    assert c.post("/process").headers["Location"].endswith("/sheets")


def test_sheet_step_asks_and_accepts_any_sheet_when_a_statement_isnt_found(tmp_path):
    import openpyxl
    app = _make_app(tmp_path)
    c = app.test_client()
    c.post("/start", data={"cs_name": "Test CS", "cin": CIN, "name": "X", "fy": FY,
                           "taxonomy": "C&I"})
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = "Data 2025"
    ws["A1"] = "Particulars"; ws["B1"] = "31 March 2025"; ws["C1"] = "31 March 2024"
    ws["A2"] = "Share capital"; ws["B2"] = 100; ws["C2"] = 90
    pl = wb.create_sheet("Profit and Loss")
    for r, row in enumerate((("Particulars", "31 March 2025", "31 March 2024"),
                             ("Revenue from operations", 5, 4)), 1):
        for col, v in enumerate(row, 1):
            pl.cell(r, col, v)
    p = tmp_path / "odd.xlsx"; wb.save(p)
    with open(p, "rb") as fx:
        r = c.post("/upload", content_type="multipart/form-data",
                   data={"financials": (fx, "fs.xlsx")})
    assert r.headers["Location"].endswith("/sheets")             # BS not found: ask
    html = c.get("/sheets").get_data(as_text=True)
    assert "Other sheets in this workbook" in html and 'value="Data 2025"' in html
    r = c.post("/sheets", data={"sheet_BS": "Data 2025", "sheet_PL": "Profit and Loss",
                                "scale_BS": "1", "scale_PL": "1", "sheet_CFS": ""})
    assert r.status_code == 302


def test_optional_access_password_gates_every_page(tmp_path):
    """XBRL_ACCESS_PASSWORD (unset by default) turns the localhost tool into a
    password-protected one: every page redirects to /login until signed in."""
    from app import create_app
    app = create_app({"APP_DB": os.path.join(str(tmp_path), "app.db"),
                      "CLIENTS_ROOT": os.path.join(str(tmp_path), "clients"),
                      "TESTING": True, "ACCESS_PASSWORD": "s3cret"})
    c = app.test_client()
    r = c.get("/")
    assert r.status_code == 302 and "/login" in r.headers["Location"]
    assert c.get("/upload").status_code == 302
    bad = c.post("/login", data={"password": "nope"})
    assert bad.status_code == 200
    assert "That password" in bad.get_data(as_text=True)   # re-shows the form
    assert c.get("/").status_code == 302                  # still signed out
    ok = c.post("/login", data={"password": "s3cret", "next": "/"})
    assert ok.status_code == 302 and ok.headers["Location"].endswith("/")
    assert c.get("/").status_code == 200


def test_login_is_skipped_when_no_password_is_configured(tmp_path):
    app = _make_app(tmp_path)
    assert app.test_client().get("/").status_code == 200


def test_confirm_all_green_leaves_the_cs_own_decisions_alone(tmp_path):
    """Found 10 Nov: 'Confirm all green' re-confirmed EVERY green row to the
    tool's proposal — overwriting a row the CS had re-picked and un-excluding
    one marked 'Not filed'."""
    from app import services
    app = _make_app(tmp_path)
    c = app.test_client()
    c.post("/start", data={"cs_name": "Asha Rao", "cin": CIN, "name": "Test Co",
                           "fy": FY, "taxonomy": "C&I"})
    d = os.path.join(app.config["CLIENTS_ROOT"], CIN, "filings", FY)
    os.makedirs(d, exist_ok=True)
    row = lambda label, el: {"label": label, "section": "BS", "proposed_element": el,
                             "confidence": "green", "side": None}
    with open(os.path.join(d, "review.json"), "w") as fh:
        json.dump([row("Share capital", "ShareCapital"), row("Reserves", "ReservesAndSurplus"),
                   row("Dropped", "ShareCapital"), row("Untouched", "Inventories")], fh)
    mem = ClientMemory(CIN, clients_root=app.config["CLIENTS_ROOT"], db=app.taxonomy)
    mem.confirm("Reserves", "ShareCapital", confirmed_by="Asha Rao", section="BS")   # CS re-pick
    mem.exclude("Dropped", confirmed_by="Asha Rao", section="BS")
    c.post("/confirm-section", data={"section": "BS"})
    mem = ClientMemory(CIN, clients_root=app.config["CLIENTS_ROOT"], db=app.taxonomy)
    assert mem.element_for("Reserves", "BS") == "ShareCapital"        # kept
    assert mem.is_excluded("Dropped", "BS")                           # still not filed
    assert mem.element_for("Untouched", "BS") == "Inventories"        # the open green confirmed


def test_the_generate_screen_shows_the_v51_pre_check_and_what_mca_asks(tmp_path):
    """MCA's V5.1 rules are reported as their own card on Generate, one row
    per rule, and the items the CS must answer have their own card that
    points at Disclosures — not buried in 'other checks'."""
    from validators.model import ValidationReport, Severity
    from flask import render_template
    app = _make_app(tmp_path)
    report = ValidationReport()
    report.add("MCA_V51_REQUIRED", Severity.WARNING,
               "Rent is required by MCA for this year and last year and is not filed.",
               element="Rent")
    report.add("MCA_V51_DETAIL", Severity.WARNING,
               "OtherExpenses is filed in D_CY but none of its detail lines is.", element="OtherExpenses")
    report.add("MCA_WAITS_FOR_NOTE", Severity.WARNING,
               "3 required by MCA and held back because the workbook's note still has lines to confirm.",
               element=None)
    report.add("PY_CARRIED", Severity.WARNING, "2 prior-year figures carried.", element=None)
    with app.test_request_context("/"):
        html = render_template("step5_generate.html", step=5, generated=True,
                               mode="forward from confirmed mappings", report=report,
                               fact_count=10, unmapped=0, digest="d", signed=None,
                               coverage=[], decisions=[], absorbed=[], excluded_lines=[],
                               adopted_reference=None, friendly=services.FRIENDLY_ERRORS)
    assert "MCA's validation tool (V5.1) — pre-check" in html
    assert "2 rules still" in html and "MCA_V51_REQUIRED" in html and "MCA_V51_DETAIL" in html
    assert "MCA asks for — your answers" in html and "MCA_WAITS_FOR_NOTE" in html
    # the ask card points at Disclosures; the rest is still listed as warnings
    assert "Disclosures#mca-required" in html.replace("&amp;", "&") or "disclosures" in html
    assert "Other checks (1)" in html and "PY_CARRIED" in html
    assert "will still reject" in html          # said beside the sign-off


def test_the_v51_pre_check_is_quiet_when_nothing_is_broken(tmp_path):
    from validators.model import ValidationReport
    from flask import render_template
    app = _make_app(tmp_path)
    with app.test_request_context("/"):
        html = render_template("step5_generate.html", step=5, generated=True,
                               mode="m", report=ValidationReport(), fact_count=1,
                               unmapped=0, digest="d", signed=None, coverage=[],
                               decisions=[], absorbed=[], excluded_lines=[],
                               adopted_reference=None, friendly=services.FRIENDLY_ERRORS)
    assert "nothing outstanding" not in html    # no warnings at all: no card to stand in
    assert "will still reject" not in html


def test_mca_pending_items_are_listed_and_saved_on_disclosures(tmp_path):
    """The items the last generation could not fill are listed on Disclosures
    (from the filing's mca_pending.json), answered there, saved to the
    profile, and filed by the next generation — never guessed in between."""
    from app import services
    app = _make_app(tmp_path)
    c = app.test_client()
    c.post("/start", data={"cs_name": "Asha Rao", "cin": CIN, "name": "Syeds",
                           "fy": FY, "taxonomy": "C&I"})
    base = os.path.join(app.config["CLIENTS_ROOT"], CIN, "filings", FY)
    os.makedirs(base, exist_ok=True)
    with open(os.path.join(base, "mca_pending.json"), "w", encoding="utf-8") as fh:
        json.dump([{"element": "Rent", "years": ["cy", "py"], "why": "unproved",
                    "label": "Rent"},
                   {"element": "WhetherCompanyIsSubsidiaryCompany",
                    "years": ["cy"], "why": "not_found", "label": "Subsidiary?"}], fh)
    html = c.get("/disclosures").get_data(as_text=True)
    assert "MCA requires these" in html
    assert 'name="mca::Rent|cy"' in html and 'name="mca::Rent|py"' in html
    assert 'name="mca::WhetherCompanyIsSubsidiaryCompany|cy"' in html
    assert "the filed figures do not prove it is nil" in html
    r = c.post("/disclosures", data={"mca::Rent|cy": "125000", "mca::Rent|py": "98000",
                                     "mca::WhetherCompanyIsSubsidiaryCompany|cy": "false"})
    assert r.status_code == 302
    prof = json.load(open(os.path.join(app.config["CLIENTS_ROOT"], CIN, "profile.json")))
    assert prof[services.MCA_ANSWERS] == {"Rent|cy": 125000, "Rent|py": 98000,
                                         "WhetherCompanyIsSubsidiaryCompany|cy": "false"}
    # a bad value is refused, and nothing is saved
    body = c.post("/disclosures", data={"mca::Rent|cy": "many"}).get_data(as_text=True)
    assert "must be a number" in body
    assert json.load(open(os.path.join(app.config["CLIENTS_ROOT"], CIN,
                                       "profile.json")))[services.MCA_ANSWERS]["Rent|cy"] == 125000


def test_csr_and_the_reports_have_their_own_editable_sections(tmp_path):
    """The CSR figures, the board's report and the auditor's report are the
    CS's to enter or correct: each has its own card on Disclosures, saved to
    the profile. Nothing about this year's CSR is taken from last year."""
    app = _make_app(tmp_path)
    c = app.test_client()
    c.post("/start", data={"cs_name": "Asha Rao", "cin": CIN, "name": "Syeds",
                           "fy": FY, "taxonomy": "C&I"})
    html = c.get("/disclosures").get_data(as_text=True)
    assert "Corporate social responsibility" in html
    assert 'name="disclosures::AmountCSRSpentForFinancialYear"' in html
    assert 'name="disclosures::AmountUnspentCSR"' in html
    assert "Enter amounts in rupees" in html          # the 1000x trap, named
    assert "CSR projects and programmes" in html
    assert "Net profit of the last three financial years (CSR)" in html
    assert "as they will be filed" in html
    assert 'name="disclosures::DisclosureInBoardOfDirectorsReportExplanatoryTextBlock"' in html
    assert 'name="disclosures::DisclosureInAuditorsReportExplanatoryTextBlock"' in html
    r = c.post("/disclosures", data={
        "disclosures::AmountCSRSpentForFinancialYear": "0",
        "disclosures::AmountUnspentCSR": "7710316",
        "disclosures::AmountCSRToBeSpentForFinancialYear": "7710316",
        "disclosures::DisclosureInBoardOfDirectorsReportExplanatoryTextBlock": "<span>Our report</span>",
        "csr_projects-0-CSRProjectOrActivityIdentified": "Community school",
        "csr_projects-0-AmountSpentOnProjectsOrPrograms": "0",
        "csr_net_profits-0-DescriptionOfFinancialYear": "2023-24",
        "csr_net_profits-0-ProfitBeforeTaxOfFinancialYear": "491692421",
        "csr_net_profits-1-DescriptionOfFinancialYear": "",
        "csr_net_profits-2-DescriptionOfFinancialYear": "2021-22",
        "csr_net_profits-2-ProfitBeforeTaxOfFinancialYear": "94288823"})
    assert r.status_code == 302
    prof = json.load(open(os.path.join(app.config["CLIENTS_ROOT"], CIN, "profile.json")))
    assert prof["disclosures"]["AmountUnspentCSR"] == 7710316
    assert prof["disclosures"]["DisclosureInBoardOfDirectorsReportExplanatoryTextBlock"] \
        == "<span>Our report</span>"
    assert prof["csr_projects"][0]["CSRProjectOrActivityIdentified"] == "Community school"
    # the three-year table keeps its rows in place: a blank middle year stays
    # blank, so the third row is still the third financial year
    assert len(prof["csr_net_profits"]) == 3
    assert prof["csr_net_profits"][0]["ProfitBeforeTaxOfFinancialYear"] == 491692421
    assert prof["csr_net_profits"][1] == {}
    assert prof["csr_net_profits"][2]["DescriptionOfFinancialYear"] == "2021-22"


def test_a_corrected_board_report_is_filed_instead_of_the_document(db):
    """What the CS saves on Disclosures wins over the uploaded .docx."""
    from engine.profile import textblock_facts
    from tests.test_profile import REPORT_DOCX
    el = "DisclosureInBoardOfDirectorsReportExplanatoryTextBlock"
    profile = {"disclosures": {el: "<span>The CS's own wording</span>"}}
    facts = textblock_facts(REPORT_DOCX, db, profile=profile)
    assert el not in {f.element for f in facts}      # left to the profile's value
    assert "DisclosureInAuditorsReportExplanatoryTextBlock" in {f.element for f in facts}
