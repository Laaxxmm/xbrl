"""Last year's accepted filing as a skeleton (app/skeleton.py): prior-year
figures carried fact for fact, zeros only where provable or standing, each as
one decision the CS takes.

Small synthetic instances and one synthetic workbook, built with the engine
and openpyxl; every element, axis and role is looked up in taxonomy.db and
data/validator_rules.json (CLAUDE.md rule 2). No client data.
"""

import io
import json
import os

import pytest

from app import create_app, questions, services, skeleton
from app import db as appdb
from engine.contexts import (Context, TypedDim, generate_base_contexts,
                             generate_explicit_dim_contexts, generate_typed_dim_contexts)
from engine.facts import Fact, derive_unit, is_numeric, standard_units
from engine.instance import InstanceBuilder
from engine.load import parse_instance
from engine.rounding import rounding_level
from matcher.memory import ClientMemory
from validators import DEFAULT_RULES
from validators.model import Severity
from validators.util import load_rules

FY, LAST_FY = "2024-25", "2023-24"
CIN = "U00000KA2020PTC000000"
OTHER_CIN = "U11111KA2020PTC111111"
LEVEL = "Thousands"
with open(DEFAULT_RULES, encoding="utf-8") as _fh:
    RULES = json.load(_fh)
BS_ROLE = RULES["statement_elrs"]["BS"][0]


# ------------------------------------------------------------- taxonomy
def _amount(db, name, period="instant") -> bool:
    e = db.element(name)
    return bool(e and not e["abstract"] and e["data_type"] == "monetaryItemType"
                and e["period_type"] == period)


def _bs_rollups(db) -> dict:
    """{total: [lines]} of the balance-sheet calculation role (all added)."""
    out = {}
    for r in db.con.execute("SELECT parent, child, weight FROM calculation "
                            "WHERE elr = ? ORDER BY parent, ord", (BS_ROLE,)):
        out.setdefault(r["parent"], []).append((r["child"], r["weight"]))
    return {p: [c for c, _ in kids] for p, kids in out.items()
            if _amount(db, p) and all(w == 1 and _amount(db, c) for c, w in kids)}


def _plus_only_part(db, line):
    """A line that sums into `line` in a role where every line is added."""
    roles = {}
    for r in db.calc_children(line):
        roles.setdefault(r["elr"], []).append((r["child"], r["weight"]))
    return next((kids[0][0] for kids in roles.values()
                 if all(w == 1 and _amount(db, c) for c, w in kids)), None)


@pytest.fixture(scope="module")
def tx(db):
    """Elements for the scenarios, straight from taxonomy.db: a total with
    five or more plain lines (the third has a part of its own); a three-level
    chain total > line > part; a balance-sheet face line outside that total;
    a P&L face flow; one note table (axis, member, element) and a member of
    some other axis; one typed axis; an opening balance of a roll-forward; a
    total that subtracts one of its lines; a cash outflow the cash flow
    subtracts."""
    rolls = _bs_rollups(db)
    total = next(p for p in sorted(rolls)
                 if len(rolls[p]) >= 5 and not any(c in rolls for c in rolls[p]))
    deep = next(c for c in rolls[total] if _plus_only_part(db, c))
    rest = [c for c in rolls[total] if c != deep]
    lines = rest[:2] + [deep] + rest[2:]
    top = next(p for p in sorted(rolls) if any(c in rolls for c in rolls[p]))
    mid = next(c for c in rolls[top] if c in rolls)
    other = next(c for p in sorted(rolls) if p not in (total, top, mid)
                 for c in rolls[p] if c not in rolls and c not in rolls[total])
    flow = next(e for e in sorted(skeleton._face(db, RULES, "PL")) if _amount(db, e, "duration"))
    axis, member, cell = next(
        (a, db.axis_members(a)[0], el)
        for elr, a in db.con.execute(
            "SELECT p.elr, p.child FROM presentation p JOIN elements e ON e.name = p.child "
            "WHERE e.substitution_group LIKE '%dimensionItem' "
            "AND COALESCE(e.typed_domain_ref, '') = '' ORDER BY p.elr, p.child")
        if db.axis_members(a)
        for (el,) in db.con.execute(
            "SELECT e.name FROM elements e JOIN presentation p ON p.child = e.name "
            "WHERE p.elr = ? AND e.data_type = 'monetaryItemType' AND e.abstract = 0 "
            "AND e.period_type = 'instant' ORDER BY e.name LIMIT 1", (elr,)))
    stranger = next(
        m for (a,) in db.con.execute(
            "SELECT name FROM elements WHERE substitution_group LIKE '%dimensionItem' "
            "AND COALESCE(typed_domain_ref, '') = '' ORDER BY name")
        for m in db.axis_members(a) if m not in db.axis_members(axis))
    typed = db.con.execute("SELECT name FROM elements WHERE COALESCE(typed_domain_ref, '') "
                           "!= '' ORDER BY name").fetchone()[0]
    text = db.con.execute(
        "SELECT name FROM elements WHERE data_type = 'stringItemType' AND abstract = 0 "
        "AND period_type = 'duration' AND name != ? ORDER BY name",
        (RULES["rounding_element"],)).fetchone()[0]
    opening = next(e for e in sorted(skeleton._roll_forwards(db)) if _amount(db, e))
    calc = {}
    for r in db.con.execute("SELECT elr, parent, child, weight FROM calculation "
                            "ORDER BY elr, parent, ord"):
        calc.setdefault((r["elr"], r["parent"]), []).append((r["child"], r["weight"]))
    minus = next(
        {"total": p, "added": [c for c, w in kids if w == 1], "taken": [c for c, w in kids if w == -1]}
        for (_, p), kids in sorted(calc.items())
        if _amount(db, p) and all(_amount(db, c) for c, _ in kids)
        and sum(w == 1 for _, w in kids) >= 2 and any(w == -1 for _, w in kids))
    signs = {}
    for (elr, _), kids in calc.items():
        for c, w in kids:
            signs.setdefault(c, []).append(w == -1 and "cashflow" in elr.lower())
    outflow = next(c for c in sorted(signs) if all(signs[c]) and _amount(db, c, "duration"))
    return {"total": total, "lines": lines, "deep": _plus_only_part(db, deep),
            "top": top, "mid": mid, "part": rolls[mid][0], "other": other, "flow": flow,
            "text": text, "axis": axis, "member": member, "cell": cell, "typed": typed,
            "stranger": stranger, "opening": opening, "minus": minus, "outflow": outflow}


