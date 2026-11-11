"""Standalone and consolidated: one company, one year, two filings (MCA
takes them as two AOC-4 XBRL instances). Synthetic workbooks and filings
only, offline (no model is ever called)."""

import io
import json
import os
import sqlite3

import pytest

from app import create_app, services
from app import db as appdb
from engine.contexts import generate_base_contexts
from engine.facts import Fact, derive_unit, standard_units
from engine.instance import InstanceBuilder
from engine.profile import company_facts
from matcher.memory import ClientMemory

CIN = "U00000KA2000PTC000009"
FY, LAST_FY = "2024-25", "2023-24"
CS = "Test CS"

BS = [("Equity and liabilities", None, None),
      ("Owners money", 7654321, 6543210),
      ("Share capital", 1234567, 1234500),
      ("Assets", None, None),
      ("Cash and bank balances", 9111222, 8111222)]
PL = [("Cost of materials consumed", 1000100, 900100),
      ("Employee benefits expense", 500050, 400050),
      ("Total expenses", 1500150, 1300150)]
MINORITY = ("Minority interest", 333444, 222333)       # the consolidated balance sheet only


def _workbook(consolidated=False) -> io.BytesIO:
    import openpyxl
    wb = openpyxl.Workbook(); wb.remove(wb.active)
    bs = BS[:3] + [MINORITY] + BS[3:] if consolidated else BS
    for title, rows in (("Balance Sheet", bs), ("Profit and Loss", PL)):
        ws = wb.create_sheet(title)
        for r, row in enumerate([("Particulars", "31 March 2025", "31 March 2024")] + rows, 1):
            for c, v in enumerate(row, 1):
                ws.cell(r, c, v)
    buf = io.BytesIO(); wb.save(buf); buf.seek(0)
    return buf


def _last_year(tmp_path, db, nature) -> str:
    """Last year's filing of the given nature, carrying share capital at this
    year's prior-year figure (so it would back that line's proposal)."""
    rp = services.reporting_period_from_fy(LAST_FY)
    p = {"cin": CIN, "name": "Example Private Limited",
         services.NATURE_FIELD: services.nature_option(db, nature),
         "reporting_start_date": rp.cy_start.isoformat(),
         "reporting_end_date": rp.cy_end.isoformat()}
    unit, dec = derive_unit(db.element("ShareCapital")["data_type"])
    facts = company_facts(p, db) + [Fact("ShareCapital", "I_CY", "1234500", unit, dec)]
    path = tmp_path / f"last_year_{nature}.xml"
    path.write_bytes(InstanceBuilder(db).to_bytes(
        CIN, generate_base_contexts(rp, CIN), standard_units(), facts))
    return str(path)


class Wizard:
    def __init__(self, tmp):
        self.tmp = tmp
        self.app = create_app({"APP_DB": os.path.join(str(tmp), "app.db"),
                               "CLIENTS_ROOT": os.path.join(str(tmp), "clients"),
                               "TESTING": True})
        self.c = self.app.test_client()
        self.root = self.app.config["CLIENTS_ROOT"]

    @property
    def db(self):
        return self.app.taxonomy

    def open(self, nature):
        r = self.c.post("/start", data={"cs_name": CS, "cin": CIN, "name": "Example Private Limited",
                                        "fy": FY, "taxonomy": "C&I", "nature": nature})
        assert r.status_code == 302 and r.headers["Location"].endswith("/company")
        return self

    def process(self, consolidated=False, last_year=None):
        data = {"financials": (_workbook(consolidated), "fs.xlsx")}
        if last_year:
            data["last_year_xml"] = (open(last_year, "rb"), "ly.xml")
        self.c.post("/upload", content_type="multipart/form-data", data=data)
        assert self.c.post("/process").headers["Location"].endswith("/review")
        return self

    def dir(self, nature):
        return appdb.filing_dir(self.root, CIN, FY, nature)

    def rows(self, nature):
        with open(os.path.join(self.dir(nature), "review.json")) as fh:
            return {r["label"]: r for r in json.load(fh)}

    def memory(self, nature):
        return ClientMemory(CIN, clients_root=self.root, db=self.db, nature=nature)

    def confirm(self, label, element):
        r = self.c.post("/confirm", data={"label": label, "element": element})
        assert r.status_code == 200 and "Not saved" not in r.get_data(as_text=True)


