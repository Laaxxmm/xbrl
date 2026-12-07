"""Whole-instance completion: duplicate facts and exact calculation ties."""

from decimal import Decimal

from engine.complete import dedupe_facts, tie_calculations
from engine.facts import Fact


def _f(element, value, ctx="I_CY", unit="INR"):
    return Fact(element=element, context_id=ctx, value=str(value), unit_id=unit,
                decimals="-1")


def test_equal_duplicates_are_filed_once_but_conflicts_are_left_to_validate():
    facts = [
        _f("CashAndCashEquivalents", 1000),
        _f("CashAndCashEquivalents", 1000),
        _f("CashAndCashEquivalents", 1000, ctx="I_PY"),
        _f("CashAndCashEquivalents", 2000, ctx="I_PY"),
    ]
    out = dedupe_facts(facts)
    keys = [(f.element, f.context_id, f.value) for f in out]
    assert keys == [("CashAndCashEquivalents", "I_CY", "1000"),
                    ("CashAndCashEquivalents", "I_PY", "1000"),
                    ("CashAndCashEquivalents", "I_PY", "2000")]


def test_a_parent_within_the_rounding_band_is_set_to_its_childrens_sum(db):
    facts = [_f("Assets", 3000), _f("NoncurrentAssets", 1000),
             _f("CurrentAssets", 1999)]
    out, changed = tie_calculations(facts, db)
    assert changed == 1
    assert next(f for f in out if f.element == "Assets").value == "2999"


def test_a_real_calculation_gap_is_left_for_validation(db):
    facts = [_f("Assets", 5000), _f("NoncurrentAssets", 1000),
             _f("CurrentAssets", 1999)]
    out, changed = tie_calculations(facts, db)
    assert changed == 0
    assert next(f for f in out if f.element == "Assets").value == "5000"


def test_a_missing_child_does_not_block_a_present_sum(db):
    facts = [_f("CashAndBankBalances", 1000),
             _f("CashAndCashEquivalents", 1000)]   # OtherBankBalances absent
    out, changed = tie_calculations(facts, db)
    assert changed == 0
    assert next(f for f in out if f.element == "CashAndBankBalances").value == "1000"


def test_merge_adds_only_missing_reference_facts_and_sanitises_text(tmp_path, db):
    from engine.load import parse_instance
    from engine.complete import merge_missing_reference_facts
    from app.services import reporting_period_from_fy
    from tests.test_services import _instance
    from engine.facts import Fact

    our, _, _ = _instance(tmp_path, db, "2024-25", [
        Fact("Assets", "I_CY", "1000", "INR", "-1")], "ours.xml")
    ref, _, _ = _instance(tmp_path, db, "2024-25", [
        Fact("Assets", "I_CY", "1000", "INR", "-1"),
        Fact("ShareCapital", "I_CY", "500", "INR", "-1"),
        Fact("DisclosureInAuditorsReportExplanatoryTextBlock", "D_CY",
             "<p><b>Audit</b></p>")], "ref.xml")
    _, contexts, units, facts, _ = parse_instance(our)
    contexts, units, facts, added, skipped = merge_missing_reference_facts(
        facts, contexts, units, ref, db, "U51909KA2021PTC153732")
    assert {a["element"] for a in added} == {
        "ShareCapital", "DisclosureInAuditorsReportExplanatoryTextBlock"}
    assert skipped == 0
    assert len([f for f in facts if f.element == "Assets"]) == 1
    text = next(f for f in facts if f.element ==
                "DisclosureInAuditorsReportExplanatoryTextBlock").value
    assert "<b>" not in text and "<span>" in text


def test_reference_scale_check_catches_a_power_of_ten_mistake(tmp_path, db):
    from app.services import reporting_period_from_fy
    from engine.contexts import generate_base_contexts
    from engine.facts import Fact
    from engine.complete import reference_scale_findings
    from tests.test_services import _instance

    rp = reporting_period_from_fy("2024-25")
    ref, _, _ = _instance(tmp_path, db, "2024-25", [
        Fact("Assets", "I_CY", "1000", "INR", "-1"),
        Fact("ShareCapital", "I_CY", "500", "INR", "-1"),
        Fact("Revenue", "D_CY", "2000", "INR", "-1"),
        Fact("Expenses", "D_CY", "1500", "INR", "-1"),
        Fact("ProfitLossForPeriod", "D_CY", "500", "INR", "-1"),
        Fact("OtherExpenses", "D_CY", "100", "INR", "-1")], "ref.xml")
    ctxs = generate_base_contexts(rp, "U51909KA2021PTC153732")
    facts = [Fact(e, c, str(v), "INR", "-1") for e, c, v in (
        ("Assets", "I_CY", 1_000_000), ("ShareCapital", "I_CY", 500_000),
        ("Revenue", "D_CY", 2_000_000), ("Expenses", "D_CY", 1_500_000),
        ("ProfitLossForPeriod", "D_CY", 500_000),
        ("OtherExpenses", "D_CY", 100_000))]
    got = reference_scale_findings(facts, ctxs, ref, db, rp)
    assert got and got[0]["power"] == 1000 and got[0]["near"] == 6
    # the same figures at the right scale say nothing
    right = [Fact(f.element, f.context_id, str(int(f.value) // 1000),
                  f.unit_id, f.decimals) for f in facts]
    assert reference_scale_findings(right, ctxs, ref, db, rp) == []