# ------------------------------------------------------------ instances
def _fact(db, element, ctx_id, value) -> Fact:
    unit, decimals = derive_unit(db.element(element)["data_type"])
    return Fact(element, ctx_id, str(value), unit, decimals)


def _contexts(db, fy, tx, cin=CIN):
    """Base contexts of a year + one member context and one typed context at
    its year end / year."""
    rp = services.reporting_period_from_fy(fy)
    ctxs = generate_base_contexts(rp, cin)
    dim = generate_explicit_dim_contexts(
        db, db.element(tx["axis"])["qname"], "I_CY", ("instant", rp.cy_end), cin,
        members=[tx["member"]])[0]
    typed = generate_typed_dim_contexts(
        db, db.element(tx["typed"])["qname"], "D_CY",
        ("duration", rp.cy_start, rp.cy_end), cin, [7])[0]
    return rp, ctxs, dim, typed


def _write(tmp_path, db, contexts, facts, cin=CIN, level=LEVEL, name="last_year.xml") -> str:
    """An instance on disk; declares `level` as its rounding level (D_CY)."""
    facts = list(facts)
    if level:
        facts.append(Fact(RULES["rounding_element"], "D_CY", level))
    with rounding_level(LEVEL):
        xml = InstanceBuilder(db).to_bytes(cin, contexts, standard_units(), facts)
    path = tmp_path / name
    path.write_bytes(xml)
    return str(path)


@pytest.fixture
def last_year(tmp_path, db, tx):
    """Last year's filing: a line and an opening-balance element at both its
    year ends, a member cell and a typed-member figure for its year, and a
    text fact that is never carried."""
    _, ctxs, dim, typed = _contexts(db, LAST_FY, tx)
    with rounding_level(LEVEL):
        facts = [_fact(db, tx["lines"][0], "I_CY", 400000),
                 _fact(db, tx["lines"][0], "I_PY", 300000),     # its earlier year: not ours
                 _fact(db, tx["opening"], "I_CY", 20000),
                 _fact(db, tx["opening"], "I_PY", 10000),       # the opening balance
                 _fact(db, tx["cell"], dim.id, 55000),
                 _fact(db, tx["flow"], typed.id, 66000),
                 _fact(db, tx["flow"], "D_PY", 77000),          # two years back: not ours
                 Fact(tx["text"], typed.id, "a text fact")]
    return _write(tmp_path, db, ctxs + [dim, typed], facts)


def _carry(db, tx, last_xml, facts=(), level=LEVEL, cin=CIN, contexts=None):
    rules = load_rules(DEFAULT_RULES, db)
    rp = services.reporting_period_from_fy(FY)
    contexts = contexts or generate_base_contexts(rp, cin)
    last, why = skeleton.read_last_year(last_xml, cin, rp, rules["rounding_element"])
    assert last is not None, why
    with rounding_level(level):
        return skeleton.prior_year_carry(list(facts), contexts, rp, cin, last, db,
                                         rules, level), contexts


def _cells(facts, contexts) -> set:
    by_id = {c.id: c for c in contexts}
    return {(f.element, by_id[f.context_id].signature(), str(f.value)) for f in facts
            if f.unit_id}


# ------------------------------------------------------ prior-year carry
def test_dimensional_and_typed_facts_are_rebuilt_in_this_filings_contexts(db, tx, last_year):
    rp = services.reporting_period_from_fy(FY)
    ours = generate_base_contexts(rp, CIN) + [Context("LY1", CIN, ("instant", rp.cy_end))]
    with rounding_level(LEVEL):
        mine = [_fact(db, tx["lines"][0], "I_CY", 500000)]
    got, _ = _carry(db, tx, last_year, mine, contexts=ours)
    where = {}
    for f, c in got["add"]:
        where.setdefault((f.element, bool(c.dims)), set()).add(c.id if not c.dims else "new")
    # this filing's own contexts where it has them; of last year's earlier
    # year only the opening balance of the roll-forward it carries
    figures = {k: v for k, v in where.items()
               if is_numeric(db.element(k[0])["data_type"])}
    assert figures == {(tx["lines"][0], False): {"I_PY"},
                       (tx["opening"], False): {"I_PY", "I_PPY"},
                       (tx["cell"], True): {"new"}, (tx["flow"], True): {"new"}}
    # beside them, the words that identify each carried row, in that row's
    # own context (test_a_carried_row_keeps_the_words_that_identify_it)
    assert all(dims for (_el, dims) in set(where) - set(figures))
    assert len(got["add"]) == 5 + got["identifiers"] and got["earlier"] == 1
    new = got["contexts"]                           # new ones, no id clash
    assert len(new) == 2 and not {c.id for c in new} & {c.id for c in ours}
    assert any(isinstance(d, TypedDim) and d.value == "7" for c in new for d in c.dims)
    # unit and decimals per the engine's conventions for this filing's level
    with rounding_level(LEVEL):
        for f, _ in got["add"]:
            assert (f.unit_id, f.decimals) == derive_unit(db.element(f.element)["data_type"])
        xml = InstanceBuilder(db).to_bytes(CIN, ours + new, standard_units(),
                                           mine + [f for f, _ in got["add"]])
    # written and read back, the carried cells are last year's own, fact for fact
    # (_cells keeps only the facts that carry a unit: the figures)
    _, ctxs, _, facts, _ = parse_instance(io.BytesIO(xml))
    _, lctx, _, lfacts, _ = parse_instance(last_year)
    theirs = {c for c in _cells(lfacts, lctx) if c[1][0] in skeleton._periods(rp, skeleton.PRIOR)
              and c[2] != "300000"}
    assert _cells(facts, ctxs) - {(tx["lines"][0], ours[1].signature(), "500000")} == theirs


