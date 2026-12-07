"""Proposal sources for a statement line (app.services.process_filing): the
client's memory, last year's accepted filing, the AI's whole-statement
choice, firm memory, search — and the green rule (two independent sources).
Offline: the AI is a fake statement mapper; no model is ever called."""

import json
from types import SimpleNamespace as NS

import pytest

from app.services import process_filing, rows_to_dicts, ReviewRow
from matcher.classify import OFFLINE_MODEL
from matcher.firm_memory import FirmMemory
from matcher.memory import ClientMemory

CIN = "U00000KA2000PTC000001"
OTHER, THIRD = "U00000KA2000PTC000002", "U00000KA2000PTC000003"
FY = "2024-25"

BS = (("Equity and liabilities", None, None),
      ("Owners money", 7654321, 6543210),
      ("Share capital", 1234567, 1234500),
      ("(a) Trade payables", None, None),
      ("(ii) Others", 222333, 111222),
      ("Assets", None, None),
      ("Cash and bank balances", 9111222, 8111222))
PL = (("Cost of materials consumed", 1000100, 900100),
      ("Employee benefits expense", 500050, 400050),
      ("Total expenses", 1500150, 1300150))
CFS = (("Net increase in cash", 55555, 44444),
       ("Bought machinery", -333444, -222111),
       ("Cash and cash equivalents at the end of the year", 9111222, 8111222))


@pytest.fixture(scope="module")
def xlsx(tmp_path_factory):
    import openpyxl
    wb = openpyxl.Workbook(); wb.remove(wb.active)
    for title, rows in (("Balance Sheet", BS), ("Profit and Loss", PL),
                        ("Cash Flow", CFS)):
        ws = wb.create_sheet(title)
        for r, row in enumerate((("Particulars", "31 March 2025",
                                  "31 March 2024"),) + rows, 1):
            for c, v in enumerate(row, 1):
                ws.cell(r, c, v)
    p = tmp_path_factory.mktemp("wb") / "fs.xlsx"; wb.save(p)
    return str(p)


class FakeMapper:
    """Stands in for matcher.statement_map.map_statement: answers by caption."""
    def __init__(self, picks=None, status="ok"):
        self.picks, self.status, self.calls = picks or {}, status, []

    def __call__(self, db, section, title, rows, candidates, **kw):
        self.calls.append(NS(section=section, title=title, rows=rows,
                             candidates=candidates))
        ok = self.status == "ok"
        return NS(choices={r.index: self.picks.get(r.label) if ok else None
                           for r in rows},
                  status=self.status, model="fake-ai", prompt_hash="h-" + section,
                  error=None if ok else "boom")


def _row(rows, label) -> ReviewRow:
    return next(r for r in rows if r.label == label)


def _elements(row) -> set:
    return {c["element"] for c in row.candidates}


# ------------------------------------------------------- last year's filing
def test_last_years_unique_element_is_proposed(db, xlsx):
    """Search proposes a retention-money element for 'Owners money'; last
    year's accepted filing carried the line's prior-year figure under
    ShareCapital — that is proposed, amber until a second source agrees."""
    assert _row(process_filing(xlsx, db), "Owners money").proposed_element != "ShareCapital"
    r = _row(process_filing(xlsx, db, prior_map={6543210: {"ShareCapital"}}),
             "Owners money")
    assert r.proposed_element == "ShareCapital" and r.confidence == "amber"
    assert r.sources["last_year"] == ["ShareCapital"]
    assert r.sources["search"] != "ShareCapital" and "ai" not in r.sources
    assert any("last year's filing used ShareCapital" in x for x in r.reasons)
    assert "ShareCapital" in _elements(r) and r.sources["search"] in _elements(r)
    assert "Last year's filing used ShareCapital" in r.hint
    assert r.model == OFFLINE_MODEL                 # no AI decided anything


def test_last_years_xml_is_read_when_no_prior_map_is_given(db, xlsx, tmp_path):
    from engine.facts import Fact
    from tests.test_services import _instance
    last, _, _ = _instance(tmp_path, db, "2023-24", [
        Fact("ShareCapital", "I_CY", "6543210", "INR", "-1")], "ly.xml")
    r = _row(process_filing(xlsx, db, fy=FY, last_year_xml=last), "Owners money")
    assert r.proposed_element == "ShareCapital"
    assert r.sources["last_year"] == ["ShareCapital"]


