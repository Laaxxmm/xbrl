"""What was READ is offered, never filled in — three rules of the offer that a
review found broken (app/services "carry-forward from last year's filing"):

  * one person is never offered twice in the page's one button;
  * a tick or the one button saves what the page SHOWED, or nothing;
  * "Not this year" to what a report said lasts as long as that report.

Synthetic documents and filing throughout (tests/test_report_reading.py,
tests/test_carry_forward.py); the model is a function, never a call."""

import json
import os
import re

from app import report_reading as rr, services
from extraction import reports
from tests.test_carry_forward import (CIN, FY, _filing, _ticks, _tree,  # noqa: F401
                                      _upload_last_year, _use_all, profile)
from tests.test_report_reading import (FY_END, _auditors_report, _model, _profile,  # noqa: F401
                                       _text, _upload, _wizard, docs, read_client, spec)

STALE = "The details on this page changed — reload it"


# ---- one person, offered once ----------------------------------------------
def _directors(db):
    return next(e for e in services._entity_sections(db, services._fields_cfg(),
                                                     "company_entities")
                if e["source"] == "directors")


def test_a_document_row_without_an_identifier_gets_its_own_tick(db):
    """The reviewer's probe: last year's filing has the director under his
    full name and DIN; this year's report prints the DIN (so he is "in the
    reports") but the row read from it is initials-and-surname with no DIN.
    The two do not merge — so the second must not ride the one button."""
    ent = _directors(db)
    line = reports.Line("directors_report", "paragraph 7", "A. M. Rao", ("p", 7))
    where = {"doc": "directors_report", "where": "paragraph 7", "line": "A. M. Rao"}
    documents = {"key": "abcdef0123456789", "defaults": {}, "disclosures": {}, "caro": {},
                 "notes": [], "lines": [line], "ids": {"11111111"},
                 "rows": {"directors": [{"values": {"name": "A. M. Rao"},
                                         "sources": {"name": where}}]}}
    draft = {"period_end": "2024-03-31", "last_year_values": {"directors": [{}]},
             "directors": [{"name": "ASHA MEERA RAO", "din": "11111111"}]}
    filed, read = services._offered_rows(ent, draft, documents)
    assert (filed["key"], filed["flag"], filed["individual"]) == ("directors::1", None, False)
    assert read["individual"] and read["values"] == {"name": "A. M. Rao"}
    assert read["flag"] == "may be the same director as ASHA MEERA RAO in last year's filing"
    items = {i["row"]: i for i in services._carried_items({}, db, draft, documents)
             if i["group"] == "directors"}
    assert [i["individual"] for i in (items["ASHA MEERA RAO"], items["A. M. Rao"])] == [False, True]
    # with nobody in last year's filing to be confused with: still its own tick, no flag
    (alone,) = services._offered_rows(ent, {}, documents)
    assert alone["individual"] and alone["flag"] is None


def test_the_one_button_does_not_add_the_same_director_twice(read_client, db, profile):   # noqa: F811
    mem, xml, documents = read_client
    asha = documents["rows"]["directors"][0]           # her DIN, dropped by the reader's guard
    del asha["values"]["din"], asha["sources"]["din"]
    pending = services.carry_forward_pending(mem, db, xml, fy=FY, documents=documents)
    twin = next(i for i in pending if i["row"] == "ASHA RAO")
    assert twin["individual"] and twin["flag"] == \
        f"may be the same director as {profile['directors'][0]['name']} in last year's filing"
    for i in pending:                                  # the one button (routes.use_last_year)
        if i["group"] == "directors" and not i["individual"]:
            services.accept_carried(mem, db, xml, [i["key"]], confirmed_by="Asha Rao", fy=FY,
                                    documents=documents)
    saved = services.load_profile(mem)["directors"]
    assert sorted(d["din"] for d in saved) == ["07654321", "11111111"]    # nobody without a DIN


# ---- what is saved is what the page showed ---------------------------------
def _processed(app):
    """A processed filing with no statement lines: the Questions page opens."""
    with open(os.path.join(app.config["CLIENTS_ROOT"], CIN, "filings", FY, "review.json"),
              "w") as fh:
        json.dump([], fh)


