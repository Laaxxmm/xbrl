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

## Phase 2 — Matcher + mapping memory  ✅ DONE (13 Jun 2026)
- [x] matcher/normalize.py — deterministic label normalization (shared)
- [x] matcher/synonyms.py + data/synonyms.json — 276 DB-validated phrase→element
      pairs seeded from the firm's legacy element_mappings.json; fail-closed loader
- [x] matcher/retrieve.py — FTS + synonym query-expansion + injection (recall only)
- [x] matcher/memory.py — per-client confirmed store, audit trail, fail-closed
- [x] matcher/classify.py — constrained index-only LLM choice, offline-testable
- [x] matcher/confidence.py — computed green/amber/red (Guardrail 5)
- [x] matcher/match.py — orchestrator (memory→retrieve→classify→confidence)
- [x] tests/build_gold_set.py + tests/test_loop_b.py — Loop B harness
- [x] 71 Phase-2 tests green; full suite 137 passed, 1 skipped (live LLM)

**Loop B metrics (gold set = 419 concepts filed in Syed Modern, 0 unresolved):**
- Standard-label retrieval (synonyms on): **top-1 = 0.990, top-5 = 0.998**
  → meets HANDOFF targets (top-1 ≥ 0.85, top-5 ≥ 0.98) ✅
- **Wrong-greens = 0** over all 419 (242 correct greens, 177 amber, 0 red).
  Proved as an *upper bound* for any classifier: confidence awards green only
  to the strict top-scored candidate, so a deterministic top-1 classifier
  bounds wrong-greens for the real LLM too — validated offline, no API. ✅
- Messy real-world labels (266 legacy variants): FTS-only top-5 = **0.647**
  (honest floor for unseen terminology); synonyms-on top-5 = **0.944**
  (partly in-sample — synonyms seeded from these patterns — so a wiring/
  improvement check, not a generalization number).

**Wired but pending external dependency (not blocking acceptance):**
- Live-LLM eval (`test_llm_classification_zero_wrong_greens_live`) is SKIPPED:
  needs `ANTHROPIC_API_KEY` in .env + `pip install anthropic`. Safety
  (zero wrong-greens) is already proved offline; the live test only measures
  LLM top-1 selection accuracy. Run it once a key is available.

**Findings surfaced for CS review (legacy mappings wrong for real taxonomy):**
- 6 legacy elements don't exist in C&I 2016 (recorded in data/synonyms.json
  `_dropped_legacy_elements`); 3 are renames (CWIP → TangibleAssetsCapital-
  WorkInProgress, etc.), 3 are genuine semantic gaps.
- Legacy maps "cash and cash equivalents" → CashAndBankBalances, but the
  golden filing uses CashAndCashEquivalents. The recall-only synonym scoring
  keeps this ambiguous case at amber (no wrong-green); confirm the intended
  cash element.

## Phase 3 — Engine refactor  ✅ DONE (13 Jun 2026)
- [x] engine/namespaces.py — ported config, verify_against_db()
- [x] engine/facts.py — neutral Fact + Unit, derive_unit from data type
- [x] engine/contexts.py — data-driven contexts (base periods + DB axis_members
      + typed dims); Context.signature() matches the diff harness
- [x] engine/instance.py — DB-verified emission, dimensions in xbrli:scenario
- [x] tests/regression/diff_instances.py — signature-based fact-set diff harness
- [x] Loop C: round-trip golden → engine → re-emit → diff CLEAN
- [x] 55 Phase-3 tests; full suite 182 passed, 1 skipped (live LLM)

**Loop C acceptance (regenerated Syed Modern vs golden):**
- Fact-set diff is **CLEAN**: 1,569 facts reproduced, signature-for-signature.
- DB-verified emission accepted **all 1,569 filed facts with zero raises** —
  every filed element/period/unit is consistent with taxonomy.db.
- Data-driven context generation proved against ground truth: generated base
  (D_CY/I_CY/D_PY/I_PY/I_PPY), explicit-dim (EquityShares1Member), and typed
  (related-party) context signatures all occur in the golden filing.

**Refactor corrections vs legacy (Section 4):**
- Legacy emitted dimensions in `xbrli:segment`; the MCA-accepted golden uses
  `xbrli:scenario`. Engine now emits scenario (would never have matched golden).
- Mapping removed from the engine (element_mapper killed); the engine takes
  already-resolved facts. Contexts derived data-driven, not hardcoded.
- Monolithic generator.py split into pure-function modules; no module state.

**SCOPE BOUNDARY (gated on Phase 4):** Loop C reconstructs contexts/units from
the golden, not from business inputs. Full Excel/PDF → facts regeneration is
Phase 4 extraction; the engine's forward path (derive_unit, generate_*_contexts)
is unit-tested but not yet driven end-to-end from source documents.

## Phase 4 — Extraction  ← NEXT
- [ ] Not started. Per HANDOFF Section 8: Excel template path first (read
      legacy parsers/smart_excel_parser.py + excel_parser.py), then pdfplumber
      tables, then python-docx textblocks. Source-coordinate tracking per
      figure (Guardrail 6). Accept when golden client's source docs → extracted
      line items match the golden XML figures to the rupee.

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