def test_a_cash_outflow_printed_negative_matches_its_positive_filed_figure(db, xlsx):
    el = "PurchaseOfTangibleAssetsClassifiedAsInvestingActivities"
    r = _row(process_filing(xlsx, db, prior_map={222111: {el}}), "Bought machinery")
    assert r.proposed_element == el and r.sources["last_year"] == [el]


def test_elements_that_cannot_sit_on_the_row_are_not_last_years_answer(db, xlsx):
    """The same figure under a flow element (or a debit one, on the
    liabilities side) is a coincidence, not this line's element."""
    prior = {6543210: {"RevenueFromOperations", "CashAndBankBalances"}}
    r = _row(process_filing(xlsx, db, prior_map=prior), "Owners money")
    assert "last_year" not in r.sources
    assert r.proposed_element == r.sources["search"]


def test_ambiguous_last_year_is_settled_by_the_ai_then_by_the_caption(db, xlsx):
    prior = {1234500: {"ShareCapital", "ReservesAndSurplus"}}
    by_caption = _row(process_filing(xlsx, db, prior_map=prior), "Share capital")
    assert by_caption.proposed_element == "ShareCapital"
    assert by_caption.sources["last_year"] == ["ReservesAndSurplus", "ShareCapital"]
    assert any("closest to this caption" in x for x in by_caption.reasons)
    ai = FakeMapper({"Share capital": "ReservesAndSurplus"})
    by_ai = _row(process_filing(xlsx, db, prior_map=prior, statement_mapper=ai),
                 "Share capital")
    assert by_ai.proposed_element == "ReservesAndSurplus"
    assert any("the AI's choice among them" in x for x in by_ai.reasons)
    assert {"ShareCapital", "ReservesAndSurplus"} <= _elements(by_ai)
    # two UNRELATED elements share the figure: last year's filing can't tell
    # them apart, so the AI's pick among them is one opinion, not two
    assert by_ai.confidence == "amber"


def test_last_year_backs_a_green_only_when_its_figure_names_one_line(db, xlsx):
    """Review of 10 Nov: a figure filed under a total and the breakdowns
    that sum into it is one line at several levels (the AI picks the level);
    unrelated elements sharing a figure, a small figure that collides at the
    filing's rounding, or a balance-sheet figure of the opposite sign are not
    evidence for a green."""
    from app.services import _one_line, _prior_for, last_year_elements
    from matcher.confidence import PRIOR_MIN_FIGURE
    from extraction.model import LineItem
    from decimal import Decimal as D
    assert _one_line(db, ["ShareCapital"])
    assert _one_line(db, ["CashAndBankBalances", "CashAndCashEquivalents"])
    assert not _one_line(db, ["ShareCapital", "ReservesAndSurplus"])
    ai = FakeMapper({"Share capital": "ShareCapital"})
    small = _row(process_filing(xlsx, db, prior_map={1234500: {"ShareCapital"}},
                                statement_mapper=ai), "Share capital")
    assert small.confidence == "green" and PRIOR_MIN_FIGURE <= 1234500
    L = lambda sec, py: LineItem("x", sec, D(1), D(py))
    assert _prior_for(L("BS", -500000), {500000: {"ShareCapital"}}) is None   # sign matters
    assert _prior_for(L("CFS", -500000), {500000: {"ShareCapital"}}) == {"ShareCapital"}
    assert _prior_for(L("BS", 250), {0: {"ShareCapital"}}) is None            # no zero bucket
    # the exact rupee figure wins over another fact at the same thousand
    assert _prior_for(L("BS", 500400), {500400: {"ShareCapital"},
                                        500000: {"ReservesAndSurplus"}}) == {"ShareCapital"}


