"""Tests for the wizard pipeline services (app/services.py) + app DB."""

import os
from decimal import Decimal

import pytest

from app import db as appdb
from app.services import (process_filing, confirm_mapping,
                          generate_from_instance, preview_html, make_matcher)
from matcher.memory import ClientMemory
from tests.regression.diff_instances import diff_instances

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CIN = "U51909KA2021PTC153732"
FY = "2024-25"
XLSX = os.path.join(REPO_ROOT, "data", "clients", CIN, "filings", FY,
                    "source", "Syeds Modern rice mill Final FS FY 24-25 V7.xlsx")
GOLDEN = os.path.join(REPO_ROOT, "data", "golden",
                      "Syeds Modern Rice Mills Financials310325.xml")


# ---------------------------------------------------------------- app DB
def test_app_db_clients_filings_audit(tmp_path):
    con = appdb.connect(str(tmp_path / "app.db"))
    appdb.init_db(con)
    appdb.upsert_client(con, CIN, "Syeds Modern Rice Mills", "C&I")
    assert appdb.get_client(con, CIN)["name"].startswith("Syeds")
    f = appdb.start_filing(con, CIN, FY)
    assert f["status"] == "started"
    appdb.log_audit(con, CIN, FY, "confirm", label="Share capital",
                    element="ShareCapital", source="manual", confirmed_by="laxman")
    log = appdb.audit_for(con, CIN, FY)
    assert len(log) == 1 and log[0]["element"] == "ShareCapital"


def test_filing_status_follows_generated_xml_on_disk(tmp_path):
    """Seen 7 Dec: Syeds 2025-26 said 'generated' with no generated.xml (its
    workbook is the 2024-25 one), and Skynet 2024-25 had a file but said
    'processed'. Startup reconciles the status with the file on disk."""
    root = str(tmp_path / "clients")
    con = appdb.connect(str(tmp_path / "app.db"))
    appdb.init_db(con)
    appdb.start_filing(con, CIN, FY)
    appdb.set_filing_status(con, CIN, FY, "generated")
    assert appdb.reconcile_generated(con, root) == 1
    assert con.execute("SELECT status FROM filings WHERE cin=? AND fy=?",
                       (CIN, FY)).fetchone()["status"] == "has_errors"
    d = appdb.filing_dir(root, CIN, FY)
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "generated.xml"), "wb") as fh:
        fh.write(b"<xbrl/>")
    assert appdb.reconcile_generated(con, root) == 1
    assert con.execute("SELECT status FROM filings WHERE cin=? AND fy=?",
                       (CIN, FY)).fetchone()["status"] == "generated"
    assert appdb.reconcile_generated(con, root) == 0     # already consistent


# ---------------------------------------------------------------- process
@pytest.fixture(scope="module")
def rows(db):
    return process_filing(XLSX, db)


def test_process_filing_returns_review_rows(rows):
    assert len(rows) > 20
    sections = {r.section for r in rows}
    assert {"BS", "PL", "CFS"} <= sections
    # statement ordering: all BS rows before PL before CFS, then the notes
    # that break a statement line down (app/note_lines.py)
    order = [r.section for r in rows]
    assert order == sorted(order, key=lambda s: {"BS": 0, "PL": 1, "CFS": 2}.get(s, 3))


def test_review_rows_have_confidence_and_candidates(rows, db):
    for r in rows:
        assert r.confidence in {"green", "amber", "red"}
        assert "!" in r.source              # e.g. "BS!E13"
        if r.proposed_element:
            assert db.element(r.proposed_element) is not None
            assert r.candidates                      # constrained dropdown
            for c in r.candidates:
                assert db.element(c["element"]) is not None


def test_share_capital_row_proposes_sharecapital(rows):
    sc = next((r for r in rows if r.section == "BS"
               and "share capital" in r.label.lower()), None)
    assert sc is not None
    cand_elements = {c["element"] for c in sc.candidates}
    assert "ShareCapital" in cand_elements      # present in the constrained list


# ---------------------------------------------------------------- confirm
def test_confirm_persists_to_memory_and_audit(tmp_path, db):
    con = appdb.connect(str(tmp_path / "app.db"))
    appdb.init_db(con)
    mem = ClientMemory(CIN, clients_root=str(tmp_path / "clients"), db=db)
    confirm_mapping(mem, "Share capital", "ShareCapital", confirmed_by="laxman",
                    source="manual", confidence="green", app_con=con,
                    cin=CIN, fy=FY)
    # memory persisted
    mem2 = ClientMemory(CIN, clients_root=str(tmp_path / "clients"), db=db)
    assert mem2.element_for("Share capital") == "ShareCapital"
    # audit row with provenance
    log = appdb.audit_for(con, CIN, FY)
    assert log and log[0]["confirmed_by"] == "laxman"
    assert log[0]["confidence"] == "green"


# ---------------------------------------------------------------- generate
def test_generate_from_instance_clean_and_round_trips(db, tmp_path):
    out = generate_from_instance(GOLDEN, db)
    assert out["report"].is_clean, out["report"].summary()
    assert out["fact_count"] > 1500
    p = tmp_path / "regen.xml"
    p.write_bytes(out["xml"])
    assert diff_instances(GOLDEN, str(p)).clean


def test_preview_html(rows):
    html = preview_html(rows)
    assert "Balance Sheet" in html and "<table>" in html


def test_preview_html_escapes_untrusted_workbook_labels():
    """A preview page prints workbook labels: they must never inject markup."""
    from app.services import preview_html
    html = preview_html([{"label": "<script>alert(1)</script>",
                          "section": "BS", "proposed_element": "ShareCapital",
                          "cy_value": "1", "py_value": "2"}])
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;" in html


def test_returning_client_reuses_last_year_mapping(tmp_path, db):
    """Year 2: a mapping the CS confirmed in a prior filing is reused
    deterministically (no matcher), surfaced as 'reused', and still editable."""
    base = process_filing(XLSX, db)
    sc = next(r for r in base if r.section == "BS"
              and "share capital" in r.label.lower())
    assert sc.from_memory is False                      # year 1: nothing reused
    # year 1 confirmation lands in this client's memory
    mem = ClientMemory(CIN, clients_root=str(tmp_path / "clients"), db=db)
    mem.confirm(sc.label, "ShareCapital", confirmed_by="laxman", section="BS")
    # year 2: the same line resolves straight from memory
    rows = process_filing(XLSX, db, mem)
    r2 = next(r for r in rows if r.label == sc.label)
    assert r2.from_memory is True
    assert r2.proposed_element == "ShareCapital"
    assert r2.confidence == "green"
    assert r2.candidates                                # dropdown still populated
    assert any(c["element"] == "ShareCapital" for c in r2.candidates)
    assert "last filing" in r2.hint.lower()
    # untouched lines are not falsely flagged as reused
    other = next(r for r in rows if r.label != sc.label and not r.is_unlabelled)
    assert other.from_memory is False


def test_related_party_and_product_dimensional_facts(db):
    """Related-party (typed CategoriesOfRelatedParties) and product/segment
    (typed TypesOfPrincipalProductOrServices) schedules reconcile to golden."""
    import json
    from engine.profile import dimensional_facts
    from app.services import reporting_period_from_fy
    prof = json.load(open(os.path.join(REPO_ROOT, "data", "clients", CIN,
                                        "profile.json")))
    contexts, facts = dimensional_facts(prof, db, reporting_period_from_fy(FY))
    names = [f.value for f in facts if f.element == "NameOfRelatedParty"]
    # one row per related party the CS has saved (the client's list grows)
    assert len(names) == len(prof["related_parties"])
    assert "Ihsan Agro Mills Private Limited" in names
    assert any(f.element == "TurnoverOfProductOrServiceCategory"
               and f.value == "2448621000" for f in facts)
    # directors still emit (generalised axis-prefix didn't regress them)
    assert any(f.element == "FirstNameOfDirector" for f in facts)


def test_note_textblock_facts_reconcile(db):
    """Note explanatory textblocks (accounting policies, EPS, income tax, …)
    emit from profile['note_textblocks']; empty profile -> none."""
    import json
    from engine.profile import note_textblock_facts
    prof = json.load(open(os.path.join(REPO_ROOT, "data", "clients", CIN,
                                        "profile.json")))
    els = {f.element for f in note_textblock_facts(prof, db)}
    assert "DisclosureOfEarningsPerShareExplanatoryTextBlock" in els
    assert "DisclosureOfAccountingPoliciesExplanatoryTextBlock" in els
    assert len(els) >= 10
    assert note_textblock_facts({}, db) == []


def test_trade_receivables_facts_reconcile(db):
    """Trade-receivables security classification (gross/total under
    UnsecuredConsideredGood + due-by zeros + entity gross) reconciles."""
    import json
    from engine.profile import trade_receivables_facts
    from app.services import reporting_period_from_fy
    prof = json.load(open(os.path.join(REPO_ROOT, "data", "clients", CIN,
                                        "profile.json")))
    contexts, facts = trade_receivables_facts(prof, db, reporting_period_from_fy(FY))
    cy = [f.value for f in facts if f.element == "TradeReceivables"
          and f.context_id.endswith("I_CY")]
    assert cy and cy[0] == "372018000"
    assert all(f.value == "0" for f in facts
               if f.element == "TradeReceivablesDueByDirectors")
    assert trade_receivables_facts({}, db, reporting_period_from_fy(FY)) == ([], [])