@pytest.fixture
def w(tmp_path):
    return Wizard(tmp_path)


def _other_candidate(row, *not_these):
    return next(c["element"] for c in row["candidates"] if c["element"] not in not_these)


# ------------------------------------------------------------ two filings
def test_two_filings_of_a_year_keep_everything_apart(w):
    w.open("standalone").process()
    w.confirm("Share capital", "ShareCapital")
    w.open("consolidated").process(consolidated=True)

    # standalone keeps the folder every filing always had; consolidated its own
    assert w.dir("standalone") == os.path.join(w.root, CIN, "filings", FY)
    assert w.dir("consolidated") == os.path.join(w.root, CIN, "filings", FY + "-consolidated")
    assert "Minority interest" in w.rows("consolidated")
    assert "Minority interest" not in w.rows("standalone")

    # the app DB: one row per nature, and every audit row says which
    con = appdb.connect(w.app.config["APP_DB"])
    natures = {r["nature"] for r in con.execute("SELECT nature FROM filings WHERE cin=?", (CIN,))}
    confirms = appdb.audit_for(con, CIN, FY, nature="standalone")
    assert appdb.audit_for(con, CIN, FY, nature="consolidated") == []
    con.close()
    assert natures == {"standalone", "consolidated"}
    assert [r["element"] for r in confirms if r["action"] == "confirm"] == ["ShareCapital"]

    # Start lists the client once per nature it has
    page = w.c.get("/").get_data(as_text=True)
    assert f"({CIN}) · Standalone" in page and f"({CIN}) · Consolidated" in page

    # switching in one session: each page shows only its own filing
    review = w.c.get("/review").get_data(as_text=True)
    assert "Minority interest" in review
    assert "FY 2024-25 · Consolidated" in review
    w.open("standalone")
    review = w.c.get("/review").get_data(as_text=True)
    assert "Minority interest" not in review and "FY 2024-25 · Standalone" in review
    with w.c.session_transaction() as s:
        assert s["nature"] == "standalone"

    # an XML generated for one is not the other's
    with open(os.path.join(w.dir("standalone"), "generated.xml"), "wb") as fh:
        fh.write(b"<xbrl/>")
    w.open("consolidated")
    assert w.c.get("/download").headers["Location"].endswith("/generate")
    assert not os.path.exists(os.path.join(w.dir("consolidated"), "generated.xml"))


def test_an_unknown_nature_is_refused_on_start(w):
    r = w.c.post("/start", data={"cs_name": CS, "cin": CIN, "name": "X", "fy": FY,
                                 "taxonomy": "C&I", "nature": "combined"})
    assert r.status_code == 200 and "standalone or the consolidated" in r.get_data(as_text=True)


def test_a_session_from_before_natures_opens_the_standalone_filing(w):
    w.open("standalone").process()
    with w.c.session_transaction() as s:
        del s["nature"]
    assert w.c.get("/review").status_code == 200          # its existing folder
    assert "Share capital" in w.c.get("/review").get_data(as_text=True)