def test_the_version_follows_the_reading_the_file_and_the_value(read_client, db, tmp_path, profile):   # noqa: F811
    mem, xml, documents = read_client
    version = lambda **kw: {i["key"]: i["version"]
                            for i in services.carry_forward_pending(mem, db, xml, fy=FY, **kw)}
    before, after = version(), version(documents=documents)
    assert before == version()                         # the same offer: the same token
    # directors::1 saves more once the reports are read; even a detail that
    # reads the same belongs to another offer
    assert before["directors::1"] != after["directors::1"]
    assert before["company::pan"] != after["company::pan"]
    other = _filing(tmp_path, db, {**profile, "registered_office": "Elsewhere"}, name="other.xml")
    again = {i["key"]: i["version"] for i in services.carry_forward_pending(mem, db, other, fy=FY)}
    assert again["company::registered_office"] != before["company::registered_office"]
    assert again["company::pan"] != before["company::pan"]                # another file
    items = services.carry_forward_pending(mem, db, xml, fy=FY)
    assert services.offer_version(items) != services.offer_version(items[1:])
    assert services.offer_version(items) == services.offer_version([dict(i) for i in items])


def test_a_click_on_a_page_drawn_before_the_reports_were_read_saves_nothing(
        tmp_path, db, docs, spec, profile):            # noqa: F811
    """The pages are open while the reading runs in the background. When it
    finishes, `directors::1` saves this year's dates too and the one button
    would save people the page never listed: every answer drawn before is
    refused, by all three routes, and nothing is written."""
    app, c = _wizard(tmp_path, _model(spec))
    _upload_last_year(app, _filing(tmp_path, db, profile))
    _processed(app)
    old_url = _tree(c, "/company").xpath("//button/@formaction")[0]    # the pages, as drawn
    old_ticks = _ticks(c)

    assert _upload(c, docs).status_code == 302         # …the reading finishes
    _processed(app)
    r = c.post(old_url)
    assert r.status_code == 302 and r.headers["Location"].endswith("/company?stale=1")
    assert STALE in _text(c, "/company?stale=1")
    for url in ("/questions/carried", "/questions/carried/dismiss"):
        for key in ("directors::1", "company::pan"):
            r = c.post(url, data={"key": key, "version": old_ticks[key]})
            assert r.status_code == 409 and STALE in r.get_data(as_text=True)
        assert c.post(url, data={"key": "directors::1"}).status_code == 409     # no token
    assert c.post("/use-last-year?page=company").headers["Location"].endswith("stale=1")
    assert _profile(app) is None                       # nothing saved, nothing dismissed

    # the page as it is now: the button saves exactly the number it shows
    shown = int(re.search(r"Use what was read for all (\d+)", _text(c, "/company")).group(1))
    assert _use_all(c, "company").headers["Location"].endswith(f"filled={shown}")
    assert [d["din"] for d in _profile(app)["directors"]] == ["11111111", "07654321"]
    new = _ticks(c)
    key = next(k for k in new if k.startswith("caro::"))
    assert c.post("/questions/carried", data={"key": key, "version": new[key]}).status_code == 200
    assert list(_profile(app)["caro"]) == [key.split("::")[1]]


# ---- "Not this year" to a report lasts as long as the report ---------------
def test_a_dismissed_remark_is_asked_again_when_the_report_is_replaced(
        tmp_path, read_client, db, docs, spec):        # noqa: F811
    mem, xml, documents = read_client
    pending = {i["key"]: i for i in services.carry_forward_pending(
        mem, db, xml, fy=FY, documents=documents)}
    caro = next(k for k, i in pending.items() if i["group"] == "caro")
    dated = f"disclosures::{spec['dates'][0]['element']}"
    assert pending["directors::2"]["source"] == pending["company::pan"]["source"] \
        == "last year's filing" and "this year's" in pending[dated]["source"]
    gone = [caro, dated, "directors::2", "company::pan"]
    assert services.dismiss_carried(mem, db, xml, gone, confirmed_by="Asha Rao", fy=FY,
                                    documents=documents) == 4
    assert services.load_profile(mem)["carry_forward_settled"] == {
        "2024-03-31": ["company::pan", "directors::2"],            # last year's filing said
        documents["key"][:16]: sorted([caro, dated])}              # this reading said
    left = lambda d: {i["key"] for i in services.carry_forward_pending(
        mem, db, xml, fy=FY, documents=d)}
    assert not set(gone) & left(documents)

    # a new auditor's report: another reading, and what it says is asked again
    docs["auditors_report"] = _auditors_report(tmp_path / "new.docx", date="31 August 2025")
    folder = str(tmp_path / "filing")
    assert rr.start(folder, docs, spec, FY_END, sheet_fn=lambda: "BS", run=lambda job: job(),
                    decide_fn=_model(spec), ai=True)
    replaced = rr.offer(folder, rr.key_for(docs, FY_END, True))
    assert replaced["key"] != documents["key"]
    assert {caro, dated} <= left(replaced)
    assert not {"directors::2", "company::pan"} & left(replaced)   # last year's stays settled