def test_caro_disclosure_facts_reconcile(db):
    """CARO clause disclosures (under AuditorsQualifications axis with the
    clause's remark member) reconcile to golden."""
    import json
    from engine.profile import caro_disclosure_facts
    from app.services import reporting_period_from_fy
    prof = json.load(open(os.path.join(REPO_ROOT, "data", "clients", CIN,
                                        "profile.json")))
    contexts, facts = caro_disclosure_facts(prof, db, reporting_period_from_fy(FY))
    assert len(facts) == 18
    by = {f.element: f.value for f in facts}
    assert "Nidhi" in by["DisclosureInAuditorsReportRelatingToNidhiCompany"]
    # empty profile -> no CARO facts (CS judgment, not defaulted)
    assert caro_disclosure_facts({}, db, reporting_period_from_fy(FY)) == ([], [])


def test_shareholder_facts_reconcile(db):
    """>5% shareholders schedule (explicit ClassesOfShareCapital ×
    NameOfShareholder) reconciles to golden — name/PAN/country (duration) +
    holding % (instant) per shareholder."""
    import json
    from engine.profile import shareholder_facts
    from app.services import reporting_period_from_fy
    prof = json.load(open(os.path.join(REPO_ROOT, "data", "clients", CIN,
                                        "profile.json")))
    contexts, facts = shareholder_facts(prof, db, reporting_period_from_fy(FY))
    names = [f.value for f in facts if f.element == "NameOfShareholder"]
    assert set(names) == {"Syed Hidayath Ulla", "Yasmeen Taj"}
    assert all(f.value == "0.5" for f in facts
               if f.element == "PercentageOfShareholdingInCompany")


def test_nilable_monetary_facts_investments(db):
    """Nil-able disclosures are filed only when KNOWN (audit: a 0 was filed
    for a client holding 3,975,380 of investments)."""
    from engine.profile import nilable_monetary_facts

    def by(facts):
        return {(f.element, f.context_id): f.value for f in facts}
    facts, unknown = nilable_monetary_facts({}, db)          # nothing known
    assert facts == [] and "NoncurrentInvestments" in unknown

    # every BS line confirmed, none is investments -> the company has none
    facts, unknown = nilable_monetary_facts({}, db, filed={}, bs_complete=True)
    assert by(facts)[("NoncurrentInvestments", "I_CY")] == "0"
    assert by(facts)[("AggregateAmountOfQuotedNoncurrentInvestments", "I_PY")] == "0"
    assert unknown == []

    # investments filed by the statements: left to them, breakdown unknown
    filed = {("NoncurrentInvestments", "I_CY"): "3975000",
             ("NoncurrentInvestments", "I_PY"): "18804000"}
    facts, unknown = nilable_monetary_facts({}, db, filed=filed, bs_complete=True)
    assert ("NoncurrentInvestments", "I_CY") not in by(facts)
    assert "AggregateAmountOfQuotedNoncurrentInvestments" in unknown
    assert by(facts)[("AggregateAmountOfQuotedCurrentInvestments", "I_CY")] == "0"

    # a total the statements file as 0 for both years makes its breakdown 0
    zero = {("NoncurrentInvestments", "I_CY"): "0", ("NoncurrentInvestments", "I_PY"): "0"}
    facts, _ = nilable_monetary_facts({}, db, filed=zero)
    assert by(facts)[("MarketValueOfQuotedNoncurrentInvestments", "I_CY")] == "0"

    # the CS's explicit answer is honoured and '000-rounded
    facts, _ = nilable_monetary_facts({"nil_values": {"NoncurrentInvestments": 1234567}}, db)
    assert by(facts)[("NoncurrentInvestments", "I_CY")] == "1235000"


def test_disclosure_facts_sourced_from_profile_not_defaulted(db):
    """The disclosure tail (CARO/CSR/related-party booleans, enums, dates) is
    built from profile['disclosures'] — CS judgment, never defaulted in code."""
    import json
    from engine.profile import disclosure_facts
    prof = json.load(open(os.path.join(REPO_ROOT, "data", "clients", CIN,
                                        "profile.json")))
    by = {f.element: f.value for f in disclosure_facts(prof, db)}
    assert by["WhetherCompaniesAuditorsReportOrderIsApplicableOnCompany"] == "true"
    assert by["WhetherProvisionsOfCorporateSocialResponsibilityAreApplicableOnCompany"] == "false"
    assert by["WhetherThereAreAnyRelatedPartyTransactionsDuringYear"] == "true"
    assert by["TypeOfCashFlowStatement"] == "Indirect Method"
    # an unanswered profile yields NO disclosure facts (omitted, not defaulted)
    assert disclosure_facts({"disclosures": {}}, db) == []
    assert disclosure_facts({}, db) == []


def test_forward_generation_carries_disclosure_tail(db):
    """A new-client forward build emits the entity-level disclosure facts from
    the client's profile (here Syed's real answers)."""
    from matcher.memory import ClientMemory
    from app.services import generate_from_confirmed
    from lxml import etree
    mem = ClientMemory(CIN, clients_root=os.path.join(REPO_ROOT, "data",
                                                       "clients"), db=db)
    out = generate_from_confirmed(XLSX, FY, CIN, mem, db)
    root = etree.fromstring(out["xml"])
    def _vals(local):
        return [el.text for el in root.iter()
                if isinstance(el.tag, str) and el.tag.endswith("}" + local)]
    assert "true" in _vals("WhetherCompaniesAuditorsReportOrderIsApplicableOnCompany")
    assert "false" in _vals("WhetherProvisionsOfCorporateSocialResponsibilityAreApplicableOnCompany")
    assert "Indirect Method" in _vals("TypeOfCashFlowStatement")


def test_note_schedule_summary_captures_notes(db):
    """The review's 'notes captured' view surfaces the note-sheet figures the
    generator will emit, each with a source cell and its class member."""
    from app.services import note_schedule_summary
    secs = note_schedule_summary(XLSX, db)
    titles = {s["title"] for s in secs}
    assert "Share capital" in titles
    assert any("Property" in t for t in titles)
    for s in secs:                                  # every row is traceable
        for r in s["rows"]:
            assert r["source"]
    ppe = next(s for s in secs if "Property" in s["title"])
    assert any(r["member"] == "FactoryEquipmentsMember" for r in ppe["rows"])   # the lowest class it names


def test_search_elements_constrained_to_taxonomy(db):
    """Free-text search returns only real taxonomy elements (Guardrail 3)."""
    from app.services import search_elements
    res = search_elements(db, "trade payables", limit=5)
    assert res and all(db.element(r["element"]) is not None for r in res)
    assert any(r["element"] == "TradePayables" for r in res)
    assert search_elements(db, "x") == []           # below min length


def test_detect_scale_hint_flags_declared_thousands(db):
    """The golden workbook's headers declare '000; detection surfaces it so the
    CS verifies the scale (figures are filed as-is, in absolute rupees)."""
    from app.services import detect_scale_hint
    hint = detect_scale_hint(XLSX)
    assert hint is not None
    assert hint["factor"] == 1000
    assert "000" in hint["phrase"] or "thousand" in hint["phrase"].lower()


def test_bulk_confirm_section(tmp_path, db):
    from app.services import bulk_confirm_section
    con = appdb.connect(str(tmp_path / "app.db")); appdb.init_db(con)
    mem = ClientMemory(CIN, clients_root=str(tmp_path / "clients"), db=db)
    rows = [
        {"section": "BS", "label": "Share capital",
         "proposed_element": "ShareCapital", "confidence": "green"},
        {"section": "BS", "label": "Reserves and surplus",
         "proposed_element": "ReservesAndSurplus", "confidence": "amber"},
        {"section": "PL", "label": "Revenue from operations",
         "proposed_element": "RevenueFromOperations", "confidence": "green"},
        {"section": "BS", "label": "an unnamed total",
         "proposed_element": None, "confidence": "red"},
    ]
    n = bulk_confirm_section(mem, rows, "BS", confirmed_by="laxman",
                             app_con=con, cin=CIN, fy=FY)
    assert n == 1                                  # greens only
    assert mem.element_for("Share capital", "BS") == "ShareCapital"
    assert mem.element_for("Reserves and surplus", "BS") is None   # amber: per row
    assert mem.element_for("Revenue from operations", "PL") is None   # PL untouched
    assert len([e for e in appdb.audit_for(con, CIN, FY)
                if e["action"] == "confirm"]) == 1


# ---------------------------------------------------------------- footnotes
def _ltb_confirmed_memory(tmp_path, db):
    """A memory holding only the CS confirmation these tests need (the
    balance-sheet Long-term borrowings row) — never the real client's
    mutable mappings."""
    from app.services import review_labels
    from extraction.excel import extract_statements
    items = extract_statements(XLSX).with_values()
    lab = next(l for li, l in zip(items, review_labels(items))
               if li.section == "BS" and "long-term borrowings" in li.label.lower())
    mem = ClientMemory(CIN, clients_root=str(tmp_path), db=db)
    mem.confirm(lab, "LongTermBorrowings", source="manual", confirmed_by="test",
                section="BS")
    return mem


def test_borrowings_footnote_attached_with_tie_out(tmp_path, db):
    """Forward build attaches the Long-term borrowings sub-ledger breakup as an
    XHTML footnote to the primary LongTermBorrowings fact, tie-out enforced:
    the fact value == '000-rounded sum of the note lines, Total in the footnote
    matches, and the instance carries the footnote link."""
    from app.services import generate_from_confirmed
    mem = _ltb_confirmed_memory(tmp_path, db)
    out = generate_from_confirmed(XLSX, FY, CIN, mem, db)
    ltb = [f for f in out["facts"]
           if f.element == "LongTermBorrowings" and f.footnote]
    assert ltb, "no LongTermBorrowings fact carries a footnote"
    cy = next(f for f in ltb if f.context_id.endswith("_CY"))
    assert cy.value == "648626000"
    assert "Loan from Directors" in cy.footnote and "APEX" in cy.footnote
    assert "64,86,26,000" in cy.footnote        # Total ties to the fact value
    assert b"footnoteArc" in out["xml"]
    # MCA's footnote schema allows only <td> in a row: a <th> header cell is
    # rejected outright (Syeds 2024-25, V5.1 errors 29-30)
    assert "<th>" not in cy.footnote and "<td>Particulars</td>" in cy.footnote