# ---------------------------------------------------- nature of report
def test_nature_of_report_is_the_filings_own_and_is_filed(w):
    w.open("consolidated")
    html = w.c.get("/company").get_data(as_text=True)
    assert 'id="f-nature_of_report" value="Consolidated" disabled' in html
    # a posted value can't change it, and the profile does not keep it
    w.c.post("/company", data={"name": "Example Private Limited", "registered_office": "1 Road",
                               "listed": "false", services.NATURE_FIELD: "Standalone"})
    profile = services.load_profile(w.memory("standalone"))
    assert services.NATURE_FIELD not in profile
    w.process(consolidated=True)

    xlsx = next(os.path.join(w.dir("consolidated"), "uploads", f)
                for f in os.listdir(os.path.join(w.dir("consolidated"), "uploads")))
    el = services.nature_element()
    for nature, want in (("consolidated", "Consolidated"), ("standalone", "Standalone")):
        out = services.generate_from_confirmed(xlsx, FY, CIN, w.memory(nature), w.db)
        assert [f.value for f in out["facts"] if f.element == el] == [want]
    # a profile that still holds an old answer is overruled by the filing
    services._write_profile(w.memory("consolidated"), {**profile, services.NATURE_FIELD: "Standalone"})
    out = services.generate_from_confirmed(xlsx, FY, CIN, w.memory("consolidated"), w.db)
    assert [f.value for f in out["facts"] if f.element == el] == ["Consolidated"]


# ------------------------------------------------------------- memory
def test_each_natures_confirmation_is_a_proposal_on_the_other(w):
    w.open("standalone").process()
    w.confirm("Share capital", "ShareCapital")
    w.open("consolidated").process(consolidated=True)

    row = w.rows("consolidated")["Share capital"]
    assert row["proposed_element"] == "ShareCapital"
    assert row["sources"]["twin"] == {"element": "ShareCapital", "nature": "standalone"}
    assert row["confidence"] != "green" and not row["from_memory"]
    assert "confirmed for the standalone statements" in row["hint"].lower()
    assert w.memory("consolidated").element_for("Share capital", "BS") is None   # not filed from it

    # the consolidated filing confirms its own; neither overwrites the other
    other = "ShareholdersFunds"              # any other element that fits the row
    assert services.element_fits_row(w.db, other, "BS", row["side"]) is None
    w.confirm("Share capital", other)
    cash = w.rows("consolidated")["Cash and bank balances"]
    cash_el = cash["proposed_element"] or _other_candidate(cash)
    w.confirm("Cash and bank balances", cash_el)
    assert w.memory("consolidated").element_for("Share capital", "BS") == other
    assert w.memory("standalone").element_for("Share capital", "BS") == "ShareCapital"
    assert w.memory("standalone").element_for("Cash and bank balances", "BS") is None

    # and back on the standalone filing: its own confirmation still wins,
    # the consolidated one is only a proposal
    w.open("standalone").process()
    rows = w.rows("standalone")
    assert rows["Share capital"]["from_memory"]
    assert rows["Share capital"]["proposed_element"] == "ShareCapital"
    cash = rows["Cash and bank balances"]
    assert cash["sources"]["twin"] == {"element": cash_el, "nature": "consolidated"}
    assert cash["proposed_element"] == cash_el and cash["confidence"] != "green"
    assert "confirmed for the consolidated statements" in cash["hint"].lower()

    # Questions names who suggested it
    page = w.c.get("/questions").get_data(as_text=True)
    assert "your consolidated filing" in page


def test_memory_stores_never_meet(tmp_path, db):
    root = str(tmp_path)
    alone = ClientMemory(CIN, clients_root=root, db=db)
    group = ClientMemory(CIN, clients_root=root, db=db, nature="consolidated")
    alone.confirm("Share capital", "ShareCapital", confirmed_by=CS, section="BS")
    group.exclude("Share capital", confirmed_by=CS, section="BS")
    group.confirm_derived("ShareCapital", confirmed_by=CS)
    again = ClientMemory(CIN, clients_root=root, db=db)
    assert again.element_for("Share capital", "BS") == "ShareCapital"
    assert not again.is_excluded("Share capital", "BS")
    assert not again.derived_confirmed("ShareCapital")
    assert ClientMemory(CIN, clients_root=root, db=db,
                        nature="consolidated").is_excluded("Share capital", "BS")
    assert again.twin().nature == "consolidated" and group.twin().nature == "standalone"
    # the standalone memory file keeps its shape; firm memory reads its top level
    data = json.load(open(os.path.join(root, CIN, "mappings.json")))
    assert set(data["mappings"]) == {"BS|share capital"}
    assert "BS|share capital" in data["consolidated"]["excluded"]
    # one instance saving twice keeps both writes (a key the first save didn't have)
    alone.exclude("Dropped", confirmed_by=CS, section="BS")
    assert ClientMemory(CIN, clients_root=root).is_excluded("Dropped", "BS")
    with pytest.raises(ValueError):
        ClientMemory(CIN, clients_root=root, nature="combined")