def test_an_opening_balance_is_carried_only_beside_its_roll_forward(tmp_path, db, tx):
    """Last year's own prior-year column is a third balance sheet: nothing of
    it is carried but an opening balance whose closing balance (or movement)
    this filing reports."""
    _, ctxs, _, _ = _contexts(db, LAST_FY, tx)
    with rounding_level(LEVEL):
        alone = _write(tmp_path, db, ctxs, [_fact(db, tx["opening"], "I_PY", 10000),
                                            _fact(db, tx["other"], "I_PY", 5000),
                                            _fact(db, tx["other"], "I_CY", 6000)])
    got, _ = _carry(db, tx, alone)
    assert [(f.element, c.id) for f, c in got["add"]] == [(tx["other"], "I_PY")]
    assert got["earlier"] == 2
    with rounding_level(LEVEL):                     # we file its closing balance ourselves
        mine = [_fact(db, tx["opening"], "I_PY", 20000)]
    got, _ = _carry(db, tx, alone, mine)
    assert (tx["opening"], "I_PPY") in {(f.element, c.id) for f, c in got["add"]}


def test_ours_wins_and_is_counted(db, tx, last_year):
    with rounding_level(LEVEL):
        mine = [_fact(db, tx["lines"][0], "I_PY", 400000)]      # the same figure
    got, _ = _carry(db, tx, last_year, mine)
    assert (got["ours"], got["ours_differ"], got["restated"]) == (1, 0, 0)
    assert not any(f.element == tx["lines"][0] for f, _ in got["add"])
    # the figures, plus the words that identify each carried row (see
    # test_a_carried_row_keeps_the_words_that_identify_it)
    assert len(got["add"]) == 4 + got["identifiers"]


def test_a_restated_line_takes_its_breakdown_with_it(tmp_path, db, tx):
    """This year's accounts give another prior-year figure for a total: last
    year's split of it by member, and the lines that sum into it (any depth),
    break down a figure this filing no longer reports."""
    _, ctxs, dim, _ = _contexts(db, LAST_FY, tx)
    with rounding_level(LEVEL):
        xml = _write(tmp_path, db, ctxs + [dim], [
            _fact(db, tx["top"], "I_CY", 900000),
            _fact(db, tx["top"], dim.id, 400000),               # by member
            _fact(db, tx["mid"], "I_CY", 500000),               # sums into it
            _fact(db, tx["part"], "I_CY", 500000),              # ... two levels down
            _fact(db, tx["flow"], "D_CY", 7000)])               # another line altogether
        mine = [_fact(db, tx["top"], "I_PY", 800000)]
    got, _ = _carry(db, tx, xml, mine)
    assert (got["ours"], got["ours_differ"], got["restated"]) == (1, 1, 3)
    assert [f.element for f, _ in got["add"]] == [tx["flow"]]
    # said in the decision the CS reads
    rp = services.reporting_period_from_fy(FY)
    with rounding_level(LEVEL):
        out = skeleton.complete(mine, generate_base_contexts(rp, CIN), rp=rp, cin=CIN,
                                db=db, last_year_xml=xml)
    assert "3 figures not carried because this year's accounts restate" in \
        out["decisions"][0]["detail"]


def test_a_carried_fact_another_validator_would_flag_is_dropped(tmp_path, db, tx):
    """Not only the sums: a cash outflow last year's filing carried in the
    sign the taxonomy does not expect would be a new error — left out, named."""
    _, ctxs, _, _ = _contexts(db, LAST_FY, tx)
    with rounding_level(LEVEL):
        xml = _write(tmp_path, db, ctxs, [_fact(db, tx["outflow"], "D_CY", -5000),
                                          _fact(db, tx["flow"], "D_CY", 6000)])
        fine = _write(tmp_path, db, ctxs, [_fact(db, tx["outflow"], "D_CY", 5000)],
                      name="fine.xml")
    got, _ = _carry(db, tx, xml)
    assert [(f.element, why) for f, _, why in got["dropped"]] == [
        (tx["outflow"], "SIGN_CONVENTION")]
    assert [f.element for f, _ in got["add"]] == [tx["flow"]]
    assert [f.element for f, _ in _carry(db, tx, fine)[0]["add"]] == [tx["outflow"]]


def test_a_member_that_is_not_on_its_axis_is_not_rebuilt(tmp_path, db, tx):
    from engine.contexts import ExplicitDim
    rp, ctxs, _, _ = _contexts(db, LAST_FY, tx)
    odd = Context("ODD", CIN, ("instant", rp.cy_end), (ExplicitDim(
        db.element(tx["axis"])["qname"], db.element(tx["stranger"])["qname"]),))
    with rounding_level(LEVEL):
        xml = _write(tmp_path, db, ctxs + [odd], [_fact(db, tx["cell"], "ODD", 55000)])
    got, _ = _carry(db, tx, xml)
    assert got["add"] == [] and got["contexts"] == []


def test_another_rounding_level_carries_only_what_needs_no_rounding(tmp_path, db, tx):
    # last year declared Lakhs, this filing is in Thousands: a figure that is
    # already an exact multiple of a thousand is carried as it stands; one that
    # would have to be rounded to get there is never carried, and is counted
    a, b = tx["lines"][0], tx["lines"][1]
    _, ctxs, _, _ = _contexts(db, LAST_FY, tx)
    with rounding_level(LEVEL):
        xml = _write(tmp_path, db, ctxs, [_fact(db, a, "I_CY", 400000),
                                          _fact(db, b, "I_CY", 400500)],
                     level="Lakhs")
    got, _ = _carry(db, tx, xml)
    assert [(f.element, f.value) for f, _ in got["add"]] == [(a, "400000")]
    assert got["imprecise"] == 1