def test_borrowings_footnote_negative_tie_out(tmp_path, db, monkeypatch):
    """If the breakup does NOT reconcile to the emitted fact, no footnote is
    attached — a wrong breakup is never emitted."""
    from app.services import generate_from_confirmed
    from extraction.notes import extract_note_lines, NoteLine
    real = extract_note_lines(XLSX, "Long-term borrowings")
    assert real
    tampered = [NoteLine(real[0].label, real[0].value + Decimal(1000000),
                         real[0].source,
                         py_value=(real[0].py_value or Decimal(0)) + Decimal(1000000))
                ] + real[1:]
    monkeypatch.setattr("extraction.notes.extract_note_lines",
                        lambda xlsx, title: tampered)
    mem = _ltb_confirmed_memory(tmp_path, db)
    out = generate_from_confirmed(XLSX, FY, CIN, mem, db)
    ltb = [f for f in out["facts"] if f.element == "LongTermBorrowings"]
    assert ltb and all(f.footnote is None for f in ltb)       # fact, no footnote


def test_confirmed_unnamed_total_reaches_the_filing(tmp_path, db):
    """Review shows an unlabelled subtotal as '(unnamed total · BS row N)'; once
    the CS confirms it, generation must emit it (it used to look the row up by
    its blank label and silently drop the confirmation)."""
    from app.services import generate_from_confirmed, review_label
    from extraction.excel import extract_statements
    li = next(i for i in extract_statements(XLSX).with_values()
              if not (i.label and i.label.strip()) and i.section == "BS")
    mem = ClientMemory(CIN, clients_root=str(tmp_path), db=db)
    mem.confirm(review_label(li), "ShareholdersFunds", confirmed_by="t", section="BS")
    out = generate_from_confirmed(XLSX, FY, CIN, mem, db)
    assert any(f.element == "ShareholdersFunds" for f in out["facts"])


def test_offline_decisions_are_never_credited_to_the_ai(db):
    """No key / breaker open: provenance says offline-top1, not the model."""
    from matcher.classify import OFFLINE_MODEL
    m = make_matcher(db).match("Share capital")
    assert m.provenance.get("model") == OFFLINE_MODEL


def test_element_fits_row_is_type_and_period_safe(db):
    """An amount may only be confirmed under an amount element of the
    statement's period type (BS balances instant, P&L flows duration)."""
    from app.services import element_fits_row
    assert element_fits_row(db, "ShareCapital", "BS") is None
    assert element_fits_row(db, "RevenueFromOperations", "PL") is None
    assert element_fits_row(db, "DateOfBoardMeetingWhenFinalAccountsWereApproved", "BS")
    assert element_fits_row(db, "RevenueFromOperations", "BS")      # flow on BS
    assert element_fits_row(db, "ShareCapital", "PL")               # balance on P&L
    assert element_fits_row(db, "CashAndCashEquivalents", "CFS") is None


def test_element_fits_row_keeps_note_elements_off_statement_rows(db):
    """Audit (24 Oct): schema-valid but wrong tags filed silently — a note or
    disclosure element on a statement line, or a balance on a cash-flow
    movement. A row may carry its statement's own elements (statement_elrs in
    validator_rules.json) and anything that sums into them."""
    from app.services import element_fits_row, statement_family
    # what the MCA-accepted filings carry for statement lines still fits
    for el, sec in [("EmployeeBenefitExpense", "PL"), ("OtherIncome", "PL"),
                    ("ExceptionalItemsBeforeTax", "PL"),
                    ("BasicEarningPerEquityShare", "PL"),
                    ("TradeReceivables", "BS"), ("ReservesAndSurplus", "BS"),
                    ("CashAndCashEquivalents", "CFS"), ("CashOnHand", "CFS"),
                    ("ProfitBeforeExtraordinaryItemsAndTax", "CFS"),
                    ("AdjustmentsForProvisions", "CFS")]:
        assert element_fits_row(db, el, sec) is None, (el, sec)
    # the audit's silent wrongs no longer fit
    for el, sec in [("PostemploymentBenefitExpenseDefinedBenefitPlans", "PL"),
                    ("BasicWeightedAverageShares", "PL"),
                    ("TotalAssetsOfSubsidiary", "BS"),
                    ("DepositsRemainedUnpaidOrUnclaimedAtEndOfYear", "CFS"),
                    ("TransferToGeneralReserve", "CFS"),
                    ("ProvisionUsedOtherProvisions", "CFS"),
                    ("TradePayables", "CFS"),            # a balance, not a movement
                    ("AdjustmentsToReconcileNumeratorToCalculateBasicEarningPerShare"
                     "ToNetProfitOrLossAsPerStatementOfProfitOrLoss", "CFS")]:
        why = element_fits_row(db, el, sec)
        assert why and "note or another statement" in why, (el, sec)
    assert statement_family(db, "NOTES") is None     # unconfigured: no restriction


def test_cash_flow_rows_refuse_pnl_lines_re_presented_by_the_notes_elr(db):
    """Skynet 2024-25 CFS (16 Nov): Other Income, InterestIncome and
    MiscellaneousOtherNonoperatingIncome had been confirmed onto cash-flow
    rows because the notes cash-flow ELR re-presents them. The cash flow's
    calculation tree borrows the P&L's, so its family is its own presented
    movement lines (plus the cash components and taxes paid the MCA-accepted
    filings file there) — not every P&L line that sums into profit."""
    from app.services import element_fits_row, statement_family
    for el in ("InterestIncome", "MiscellaneousOtherNonoperatingIncome",
               "OtherIncome", "ProfitBeforeTax", "DepreciationExpense",
               "NoncurrentInvestments", "TradePayables"):
        why = element_fits_row(db, el, "CFS")
        assert why and "note or another statement" in why, el
    for el in ("CashAndCashEquivalents", "CashOnHand", "BalanceWithBanks",
               "IncomeTaxesPaidRefund", "Others",
               "ProfitBeforeExtraordinaryItemsAndTax",
               "OtherAdjustmentsToReconcileProfitLoss",
               "OtherInflowsOutflowsOfCashClassifiedAsInvestingActivities"):
        assert element_fits_row(db, el, "CFS") is None, el
    family = statement_family(db, "CFS")
    assert "InterestIncome" not in family and "CashAndCashEquivalents" in family


def test_mandatory_statement_totals_fit_their_statement(db):
    """The family rule never refuses a mandatory statement total."""
    from app.services import element_fits_row
    from validators import DEFAULT_RULES
    from validators.util import load_rules
    for el in load_rules(DEFAULT_RULES, db)["mandatory_always"]:
        e = db.element(el)
        if e["data_type"] != "monetaryItemType":
            continue
        sec = "BS" if e["period_type"] == "instant" else "PL"
        assert element_fits_row(db, el, sec) is None, el


def test_bare_others_bucket_is_filed_under_its_heading(db):
    """Audit (24 Oct): Syeds '(ii) Others' (48,698,000, under '(a) Trade
    payables') filed under the bare `Others` element — a DEBIT asset bucket no
    accepted filing uses. A generic bucket now takes the heading's element, and
    a debit element can never sit on the liabilities side."""
    from app.services import (statement_items, review_labels, propose_for_line,
                              make_matcher, element_fits_row, is_generic_bucket)
    items = statement_items(XLSX, db)
    labels = review_labels(items)
    matcher = make_matcher(db, None)
    li = next(l for l in items if l.section == "BS" and is_generic_bucket(l.label))
    assert li.heading and "payable" in li.heading.lower()
    m, level, reasons = propose_for_line(matcher, db, li, "x")
    assert m is not None and level == "amber"
    assert m.element == "TradePayables" and m.element != "Others"
    assert element_fits_row(db, m.element, "BS", li.side) is None
    assert any("heading" in r for r in reasons)
    assert element_fits_row(db, "Others", "BS", "liabilities")   # wrong side
    assert db.element("Others")["balance"] == "debit"


def test_generic_bucket_without_a_heading_is_never_guessed(db):
    """A bare 'Others' with no heading above it is subjective — it must be a
    deliberate pick, not a proposal (fail closed)."""
    from app.services import propose_for_line, make_matcher
    from extraction.model import LineItem
    li = LineItem(label="Others", section="PL", cy_value=Decimal(1))
    m, level, _ = propose_for_line(make_matcher(db, None), db, li, "Others")
    assert m is None and level == "red"


def test_duplicate_printed_labels_get_distinct_review_keys(db):
    """The two balance-sheet 'TOTAL' rows must be confirmable separately (one
    is Equity & liabilities, the other Assets)."""
    from app.services import review_labels
    from extraction.excel import extract_statements
    items = extract_statements(XLSX).with_values()
    labels = review_labels(items)
    totals = [l for li, l in zip(items, labels)
              if li.section == "BS" and li.label.strip().upper() == "TOTAL"]
    assert len(totals) == 2 and len(set(totals)) == 2
    assert len(labels) == len(set((li.section, l) for li, l in zip(items, labels)))


