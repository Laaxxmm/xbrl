"""Compare with a filed XML (app/compare.py, app/routes_compare.py).

Two small synthetic instances built with the engine cover every bucket; no
client data, and every element/axis/role comes from taxonomy.db and
data/validator_rules.json (CLAUDE.md rule 2).
"""

import dataclasses
import io
import json
import os

import pytest

from app import compare as cmp
from app.compare import compare_instances, view_sections
from app.services import SECTION_TITLE, reporting_period_from_fy
from engine.contexts import generate_base_contexts, generate_explicit_dim_contexts
from engine.facts import Fact, standard_units
from engine.instance import InstanceBuilder
from validators import DEFAULT_RULES

FY = "2024-25"
CIN = "U00000KA2020PTC000000"
OTHER_CIN = "U11111KA2020PTC111111"
with open(DEFAULT_RULES, encoding="utf-8") as _fh:
    RULES = json.load(_fh)


# ------------------------------------------------------------- fixtures
def _statement(db, key, period_type):
    """Monetary lines of one primary statement, straight from taxonomy.db."""
    marks = ",".join("?" * len(RULES["statement_elrs"][key]))
    return [r[0] for r in db.con.execute(
        "SELECT DISTINCT e.name FROM elements e JOIN presentation p ON p.child = e.name "
        f"WHERE p.elr IN ({marks}) AND e.data_type = 'monetaryItemType' "
        "AND e.abstract = 0 AND e.period_type = ? ORDER BY e.name",
        (*RULES["statement_elrs"][key], period_type))]


def _plain(db, data_type):
    """Non-abstract duration elements of a data type that sit in a note role."""
    statement = [u for us in RULES["statement_elrs"].values() for u in us]
    marks = ",".join("?" * len(statement))
    return [r[0] for r in db.con.execute(
        "SELECT DISTINCT e.name FROM elements e JOIN presentation p ON p.child = e.name "
        f"WHERE e.data_type = ? AND e.abstract = 0 AND e.period_type = 'duration' "
        f"AND p.elr NOT IN ({marks}) ORDER BY e.name", (data_type, *statement))]


def _note_table(db):
    """(role uri, axis, two members, a monetary instant element) of one note
    whose role presents both the axis and the element."""
    statement = {u for us in RULES["statement_elrs"].values() for u in us}
    for elr, axis in db.con.execute(
            "SELECT p.elr, p.child FROM presentation p JOIN elements e ON e.name = p.child "
            "WHERE e.substitution_group LIKE '%dimensionItem' AND COALESCE(e.typed_domain_ref, '') = '' "
            "ORDER BY p.elr, p.child"):
        if elr in statement:
            continue
        members = db.axis_members(axis)
        el = db.con.execute(
            "SELECT e.name FROM elements e JOIN presentation p ON p.child = e.name "
            "WHERE p.elr = ? AND e.data_type = 'monetaryItemType' AND e.abstract = 0 "
            "AND e.period_type = 'instant' AND e.name NOT IN "
            "(SELECT child FROM presentation WHERE elr != ?) ORDER BY e.name",
            (elr, elr)).fetchone()
        if len(members) >= 2 and el:
            return elr, axis, members[:2], el[0]
    raise AssertionError("no note table found in taxonomy.db")


def _build(db, facts, cin=CIN, fy=FY, table=None, prefix=""):
    """facts: (element, context id, value, unit id or None). `prefix` renames
    every context id, the way another tool's file would."""
    rp = reporting_period_from_fy(fy)
    ctxs = generate_base_contexts(rp, cin)
    if table:
        _, axis, members, _ = table
        ctxs += generate_explicit_dim_contexts(
            db, db.element(axis)["qname"], "I_CY", ("instant", rp.cy_end), cin,
            members=members)
    ctxs = [dataclasses.replace(c, id=prefix + c.id) for c in ctxs]
    return InstanceBuilder(db).to_bytes(cin, ctxs, standard_units(), [
        Fact(e, prefix + c, str(v), u, "-1" if u == "INR" else ("2" if u else None))
        for e, c, v, u in facts])


