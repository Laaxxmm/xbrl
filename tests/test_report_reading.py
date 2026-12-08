"""Report reading — extraction/reports.py (patterns, masking, one index-only
model answer mapped back) and app/report_reading.py (the pass, and how what
it finds is OFFERED through the carry-forward plumbing of app/services).

Every document is synthetic (python-docx / openpyxl); every identifier is
made up. The model is a function over the prompt (decide_fn): it finds line
and tag numbers the way the model would, by reading the masked text."""

import io
import json
import os
import re
import datetime

import openpyxl
import pytest
from docx import Document

from app import create_app, report_reading as rr, services
from extraction import reports
from matcher.memory import ClientMemory
from tests.test_carry_forward import CIN, FY, _filing, profile  # noqa: F401 (fixture)

FY_END = datetime.date(2025, 3, 31)
SECRETS = ("11111111", "07654321", "U00000KA2020PTC000000", "ZZZZZ9999Z", "cs@example.com",
           "9876543210", "12,34,567", "123456W", "045678", "25045678ABCDEF1234",
           "30-08-2025", "12.05.2024", "2025", "29ZZZZZ9999Z1Z5")
ROMAN = "i ii iii iv v vi vii viii ix x xi xii".split()


def _directors_report(path, date="30-08-2025", second=("VIKRAM SHAH", "07654321")):
    d = Document()
    for text in ("DIRECTORS' REPORT",
                 "Your Directors present the report for the financial year ended 31st March, 2025.",
                 "CIN: U00000KA2020PTC000000, PAN ZZZZZ9999Z, GSTIN 29AAAAA1111A1Z5 — write to "
                 "cs@example.com or call 9876543210. Turnover was Rs. 12,34,567.",
                 "Board meetings were held on 12.05.2024, 01/08/2024, 15 November 2024 and "
                 "February 20, 2025."):
        d.add_paragraph(text)
    t = d.add_table(rows=3, cols=3)
    for r, cells in enumerate((("Name", "DIN", "Designation"),
                               ("Asha Rao", "11111111", "Managing Director"),
                               (second[0].title(), second[1], "Whole Time Director"))):
        for c, text in enumerate(cells):
            t.cell(r, c).text = text
    for text in ("For and on behalf of the Board of Directors", "ASHA RAO",
                 "Managing Director (DIN: 11111111)", second[0],
                 f"Whole Time Director (DIN: {second[1]})", "Place: Pune", f"Date: {date}"):
        d.add_paragraph(text)
    d.save(path)
    return str(path)


def _auditors_report(path, date="30 August 2025"):
    d = Document()
    for text in ("INDEPENDENT AUDITOR'S REPORT",
                 "We have audited the financial statements as at 31st March, 2025.",
                 "For Mehta & Co", "Chartered Accountants", "Firm Registration No. 123456W",
                 "Kiran Mehta", "Partner", "Membership No. 045678", "UDIN: 25045678ABCDEF1234",
                 "Place: Pune", f"Date: {date}",
                 "Annexure A to the Independent Auditor's Report"):
        d.add_paragraph(text)
    for n, r in enumerate(ROMAN):
        if n == 0:
            d.add_paragraph("(i) (a) The Company has maintained proper records of fixed assets.")
            d.add_paragraph("(b) The title deeds are held in the name of the Company.")
        elif n == 4:
            d.add_paragraph("(v) The Company has not accepted deposits; the clause is not applicable.")
        else:
            d.add_paragraph(f"({r}) The auditor reports favourably on matter {r}.")
    d.add_paragraph("For Mehta & Co")
    d.save(path)
    return str(path)


def _workbook(path, date="30.08.2025"):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "BS"
    for r, row in enumerate((("Particulars", "31.03.2025", "31.03.2024"),
                             ("Share capital", 100000, 100000), ("Total", 100000, 100000),
                             ("As per our report of even date",),
                             ("For Mehta & Co", None, "For and on behalf of the Board"),
                             ("Kiran Mehta", None, "ASHA RAO"), ("Partner", None, "Director"),
                             ("Membership No. 045678", None, "DIN: 11111111"),
                             (f"Date: {date}",)), start=1):
        for c, v in enumerate(row, start=1):
            ws.cell(r, c, v)
    wb.save(path)
    return str(path)


@pytest.fixture
def docs(tmp_path):
    return {"directors_report": _directors_report(tmp_path / "dr.docx"),
            "auditors_report": _auditors_report(tmp_path / "ar.docx"),
            "financials": _workbook(tmp_path / "fs.xlsx")}


@pytest.fixture(scope="module")
def spec(db):
    return rr.spec_for(db, FY_END)


def _body(prompt):
    """[(L number, masked text)] of the prompt's document lines."""
    return [(int(m.group(1)), m.group(2))
            for m in re.finditer(r"^L(\d+) \[[^\]]*\] (.*)$", prompt, re.M)]


def L(prompt, text, nth=0):
    return [n for n, t in _body(prompt) if text in t][nth]


def T(prompt, text, nth=0):
    line = [t for _, t in _body(prompt) if text in t][nth]
    return int(re.search(r"⟦(?:ID|DATE)(\d+)⟧", line).group(1))


def _option(spec, source, field, label):
    return next(f for s in spec["sections"] if s["source"] == source
                for f in s["fields"] if f["field"] == field)["options"].index(label)