def test_generation_applies_the_filings_own_rounding_level(tmp_path, db):
    """HPL files actual rupees, Syeds thousands: the same workbook generated
    at two levels must file the value the level implies (and the decimals the
    accepted filings carry — '-1' at '000, '2' at Actual)."""
    from matcher.memory import ClientMemory
    from app.services import generate_from_confirmed, review_labels
    from extraction.excel import extract_statements
    import json
    items = extract_statements(XLSX).with_values()
    lab = next(l for li, l in zip(items, review_labels(items))
               if li.section == "BS" and "long-term borrowings" in li.label.lower())
    cases = [("Thousands", "648626000", "-1"),
             ("Actual", "648626099.66", "2")]
    for level, value, decimals in cases:
        mem = ClientMemory(CIN, clients_root=str(tmp_path / level), db=db)
        mem.confirm(lab, "LongTermBorrowings", source="manual",
                    confirmed_by="test", section="BS")
        with open(os.path.join(mem.dir, "profile.json"), "w",
                  encoding="utf-8") as f:
            json.dump({"level_of_rounding": level}, f)
        out = generate_from_confirmed(XLSX, FY, CIN, mem, db)
        fact = next(f for f in out["facts"]
                    if f.element == "LongTermBorrowings"
                    and f.context_id.endswith("_CY"))
        assert str(fact.value) == value, level
        assert str(fact.decimals) == decimals, level
        assert level.encode() in out["xml"]


def test_opening_balance_row_says_where_it_files(rows):
    row = next(r for r in rows if r.section == "CFS"
               and "beginning of period" in r.label.lower())
    assert row.proposed_element == "CashAndCashEquivalents"
    assert "last year-end" in row.hint


def test_cash_flow_opening_balance_files_in_the_prior_year_context(tmp_path, db):
    """Audit (24 Oct): the cash-flow opening row's 'current year' figure is the
    PRIOR year-end balance; it must file at the previous 31 March (I_PY), not
    this year's. The closing row's prior-year column is that same instant, so
    exactly one fact is emitted. The year-before-window column is not filed."""
    from app.services import (generate_from_confirmed, statement_items,
                              review_labels)
    items = statement_items(XLSX, db)
    labels = review_labels(items)
    mem = ClientMemory(CIN, clients_root=str(tmp_path / "clients"), db=db)
    confirmed = 0
    for li, lab in zip(items, labels):
        low = li.label.lower()
        if (li.section == "CFS" and "cash and cash equivalents" in low
                and ("beginning" in low or "end" in low)):
            mem.confirm(lab, "CashAndCashEquivalents", source="manual",
                        confirmed_by="test", section="CFS")
            confirmed += 1
    assert confirmed == 2, "the Syeds cash-flow opening/closing rows"
    out = generate_from_confirmed(XLSX, FY, CIN, mem, db)
    cash = [(f.context_id, str(f.value)) for f in out["facts"]
            if f.element == "CashAndCashEquivalents"]
    assert ("I_PY", "8538000") in cash          # opening = last 31 March
    assert ("I_CY", "26636000") in cash         # closing = this 31 March
    assert ("I_CY", "8538000") not in cash      # not this year's balance
    assert [c for c, _ in cash].count("I_PY") == 1   # deduped closing PY
    assert not any(c == "I_PPY" for c, _ in cash)


def test_reporting_period_supports_year_ends_other_than_march():
    """The Indian FY is the default, but a client whose year closes on another
    date (calendar year, June year end) files the right periods."""
    from datetime import date
    from app.services import reporting_period_from_fy
    rp = reporting_period_from_fy("2024-25")
    assert (rp.cy_start, rp.cy_end) == (date(2024, 4, 1), date(2025, 3, 31))
    rp = reporting_period_from_fy("2024-25", "12-31")
    assert (rp.cy_start, rp.cy_end) == (date(2024, 1, 1), date(2024, 12, 31))
    assert (rp.py_start, rp.py_end) == (date(2023, 1, 1), date(2023, 12, 31))
    rp = reporting_period_from_fy("2024-25", "2024-06-30")
    assert (rp.cy_start, rp.cy_end) == (date(2023, 7, 1), date(2024, 6, 30))
    with pytest.raises(LookupError):
        reporting_period_from_fy("2024-25", "13-45")


def test_classified_lines_in_one_bucket_are_summed(db):
    """Two lines confirmed into the same classification file as ONE fact equal
    to their sum (golden: two bank ODs -> 592,553,000), never two facts."""
    from engine.profile import classified_facts
    from app.services import reporting_period_from_fy
    m = {"in-gaap:ClassificationBasedOnTimePeriodAxis": "in-gaap:LongTermMember",
         "in-gaap:ClassificationOfBorrowingsAxis": "in-gaap:LoansRepayableOnDemandFromBanksMember",
         "in-gaap:SubclassificationOfBorrowingsAxis": "in-gaap:SecuredBorrowingsMember"}
    cls = [{"element": "Borrowings", "value": Decimal("365070788.66"), "members": m},
           {"element": "Borrowings", "value": Decimal("227482344"), "members": m}]
    _, facts = classified_facts(cls, db, reporting_period_from_fy(FY), CIN)
    assert [f.value for f in facts] == ["592553000"]


def test_bulk_confirm_skips_elements_that_cannot_hold_the_row(tmp_path, db):
    from app.services import bulk_confirm_section
    mem = ClientMemory(CIN, clients_root=str(tmp_path), db=db)
    rows = [{"section": "BS", "label": "Share capital", "proposed_element": "ShareCapital",
             "confidence": "green"},
            {"section": "BS", "label": "Revenue", "proposed_element": "RevenueFromOperations",
             "confidence": "green"}]
    assert bulk_confirm_section(mem, rows, "BS", confirmed_by="t") == 1
    assert mem.element_for("Share capital", "BS") == "ShareCapital"
    assert mem.element_for("Revenue", "BS") is None


def test_stale_misfit_mapping_blocks_generation_instead_of_filing(tmp_path, db):
    """A confirmation made before the type guard (an amount under a date
    element) is never filed: generation reports MAPPING_MISFIT (fail closed)
    instead of emitting the fact or silently dropping the line."""
    from app.services import generate_from_confirmed, review_labels
    from extraction.excel import extract_statements
    items = extract_statements(XLSX).with_values()
    lab = next(l for li, l in zip(items, review_labels(items))
               if li.section == "BS" and "share capital" in li.label.lower())
    from matcher.normalize import normalize_label
    mem = ClientMemory(CIN, clients_root=str(tmp_path), db=db)   # no profile
    stale = {"element": "DateOfBoardMeetingWhenFinalAccountsWereApproved",
             "provenance": {"source": "manual", "confirmed_by": "old"}}
    mem._data["mappings"]["BS|" + normalize_label(lab)] = stale   # pre-guard record
    out = generate_from_confirmed(XLSX, FY, CIN, mem, db)
    assert "DateOfBoardMeetingWhenFinalAccountsWereApproved" not in \
        {f.element for f in out["facts"]}
    errs = [f for f in out["report"].errors if f.code == "MAPPING_MISFIT"]
    assert errs and lab in errs[0].message and not out["report"].is_clean


def test_misfit_balance_sheet_line_does_not_make_investments_nil(tmp_path, db):
    """Audit (24 Oct, HPL): the non-current investments line was confirmed
    under an element the row can't carry, so its figure wasn't filed — yet
    the balance sheet still counted as fully confirmed, and the investments
    note filed 0 against a real 3,975,380. A misfit line leaves the nil-able
    items unknown (NIL_UNKNOWN), never 0."""
    from app.services import generate_from_confirmed, review_labels
    from engine.profile import load_nilable_bindings
    from extraction.excel import extract_statements
    from matcher.normalize import normalize_label
    items = extract_statements(XLSX).with_values()
    labs = [(li, l) for li, l in zip(items, review_labels(items)) if li.section == "BS"]
    nilable = {m["element"] for m in load_nilable_bindings(
        os.path.join(REPO_ROOT, "data", "profile_fields.json"), db)}

    def run(misfit):
        mem = ClientMemory(CIN, clients_root=str(tmp_path / str(misfit)), db=db)
        for i, (li, lab) in enumerate(labs):     # every BS line resolved
            if i == 0 and misfit:                # ...one under a refused element
                mem._data["mappings"]["BS|" + normalize_label(lab)] = {
                    "element": "TotalAssetsOfSubsidiary",
                    "provenance": {"source": "manual", "confirmed_by": "old"}}
            else:
                mem.exclude(lab, confirmed_by="test", section="BS", save=False)
        return generate_from_confirmed(XLSX, FY, CIN, mem, db)

    clean = run(False)                    # complete BS, nothing carries them: nil
    assert nilable & {f.element for f in clean["facts"]}
    out = run(True)
    assert not nilable & {f.element for f in out["facts"]}
    assert "NIL_UNKNOWN" in out["report"].codes()
    assert "MAPPING_MISFIT" in [f.code for f in out["report"].errors]


def test_statement_lines_get_numeric_candidates_and_period_checks(db):
    """Readiness eval: a cash-flow 'closing cash' line was proposed GREEN as
    a text commentary element, and a cash-flow 'Short-term provisions' line
    green as the balance-sheet element. Figures get numeric candidates only;
    the statement's period type gates the confidence."""
    from app.services import propose_for_line, make_matcher
    from engine.facts import is_numeric
    from extraction.model import LineItem
    m = make_matcher(db)                                   # offline, deterministic
    line = LineItem(label="Cash and cash equivalents at the end of year",
                    section="CFS", cy_value=Decimal(29368839), row=48)
    res, level, _ = propose_for_line(m, db, line)
    assert res.candidates and all(is_numeric(c.data_type) for c in res.candidates)
    cfs = LineItem(label="Short-term provisions", section="CFS",
                   cy_value=Decimal(8491903), row=25)
    res, level, _ = propose_for_line(m, db, cfs)
    assert db.element(res.element)["period_type"] == "instant" and level != "green"
    bs = LineItem(label="Revenue from operations", section="BS",
                  cy_value=Decimal(10), row=1)        # a flow on a balance sheet
    res, level, _ = propose_for_line(m, db, bs)
    assert db.element(res.element)["period_type"] == "duration" and level == "red"