@pytest.fixture(scope="module")
def pair(db):
    """Ours (declared in thousands) and a reference (declared in actual
    rupees, other context ids) that between them hit every bucket."""
    bs, pl = _statement(db, "BS", "instant"), _statement(db, "PL", "duration")
    txt, dec = _plain(db, "stringItemType"), _plain(db, "decimalItemType")
    table = _note_table(db)
    m1, m2 = (f"{m}_I_CY" for m in table[2])
    note_el = table[3]
    rounding = RULES["rounding_element"]
    r_ctx = "D_CY" if db.element(rounding)["period_type"] == "duration" else "I_CY"
    e = {"same": bs[0], "rounding": bs[1], "differs": bs[2], "missing": bs[3],
         "missing_zero": bs[4], "extra": bs[5], "extra_zero": bs[6],
         "moved_ref": bs[7], "moved_ours": bs[8], "opposite": pl[0],
         "text_same": txt[0], "text_differs": txt[1], "text_missing": txt[2],
         "text_extra": txt[3], "unit": dec[0], "note": note_el}
    ours = [
        (rounding, r_ctx, "Thousands", None),
        (e["same"], "I_CY", 1000000, "INR"),
        (e["rounding"], "I_CY", 1235000, "INR"),
        (e["differs"], "I_CY", 5123000, "INR"),
        (e["opposite"], "D_CY", -3921000, "INR"),
        (e["extra"], "I_CY", 2468000, "INR"),
        (e["extra"], "I_PY", 5000000, "INR"),          # round: never paired
        (e["extra_zero"], "I_CY", 0, "INR"),
        (e["moved_ours"], "I_PY", 9876000, "INR"),
        (e["text_same"], "D_CY", "Straight line  method", None),
        (e["text_differs"], "D_CY", "Written down value", None),
        (e["text_extra"], "D_CY", "Only we say this", None),
        (e["unit"], "D_CY", 20, "Pure"),
        (e["note"], m1, 1500000, "INR"),
    ]
    ref = [
        (rounding, r_ctx, "Actual", None),
        (e["same"], "I_CY", "1000000.00", "INR"),
        (e["rounding"], "I_CY", "1234567.40", "INR"),
        (e["differs"], "I_CY", 7123000, "INR"),
        (e["opposite"], "D_CY", 3921000, "INR"),
        (e["missing"], "I_CY", 4321000, "INR"),
        (e["missing"], "I_PY", 5000000, "INR"),        # round: never paired
        (e["missing_zero"], "I_CY", 0, "INR"),
        (e["moved_ref"], "I_PY", 9876000, "INR"),
        (e["text_same"], "D_CY", "<p>Straight&nbsp;line\n method</p>", None),
        (e["text_differs"], "D_CY", "<script>alert(1)</script>Straight line & more", None),
        (e["text_missing"], "D_CY", "<p>" + "long policy text " * 40 + "</p>", None),
        (e["unit"], "D_CY", 20, "INR"),
        (e["note"], m1, 1500000, "INR"),
        (e["note"], m2, 1600000, "INR"),
    ]
    return {"e": e, "table": table, "ref_facts": ref,
            "ours": _build(db, ours, table=table),
            "ref": _build(db, ref, table=table, prefix="X9_")}


def _rows(result):
    return {(r["element"], r["period"], r["detail"]): (r, s)
            for s in result["sections"] for r in s["rows"]}


def _bucket(result, element):
    return sorted(r["bucket"] for (el, _, _), (r, _) in _rows(result).items()
                  if el == element)