def test_a_carried_line_that_breaks_a_filed_prior_year_total_is_dropped(tmp_path, db, tx):
    a, b, c = tx["lines"][:3]
    _, ctxs, _, _ = _contexts(db, LAST_FY, tx)
    with rounding_level(LEVEL):
        xml = _write(tmp_path, db, ctxs, [_fact(db, b, "I_CY", 50000),
                                          _fact(db, tx["other"], "I_CY", 9000)])
        mine = [_fact(db, tx["total"], "I_PY", 100000), _fact(db, a, "I_PY", 100000)]
    got, _ = _carry(db, tx, xml, mine)
    # the total we file already equals its filed line: last year's other line
    # would stop it adding up, so it is left out — and said so; ours untouched
    assert [(f.element, t) for f, _, t in got["dropped"]] == [(b, tx["total"])]
    assert [f.element for f, _ in got["add"]] == [tx["other"]]


def test_a_real_gap_drops_the_breakdown_too_a_rounding_drift_only_the_line(tmp_path, db, tx):
    _, ctxs, _, _ = _contexts(db, LAST_FY, tx)
    with rounding_level(LEVEL):
        mine = [_fact(db, tx["top"], "I_PY", 1000000)]
        for line, dropped in ((2000000, {tx["mid"], tx["part"]}),    # does not add up
                              (1001000, {tx["mid"]})):               # one unit of rounding
            xml = _write(tmp_path, db, ctxs, [_fact(db, tx["mid"], "I_CY", line),
                                              _fact(db, tx["part"], "I_CY", line)])
            got, _ = _carry(db, tx, xml, mine)
            assert {f.element for f, _, _ in got["dropped"]} == dropped
            assert {f.element for f, _ in got["add"]} == {tx["mid"], tx["part"]} - dropped


def test_typed_members_are_not_carried_onto_an_axis_this_filing_numbers_itself(db, tx, last_year):
    rp, ctxs, _, typed = _contexts(db, FY, tx)
    mine = [Fact(tx["text"], typed.id, "our own party 7")]
    got, _ = _carry(db, tx, last_year, mine, contexts=ctxs + [typed])
    assert got["typed_skipped"] == 1
    assert not any(isinstance(d, TypedDim) for _, c in got["add"] for d in c.dims)


@pytest.mark.parametrize("cin, fy, said", [
    (OTHER_CIN, LAST_FY, True),          # another company's filing
    (CIN, "2022-23", False),             # two years back (prior_year_findings says so)
])
def test_another_companys_or_wrong_years_filing_carries_nothing(tmp_path, db, tx, cin, fy, said):
    _, ctxs, _, _ = _contexts(db, fy, tx, cin)
    with rounding_level(LEVEL):
        xml = _write(tmp_path, db, ctxs, [_fact(db, tx["lines"][0], "I_CY", 400000),
                                          _fact(db, tx["lines"][1], "I_CY", 0),
                                          _fact(db, tx["lines"][1], "I_PY", 0)], cin=cin)
    rp = services.reporting_period_from_fy(FY)
    last, why = skeleton.read_last_year(xml, CIN, rp, RULES["rounding_element"])
    assert last is None and bool(why) == said
    with rounding_level(LEVEL):
        out = skeleton.complete([], generate_base_contexts(rp, CIN), rp=rp, cin=CIN, db=db,
                                last_year_xml=xml, complete_sections={"BS"})
    assert out["facts"] == out["decisions"] == []
    assert [code for code, _ in out["findings"]] == (["LAST_YEAR_NOT_USED"] if said else [])
    assert skeleton.read_last_year(str(tmp_path / "missing.xml"), CIN, rp, "x") == (None, None)


# ------------------------------------------------------------------ zeros
def _zeros(db, tx, last_xml, facts, complete=(), never=()):
    rules = load_rules(DEFAULT_RULES, db)
    rp = services.reporting_period_from_fy(FY)
    last, _ = skeleton.read_last_year(last_xml, CIN, rp, rules["rounding_element"])
    with rounding_level(LEVEL):
        got = skeleton.zero_cells(list(facts), generate_base_contexts(rp, CIN), rp, db,
                                  rules, last, complete=complete, never=never)
    return {(f.element, c.id): got["why"][id(f)] for f, c in got["add"]}, got


@pytest.fixture
def template(tmp_path, db, tx):
    """Last year's filing: the total's third line and that line's own part
    were 0, its fourth line a figure, its fifth not carried at all; a
    balance-sheet face line and a P&L face flow were 0 in both its years,
    another line 0 in one year only."""
    _, ctxs, _, _ = _contexts(db, LAST_FY, tx)
    with rounding_level(LEVEL):
        return _write(tmp_path, db, ctxs, [
            _fact(db, tx["lines"][2], "I_CY", 0), _fact(db, tx["deep"], "I_CY", 0),
            _fact(db, tx["lines"][3], "I_CY", 8000),
            _fact(db, tx["other"], "I_CY", 0), _fact(db, tx["other"], "I_PY", 0),
            _fact(db, tx["flow"], "D_CY", 0), _fact(db, tx["flow"], "D_PY", 0),
            _fact(db, tx["mid"], "I_CY", 0)])


def test_provable_only_when_the_total_equals_its_filed_lines_exactly(db, tx, template):
    a, b, c, d, e = tx["lines"][:5]
    with rounding_level(LEVEL):
        ties = [_fact(db, tx["total"], "I_CY", 300000), _fact(db, a, "I_CY", 100000),
                _fact(db, b, "I_CY", 200000)]
        short = [_fact(db, tx["total"], "I_CY", 350000)] + ties[1:]
        drift = [_fact(db, tx["total"], "I_CY", 301000)] + ties[1:]
        prior = [_fact(db, f.element, "I_PY", f.value) for f in ties]
    zeros, _ = _zeros(db, tx, template, ties + prior)
    # the third line is 0 by arithmetic and was 0 last year — and so, under
    # the same rule, is the line that sums into it. The fourth was a figure
    # last year, the fifth is not a line last year's filing carried: both
    # left alone. The prior year is the carry's, not ours.
    assert zeros == {(c, "I_CY"): ("provable", tx["total"]),
                     (tx["deep"], "I_CY"): ("provable", c)}
    assert _zeros(db, tx, template, short)[0] == {}
    # one rounding unit apart is not equal: a real line of 1,000 would pass for 0
    assert _zeros(db, tx, template, drift)[0] == {}
    assert _zeros(db, tx, template, ties, never={c})[0] == {}           # NIL_UNKNOWN stays unknown


