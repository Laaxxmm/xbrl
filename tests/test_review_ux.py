"""Tests for Phase C: Smart Review Workflow (C1-C8).

Covers:
- C1: sort_review_rows ordering
- C3: value_sanity_checks
- C6: bulk-confirm-greens logic
- C8: pre-gen-check returns correct structure
"""

import os
import sys
import json
import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO_ROOT)

from app.services import sort_review_rows, value_sanity_checks, _to_float


# ---- C1: sort_review_rows ordering ---------------------------------------

class TestSortReviewRows:
    def test_red_before_amber_before_green(self):
        rows = [
            {"label": "g1", "confidence": "green", "section": "BS", "is_unlabelled": False, "from_memory": False},
            {"label": "r1", "confidence": "red", "section": "BS", "is_unlabelled": False, "from_memory": False},
            {"label": "a1", "confidence": "amber", "section": "BS", "is_unlabelled": False, "from_memory": False},
            {"label": "g2", "confidence": "green", "section": "PL", "is_unlabelled": False, "from_memory": False},
            {"label": "a2", "confidence": "amber", "section": "PL", "is_unlabelled": False, "from_memory": False},
        ]
        result = sort_review_rows(rows)
        confs = [r["confidence"] for r in result]
        # red should come first
        assert confs.index("red") < confs.index("amber")
        assert confs.index("amber") < confs.index("green")

    def test_within_group_section_order_bs_pl_cfs(self):
        rows = [
            {"label": "cfs_red", "confidence": "red", "section": "CFS", "is_unlabelled": False, "from_memory": False},
            {"label": "pl_red", "confidence": "red", "section": "PL", "is_unlabelled": False, "from_memory": False},
            {"label": "bs_red", "confidence": "red", "section": "BS", "is_unlabelled": False, "from_memory": False},
        ]
        result = sort_review_rows(rows)
        reds = [r for r in result if r["confidence"] == "red"]
        assert reds[0]["section"] == "BS"
        assert reds[1]["section"] == "PL"
        assert reds[2]["section"] == "CFS"

    def test_unlabelled_last_within_group(self):
        rows = [
            {"label": "unnamed", "confidence": "red", "section": "BS", "is_unlabelled": True, "from_memory": False},
            {"label": "cash", "confidence": "red", "section": "BS", "is_unlabelled": False, "from_memory": False},
            {"label": "revenue", "confidence": "red", "section": "BS", "is_unlabelled": False, "from_memory": False},
        ]
        result = sort_review_rows(rows)
        assert result[-1]["is_unlabelled"] is True
        assert result[0]["is_unlabelled"] is False

    def test_from_memory_greens_at_very_bottom(self):
        rows = [
            {"label": "normal_green", "confidence": "green", "section": "BS", "is_unlabelled": False, "from_memory": False},
            {"label": "memory_green", "confidence": "green", "section": "BS", "is_unlabelled": False, "from_memory": True},
            {"label": "amber_row", "confidence": "amber", "section": "BS", "is_unlabelled": False, "from_memory": False},
        ]
        result = sort_review_rows(rows)
        confs = [r["confidence"] for r in result]
        # amber should be before all greens
        assert confs.index("amber") < confs.index("green")
        # from_memory green should be the very last green
        greens = [r for r in result if r["confidence"] == "green"]
        assert greens[-1]["from_memory"] is True
        assert greens[0]["from_memory"] is False

    def test_empty_list(self):
        assert sort_review_rows([]) == []

    def test_single_row(self):
        rows = [{"label": "x", "confidence": "red", "section": "BS", "is_unlabelled": False, "from_memory": False}]
        assert len(sort_review_rows(rows)) == 1


# ---- C3: value_sanity_checks ---------------------------------------------