# --------------------------------------------------------------- engine
def test_every_bucket_and_the_headline(pair, db):
    res = compare_instances(pair["ours"], pair["ref"], db)
    e, h = pair["e"], res["headline"]
    assert res["ok"] and res["error"] is None and res["cin"] == CIN
    assert _bucket(res, e["same"]) == ["same"]
    assert _bucket(res, e["rounding"]) == ["rounding"]
    assert _bucket(res, e["differs"]) == ["differs"]
    assert _bucket(res, e["opposite"]) == ["opposite_sign"]
    assert _bucket(res, e["missing"]) == ["missing_number", "missing_number"]
    assert _bucket(res, e["missing_zero"]) == ["missing_zero"]
    assert _bucket(res, e["extra"]) == ["extra_number", "extra_number"]
    assert _bucket(res, e["extra_zero"]) == ["extra_zero"]
    assert _bucket(res, e["text_same"]) == ["same"]          # markup, &nbsp;, spacing
    assert _bucket(res, e["text_differs"]) == ["differs"]
    assert _bucket(res, e["text_missing"]) == ["missing_text"]
    assert _bucket(res, e["text_extra"]) == ["extra_text"]
    assert _bucket(res, e["unit"]) == ["unit"]
    # the rounding element itself: declared differently, reported, both levels
    assert res["rounding"] == {"ours": "Thousands", "reference": "Actual"}
    assert _bucket(res, cmp.load_rules(DEFAULT_RULES, db)["rounding_element"]) == ["differs"]
    assert h == {**h, "reference_facts": 15, "our_facts": 14, "same": 3,
                 "rounding": 1, "unit_differs": 1, "differs": 3, "opposite_sign": 1,
                 "moved": 1, "missing_numbers": 3, "missing_numbers_statements": 2,
                 "missing_numbers_notes": 1, "missing_zeros": 1, "missing_text": 1,
                 "extra_numbers": 2, "extra_text": 1, "extra_zeros": 1}
    # every reference fact lands in exactly one bucket
    assert sum(h[k] for k in ("same", "rounding", "unit_differs", "differs",
                              "opposite_sign", "moved", "missing_numbers",
                              "missing_zeros", "missing_text")) == h["reference_facts"]
    s = h["sentence"]
    assert "4 of the 9 facts that both files carry disagree" in s
    assert "ours Thousands, reference Actual" in s
    assert "2 statement figures, 1 note or disclosure figure, 1 zero and 1 text item" in s
    assert "1 figure the reference files sits under a different element" in s


def test_rounding_is_not_called_wrong(pair, db):
    res = compare_instances(pair["ours"], pair["ref"], db)
    row = next(r for (el, _, _), (r, _) in _rows(res).items()
               if el == pair["e"]["rounding"])
    assert row["note"] == "Same figure, rounding differs"
    assert (row["ours"], row["reference"]) == ("1235000", "1234567.40")
    # a whole rounding unit apart is a different filed figure, and says so
    D = cmp.Decimal
    assert cmp._figures(D(1235000), D(1234000), D(1000)) == "differs"
    assert cmp._figures(D(1235000), D(1234001), D(1000)) == "rounding"
    assert cmp._figures(D(-1235000), D(1234567), D(1000)) == "opposite_sign"


def test_same_declared_level_but_different_precision(db):
    """Both files say Actual; one keeps paise, the other whole rupees. That is
    still the same figure, and a rupee apart is still a difference."""
    bs = _statement(db, "BS", "instant")
    rounding = RULES["rounding_element"]
    r_ctx = "D_CY" if db.element(rounding)["period_type"] == "duration" else "I_CY"
    level = (rounding, r_ctx, "Actual", None)
    ours = _build(db, [level, (bs[0], "I_CY", "116251984.15", "INR"),
                       (bs[1], "I_CY", "47881295.36", "INR"),
                       (bs[2], "I_CY", "500", "INR")])
    ref = _build(db, [level, (bs[0], "I_CY", "116251984", "INR"),
                      (bs[1], "I_CY", "47881296", "INR"),
                      (bs[2], "I_CY", "501", "INR")])
    res = compare_instances(ours, ref, db)
    assert _bucket(res, bs[0]) == _bucket(res, bs[1]) == ["rounding"]
    assert _bucket(res, bs[2]) == ["differs"]
    assert "both declare Actual" in res["headline"]["sentence"]