def test_last_year_outranks_a_disagreeing_ai_and_both_are_offered(db, xlsx):
    ai = FakeMapper({"Owners money": "ReservesAndSurplus"})
    r = _row(process_filing(xlsx, db, prior_map={6543210: {"ShareCapital"}},
                            statement_mapper=ai), "Owners money")
    assert r.proposed_element == "ShareCapital" and r.confidence == "amber"
    assert r.sources["ai"] == "ReservesAndSurplus"
    assert {"ShareCapital", "ReservesAndSurplus"} <= _elements(r)
    assert any("the AI chose ReservesAndSurplus instead" in x for x in r.reasons)


# ------------------------------------------- the accepted filing for THIS year
def test_this_years_unique_figure_settles_the_line_over_a_disagreeing_ai(db, xlsx):
    """The filing MCA accepted for the very year being filed carried the
    line's own figure under one element: green on its own, and the AI naming
    another element is said, not a blocker (Syeds: 5 greens -> 55)."""
    ai = FakeMapper({"Owners money": "ReservesAndSurplus"})
    r = _row(process_filing(xlsx, db, same_map={7654321: {"ShareCapital"}},
                            statement_mapper=ai), "Owners money")
    assert r.proposed_element == "ShareCapital" and r.confidence == "green"
    assert r.sources["same_year"] == ["ShareCapital"]
    assert any("accepted filing for this year used ShareCapital" in x
               for x in r.reasons)
    assert any("the AI chose ReservesAndSurplus, but" in x for x in r.reasons)


def test_this_years_figure_under_unrelated_elements_does_not_settle(db, xlsx):
    ai = FakeMapper({"Share capital": "ReservesAndSurplus"})
    r = _row(process_filing(
        xlsx, db, same_map={1234567: {"ShareCapital", "ReservesAndSurplus"}},
        statement_mapper=ai), "Share capital")
    assert r.proposed_element == "ReservesAndSurplus"
    assert r.confidence == "amber"           # one opinion among two candidates


def test_a_generic_others_line_stays_amber_even_when_this_year_settles_it(db, xlsx):
    """'(ii) Others' under trade payables: the figure names TradePayables in
    the accepted filing, but a generic bucket is always checked by eye."""
    r = _row(process_filing(xlsx, db, same_map={222333: {"TradePayables"}}),
             "(ii) Others")
    assert r.proposed_element == "TradePayables" and r.confidence == "amber"
    assert any("generic 'Others'" in x for x in r.reasons)


def test_accepted_elements_reads_both_years_from_one_instance(db, tmp_path):
    from engine.facts import Fact
    from app.services import accepted_elements, reporting_period_from_fy
    from tests.test_services import _instance
    rp = reporting_period_from_fy(FY)
    p, _, _ = _instance(tmp_path, db, FY, [
        Fact("ShareCapital", "I_CY", "7654321", "INR", "-1"),
        Fact("ShareCapital", "I_PY", "6543210", "INR", "-1")], "same.xml")
    this_year, last_year = accepted_elements(p, rp)
    assert this_year[7654321] == {"ShareCapital"} and 6543210 not in this_year
    assert last_year[6543210] == {"ShareCapital"} and 7654321 not in last_year
    # a filing for some other pair of years says nothing about this one
    old, _, _ = _instance(tmp_path, db, "2021-22", [
        Fact("ShareCapital", "I_CY", "7654321", "INR", "-1")], "old.xml")
    assert accepted_elements(old, rp) == ({}, {})


def test_a_legacy_caption_mapping_does_not_downgrade_this_years_accepted_figure(
        db, xlsx, tmp_path):
    """HPL 2023-24 kept 17 lines amber only because an old caption-only
    confirmation (made before statement keys) outranked the accepted filing
    for the same year. The old record is a proposal, not a fact; when the
    accepted figure names the same element, the line is settled."""
    mem = ClientMemory(CIN, clients_root=str(tmp_path), db=db)
    mem.confirm("Owners money", "ShareCapital", source="matcher",
                confirmed_by="old cs")                 # no section: legacy
    r = _row(process_filing(xlsx, db, mem,
                            same_map={7654321: {"ShareCapital"}}),
             "Owners money")
    assert r.proposed_element == "ShareCapital" and r.confidence == "green"
    assert r.from_memory
    assert not any("before statement-aware" in x for x in r.reasons)
    assert any("accepted filing for this year used ShareCapital" in x
               for x in r.reasons)