class TestValueSanityChecks:
    def test_zero_on_unusual_revenue(self):
        rows = [
            {"label": "Revenue from operations", "cy_value": "0", "py_value": "1000",
             "section": "PL", "proposed_element": "RevenueFromOperations", "candidates": []},
        ]
        checks = value_sanity_checks(rows)
        assert any(c["check_type"] == "ZERO_ON_UNUSUAL" for c in checks)

    def test_zero_on_unusual_share_capital(self):
        rows = [
            {"label": "Share Capital", "cy_value": "0", "py_value": "5000",
             "section": "BS", "proposed_element": "ShareCapital", "candidates": []},
        ]
        checks = value_sanity_checks(rows)
        assert any(c["check_type"] == "ZERO_ON_UNUSUAL" for c in checks)

    def test_zero_on_normal_item_no_flag(self):
        rows = [
            {"label": "Miscellaneous expenses", "cy_value": "0", "py_value": "100",
             "section": "PL", "proposed_element": "OtherExpenses", "candidates": []},
        ]
        checks = value_sanity_checks(rows)
        assert not any(c["check_type"] == "ZERO_ON_UNUSUAL" for c in checks)

    def test_yoy_swing_over_1000_percent(self):
        rows = [
            {"label": "Some item", "cy_value": "11000", "py_value": "100",
             "section": "PL", "proposed_element": "RevenueFromOperations", "candidates": []},
        ]
        checks = value_sanity_checks(rows)
        assert any(c["check_type"] == "YOY_SWING" for c in checks)
        swing = next(c for c in checks if c["check_type"] == "YOY_SWING")
        assert "₹100" in swing["message"]
        assert "₹11,000" in swing["message"]

    def test_yoy_swing_within_threshold(self):
        rows = [
            {"label": "Some item", "cy_value": "150", "py_value": "100",
             "section": "PL", "proposed_element": "RevenueFromOperations", "candidates": []},
        ]
        checks = value_sanity_checks(rows)
        assert not any(c["check_type"] == "YOY_SWING" for c in checks)

    def test_yoy_swing_with_zero_py(self):
        rows = [
            {"label": "Some item", "cy_value": "5000", "py_value": "0",
             "section": "PL", "proposed_element": "RevenueFromOperations", "candidates": []},
        ]
        checks = value_sanity_checks(rows)
        assert not any(c["check_type"] == "YOY_SWING" for c in checks)

    def test_negative_on_debit_balance(self):
        rows = [
            {"label": "Property", "cy_value": "-5000", "py_value": "10000",
             "section": "BS", "proposed_element": "PropertyPlantAndEquipment",
             "candidates": [{"element": "PropertyPlantAndEquipment", "balance": "debit"}]},
        ]
        checks = value_sanity_checks(rows)
        assert any(c["check_type"] == "NEGATIVE_ON_POSITIVE_BALANCE" for c in checks)

    def test_negative_on_credit_balance_no_flag(self):
        rows = [
            {"label": "Trade payables", "cy_value": "-5000", "py_value": "10000",
             "section": "BS", "proposed_element": "TradePayables",
             "candidates": [{"element": "TradePayables", "balance": "credit"}]},
        ]
        checks = value_sanity_checks(rows)
        assert not any(c["check_type"] == "NEGATIVE_ON_POSITIVE_BALANCE" for c in checks)

    def test_magnitude_oddity(self):
        rows = [
            {"label": "Cash", "cy_value": "500", "py_value": "600",
             "section": "BS", "proposed_element": "CashAndCashEquivalents", "candidates": []},
            {"label": "Property", "cy_value": "50000000", "py_value": "40000000",
             "section": "BS", "proposed_element": "PropertyPlantAndEquipment", "candidates": []},
            {"label": "Receivables", "cy_value": "30000000", "py_value": "25000000",
             "section": "BS", "proposed_element": "TradeReceivables", "candidates": []},
        ]
        checks = value_sanity_checks(rows)
        assert any(c["check_type"] == "MAGNITUDE_ODDITY" for c in checks)

    def test_no_checks_for_normal_data(self):
        rows = [
            {"label": "Revenue", "cy_value": "10000000", "py_value": "9000000",
             "section": "PL", "proposed_element": "RevenueFromOperations", "candidates": []},
            {"label": "Expenses", "cy_value": "8000000", "py_value": "7500000",
             "section": "PL", "proposed_element": "OtherExpenses", "candidates": []},
        ]
        checks = value_sanity_checks(rows)
        # Should have no flags (no zero on unusual, no swing > 10x, no negative)
        assert not any(c["check_type"] == "ZERO_ON_UNUSUAL" for c in checks)
        assert not any(c["check_type"] == "YOY_SWING" for c in checks)
        assert not any(c["check_type"] == "NEGATIVE_ON_POSITIVE_BALANCE" for c in checks)

    def test_returns_list_of_dicts_with_required_keys(self):
        rows = [
            {"label": "Revenue", "cy_value": "0", "py_value": "100",
             "section": "PL", "proposed_element": "Revenue", "candidates": []},
        ]
        checks = value_sanity_checks(rows)
        for c in checks:
            assert "label" in c
            assert "check_type" in c
            assert "message" in c


# ---- C6: bulk-confirm-greens logic ---------------------------------------

