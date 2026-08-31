"""Phase D: Forward Path Completion tests.

Tests D1-D8:
- PPE classification note structure (element + axes resolve in DB)
- P&L note extractors with synthetic data
- EPS extraction
- CFS method detection
- Related party fact generation (verify context structure)
- Movement facts (I_PPY context generation)
"""

import os
import sys
from decimal import Decimal
from datetime import date

import pytest
import openpyxl

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO_ROOT)

from engine.contexts import (ReportingPeriod, Context, ExplicitDim, TypedDim,
                              generate_base_contexts)
from engine.facts import Fact, derive_unit
from extraction.excel import extract_statements, _detect_cfs_method
from extraction.model import LineItem, SourceRef
from extraction.notes_pnl import (extract_other_expenses, extract_finance_costs,
                                  extract_employee_benefit_expense,
                                  extract_cost_of_materials, extract_eps)
from extraction.notes import extract_note_lines
from engine.profile import (eps_facts, related_party_transaction_facts,
                              movement_facts)
from app.services import load_classification_notes
from matcher.members import propose_members, get_axes_for_element, _fts_score

CIN = "U51909KA2021PTC153732"
FY = "2024-25"

# ---- Helpers ----

def _make_synthetic_xlsx(tmp_path, sheets_spec):
    """Build a synthetic xlsx for testing note extractors.
    sheets_spec: list of {title, rows: [[str, value], ...]}
    """
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for spec in sheets_spec:
        ws = wb.create_sheet(spec["title"])
        for i, row in enumerate(spec.get("rows", []), start=1):
            for c, v in enumerate(row, start=1):
                ws.cell(i, c, v)
    p = tmp_path / "synthetic.xlsx"
    wb.save(p)
    return str(p)


def _rp():
    """Standard reporting period for FY 2024-25."""
    return ReportingPeriod(
        cy_start=date(2024, 4, 1), cy_end=date(2025, 3, 31),
        py_start=date(2023, 4, 1), py_end=date(2024, 3, 31),
        ppy_end=date(2023, 3, 31))


class TestPPEClassificationNote:
    """D1: PPE classification note element + axes resolve in taxonomy.db."""

    def test_ppe_classification_note_resolves(self, db):
        """The ppe_classifications entry in profile_fields.json must
        have a valid element and all axes in the taxonomy DB."""
        notes = load_classification_notes(db)
        ppe = next((n for n in notes if n["id"] == "ppe_classifications"), None)
        assert ppe is not None, "ppe_classifications not in classification_notes"
        assert db.element(ppe["element"]) is not None, \
            f"PPE element {ppe['element']!r} not in DB"
        assert ppe["element"] == "TangibleAssets"
        # The axis must resolve
        for ax in ppe["axes"]:
            local = ax["qname"].split(":")[-1]
            assert db.element(local) is not None, \
                f"PPE axis {local!r} not in DB"
        # ClassesOfTangibleAssetsAxis must exist
        assert db.element("ClassesOfTangibleAssetsAxis") is not None

    def test_ppe_axis_has_members(self, db):
        """ClassesOfTangibleAssetsAxis must have real members in DB."""
        members = db.axis_members("ClassesOfTangibleAssetsAxis")
        assert len(members) > 5, \
            f"ClassesOfTangibleAssetsAxis has only {len(members)} members"
        # Known members should be present
        member_names = set(members)
        assert "PlantAndEquipmentMember" in member_names
        assert "BuildingsMember" in member_names

    def test_propose_members_fts_signal(self, db):
        """D1: propose_members uses FTS as a tiebreaker signal."""
        results = propose_members(db,
                                   "in-gaap:ClassesOfTangibleAssetsAxis",
                                   "Plant and Machinery")
        assert len(results) > 0
        top = results[0]
        assert "fts" in top, "FTS score missing from propose_members output"
        assert top["member"] == "in-gaap:PlantAndEquipmentMember"