def _instance(tmp_path, db, fy, facts, name):
    from engine.instance import InstanceBuilder
    from engine.contexts import generate_base_contexts
    from engine.facts import standard_units
    from app.services import reporting_period_from_fy
    ctxs = generate_base_contexts(reporting_period_from_fy(fy), CIN)
    xml = InstanceBuilder(db).to_bytes(CIN, ctxs, standard_units(), facts)
    p = tmp_path / name; p.write_bytes(xml)
    return str(p), ctxs, xml


def test_prior_year_figures_cross_checked_against_last_years_filing(tmp_path, db):
    from engine.facts import Fact
    from app.services import prior_year_findings, reporting_period_from_fy
    rp = reporting_period_from_fy(FY)                        # 2024-25
    last, _, _ = _instance(tmp_path, db, "2023-24", [
        Fact("ShareCapital", "I_CY", "51000000", "INR", "-1"),
        Fact("RevenueFromOperations", "D_CY", "2455500123", "INR", "-1")], "ly.xml")
    _, ctxs, _ = _instance(tmp_path, db, FY, [], "this.xml")
    same = [Fact("ShareCapital", "I_PY", "51000000", "INR", "-1"),
            Fact("RevenueFromOperations", "D_PY", "2455500000", "INR", "-1")]  # '000
    assert prior_year_findings(same, ctxs, rp, last) == []
    moved = [Fact("ShareCapital", "I_PY", "5100000", "INR", "-1")]
    codes = [f.code for f in prior_year_findings(moved, ctxs, rp, last)]
    assert codes == ["PY_DIFFERS"]
    wrong_year, _, _ = _instance(tmp_path, db, FY, same, "same_year.xml")
    assert [f.code for f in prior_year_findings(same, ctxs, rp, wrong_year)] == \
        ["LAST_YEAR_PERIOD"]


def test_ind_as_last_year_xml_is_ignored_with_a_warning(tmp_path, db):
    """Yuken's 2025-26 upload is an Ind-AS instance beside a C&I workbook.
    It must not crash the build (typed dimensions raise KeyError deep in the
    loader) and must say why its figures were not used."""
    from app.services import generate_from_confirmed
    p = tmp_path / "indas.xml"
    p.write_text(
        '<?xml version="1.0"?><xbrli:xbrl '
        'xmlns:xbrli="http://www.xbrl.org/2003/instance" '
        'xmlns:ind-as="http://www.icai.org/xbrl/taxonomy/2017-03-31/ind-as">'
        '</xbrli:xbrl>')
    mem = ClientMemory(CIN, clients_root=str(tmp_path), db=db)
    out = generate_from_confirmed(XLSX, FY, CIN, mem, db,
                                  last_year_xml=str(p))
    assert any(f.code == "LAST_YEAR_TAXONOMY" and "Ind-AS" in f.message
               for f in out["report"].warnings)


def test_written_xml_must_read_back_as_built(tmp_path, db):
    from engine.facts import Fact
    from app.services import fidelity_findings
    facts = [Fact("ShareCapital", "I_CY", "51000000", "INR", "-1")]
    _, _, xml = _instance(tmp_path, db, FY, facts, "x.xml")
    assert fidelity_findings(xml, facts) == []
    extra = facts + [Fact("Reserves", "I_CY", "1", "INR", "-1")]
    assert [f.code for f in fidelity_findings(xml, extra)] == ["XML_FIDELITY"]


# ------------------------------------------- Guardrail 5: computed signals
def test_balance_sheet_side_signal_flags_wrong_side_elements(db):
    """BS headings give each line its side (equity & liabilities = credit,
    assets = debit); a proposal on the wrong side can't be green. Real case:
    Syeds' 'Deferred tax liabilities' was proposed as a debit element."""
    from app.services import statement_items, propose_for_line, make_matcher
    items = statement_items(XLSX, db)
    sides = {li.label: li.side for li in items if li.section == "BS"}
    assert sides["(a) Share capital"] == "liabilities"
    assert any(v == "assets" for v in sides.values())
    m = make_matcher(db)
    dtl = next(li for li in items if "deferred tax" in li.label.lower()
               and li.section == "BS")
    res, level, reasons = propose_for_line(m, db, dtl)
    assert db.element(res.element)["balance"] == "debit"     # offline top-1
    assert level != "green" and any("balance mismatch" in r for r in reasons)


def test_prior_year_agreement_and_sibling_rollup_signals(db):
    from decimal import Decimal as D
    from extraction.model import LineItem
    from app.services import _rollup_signals, _prior_for, propose_for_line, make_matcher
    # rollup: a named total equal to the rows above -> every row must roll in
    items = [LineItem("Cost of materials consumed", "PL", D(100), row=10),
             LineItem("Employee benefits expense", "PL", D(50), row=11),
             LineItem("Total expenses", "PL", D(150), row=12)]
    ok = _rollup_signals(items, ["CostOfMaterialsConsumed", "EmployeeBenefitExpense",
                                 "Expenses"], db)
    assert ok[2][0] is True
    bad = _rollup_signals(items, ["CostOfMaterialsConsumed", "TradePayables",
                                  "Expenses"], db)
    assert bad[1][0] is False and 0 not in bad          # the stray row, not the total
    assert bad[2][0] is None                            # total: informational
    # most rows roll into ONE other total -> the total's proposal is blamed
    wrong_total = _rollup_signals(items, ["CostOfMaterialsConsumed",
                                          "EmployeeBenefitExpense", "Revenue"], db)
    assert wrong_total[2][0] is False and 0 not in wrong_total and 1 not in wrong_total
    # zeros and same-element roll-forwards are never judged
    zero = [LineItem("a", "BS", D(0), row=1), LineItem("b", "BS", D(0), row=2),
            LineItem("c", "BS", D(0), row=3)]
    assert _rollup_signals(zero, ["X", "Y", "Z"], db) == {}
    cash = [LineItem("Net increase", "CFS", D(5), row=1),
            LineItem("Opening cash", "CFS", D(10), row=2),
            LineItem("Closing cash", "CFS", D(15), row=3)]
    assert _rollup_signals(cash, ["IncreaseDecreaseInCashAndCashEquivalents",
                                  "CashAndCashEquivalents", "CashAndCashEquivalents"], db) == {}
    # prior-year agreement: last year's filing used ShareCapital for this figure
    li = LineItem("Share capital", "BS", D(51000000), py_value=D(51000000), row=3,
                  side="liabilities")
    prior = _prior_for(li, {51000000: {"ShareCapital"}})
    res, level, reasons = propose_for_line(make_matcher(db), db, li, prior=prior)
    assert res.element == "ShareCapital" and any("agrees with last year" in r for r in reasons)
    res, level, reasons = propose_for_line(make_matcher(db), db, li, prior={"Reserves"})
    assert level != "green" and any("last year's filing used" in r for r in reasons)


def test_stale_caption_only_misfit_is_never_replayed(tmp_path, db):
    """A caption-only record (before statement keys) that can't hold the
    row's figure is not replayed at all: the line shows as unconfirmed."""
    from app.services import generate_from_confirmed, review_labels, statement_items
    from matcher.normalize import normalize_label
    items = statement_items(XLSX, db)
    lab = next(l for li, l in zip(items, review_labels(items))
               if li.section == "BS" and "share capital" in li.label.lower())
    mem = ClientMemory(CIN, clients_root=str(tmp_path), db=db)
    mem._data["mappings"][normalize_label(lab)] = {
        "element": "DateOfBoardMeetingWhenFinalAccountsWereApproved",
        "provenance": {"source": "manual", "confirmed_by": "old"}}
    assert mem.element_for(lab, "BS") is None
    out = generate_from_confirmed(XLSX, FY, CIN, mem, db)
    assert any(f.code == "UNCONFIRMED_LINES" and lab in f.message for f in out["report"].errors)


def test_incomplete_extraction_blocks_generation(tmp_path, db):
    """A figure the extractor never read can't be confirmed, so the filing
    would silently miss it: generation is blocked (TIEOUT_INCOMPLETE)."""
    import openpyxl
    from app.services import generate_from_confirmed
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = "Balance Sheet"
    for c, h in enumerate(("Particulars", "31.03.2025", "31.03.2024", None,
                           None, "31.03.2025", "31.03.2024"), 1):
        ws.cell(1, c, h)                     # a right block with no labels at all
    ws["A2"] = "Share capital"; ws["B2"] = 100000; ws["C2"] = 100000
    ws["F2"] = 100000; ws["G2"] = 100000
    p = tmp_path / "t.xlsx"; wb.save(p)
    mem = ClientMemory(CIN, clients_root=str(tmp_path), db=db)
    out = generate_from_confirmed(str(p), FY, CIN, mem, db)
    errs = [f for f in out["report"].errors if f.code == "TIEOUT_INCOMPLETE"]
    assert errs and "F2" in errs[0].message


# ------------------------------------- totals the workbook doesn't print
def test_required_totals_are_derived_from_confirmed_parts(db):
    """Audit #2 NEW-1: Syeds prints current and deferred tax but no tax
    total; TaxExpense is the sum of its parts by the calc linkbase —
    recursively (a missing sub-total is itself summed) and once per part."""
    from app.services import derive_totals
    filed = {("CurrentTaxPertainingToCurrentYear", "D_CY"): "3000000",
             ("MATCreditRecognisedDuringYear", "D_CY"): "200000",
             ("DeferredTax", "D_CY"): "613000",
             ("DeferredTax", "D_PY"): "-50000"}
    got = {d["element"]: d for d in derive_totals(filed, db, ["TaxExpense", "Revenue"])}
    tax = got["TaxExpense"]
    assert tax["values"]["D_CY"] == Decimal("3413000")        # 3,000,000 - 200,000 + 613,000
    assert tax["values"]["D_PY"] == Decimal("-50000")
    assert {c for c, _ in tax["parts"]["D_CY"]} == {"CurrentTax", "DeferredTax"}
    assert "Revenue" not in got                                # nothing to sum it from
    filed[("TaxExpense", "D_CY")] = "1"
    assert derive_totals(filed, db, ["TaxExpense"]) == []      # printed -> never derived