def test_skeleton_answers_are_kept_per_filing(tmp_path, db):
    from app import skeleton
    root = str(tmp_path)
    for nature, answer in (("standalone", "yes"), ("consolidated", "no")):
        services.answer_skeleton(ClientMemory(CIN, clients_root=root, db=db, nature=nature),
                                 FY, skeleton.KINDS[0], "k", answer, confirmed_by=CS)
    store = services.load_profile(ClientMemory(CIN, clients_root=root))[skeleton.STORE]
    assert store[FY][skeleton.KINDS[0]]["answer"] == "yes"
    assert store[FY + "-consolidated"][skeleton.KINDS[0]]["answer"] == "no"


# ------------------------------------------------------- last year's XML
def test_last_years_filing_of_the_other_nature_is_refused(w, tmp_path):
    other = _last_year(tmp_path, w.db, "standalone")
    w.open("consolidated")
    r = w.c.post("/upload", content_type="multipart/form-data", data={
        "financials": (_workbook(True), "fs.xlsx"), "last_year_xml": (open(other, "rb"), "ly.xml")})
    html = r.get_data(as_text=True)
    assert r.status_code == 200
    assert "is the standalone filing; this is the consolidated filing" in html
    up = os.path.join(w.dir("consolidated"), "uploads")
    assert not any(f.startswith("last_year_xml_") for f in os.listdir(up))
    assert w.c.post("/process").headers["Location"].endswith("/review")
    assert all("last_year" not in r["sources"] for r in w.rows("consolidated").values())

    # the right one is kept and used
    mine = _last_year(tmp_path, w.db, "consolidated")
    w.process(consolidated=True, last_year=mine)
    assert w.rows("consolidated")["Share capital"]["sources"]["last_year"] == ["ShareCapital"]

    # one already on file that turns out to be the other's (uploaded before
    # this check) is not used either, and Upload says why
    with open(other, "rb") as src, open(os.path.join(up, "last_year_xml_ly.xml"), "wb") as dst:
        dst.write(src.read())
    assert "The last-year XML on file is the standalone filing" in \
        w.c.get("/upload").get_data(as_text=True)
    assert w.c.post("/process").headers["Location"].endswith("/review")
    assert all("last_year" not in r["sources"] for r in w.rows("consolidated").values())
    assert "Last year:" not in w.c.get("/company").get_data(as_text=True)


def test_a_refused_upload_keeps_the_good_file_of_the_same_name(w, tmp_path):
    w.open("standalone")
    good, bad = _last_year(tmp_path, w.db, "standalone"), _last_year(tmp_path, w.db, "consolidated")
    w.c.post("/upload", content_type="multipart/form-data",
             data={"financials": (_workbook(), "fs.xlsx"), "last_year_xml": (open(good, "rb"), "ly.xml")})
    w.c.post("/upload", content_type="multipart/form-data",
             data={"last_year_xml": (open(bad, "rb"), "ly.xml")})
    path = os.path.join(w.dir("standalone"), "uploads", "last_year_xml_ly.xml")
    assert open(path, "rb").read() == open(good, "rb").read()


def test_a_filing_that_states_no_nature_counts_as_standalone(tmp_path, db):
    assert services.nature_in([]) == services.UNKNOWN_NATURE     # not refused either way
    assert services.nature_in([(services.nature_element(), "Consolidated")]) == "consolidated"
    assert services.nature_in([(services.nature_element(), "Both")]) is None


