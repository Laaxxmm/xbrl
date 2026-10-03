"""
Loop A — Index integrity tests (HANDOFF.md Section 5).

Builds data/taxonomy.db from the real taxonomy/ folder, then asserts:
  1. counts: elements >= 2500, labels >= 5000, calculation arcs >= 1000
  2. 20 canned CS-language searches each hit their expected element in the top 3
  3. the query API surfaces the fields downstream phases depend on

Every element name asserted here was verified to exist in
taxonomy/IN-GAAP/in-gaap-2016-03-31.xsd or taxonomy/IN-CA/in-ca-2016-03-31.xsd
(CLAUDE.md rule 2: tests assert against the real taxonomy via taxonomy.db).
"""

import os
import sys
import sqlite3

import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO_ROOT)

from taxonomy_index.indexer import index_taxonomy  # noqa: E402
from taxonomy_index.query import TaxonomyDB  # noqa: E402

TAXONOMY_DIR = os.path.join(REPO_ROOT, "taxonomy")
DB_PATH = os.path.join(REPO_ROOT, "data", "taxonomy.db")

# (CS-language query, expected element) — expected must rank in the top 3.
CANNED_SEARCHES = [
    ("revenue from operations", "RevenueFromOperations"),
    ("trade receivables", "TradeReceivables"),
    ("share capital", "ShareCapital"),
    ("cash and cash equivalents", "CashAndCashEquivalents"),
    ("inventories", "Inventories"),
    ("trade payables", "TradePayables"),
    ("profit before tax", "ProfitBeforeTax"),
    ("depreciation and amortisation expense",
     "DepreciationDepletionAndAmortisationExpense"),
    ("employee benefit expense", "EmployeeBenefitExpense"),
    ("finance costs", "FinanceCosts"),
    ("other income", "OtherIncome"),
    ("tangible assets", "TangibleAssets"),
    ("intangible assets", "IntangibleAssets"),
    ("long term borrowings", "LongTermBorrowings"),
    ("short term borrowings", "ShortTermBorrowings"),
    ("reserves and surplus", "ReservesAndSurplus"),
    ("deferred tax liabilities", "DeferredTaxLiabilitiesNet"),
    ("cost of materials consumed", "CostOfMaterialsConsumed"),
    ("corporate identity number", "CorporateIdentityNumber"),
    ("board of directors report", "DisclosureInBoardOfDirectorsReportExplanatoryTextBlock"),
]


@pytest.fixture(scope="session")
def built_path(tmp_path_factory):
    """A fresh build into a temp file — never over the shipped
    data/taxonomy.db, which the running app and other processes hold open
    (an in-place rebuild under them failed with 'disk I/O error')."""
    return str(tmp_path_factory.mktemp("index") / "taxonomy.db")


@pytest.fixture(scope="session")
def stats(built_path):
    return index_taxonomy(TAXONOMY_DIR, built_path)


@pytest.fixture(scope="session")
def db(stats, built_path):
    return TaxonomyDB(built_path)


def test_shipped_db_matches_a_fresh_build(db):
    """data/taxonomy.db (what the app reads) is not stale against the
    indexer + taxonomy: every table has the same rows as a fresh build."""
    shipped = TaxonomyDB(DB_PATH)
    for t in ("elements", "labels", "presentation", "calculation", "dimensions",
              "elrs", "typed_domains", "type_facets"):
        q = f"SELECT * FROM {t}"
        assert sorted(map(tuple, shipped.con.execute(q))) == \
            sorted(map(tuple, db.con.execute(q))), t


# ---------------------------------------------------------------- counts
def test_element_count(stats, db):
    assert stats["elements"] >= 2500, stats
    n = db.con.execute("SELECT COUNT(*) FROM elements").fetchone()[0]
    assert n >= 2500, f"only {n} elements in db"


def test_label_count(stats, db):
    assert stats["labels"] >= 5000, stats
    n = db.con.execute("SELECT COUNT(*) FROM labels").fetchone()[0]
    assert n >= 5000, f"only {n} labels in db"


def test_calculation_arc_count(stats, db):
    """The real C&I 2016 taxonomy holds exactly 960 calculation arcs
    (HANDOFF's >=1000 was a pre-build estimate). Assert the parser captures
    every arc present in the raw files, counted independently here."""
    import glob
    from lxml import etree
    raw = 0
    for f in glob.glob(os.path.join(TAXONOMY_DIR, "**", "*.xml"), recursive=True):
        try:
            raw += sum(1 for _ in etree.parse(f).getroot().iter(
                "{http://www.xbrl.org/2003/linkbase}calculationArc"))
        except etree.XMLSyntaxError:
            pass
    assert raw >= 900, f"sanity floor: only {raw} raw calculation arcs found"
    n = db.con.execute("SELECT COUNT(*) FROM calculation").fetchone()[0]
    assert n == raw, f"db has {n} calculation arcs, raw taxonomy has {raw}"
    assert stats["calculation_arcs"] == raw, stats


def test_presentation_and_definition_arcs_present(db):
    pres = db.con.execute("SELECT COUNT(*) FROM presentation").fetchone()[0]
    dims = db.con.execute("SELECT COUNT(*) FROM dimensions").fetchone()[0]
    assert pres >= 1000, f"only {pres} presentation arcs"
    assert dims >= 100, f"only {dims} definition arcs"


def test_elrs_indexed(db):
    elrs = db.elrs()
    assert len(elrs) >= 30, f"only {len(elrs)} ELRs"
    # every ELR used by presentation arcs must be a known role
    known = {e["uri"] for e in elrs}
    used = {r[0] for r in db.con.execute(
        "SELECT DISTINCT elr FROM presentation WHERE elr != ''")}
    missing = used - known
    assert not missing, f"presentation ELRs missing from elrs table: {sorted(missing)[:5]}"


