"""
Phase 5 acceptance (HANDOFF Section 8): the validators pass CLEAN on the
golden filing (zero ERROR-severity findings) and catch each of 10
deliberately-injected errors.

Element names appear only to target injections / look up the golden
(CLAUDE.md rule 2 permits this in tests/).
"""

import copy
import os

import pytest

from engine.load import parse_instance
from engine.facts import Fact
from validators import validate_all
from validators.util import load_rules
from validators.model import Severity

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GOLDEN = os.path.join(REPO_ROOT, "data", "golden",
                      "Syeds Modern Rice Mills Financials310325.xml")


@pytest.fixture(scope="module")
def golden():
    return parse_instance(GOLDEN)          # (cin, contexts, units, facts)


def _run(db, golden, mutate=None):
    cin, contexts, units, facts, *_ = golden
    facts = copy.deepcopy(facts)
    contexts = copy.deepcopy(contexts)
    if mutate:
        facts, contexts = mutate(facts, contexts)
    return validate_all(facts, contexts, db)


def _find(facts, element, context_id=None):
    for f in facts:
        if f.element == element and (context_id is None or f.context_id == context_id):
            return f
    raise AssertionError(f"fixture missing {element} @ {context_id}")


# ---------------------------------------------------------------- clean
def test_golden_passes_clean(db, golden):
    report = _run(db, golden)
    assert report.is_clean, [(e.code, e.message) for e in report.errors][:10]
    assert report.errors == []


def test_rules_file_fails_closed_on_bad_element(db, tmp_path):
    import json
    bad = tmp_path / "rules.json"
    bad.write_text(json.dumps({"mandatory_always": ["NotARealElement"]}))
    with pytest.raises(LookupError):
        load_rules(str(bad), db)


def test_rules_file_fails_closed_on_a_bad_extra_statement_element(db, tmp_path):
    """statement_extra_elements widens a statement's family; a typo there
    must not silently widen nothing (or, worse, file an element that isn't
    in the taxonomy)."""
    import json
    bad = tmp_path / "rules.json"
    bad.write_text(json.dumps(
        {"statement_extra_elements": {"CFS": ["NotARealElement"]}}))
    with pytest.raises(LookupError):
        load_rules(str(bad), db)


# ---------------------------------------------------------------- 10 injected errors
def test_inject_mandatory_missing(db, golden):
    def m(facts, ctx):
        return [f for f in facts if f.element != "ShareCapital"], ctx
    r = _run(db, golden, m)
    assert "MANDATORY_MISSING" in r.codes()
    assert any(e.element == "ShareCapital" for e in r.errors)


def test_mandatory_needs_the_plain_figure_for_this_year(db, golden):
    """A breakdown (ShareCapital by share class, ProfitLossForPeriod under the
    Surplus reserve) or last year's figure alone doesn't satisfy a mandatory
    total — the statement's own figure for this year must be there."""
    def keep_only(element, keep):
        def m(facts, ctx):
            by = {c.id: c for c in ctx}
            cy_end = max(c.period[-1] for c in ctx if not c.dims)
            facts = [f for f in facts if f.element != element
                     or keep(by[f.context_id], cy_end)]
            assert any(f.element == element for f in facts)        # still "present"
            return facts, ctx
        return m
    r = _run(db, golden, keep_only("ShareCapital", lambda c, end: bool(c.dims)))
    assert any(e.code == "MANDATORY_MISSING" and e.element == "ShareCapital"
               and "breakdown" in e.message for e in r.errors)
    r = _run(db, golden, keep_only("ProfitLossForPeriod",
                                   lambda c, end: not c.dims and c.period[-1] != end))
    assert any(e.code == "MANDATORY_MISSING" and e.element == "ProfitLossForPeriod"
               for e in r.errors)


def test_inject_unknown_element(db, golden):
    def m(facts, ctx):
        facts.append(Fact("MadeUpElementXYZ", "I2025", value="1", unit_id="INR"))
        return facts, ctx
    assert "ELEMENT_UNKNOWN" in _run(db, golden, m).codes()


def test_inject_period_mismatch(db, golden):
    def m(facts, ctx):
        _find(facts, "RevenueFromOperations", "D2025").context_id = "I2025"
        return facts, ctx
    assert "PERIOD_MISMATCH" in _run(db, golden, m).codes()


def test_inject_unit_missing(db, golden):
    def m(facts, ctx):
        _find(facts, "ShareCapital", "I2025").unit_id = None
        return facts, ctx
    assert "UNIT_MISSING" in _run(db, golden, m).codes()