def test_lines_that_could_cancel_are_never_proven_zero(tmp_path, db, tx):
    _, ctxs, _, _ = _contexts(db, LAST_FY, tx)
    m = tx["minus"]
    with rounding_level(LEVEL):
        # a total that subtracts a line: an added and a taken line can cancel
        taken = _write(tmp_path, db, ctxs, [_fact(db, x, "I_CY", 0)
                                            for x in m["added"][1:] + m["taken"]])
        mine = [_fact(db, m["total"], "I_CY", 100000),
                _fact(db, m["added"][0], "I_CY", 100000)]
        assert _zeros(db, tx, taken, mine)[0] == {}
        # two added lines that were +5,000 and -5,000 last year: not 0, not offered
        a, b, c, d = tx["lines"][:4]
        pair = _write(tmp_path, db, ctxs, [_fact(db, c, "I_CY", 5000),
                                           _fact(db, d, "I_CY", -5000)], name="pair.xml")
        ties = [_fact(db, tx["total"], "I_CY", 300000), _fact(db, a, "I_CY", 100000),
                _fact(db, b, "I_CY", 200000)]
        assert _zeros(db, tx, pair, ties)[0] == {}


def test_standing_needs_zero_in_both_years_and_a_complete_statement(db, tx, template):
    with rounding_level(LEVEL):
        mine = [_fact(db, tx["lines"][0], "I_CY", 100000)]
    standing = {(tx["other"], "I_CY"): ("standing", "BS")}
    assert _zeros(db, tx, template, mine, complete={"BS", "PL"})[0] == standing
    # 0 in one year only (mid), or a flow even on a complete statement: never
    assert _zeros(db, tx, template, mine, complete={"PL"})[0] == {}
    assert _zeros(db, tx, template, mine)[0] == {}                      # nothing filed in full
    assert _zeros(db, tx, template, mine, complete={"BS"}, never={tx["other"]})[0] == {}


def test_a_zero_that_would_break_a_filed_total_is_dropped(tmp_path, db, tx):
    """Standing says the total was 0 for two years; this year a line of it
    carries a figure — the 0 would not add up, so it is not offered."""
    _, ctxs, _, _ = _contexts(db, LAST_FY, tx)
    with rounding_level(LEVEL):
        xml = _write(tmp_path, db, ctxs, [_fact(db, tx["total"], "I_CY", 0),
                                          _fact(db, tx["total"], "I_PY", 0)])
        mine = [_fact(db, tx["lines"][0], "I_CY", 100000)]
    zeros, got = _zeros(db, tx, xml, mine, complete={"BS"})
    assert zeros == {} and [f.element for f, _, _ in got["dropped"]] == [tx["total"]]


# -------------------------------------------------------------- decisions
def _complete(db, tx, xml, answers=None, facts=None):
    rp = services.reporting_period_from_fy(FY)
    with rounding_level(LEVEL):
        mine = facts if facts is not None else [
            _fact(db, tx["total"], "I_CY", 300000), _fact(db, tx["lines"][0], "I_CY", 100000),
            _fact(db, tx["lines"][1], "I_CY", 200000)]
        return skeleton.complete(mine, generate_base_contexts(rp, CIN), rp=rp, cin=CIN,
                                 db=db, last_year_xml=xml, answers=answers,
                                 complete_sections={"BS"})


def test_nothing_is_added_until_accepted_then_exactly_the_list(db, tx, template):
    out = _complete(db, tx, template)
    assert out["facts"] == [] and out["contexts"] == [] and out["findings"] == []
    carry, zeros = out["decisions"]
    assert (carry["kind"], zeros["kind"]) == (skeleton.CARRY, skeleton.ZEROS)
    assert all(d["optional"] and not d["declined"] and d["count"] == len(d["rows"])
               for d in out["decisions"])
    assert {"label", "period", "value", "why"} <= set(carry["rows"][0])

    yes = {skeleton.CARRY: {"key": carry["key"], "answer": "yes"}}
    out = _complete(db, tx, template, yes)
    assert len(out["facts"]) == carry["count"]
    assert sorted((f.element, str(f.value)) for f in out["facts"]) == \
        sorted((i["element"], i["value"].replace(",", "")) for i in carry["rows"])
    assert [code for code, _ in out["findings"]] == ["PY_CARRIED"]
    assert [d["kind"] for d in out["decisions"]] == [skeleton.ZEROS]

    # both accepted: both sets filed, each announced by a warning, nothing left to ask
    yes[skeleton.ZEROS] = {"key": out["decisions"][0]["key"], "answer": "yes"}
    both = _complete(db, tx, template, yes)
    assert len(both["facts"]) == carry["count"] + out["decisions"][0]["count"]
    assert [code for code, _ in both["findings"]] == ["PY_CARRIED", "ZEROS_FILED"]
    assert both["decisions"] == []


def test_a_no_is_remembered_and_a_changed_list_asks_again(tmp_path, db, tx, template):
    carry = _complete(db, tx, template)["decisions"][0]
    no = {skeleton.CARRY: {"key": carry["key"], "answer": "no"}}
    out = _complete(db, tx, template, no)
    assert out["facts"] == [] and out["decisions"][0]["declined"]

    # last year's filing is replaced by one with another figure: the yes given
    # for the old list adds nothing, and the question is put again
    _, ctxs, _, _ = _contexts(db, LAST_FY, tx)
    with rounding_level(LEVEL):
        other = _write(tmp_path, db, ctxs, [_fact(db, tx["lines"][2], "I_CY", 9000)],
                       name="other.xml")
    yes = {skeleton.CARRY: {"key": carry["key"], "answer": "yes"}}
    out = _complete(db, tx, other, yes)
    again = out["decisions"][0]
    assert out["facts"] == [] and again["kind"] == skeleton.CARRY
    assert again["key"] != carry["key"] and not again["declined"]
    assert "changed since you last answered" in again["detail"]