def test_derived_total_filed_only_once_the_cs_confirms_it(tmp_path, db):
    from app.services import (generate_from_confirmed, statement_items, review_labels)
    items = statement_items(XLSX, db)
    labs = {li.label.lower(): (l, li.section) for li, l in zip(items, review_labels(items))}
    cur = next(v for k, v in labs.items() if "current tax" in k)
    dfd = next(v for k, v in labs.items() if "deferred tax" in k and v[1] == "PL")
    mem = ClientMemory(CIN, clients_root=str(tmp_path), db=db)
    for li, l in zip(items, review_labels(items)):     # rest of the P&L: not filed
        if li.section == "PL" and li.label.strip() and l not in (cur[0], dfd[0]):
            mem.exclude(l, confirmed_by="cs", section="PL")
    out = generate_from_confirmed(XLSX, FY, CIN, mem, db)
    assert "TaxExpense" not in {f.element for f in out["report"].errors
                                if f.code == "TOTAL_NOT_CONFIRMED"}   # parts not in yet
    mem.confirm(cur[0], "CurrentTax", confirmed_by="cs", section="PL")
    mem.confirm(dfd[0], "DeferredTax", confirmed_by="cs", section="PL")
    out = generate_from_confirmed(XLSX, FY, CIN, mem, db)
    assert "TaxExpense" in {f.element for f in out["report"].errors
                            if f.code == "TOTAL_NOT_CONFIRMED"}
    assert not any(f.code == "MANDATORY_MISSING" and f.element == "TaxExpense"
                   for f in out["report"].errors)
    assert "TaxExpense" not in {f.element for f in out["facts"]}
    from app.services import (derive_totals, derived_values_key, confirmed_line_values,
                              _required_numeric)
    shown = next(d for d in derive_totals(confirmed_line_values(XLSX, db, mem), db,
                                          _required_numeric(db, {"BS", "CFS"}))
                 if d["element"] == "TaxExpense")
    mem.confirm_derived("TaxExpense", confirmed_by="cs",
                        values=derived_values_key(shown["values"]))
    out = generate_from_confirmed(XLSX, FY, CIN, mem, db)
    tax = [f for f in out["facts"] if f.element == "TaxExpense"]
    assert {f.context_id for f in tax} == {"D_CY", "D_PY"}
    assert not any(f.code == "TOTAL_NOT_CONFIRMED" and f.element == "TaxExpense"
                   for f in out["report"].errors)


# ------------------------------------------------------------ signs (NEW-3)
def test_presentation_signs_follow_the_workbooks_own_arithmetic(db):
    """Accepted filings carry amounts in the taxonomy's convention (an
    element the taxonomy only subtracts is always positive). A workbook that
    shows EFFECTS — outflows in brackets, 'Add/(Less): Deferred tax (4,244)'
    — sums its lines plainly; one in convention ties only with the weights."""
    from decimal import Decimal as D
    from extraction.model import LineItem
    from app.services import presentation_signs
    L = lambda r, label, cy, py=None, sec="CFS": LineItem(label, sec, D(cy),
                                                          None if py is None else D(py), row=r)
    # Syeds investing block: purchase shown (10,553,000); plain sum ties
    items = [L(1, "Purchase of PPE", -100), L(2, "Sale of PPE", 30),
             L(3, "Net cash used in investing", -70)]
    els = ["PurchaseOfTangibleAssetsClassifiedAsInvestingActivities",
           "ProceedsFromSalesOfTangibleAssetsClassifiedAsInvestingActivities",
           "CashFlowsFromUsedInInvestingActivitiesBeforeExtraordinaryItems"]
    assert set(presentation_signs(items, els, db)) == {0}
    # Syeds P&L: tax shown positive, profit = PBT - tax -> convention, no flips
    pl = [L(1, "Profit before tax", 1000, 900, "PL"), L(2, "Current tax", 200, 180, "PL"),
          L(3, "Deferred tax", 50, -20, "PL"), L(4, "Profit for the period", 750, 740, "PL")]
    pl_els = ["ProfitBeforeTax", "CurrentTax", "DeferredTax", "ProfitLossForPeriod"]
    assert presentation_signs(pl, pl_els, db) == {}
    # Skynet P&L: 'Add/(Less): Deferred tax' shows the effect -> flipped
    sk = [L(1, "Profit before tax", 0, 570, "PL"), L(2, "Less: Current tax", 0, 0, "PL"),
          L(3, "Add/(Less): Deferred tax", 0, -4, "PL"), L(4, "Profit for the period", 0, 566, "PL")]
    flips = presentation_signs(sk, pl_els, db)
    assert flips.get(2, (None,))[0] == -1 and 0 not in flips and 3 not in flips
    # fallback: a subtract-only element shown negative, no total to judge by
    alone = [L(5, "Interest paid", -77)]
    assert presentation_signs(alone, ["PurchaseOfTangibleAssetsClassifiedAsInvestingActivities"],
                              db)[0][0] == -1


def test_negative_subtract_only_element_is_a_sign_error(db, golden_facts=None):
    from engine.facts import Fact
    from engine.contexts import generate_base_contexts
    from app.services import reporting_period_from_fy
    from validators import validate_all
    ctxs = generate_base_contexts(reporting_period_from_fy(FY), cin="X")
    bad = Fact("PurchaseOfTangibleAssetsClassifiedAsInvestingActivities", "D_CY",
               value="-10553000", unit_id="INR", decimals="-1")
    assert "SIGN_CONVENTION" in [f.code for f in validate_all([bad], ctxs, db).errors]
    ok = Fact("PurchaseOfTangibleAssetsClassifiedAsInvestingActivities", "D_CY",
              value="10553000", unit_id="INR", decimals="-1")
    assert "SIGN_CONVENTION" not in [f.code for f in validate_all([ok], ctxs, db).errors]


def test_derived_total_files_the_subtotals_it_rests_on_and_binds_to_its_value(db, tmp_path):
    """Audit re-run R2-1: HPL's derived NoncurrentAssets rested on a computed
    FixedAssets sub-total that was never filed, so the calc check saw parts
    that didn't add up. R2-5: a confirmation is for the value shown."""
    from app.services import derive_totals, derived_values_key
    filed = {("TangibleAssets", "I_CY"): "800", ("IntangibleAssets", "I_CY"): "38",
             ("NoncurrentInvestments", "I_CY"): "100"}
    nca = next(d for d in derive_totals(filed, db, ["NoncurrentAssets"]))
    subs = dict(nca["subtotals"]["I_CY"])
    assert nca["values"]["I_CY"] == Decimal("938")
    assert any(v == Decimal("838") for v in subs.values())     # the fixed-assets layer
    mem = ClientMemory(CIN, clients_root=str(tmp_path), db=db)
    key = derived_values_key(nca["values"])
    mem.confirm_derived("NoncurrentAssets", confirmed_by="cs", values=key)
    assert mem.derived_confirmed("NoncurrentAssets", key)
    assert not mem.derived_confirmed("NoncurrentAssets", {"I_CY": "900"})   # changed


def test_a_derived_total_confirmed_for_one_year_survives_the_next_year(db, tmp_path):
    """Skynet 2024-25's TaxExpense (0 this year, 4,244,000 last year) and
    2023-24's (4,244,000 / -256,000) are different value-sets for one element.
    Confirming the second must not unconfirm the first, or the year already
    finished goes back to TOTAL_NOT_CONFIRMED."""
    mem = ClientMemory(CIN, clients_root=str(tmp_path), db=db)
    y2425 = {"D_CY": "0", "D_PY": "4244000"}
    y2324 = {"D_CY": "4244000", "D_PY": "256000"}
    mem.confirm_derived("TaxExpense", confirmed_by="cs", values=y2425)
    mem.confirm_derived("TaxExpense", confirmed_by="cs", values=y2324)
    assert mem.derived_confirmed("TaxExpense", y2425)
    assert mem.derived_confirmed("TaxExpense", y2324)
    assert mem._data["derived"]["TaxExpense"]["values"] == y2324   # latest shown
    assert not mem.derived_confirmed("TaxExpense", {"D_CY": "1", "D_PY": "2"})


def test_a_filed_totals_missing_subtotal_is_filled_from_its_parts(db):
    """A filed total whose children don't add up is a calc inconsistency for
    any XBRL processor. Skynet maps its printed 'fixed assets' row into
    NoncurrentAssets and files only the cash-and-equivalents leaf, so
    FixedAssets and CashAndBankBalances are missing; fill them from the
    confirmed parts so the filed totals add up."""
    from app.services import calc_subtotals_to_fill
    from engine.rounding import rounding_level
    filed = {("NoncurrentAssets", "I_CY"): "62600000",
             ("NoncurrentInvestments", "I_CY"): "0",
             ("DeferredTaxAssetsNet", "I_CY"): "8200000",
             ("LongTermLoansAndAdvances", "I_CY"): "31200000",
             ("OtherNoncurrentAssets", "I_CY"): "0",
             ("TangibleAssets", "I_CY"): "23200000",
             ("IntangibleAssets", "I_CY"): "100000",
             ("TangibleAssetsCapitalWorkInProgress", "I_CY"): "0",
             ("IntangibleAssetsUnderDevelopmentOrWorkInProgress", "I_CY"): "0"}
    with rounding_level("Lakhs"):
        got = {d["element"]: d for d in calc_subtotals_to_fill(filed, db)}
    assert got["FixedAssets"]["values"]["I_CY"] == Decimal("23300000")
    assert got["FixedAssets"]["parents"] == {"NoncurrentAssets"}


