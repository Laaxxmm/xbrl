"""The mapping-accuracy gate (scripts/accuracy.py).

Two halves:
  * the GATE — the real pipeline over the real accuracy set, offline. Client
    data is not in git, so these skip cleanly when the config or its files
    are absent.
  * the CONTRACT — the truth definition and the simulated last-year map, on a
    tiny synthetic workbook + instance, so they are covered everywhere.
"""

import json

import pytest

from scripts import accuracy as acc

MISSING = acc.missing_inputs()
needs_client_data = pytest.mark.skipif(bool(MISSING), reason=MISSING or "client data present")

# Offline, no prior map, measured 10 Nov 2026: 91 of 121 scored lines right
# (BS 37/47, P&L 38/40, CFS 16/34). Offline is deterministic, so the slack is
# only for a line or two moving when extraction or retrieval is touched for an
# unrelated reason; a real regression costs more than three lines.
OFFLINE_RIGHT_FLOOR = 88
# With last year's filing simulated, measured potential 10 Nov 2026: 114.
PRIOR_RIGHT_FLOOR = 110


# ------------------------------------------------------------------- gate
@pytest.fixture(scope="module")
def scores(db):
    """Both modes, each workbook read once (the load is ~95% of the time)."""
    with acc.workbooks_read_once():
        return {"none": acc.run(prior="none", db=db),
                "simulated": acc.run(prior="simulated", db=db)}


def _wrong_greens(res):
    return [(r["client"], r["section"], r["label"], r["proposed"], r["truth"])
            for r in res["wrong_greens"]]


@needs_client_data
def test_offline_has_zero_wrong_greens(scores):
    assert _wrong_greens(scores["none"]) == []


@needs_client_data
def test_offline_first_proposal_right_holds_the_floor(scores):
    total = scores["none"]["total"]
    assert total["scored"] >= 115, "the scored set shrank — truth or extraction changed"
    assert total["right"] >= OFFLINE_RIGHT_FLOOR, acc.format_report(scores["none"])


@needs_client_data
def test_with_last_years_filing_zero_wrong_greens_and_110_right(scores):
    res = scores["simulated"]
    if not res["prior_map_accepted"]:
        pytest.skip("process_filing does not accept prior_map yet (Stream B) — "
                    "the simulated last-year map cannot be applied")
    assert _wrong_greens(res) == []
    assert res["total"]["right"] >= PRIOR_RIGHT_FLOOR, acc.format_report(res)


# --------------------------------------------------------------- contract
FY = "2024-25"
CIN = "U00000KA2020PTC000000"


def _monetary(db, section):
    """Elements that can carry a row of `section`, straight from taxonomy.db."""
    from app.services import statement_family, element_fits_row
    return sorted(e for e in statement_family(db, section)
                  if element_fits_row(db, e, section) is None
                  and db.element(e)["data_type"] == "monetaryItemType"
                  and not db.element(e)["abstract"])


def _label(db, element):
    return next(l["label"] for l in db.labels(element)
                if l["role"] == "label" and l["lang"] == "en")


def _instance(tmp_path, db, fy, facts, name):
    from engine.instance import InstanceBuilder
    from engine.contexts import generate_base_contexts
    from engine.facts import Fact, standard_units
    from app.services import reporting_period_from_fy
    ctxs = generate_base_contexts(reporting_period_from_fy(fy), CIN)
    xml = InstanceBuilder(db).to_bytes(CIN, ctxs, standard_units(), [
        Fact(e, c, str(v), "INR", "-1") for e, c, v in facts])
    p = tmp_path / name
    p.write_bytes(xml)
    return str(p)


@pytest.fixture
def synthetic(tmp_path, db):
    """An accepted filing with: a BS element at 1,234,567 (PY 1,000,000); a
    second BS element whose CY is the same figure in '000 but whose PY is
    different; a P&L element at the same CY figure; and a nil BS element."""
    from app.services import reporting_period_from_fy
    bs = _monetary(db, "BS")
    pl = next(e for e in _monetary(db, "PL") if e not in bs)
    a, b, nil = bs[0], bs[1], bs[2]
    xml = _instance(tmp_path, db, FY, [
        (a, "I_CY", 1234567), (a, "I_PY", 1000000),
        (b, "I_CY", 1235000), (b, "I_PY", 999),
        (pl, "D_CY", 1234567), (nil, "I_CY", 0)], "accepted.xml")
    rp = reporting_period_from_fy(FY)
    return {"a": a, "b": b, "pl": pl, "nil": nil, "xml": xml, "rp": rp,
            "filed": acc.filed_figures(xml)}