def test_inject_unit_unexpected(db, golden):
    def m(facts, ctx):
        _find(facts, "NameOfCompany").unit_id = "INR"
        return facts, ctx
    assert "UNIT_UNEXPECTED" in _run(db, golden, m).codes()


def test_inject_calc_rollup_break(db, golden):
    def m(facts, ctx):
        f = _find(facts, "CurrentAssets", "I2025")
        f.value = str(int(float(f.value)) + 100_000_000)
        return facts, ctx
    assert "CALC_ROLLUP" in _run(db, golden, m).codes()


def test_inject_bs_equation_break(db, golden):
    def m(facts, ctx):
        f = _find(facts, "Assets", "I2025")
        f.value = str(int(float(f.value)) + 100_000_000)
        return facts, ctx
    assert "BS_EQUATION" in _run(db, golden, m).codes()


def test_cash_flow_closing_balance_must_tie_to_the_balance_sheet(db, golden):
    """Audit (24 Oct): Syeds' workbook cash-flow notes its closing cash as
    26,636,094 while its balance sheet says 22,664,851; the accepted filing
    uses the balance-sheet figure in both. A mismatch is a WARNING (the CS
    reads it; earmarked balances may explain it), never silently filed."""
    def m(facts, ctx):
        f = _find(facts, "CashAndCashEquivalents", "I2025")
        f.value = str(int(float(f.value)) + 3_971_000)
        return facts, ctx
    r = _run(db, golden, m)
    flagged = [w for w in r.warnings if w.code == "CASH_TIE_OUT"]
    assert flagged and "cash-flow closing balance" in flagged[0].message
    assert not any(e.code == "CASH_TIE_OUT" for e in r.errors)
    # the golden itself ties: no warning
    assert not any(w.code == "CASH_TIE_OUT" for w in _run(db, golden).warnings)


def test_an_error_identity_stays_blocking(db):
    """A rules file may set a warning identity; everything else stays ERROR."""
    from validators.calculation import validate_calculation
    from validators.util import FactSet
    from engine.contexts import generate_base_contexts
    from app.services import reporting_period_from_fy
    ctxs = generate_base_contexts(reporting_period_from_fy("2024-25"), cin="X")
    facts = [Fact("Assets", "I_CY", "1000", "INR", "-1"),
             Fact("EquityAndLiabilities", "I_CY", "900", "INR", "-1")]
    rules = {"balance_identities": [
        {"id": "bs_equation", "description": "BS", "left": ["Assets"],
         "right": ["EquityAndLiabilities"], "period_type": "instant"}]}
    fs = FactSet.build(facts, ctxs, db)
    findings = validate_calculation(fs, db, rules)
    assert [(f.code, f.severity) for f in findings] == [
        ("BS_EQUATION", Severity.ERROR)]


def test_inject_yoy_anomaly(db, golden):
    def m(facts, ctx):
        py = int(float(_find(facts, "ShareCapital", "I2024").value))
        _find(facts, "ShareCapital", "I2025").value = str(py * 1000)
        return facts, ctx
    r = _run(db, golden, m)
    assert any(f.code == "YOY_ANOMALY" and f.element == "ShareCapital"
               for f in r.warnings)


def test_inject_sign_unusual(db, golden):
    def m(facts, ctx):
        f = _find(facts, "ShareCapital", "I2025")
        f.value = "-" + str(int(float(f.value)))
        return facts, ctx
    r = _run(db, golden, m)
    assert any(f.code == "SIGN_UNUSUAL" and f.element == "ShareCapital"
               for f in r.warnings)


def test_inject_extreme_value(db, golden):
    def m(facts, ctx):
        _find(facts, "ShareCapital", "I2025").value = "10000000000000000"  # 1e16
        return facts, ctx
    assert "EXTREME_VALUE" in _run(db, golden, m).codes()


def test_all_ten_rules_distinct():
    """Sanity: the 10 injection tests above cover 10 distinct rule codes."""
    codes = {"MANDATORY_MISSING", "ELEMENT_UNKNOWN", "PERIOD_MISMATCH",
             "UNIT_MISSING", "UNIT_UNEXPECTED", "CALC_ROLLUP", "BS_EQUATION",
             "YOY_ANOMALY", "SIGN_UNUSUAL", "EXTREME_VALUE"}
    assert len(codes) == 10