class TestTradePayablesClassificationNote:
    """D2: Trade payables classification note has valid element."""

    def test_trade_payables_note_resolves(self, db):
        notes = load_classification_notes(db)
        tp = next((n for n in notes if n["id"] == "trade_payables_aging"), None)
        assert tp is not None
        assert db.element(tp["element"]) is not None
        # No trade-payables-specific axis exists, so axes should be empty
        assert tp["axes"] == []

    def test_get_axes_for_element(self, db):
        """D2: get_axes_for_element helper works for TangibleAssets."""
        axes = get_axes_for_element(db, "TangibleAssets")
        # TangibleAssets is not in any dimensional ELR, so axes will be
        # empty (it uses direct dimensional modelling from profile.py)
        assert isinstance(axes, list)
        # But the function should not error


class TestPLNoteExtractors:
    """D3: P&L note extractors with synthetic data."""

    def test_extract_other_expenses_synthetic(self, tmp_path):
        # _note_value_columns scans rows [note_row, note_row+3] for 4-digit
        # years in the header. The year must be on or after the note title row.
        xlsx = _make_synthetic_xlsx(tmp_path, [{
            "title": "Note PL",
            "rows": [
                ["Particulars", ""],
                ["Other expenses", "2025"],
                ["Administrative expenses", 500000],
                ["Selling expenses", 300000],
                ["Total", 800000],
            ]
        }])
        note = extract_other_expenses(xlsx)
        assert note is not None
        assert len(note.lines) == 2
        assert note.lines[0].label == "Administrative expenses"
        assert note.lines[0].value == Decimal(500000)

    def test_extract_employee_benefit_expense_synthetic(self, tmp_path):
        xlsx = _make_synthetic_xlsx(tmp_path, [{
            "title": "Note PL",
            "rows": [
                ["Particulars", "31 March 2025"],
                ["Employee benefit expense", ""],
                ["Salaries", 2000000],
                ["Provident fund", 300000],
                ["Total", 2300000],
            ]
        }])
        note = extract_employee_benefit_expense(xlsx)
        assert note is not None
        assert len(note.lines) == 2
        assert note.lines[1].label == "Provident fund"

    def test_extract_cost_of_materials_synthetic(self, tmp_path):
        xlsx = _make_synthetic_xlsx(tmp_path, [{
            "title": "Note PL",
            "rows": [
                ["Particulars", "31 March 2025"],
                ["Cost of materials consumed", ""],
                ["Raw materials", 1500000],
                ["Packing materials", 200000],
                ["Total", 1700000],
            ]
        }])
        note = extract_cost_of_materials(xlsx)
        assert note is not None
        assert len(note.lines) == 2
        assert note.lines[0].value == Decimal(1500000)

    def test_extract_finance_costs_synthetic(self, tmp_path):
        # Year header must be on or after the note title row.
        xlsx = _make_synthetic_xlsx(tmp_path, [{
            "title": "Note PL",
            "rows": [
                ["Particulars", ""],
                ["Finance costs", "2025"],
                ["Interest on borrowings", 450000],
                ["Bank charges", 15000],
                ["Total", 465000],
            ]
        }])
        note = extract_finance_costs(xlsx)
        assert note is not None
        assert len(note.lines) == 2
        assert note.lines[0].value == Decimal(450000)
        assert note.lines[1].value == Decimal(15000)

    def test_extract_finance_costs_missing(self, tmp_path):
        """Returns None when no finance costs note found."""
        xlsx = _make_synthetic_xlsx(tmp_path, [{
            "title": "Note PL",
            "rows": [
                ["Particulars", "2025"],
                ["Other expenses", ""],
                ["Admin", 100000],
                ["Total", 100000],
            ]
        }])
        note = extract_finance_costs(xlsx)
        assert note is None