def test_a_legacy_caption_mapping_that_disagrees_with_this_year_stays_amber(
        db, xlsx, tmp_path):
    mem = ClientMemory(CIN, clients_root=str(tmp_path), db=db)
    mem.confirm("Owners money", "ReservesAndSurplus", source="matcher",
                confirmed_by="old cs")
    r = _row(process_filing(xlsx, db, mem,
                            same_map={7654321: {"ShareCapital"}}),
             "Owners money")
    assert r.proposed_element == "ReservesAndSurplus" and r.confidence == "amber"
    assert any("accepted filing for this year used ShareCapital for this "
               "figure, not ReservesAndSurplus" in x for x in r.reasons)


def test_accepted_figures_maps_both_years_to_this_filings_contexts(db, tmp_path):
    """One accepted instance carries this year's and last year's column: each
    figure is offered for the period it is filed in, under this filing's own
    contexts, so the same upload serves as 'this year' and 'last year'."""
    from engine.facts import Fact
    from app.services import accepted_figures, reporting_period_from_fy
    from tests.test_services import _instance
    rp = reporting_period_from_fy(FY)
    p, _, _ = _instance(tmp_path, db, FY, [
        Fact("ShareCapital", "I_CY", "7654321", "INR", "-1"),
        Fact("ShareCapital", "I_PY", "6543210", "INR", "-1"),
        Fact("RevenueFromOperations", "D_CY", "1000000", "INR", "-1"),
        Fact("RevenueFromOperations", "D_PY", "900000", "INR", "-1")], "acc.xml")
    got = accepted_figures(p, rp)
    assert got[("ShareCapital", "I_CY")] == 7654321
    assert got[("ShareCapital", "I_PY")] == 6543210
    assert got[("RevenueFromOperations", "D_CY")] == 1000000
    assert got[("RevenueFromOperations", "D_PY")] == 900000
    old, _, _ = _instance(tmp_path, db, "2021-22", [
        Fact("ShareCapital", "I_CY", "7654321", "INR", "-1")], "old-acc.xml")
    assert accepted_figures(old, rp) == {}


def test_accepted_subtotals_adds_only_what_our_own_parts_compute(db):
    """The accepted filing's optional CFS subtotals are filed when — and only
    when — our confirmed parts add up to the same figure: no invention, and a
    filing as complete as the one MCA accepted. Adding one unlocks the next."""
    from decimal import Decimal
    from app.services import accepted_subtotals
    filed = {("AdjustmentsForDepreciationAndAmortisationExpense", "D_CY"): "50000",
             ("AdjustmentsForFinanceCosts", "D_CY"): "20000",
             ("AdjustmentsForDecreaseIncreaseInInventories", "D_CY"): "3000"}
    accepted = {("AdjustmentsToProfitLoss", "D_CY"): Decimal("70000"),
                ("AdjustmentsForWorkingCapital", "D_CY"): Decimal("3000"),
                ("AdjustmentsForReconcileProfitLoss", "D_CY"): Decimal("73000")}
    got = {d["element"]: d for d in accepted_subtotals(filed, db, accepted)}
    assert set(got) == {"AdjustmentsToProfitLoss", "AdjustmentsForWorkingCapital",
                        "AdjustmentsForReconcileProfitLoss"}
    assert got["AdjustmentsForReconcileProfitLoss"]["value"] == 73000
    assert {c for c, _ in got["AdjustmentsForReconcileProfitLoss"]["parts"]} == {
        "AdjustmentsToProfitLoss", "AdjustmentsForWorkingCapital"}


def test_accepted_subtotals_refuses_a_figure_our_parts_dont_compute(db):
    from decimal import Decimal
    from app.services import accepted_subtotals
    filed = {("AdjustmentsForDepreciationAndAmortisationExpense", "D_CY"): "50000",
             ("AdjustmentsForFinanceCosts", "D_CY"): "20000"}
    # accepted says 90,000 where our parts say 70,000: file neither the total
    # nor anything chained on it (the difference is not rounding)
    assert accepted_subtotals(filed, db, {("AdjustmentsToProfitLoss", "D_CY"):
                                          Decimal("90000")}) == []
    # nothing accepted for the total: nothing to complete
    assert accepted_subtotals(filed, db, {}) == []