def test_a_required_total_is_never_auto_filled_only_confirmed(db):
    """TaxExpense is mandatory: it must go through the Review confirmation,
    never be slipped in by the structural completion pass."""
    from app.services import calc_subtotals_to_fill
    from engine.rounding import rounding_level
    filed = {("ProfitLossForPeriodFromContinuingOperations", "D_CY"): "566300000",
             ("ProfitBeforeTax", "D_CY"): "570600000",
             ("CurrentTax", "D_CY"): "0",
             ("DeferredTax", "D_CY"): "4200000"}
    with rounding_level("Lakhs"):
        got = calc_subtotals_to_fill(filed, db, skip={"TaxExpense"})
    assert not any(d["element"] == "TaxExpense" for d in got)


def test_derived_total_confirmation_uses_the_filings_rounding_level(tmp_path, db):
    """Regression: Review derived TaxExpense at the default '000 while
    generation used the profile's Lakhs, so the confirmed value never matched
    and the total stayed unconfirmed (the CS clicked Confirm in vain)."""
    import json
    from app.services import (generate_from_confirmed, statement_items,
                              review_labels, derive_totals, derived_values_key,
                              confirmed_line_values, _required_numeric,
                              filing_rounding_level)
    from engine.rounding import rounding_level
    items = statement_items(XLSX, db)
    labs = {li.label.lower(): (l, li.section)
            for li, l in zip(items, review_labels(items))}
    cur = next(v for k, v in labs.items() if "current tax" in k)
    dfd = next(v for k, v in labs.items()
               if "deferred tax" in k and v[1] == "PL")
    mem = ClientMemory(CIN, clients_root=str(tmp_path), db=db)
    for li, l in zip(items, review_labels(items)):
        if li.section == "PL" and l not in (cur[0], dfd[0]):
            mem.exclude(l, confirmed_by="cs", section="PL")
    mem.confirm(cur[0], "CurrentTax", confirmed_by="cs", section="PL")
    mem.confirm(dfd[0], "DeferredTax", confirmed_by="cs", section="PL")
    with open(os.path.join(mem.dir, "profile.json"), "w", encoding="utf-8") as f:
        json.dump({"level_of_rounding": "Lakhs"}, f)
    assert filing_rounding_level(mem) == "Lakhs"
    with rounding_level(filing_rounding_level(mem)):
        shown = next(d for d in derive_totals(
            confirmed_line_values(XLSX, db, mem), db,
            _required_numeric(db, {"BS", "CFS"}))
            if d["element"] == "TaxExpense")
    mem.confirm_derived("TaxExpense", confirmed_by="cs",
                        values=derived_values_key(shown["values"]))
    out = generate_from_confirmed(XLSX, FY, CIN, mem, db)
    tax = [f for f in out["facts"] if f.element == "TaxExpense"]
    assert tax, "the confirmed total was not filed"
    assert {f.context_id: Decimal(f.value) for f in tax} == shown["values"]
    assert not any(f.code == "TOTAL_NOT_CONFIRMED" and f.element == "TaxExpense"
                   for f in out["report"].errors)


def test_near_duplicate_captions_in_one_statement_are_separate_lines(db):
    """Audit re-run R2-2: HPL's cash flow has 'Short-term loans and advances'
    (0) and 'Short Term Loans and advances' (-17,588,298); normalised they
    are one memory key, so excluding one and confirming the other collided."""
    from decimal import Decimal as D
    from extraction.model import LineItem
    from app.services import review_labels
    items = [LineItem("Short-term loans and advances", "CFS", D(0), row=18),
             LineItem("Short Term Loans and advances", "CFS", D(-17588298), row=33),
             LineItem("Short-term loans and advances", "BS", D(5), row=40)]
    a, b, c = review_labels(items)
    assert a != b and a.endswith("CFS row 18") and b.endswith("CFS row 33")
    assert c == "Short-term loans and advances"                  # other statement


def test_offline_proposals_are_never_green_unless_last_year_agrees(db):
    """Audit #2 NEW-4: offline (no AI) a proposal is only retrieval #1 and 3
    of 17 offline greens were wrong; they cap at amber — unless last year's
    accepted filing used the same element for this figure."""
    from decimal import Decimal as D
    from types import SimpleNamespace as NS
    from extraction.model import LineItem
    from matcher.classify import OFFLINE_MODEL
    from matcher.confidence import Confidence
    from app.services import propose_for_line

    class Offline:                       # what the offline matcher returns at its best
        def match(self, label, prior_year_element=None, **kw):
            reasons = ["gap 0.90 >= 0.15"] + (["agrees with last year's filing"]
                                              if prior_year_element else [])
            return NS(element="ShareCapital", source="matcher", candidates=[],
                      confidence=Confidence("green", 0.9, reasons),
                      provenance={"model": OFFLINE_MODEL})
    li = LineItem("Share capital", "BS", D(51000000), py_value=D(51000000), row=3,
                  side="liabilities")
    _, level, reasons = propose_for_line(Offline(), db, li)
    assert level == "amber" and any("offline" in r for r in reasons)
    _, level, _ = propose_for_line(Offline(), db, li, prior={"ShareCapital"})
    assert level == "green"


def test_sign_blocks_skip_zero_rows_and_respect_tax_credits(db):
    """Re-run #3: R3-1 an unconfirmed ZERO row ('Less: Current tax', an
    unnamed 0 row) must not end the block; R3-2 Syeds 'Income tax paid'
    (-3,920,929) in its operating block is flipped; R3-3 a net tax credit
    (negative tax expense) is legitimate — no flip, no sign error."""
    from decimal import Decimal as D
    from extraction.model import LineItem
    from engine.facts import Fact
    from engine.contexts import generate_base_contexts
    from app.services import presentation_signs, reporting_period_from_fy
    from validators import validate_all
    L = lambda r, label, cy, py, sec: LineItem(label, sec, None if cy is None else D(cy),
                                              None if py is None else D(py), row=r)
    sk = [L(1, "Profit before tax", 0, 570, "PL"), L(2, "Less: Current tax", 0, 0, "PL"),
          L(3, "Add/(Less): Deferred tax", 0, -4, "PL"), L(4, "Profit for the period", 0, 566, "PL")]
    flips = presentation_signs(sk, ["ProfitBeforeTax", None, "DeferredTax",
                                    "ProfitLossForPeriod"], db)   # current tax unconfirmed
    assert flips.get(2, (None,))[0] == -1
    cfs = [L(29, "Cash generated from operations", -519, -123140168, "CFS"),
           L(30, "Income tax paid", 0, -3920929, "CFS"), L(31, "", None, 0, "CFS"),
           L(32, "Net cash from operating activities", -519, -127061097, "CFS")]
    flips = presentation_signs(cfs, ["CashFlowsFromUsedInOperations",
                                     "IncomeTaxesPaidRefundClassifiedAsOperatingActivities", None,
                                     "CashFlowsFromUsedInOperatingActivitiesBeforeExtraordinaryItems"], db)
    assert flips.get(1, (None,))[0] == -1
    credit = [L(1, "Profit before tax", 100, 0, "PL"), L(2, "Tax expense", -30, 0, "PL"),
              L(3, "Profit for the period", 130, 0, "PL")]
    assert presentation_signs(credit, ["ProfitBeforeTax", "TaxExpense",
                                       "ProfitLossForPeriod"], db) == {}
    ctxs = generate_base_contexts(reporting_period_from_fy(FY), cin="X")
    neg_tax = Fact("TaxExpense", "D_CY", value="-30000", unit_id="INR", decimals="-1")
    assert "SIGN_CONVENTION" not in [f.code for f in validate_all([neg_tax], ctxs, db).errors]


def test_undecided_block_follows_its_statements_style(db):
    """Re-run #4 R4-2: Syeds' 'Cash generated from operations' unfiled, so the
    operating block holds only 'Income tax paid' (-3,920,929) and can't be
    decided; IncomeTaxesPaidRefundClassifiedAsOperatingActivities also adds
    into a notes total, so the subtract-only fallback skips it. The investing
    block shows effects, so the statement does — the tax line is flipped."""
    from decimal import Decimal as D
    from extraction.model import LineItem
    from app.services import presentation_signs
    L = lambda r, label, cy, py: LineItem(label, "CFS", None if cy is None else D(cy),
                                          None if py is None else D(py), row=r)
    tax = "IncomeTaxesPaidRefundClassifiedAsOperatingActivities"
    op = [L(29, "Cash generated from operations", -519, -123140168),
          L(30, "Income tax paid", 0, -3920929),
          L(32, "Net cash from operating activities", -519, -127061097)]
    op_els = [None, tax, "CashFlowsFromUsedInOperatingActivitiesBeforeExtraordinaryItems"]
    inv = [L(35, "Purchase of PPE", -100, -50), L(36, "Sale of PPE", 30, 10),
           L(37, "Net cash used in investing", -70, -40)]
    inv_els = ["PurchaseOfTangibleAssetsClassifiedAsInvestingActivities",
               "ProceedsFromSalesOfTangibleAssetsClassifiedAsInvestingActivities",
               "CashFlowsFromUsedInInvestingActivitiesBeforeExtraordinaryItems"]
    assert presentation_signs(op, op_els, db) == {}            # nothing to go on
    flips = presentation_signs(op + inv, op_els + inv_els, db)
    assert flips[1][0] == -1 and flips[3][0] == -1 and 2 not in flips
    # a statement in convention: the undecided line stays as shown (a refund)
    conv = [L(35, "Purchase of PPE", 100, 50), L(36, "Sale of PPE", 30, 10),
            L(37, "Net cash used in investing", -70, -40)]
    assert presentation_signs(op + conv, op_els + inv_els, db) == {}
    # never a P&L: Skynet's 'Add/(Less): Deferred tax' block shows effects,
    # but 'Total expenses' (shown positive, subtracted) is an amount
    P = lambda r, label, cy, py: LineItem(label, "PL", D(cy), D(py), row=r)
    pl = [P(17, "Revenue from operations", 14900, 13400),
          P(27, "Total expenses", 14831, 12865),
          P(29, "Profit before exceptional items", 69, 535),
          P(38, "Profit before tax", 69, 570), P(40, "Less: Current tax", 0, 0),
          P(41, "Add / (Less): Deferred tax", 0, -4), P(50, "Profit for the period", 69, 566)]
    pl_els = [None, "Expenses", "ProfitBeforePriorPeriodItemsExceptionalItemsExtraordinaryItemsAndTax",
              "ProfitBeforeTax", None, "DeferredTax", "ProfitLossForPeriod"]
    flips = presentation_signs(pl, pl_els, db)
    assert flips.get(5, (None,))[0] == -1 and 1 not in flips


