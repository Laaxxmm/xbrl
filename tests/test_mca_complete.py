"""MCA structural completion: grouping parents and residual detail buckets."""

from decimal import Decimal

from engine.contexts import Context, ExplicitDim, generate_base_contexts
from engine.facts import Fact
from engine.mca_complete import complete_mca_structure
from engine.namespaces import split_qname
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


def by_dims(ctxs, fact):
    """The fact's context dimensions (empty for the company total)."""
    return {c.id: c for c in ctxs}[fact.context_id].dims


def test_share_capital_is_filed_at_every_level_of_its_table(db):
    """Audit (Syeds 2024-25, V5.1): share-capital items were filed with no
    share class named at all, and MCA answered "at least one child member out
    of {EquitySharesMember, PreferenceSharesMember} should be present" about
    fifty times. MCA's own accepted filing carries each item three times: the
    specific class, the class above it, and the company total."""
    rp = reporting_period_from_fy("2024-25")
    axis = db.element("ClassesOfShareCapitalAxis")["qname"]
    one = db.element("EquityShares1Member")["qname"]
    ctxs = _ctxs() + [Context(id="EquityShares1Member_I_CY", entity_cin=CIN,
                              period=("instant", rp.cy_end),
                              dims=(ExplicitDim(axis, one),))]
    facts = [_f("ShareCapital", 51000000, "EquityShares1Member_I_CY")]
    out, added = complete_mca_structure(facts, ctxs, db, rp)

    by_ctx = {c.id: c for c in ctxs}
    places = {frozenset(split_qname(d.member)[1] for d in by_ctx[f.context_id].dims)
              for f in out if f.element == "ShareCapital"}
    assert frozenset({"EquityShares1Member"}) in places      # as filed
    assert frozenset({"EquitySharesMember"}) in places       # the class above
    assert frozenset() in places                             # the company total
    assert all(f.value == "51000000" for f in out if f.element == "ShareCapital")
    assert any("every level" in a["note"] for a in added)


def test_a_wording_is_pushed_down_to_the_class_but_never_invented(db):
    """The rights-and-restrictions wording belongs to a class. It is copied
    down when every class says the same thing; when two classes word it
    differently, nothing is filed above them."""
    rp = reporting_period_from_fy("2024-25")
    axis = db.element("ClassesOfShareCapitalAxis")["qname"]
    el = "RightsPreferencesAndRestrictionsAttachingToClassOfShareCapital"
    equity = db.element("EquitySharesMember")["qname"]
    pref = db.element("PreferenceSharesMember")["qname"]
    ctxs = _ctxs() + [
        Context(id="Eq_D_CY", entity_cin=CIN, period=("duration", rp.cy_start, rp.cy_end),
                dims=(ExplicitDim(axis, equity),)),
        Context(id="Pref_D_CY", entity_cin=CIN, period=("duration", rp.cy_start, rp.cy_end),
                dims=(ExplicitDim(axis, pref),))]
    facts = [Fact(element=el, context_id="Eq_D_CY", value="One vote per share"),
             Fact(element=el, context_id="Pref_D_CY", value="No voting rights")]
    out, _ = complete_mca_structure(facts, ctxs, db, rp)
    totals = [f for f in out if f.element == el and not by_dims(ctxs, f)]
    assert totals == []                       # the classes differ: nothing invented