class TestEPSExtraction:
    """D5: EPS extraction."""

    def test_extract_eps_synthetic(self, tmp_path):
        xlsx = _make_synthetic_xlsx(tmp_path, [{
            "title": "Note EPS",
            "rows": [
                ["Earnings per share", "31 March 2025"],
                ["Basic", 23.45],
                ["Diluted", 22.10],
            ]
        }])
        note = extract_eps(xlsx)
        assert note is not None
        assert note.basic == Decimal("23.45")
        assert note.diluted == Decimal("22.10")

    def test_extract_eps_basic_only(self, tmp_path):
        xlsx = _make_synthetic_xlsx(tmp_path, [{
            "title": "Note EPS",
            "rows": [
                ["Earnings per equity share", "For the year ended 31 March 2025"],
                ["Basic", 23.45],
            ]
        }])
        note = extract_eps(xlsx)
        assert note is not None
        assert note.basic == Decimal("23.45")
        assert note.diluted is None

    def test_eps_facts_from_profile(self, db):
        """D5: eps_facts reads from profile and emits valid facts."""
        profile = {"eps": {"basic": "23.45", "diluted": "22.10"}}
        facts = eps_facts(profile, db)
        by_el = {f.element: f for f in facts}
        assert "BasicEarningPerEquityShare" in by_el
        assert by_el["BasicEarningPerEquityShare"].value == "23.45"
        assert by_el["BasicEarningPerEquityShare"].context_id == "D_CY"
        assert not by_el["BasicEarningPerEquityShare"].is_nil

    def test_eps_facts_nil_when_missing(self, db):
        """D5: eps_facts emits nil when no EPS value available."""
        facts = eps_facts({}, db)
        by_el = {f.element: f for f in facts}
        assert "BasicEarningPerEquityShare" in by_el
        assert by_el["BasicEarningPerEquityShare"].is_nil


class TestCFSMethodDetection:
    """D7: CFS method detection (indirect vs direct)."""

    def test_indirect_method_detected(self):
        items = [
            LineItem("Cash Flow from Operating Activities", "CFS",
                     cy_value=Decimal(100000)),
            LineItem("Net Profit for the year", "CFS",
                     cy_value=Decimal(120000)),
        ]
        assert _detect_cfs_method(items) == "indirect"

    def test_direct_method_detected(self):
        items = [
            LineItem("Cash Flow from Operating Activities", "CFS",
                     cy_value=Decimal(100000)),
            LineItem("Cash received from customers", "CFS",
                     cy_value=Decimal(500000)),
        ]
        assert _detect_cfs_method(items) == "direct"

    def test_unknown_when_no_cfs(self):
        items = [
            LineItem("Revenue from Operations", "PL",
                     cy_value=Decimal(500000)),
        ]
        assert _detect_cfs_method(items) == "unknown"

    def test_unknown_when_no_signals(self):
        items = [
            LineItem("Cash Flow from Operating Activities", "CFS",
                     cy_value=Decimal(100000)),
            LineItem("Some other item", "CFS",
                     cy_value=Decimal(200000)),
        ]
        assert _detect_cfs_method(items) == "unknown"


class TestRelatedPartyFacts:
    """D4: Related-party transaction fact generation."""

    def test_related_party_transaction_facts_structure(self, db):
        """Verify context structure: typed dim with party name."""
        profile = {
            "cin": CIN,
            "related_party_transactions": [
                {
                    "party_name": "ABC Pvt Ltd",
                    "relationship": "Subsidiary",
                    "nature": "Purchases of goods",
                    "amount_cy": 5000000,
                    "amount_py": 3000000,
                }
            ]
        }
        rp = _rp()
        ctxs, facts = related_party_transaction_facts(profile, db, rp)
        assert len(ctxs) == 1
        assert len(facts) >= 1
        ctx = ctxs[0]
        assert ctx.is_dimensional()
        # Must have a TypedDim with the party name
        typed_dims = [d for d in ctx.dims if isinstance(d, TypedDim)]
        assert len(typed_dims) == 1
        assert typed_dims[0].value == "ABC Pvt Ltd"
        assert facts[0].element == "PurchasesOfGoodsRelatedPartyTransactions"

    def test_related_party_empty_list(self, db):
        """No transactions -> no facts."""
        profile = {"cin": CIN, "related_party_transactions": []}
        rp = _rp()
        ctxs, facts = related_party_transaction_facts(profile, db, rp)
        assert ctxs == []
        assert facts == []

    def test_related_party_no_transactions_key(self, db):
        """Missing key -> no facts."""
        profile = {"cin": CIN}
        rp = _rp()
        ctxs, facts = related_party_transaction_facts(profile, db, rp)
        assert ctxs == []
        assert facts == []

    def test_related_party_service_received(self, db):
        """Service nature maps to ServicesReceived... element."""
        profile = {
            "cin": CIN,
            "related_party_transactions": [
                {
                    "party_name": "XYZ Ltd",
                    "nature": "service received for management fees",
                    "amount_cy": 1000000,
                }
            ]
        }
        rp = _rp()
        ctxs, facts = related_party_transaction_facts(profile, db, rp)
        assert any(f.element == "ServicesReceivedRelatedPartyTransactions"
                   for f in facts)