# ------------------------------------------- end to end, synthetic workbook
def _label(db, element) -> str:
    return next(l["label"] for l in db.labels(element)
                if l["role"] == "label" and l["lang"] == "en")


LEFT_OUT = "A balance the filing leaves out"


def _workbook(db, tx, left_out=False) -> io.BytesIO:
    """A balance sheet of two lines and their total (which adds up) and a
    one-line P&L, both years; optionally one more balance-sheet line."""
    import openpyxl
    a, b = tx["lines"][:2]
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    head = ("Particulars", "31 March 2025", "31 March 2024")
    bs = ((_label(db, a), 100000, 90000), (_label(db, b), 200000, 180000),
          (_label(db, tx["total"]), 300000, 270000))
    for title, rows in (("Balance Sheet", bs + (((LEFT_OUT, 5000, 4000),) if left_out else ())),
                        ("Profit and Loss", ((_label(db, tx["flow"]), 40000, 30000),))):
        ws = wb.create_sheet(title)
        for r, row in enumerate((head,) + rows, 1):
            for c, v in enumerate(row, 1):
                ws.cell(r, c, v)
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


def _last_year_for_workbook(tmp_path, db, tx, cell=55000, standing=False) -> str:
    """Agrees with the workbook's prior year for its lines; adds what the
    workbook has no column for: an opening balance, a member cell, a zero
    line (and its own earlier year, which is not ours to carry). standing:
    also a balance-sheet face line at 0 in both its years."""
    a, b, c = tx["lines"][:3]
    _, ctxs, dim, _ = _contexts(db, LAST_FY, tx)
    with rounding_level(LEVEL):
        return _write(tmp_path, db, ctxs + [dim], [
            _fact(db, a, "I_CY", 90000), _fact(db, a, "I_PY", 70000),
            _fact(db, b, "I_CY", 180000), _fact(db, tx["total"], "I_CY", 270000),
            _fact(db, c, "I_CY", 0), _fact(db, c, "I_PY", 0),
            _fact(db, tx["opening"], "I_CY", 20000), _fact(db, tx["opening"], "I_PY", 10000),
            _fact(db, tx["cell"], dim.id, cell)] + ([
                _fact(db, tx["other"], "I_CY", 0), _fact(db, tx["other"], "I_PY", 0)]
                if standing else []))


def _confirm_all(xlsx, db, mem, tx):
    by_label = {_label(db, e): e for e in tx["lines"][:2] + [tx["total"], tx["flow"]]}
    items = services.statement_items(xlsx, db)
    for li, lab in zip(items, services.review_labels(items)):
        if li.label in by_label:
            services.confirm_mapping(mem, lab, by_label[li.label], confirmed_by="Test CS",
                                     source="manual", section=li.section)


def test_generate_offers_then_files_what_the_cs_accepts(tmp_path, db, tx):
    xlsx = tmp_path / "fs.xlsx"
    xlsx.write_bytes(_workbook(db, tx).getvalue())
    last = _last_year_for_workbook(tmp_path, db, tx)
    mem = ClientMemory(CIN, clients_root=str(tmp_path / "clients"), db=db)
    _confirm_all(str(xlsx), db, mem, tx)
    gen = lambda **kw: services.generate_from_confirmed(str(xlsx), FY, CIN, mem, db, **kw)

    plain = gen()                                   # no last-year filing: nothing offered
    assert not [d for d in plain["decisions"] if d.get("optional")]
    out = gen(last_year_xml=last)
    offered = {d["kind"]: d for d in out["decisions"] if d.get("optional")}
    assert set(offered) == {skeleton.CARRY, skeleton.ZEROS}
    assert out["xml"] == plain["xml"]               # undecided: generation unchanged
    errors = len(out["report"].errors)
    # the zero line, the member cell, an opening balance and its closing balance
    assert offered[skeleton.CARRY]["count"] == 4
    assert [i["element"] for i in offered[skeleton.ZEROS]["rows"]] == [tx["lines"][2]]

    services.answer_skeleton(mem, FY, skeleton.CARRY, offered[skeleton.CARRY]["key"], "yes",
                             confirmed_by="Test CS", count=4)
    out = gen(last_year_xml=last)
    assert out["fact_count"] == plain["fact_count"] + 4
    warned = [f for f in out["report"].findings if f.code == "PY_CARRIED"]
    assert len(warned) == 1 and warned[0].severity == Severity.WARNING
    assert len(out["report"].errors) == errors      # never an error, validator no worse
    _, ctxs, _, facts, _ = parse_instance(io.BytesIO(out["xml"]))
    by_id = {c.id: c for c in ctxs}
    rp = services.reporting_period_from_fy(FY)
    cells = {(f.element, by_id[f.context_id].period[-1], bool(by_id[f.context_id].dims)):
             f.value for f in facts}
    assert cells[(tx["opening"], rp.ppy_end, False)] == "10000"
    assert (tx["lines"][0], rp.ppy_end, False) not in cells          # no third balance sheet
    assert cells[(tx["cell"], rp.py_end, True)] == "55000"
    assert cells[(tx["lines"][0], rp.py_end, False)] == "90000"      # ours, from the workbook

    zeros = next(d for d in out["decisions"] if d["kind"] == skeleton.ZEROS)
    services.answer_skeleton(mem, FY, skeleton.ZEROS, zeros["key"], "yes", confirmed_by="Test CS")
    out = gen(last_year_xml=last)
    # the zero cell is already filed: its prior year was carried above and MCA's
    # year pairing makes this year nil too, so saying yes adds nothing twice
    assert out["fact_count"] == plain["fact_count"] + 4
    _, ctxs2, _, facts2, _ = parse_instance(io.BytesIO(out["xml"]))
    ends = {c.id: c.period[-1] for c in ctxs2 if not c.dims}
    assert {ends[f.context_id] for f in facts2
            if f.element == tx["lines"][2] and f.context_id in ends} == {rp.cy_end, rp.py_end}
    assert not [d for d in out["decisions"] if d.get("optional")]
    assert {f.code for f in out["report"].findings} >= {"PY_CARRIED", "ZEROS_FILED"}
    with pytest.raises(ValueError):                 # not a decision, or nobody's
        services.answer_skeleton(mem, FY, "other", "k", "yes", confirmed_by="Test CS")
    with pytest.raises(ValueError):
        services.answer_skeleton(mem, FY, skeleton.CARRY, "k", "yes", confirmed_by="")

    # the list changes after the yes (here: last year's file is replaced): the
    # accepted figures are no longer filed — said as a warning, and asked
    # again as a question that blocks until it is answered
    other = _last_year_for_workbook(tmp_path, db, tx, cell=56000)
    out = gen(last_year_xml=other)
    # the zero still stands, and MCA's year pairing files its other year too
    assert out["fact_count"] == plain["fact_count"] + 2
    warned = [f for f in out["report"].findings if f.code == "PY_CARRY_CHANGED"]
    assert len(warned) == 1 and warned[0].severity == Severity.WARNING
    assert "yes to 4 prior-year figures" in warned[0].message
    again = next(d for d in out["decisions"] if d["kind"] == skeleton.CARRY)
    assert again["changed"] and again["key"] != offered[skeleton.CARRY]["key"]
    asked = [q for q in questions.decision_questions(out) if q.get("optional")]
    assert [q["blocking"] for q in asked] == [True]
    assert questions.summary(asked)["blocking"] == 1
    services.answer_skeleton(mem, FY, skeleton.CARRY, again["key"], "no", confirmed_by="Test CS")
    out = gen(last_year_xml=other)                                   # answered: quiet again
    assert not [f for f in out["report"].findings if f.code == "PY_CARRY_CHANGED"]
    assert not [q for q in questions.decision_questions(out) if q.get("optional")]


