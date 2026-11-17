"""Tests for matcher.memory — per-client confirmed mapping store."""

import json
import os

import pytest

from matcher.memory import ClientMemory, VALID_SOURCES

CIN = "U51909KA2021PTC153732"   # Syed Modern's CIN (from the golden filing)


@pytest.fixture
def mem(tmp_path):
    return ClientMemory(CIN, clients_root=str(tmp_path))


def test_fresh_memory_is_empty_and_writes_nothing(tmp_path):
    m = ClientMemory(CIN, clients_root=str(tmp_path))
    assert len(m) == 0
    assert m.lookup("trade receivables") is None
    # construction alone must not create files on disk
    assert not os.path.exists(m.path)


def test_confirm_then_lookup(mem):
    rec = mem.confirm("Sundry Debtors", "TradeReceivables",
                      source="manual", confirmed_by="laxman")
    assert rec["element"] == "TradeReceivables"
    got = mem.lookup("Sundry Debtors")
    assert got["element"] == "TradeReceivables"
    assert mem.element_for("Sundry Debtors") == "TradeReceivables"
    assert mem.has("Sundry Debtors")


def test_lookup_is_normalization_insensitive(mem):
    mem.confirm("Sundry Debtors", "TradeReceivables")
    assert mem.element_for("  sundry   debtors ") == "TradeReceivables"
    assert mem.element_for("SUNDRY DEBTORS") == "TradeReceivables"
    assert mem.element_for("Sundry Debtors") == "TradeReceivables"


def test_persistence_round_trip(tmp_path):
    m1 = ClientMemory(CIN, clients_root=str(tmp_path))
    m1.confirm("Sundry Debtors", "TradeReceivables", confirmed_by="laxman")
    # a brand-new instance for the same CIN must see it
    m2 = ClientMemory(CIN, clients_root=str(tmp_path))
    assert m2.element_for("Sundry Debtors") == "TradeReceivables"
    assert len(m2) == 1


def test_provenance_fields_complete(mem):
    rec = mem.confirm("Net profit", "ProfitLossForPeriod",
                      source="matcher", confidence="green",
                      model="claude-sonnet-4-6", prompt_hash="abc123",
                      confirmed_by="laxman", timestamp="2026-06-13T00:00:00+00:00")
    p = rec["provenance"]
    assert p["source"] == "matcher"
    assert p["confidence"] == "green"
    assert p["model"] == "claude-sonnet-4-6"
    assert p["prompt_hash"] == "abc123"
    assert p["timestamp"] == "2026-06-13T00:00:00+00:00"
    assert p["confirmed_by"] == "laxman"


def test_audit_log_grows_and_records_actions(mem):
    mem.confirm("Sundry Debtors", "TradeReceivables", timestamp="t1")
    mem.confirm("Net profit", "ProfitLossForPeriod", timestamp="t2")
    mem.remove("Sundry Debtors", timestamp="t3")
    log = mem.audit_log
    assert [e["action"] for e in log] == ["confirm", "confirm", "remove"]
    assert all("timestamp" in e["provenance"] for e in log)
    # removed mapping is gone but history is retained
    assert mem.lookup("Sundry Debtors") is None
    assert len(mem) == 1


def test_reconfirm_overwrites_mapping_but_keeps_history(mem):
    mem.confirm("Some line", "TradeReceivables", timestamp="t1")
    mem.confirm("Some line", "OtherCurrentAssets", timestamp="t2")  # CS corrected
    assert mem.element_for("Some line") == "OtherCurrentAssets"
    assert len(mem) == 1
    # both decisions survive in the audit log
    elems = [e["element"] for e in mem.audit_log if e["action"] == "confirm"]
    assert elems == ["TradeReceivables", "OtherCurrentAssets"]


def test_empty_label_rejected(mem):
    with pytest.raises(ValueError):
        mem.confirm("   ", "TradeReceivables")
    with pytest.raises(ValueError):
        mem.confirm("()", "TradeReceivables")   # punctuation-only -> empty key
    with pytest.raises(ValueError):
        mem.confirm("/ / /", "TradeReceivables")


def test_invalid_source_rejected(mem):
    with pytest.raises(ValueError):
        mem.confirm("x line", "TradeReceivables", source="guess")
    assert "manual" in VALID_SOURCES and "matcher" in VALID_SOURCES


def test_remove_missing_returns_false(mem):
    assert mem.remove("never mapped") is False


def test_db_validation_fails_closed(tmp_path, db):
    m = ClientMemory(CIN, clients_root=str(tmp_path), db=db)
    # real element is accepted
    m.confirm("Trade receivables", "TradeReceivables")
    # non-existent element is refused, fail closed
    with pytest.raises(LookupError):
        m.confirm("Made up", "ThisElementDoesNotExist")
    assert m.lookup("Made up") is None


def test_saved_file_is_valid_json_after_many_writes(tmp_path):
    m = ClientMemory(CIN, clients_root=str(tmp_path))
    for i in range(20):
        m.confirm(f"line item {i}", "OtherCurrentAssets", timestamp=f"t{i}")
    with open(m.path, "r", encoding="utf-8") as f:
        data = json.load(f)
    assert data["cin"] == CIN
    assert len(data["mappings"]) == 20
    assert len(data["audit_log"]) == 20


def test_same_caption_on_two_statements_is_two_decisions(tmp_path, db):
    """HPL: 'Trade payables' is a balance-sheet line AND a cash-flow movement.
    Each statement keeps its own confirmation; a caption-only record from
    before statement keys replays on BS/PL only where its period type fits —
    never in the cash flow; a statement-line marked 'not filed' wins."""
    from matcher.memory import ClientMemory
    m = ClientMemory("U00000KA2000PTC000000", clients_root=str(tmp_path), db=db)
    m.confirm("Trade payables", "TradePayables", confirmed_by="cs", section="BS")
    m.confirm("Trade payables", "AdjustmentsForIncreaseDecreaseInTradePayables", confirmed_by="cs",
              section="CFS")
    assert m.element_for("Trade payables", "BS") == "TradePayables"
    assert m.element_for("Trade payables", "CFS") == "AdjustmentsForIncreaseDecreaseInTradePayables"

    m.confirm("Revenue from operations", "RevenueFromOperations", confirmed_by="cs")
    # a caption-only (pre-statement) record is a PROPOSAL, never filed as-is
    assert m.element_for("Revenue from operations", "PL") is None
    assert m.lookup("Revenue from operations", "PL", legacy=True)["element"] == \
        "RevenueFromOperations"
    assert m.lookup("Revenue from operations", "BS", legacy=True) is None   # misfit
    assert m.lookup("Revenue from operations", "CFS", legacy=True) is None  # never

    m.exclude("Trade payables", confirmed_by="cs", section="BS")
    assert m.element_for("Trade payables", "BS") is None
    assert m.exclusion("Trade payables", "BS")["reason"] == ""
    assert m.exclusion("Trade payables", "CFS") is None
    assert m.element_for("Trade payables", "CFS") == "AdjustmentsForIncreaseDecreaseInTradePayables"
    rec = m.lookup("Trade payables", "CFS")
    assert rec["section"] == "CFS"
