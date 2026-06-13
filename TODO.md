# TODO.md — xbrl-cs-tool phase tracker

> Updated by Claude Code at the end of every working session.
> Phases run strictly in order per HANDOFF.md Section 8.

## Phase 1 — Taxonomy indexer (pre-built package)
- [x] indexer.py + query.py delivered and smoke-tested on synthetic test_taxonomy/

## Phase 1H — Harden indexer against real taxonomy  ✅ DONE (13 Jun 2026)
- [x] tests/test_indexer.py written first (Loop A assertions + 20 canned searches + API-shape tests; 33 tests)
- [x] Indexer run on real taxonomy/ → data/taxonomy.db (5.7 MB, committed)
- [x] Loop A green twice in a row; synthetic test_taxonomy/ smoke still passes
- [x] Counts logged below
- [x] Committed

**Real counts:** elements = 3,618 · labels = 7,875 (3,937 en + 3,938 hi) ·
calculation arcs = 960 · presentation arcs = 3,816 · definition arcs = 2,811 ·
ELRs = 137 · typed domains = 44 · text blocks = 161

**Deviations from HANDOFF estimates (verified against raw files):**
- Calc arcs: the real C&I 2016 taxonomy holds exactly **960** calculation arcs,
  not ≥1000 (HANDOFF was a pre-build estimate). The test now independently
  counts arcs in the raw linkbases and asserts the DB captures 100% of them.

**Parser fixes made (Loop A iterations):**
1. `taxonomy/example.xsd` (a sample schema MCA ships inside the taxonomy)
   declared 9 namespace-less toy elements that shadowed real concepts
   (RevenueFromOperations, ReservesAndSurplus, ProfitBeforeTax…) via
   first-wins INSERT OR IGNORE. Fix: only declarations whose
   substitutionGroup resolves to item/hypercubeItem/dimensionItem are
   indexed as concepts.
2. 44 typed-dimension domains (AuditorsDomain, BanksDomain, KMP/Directors…)
   have no substitutionGroup and are now captured in a new `typed_domains`
   table; typed axes store `typed_domain_ref`, resolution is fail-closed
   (LookupError on dangling ref). Phase 3 typed contexts depend on this.
3. Element count stats no longer count duplicate-name inserts that were
   ignored.

## Phase 2 — Matcher + mapping memory  ← NEXT
- [ ] Not started. Exact next step: write `tests/build_gold_set.py` to extract
      (line-item label → element) pairs from data/golden/ XMLs, then
      matcher/retrieve.py per HANDOFF Section 8 Phase 2.

## Phase 3 — Engine refactor
- [ ] Not started

## Phase 4 — Extraction
- [ ] Not started

## Phase 5 — Validators
- [ ] Not started

## Phase 6 — Flask wizard
- [ ] Not started

## Phase 7 — Pilot hardening
- [ ] Not started

## Notes
- Golden filing in data/golden/: `Syeds Modern Rice Mills Financials310325.xml`
  (taken from ~/Downloads/Scripts/Tools/XBRL/New Syed modern mills/ — Lakshmanan
  to confirm this is the MCA-accepted filed version, and drop any other accepted
  XMLs into data/golden/).
- Source artifact locations differed from HANDOFF Section 2 (files had moved):
  taxonomy from `~/Downloads/Scripts/Tools/XBRL/1 - XBRL-All/XML generator/taxonomy`,
  legacy from `~/Projects/XBRL-Final-Execution` (verified identical to the
  Downloads copy).