def test_accepted_subtotals_respects_the_filings_rounding_band(db):
    from decimal import Decimal
    from app.services import accepted_subtotals
    filed = {("AdjustmentsForDepreciationAndAmortisationExpense", "D_CY"): "50000",
             ("AdjustmentsForFinanceCosts", "D_CY"): "20000"}
    # a '000 filing rounds each line, so ±1,000 per present fact is honest
    got = accepted_subtotals(filed, db, {("AdjustmentsToProfitLoss", "D_CY"):
                                         Decimal("71000")})
    assert [d["element"] for d in got] == ["AdjustmentsToProfitLoss"]
    assert got[0]["value"] == 71000          # the accepted figure is filed


# ------------------------------------------------------------ the green rule
def test_green_needs_two_sources_ai_alone_is_amber(db, xlsx):
    ai = FakeMapper({"Owners money": "ShareCapital",
                     "Share capital": "ShareCapital"})
    rows = process_filing(xlsx, db, prior_map={6543210: {"ShareCapital"}},
                          statement_mapper=ai)
    both, alone = _row(rows, "Owners money"), _row(rows, "Share capital")
    assert both.proposed_element == "ShareCapital" and both.confidence == "green"
    assert both.hint == ""
    assert alone.proposed_element == "ShareCapital" and alone.confidence == "amber"
    assert alone.sources == {"ai": "ShareCapital", "search": "ShareCapital"}
    assert any("only one source backs this" in x for x in alone.reasons)
    for r in (both, alone):                         # reasons a CS can read
        assert not any("gap" in x for x in r.reasons)
        assert (r.model, r.prompt_hash) == ("fake-ai", "h-BS")


def test_a_total_that_ties_with_its_rows_is_a_second_source(db, xlsx):
    """Offline: last year's filing + the sibling rollup make the total green;
    its rows have only last year's filing, so they stay amber."""
    prior = {900100: {"CostOfMaterialsConsumed"}, 400050: {"EmployeeBenefitExpense"},
             1300150: {"Expenses"}}
    rows = process_filing(xlsx, db, prior_map=prior)
    total = _row(rows, "Total expenses")
    assert total.proposed_element == "Expenses" and total.confidence == "green"
    assert any("ties with the 2 lines above" in x for x in total.reasons)
    assert _row(rows, "Cost of materials consumed").confidence == "amber"
    # the rollup contradicting it blocks green whatever else agrees
    prior[400050] = {"Revenue"}
    ai = FakeMapper({"Employee benefits expense": "Revenue"})
    stray = _row(process_filing(xlsx, db, prior_map=prior, statement_mapper=ai),
                 "Employee benefits expense")
    assert stray.proposed_element == "Revenue" and stray.confidence == "amber"
    assert any("doesn't roll into it" in x for x in stray.reasons)


def test_special_cases_still_cap_two_agreeing_sources_at_amber(db, xlsx):
    cash = "Cash and cash equivalents at the end of the year"
    ai = FakeMapper({"(ii) Others": "TradePayables", cash: "CashAndCashEquivalents"})
    rows = process_filing(xlsx, db, statement_mapper=ai, prior_map={
        111222: {"TradePayables"}, 8111222: {"CashAndCashEquivalents"}})
    others, closing = _row(rows, "(ii) Others"), _row(rows, cash)
    assert others.proposed_element == "TradePayables" and others.confidence == "amber"
    assert any("generic" in x for x in others.reasons)
    assert closing.proposed_element == "CashAndCashEquivalents"
    assert closing.confidence == "amber"            # a balance on a cash flow
    assert any("instant" in x for x in closing.reasons)


def test_an_ai_choice_on_the_wrong_side_is_never_proposed(db, xlsx):
    """The AI's list is the whole balance sheet; a debit element on the
    liabilities side could not be confirmed, so it is not proposed."""
    ai = FakeMapper({"Owners money": "CashAndBankBalances"})
    r = _row(process_filing(xlsx, db, statement_mapper=ai), "Owners money")
    assert r.sources["ai"] == "CashAndBankBalances"
    assert r.proposed_element == r.sources["search"] != "CashAndBankBalances"
    assert "CashAndBankBalances" not in _elements(r)
    assert any("other side" in x for x in r.reasons) and r.confidence != "green"