def _model(spec, **change):
    """The answer a careful reader gives; `change(answer, prompt)` spoils it."""
    def decide(prompt):
        person = lambda name, role: {
            "name": L(prompt, name), "din": T(prompt, f"{role} (DIN"),
            "designation": _option(spec, "directors", "designation", role),
            "date_signing_board_report": T(prompt, "Date: ⟦DATE"), "date_signing_fs": None}
        asha = person("ASHA RAO", "Managing Director")
        asha["date_signing_fs"] = T(prompt, "Date: ⟦DATE", 2)
        units = re.findall(r"^\[(\d+)\] L(\d+)", prompt.split("CARO clause texts")[1], re.M)
        unit = lambda text: next(int(i) for i, a in units if int(a) == L(prompt, text))
        out = {"directors": [asha, person("VIKRAM SHAH", "Whole Time Director")],
               "auditors": [{"name_of_audit_firm": L(prompt, "For Mehta & Co"),
                             "name_signing": L(prompt, "Kiran Mehta"),
                             "frn": T(prompt, "Firm Registration No"),
                             "membership_no": T(prompt, "Membership No"),
                             "date_signing_audit_report": T(prompt, "Date: ⟦DATE", 1),
                             "date_signing_bs": T(prompt, "Date: ⟦DATE", 2)}],
               "dates": [{"field": i, "date": T(prompt, "Date: ⟦DATE")}
                         for i in range(len(spec["dates"]))],
               "caro": [{"clause": 0, "text": unit("matter ii"), "remark": 0},
                        {"clause": 1, "text": unit("not accepted deposits"), "remark": 3},
                        {"clause": 2, "text": unit("matter iii"), "remark": 3},
                        {"clause": 3, "text": None, "remark": None}]}
        for fn in change.values():
            fn(out, prompt)
        return out
    return decide


def _read(docs, spec, decide=None, ai=True):
    return rr.read(docs, spec, FY_END, sheet="BS", decide_fn=decide, ai=ai)


# ---- patterns and masking --------------------------------------------------
def test_dates_are_read_in_the_formats_reports_use(spec):
    lines = [reports.Line("directors_report", "paragraph 1", t, ("p", 1)) for t in (
        "15 August 2025; 15th August, 2025; 15th day of August 2025; August 15, 2025; "
        "15.08.2025; 15/08/2025; 15-08-25; 15-Aug-2025; 2025-08-15; 08/15/2025",
        "not dates: 31/02/2025, 1,00,000.50, section 12.5.2 of 143")]
    found = [t for t in reports.find_tokens(lines, spec["facets"]) if t.kind == "DATE"]
    assert [t.value for t in found] == ["2025-08-15"] * 10


def test_the_prompt_holds_no_identifier_date_email_or_figure(docs, spec):
    asked = []
    rec = _read(docs, spec, lambda p: (asked.append(p), _model(spec)(p))[1])
    assert rec["status"] == "ok" and len(asked) == 1           # one call per filing
    text = "\n".join(t for _, t in _body(asked[0]))
    assert not [s for s in SECRETS if s in text]
    assert not re.search(r"\d|@", re.sub(r"⟦[A-Z]+\d*⟧", "", text))   # not one digit
    assert "ASHA RAO" in text and "Chartered Accountants" in text   # names and prose are sent
    assert "⟦UDIN⟧" in text and "⟦CIN⟧" in text and "⟦EMAIL⟧" in text
    # deterministic: the same documents render the same prompt
    assert _read(docs, spec, _model(spec))["result"]["prompt_hash"] == rec["result"]["prompt_hash"]


# ---- the answer, mapped back -----------------------------------------------
def test_indices_map_back_and_names_are_cut_from_the_document(docs, spec):
    res = _read(docs, spec, _model(spec))["result"]
    asha, vikram = res["rows"]["directors"]
    assert asha["values"] == {"name": "ASHA RAO", "din": "11111111",
                              "designation": "Managing Director",
                              "date_signing_board_report": "2025-08-30",
                              "date_signing_fs": "2025-08-30"}
    assert asha["sources"]["din"]["where"].startswith("paragraph") \
        and asha["sources"]["date_signing_fs"]["where"] == "BS!A9"
    assert vikram["values"] == {"name": "VIKRAM SHAH", "din": "07654321",
                                "designation": "Whole Time Director",
                                "date_signing_board_report": "2025-08-30"}
    (auditor,) = res["rows"]["auditors"]
    assert auditor["values"] == {
        "name_of_audit_firm": "Mehta & Co", "name_signing": "Kiran Mehta", "frn": "123456W",
        "membership_no": "045678", "date_signing_audit_report": "2025-08-30",
        "date_signing_bs": "2025-08-30"}
    assert {v["value"] for v in res["disclosures"].values()} == {"2025-08-30"}
    assert len(res["disclosures"]) == len(spec["dates"]) == 2
    clauses = [c["element"] for c in spec["caro"]["clauses"]]
    assert set(res["caro"]) == set(clauses[:2])
    assert res["caro"][clauses[0]]["text"] == "(ii) The auditor reports favourably on matter ii."
    assert res["caro"][clauses[1]]["member"] == spec["caro"]["options"][3][0]
    # "not applicable" the clause does not say in words is the CS's call, not offered
    assert [d["what"] for d in res["dropped"]] == [f"caro.{clauses[2]}"]


