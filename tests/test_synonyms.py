"""Tests for matcher.normalize and matcher.synonyms.

Element names asserted here are checked to resolve in taxonomy.db within the
tests themselves (CLAUDE.md rule 2): the synonym targets must be real.
"""

import json
import os

import pytest

from matcher.normalize import normalize_label, tokens
from matcher.synonyms import build_seed, SynonymTable, LEGACY_MAPPINGS, SYNONYMS_PATH


# ---------------------------------------------------------------- normalize
@pytest.mark.parametrize("raw,expected", [
    ("Sundry Debtors", "sundry debtors"),
    ("Reserves & Surplus", "reserves and surplus"),
    ("Property, plant and equipment", "property plant and equipment"),
    ("Shareholders' Funds", "shareholders funds"),
    ("Shareholder's Funds", "shareholders funds"),       # possessive collapses
    ("Profit/(loss) for the period", "profit loss for the period"),
    ("Cash & Bank Balances", "cash and bank balances"),
    ("  Trade   Receivables  ", "trade receivables"),
    ("(increase)/decrease in stock", "increase decrease in stock"),
    ("TRADE PAYABLES", "trade payables"),
    ("", ""),
    (None, ""),
])
def test_normalize_basic(raw, expected):
    assert normalize_label(raw) == expected


@pytest.mark.parametrize("raw,expected", [
    ("(a) Tangible assets", "tangible assets"),
    ("3. Share capital", "share capital"),
    ("3) Share capital", "share capital"),
    ("Note 5 Trade receivables", "trade receivables"),
    ("iv) Other income", "other income"),
    ("(a) (i) Buildings", "buildings"),
])
def test_normalize_strips_leading_enumeration(raw, expected):
    assert normalize_label(raw) == expected


@pytest.mark.parametrize("label", [
    "Other income", "Interest expense", "Inventories", "Total assets",
    "Cost of materials consumed", "Other current assets",
])
def test_normalize_does_not_eat_real_leading_words(label):
    # a multi-letter first word must survive intact
    assert normalize_label(label).split()[0] == label.lower().split()[0]


def test_normalize_idempotent():
    for s in ["Reserves & Surplus", "(a) Tangible assets", "Profit/(loss)"]:
        once = normalize_label(s)
        assert normalize_label(once) == once


def test_tokens():
    assert tokens("Reserves & Surplus") == ["reserves", "and", "surplus"]
    assert tokens("") == []


# ---------------------------------------------------------------- synonyms
def test_synonyms_file_exists_and_is_db_valid(db):
    """The committed data/synonyms.json must load fail-closed against the DB."""
    assert os.path.exists(SYNONYMS_PATH), "run `python -m matcher.synonyms`"
    table = SynonymTable.load(SYNONYMS_PATH, db)
    assert table.phrase_count >= 200, table.phrase_count


def test_indian_terminology_expands(db):
    """The whole point: Indian terms reach the taxonomy element."""
    table = SynonymTable.load(SYNONYMS_PATH, db)
    cases = {
        "sundry debtors": "TradeReceivables",
        "sundry creditors": "TradePayables",
        "net block": "TangibleAssets",
        "ppe": "TangibleAssets",
        "pat": "ProfitLossForPeriod",
        "turnover": "RevenueFromSaleOfProducts",
        "staff cost": "EmployeeBenefitExpense",
    }
    for phrase, element in cases.items():
        assert element in table.expand(phrase), \
            f"{phrase!r} did not expand to {element!r}; got {table.expand(phrase)}"
        # and the target must really exist in the taxonomy
        assert db.element(element) is not None, f"{element} absent from DB"


def test_expand_is_normalization_insensitive(db):
    table = SynonymTable.load(SYNONYMS_PATH, db)
    assert table.expand("Sundry Debtors") == table.expand("  sundry  debtors ")
    assert "TradeReceivables" in table.expand("SUNDRY DEBTORS")


def test_unknown_phrase_expands_empty(db):
    table = SynonymTable.load(SYNONYMS_PATH, db)
    assert table.expand("completely unrelated gibberish xyz") == set()


def test_build_seed_drops_only_db_absent_elements(db):
    seed = build_seed(LEGACY_MAPPINGS, db)
    # every kept synonym resolves in the DB
    for entry in seed["synonyms"]:
        assert db.element(entry["element"]) is not None, entry
    # every dropped element genuinely does NOT resolve (justifies the drop)
    for el in seed["dropped"]:
        assert db.element(el) is None, f"{el} was dropped but exists in DB"


