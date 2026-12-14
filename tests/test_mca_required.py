"""MCA V5.1 required elements: what is filed, from what, and what is never
guessed (engine/mca_required.py, validators/mca_v51.py)."""

from decimal import Decimal

import pytest

from app.services import reporting_period_from_fy
from engine.contexts import generate_base_contexts
from engine.facts import Fact
from engine.mca_required import complete_required, person
from validators import mca_v51

CIN = "U51909KA2021PTC153732"
RP = reporting_period_from_fy("2024-25")


def _f(element, value, ctx="D_CY", unit="INR"):
    return Fact(element=element, context_id=ctx, value=str(value), unit_id=unit,
                decimals="-1" if unit == "INR" else None)


def _run(db, facts, **kw):
    ctxs = generate_base_contexts(RP, CIN)
    facts, ctxs, notes = complete_required(facts, ctxs, db, RP, cin=CIN,
                                           rules=mca_v51.rules(db), **kw)
    by = {(f.element, f.context_id): f.value for f in facts}
    return by, notes


def test_a_part_is_nil_only_when_its_total_is_explained_by_filed_parts(db):
    # Other expenses 10,000,000 = Power and fuel 10,000,000: rent is provably nil
    by, notes = _run(db, [_f("OtherExpenses", 10_000_000), _f("PowerAndFuel", 10_000_000)])
    assert by[("Rent", "D_CY")] == "0"
    # the same total with only 4,000,000 of power and fuel: rent may be the rest,
    # so it is left for the CS rather than filed as nil
    by, notes = _run(db, [_f("OtherExpenses", 10_000_000), _f("PowerAndFuel", 4_000_000)])
    assert ("Rent", "D_CY") not in by and "Rent" in notes["unanswered"]


def test_a_residual_the_tool_filed_proves_nothing(db):
    # the whole line parked in its residual bucket says nothing about the other
    # parts, so none of them is filed as nil
    by, notes = _run(db, [_f("OtherExpenses", 10_000_000),
                          _f("MiscellaneousExpenses", 10_000_000)],
                     derived={("MiscellaneousExpenses", "D_CY")})
    assert ("Rent", "D_CY") not in by and "Rent" in notes["unanswered"]


def test_a_memo_line_inside_another_line_is_never_proved_nil(db):
    """Audit (Skynet 2024-25): CSR expenditure was filed as 0 because the P&L
    added up without it — yet MCA's accepted filing carries 213,000 for it and
    the same total, because the amount also sits inside other expenses."""
    by, notes = _run(db, [_f("Expenses", 10_000_000), _f("OtherExpenses", 10_000_000)])
    assert ("CSRExpenditure", "D_CY") not in by
    assert "CSRExpenditure" in notes["unanswered"]


def test_a_cell_the_statements_cannot_vouch_for_is_never_nil(db):
    # a balance sheet with an unconfirmed or misfit line leaves these unknown
    by, notes = _run(db, [], never_nil={"FixedDepositsWithBanks"})
    assert ("FixedDepositsWithBanks", "I_CY") not in by
    assert "FixedDepositsWithBanks" in notes["unanswered"]


def test_a_part_whose_line_waits_for_its_note_is_never_nil(db):
    by, notes = _run(db, [_f("OtherExpenses", 100), _f("PowerAndFuel", 100)],
                     open_parents={"OtherExpenses"})
    assert ("Rent", "D_CY") not in by and "Rent" in notes["note_open"]


def test_a_standalone_disclosure_with_no_total_above_it_is_nil(db):
    by, notes = _run(db, [])
    assert by[("DepositsAcceptedOrRenewedDuringPeriod", "D_CY")] == "0"
    assert by[("DepositsAcceptedOrRenewedDuringPeriod", "D_PY")] == "0"


def test_prior_year_dates_come_from_the_period(db):
    by, _ = _run(db, [Fact("DateOfStartOfReportingPeriod", "D_CY", "2024-04-01"),
                      Fact("DateOfEndOfReportingPeriod", "D_CY", "2025-03-31")])
    assert by[("DateOfStartOfReportingPeriod", "D_PY")] == "2023-04-01"
    assert by[("DateOfEndOfReportingPeriod", "D_PY")] == "2024-03-31"