def test_the_seven_digit_din_under_the_balance_sheet_is_the_same_din(docs, spec):
    lines = reports.read_signoff(docs["financials"], "BS")
    assert lines[0].where == "BS!A4" and not any("Share capital" in l.text for l in lines)
    lines.append(reports.Line("financials", "BS!D8", "DIN: 7654321", ("x", 8, 4)))  # zero lost
    dins = [t.value for t in reports.find_tokens(lines, spec["facets"]) if t.kind == "DIN"]
    assert dins == ["11111111", "07654321"]


def test_the_annexure_is_cut_by_its_numbering(docs, spec):
    lines = reports.read_docx(docs["auditors_report"], "auditors_report")
    units = reports.caro_units(lines)
    texts = ["\n".join(l.text for l in lines[a:b + 1]) for a, b in units]
    assert len(units) == 14 and texts[0].count("\n") == 1          # (i) whole, then its parts
    assert texts[11] == "(xii) The auditor reports favourably on matter xii."
    assert texts[12:] == ["(i) (a) The Company has maintained proper records of fixed assets.",
                          "(b) The title deeds are held in the name of the Company."]
    assert reports.caro_units(lines[:20]) == []                    # too few clauses: no guess


@pytest.mark.parametrize("spoil, what, reason", [
    (lambda a, p: a["directors"][0].update(din=T(p, "Date: ⟦DATE")), "directors[0].din", "wrong kind"),
    (lambda a, p: a["directors"][0].update(din=99999), "directors[0].din", "out of range"),
    (lambda a, p: a["directors"][0].update(din=T(p, "Firm Registration No")),
     "directors[0].din", "format"),
    (lambda a, p: a["directors"][0].update(din=a["directors"][1]["din"]),
     "directors[0].din", "not printed beside"),
    (lambda a, p: a["directors"][1].update(name=L(p, "Your Directors present")),
     "directors[1].name", "does not hold one name"),
    (lambda a, p: a["directors"][0].update(designation=_option(
        SPEC[0], "directors", "designation", "Director")),
     "directors[0].designation", "not what is printed"),
    (lambda a, p: a["directors"][0].update(date_signing_board_report=T(p, "Board meetings")),
     "directors[0].date_signing_board_report", "can be signed on"),
    (lambda a, p: a["directors"][0].update(date_signing_fs=T(p, "Date: ⟦DATE")),
     "directors[0].date_signing_fs", "not in the document"),
    (lambda a, p: a["auditors"][0].update(membership_no=T(p, "Firm Registration No")),
     "auditors[0].membership_no", "wrong kind"),
    (lambda a, p: a["caro"][0].update(text=999), "caro.", "out of range"),
])
def test_a_bad_index_is_dropped_with_its_reason(docs, spec, spoil, what, reason):
    SPEC[:] = [spec]
    good = _read(docs, spec, _model(spec))["result"]
    res = _read(docs, spec, _model(spec, spoil=spoil))["result"]
    hit = [d for d in res["dropped"] if d["what"].startswith(what) and reason in d["reason"]]
    assert hit, res["dropped"]
    section, field = (what.split("[")[0], what.split(".")[-1]) if "[" in what else ("caro", "")
    if section != "caro":
        n = int(what.split("[")[1][0])
        names = [r["values"].get("name") for r in res["rows"][section]]
        if field == "name":                                  # no name: the row is not offered
            assert names == ["ASHA RAO"]
        else:
            assert field not in res["rows"][section][n]["values"]
            assert len(names) == len(good["rows"][section])


SPEC = []


def test_the_same_identifier_for_two_people_goes_to_neither(docs, spec):
    def both(a, p):
        a["directors"][1]["din"] = a["directors"][0]["din"]
    res = _read(docs, spec, _model(spec, spoil=both))["result"]
    assert res["rows"]["directors"][0]["values"]["din"] == "11111111"
    assert "din" not in res["rows"]["directors"][1]["values"]


def test_an_audit_report_dated_otherwise_than_the_balance_sheet_is_withheld(tmp_path, docs, spec):
    """'As per our report of even date': two dates mean one document is a draft."""
    docs["auditors_report"] = _auditors_report(tmp_path / "late.docx", date="15 October 2025")
    for ai in (True, False):
        res = _read(docs, spec, _model(spec), ai=ai)["result"]
        found = res["rows"]["auditors"][0] if ai else res["defaults"]["auditors"]
        assert "date_signing_audit_report" not in found["values"]
        assert found["values"]["date_signing_bs"] == "2025-08-30"


def test_a_model_failure_never_raises(docs, spec):
    def boom(prompt):
        raise RuntimeError("no network")
    rec = _read(docs, spec, boom)
    assert rec["status"] == "failed" and "RuntimeError" in rec["error"]
    assert _read(docs, spec, lambda p: "not json")["status"] == "failed"


def test_without_the_model_only_what_stands_alone_is_offered(tmp_path, docs, spec):
    res = _read(docs, spec, ai=False)["result"]
    assert res["mode"] == "patterns" and res["rows"] == {} and not res["caro"]
    assert res["defaults"]["auditors"]["values"] == {
        "frn": "123456W", "membership_no": "045678", "date_signing_audit_report": "2025-08-30",
        "date_signing_bs": "2025-08-30"}
    assert res["defaults"]["auditors"]["match"] == {"frn": "123456W", "membership_no": "045678"}
    assert res["defaults"]["directors"]["values"] == {            # a date, never a DIN
        "date_signing_board_report": "2025-08-30", "date_signing_fs": "2025-08-30"}
    # two different dates in the sign-offs of one report: ambiguous, not offered
    d = Document(docs["directors_report"])
    d.add_paragraph("Date: 01-09-2025")
    d.save(docs["directors_report"])
    again = _read(docs, spec, ai=False)["result"]["defaults"]
    assert "date_signing_board_report" not in again["directors"]["values"]