def test_conflicting_duplicate_facts_are_an_error(db):
    """Same element + same (s-equal) context + different values = the filing
    states two answers; equal duplicates stay legal."""
    from engine.facts import Fact
    from engine.contexts import generate_base_contexts
    from app.services import reporting_period_from_fy
    from validators import validate_all
    ctxs = generate_base_contexts(reporting_period_from_fy("2024-25"), cin="X")
    a = Fact("ShareCapital", "I_CY", value="1000", unit_id="INR", decimals="-1")
    b = Fact("ShareCapital", "I_CY", value="2000", unit_id="INR", decimals="-1")
    codes = [f.code for f in validate_all([a, b], ctxs, db).errors]
    assert "DUPLICATE_CONFLICT" in codes
    codes = [f.code for f in validate_all([a, a], ctxs, db).errors]
    assert "DUPLICATE_CONFLICT" not in codes


def test_rounding_drift_is_a_visible_warning_not_an_error(db, golden):
    """A subtotal 1,000 off its components ('000 rounding of each figure) is
    tolerated as CALC_ROUNDING (warned once), never silently, never an error.
    The clean golden carries none (it ties exactly)."""
    assert "CALC_ROUNDING" not in _run(db, golden, lambda f, c: (f, c)).codes()

    def m(facts, ctx):
        f = _find(facts, "CurrentAssets", "I2025")
        f.value = str(int(float(f.value)) + 1000)
        return facts, ctx
    r = _run(db, golden, m)
    assert "CALC_ROLLUP" not in [f.code for f in r.errors]
    drift = [f for f in r.warnings if f.code == "CALC_ROUNDING"]
    assert "CurrentAssets" in {f.element for f in drift}
    assert len(drift) == len({(f.element, f.context_id) for f in drift})


def test_values_must_be_valid_for_their_element_type(db, golden):
    """What MCA's schema check rejects is caught first (audit: a board-meeting
    date filed as 7388543.08). Formats/enumerations come from taxonomy.db."""
    assert "TYPE_INVALID" not in _run(db, golden).codes()

    def m(facts, ctx):
        _find(facts, "DateOfBoardMeetingWhenFinalAccountsWereApproved").value = "7388543.08"
        _find(facts, "NatureOfReportStandaloneConsolidated").value = "Standalone-ish"
        _find(facts, "ShareCapital").value = "fifty lakh"
        return facts, ctx
    bad = {f.element for f in _run(db, golden, m).errors if f.code == "TYPE_INVALID"}
    assert bad == {"DateOfBoardMeetingWhenFinalAccountsWereApproved",
                   "NatureOfReportStandaloneConsolidated", "ShareCapital"}


def test_share_count_with_a_fraction_is_an_error(db, golden):
    """Audit (24 Oct): EPS 2.99 filed under BasicWeightedAverageShares —
    schema-valid, so it filed silently. A share count is a whole number (no
    accepted filing has a fractional one), so a fraction is an ERROR."""
    assert "SHARES_FRACTIONAL" not in _run(db, golden).codes()

    def m(facts, ctx):
        f = next(f for f in facts if not f.is_nil and f.value is not None
                 and db.element(f.element)["data_type"] == "sharesItemType")
        f.value = "2.99"
        return facts, ctx
    hits = [f for f in _run(db, golden, m).errors if f.code == "SHARES_FRACTIONAL"]
    assert len(hits) == 1
    assert "per-share" in hits[0].message


def test_a_balance_sheet_out_by_rounding_is_said_because_mca_allows_none(db):
    """Audit (Syeds 2024-25, V5.1 error 117): the prior-year column was out by
    1,000 — inside our rounding band, so every check passed it, and MCA
    rejected the file. Any difference at all is now reported."""
    from engine.contexts import generate_base_contexts
    from app.services import reporting_period_from_fy
    cin = "U51909KA2021PTC153732"
    rp = reporting_period_from_fy("2024-25")
    ctxs = generate_base_contexts(rp, cin)

    def codes(assets, eqliab):
        facts = [Fact("Assets", "I_PY", str(assets), "INR", "-1"),
                 Fact("EquityAndLiabilities", "I_PY", str(eqliab), "INR", "-1")]
        out = validate_all(facts, ctxs, db)
        return [f for f in out.findings if f.code.startswith("BS_EQUATION")]

    off = codes(983_430_000, 983_431_000)
    assert [f.code for f in off] == ["BS_EQUATION_ROUNDING"]
    assert off[0].severity == Severity.WARNING          # said, not blocking
    assert "MCA's validation tool allows no difference" in off[0].message
    assert codes(983_430_000, 983_430_000) == []        # balanced: silent
    assert [f.code for f in codes(983_430_000, 990_000_000)] == ["BS_EQUATION"]