def test_sign_unverified_skips_totals_and_flags_paid_or_refund_lines(tmp_path, db):
    """R4-3: a net decrease in cash is a total — no warning. R4-2: a paid-or-
    refund line left negative must not file silently."""
    import openpyxl
    from app.services import generate_from_confirmed
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = "Cash Flow"
    ws["A1"] = "Particulars"; ws["B1"] = "31 March 2025"; ws["C1"] = "31 March 2024"
    ws["A2"] = "Income tax paid"; ws["B2"] = 0; ws["C2"] = -3920929
    ws["A4"] = "Net decrease in cash"; ws["B4"] = -5000; ws["C4"] = 0
    p = tmp_path / "cfs.xlsx"; wb.save(p)
    mem = ClientMemory(CIN, clients_root=str(tmp_path), db=db)
    mem.confirm("Income tax paid", "IncomeTaxesPaidRefundClassifiedAsOperatingActivities",
                confirmed_by="cs", section="CFS")
    mem.confirm("Net decrease in cash", "IncreaseDecreaseInCashAndCashEquivalents",
                confirmed_by="cs", section="CFS")
    out = generate_from_confirmed(str(p), FY, CIN, mem, db)
    flagged = {f.element for f in out["report"].warnings if f.code == "SIGN_UNVERIFIED"}
    assert flagged == {"IncomeTaxesPaidRefundClassifiedAsOperatingActivities"}
    # re-run #5 N1: IncomeTaxesPaidRefund is a total in the notes, but none of
    # its parts is filed here — it's a single line, so it is still flagged
    mem.confirm("Income tax paid", "IncomeTaxesPaidRefund", confirmed_by="cs", section="CFS")
    out = generate_from_confirmed(str(p), FY, CIN, mem, db)
    flagged = {f.element for f in out["report"].warnings if f.code == "SIGN_UNVERIFIED"}
    assert flagged == {"IncomeTaxesPaidRefund"}


def test_lines_the_cs_combines_file_as_one_summed_fact(tmp_path, db):
    """Audit #2 NEW-6: two workbook lines the accepted filing reports as one
    element (Syeds' borrowing proceeds). Only with the CS's explicit 'add'
    are they summed; otherwise the duplicate conflict stands."""
    import openpyxl
    from app.services import generate_from_confirmed
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = "Cash Flow"
    ws["A1"] = "Particulars"; ws["B1"] = "31 March 2025"; ws["C1"] = "31 March 2024"
    ws["A2"] = "Proceeds from long-term borrowings"; ws["B2"] = 1000000; ws["C2"] = 0
    ws["A3"] = "Proceeds from short-term borrowings"; ws["B3"] = 500000; ws["C3"] = 225667000
    p = tmp_path / "cfs.xlsx"; wb.save(p)
    el = "ProceedsFromBorrowingsClassifiedAsFinancingActivities"
    mem = ClientMemory(CIN, clients_root=str(tmp_path), db=db)
    mem.confirm("Proceeds from long-term borrowings", el, confirmed_by="cs", section="CFS")
    mem.confirm("Proceeds from short-term borrowings", el, confirmed_by="cs", section="CFS")
    out = generate_from_confirmed(str(p), FY, CIN, mem, db)
    assert "DUPLICATE_CONFLICT" in {f.code for f in out["report"].errors}
    mem.confirm("Proceeds from short-term borrowings", el, confirmed_by="cs", section="CFS",
                combine=True)
    out = generate_from_confirmed(str(p), FY, CIN, mem, db)
    vals = {f.context_id: f.value for f in out["facts"] if f.element == el}
    assert vals == {"D_CY": "1500000", "D_PY": "225667000"}
    assert "DUPLICATE_CONFLICT" not in {f.code for f in out["report"].errors}
    assert any(f.code == "LINES_COMBINED" for f in out["report"].warnings)


def test_per_share_figures_filed_to_the_declared_two_decimals(tmp_path, db):
    """Audit LOW: EPS was filed unrounded (2.98765...) under decimals=2."""
    import openpyxl
    from app.services import generate_from_confirmed
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = "Profit and Loss"
    ws["A1"] = "Particulars"; ws["B1"] = "31 March 2025"; ws["C1"] = "31 March 2024"
    ws["A2"] = "Basic EPS"; ws["B2"] = 2.98765; ws["C2"] = 1.005
    p = tmp_path / "pl.xlsx"; wb.save(p)
    mem = ClientMemory(CIN, clients_root=str(tmp_path), db=db)
    el = "BasicEarningPerEquityShare"
    mem.confirm("Basic EPS", el, confirmed_by="cs", section="PL")
    out = generate_from_confirmed(str(p), FY, CIN, mem, db)
    assert {f.context_id: f.value for f in out["facts"] if f.element == el} == \
        {"D_CY": "2.99", "D_PY": "1.01"}


def _skynet_pl(tmp_path):
    """Skynet FY 2023-24's two generate-screen problems in one P&L: tax
    expense not printed (a derivable total), and 'Depreciation' mapped to
    the total element while its only part is a 0 line."""
    import openpyxl
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = "Profit and Loss"
    rows = (("Particulars", "31 March 2025", "31 March 2024"),
            ("Depreciation", 8086000, 10750000),
            ("Add / (Less) : Adjusted depreciation for earlier years", 0, 0),
            ("Profit before tax", 1000000, 900000),
            ("Less : Current tax", 200000, 180000),
            ("Add / (Less) : Deferred tax", 50000, 20000),
            ("Profit for the period from continuing operations", 750000, 700000))
    for r, row in enumerate(rows, 1):
        for c, v in enumerate(row, 1):
            ws.cell(r, c, v)
    bs = wb.create_sheet("Balance Sheet")
    for r, row in enumerate((("Particulars", "31 March 2025", "31 March 2024"),
                             ("Share capital", 100000000, 100000000)), 1):
        for c, v in enumerate(row, 1):
            bs.cell(r, c, v)
    p = tmp_path / "pl.xlsx"; wb.save(p)
    return str(p)


def _skynet_memory(tmp_path, db):
    mem = ClientMemory(CIN, clients_root=str(tmp_path), db=db)
    mem.confirm("Share capital", "ShareCapital", confirmed_by="cs", section="BS")
    for lab, el in (("Depreciation", "DepreciationDepletionAndAmortisationExpense"),
                    ("Add / (Less) : Adjusted depreciation for earlier years", "DepreciationExpense"),
                    ("Profit before tax", "ProfitBeforeTax"), ("Less : Current tax", "CurrentTax"),
                    ("Add / (Less) : Deferred tax", "DeferredTax"),
                    ("Profit for the period from continuing operations",
                     "ProfitLossForPeriodFromContinuingOperations")):
        mem.confirm(lab, el, confirmed_by="cs", section="PL")
    return mem


def test_generate_turns_consequential_errors_into_two_decisions(tmp_path, db):
    """Skynet: 5 red boxes (4 CALC_ROLLUP + TOTAL_NOT_CONFIRMED) were 2
    decisions. Each decision absorbs the rollup errors that are only its
    consequences, and says what one click will do."""
    from app.services import generate_from_confirmed
    x = _skynet_pl(tmp_path); mem = _skynet_memory(tmp_path, db)
    out = generate_from_confirmed(x, FY, CIN, mem, db)
    derived = {d["element"]: d for d in out["decisions"] if d["kind"] == "derived"}
    [remap] = [d for d in out["decisions"] if d["kind"] == "remap"]
    assert "TaxExpense" in derived and "250,000" in derived["TaxExpense"]["button"]
    assert remap["element"] == "DepreciationExpense"
    assert remap["exclude"] == ["Add / (Less) : Adjusted depreciation for earlier years"]
    absorbed = {f.code for f in out["absorbed"]}
    assert absorbed == {"CALC_ROLLUP", "TOTAL_NOT_CONFIRMED"}
    left = [f for f in out["report"].errors if f not in out["absorbed"]]
    assert not [f for f in left if f.code in ("CALC_ROLLUP", "TOTAL_NOT_CONFIRMED")]
    # taking both decisions the way /decide does leaves no such errors
    mem.confirm("Depreciation", "DepreciationExpense", confirmed_by="cs", section="PL")
    mem.exclude("Add / (Less) : Adjusted depreciation for earlier years", confirmed_by="cs",
                reason="0 duplicate", section="PL")
    from app.services import confirmed_line_values, derive_totals, _required_numeric, derived_values_key
    for d in derive_totals(confirmed_line_values(x, db, mem), db, _required_numeric(db)):
        mem.confirm_derived(d["element"], confirmed_by="cs", values=derived_values_key(d["values"]))
    out = generate_from_confirmed(x, FY, CIN, mem, db)
    assert not out["decisions"]
    assert not [f for f in out["report"].errors if f.code in ("CALC_ROLLUP", "TOTAL_NOT_CONFIRMED")]