def test_a_report_for_another_year_is_named_and_not_read(tmp_path, docs, spec):
    rec = rr.read(docs, spec, datetime.date(2026, 3, 31), sheet="BS", ai=False)
    assert len(rec["notes"]) == 2 and "year ending 31 Mar 2025, not this year" in rec["notes"][0]
    assert not [l for l in rec["lines"] if l["doc"] != "financials"]


# ---- the offer: one plumbing, two sources ----------------------------------
@pytest.fixture
def read_client(tmp_path, db, profile, docs, spec):   # noqa: F811
    """A client with last year's filing (two directors, DINs 11111111 and
    22222222; two auditors) and this year's reports read with the model."""
    mem = ClientMemory(CIN, clients_root=str(tmp_path / "clients"), db=db)
    d = tmp_path / "filing"
    d.mkdir()
    assert rr.start(str(d), docs, spec, FY_END, sheet_fn=lambda: "BS", run=lambda job: job(),
                    decide_fn=_model(spec), ai=True)
    documents = rr.offer(str(d), rr.key_for(docs, FY_END, True))
    return mem, _filing(tmp_path, db, profile), documents


def _pending(read_client, db, documents=True):
    mem, xml, docs_ = read_client
    return {i["key"]: i for i in services.carry_forward_pending(
        mem, db, xml, fy=FY, documents=docs_ if documents else None)}


def test_rows_are_reconciled_with_last_years_filing(read_client, db, profile):   # noqa: F811
    mem, xml, documents = read_client
    pending = _pending(read_client, db)
    both, gone = pending["directors::1"], pending["directors::2"]
    new = [i for k, i in pending.items() if k.startswith("directors::r")]
    # the same person in both (same DIN) is ONE row, saying where it was read
    assert "11111111" in both["value"] and not both["individual"] and both["flag"] is None
    assert "this year's reports (Balance sheet sign-off, BS!A9; Directors' report, paragraph"\
        in both["source"] and both["source"].endswith("and last year's filing")
    assert both["row"] == profile["directors"][0]["name"]         # the fuller name stays
    assert sum("11111111" in i["value"] for i in pending.values() if i["group"] == "directors") == 1
    # in last year's filing, nowhere in this year's documents: flagged, its own tick
    assert gone["flag"] == "not found in this year's reports — resigned?" and gone["individual"]
    # only in this year's documents: offered as new
    assert [i["row"] for i in new] == ["VIKRAM SHAH"] and not new[0]["individual"]
    assert new[0]["source"].startswith("this year's reports (") and "last year" not in new[0]["source"]
    # last year's auditors are not this year's: both flagged; this year's is new
    auditors = [i for i in pending.values() if i["group"] == "auditors"]
    assert sorted(bool(i["flag"]) for i in auditors) == [False, True, True]
    assert not os.path.exists(os.path.join(mem.dir, "profile.json"))      # offered is not saved


def test_this_years_dates_are_acceptable_last_years_are_not(read_client, db, profile):   # noqa: F811
    mem, xml, documents = read_client
    dated = [f"disclosures::{d['element']}" for d in rr.spec_for(db, FY_END)["dates"]]
    without, with_docs = _pending(read_client, db, documents=False), _pending(read_client, db)
    assert not set(dated) & set(without)                 # last year's date: quoted only
    assert all(with_docs[k]["value"] == "30 Aug 2025" and "this year's directors' report, paragraph"
               in with_docs[k]["source"] and "“Date: 30-08-2025”" in with_docs[k]["source"]
               for k in dated)
    n = services.accept_carried(mem, db, xml, dated + ["directors::1"], confirmed_by="Asha Rao",
                                fy=FY, documents=documents)
    assert n == 3
    saved = services.load_profile(mem)
    assert set(saved["disclosures"].values()) == {"2025-08-30"}
    (director,) = saved["directors"]
    assert director["date_signing_board_report"] == director["date_signing_fs"] == "2025-08-30"
    assert director["din"] == "11111111" and director["designation"] == "Managing Director"
    assert director["pan"] == profile["directors"][0]["pan"]             # standing, from last year
    assert "gross_salary" not in director                                 # last year's amount: never


def test_a_caro_remark_and_a_missing_person_need_their_own_tick(read_client, db):
    mem, xml, documents = read_client
    pending = _pending(read_client, db)
    caro = [k for k, i in pending.items() if i["group"] == "caro"]
    assert len(caro) == 2 and all(pending[k]["individual"] for k in caro)
    assert "this year's auditor's report, paragraph" in pending[caro[0]]["source"]
    # asked for together with anything else, neither is saved
    n = services.accept_carried(mem, db, xml, caro + ["directors::2", "company::pan"],
                                confirmed_by="Asha Rao", fy=FY, documents=documents)
    saved = services.load_profile(mem)
    assert n == 1 and "caro" not in saved and "directors" not in saved and saved["pan"]
    # ticked on its own, each is: the member the model chose, the annexure's own words
    assert services.accept_carried(mem, db, xml, caro[:1], confirmed_by="Asha Rao", fy=FY,
                                   documents=documents) == 1
    (clause,) = services.load_profile(mem)["caro"].values()
    assert clause["text"].startswith("(") and clause["member"]
    assert services.dismiss_carried(mem, db, xml, ["directors::2"], confirmed_by="Asha Rao",
                                    fy=FY, documents=documents) == 1
    assert "directors::2" not in _pending(read_client, db)


