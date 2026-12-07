"""MCA structural completion: grouping parents and residual detail buckets."""

from decimal import Decimal

from engine.contexts import generate_base_contexts
from engine.facts import Fact
from engine.mca_complete import complete_mca_structure
from app.services import reporting_period_from_fy

CIN = "U51909KA2021PTC153732"


def _ctxs():
    return generate_base_contexts(reporting_period_from_fy("2024-25"), CIN)


def _f(element, value, ctx="D_CY"):
    return Fact(element=element, context_id=ctx, value=str(value),
                unit_id="INR", decimals="-1")


def _by(facts):
    return {(f.element, f.context_id): Decimal(str(f.value)) for f in facts}


def test_a_missing_grouping_parent_is_the_sum_of_its_children(db):
    facts = [_f("AdjustmentsForDepreciationAndAmortisationExpense", 10),
             _f("AdjustmentsForFinanceCosts", 5)]
    out, added = complete_mca_structure(facts, _ctxs(), db,
                                        reporting_period_from_fy("2024-25"))
    vals = _by(out)
    assert vals[("AdjustmentsToProfitLoss", "D_CY")] == 15
    assert any(a["element"] == "AdjustmentsToProfitLoss" for a in added)


def test_a_line_with_no_detail_files_its_total_in_the_residual_bucket(db):
    facts = [_f("OtherExpenses", 100)]
    out, added = complete_mca_structure(facts, _ctxs(), db,
                                        reporting_period_from_fy("2024-25"))
    vals = _by(out)
    assert vals[("MiscellaneousExpenses", "D_CY")] == 100
    assert vals[("OtherExpenses", "D_CY")] == 100
    assert any(a["element"] == "MiscellaneousExpenses" for a in added)


def test_a_partial_detail_is_not_hidden_in_the_residual_bucket(db):
    facts = [_f("OtherExpenses", 100), _f("PowerAndFuel", 40)]
    out, _ = complete_mca_structure(facts, _ctxs(), db,
                                    reporting_period_from_fy("2024-25"))
    assert ("MiscellaneousExpenses", "D_CY") not in _by(out)
    assert _by(out)[("OtherExpenses", "D_CY")] == 100


def test_cash_without_detail_goes_to_the_bank_balance_and_its_own_remainder(db):
    facts = [_f("CashAndCashEquivalents", 100, "I_CY")]
    out, added = complete_mca_structure(facts, _ctxs(), db,
                                        reporting_period_from_fy("2024-25"))
    vals = _by(out)
    assert vals[("BalanceWithBanks", "I_CY")] == 100
    assert vals[("OtherBalancesWithBanks", "I_CY")] == 100
    # no blanket nil here: cash on hand is engine.mca_required's, filed only
    # where the filed lines prove it nil
    assert ("CashOnHand", "I_CY") not in vals
    assert all(a["residual"] for a in added
               if a["element"] in ("BalanceWithBanks", "OtherBalancesWithBanks"))


def test_no_residual_under_a_line_whose_note_waits_for_the_cs(db):
    facts = [_f("OtherExpenses", 100)]
    out, _ = complete_mca_structure(facts, _ctxs(), db,
                                    reporting_period_from_fy("2024-25"),
                                    open_parents={"OtherExpenses"})
    assert ("MiscellaneousExpenses", "D_CY") not in _by(out)


def test_profit_before_minority_is_not_left_out(db):
    facts = [_f("ProfitLossForPeriodFromContinuingOperations", 100),
             _f("ProfitLossForPeriodFromContinuingOperations", 80, "D_PY")]
    out, _ = complete_mca_structure(facts, _ctxs(), db,
                                    reporting_period_from_fy("2024-25"))
    vals = _by(out)
    assert vals[("ProfitLossForPeriodBeforeMinorityInterest", "D_CY")] == 100
    assert vals[("ProfitLossForPeriodBeforeMinorityInterest", "D_PY")] == 80
