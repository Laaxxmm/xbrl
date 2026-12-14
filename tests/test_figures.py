"""Figures that contradict the filing's own words, or look entered at the
wrong scale (validators/figures.py) — what MCA's tool cannot see."""

import json
import os

import pytest

from app.services import reporting_period_from_fy
from engine.contexts import generate_base_contexts
from engine.facts import Fact
from validators import figures, mca_v51

CIN = "U51909KA2015PTC085050"
RP = reporting_period_from_fy("2024-25")
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _amount(element, value, ctx="D_CY"):
    return Fact(element=element, context_id=ctx, value=str(value), unit_id="INR",
                decimals="-1")


def _text(element, value, ctx="D_CY"):
    return Fact(element=element, context_id=ctx, value=value)


def _rules(db):
    return mca_v51.rules(db)


def test_a_rupee_figure_tagged_a_thousand_times_too_big_is_flagged(db):
    """Audit (Skynet 2024-25, MCA-accepted file): the CSR annexure says the
    obligation is Rs 77,10,316 and nothing was spent; three CSR fields were
    tagged Rs 7,71,03,16,000 — the same digits times 1,000."""
    facts = [_text("DetailsCSRPolicyTextBlock",
                   "<span>The Company was required to spend \u20b977,10,316/- on CSR "
                   "activities and has not spent it.</span>"),
             _amount("AmountSpentOnProjectsOrPrograms", 7_710_316_000)]
    found = figures.scale_findings(facts, db)
    assert [f.code for f in found] == ["FIGURE_SCALE_SUSPECT"]
    assert "7,710,316,000" in found[0].message and "7,710,316" in found[0].message


def test_a_figure_the_text_states_as_it_is_filed_is_not_flagged(db):
    facts = [_text("DetailsCSRPolicyTextBlock", "<span>Rs 7,710,316 was spent.</span>"),
             _amount("AmountSpentOnProjectsOrPrograms", 7_710_316)]
    assert figures.scale_findings(facts, db) == []


def test_a_statement_shown_in_thousands_is_not_mistaken_for_a_scale_error(db):
    """The accounts are kept in thousands, so a note that prints 5,70,566
    beside a tag of 5,70,566,000 is right — only a figure the text marks as
    RUPEES is compared."""
    facts = [_text("DisclosureOfRevenueExplanatoryTextBlock",
                   "<span><table><tr><td>Profit before tax</td><td>570,566</td></tr></table></span>"),
             _amount("ProfitBeforeTax", 570_566_000)]
    assert figures.scale_findings(facts, db) == []


def test_figures_that_contradict_each_other_are_said(db):
    ctxs = generate_base_contexts(RP, CIN)
    facts = [_amount("AmountSpentOnProjectsOrPrograms", 7_710_316_000),
             _amount("AmountCSRToBeSpentForFinancialYear", 0)]
    found = figures.agreement_findings(facts, ctxs, db, _rules(db))
    assert [f.code for f in found] == ["FIGURES_DISAGREE"]
    assert "whole CSR obligation" in found[0].message


def test_a_csr_expense_with_nothing_spent_is_said(db):
    ctxs = generate_base_contexts(RP, CIN)
    facts = [_amount("CSRExpenditure", 213_000),
             _amount("AmountCSRSpentForFinancialYear", 0)]
    codes = [f.code for f in figures.agreement_findings(facts, ctxs, db, _rules(db))]
    assert codes.count("FIGURES_DISAGREE") >= 1


def test_figures_that_agree_raise_nothing(db):
    ctxs = generate_base_contexts(RP, CIN)
    facts = [_amount("CSRExpenditure", 213_000),
             _amount("AmountCSRSpentForFinancialYear", 213_000),
             _amount("AmountSpentOnProjectsOrPrograms", 213_000),
             _amount("AmountCSRToBeSpentForFinancialYear", 213_000),
             _amount("PrescribedCSRExpenditure", 213_000)]
    assert figures.agreement_findings(facts, ctxs, db, _rules(db)) == []