def test_documents_alone_offer_a_first_time_client(tmp_path, db, docs, spec):
    """No previous XML: the reports are the only source, and that is enough."""
    mem = ClientMemory(CIN, clients_root=str(tmp_path / "clients"), db=db)
    documents = rr.offer(*_started(tmp_path, docs, spec, _model(spec)))
    pending = services.carry_forward_pending(mem, db, None, fy=FY, documents=documents)
    assert sorted(i["row"] for i in pending if i["row"]) == ["ASHA RAO", "Mehta & Co", "VIKRAM SHAH"]
    keys = [i["key"] for i in pending if not i["individual"]]
    assert services.dismiss_carried(mem, db, None, keys[:1], confirmed_by="Asha Rao", fy=FY,
                                    documents=documents) == 1
    assert services.accept_carried(mem, db, None, keys[1:2], confirmed_by="Asha Rao", fy=FY,
                                   documents=documents) == 1
    left = {i["key"] for i in services.carry_forward_pending(mem, db, None, fy=FY,
                                                             documents=documents)}
    assert not set(keys[:2]) & left


def _started(tmp_path, docs, spec, decide=None, ai=True):
    d = tmp_path / "f"
    d.mkdir(exist_ok=True)
    rr.start(str(d), docs, spec, FY_END, sheet_fn=lambda: "BS", run=lambda job: job(),
             decide_fn=decide, ai=ai)
    return str(d), rr.key_for(docs, FY_END, ai)


def test_the_sign_off_of_a_sheet_the_cs_does_not_file_from_is_not_offered(tmp_path, docs, spec):
    d, key = _started(tmp_path, docs, spec, _model(spec))
    here, other = rr.offer(d, key, "BS"), rr.offer(d, key, "Balance Sheet (old)")
    assert "date_signing_fs" in here["rows"]["directors"][0]["values"]
    assert "date_signing_fs" not in other["rows"]["directors"][0]["values"]
    assert "date_signing_bs" not in other["rows"]["auditors"][0]["values"]
    assert other["rows"]["directors"][0]["values"]["din"] == "11111111"   # from the report


def test_one_pass_per_set_of_documents_and_a_failed_one_offers_nothing(tmp_path, docs, spec):
    calls = []
    decide = lambda p: (calls.append(1), _model(spec)(p))[1]
    d, key = _started(tmp_path, docs, spec, decide)
    assert rr.status(d, key)["state"] == "ok" and len(calls) == 1
    assert not rr.start(d, docs, spec, FY_END, run=lambda j: j(), decide_fn=decide, ai=True)
    assert len(calls) == 1                                           # cached for these documents
    # a replaced document is another reading: the old one answers nothing
    docs["auditors_report"] = _auditors_report(tmp_path / "new.docx", date="31 August 2025")
    new_key = rr.key_for(docs, FY_END, True)
    assert new_key != key and rr.status(d, new_key)["state"] == "none"
    assert rr.offer(d, new_key) is None

    def boom(prompt):
        raise RuntimeError("down")
    assert rr.start(d, docs, spec, FY_END, run=lambda j: j(), decide_fn=boom, ai=True)
    st = rr.status(d, new_key)
    assert st["state"] == "failed" and st["retry_in"] > 0 and rr.offer(d, new_key) is None
    assert not rr.start(d, docs, spec, FY_END, run=lambda j: j(), decide_fn=decide,
                        ai=True, by_hand=True)                       # not straight after a failure
    # a pass that never finishes is not "running" forever
    rr.start(d, docs, spec, FY_END, run=lambda j: None, decide_fn=decide, ai=True)
    rec = json.load(open(os.path.join(d, rr.FILE)))
    assert rec["status"] == "running"
    rec["pid"] = 2 ** 22 + 12345
    json.dump(rec, open(os.path.join(d, rr.FILE), "w"))
    assert rr.status(d, new_key)["state"] == "failed"


# ---- the pages -------------------------------------------------------------
def _wizard(tmp_path, decide=None):
    cfg = {"APP_DB": os.path.join(str(tmp_path), "app.db"),
           "CLIENTS_ROOT": os.path.join(str(tmp_path), "clients"), "TESTING": True}
    if decide:
        cfg["REPORT_DECIDE_FN"] = decide
    app = create_app(cfg)
    c = app.test_client()
    c.post("/start", data={"cs_name": "Asha Rao", "cin": CIN, "name": "Typed Name Ltd",
                           "fy": FY, "taxonomy": "C&I"})
    return app, c


def _upload(c, docs, only=None):
    data = {slot: (io.BytesIO(open(path, "rb").read()), os.path.basename(path))
            for slot, path in docs.items() if only is None or slot in only}
    return c.post("/upload", data=data, content_type="multipart/form-data")


def _text(c, url):
    import html
    return " ".join(html.unescape(c.get(url).get_data(as_text=True)).split())


def _profile(app):
    path = os.path.join(app.config["CLIENTS_ROOT"], CIN, "profile.json")
    return json.load(open(path)) if os.path.exists(path) else None