def test_typed_members_are_matched_by_what_they_say_not_their_number(db):
    """Each tool numbers directors, auditors and parties its own way."""
    from engine.contexts import generate_typed_dim_contexts
    axis = db.con.execute(
        "SELECT name FROM elements WHERE substitution_group LIKE '%dimensionItem' "
        "AND COALESCE(typed_domain_ref, '') != '' ORDER BY name").fetchone()[0]
    name, role, _ = _plain(db, "stringItemType")[:3]
    rp = reporting_period_from_fy(FY)

    def build(people):                       # {typed value: (name, role)}
        ctxs = generate_base_contexts(rp, CIN) + generate_typed_dim_contexts(
            db, db.element(axis)["qname"], "D_CY",
            ("duration", rp.cy_start, rp.cy_end), CIN, list(people))
        by_value = {c.dims[0].value: c.id for c in ctxs if c.dims}
        return InstanceBuilder(db).to_bytes(CIN, ctxs, standard_units(), [
            Fact(el, by_value[v], text) for v, pair in people.items()
            for el, text in zip((name, role), pair)])

    ours = build({"1": ("Asha Rao", "Director"), "2": ("Vikram Shah", "Director"),
                  "3": ("Only Ours", "Secretary")})
    ref = build({"1": ("Vikram Shah", "Director"), "2": ("Asha Rao", "Director"),
                 "3": ("Only Theirs", "Manager")})
    res = compare_instances(ours, ref, db)
    h = res["headline"]
    # the two people both files name agree in full; nobody's name "differs"
    assert (h["same"], h["differs"]) == (4, 2)
    assert sorted(r["ours"] for r, _ in _rows(res).values()
                  if r["bucket"] == "differs") == ["Only Ours", "Secretary"]


def test_capitals_and_punctuation_are_called_out_as_such(db):
    el = _plain(db, "stringItemType")[0]
    res = compare_instances(_build(db, [(el, "D_CY", "Whole Time Director", None)]),
                            _build(db, [(el, "D_CY", "Whole-time director", None)]), db)
    (row, _), = _rows(res).values()
    assert row["bucket"] == "differs" and "capitals" in row["note"]


def test_filed_under_another_element_shows_both(pair, db):
    res = compare_instances(pair["ours"], pair["ref"], db)
    e = pair["e"]
    row = next(r for (el, _, _), (r, _) in _rows(res).items() if el == e["moved_ref"])
    assert row["bucket"] == "moved" and row["ours_element"] == e["moved_ours"]
    assert row["ours"] == row["reference"] == "9876000"
    assert e["moved_ours"] in row["note"]
    # our fact is shown once, with the reference line — not again as an extra
    assert _bucket(res, e["moved_ours"]) == []
    # a round figure (5,000,000) under two elements is coincidence, not a move
    assert "moved" not in _bucket(res, e["missing"])


def test_identity_ignores_context_ids_and_respects_dimensions(pair, db):
    res = compare_instances(pair["ours"], pair["ref"], db)
    elr, axis, members, note_el = pair["table"]
    title = db.con.execute("SELECT definition FROM elrs WHERE uri = ?",
                           (elr,)).fetchone()[0]
    found = {r["bucket"]: (r, s) for (el, _, _), (r, s) in _rows(res).items()
             if el == note_el}
    # same member in both = same fact, though every context id differs;
    # the other member is a different fact, missing from ours
    assert set(found) == {"same", "missing_number"}
    row, section = found["missing_number"]
    assert section["kind"] == "note" and section["title"] in title
    assert not section["title"].startswith("[")
    assert row["detail"] and "[" not in row["detail"]        # member label, in words