def test_a_line_left_out_with_a_figure_means_the_statement_is_not_complete(tmp_path, db, tx):
    """Standing zeros lean on "a non-zero amount would have had a line". A
    line marked Not filed that carries a figure is such an amount, unmapped:
    its statement vouches for nothing."""
    last = _last_year_for_workbook(tmp_path, db, tx, standing=True)

    def zeros(left_out):
        root = tmp_path / ("with" if left_out else "without")
        root.mkdir()
        xlsx = root / "fs.xlsx"
        xlsx.write_bytes(_workbook(db, tx, left_out=left_out).getvalue())
        mem = ClientMemory(CIN, clients_root=str(root / "clients"), db=db)
        _confirm_all(str(xlsx), db, mem, tx)
        items = services.statement_items(str(xlsx), db)
        for li, lab in zip(items, services.review_labels(items)):
            if li.label == LEFT_OUT:
                mem.exclude(lab, confirmed_by="Test CS", reason="test", section=li.section)
        out = services.generate_from_confirmed(str(xlsx), FY, CIN, mem, db, last_year_xml=last)
        assert not [f for f in out["report"].findings if f.code == "UNCONFIRMED_LINES"
                    and "Balance Sheet" in f.message]
        d = next(d for d in out["decisions"] if d["kind"] == skeleton.ZEROS)
        return {r["element"]: r["why"] for r in d["rows"]}

    full = zeros(left_out=False)
    assert set(full) == {tx["lines"][2], tx["other"]}
    assert "every Balance Sheet line with a figure is filed" in full[tx["other"]]
    assert set(zeros(left_out=True)) == {tx["lines"][2]}             # arithmetic still holds


def test_a_failure_in_the_skeleton_never_stops_a_filing(tmp_path, db, tx, monkeypatch, caplog):
    xlsx = tmp_path / "fs.xlsx"
    xlsx.write_bytes(_workbook(db, tx).getvalue())
    last = _last_year_for_workbook(tmp_path, db, tx)
    mem = ClientMemory(CIN, clients_root=str(tmp_path / "clients"), db=db)
    _confirm_all(str(xlsx), db, mem, tx)
    plain = services.generate_from_confirmed(str(xlsx), FY, CIN, mem, db)

    def boom(*a, **k):
        raise RuntimeError("unexpected")
    monkeypatch.setattr(skeleton, "complete", boom)
    out = services.generate_from_confirmed(str(xlsx), FY, CIN, mem, db, last_year_xml=last)
    assert out["xml"] == plain["xml"] and out["decisions"] == plain["decisions"]
    said = [f for f in out["report"].findings if f.code == "LAST_YEAR_NOT_USED"]
    assert len(said) == 1 and said[0].severity == Severity.WARNING
    assert "RuntimeError" in said[0].message
    assert "RuntimeError: unexpected" in caplog.text                 # the trace is in the log