def test_source_confidence_thresholds_live_in_one_place():
    from matcher import confidence as c
    assert c.GREEN_MIN_SOURCES == 2
    assert c.source_confidence({"last_year", "ai"}) == c.GREEN
    assert c.source_confidence({"ai"}) == c.AMBER
    assert c.source_confidence({"ai", "search"}) == c.AMBER     # not a source
    assert c.source_confidence({"ai", "firm", "rollup"}, ["wrong side"]) == c.AMBER


# ------------------------------------------------------------- the AI source
def test_the_mapper_is_called_once_per_statement_with_captions_only(db, xlsx):
    ai = FakeMapper()
    process_filing(xlsx, db, statement_mapper=ai,
                   memory=None, prior_map={6543210: {"ShareCapital"}})
    assert [c.section for c in ai.calls] == ["BS", "PL", "CFS"]
    bs = ai.calls[0]
    assert bs.title == "Balance Sheet"
    assert [(r.label, r.heading, r.side) for r in bs.rows] == [
        ("Owners money", None, "liabilities"), ("Share capital", None, "liabilities"),
        ("(ii) Others", "(a) Trade payables", "liabilities"),
        ("Cash and bank balances", None, "assets")]
    assert bs.candidates == sorted(bs.candidates) and "ShareCapital" in bs.candidates
    assert "RevenueFromOperations" not in bs.candidates          # a flow
    assert all(not db.element(e)["abstract"] for e in bs.candidates)
    # rule 5: no figure (nor the client's CIN) is anywhere in what the AI gets
    sent = repr([(c.title, c.rows, c.candidates) for c in ai.calls])
    figures = [abs(v) for rows in (BS, PL, CFS) for row in rows for v in row[1:] if v]
    assert figures and not any(str(v) in sent for v in figures)
    assert all(set(vars(r)) == {"index", "label", "heading", "side"}
               for c in ai.calls for r in c.rows)


def test_an_element_outside_the_candidate_list_is_ignored(db, xlsx):
    """Rule 3: whatever a mapper returns, only an element from the list we
    sent can become a proposal."""
    ai = FakeMapper({"Owners money": "NotAnElementAtAll",
                     "Share capital": "RevenueFromOperations"})
    rows = process_filing(xlsx, db, statement_mapper=ai)
    for label in ("Owners money", "Share capital"):
        r = _row(rows, label)
        assert "ai" not in r.sources and r.proposed_element == r.sources["search"]


def test_a_mapped_statement_makes_no_per_caption_model_call(db, xlsx, monkeypatch):
    """With the AI on, one call per statement replaces ~80 per-caption calls;
    rows it covered are credited to it, so Review's 'AI could not be
    reached' banner (model == OFFLINE_MODEL) stays quiet."""
    from matcher.classify import Classifier
    called = []
    monkeypatch.setattr(Classifier, "_invoke_api",
                        lambda self, prompt, n: called.append(prompt) or {"choice": 0})
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-never-used")
    rows = process_filing(xlsx, db, statement_mapper=FakeMapper())
    assert called == []
    named = [r for r in rows if not r.is_unlabelled]
    # the AI answered "none fits" everywhere: no row is credited to it, and
    # none is marked offline either (the AI was reached)
    assert named and all(r.model is None for r in named)
    picked = _row(process_filing(xlsx, db, statement_mapper=FakeMapper(
        {"Share capital": "ShareCapital"})), "Share capital")
    assert picked.model == "fake-ai" and picked.prompt_hash == "h-BS"
    declined = _row(rows, "Owners money")           # the AI answered: none fits
    assert declined.proposed_element == declined.sources["search"]
    assert any("the AI found no element" in x for x in declined.reasons)
    assert declined.confidence != "green"


def test_a_failed_mapper_falls_back_and_marks_rows_offline(db, xlsx):
    ai = FakeMapper({"Owners money": "ShareCapital"}, status="failed")
    rows = process_filing(xlsx, db, statement_mapper=ai)
    assert len(ai.calls) == 3
    assert rows_to_dicts(rows) == rows_to_dicts(process_filing(xlsx, db))
    assert all(r.model == OFFLINE_MODEL for r in rows if not r.is_unlabelled)
    assert all("ai" not in r.sources for r in rows)