@pytest.mark.skipif(not os.path.exists(os.path.join(
    REPO, "data/clients", CIN, "filings/2024-25/uploads")), reason="client not on this machine")
def test_the_accepted_skynet_file_shows_its_real_errors_and_nothing_else(db):
    """Calibration against the file MCA accepted: the three CSR amounts at
    1,000x, the contradiction they cause, the two texts whose rupee sign was
    lost — and no false alarm."""
    from engine.load import parse_instance
    up = os.path.join(REPO, "data/clients", CIN, "filings/2024-25/uploads")
    ref = next(os.path.join(up, f) for f in sorted(os.listdir(up))
               if f.startswith("reference_xml_"))
    _, ctxs, _, facts, _ = parse_instance(ref)
    found = figures.check(facts, ctxs, db, _rules(db))
    from collections import Counter
    assert Counter(f.code for f in found) == {
        "FIGURE_SCALE_SUSPECT": 3, "TEXT_CHARACTER_LOST": 2, "FIGURES_DISAGREE": 1}
    assert all("7,710,316" in f.message or "?77,10,316" in f.message for f in found)


def test_a_rupee_sign_lost_before_an_amount_is_said(db):
    """Audit (Skynet 2024-25): Relyon's file carries "?77,10,316" seven times
    — the rupee sign was lost when the text was written out. A filing that
    copies such a file carries the damage, so it is reported."""
    facts = [_text("DetailsCSRPolicyTextBlock",
                   "<span>required to spend an amount of ?77,10,316/- towards CSR</span>")]
    found = figures.text_findings(facts, db)
    assert [f.code for f in found] == ["TEXT_CHARACTER_LOST"]
    assert "?77,10,316" in found[0].message


def test_an_ordinary_question_mark_is_not_mistaken_for_a_lost_symbol(db):
    facts = [_text("DetailsCSRPolicyTextBlock",
                   "<span>Was the policy published? Yes. 12 projects ran.</span>")]
    assert figures.text_findings(facts, db) == []


def test_the_accepted_skynet_file_shows_its_lost_rupee_signs(db):
    import os
    from engine.load import parse_instance
    up = os.path.join(REPO, "data/clients", CIN, "filings/2024-25/uploads")
    if not os.path.isdir(up):
        pytest.skip("client not on this machine")
    ref = next(os.path.join(up, f) for f in sorted(os.listdir(up))
               if f.startswith("reference_xml_"))
    _, _, _, facts, _ = parse_instance(ref)
    found = figures.text_findings(facts, db)
    assert found and all("?" in f.message for f in found)


def test_a_note_printed_in_thousands_raises_no_scale_alarm(db):
    """Audit (Syeds 2024-25): a note that PRINTS its figures in thousands
    states many of them, each exactly 1,000 below the tag. That is how the
    accounts are presented, not a mistake — ten false alarms before this. A
    real scale error is an isolated amount."""
    note = ("<span>Rs. 41,015 reserves, Rs. 11,861 profit, Rs. 92,015 funds, "
            "Rs. 2,465,674 revenue</span>")
    facts = [_text("DisclosureOfEarningsPerShareExplanatoryTextBlock", note),
             _amount("Reserves", 41_015_000), _amount("ProfitLossForPeriod", 11_861_000),
             _amount("ShareholdersFunds", 92_015_000), _amount("Revenue", 2_465_674_000)]
    assert figures.scale_findings(facts, db) == []


def test_one_isolated_amount_at_the_wrong_scale_is_still_caught(db):
    """The same text with a single amount in it stays a finding: that is the
    Skynet CSR obligation, Rs 77,10,316 tagged as Rs 7,71,03,16,000."""
    facts = [_text("DetailsCSRPolicyTextBlock",
                   "<span>required to spend \u20b977,10,316/- on CSR activities</span>"),
             _amount("AmountSpentOnProjectsOrPrograms", 7_710_316_000),
             _amount("BudgetAmountOutlayProjectOrProgramWise", 7_710_316_000)]
    found = figures.scale_findings(facts, db)
    assert len(found) == 2 and all(f.code == "FIGURE_SCALE_SUSPECT" for f in found)
