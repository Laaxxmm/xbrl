# TODO.md — xbrl-cs-tool phase tracker

> Updated by Claude Code at the end of every working session.
> Phases run strictly in order per HANDOFF.md Section 8.

## Phase 1 — Taxonomy indexer (pre-built package)
- [x] indexer.py + query.py delivered and smoke-tested on synthetic test_taxonomy/

## Phase 1H — Harden indexer against real taxonomy  ← CURRENT
- [ ] Write tests/test_indexer.py from HANDOFF Section 5 Loop A (assertions first)
- [ ] Run indexer on real taxonomy/ → data/taxonomy.db
- [ ] Loop A green twice in a row: counts (elements ≥ 2500, labels ≥ 5000, calc arcs ≥ 1000) + 20 canned searches hit expected top-3
- [ ] Log real element/label/arc counts here
- [ ] Commit

**Counts (to fill):** elements = ?, labels = ?, calc arcs = ?

## Phase 2 — Matcher + mapping memory
- [ ] Not started (blocked on 1H)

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