def test_one_failed_statement_does_not_take_the_others_down(db, xlsx):
    class BsDown(FakeMapper):
        def __call__(self, db, section, *a, **kw):
            self.status = "failed" if section == "BS" else "ok"
            return super().__call__(db, section, *a, **kw)
    rows = process_filing(xlsx, db, statement_mapper=BsDown(
        {"Owners money": "ShareCapital", "Total expenses": "Expenses"}))
    assert _row(rows, "Owners money").model == OFFLINE_MODEL
    assert "ai" not in _row(rows, "Owners money").sources
    total = _row(rows, "Total expenses")
    assert total.sources["ai"] == "Expenses" and total.model == "fake-ai"


# -------------------------------------------------------------- firm memory
def _confirm(root, db, cin, label, element, section="BS"):
    ClientMemory(cin, clients_root=str(root), db=db).confirm(
        label, element, confirmed_by="cs", section=section)


def test_firm_memory_is_what_other_clients_all_confirmed(db, xlsx, tmp_path):
    _confirm(tmp_path, db, OTHER, "Owners' Money", "ShareCapital")
    mem = ClientMemory(CIN, clients_root=str(tmp_path), db=db)
    r = _row(process_filing(xlsx, db, mem), "Owners money")
    assert r.proposed_element == "ShareCapital" and r.confidence == "amber"
    assert r.sources["firm"] == {"element": "ShareCapital", "clients": 1}
    assert any("1 other client filed this caption as ShareCapital" in x
               for x in r.reasons)
    assert not r.from_memory                        # a proposal, not a replay
    # one other client is not yet a second opinion, even with the AI agreeing
    ai = FakeMapper({"Owners money": "ShareCapital"})
    assert _row(process_filing(xlsx, db, mem, statement_mapper=ai),
                "Owners money").confidence == "amber"
    # two clients who each confirmed it by hand are; a third that disagrees
    # silences the source
    _confirm(tmp_path, db, THIRD, "Owners money", "ShareCapital")
    r = _row(process_filing(xlsx, db, mem), "Owners money")
    assert r.sources["firm"] == {"element": "ShareCapital", "clients": 2}
    assert _row(process_filing(xlsx, db, mem, statement_mapper=ai),
                "Owners money").confidence == "green"
    _confirm(tmp_path, db, THIRD, "Owners money", "ReservesAndSurplus")
    r = _row(process_filing(xlsx, db, mem), "Owners money")
    assert "firm" not in r.sources and r.proposed_element == r.sources["search"]
    assert not (tmp_path / CIN).exists()            # reading wrote nothing


def test_firm_memory_skips_what_is_not_another_clients_decision(db, tmp_path):
    _confirm(tmp_path, db, CIN, "Own caption", "ShareCapital")          # this client
    _confirm(tmp_path, db, OTHER, "Old caption", "ShareCapital", section=None)  # legacy
    _confirm(tmp_path, db, OTHER, "TOTAL · BS row 45", "Assets")        # positional
    _confirm(tmp_path, db, OTHER, "Sales", "RevenueFromOperations")     # can't sit on a BS row
    _confirm(tmp_path, db, OTHER, "Debtors", "TradeReceivables")
    _confirm(tmp_path, db, OTHER, "Dropped line", "ShareCapital")
    # confirmed unread by "Confirm all green": the model's own pick, not a CS's
    ClientMemory(OTHER, clients_root=str(tmp_path), db=db).confirm(
        "Bulk line", "ShareCapital", confirmed_by="cs", section="BS", source="matcher")
    ClientMemory(OTHER, clients_root=str(tmp_path), db=db).exclude(
        "Dropped line", confirmed_by="cs", section="BS")
    (tmp_path / THIRD).mkdir()
    (tmp_path / THIRD / "mappings.json").write_text("{not json")        # unreadable
    firm = FirmMemory(str(tmp_path), db, skip_cin=CIN)
    for label in ("Own caption", "Old caption", "TOTAL · BS row 45", "TOTAL",
                  "Sales", "Dropped line", "Bulk line", "Never seen"):
        assert firm.lookup(label, "BS") is None, label
    assert firm.lookup("debtors", "BS") == ("TradeReceivables", 1)
    assert firm.lookup("Debtors", "BS", "assets") == ("TradeReceivables", 1)
    assert firm.lookup("Debtors", "BS", "liabilities") is None          # wrong side
    assert firm.lookup("Debtors", "CFS") is None                        # other statement
    assert FirmMemory(str(tmp_path), db).lookup("Own caption", "BS") == ("ShareCapital", 1)
    assert FirmMemory(str(tmp_path / "missing"), db).lookup("Debtors", "BS") is None