# ---------------------------------------------------------------- compare
def test_compare_refuses_a_reference_of_the_other_nature(tmp_path, db):
    from app.compare import compare_instances
    ours, ref = _last_year(tmp_path, db, "consolidated"), _last_year(tmp_path, db, "standalone")
    refused = compare_instances(ours, ref, db, nature="consolidated")
    assert not refused["ok"] and "standalone filing; this is the consolidated" in refused["error"]
    assert compare_instances(ours, ours, db, nature="consolidated")["ok"]
    assert compare_instances(ours, ref, db)["ok"]              # the script: no nature given


# ------------------------------------------------- consolidated face lines
@pytest.mark.parametrize("section, element, side", [
    ("BS", "MinorityInterest", "equity_and_liabilities"),
    ("PL", "ShareOfProfitLossOfAssociates", None),
    ("PL", "ProfitLossOfMinorityInterest", None),
    ("PL", "ProfitLossForPeriodBeforeMinorityInterest", None)])
def test_consolidated_face_lines_sit_on_the_statements(db, section, element, side):
    """The C&I 2016 balance sheet / P&L roles already present them: no
    configuration is needed for a consolidated statement's own lines."""
    assert element in services.statement_family(db, section)
    assert services.element_fits_row(db, element, section, side) is None


# ------------------------------------------------------------- migration
OLD_SCHEMA = """
CREATE TABLE clients (cin TEXT PRIMARY KEY, name TEXT NOT NULL,
    taxonomy TEXT NOT NULL DEFAULT 'C&I', created TEXT NOT NULL);
CREATE TABLE filings (id INTEGER PRIMARY KEY AUTOINCREMENT, cin TEXT NOT NULL,
    fy TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'started', created TEXT NOT NULL,
    UNIQUE(cin, fy));
CREATE TABLE audit_log (id INTEGER PRIMARY KEY AUTOINCREMENT, cin TEXT NOT NULL, fy TEXT,
    action TEXT NOT NULL, label TEXT, element TEXT, source TEXT, confidence TEXT,
    model TEXT, prompt_hash TEXT, confirmed_by TEXT, ts TEXT NOT NULL);
CREATE INDEX idx_audit_cin ON audit_log(cin, fy);
INSERT INTO clients VALUES ('U00000KA2000PTC000009', 'Example', 'C&I', 't0');
INSERT INTO filings(id, cin, fy, status, created) VALUES
    (3, 'U00000KA2000PTC000009', '2023-24', 'generated', 't1'),
    (7, 'U00000KA2000PTC000009', '2024-25', 'processed', 't2');
INSERT INTO audit_log(cin, fy, action, element, confirmed_by, ts) VALUES
    ('U00000KA2000PTC000009', '2024-25', 'confirm', 'ShareCapital', 'CS', 't3');
"""


def test_migration_keeps_every_row_and_old_filings_open_standalone(tmp_path):
    path = str(tmp_path / "app.db")
    old = sqlite3.connect(path)
    old.executescript(OLD_SCHEMA)
    old.close()

    con = appdb.connect(path)
    appdb.init_db(con)
    appdb.init_db(con)                                    # a second start: no-op
    filings = [dict(r) for r in con.execute("SELECT * FROM filings ORDER BY id")]
    assert [(f["id"], f["fy"], f["status"], f["created"], f["nature"]) for f in filings] == [
        (3, "2023-24", "generated", "t1", "standalone"),
        (7, "2024-25", "processed", "t2", "standalone")]
    [audit] = appdb.audit_for(con, CIN)
    assert audit["element"] == "ShareCapital" and audit["nature"] == "standalone"
    # the old UNIQUE(cin, fy) is gone: the year can now have its consolidated filing
    assert appdb.start_filing(con, CIN, FY)["id"] == 7
    assert appdb.start_filing(con, CIN, FY, "consolidated")["nature"] == "consolidated"
    with pytest.raises(sqlite3.IntegrityError):
        con.execute("INSERT INTO filings(cin, fy, nature, created) VALUES(?,?,?,?)",
                    (CIN, FY, "consolidated", "t"))
    con.close()

    # the app opens it, and the old filing opens as standalone in its old folder
    app = create_app({"APP_DB": path, "CLIENTS_ROOT": str(tmp_path / "clients"), "TESTING": True})
    c = app.test_client()
    c.post("/start", data={"cs_name": CS, "cin": CIN, "name": "Example", "fy": FY,
                           "taxonomy": "C&I"})
    c.post("/upload", content_type="multipart/form-data",
           data={"financials": (_workbook(), "fs.xlsx")})
    assert os.listdir(os.path.join(str(tmp_path / "clients"), CIN, "filings")) == [FY]