# ---------------------------------------------------------------- searches
@pytest.mark.parametrize("query,expected", CANNED_SEARCHES,
                         ids=[q for q, _ in CANNED_SEARCHES])
def test_canned_search_top3(db, query, expected):
    hits = db.search(query, limit=15)
    names = [h["element_name"].split(" ")[0] for h in hits]
    assert expected in names[:3], (
        f"{expected!r} not in top-3 for {query!r}; got top-5 {names[:5]}")


# ---------------------------------------------------------------- API shape
def test_element_lookup_fields(db):
    el = db.element("RevenueFromOperations")
    assert el is not None
    assert el["period_type"] == "duration"
    assert el["data_type"] == "monetaryItemType"
    assert el["balance"] == "credit"
    assert el["namespace"], "namespace must be recorded for instance emission"
    assert el["qname"].endswith(":RevenueFromOperations")


def test_every_element_has_namespace_and_qname(db):
    bad = db.con.execute(
        "SELECT COUNT(*) FROM elements WHERE namespace IS NULL OR namespace=''"
        " OR qname IS NULL OR qname=''").fetchone()[0]
    assert bad == 0, f"{bad} elements lack namespace/qname"


def test_labels_language_separated(db):
    langs = {r[0] for r in db.con.execute("SELECT DISTINCT lang FROM labels")}
    assert "en" in langs
    # Hindi labels must not be tagged as English
    n_en = db.con.execute(
        "SELECT COUNT(*) FROM labels WHERE lang='en'").fetchone()[0]
    assert n_en >= 3000, f"only {n_en} English labels"


def test_calc_children_for_known_total(db):
    """Balance-sheet style rollup must be retrievable for validators."""
    kids = db.calc_children("Assets")
    assert kids, "Assets has no calculation children"
    assert all(k["weight"] in (1.0, -1.0) for k in kids)


def test_textblocks_flagged(db):
    n = db.con.execute(
        "SELECT COUNT(*) FROM elements WHERE is_text_block=1").fetchone()[0]
    assert n >= 100, f"only {n} text-block elements flagged"


def test_typed_dimension_domains_indexed(db):
    """The C&I 2016 schemas declare 44 typed-dimension domains (no
    substitutionGroup, referenced by axes via xbrldt:typedDomainRef).
    Phase 3 context generation for directors/auditors/banks needs them."""
    n = db.con.execute("SELECT COUNT(*) FROM typed_domains").fetchone()[0]
    assert n == 44, f"expected 44 typed domains, got {n}"
    # every typed axis must resolve to a declared domain — fail closed
    unresolved = db.con.execute(
        "SELECT COUNT(*) FROM elements e WHERE e.typed_domain_ref IS NOT NULL "
        "AND NOT EXISTS (SELECT 1 FROM typed_domains t "
        "                WHERE t.name = e.typed_domain_ref)").fetchone()[0]
    assert unresolved == 0, f"{unresolved} axes reference undeclared typed domains"
    # spot-check a known typed axis (verified in taxonomy/IN-CA/in-ca-2016-03-31.xsd)
    axis = db.element("KeyManagerialPersonnelsAndDirectorsAxis")
    assert axis and axis["typed_domain_ref"] == "KeyManagerialPersonnelsAndDirectorsDomain"
    dom = db.typed_domain("KeyManagerialPersonnelsAndDirectorsDomain")
    assert dom and dom["namespace"] and dom["qname"].endswith(
        ":KeyManagerialPersonnelsAndDirectorsDomain")


def test_typed_domains_not_searchable(db):
    """Typed domains are not fact concepts — they must never be offered
    as mapping candidates."""
    hits = db.search("banks domain", limit=15)
    names = {h["element_name"].split(" ")[0] for h in hits}
    in_dom = names & {r[0] for r in db.con.execute("SELECT name FROM typed_domains")}
    assert not in_dom, f"typed domains leaked into search: {in_dom}"
    in_el = db.con.execute(
        "SELECT COUNT(*) FROM elements WHERE name IN "
        "(SELECT name FROM typed_domains)").fetchone()[0]
    assert in_el == 0, "typed domains must not appear in elements table"


def test_abstract_elements_not_in_search(db):
    """Abstract headers must never be offered as mapping candidates."""
    row = db.con.execute(
        "SELECT COUNT(*) FROM element_search s JOIN elements e "
        "ON e.name = TRIM(SUBSTR(s.element_name, 1, "
        "  CASE WHEN INSTR(s.element_name,' ')>0 "
        "       THEN INSTR(s.element_name,' ')-1 "
        "       ELSE LENGTH(s.element_name) END)) "
        "WHERE e.abstract=1").fetchone()[0]
    assert row == 0, f"{row} abstract elements leaked into search index"


def test_type_facets_indexed(db):
    """Custom item types carry their restriction facets (verified in
    taxonomy/IN-CA/in-ca-types-2016-03-31.xsd): enumerations feed the company
    screen's dropdowns, patterns/lengths its format checks."""
    nature = db.type_facets(db.element("NatureOfReportStandaloneConsolidated")["data_type"])
    assert nature == {"enumeration": ["Standalone", "Consolidated"]}
    assert "Commercial and Industrial" in db.type_facets("IndustryType")["enumeration"]
    pan = db.type_facets("PANNumber")
    assert pan["length"] == ["10"] and pan["pattern"]
    assert db.type_facets("stringItemType") == {}          # built-in: no facets
    assert db.stats()["type_facets"] > 0