def test_own_confirmed_memory_still_outranks_every_source(db, xlsx, tmp_path):
    _confirm(tmp_path, db, CIN, "Owners money", "ReservesAndSurplus")
    _confirm(tmp_path, db, OTHER, "Owners money", "ShareCapital")
    mem = ClientMemory(CIN, clients_root=str(tmp_path), db=db)
    ai = FakeMapper({"Owners money": "ShareCapital"})
    r = _row(process_filing(xlsx, db, mem, statement_mapper=ai,
                            prior_map={6543210: {"ShareCapital"}}), "Owners money")
    assert r.proposed_element == "ReservesAndSurplus" and r.from_memory
    assert r.confidence == "green" and r.model is None
    assert {"ReservesAndSurplus", "ShareCapital"} <= _elements(r)


# ------------------------------------------------------- data for the UI
def test_sources_round_trip_through_review_json(db, xlsx, tmp_path):
    _confirm(tmp_path, db, OTHER, "Owners money", "ShareCapital")
    mem = ClientMemory(CIN, clients_root=str(tmp_path), db=db)
    ai = FakeMapper({"Owners money": "ReservesAndSurplus"})
    rows = process_filing(xlsx, db, mem, statement_mapper=ai,
                          prior_map={6543210: {"ShareCapital"}})
    back = json.loads(json.dumps(rows_to_dicts(rows)))
    d = next(r for r in back if r["label"] == "Owners money")
    assert d["sources"] == {"last_year": ["ShareCapital"], "ai": "ReservesAndSurplus",
                            "firm": {"element": "ShareCapital", "clients": 1},
                            "search": _row(rows, "Owners money").sources["search"]}
    # last year's filing and one other client say ShareCapital, the AI says
    # otherwise: sources disagree, so the CS decides
    assert d["confidence"] == "amber"
    assert all(isinstance(r["sources"], dict) for r in back)
    # a row cached before this field existed still loads with the default
    assert ReviewRow("x", "BS", None, None, "", None, "red").sources == {}


def test_wired_to_the_real_statement_mapper_offline(db, xlsx):
    """End to end through matcher.statement_map.map_statement, its offline
    decide_fn seam standing in for the model: the model answers 'row n ->
    candidate index', we get the element back on the right review row."""
    import re
    from functools import partial
    statement_map = pytest.importorskip("matcher.statement_map")
    prompts = []

    def decide(prompt):
        prompts.append(prompt)
        index = {m[2]: int(m[1]) for m in re.finditer(r"^\[(\d+)\] (\w+)", prompt, re.M)}
        rows = re.findall(r"^row (\d+): (.*)$", prompt, re.M)
        return {"choices": [{"row": int(n), "choice": index["ShareCapital"]
                             if text.endswith("Owners money") else None}
                            for n, text in rows]}
    rows = process_filing(xlsx, db, prior_map={6543210: {"ShareCapital"}},
                          statement_mapper=partial(statement_map.map_statement,
                                                   decide_fn=decide))
    r = _row(rows, "Owners money")
    assert r.sources["ai"] == "ShareCapital" and r.confidence == "green"
    assert r.model and r.model != OFFLINE_MODEL and len(r.prompt_hash) == 64
    assert len(prompts) == 3
    figures = [str(abs(v)) for rows_ in (BS, PL, CFS) for row in rows_ for v in row[1:] if v]
    assert not any(f in p for f in figures for p in prompts)     # rule 5