def test_the_pages_offer_what_was_read_and_save_nothing_unasked(tmp_path, docs, spec):
    calls = []
    app, c = _wizard(tmp_path, lambda p: (calls.append(p), _model(spec)(p))[1])
    assert "identifiers masked — is sent to the AI to match names to numbers" in _text(c, "/upload")
    blank = c.get("/company").get_data(as_text=True)
    assert _upload(c, docs).status_code == 302 and len(calls) == 1
    assert "Reports read" in _text(c, "/upload")
    html = _text(c, "/company")
    # nothing sits in an input; the rows are listed, each with its source
    for secret in ("11111111", "07654321", "123456W"):
        assert f'value="{secret}"' not in c.get("/company").get_data(as_text=True)
    assert "ASHA RAO" in html and "Mehta & Co" in html
    assert "(from this year's reports (Balance sheet sign-off, BS!A" in html
    assert "3 details for this page were read and you haven't confirmed them" in html
    assert "Use what was read for all 3" in html
    page = _text(c, "/disclosures")
    assert "Directors' report, paragraph" in page and "30 Aug 2025 — “Date: 30-08-2025”" in page
    assert "Use — check the remark" in page and "Use what was read for all 2" in page
    assert _profile(app) is None                                    # shown is not saved
    # Save on the page as it loaded files none of it
    assert c.post("/disclosures", data={"disclosures::x": ""}).status_code == 302
    assert not _profile(app).get("caro") and not _profile(app)["disclosures"]
    # the one button: everything read for the page, but never a CARO remark
    # (its address carries the version of what the page listed: routes.use_last_year)
    button = lambda url: c.post(re.search(r'formaction="([^"]*use-last-year[^"]*)"', c.get(
        url).get_data(as_text=True)).group(1).replace("&amp;", "&"))
    assert button("/company").headers["Location"].endswith("filled=3")
    assert button("/disclosures").headers["Location"].endswith("filled=2")
    saved = _profile(app)
    assert [d["din"] for d in saved["directors"]] == ["11111111", "07654321"]
    assert saved["auditors"][0]["frn"] == "123456W" and not saved.get("caro")
    assert set(saved["disclosures"].values()) == {"2025-08-30"}
    questions = _text(c, "/disclosures")
    assert "need their own tick" in questions                        # the two CARO clauses remain
    # a replaced report is read again, and what the old one said is gone
    docs["auditors_report"] = _auditors_report(tmp_path / "new.docx", date="15 October 2025")
    assert _upload(c, docs, only=("auditors_report",)).status_code == 302 and len(calls) == 2
    assert blank != c.get("/company").get_data(as_text=True)         # (saved rows now show)


def test_a_failed_reading_leaves_the_pages_as_they_were(tmp_path, docs, spec):
    def boom(prompt):
        raise RuntimeError("down")
    app, c = _wizard(tmp_path, boom)
    assert _upload(c, docs).status_code == 302
    assert "The reports could not be read" in _text(c, "/upload")
    for url in ("/company", "/disclosures"):            # as with no reports at all
        page = _text(c, url)
        # the two report text blocks are shown as they would be filed — read
        # straight from the .docx, not from the AI — so that card is not part
        # of what a failed reading must leave empty
        page = page.split("Board's report and auditor's report")[0]
        assert "Upload last year's XBRL" in page and "data-last-year" not in page
        assert not [w for w in ("ASHA RAO", "11111111", "123456W", "was read", "30 Aug 2025",
                                "haven't confirmed") if w in page]
    assert c.post("/use-last-year?page=company").headers["Location"].endswith("filled=0")
    assert _profile(app) is None


def test_without_a_key_the_pages_quote_what_stands_alone(tmp_path, docs):
    app, c = _wizard(tmp_path)
    assert "Without the AI only what stands alone is offered" in _text(c, "/upload")
    assert _upload(c, docs).status_code == 302
    assert "Reports read (without the AI)" in _text(c, "/upload")
    raw = c.get("/company").get_data(as_text=True)
    assert 'data-last-year="123456W"' in raw and 'data-last-year="045678"' in raw   # "Use", per box
    assert "11111111" not in raw and "ASHA RAO" not in raw           # whose DIN is whose: not known
    assert "haven't confirmed" not in raw and _profile(app) is None


# ---- whose number is whose; what the model may see (review 7) ---------------
def _paras(doc, *texts):
    return [reports.Line(doc, f"paragraph {n}", t, ("p", n)) for n, t in enumerate(texts, start=1)]


def _blank(spec, source, **given):
    sec = next(s for s in spec["sections"] if s["source"] == source)
    return {**{f["field"]: None for f in sec["fields"]}, **given}


def _assigned(lines, spec, **rows):
    """reports.assign() of an answer built by rows(tag), tag = {value: tag number}."""
    tokens = reports.find_tokens(lines, spec["facets"])
    tag = {t.value: n for n, t in enumerate(tokens)}
    raw = {"directors": [], "auditors": [], "dates": [], "caro": [],
           **{source: make(tag) for source, make in rows.items()}}
    res = reports.assign(lines, tokens, [], spec, decide_fn=lambda prompt: raw)
    assert res["status"] == "ok", res["error"]
    return res