def test_a_failed_migration_changes_nothing(tmp_path, monkeypatch):
    path = str(tmp_path / "app.db")
    old = sqlite3.connect(path)
    old.executescript(OLD_SCHEMA)
    old.close()
    con = appdb.connect(path)
    monkeypatch.setattr(appdb, "SCHEMA", appdb.SCHEMA.replace("UNIQUE(cin, fy, nature)",
                                                              "UNIQUE(no_such_column)"))
    with pytest.raises(sqlite3.OperationalError):
        appdb.migrate(con)
    con.close()
    con = sqlite3.connect(path)
    assert "nature" not in {r[1] for r in con.execute("PRAGMA table_info(filings)")}
    assert "nature" not in {r[1] for r in con.execute("PRAGMA table_info(audit_log)")}
    assert con.execute("SELECT COUNT(*) FROM filings").fetchone()[0] == 2


# ----------------------------------------------------------- scoreboard
def test_accuracy_entries_default_to_standalone(tmp_path):
    from scripts.accuracy import load_config
    cfg = tmp_path / "set.json"
    cfg.write_text(json.dumps({"clients": [
        {"name": "A", "workbook": "/a.xlsx", "accepted_xml": "/a.xml"},
        {"name": "B", "workbook": "/b.xlsx", "accepted_xml": "/b.xml", "nature": "consolidated"}]}))
    assert [c["nature"] for c in load_config(str(cfg))] == ["standalone", "consolidated"]
    cfg.write_text(json.dumps({"clients": [
        {"name": "C", "workbook": "/c.xlsx", "accepted_xml": "/c.xml", "nature": "group"}]}))
    with pytest.raises(ValueError):
        load_config(str(cfg))


# ------------------------------------------------- review findings (Opus)
def test_only_a_hand_confirmation_on_the_other_filing_is_a_twin_source(tmp_path, db):
    """As firm memory: a bulk "confirm all green" is the AI's own pick (it
    would let the AI agree with itself), and a row-number caption names a
    different line in the other workbook."""
    from types import SimpleNamespace
    root = str(tmp_path)
    alone = ClientMemory(CIN, clients_root=root, db=db)
    alone.confirm("Share capital", "ShareCapital", source="matcher", confirmed_by=CS, section="BS")
    alone.confirm("TOTAL · BS row 45", "ShareCapital", confirmed_by=CS, section="BS")
    alone.confirm("Owners money", "ShareCapital", confirmed_by=CS, section="BS")
    twin = ClientMemory(CIN, clients_root=root, db=db, nature="consolidated").twin()
    li = lambda label: SimpleNamespace(label=label, section="BS", side="equity_and_liabilities")
    src = lambda label: services._line_sources(db, li(label), label, None, None, None, None, twin)
    assert "twin" not in src("Share capital")
    assert "twin" not in src("TOTAL · BS row 45")
    assert src("Owners money")["twin"] == {"element": "ShareCapital", "nature": "standalone"}