def test_grouped_by_statement_with_taxonomy_labels(pair, db):
    res = compare_instances(pair["ours"], pair["ref"], db)
    e = pair["e"]
    titles = [s["title"] for s in res["sections"]]
    assert titles[:2] == [SECTION_TITLE["BS"], SECTION_TITLE["PL"]]
    (row, section), = [v for (el, _, _), v in _rows(res).items() if el == e["same"]]
    assert section["title"] == SECTION_TITLE["BS"] and section["kind"] == "statement"
    assert row["label"] == next(l["label"] for l in db.labels(e["same"])
                                if l["role"] == "label" and l["lang"] == "en")
    assert row["period"] == "at 31 Mar 2025"
    for s in res["sections"]:
        assert sum(s["counts"].values()) == len(s["rows"])


def test_text_is_previewed_never_dumped(pair, db):
    res = compare_instances(pair["ours"], pair["ref"], db)
    e = pair["e"]
    long_row = next(r for (el, _, _), (r, _) in _rows(res).items()
                    if el == e["text_missing"])
    assert len(long_row["reference"]) <= cmp.TEXT_PREVIEW + 1
    assert long_row["reference"].endswith("…") and "<p>" not in long_row["reference"]
    diff = next(r for (el, _, _), (r, _) in _rows(res).items()
                if el == e["text_differs"])
    assert "<" not in diff["reference"] and diff["note"] == "Different value"
    json.dumps(res)                                          # serialisable as is


def test_filters_keep_zeros_and_matches_folded(pair, db):
    res = compare_instances(pair["ours"], pair["ref"], db)
    everything = view_sections(res, "all")
    bs = next(s for s in everything if s["title"] == SECTION_TITLE["BS"])
    assert all(r["bucket"] not in cmp.QUIET for r in bs["rows"])
    assert {b for b, _, _ in bs["quiet"]} == {"same", "missing_zero", "extra_zero"}
    numbers = view_sections(res, "numbers")
    assert {r["bucket"] for s in numbers for r in s["rows"]} == {"missing_number"}
    assert all(not s["quiet"] for s in numbers)
    diffs = {r["bucket"] for s in view_sections(res, "differences") for r in s["rows"]}
    assert diffs == {"differs", "opposite_sign", "moved", "rounding", "unit",
                     "extra_number", "extra_text"}
    assert view_sections(res, "nonsense") == everything


def test_refuses_another_company_period_or_a_non_instance(pair, db):
    other = _build(db, pair["ref_facts"], cin=OTHER_CIN, table=pair["table"])
    res = compare_instances(pair["ours"], other, db)
    assert not res["ok"] and "different company" in res["error"]
    assert OTHER_CIN in res["error"] and "sections" not in res
    last_year = _build(db, [(pair["e"]["same"], "I_CY", 1, "INR")], fy="2023-24")
    res = compare_instances(pair["ours"], last_year, db)
    assert not res["ok"] and "different reporting period" in res["error"]
    assert "31 Mar 2024" in res["error"]
    for junk in (b"not xml at all", b"<html><body>hello</body></html>", b""):
        res = compare_instances(pair["ours"], junk, db)
        assert not res["ok"] and "could not be read" in res["error"]


def test_paths_and_bytes_are_both_accepted(pair, db, tmp_path):
    a, b = tmp_path / "ours.xml", tmp_path / "ref.xml"
    a.write_bytes(pair["ours"]), b.write_bytes(pair["ref"])
    assert (compare_instances(str(a), str(b), db)["headline"]
            == compare_instances(pair["ours"], pair["ref"], db)["headline"])