def test_a_number_belongs_to_the_name_over_it_never_the_next_blocks(spec):
    """Name / designation / DIN blocks: the first DIN is one line above the
    second name and two below the first — it is still the first's."""
    lines = _paras("directors_report", "For and on behalf of the Board of Directors",
                   "Asha Rao", "Director", "DIN: 01234567",
                   "Vikram Shah", "Director", "DIN: 07654321", "Date: 02.09.2025")
    asha, vikram = 1, 4                                          # their L numbers
    swapped = lambda tag: _blank(spec, "directors", name=vikram, din=tag["01234567"])
    for answer in (lambda tag: [_blank(spec, "directors", name=asha), swapped(tag)],
                   lambda tag: [swapped(tag)]):                  # the model leaves her out
        res = _assigned(lines, spec, directors=answer)
        assert "din" not in res["rows"]["directors"][-1]["values"]
        assert ["not printed beside" in d["reason"] for d in res["dropped"]] == [True]
    res = _assigned(lines, spec, directors=lambda tag: [
        _blank(spec, "directors", name=asha, din=tag["01234567"]),
        _blank(spec, "directors", name=vikram, din=tag["07654321"])])
    assert [r["values"]["din"] for r in res["rows"]["directors"]] == ["01234567", "07654321"]
    assert not res["dropped"]


def test_the_owner_of_a_number_in_each_layout(spec):
    cell = lambda t, r, c, n=0: reports.Line("directors_report", "", t, ("t", 1, r, c, n))
    xl = lambda t, r, c: reports.Line("financials", "", t, ("x", r, c))

    def own(lines, text):
        names = reports.name_lines(lines, reports.find_tokens(lines, spec["facets"]))
        o = reports.owner(lines, names, [l.text for l in lines].index(text))
        return None if o is None else lines[o].text

    # a label is nobody's name: the number beside it is still the name's above
    labelled = _paras("auditors_report", "For Mehta & Co", "Chartered Accountants",
                      "ICAI FRN: 123456W", "Kiran Mehta", "Partner", "M. No. 045678")
    assert (own(labelled, "ICAI FRN: 123456W"), own(labelled, "M. No. 045678")) == \
        ("For Mehta & Co", "Kiran Mehta")

    rows = [cell("Name", 1, 1), cell("DIN", 1, 2), cell("Asha Rao", 2, 1), cell("01234567", 2, 2),
            cell("Vikram Shah", 3, 1), cell("07654321", 3, 2)]
    assert (own(rows, "01234567"), own(rows, "07654321")) == ("Asha Rao", "Vikram Shah")
    # two names on one row: whose the number is cannot be told
    assert own([cell("Asha Rao", 1, 1), cell("Vikram Shah", 1, 2), cell("01234567", 1, 3)],
               "01234567") is None
    blocks = [cell("Asha Rao", 1, 1), cell("DIN: 01234567", 1, 1, 1),
              cell("Vikram Shah", 1, 2), cell("DIN: 07654321", 1, 2, 1)]     # a block per cell
    assert (own(blocks, "DIN: 01234567"), own(blocks, "DIN: 07654321")) == ("Asha Rao", "Vikram Shah")
    sheet = [xl("Asha Rao", 6, 3), xl("Vikram Shah", 6, 5), xl("Director", 7, 3),
             xl("Director", 7, 5), xl("DIN:", 8, 3), xl("01234567", 8, 4), xl("DIN: 07654321", 8, 5)]
    assert (own(sheet, "01234567"), own(sheet, "DIN: 07654321")) == ("Asha Rao", "Vikram Shah")
    # blocks a row apart: the row says one person, the column another — neither
    offset = [xl("Asha Rao", 6, 3), xl("DIN: 01234567", 7, 3), xl("Vikram Shah", 7, 5),
              xl("DIN: 07654321", 8, 5)]
    assert (own(offset, "DIN: 01234567"), own(offset, "DIN: 07654321")) == (None, "Vikram Shah")
    far = _paras("directors_report", "Asha Rao", *["Director"] * 4, "DIN: 01234567")
    assert own(far, "DIN: 01234567") is None and own(far[:1] + far[3:], "DIN: 01234567") == "Asha Rao"


def test_the_company_secretarys_membership_number_is_not_the_auditors(spec):
    xl = lambda t, r: reports.Line("financials", f"BS!A{r}", t, ("x", r, 1))
    lines = [xl("As per our report of even date", 1), xl("For Mehta & Co", 2),
             xl("Chartered Accountants", 3), xl("Kiran Mehta", 4), xl("Partner", 5),
             xl("Membership No. 045678", 6), xl("Meera Iyer", 8), xl("Company Secretary", 9),
             xl("Membership No. 123456", 10)]
    auditor = lambda number: lambda tag: [_blank(
        spec, "auditors", name_of_audit_firm=1, name_signing=3, membership_no=tag[number])]
    for listed in ([_blank(spec, "directors", name=6)], []):     # the secretary listed, or not
        res = _assigned(lines, spec, auditors=auditor("123456"), directors=lambda tag: listed)
        assert "membership_no" not in res["rows"]["auditors"][0]["values"]
        assert ["not printed beside" in d["reason"] for d in res["dropped"]] == [True]
    res = _assigned(lines, spec, auditors=auditor("045678"))
    assert res["rows"]["auditors"][0]["values"]["membership_no"] == "045678"


def test_with_a_udin_printed_the_membership_number_is_the_one_it_carries(spec):
    block = ["For Mehta & Co", "Chartered Accountants", "Firm Registration No. 123456W",
             "Kiran Mehta", "Partner", "Membership No. {}", "UDIN: 25045678ABCDEF1234"]
    for number, kept in (("045678", True), ("045679", False)):   # under his own name both times
        lines = _paras("auditors_report", *(t.format(number) for t in block))
        res = _assigned(lines, spec, auditors=lambda tag: [_blank(
            spec, "auditors", name_of_audit_firm=0, name_signing=3, frn=tag["123456W"],
            membership_no=tag[number])])
        values = res["rows"]["auditors"][0]["values"]
        assert values["frn"] == "123456W" and ("membership_no" in values) == kept
        assert [d["reason"] for d in res["dropped"]] == \
            ([] if kept else ["not the membership number the UDIN carries"])