def test_load_fails_closed_on_stale_element(db, tmp_path):
    """A synonyms file naming a non-existent element must raise, not warn."""
    bad = tmp_path / "synonyms.json"
    bad.write_text(json.dumps({"synonyms": [
        {"phrase": "made up line", "element": "ThisElementDoesNotExist",
         "source": "test"}]}))
    with pytest.raises(LookupError):
        SynonymTable.load(str(bad), db)


def test_load_fails_closed_on_an_unknown_statement(db, tmp_path):
    """A section-scoped synonym must name a real statement, or it would never
    fire (a silent no-op is worse than a build error)."""
    bad = tmp_path / "synonyms.json"
    bad.write_text(json.dumps({"synonyms": [
        {"phrase": "cash", "element": "CashOnHand", "source": "test",
         "section": "PROFIT_AND_LOSS"}]}))
    with pytest.raises(LookupError):
        SynonymTable.load(str(bad), db)


def test_ambiguous_phrase_may_map_to_several(db):
    """A phrase legacy mapped to >1 element keeps all candidates — the
    classifier disambiguates, the table never decides."""
    table = SynonymTable.load(SYNONYMS_PATH, db)
    # at least one phrase in the seed is ambiguous; the structure must allow it
    multi = [p for p in table._map if len(table._map[p]) > 1]
    # not a hard requirement on count, but expand() must return a set
    assert isinstance(table.expand("sundry debtors"), set)
    # if any ambiguous phrase exists, every element it maps to is real
    for p in multi:
        for el, _section in table._map[p]:
            assert db.element(el) is not None


def test_curated_cash_synonyms_point_at_the_filed_elements(db):
    """Audit (24 Oct): 'cash in hand' and 'cash and cash equivalents' both
    inherited the legacy target CashAndBankBalances (the BS aggregate). The
    accepted filings (Syeds / HPL / Skynet) use CashOnHand for the cash-in-hand
    line, CashAndBankBalances for the BALANCE-SHEET cash line and
    CashAndCashEquivalents for the CASH-FLOW closing balance — the same words
    mean different elements in different statements."""
    table = SynonymTable.load(SYNONYMS_PATH, db)
    assert table.expand("cash in hand") == {"CashOnHand"}
    assert table.expand("cash and cash equivalents", "BS") == {"CashAndBankBalances"}
    assert table.expand("cash and cash equivalents", "CFS") == {"CashAndCashEquivalents"}
    # with no statement, the phrase-wide (legacy) mapping still applies
    assert table.expand("cash and cash equivalents") == {"CashAndBankBalances"}
    assert "CashAndBankBalances" not in table.expand("cash in hand")


def test_cash_flow_opening_and_closing_rows_name_the_cash_element(db):
    """The standard Schedule III opening/closing rows, in the singular/plural
    workbook spellings; FTS alone proposed an unclaimed-deposits element for
    'at the end of year'."""
    table = SynonymTable.load(SYNONYMS_PATH, db)
    for phrase in ("cash and cash equivalent at the beginning of year",
                   "cash and cash equivalents at the beginning of the year",
                   "cash and cash equivalents at the beginning of period",
                   "cash and cash equivalent at the end of year",
                   "cash and cash equivalents at the end of the year",
                   "cash and cash equivalents at the end of period"):
        assert table.expand(phrase, "CFS") == {"CashAndCashEquivalents"}, phrase


def test_exact_synonym_leads_the_candidate_list_but_keeps_its_own_score(db):
    """Retrieval order follows the firm's table; the score (and therefore the
    honest FTS gap) does not. A synonym FTS ranked lower leads the list yet
    the row stays amber — never an invented green."""
    from matcher.retrieve import Retriever
    r = Retriever.from_db(db)
    cands = r.retrieve("Sundry debtors", limit=5, numeric_only=True)
    assert cands[0].element == "TradeReceivables"
    # FTS liked a different element better, so the gap is negative -> amber
    assert max(c.score for c in cands[1:]) > cands[0].score
    from app.services import make_matcher
    res = make_matcher(db, None).match("Sundry debtors", numeric_only=True,
                                       section="BS",
                                       expected_period_type="instant",
                                       expected_balance="debit")
    assert res.element == "TradeReceivables"
    assert res.confidence.level == "amber"