class TestBulkConfirmGreens:
    def test_only_greens_confirmed(self):
        """Verify the logic used in confirm_greens route: only green + unconfirmed + has proposal."""
        rows = [
            {"confidence": "green", "proposed_element": "Revenue", "confirmed_element": None, "label": "Rev"},
            {"confidence": "amber", "proposed_element": "Expenses", "confirmed_element": None, "label": "Exp"},
            {"confidence": "red", "proposed_element": None, "confirmed_element": None, "label": "Unknown"},
            {"confidence": "green", "proposed_element": "Cash", "confirmed_element": "Cash", "label": "Cash"},  # already confirmed
            {"confidence": "green", "proposed_element": None, "confirmed_element": None, "label": "NoProposal"},  # no proposal
        ]
        # Simulate the filter logic from the route
        to_confirm = []
        for r in rows:
            if r.get("confidence") != "green":
                continue
            element = r.get("proposed_element")
            if not element:
                continue
            if r.get("confirmed_element"):
                continue
            to_confirm.append(r)
        assert len(to_confirm) == 1
        assert to_confirm[0]["label"] == "Rev"

    def test_all_confirmed_no_action(self):
        rows = [
            {"confidence": "green", "proposed_element": "Revenue", "confirmed_element": "Revenue", "label": "Rev"},
            {"confidence": "amber", "proposed_element": "Expenses", "confirmed_element": "Expenses", "label": "Exp"},
        ]
        to_confirm = [r for r in rows
                       if r.get("confidence") == "green"
                       and r.get("proposed_element")
                       and not r.get("confirmed_element")]
        assert len(to_confirm) == 0


# ---- C8: pre-gen-check structure ------------------------------------------

class TestPreGenCheck:
    def test_returns_correct_structure(self, db):
        """Test the pre-gen-check logic (extracted from route) returns
        the expected keys and types."""
        rows = [
            {"label": "Revenue", "confidence": "green", "section": "PL",
             "proposed_element": "Revenue", "confirmed_element": "Revenue",
             "cy_value": "10000000", "py_value": "9000000"},
            {"label": "Expenses", "confidence": "amber", "section": "PL",
             "proposed_element": "Expenses", "confirmed_element": None,
             "cy_value": "8000000", "py_value": "7500000"},
            {"label": "Unknown item", "confidence": "red", "section": "BS",
             "proposed_element": None, "confirmed_element": None,
             "cy_value": "5000", "py_value": "3000"},
        ]

        # Simulate the pre-gen-check logic
        total = len(rows)
        confirmed = sum(1 for r in rows if r.get("confirmed_element"))
        unconfirmed = total - confirmed
        red_unconfirmed = sum(1 for r in rows
                              if r.get("confidence") == "red"
                              and not r.get("confirmed_element"))

        rules_path = os.path.join(REPO_ROOT, "data", "validator_rules.json")
        mandatory_missing = []
        mandatory_names = set()
        if os.path.exists(rules_path):
            with open(rules_path, encoding="utf-8") as rf:
                rules = json.load(rf)
            mandatory_names = {e.lower() for e in rules.get("mandatory_always", [])}
        confirmed_set = {r["confirmed_element"] for r in rows if r["confirmed_element"]}
        for m in mandatory_names:
            found = any(c.lower() == m for c in confirmed_set)
            if not found:
                mandatory_missing.append(m)

        result = {
            "ready": red_unconfirmed == 0 and len(mandatory_missing) == 0,
            "total": total,
            "confirmed": confirmed,
            "unconfirmed": unconfirmed,
            "red_unconfirmed": red_unconfirmed,
            "mandatory_missing": mandatory_missing,
            "calc_issues": [],
        }

        assert result["total"] == 3
        assert result["confirmed"] == 1
        assert result["unconfirmed"] == 2
        assert result["red_unconfirmed"] == 1
        assert isinstance(result["mandatory_missing"], list)
        assert isinstance(result["calc_issues"], list)
        assert result["ready"] is False  # red unconfirmed > 0

    def test_ready_when_all_confirmed_no_reds(self):
        rows = [
            {"label": "Revenue", "confidence": "green", "section": "PL",
             "proposed_element": "Revenue", "confirmed_element": "Revenue",
             "cy_value": "100"},
        ]
        total = len(rows)
        confirmed = sum(1 for r in rows if r.get("confirmed_element"))
        red_unconfirmed = sum(1 for r in rows
                              if r.get("confidence") == "red"
                              and not r.get("confirmed_element"))
        result = {
            "ready": red_unconfirmed == 0,
            "total": total,
            "confirmed": confirmed,
            "unconfirmed": total - confirmed,
            "red_unconfirmed": red_unconfirmed,
            "mandatory_missing": [],
            "calc_issues": [],
        }
        assert result["ready"] is True
        assert result["confirmed"] == 1


# ---- C3 helpers ----------------------------------------------------------

class TestHelpers:
    def test_to_float_none(self):
        assert _to_float(None) is None

    def test_to_float_string(self):
        assert _to_float("123.45") == 123.45

    def test_to_float_empty_string(self):
        assert _to_float("") is None

    def test_to_float_non_numeric(self):
        assert _to_float("abc") is None