def test_no_digit_and_no_amount_in_words_is_left_outside_the_tags(spec):
    lines = _paras(
        "directors_report",
        "DIN 0123 4567 of Mr X; din:01 23 45 67; pan zzzzz9999z; M.No. 212345; ACS 12345",
        "UDIN 25212345ABCDEF1234, call +91 98765 43210 or 044-2345 6789, mail x.y@example.co.in",
        "Regd office: 12, Anna Salai, Chennai 600 002 / 600002",
        "dividend of Rs 5 per share, profit of Rs. 45 lakhs, Rupees Ten Lakhs only, 7.5%, 12 directors",
        "Rupees five crore; Fifty One Lakh and Twenty-Five Thousand; a/c 0012-3456-78",
        "signed this fifteenth day of August, 2025; met on 15th August; on 2nd Sept; 15/08; August 15",
        "FY 2024-25; 31.3.25; ID 1234 5678 9012")
    text = "\n".join(reports.masked(lines, reports.find_tokens(lines, spec["facets"])))
    assert not re.search(r"\d", re.sub(r"⟦[A-Z]+\d*⟧", "", text)), text
    assert not [w for w in ("zzzzz", "abcdef", "@", "ten", "lakh", "five", "crore", "fifty",
                            "thousand", "fifteenth", "august", "sept") if w in text.lower()], text
    assert "dividend of Rs # per share" in text and "Anna Salai, Chennai" in text   # prose is sent


def test_a_board_meeting_date_is_not_a_signing_date(docs, spec):
    """In the window and a few lines from the directors' table — but not in a sign-off."""
    d = Document(docs["directors_report"])
    d.paragraphs[3].insert_paragraph_before(
        "The Board approved these accounts at its meeting held on 20 August 2025.")
    d.save(docs["directors_report"])

    def met(a, p):
        for person in a["directors"]:
            person["date_signing_board_report"] = T(p, "approved these accounts")
    res = _read(docs, spec, _model(spec, spoil=met))["result"]
    assert [d["what"] for d in res["dropped"] if d["reason"] == "the date is not in a sign-off block"] \
        == [f"directors[{n}].date_signing_board_report" for n in (0, 1)]
    assert not [r for r in res["rows"]["directors"] if "date_signing_board_report" in r["values"]]
    assert res["rows"]["auditors"][0]["values"]["date_signing_audit_report"] == "2025-08-30"


def test_without_the_model_a_membership_number_needs_a_udin_or_an_frn_over_it(spec):
    block = ("For Mehta & Co", "Chartered Accountants", "Firm Registration No. 123456W",
             "Kiran Mehta", "Partner", "Membership No. 045678")
    secretary = ("Meera Iyer", "Company Secretary", "Membership No. 34567")

    def offered(*texts, doc="auditors_report"):
        lines = _paras(doc, *texts)
        res = reports.by_pattern(lines, reports.find_tokens(lines, spec["facets"]), spec)
        return res["defaults"].get("auditors", {}).get("values", {}).get("membership_no")

    assert offered(*block) == "045678"                             # under the FRN
    assert offered(*block[:2], *block[3:]) is None                 # no FRN, no UDIN: whose?
    assert offered(*secretary, doc="directors_report") is None
    assert offered(*block[:2], *block[3:], "UDIN: 25045678ABCDEF1234") == "045678"
    assert offered(*block, "UDIN: 25099999ABCDEF1234") is None     # the UDIN is another's
    # a secretary's number further down the page does not make the auditor's doubtful
    assert offered(*block, "Place: Pune", "Date: 30 August 2025", *secretary) == "045678"


def test_a_registration_number_under_the_partners_name_is_still_the_auditors(tmp_path, docs, spec):
    """Firm / Chartered Accountants / partner / FRN / membership number: the
    firm and its signing partner are ONE auditor entry, so a number owned by
    either of that entry's name lines is accepted (found on a real layout)."""
    d = Document()
    for text in ("INDEPENDENT AUDITOR'S REPORT",
                 "We have audited the financial statements as at 31st March, 2025.",
                 "For Mehta & Co", "Chartered Accountants", "Kiran Mehta", "Partner",
                 "Firm Registration No. 123456W", "Membership No. 045678",
                 "UDIN: 25045678ABCDEF1234", "Date: 30 August 2025"):
        d.add_paragraph(text)
    docs["auditors_report"] = str(tmp_path / "under.docx")
    d.save(docs["auditors_report"])

    decide = lambda p: {"directors": [], "dates": [], "caro": [], "auditors": [{
        "name_of_audit_firm": L(p, "For Mehta & Co"), "name_signing": L(p, "Kiran Mehta"),
        "frn": T(p, "Firm Registration No"), "membership_no": T(p, "Membership No"),
        "date_signing_audit_report": None, "date_signing_bs": None}]}
    (auditor,) = _read(docs, spec, decide)["result"]["rows"]["auditors"]
    assert auditor["values"]["frn"] == "123456W" and auditor["values"]["membership_no"] == "045678"