def test_the_generate_screen_and_questions_page_take_the_decisions(tmp_path, db, tx):
    app = create_app({"APP_DB": str(tmp_path / "app.db"),
                      "CLIENTS_ROOT": str(tmp_path / "clients"), "TESTING": True})
    c = app.test_client()
    c.post("/start", data={"cs_name": "Test CS", "cin": CIN, "name": "Example Private Limited",
                           "fy": FY, "taxonomy": "C&I"})
    with open(_last_year_for_workbook(tmp_path, db, tx), "rb") as fh:
        c.post("/upload", content_type="multipart/form-data",
               data={"financials": (_workbook(db, tx), "fs.xlsx"),
                     "last_year_xml": (io.BytesIO(fh.read()), "ly.xml")})
    c.post("/process")
    up = os.path.join(app.config["CLIENTS_ROOT"], CIN, "filings", FY, "uploads")
    xlsx = os.path.join(up, next(f for f in os.listdir(up) if f.endswith(".xlsx")))
    mem = ClientMemory(CIN, clients_root=app.config["CLIENTS_ROOT"], db=app.taxonomy)
    _confirm_all(xlsx, app.taxonomy, mem, tx)

    html = c.post("/generate").get_data(as_text=True)
    assert "Carry 4 prior-year figures" in html and "File 1 zero" in html
    assert "See all 4" in html and "No — leave them out" in html
    profile = lambda: services.load_profile(mem).get(skeleton.STORE, {}).get(FY, {})
    assert profile() == {}

    # the Questions page puts the same two; "no" there is remembered and audited
    checks = c.get("/questions/checks").get_data(as_text=True)
    assert "Carry 4 prior-year figures" in checks and "File 1 zero" in checks
    assert checks.count('name="answer" value="no"') == 2 and "See all 4" in checks
    last = os.path.join(up, next(f for f in os.listdir(up) if f.startswith("last_year_xml")))
    out = services.generate_from_confirmed(xlsx, FY, CIN, mem, app.taxonomy, last_year_xml=last)
    key = {d["kind"]: d["key"] for d in out["decisions"] if d.get("optional")}
    r = c.post("/questions/decision", data={"kind": skeleton.ZEROS, "key": key[skeleton.ZEROS],
                                            "answer": "no"})
    assert r.status_code == 200 and "Left out" in r.get_data(as_text=True)
    assert profile()[skeleton.ZEROS]["answer"] == "no"
    assert "File 1 zero" not in c.get("/questions/checks").get_data(as_text=True)

    # yes on Generate: recorded for exactly that list, under the CS's name, and filed
    html = c.post("/decide", data={"kind": skeleton.CARRY, "key": key[skeleton.CARRY],
                                   "answer": "yes", "count": "4"}).get_data(as_text=True)
    said = profile()[skeleton.CARRY]
    assert (said["answer"], said["key"], said["confirmed_by"], said["count"]) == (
        "yes", key[skeleton.CARRY], "Test CS", 4)
    assert "PY_CARRIED" in html and "Carry 4 prior-year figures" not in html
    assert "You said no" in html                    # the declined one can still be taken
    con = appdb.connect(app.config["APP_DB"])
    actions = [a["action"] for a in appdb.audit_for(con, CIN, FY)]
    con.close()
    assert {"skeleton_carry", "skeleton_zeros"} <= set(actions)
    for bad in ({"key": "", "answer": "yes"}, {"key": key[skeleton.CARRY]}):   # no list, no answer
        assert c.post("/decide", data={"kind": skeleton.CARRY, **bad}).status_code == 400

    # last year's file is replaced after the yes: Generate says the accepted
    # figures are no longer filed, and the Questions page counts it as blocking
    with open(_last_year_for_workbook(tmp_path, db, tx, cell=56000), "rb") as src, \
            open(last, "wb") as dst:
        dst.write(src.read())
    html = c.post("/generate").get_data(as_text=True)
    assert "PY_CARRY_CHANGED" in html and "Changed since your yes" in html
    assert "yes to 4 prior-year figures" in html
    assert "Carry 4 prior-year figures" in c.get("/questions/checks").get_data(as_text=True)


def test_an_element_mca_allows_only_this_year_is_not_carried(tmp_path, db, tx):
    """Audit (Syeds 2024-25, V5.1): the number of employees, the number of
    board meetings and the percentage change in shares held were carried into
    the prior year from last year's filing, and MCA answered "not applicable
    for previous year" to each."""
    from app import skeleton as S
    only = sorted(S._this_year_only())
    assert only, "data/mca_v51_rules.json must list the current-year-only elements"
    element = next((e for e in only
                    if db.element(e) and db.element(e)["period_type"] == "duration"), None)
    assert element, only
    _, ctxs, _, _ = _contexts(db, LAST_FY, tx)
    with rounding_level(LEVEL):
        xml = _write(tmp_path, db, ctxs, [_fact(db, element, "D_CY", 6),
                                          _fact(db, tx["lines"][0], "I_CY", 70000)])
    got, _ = _carry(db, tx, xml)
    assert element not in [f.element for f, _ in got["add"]]
    assert got["this_year_only"] == 1
    assert tx["lines"][0] in [f.element for f, _ in got["add"]]      # the rest still carries


def test_a_carried_row_keeps_the_words_that_identify_it(tmp_path, db, tx):
    """Audit (Syeds 2024-25, V5.1 errors 98-100): only figures were carried,
    so last year's shareholder rows arrived with a percentage and a number of
    shares but no name, type of share or country — and MCA rejects a row
    whose mandatory details are missing. A carried row now brings last year's
    own words for that row too (never a figure, never a date, never over
    anything this filing already says)."""
    rp, ctxs, dim, _typed = _contexts(db, LAST_FY, tx)
    # a text element of the same note, from taxonomy.db (never a name in code)
    text_el = next(
        r["child"] for r in db.con.execute(
            "SELECT DISTINCT p.child FROM presentation p JOIN elements e ON e.name=p.child "
            "WHERE e.abstract=0 AND e.data_type='stringItemType' AND e.period_type='instant'"
            " LIMIT 1"))
    with rounding_level(LEVEL):
        xml = _write(tmp_path, db, ctxs + [dim],
                     [_fact(db, tx["cell"], dim.id, 55000),
                      Fact(element=text_el, context_id=dim.id, value="SYED HIDAYATH ULLA")])
    got, _ = _carry(db, tx, xml)
    carried = {(f.element, f.value) for f, _ in got["add"]}
    assert (tx["cell"], "55000") in carried          # the figure, as before
    assert (text_el, "SYED HIDAYATH ULLA") in carried
    assert got["identifiers"] == 1
    # the words land in the row's own context, not a plain one
    ctx = next(c for f, c in got["add"] if f.element == text_el)
    assert ctx.dims and ctx.signature()[1]