def test_last_years_booleans_are_this_filings_prior_year(db):
    last = ({("WhetherCompanyIsSubsidiaryCompany", "cy"): "false"}, {})
    by, notes = _run(db, [], last_year=last)
    assert by[("WhetherCompanyIsSubsidiaryCompany", "D_PY")] == "false"
    assert ("WhetherCompanyIsSubsidiaryCompany", "D_CY") not in by      # never guessed


def test_board_report_sections_and_signing_date(db):
    report = {"NumberOfMeetingsOfBoard": {"value": 6, "kind": "number", "heading": "Meetings"}}
    by, notes = _run(db, [], report=report,
                     profile={"directors": [{"din": "1", "date_signing_fs": "2025-09-25"},
                                            {"din": "2", "date_signing_fs": "2025-09-25"}]})
    assert by[("NumberOfMeetingsOfBoard", "D_CY")] == "6"
    assert by[("DateOfBoardMeetingWhenFinalAccountsWereApproved", "D_CY")] == "2025-09-25"


def test_a_statement_line_printed_for_one_year_is_nil_in_the_other(db):
    by, _ = _run(db, [_f("AdjustmentsForProvisions", 500, "D_PY")],
                 statement_elements={"AdjustmentsForProvisions"})
    assert by[("AdjustmentsForProvisions", "D_CY")] == "0"


def test_names_match_without_honorifics():
    assert person("Mr.Yang Zhijun") == person("YANG ZHIJUN") == "YANG ZHIJUN"


def test_the_cs_answer_is_filed_and_the_pending_list_says_what_is_missing(db):
    # the answer files exactly the year it is given for; the other year, a
    # standalone disclosure nothing else can explain, is still proved nil
    by, notes = _run(db, [], answers={"DepositsAcceptedOrRenewedDuringPeriod|py": "4200"})
    assert by[("DepositsAcceptedOrRenewedDuringPeriod", "D_PY")] == "4200"
    assert by[("DepositsAcceptedOrRenewedDuringPeriod", "D_CY")] == "0"
    assert "DepositsAcceptedOrRenewedDuringPeriod" not in \
        {p["element"] for p in notes["pending"]}


def test_an_answer_that_disagrees_with_the_workbook_is_said_not_filed(db):
    by, notes = _run(db, [_f("Rent", 5000)], answers={"Rent|cy": "9000"})
    assert by[("Rent", "D_CY")] == "5000"                 # the workbook stands
    assert any("Rent" in c and "9000" in c for c in notes["conflicts"])


def test_a_boolean_answer_is_filed_lower_case(db):
    by, _ = _run(db, [], answers={"WhetherCompanyIsSubsidiaryCompany|cy": "False"})
    assert by[("WhetherCompanyIsSubsidiaryCompany", "D_CY")] == "false"


def test_the_pending_list_carries_each_reason(db):
    by, notes = _run(db, [_f("OtherExpenses", 10_000_000), _f("PowerAndFuel", 4_000_000)],
                     open_parents={"OtherExpenses"})
    pend = {p["element"]: p for p in notes["pending"]}
    assert pend["Rent"]["why"] == "note_open"             # its note waits for the CS
    by, notes = _run(db, [_f("Expenses", 10_000_000), _f("OtherExpenses", 10_000_000)])
    assert {p["element"]: p for p in notes["pending"]}["CSRExpenditure"]["why"] == "memo"


def test_two_rows_with_the_same_pan_are_reported(db):
    """Audit (Syeds 2024-25, V5.1 error 125): the CS re-entered two related
    parties with their names spelt correctly instead of correcting the
    original rows, so each PAN appeared twice and MCA rejected the table."""
    from engine.contexts import Context, TypedDim
    axis = db.element("CategoriesOfRelatedPartiesAxis")["qname"]
    domain = db.typed_domain("RelatedPartiesDomain")["qname"]
    ctxs, facts = [], []
    for i, pan in ((1, "AAOFV7392L"), (2, "AAOFV7392L"), (3, "AECPI1267D")):
        cid = f"RP_{i}"
        ctxs.append(Context(id=cid, entity_cin=CIN,
                            period=("duration", RP.cy_start, RP.cy_end),
                            dims=(TypedDim(axis=axis, domain=domain, value=str(i)),)))
        facts.append(Fact(element="PermanentAccountNumberOfRelatedParty",
                          context_id=cid, value=pan))
    found = [f for f in mca_v51.check(facts, ctxs, db, RP)
             if f.code == "MCA_V51_DUPLICATE"]
    assert len(found) == 1 and "AAOFV7392L" in found[0].message
    assert "listed twice" in found[0].message