class TestMovementFacts:
    """D8: Prior-year (I_PPY) movement comparatives."""

    def test_movement_facts_disabled_by_default(self, db):
        """D8: movement_facts returns empty when flag is false (default)."""
        profile = {"cin": CIN}
        rp = _rp()
        ctxs, facts = movement_facts(profile, db, rp)
        assert ctxs == []
        assert facts == []

    def test_movement_facts_enabled_no_xlsx(self, db):
        """D8: when enabled but no xlsx, returns empty (no PPE data)."""
        from engine.profile import DEFAULT_FIELDS
        import json
        # Temporarily enable the flag
        with open(DEFAULT_FIELDS) as f:
            data = json.load(f)
        orig = data.get("flags", {}).get("emit_fy2_movements", False)
        data.setdefault("flags", {})["emit_fy2_movements"] = True
        with open(DEFAULT_FIELDS, "w") as f:
            json.dump(data, f, indent=2)
        try:
            profile = {"cin": CIN}
            rp = _rp()
            ctxs, facts = movement_facts(profile, db, rp)
            # No xlsx -> no PPE extraction -> empty
            assert ctxs == []
            assert facts == []
        finally:
            # Restore
            data["flags"]["emit_fy2_movements"] = orig
            with open(DEFAULT_FIELDS, "w") as f:
                json.dump(data, f, indent=2)


class TestFTSScore:
    """D1: FTS scoring helper."""

    def test_fts_score_exact_match(self):
        assert _fts_score("Plant and Machinery", "Plant and Machinery") == 1.0

    def test_fts_score_partial_match(self):
        score = _fts_score("Plant Boiler", "Plant and Machinery")
        assert 0 < score < 1

    def test_fts_score_no_match(self):
        score = _fts_score("Furniture", "Plant and Machinery")
        assert score == 0.0

    def test_fts_score_empty_query(self):
        assert _fts_score("", "anything") == 0.0


class TestInvestmentElements:
    """D6: Verify investment elements exist in taxonomy.db."""

    def test_current_investments_in_db(self, db):
        assert db.element("CurrentInvestments") is not None

    def test_noncurrent_investments_in_db(self, db):
        assert db.element("NoncurrentInvestments") is not None

    def test_investment_elements_are_instant(self, db):
        for name in ("CurrentInvestments", "NoncurrentInvestments"):
            e = db.element(name)
            assert e["period_type"] == "instant"


class TestClassificationNotesIntegrity:
    """Verify all classification_notes entries have valid elements and axes."""

    def test_all_classification_notes_valid(self, db):
        notes = load_classification_notes(db)
        assert len(notes) > 0
        for n in notes:
            assert db.element(n["element"]) is not None, \
                f"element {n['element']!r} not in DB (note {n['id']})"
            for ax in n["axes"]:
                local = ax["qname"].split(":")[-1]
                assert db.element(local) is not None, \
                    f"axis {local!r} not in DB (note {n['id']})"

    def test_borrowings_notes_have_axes(self, db):
        """Borrowings notes must have axes (time period, classification)."""
        notes = load_classification_notes(db)
        lt = next((n for n in notes if n["id"] == "borrowings_long_term"), None)
        assert lt is not None
        assert len(lt["axes"]) >= 2
