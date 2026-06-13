# XBRL CS Tool — Phase 1: Taxonomy Index

## What this is
Parses the full MCA C&I Taxonomy 2016 (or Ind-AS) folder — XSD + label,
presentation, calculation, definition linkbases — into one SQLite DB
(`taxonomy.db`) with an FTS5 search index.

This single artifact powers:
- Constrained-retrieval matcher (Phase 2): `db.search()` returns candidates;
  the LLM only classifies among them, never invents element names
- Review-screen dropdowns: constrained to real elements only
- Calc validation (Phase 3): `db.calc_children()` for rollup checks
- Preview ordering: `db.statement_tree(elr)`
- Dimensional contexts: `db.axis_members(axis)`

## Run it (on your Mac, with the real taxonomy)
    pip install lxml
    python taxonomy_index/indexer.py "/path/to/CnI_Taxonomy2016" taxonomy.db

Expected for the real taxonomy: ~3,000+ elements, tens of thousands of
labels/arcs. Verified here against a synthetic taxonomy covering all
four linkbase types.

## Files
- taxonomy_index/indexer.py — parser/builder
- taxonomy_index/query.py   — TaxonomyDB API (matcher/UI/validators consume this)
- test_taxonomy/            — synthetic taxonomy used for the smoke test