def test_external_entities_in_an_upload_are_never_resolved(pair, db, tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("TOP-SECRET-CONTENT")
    marker = b"Straight line &amp; more"
    assert marker in pair["ref"]
    hostile = pair["ref"].replace(marker, b"&xxe;", 1)
    head, body = hostile.split(b"?>", 1)
    hostile = (head + b'?><!DOCTYPE x [<!ENTITY xxe SYSTEM "file://'
               + str(secret).encode() + b'">]>' + body)
    res = compare_instances(pair["ours"], hostile, db)
    assert "TOP-SECRET-CONTENT" not in json.dumps(res)


def test_command_line_prints_the_headline_and_writes_json(pair, tmp_path, capsys):
    from scripts import compare_xml
    a, b, out = tmp_path / "ours.xml", tmp_path / "ref.xml", tmp_path / "out.json"
    a.write_bytes(pair["ours"]), b.write_bytes(pair["ref"])
    assert compare_xml.main([str(a), str(b), "--json", str(out)]) == 0
    assert "that both files carry disagree" in capsys.readouterr().out
    saved = json.loads(out.read_text(encoding="utf-8"))
    assert saved["headline"]["same"] == 3 and saved["sections"]
    b.write_bytes(b"junk")
    assert compare_xml.main([str(a), str(b)]) == 2


# ---------------------------------------------------------------- screen
@pytest.fixture
def client(tmp_path):
    from app import create_app
    app = create_app({"APP_DB": os.path.join(str(tmp_path), "app.db"),
                      "CLIENTS_ROOT": os.path.join(str(tmp_path), "clients"),
                      "TESTING": True})
    c = app.test_client()
    r = c.post("/start", data={"cs_name": "Test CS", "cin": CIN, "name": "Synthetic Co",
                               "fy": FY, "taxonomy": "C&I"})
    assert r.status_code == 302
    c.filing_dir = os.path.join(app.config["CLIENTS_ROOT"], CIN, "filings", FY)
    os.makedirs(os.path.join(c.filing_dir, "uploads"), exist_ok=True)
    return c


def _stored(client):
    updir = os.path.join(client.filing_dir, "uploads")
    return sorted(f for f in os.listdir(updir) if f.startswith("reference_xml_"))


def _post(client, data, name):
    return client.post("/compare", content_type="multipart/form-data",
                       data={"reference_xml": (io.BytesIO(data), name)})


def test_screen_needs_a_generated_xml_first(client, pair):
    html = client.get("/compare").get_data(as_text=True)
    assert "No XML has been generated" in html and 'href="/generate"' in html
    assert 'type="file"' not in html
    r = _post(client, pair["ref"], "ref.xml")               # nothing to compare with
    assert r.status_code == 200 and _stored(client) == []


def test_screen_upload_compare_filter_and_download(client, pair, db):
    with open(os.path.join(client.filing_dir, "generated.xml"), "wb") as fh:
        fh.write(pair["ours"])
    e = pair["e"]
    label = lambda el: next(l["label"] for l in db.labels(el)
                            if l["role"] == "label" and l["lang"] == "en")
    html = client.get("/compare").get_data(as_text=True)
    assert 'type="file"' in html and 'accept=".xml' in html and "How ours compares" not in html
    assert client.get("/compare/download").status_code == 302   # nothing yet

    r = _post(client, pair["ref"], "Vendor File (final).xml")
    html = r.get_data(as_text=True)
    assert r.status_code == 200 and "How ours compares" in html
    assert "4 of the 9 facts that both files carry disagree" in html
    assert "Same figure, rounding differs" in html and "1,234,567.40" in html
    assert label(e["differs"]) in html and e["differs"] in html
    assert "<details" in html and "<details open" not in html.replace(
        '<details class="help" open', "")                   # sections start folded
    assert "<script>alert(1)" not in html and "&lt;p&gt;" not in html
    assert _stored(client) == ["reference_xml_Vendor_File_final.xml"]

    # a new upload replaces the earlier one; a revisit shows the result again
    _post(client, pair["ref"], "second.xml")
    assert _stored(client) == ["reference_xml_second.xml"]
    assert "How ours compares" in client.get("/compare").get_data(as_text=True)

    only = client.get("/compare?show=numbers").get_data(as_text=True)
    assert label(e["missing"]) in only and label(e["differs"]) not in only
    assert label(e["same"]) not in only

    r = client.get("/compare/download")
    assert r.status_code == 200 and "attachment" in r.headers["Content-Disposition"]
    full = json.loads(r.get_data(as_text=True))
    assert set(full) == {"ok", "error", "cin", "period", "rounding",
                         "duplicates_ignored", "headline", "buckets", "sections"}
    assert sum(len(s["rows"]) for s in full["sections"]) == 19


def test_screen_rejects_bad_uploads_and_keeps_the_good_one(client, pair, db, monkeypatch):
    with open(os.path.join(client.filing_dir, "generated.xml"), "wb") as fh:
        fh.write(pair["ours"])
    r = _post(client, b"MZ...", "evil.exe")
    assert "not an accepted file type" in r.get_data(as_text=True) and _stored(client) == []
    r = _post(client, b"<<<not xml", "broken.xml")
    assert "could not be read" in r.get_data(as_text=True) and _stored(client) == []

    _post(client, pair["ref"], "good.xml")
    other = _build(db, pair["ref_facts"], cin=OTHER_CIN, table=pair["table"])
    html = _post(client, other, "other.xml").get_data(as_text=True)
    assert "different company" in html and "How ours compares" not in html
    assert _stored(client) == ["reference_xml_good.xml"]

    from app import routes_compare
    monkeypatch.setattr(routes_compare, "MAX_REFERENCE_BYTES", 100)
    html = _post(client, pair["ref"], "huge.xml").get_data(as_text=True)
    assert "too large" in html and _stored(client) == ["reference_xml_good.xml"]

    # same-origin guard covers this route like every other write
    r = client.post("/compare", headers={"Origin": "http://evil.example"},
                    content_type="multipart/form-data",
                    data={"reference_xml": (io.BytesIO(pair["ref"]), "x.xml")})
    assert r.status_code == 403


def test_screen_without_a_filing_goes_to_start(tmp_path):
    from app import create_app
    app = create_app({"APP_DB": os.path.join(str(tmp_path), "app.db"),
                      "CLIENTS_ROOT": os.path.join(str(tmp_path), "clients"),
                      "TESTING": True})
    c = app.test_client()
    assert c.get("/compare").status_code == 302
    assert c.get("/compare/download").status_code == 302


def test_adopting_the_reference_writes_it_audits_and_invalidates_the_old_file(
        client, pair, monkeypatch):
    from types import SimpleNamespace
    from app import db as appdb

    with open(os.path.join(client.filing_dir, "generated.xml"), "wb") as fh:
        fh.write(pair["ours"])
    _post(client, pair["ref"], "accepted.xml")
    written = b"<xbrli:xbrl xmlns:xbrli='http://www.xbrl.org/2003/instance'/>"

    def fake_generate(path, db):
        assert path.endswith("reference_xml_accepted.xml")
        return {"cin": CIN, "xml": written, "fact_count": 1,
                "report": SimpleNamespace(is_clean=True, summary=lambda: "clean")}

    monkeypatch.setattr("app.routes_compare.services.generate_from_instance",
                        fake_generate)
    r = client.post("/compare/adopt", data={"confirm": "yes"})
    assert r.status_code == 302 and "adopted=1" in r.headers["Location"]
    with open(os.path.join(client.filing_dir, "generated.xml"), "rb") as fh:
        assert fh.read() == written
    con = appdb.connect(client.application.config["APP_DB"])
    try:
        assert con.execute("SELECT status FROM filings WHERE cin=? AND fy=?",
                           (CIN, FY)).fetchone()["status"] == "generated"
        rows = [dict(x) for x in con.execute(
            "SELECT action, element FROM audit_log WHERE action='adopt_reference'")]
        assert rows and rows[0]["element"] == "reference_xml_accepted.xml"
    finally:
        con.close()
    html = client.get("/compare?adopted=1").get_data(as_text=True)
    assert "The accepted reference is now this filing" in html


def test_adopting_needs_the_confirmation_tick(client, pair):
    with open(os.path.join(client.filing_dir, "generated.xml"), "wb") as fh:
        fh.write(pair["ours"])
    _post(client, pair["ref"], "accepted.xml")
    r = client.post("/compare/adopt", data={})
    assert r.status_code == 400 and "Tick the confirmation" in r.get_data(as_text=True)