def test_truth_is_the_filed_element_for_the_figure_in_both_years(synthetic, db):
    s, rp = synthetic, synthetic["rp"]
    truth = lambda sec, cy, py=None: acc.truth_elements(
        db, s["filed"], sec, cy, py, rp.cy_end, rp.py_end)
    # current year only: rupee and '000 rounding both count
    assert truth("BS", 1234567) == {s["a"], s["b"]}
    # the prior year disagrees for b, so it is not this line's element
    assert truth("BS", 1234567, 1000000) == {s["a"]}
    assert truth("BS", -1234567, 1000000) == {s["a"]}            # either sign
    # an element with no prior-year fact is not ruled out by the line's PY
    assert truth("PL", 1234567, 5) == {s["pl"]}
    # only elements that fit the statement: the P&L element never on the BS
    assert s["pl"] not in truth("BS", 1234567)
    # no figure, no truth; and a nil fact never "matches" a sub-500 line
    assert truth("BS", 0) == set() and truth("BS", None) == set()
    assert truth("BS", 300) == set()
    assert acc.scorable({1}) and acc.scorable({1, 2, 3})
    assert not acc.scorable(set()) and not acc.scorable({1, 2, 3, 4})


def test_simulated_prior_map_has_last_year_elements_shape(synthetic, tmp_path, db):
    from app.services import last_year_elements
    s = synthetic
    sim = acc.simulated_prior_map(s["filed"], s["rp"].py_end)
    assert sim == {1000000: {s["a"]}, 999: {s["b"]}, 1000: {s["b"]}}
    # the real thing, from a real last-year filing carrying the same figures
    last = _instance(tmp_path, db, "2023-24", [
        (s["a"], "I_CY", 1000000), (s["b"], "I_CY", 999)], "last_year.xml")
    real = last_year_elements(last, s["rp"])
    assert real and all(sim[k] == v for k, v in real.items())


def test_scoreboard_end_to_end_on_a_synthetic_client(tmp_path, db, capsys, monkeypatch):
    """Tiny workbook + matching instance through the whole script: rows are
    scored against the instance, the tallies add up, exit codes follow."""
    import openpyxl
    a, b = _monetary(db, "BS")[:2]
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Balance Sheet"
    for c, h in enumerate(("Particulars", "31.03.2025", "31.03.2024"), 1):
        ws.cell(1, c, h)
    for row, (e, cy, py) in enumerate(((a, 500000, 400000), (b, 70000, 60000)), 2):
        ws.cell(row, 1, _label(db, e))
        ws.cell(row, 2, cy)
        ws.cell(row, 3, py)
    ws.cell(4, 1, "A line the filing does not carry")
    ws.cell(4, 2, 12345)
    xlsx = tmp_path / "fs.xlsx"
    wb.save(xlsx)
    xml = _instance(tmp_path, db, FY, [(a, "I_CY", 500000), (a, "I_PY", 400000),
                                       (b, "I_CY", 70000), (b, "I_PY", 60000)], "acc.xml")
    cfg = tmp_path / "set.json"
    cfg.write_text(json.dumps({"clients": [{"name": "tiny", "fy": FY, "workbook": str(xlsx),
                                            "accepted_xml": xml, "sheets": None}]}))
    assert acc.missing_inputs(str(cfg)) == ""

    res = acc.run(str(cfg), db=db)
    by_label = {r["label"]: r for r in res["rows"]}
    assert by_label[_label(db, a)]["truth"] == [a] and by_label[_label(db, b)]["truth"] == [b]
    t = res["total"]
    assert (t["lines"], t["scored"], t["unscored"]) == (3, 2, 1)
    assert sum(v["right"] + v["wrong"] for v in t["bands"].values()) + t["no_proposal"] == t["scored"]
    assert t["right"] == sum(r["right"] for r in res["rows"] if r["scored"])
    assert res["by_client"]["tiny"]["by_statement"]["BS"] == t
    assert not any(r["confidence"] == "green" for r in res["rows"])   # offline is never green
    json.dumps(res)                                                   # --json must serialise

    assert acc.main(["--config", str(cfg), "--json", str(tmp_path / "out.json")]) == 0
    assert json.loads((tmp_path / "out.json").read_text())["total"] == t
    assert "WRONG GREENS: 0" in capsys.readouterr().out
    assert acc.main(["--config", str(cfg), "--min-right", "99"]) == 1
    # a wrong green fails the run whatever else is right
    res["wrong_greens"] = [dict(res["rows"][0], confidence="green", right=False)]
    monkeypatch.setattr(acc, "run", lambda *a, **k: res)
    assert acc.main(["--config", str(cfg)]) == 1
    assert "WRONG GREENS: 1" in capsys.readouterr().out