def test_a_post_drawn_for_the_other_filing_is_refused(w):
    w.open("standalone").process()
    token = f"{CIN}|{FY}|standalone"
    page = w.c.get("/review").get_data(as_text=True)
    assert f'data-filing="{token}"' in page and "X-Filing" in page
    w.open("consolidated").process(consolidated=True)
    # a tab still showing the standalone filing posts into the consolidated session
    for how in ({"headers": {"X-Filing": token}},
                {"data": {"label": "Share capital", "element": "ShareCapital", "filing": token}}):
        kw = {"data": {"label": "Share capital", "element": "ShareCapital"}, **how}
        r = w.c.post("/confirm", **kw)
        assert r.status_code == 409 and "another filing" in r.get_data(as_text=True)
    assert w.memory("consolidated").element_for("Share capital", "BS") is None
    assert w.memory("standalone").element_for("Share capital", "BS") is None
    # its own token, or none (a page without JS), goes through
    w.c.post("/confirm", headers={"X-Filing": f"{CIN}|{FY}|consolidated"},
             data={"label": "Share capital", "element": "ShareCapital"})
    assert w.memory("consolidated").element_for("Share capital", "BS") == "ShareCapital"


def test_each_filings_report_values_are_its_own(tmp_path, db):
    """CARO answers, disclosures, note texts and "not this year" marks come
    from each filing's own reports: one filing's never fill or hide the
    other's; the company's own details stay shared; standalone keeps the
    top-level keys profile.json always had."""
    root = str(tmp_path)
    mem = {n: ClientMemory(CIN, clients_root=root, db=db, nature=n)
           for n in ("standalone", "consolidated")}
    for nature, other in (("standalone", "consolidated"), ("consolidated", "standalone")):
        p = services.load_profile(mem[nature])
        p["name"] = f"Example ({nature} last)"
        for k in services._PER_FILING:
            p[k] = {"said": nature}
        services._write_profile(mem[nature], p)
        mine, theirs = services.load_profile(mem[nature]), services.load_profile(mem[other])
        assert theirs["name"] == mine["name"]                         # shared
        for k in services._PER_FILING:
            assert mine[k] == {"said": nature}
            assert theirs.get(k) in (None, {"said": other})           # never this one's
    raw = json.load(open(os.path.join(root, CIN, "profile.json")))
    assert raw["caro"] == {"said": "standalone"}
    assert raw["consolidated"]["caro"] == {"said": "consolidated"}
    assert "consolidated" not in services.load_profile(mem["standalone"])


def test_a_migration_started_twice_at_once_migrates_once(tmp_path, monkeypatch):
    """Two processes starting together: both see the old columns before
    either takes the lock; the second must find the work done, not fail."""
    path = str(tmp_path / "app.db")
    old = sqlite3.connect(path)
    old.executescript(OLD_SCHEMA)
    old.close()
    first, second = appdb.connect(path), appdb.connect(path)
    real = appdb._columns

    def columns(con, table):                 # the second looked before the first migrated
        if con is second and not con.in_transaction:
            return {"id", "cin", "fy"}
        return real(con, table)
    monkeypatch.setattr(appdb, "_columns", columns)
    appdb.migrate(first)
    appdb.migrate(second)                                   # no duplicate-column error
    assert second.execute("SELECT COUNT(*) FROM filings").fetchone()[0] == 2
    assert {r["nature"] for r in second.execute("SELECT nature FROM filings")} == {"standalone"}


def test_a_filing_that_states_no_nature_is_used_for_either(w, tmp_path):
    from app.compare import compare_instances
    plain = _last_year(tmp_path, w.db, "standalone")
    el = services.nature_element()
    text = open(plain, encoding="utf-8").read()
    import re
    stripped = re.sub(rf"<[^>]*:{el}\b[^>]*>[^<]*</[^>]*:{el}>\s*", "", text)
    assert stripped != text
    path = tmp_path / "no_nature.xml"
    path.write_text(stripped, encoding="utf-8")
    assert services.nature_mismatch(str(path), "consolidated", "The XML") is None
    assert services.nature_mismatch(str(path), "standalone", "The XML") is None
    assert compare_instances(str(path), str(path), w.db, nature="consolidated")["ok"]
