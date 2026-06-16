# HANDOFF.md — XBRL CS Tool: PRD & Claude Code Build Package

**Project:** XBRL filing tool for Company Secretaries — MCA AOC-4 XBRL, C&I Taxonomy 2016 (Ind-AS later)
**Owner:** Lakshmanan Annamalai, Indefine
**Date:** 13 June 2026
**Status:** Phase 1 (taxonomy indexer) built and smoke-tested. Phases 2–6 to be built in Claude Code.

---

## 1. Product Requirements (PRD)

### 1.1 One-line product
A web tool where a CS uploads audited financials and walks out with an MCA-validation-ready AOC-4 XBRL instance document after a ~10-minute review checkpoint — never seeing XBRL terminology.

### 1.2 Users
Company Secretaries and CA firms filing AOC-4 XBRL for companies under the XBRL mandate (listed companies and subsidiaries, paid-up capital ≥ ₹5 Cr, turnover ≥ ₹100 Cr, Ind-AS companies). They know AOC-4 language, not XBRL internals.

### 1.3 Core thesis
- Full pipeline automation is buildable; full *judgment* automation is not advisable. The MCA Validation Tool only checks structure and arithmetic, never meaning — wrong-but-valid tags file silently. Liability sits with the CS signature.
- Therefore: automate everything, but route human attention via confidence. Green = auto-folded, amber = "look at this", red = "you must decide".
- Year 2+ filings become near-deterministic via per-client mapping memory.
- Differentiators vs Webtel/KDK/DataTracks: faster first-year mapping (constrained LLM matcher) and a semantic/YoY anomaly layer no competitor has. Year-two carryforward is NOT a differentiator (they all have it).

### 1.4 The six-step wizard (UX spec)
1. **Start filing** — new vs returning client. Returning loads saved profile + last year's confirmed mappings. Pick taxonomy (C&I / Ind-AS) and FY.
2. **Upload documents** — labelled drop zones: audited financials (PDF/Word/Excel), notes, auditor's report, director's report. CIN entry → auto-fetch master data. Optional: last year's XBRL XML. Offer a clean Excel template as the reliable "fast path".
3. **Auto-process** — extraction → matcher → contexts/units → textblock segmentation. Plain-language progress only.
4. **Review & confirm** — THE product. Two-column: left = line item as it reads in their accounts; right = proposed MCA element in a searchable dropdown constrained to valid elements. Confidence colour-coding. Grouped by statement (BS → P&L → Notes → Reports). Semantic flags inline ("₹2L last year, ₹2Cr this year — confirm?").
5. **Validate & generate** — internal pre-checks (balance equation, mandatory elements, calc rollups, anomalies) with plain-English errors + jump-to-fix. Output: instance XML + human-readable preview PDF.
6. **Final gate** — instruct/automate run through MCA XBRL Validation Tool V5.1. Non-negotiable on every filing.

### 1.5 Out of scope (v1)
- Ind-AS taxonomy (architecture must allow it; build C&I first)
- AOC-4 CFS consolidated filings
- Cost audit (CRA-4) taxonomy
- Multi-tenant SaaS auth/billing (single-firm internal deployment first; harden later)

### 1.6 Success criteria
- A real client filing passes MCA Validation Tool V5.1 with zero structural errors
- ≥ 85% of line items auto-mapped green on a first-year filing, with zero wrong green mappings on the regression set
- Year-2 filing of a regression client requires < 5 manual confirmations
- A CS who has never seen XBRL completes a filing without asking what an element/context is

---

## 2. Folder Structure (set this up FIRST)

Everything lives under one root so desktop Claude / Claude Code sees it all:

```
/Users/lakshmanan/Projects/xbrl-cs-tool/
├── CLAUDE.md                  # hard operating rules (Section 7 below — copy verbatim)
├── HANDOFF.md                 # this file
├── TODO.md                    # live phase tracker, Claude Code updates it
│
├── taxonomy/                  # RAW MCA C&I Taxonomy 2016 files — READ-ONLY
│   └── (copy from ~/Downloads/XBRL-All/XML generator/taxonomy)
│
├── legacy/                    # the March generator — READ-ONLY reference
│   └── (copy from ~/Downloads/XBRL-Final-Execution)
│
├── taxonomy_index/            # Phase 1 — DONE (unzip xbrl_phase1_taxonomy_index.zip here)
│   ├── indexer.py
│   └── query.py
│
├── data/
│   ├── taxonomy.db            # built once by indexer.py — the single source of truth
│   ├── clients/               # per-client folders
│   │   └── <CIN>/
│   │       ├── profile.json   # company master, directors, auditor
│   │       ├── mappings.json  # confirmed mapping memory (line-item → element)
│   │       └── filings/<FY>/  # uploads, generated XML, preview PDF
│   └── golden/                # known-good filed XMLs (Syed Modern + others) for regression
│
├── engine/                    # Phase 3 — refactored generator (from legacy/)
│   ├── contexts.py
│   ├── facts.py
│   ├── instance.py            # XML emission (lxml)
│   └── excel_template.py
├── extraction/                # Phase 4 — PDF/Excel/DOCX → structured line items
├── matcher/                   # Phase 2 — constrained-retrieval matcher
│   ├── retrieve.py
│   ├── classify.py            # LLM call
│   ├── confidence.py
│   └── memory.py              # per-client mapping store
├── validators/                # Phase 5 — pre-validation engine
│   ├── structural.py          # mandatory elements, schema checks
│   ├── calculation.py         # calc-linkbase rollups
│   └── semantic.py            # YoY anomalies, sign checks, magnitude flags
├── app/                       # Phase 6 — Flask wizard
│   ├── app.py
│   ├── templates/
│   └── static/
└── tests/
    ├── test_indexer.py
    ├── test_matcher.py
    ├── test_engine.py
    ├── test_validators.py
    └── regression/            # golden-filing diff harness
```

**Manual prep before opening Claude Code (5 minutes):**
```bash
mkdir -p ~/Projects/xbrl-cs-tool && cd ~/Projects/xbrl-cs-tool
cp -R ~/Downloads/XBRL-All/"XML generator"/taxonomy ./taxonomy
cp -R ~/Downloads/XBRL-Final-Execution ./legacy
unzip ~/Downloads/xbrl_phase1_taxonomy_index.zip   # the Phase 1 package
mkdir -p data/clients data/golden engine extraction matcher validators app tests
git init && git add -A && git commit -m "scaffold + phase 1 + legacy + taxonomy"
```
Drop your already-filed, MCA-accepted XMLs (Syed Modern etc.) into `data/golden/`.

---

## 3. Tech Stack (fixed — do not let Claude Code substitute)

| Layer | Choice | Why |
|---|---|---|
| Language | Python 3.11+ | legacy engine is Python; ecosystem fit |
| XML | lxml | already proven in March generator |
| Taxonomy store | SQLite + FTS5 (`data/taxonomy.db`) | zero-ops, fast, Phase 1 already targets it |
| Excel I/O | openpyxl | existing template work |
| PDF extraction | pdfplumber (tables) + PyMuPDF/fitz (layout) | financials are mostly bordered tables |
| DOCX extraction | python-docx | auditor/director reports |
| LLM (matcher + extraction assist) | Anthropic API, claude-sonnet-4-6, temperature 0 | classification-only role; later swappable to Ollama on the Mac Mini |
| Web app | Flask + Jinja2 + HTMX + Alpine.js | server-rendered wizard, no SPA build complexity |
| App DB | SQLite (clients, filings, audit log) | same zero-ops rationale |
| PDF preview | WeasyPrint | HTML preview → PDF in one step |
| Tests | pytest | regression harness backbone |

**Explicitly rejected:** Node/Next.js for this product (engine is Python; don't split runtimes), Postgres (premature), LangChain/agent frameworks (the matcher is one constrained classification call, not an agent).

---

## 4. Refactors Required on `legacy/`

Claude Code must read `legacy/` fully before writing engine code, then port — never edit legacy in place.

1. **Kill the static mapping file.** `mappings/element_mappings.json` (~50 hardcoded entries) is replaced entirely by `taxonomy.db` lookups + the matcher + per-client `mappings.json`. No hardcoded element lists anywhere in new code.
2. **Split the monolith.** `generator.py` orchestrates everything; break into `engine/contexts.py`, `engine/facts.py`, `engine/instance.py` with pure functions taking explicit inputs (no module-level state).
3. **Context generation must be data-driven.** The Syed Modern build hardcoded its 125–160 contexts. Rewrite so contexts are derived from: reporting periods (D_CY, I_CY, D_PY, I_PY, I_PPY) + dimensional requirements pulled from `taxonomy.db` `dimensions` table (`axis_members()`), + typed dimensions (directors/auditors/related parties) from `profile.json`.
4. **Every emitted element verified.** `instance.py` must refuse to emit any fact whose element name is not found in `taxonomy.db` — raise, never warn. Same for unit/period-type/balance consistency (a `duration` element can't sit in an instant context).
5. **Namespaces from one config.** Keep `config/namespaces.py` pattern from legacy, but verify each prefix/URI against what the taxonomy XSDs actually declare (the indexer stores `namespace` per element).
6. **Validators move out of the engine.** Legacy `validators/business_rules.py` logic is ported into `validators/structural.py`, then extended (Section 5, Loop C).
7. **Excel template versioning.** Keep the 8-sheet template but add a `_meta` sheet with template version; extraction must check it.

---

## 5. Autonomous Loops (how Claude Code works without supervision)

These loops are what let Claude Code run long sessions productively. Each is a closed feedback cycle with a machine-checkable success condition — Claude Code iterates until the condition is green, no human judgment needed inside the loop.

### Loop A — Index integrity loop (Phase 1 hardening)
```
run indexer on real taxonomy/ → assert counts (elements ≥ 2500, labels ≥ 5000,
calc arcs ≥ 1000) → run 20 canned searches with expected top-3 hits
(e.g. "revenue from operations", "trade receivables", "share capital")
→ any failure: fix parser, re-run. Done when all assertions pass twice.
```
Write the expectations into `tests/test_indexer.py` first, then fix the parser against the real files (encoding quirks, nested folders, `in-roles` schema are likely).

### Loop B — Matcher evaluation loop (Phase 2)
```
build gold set: extract (line-item label → element) pairs from every XML in
data/golden/ (the filed element IS the right answer) →
matcher predicts on labels alone → score: top-1 accuracy, top-5 recall,
calibration (no wrong answer above green threshold) →
adjust retrieval query expansion / prompt / thresholds → re-score.
Done when: top-5 recall ≥ 98%, zero wrong-greens, top-1 ≥ 85%.
```
The gold set is generated by a script (`tests/build_gold_set.py`), so the loop is fully self-contained.

### Loop C — Generate→validate→repair loop (Phases 3+5)
```
take golden filing inputs → run engine → run validators →
structural/calc errors are machine-readable → engine fixes or flags →
re-validate. Done when validator output is empty AND the generated XML
diffs clean against the golden XML (canonicalised, fact-set comparison —
not byte diff).
```
Build `tests/regression/diff_instances.py` that compares two instance docs as sets of (element, context-signature, unit, value) tuples. This is the single most valuable test in the repo.

### Loop D — Wizard E2E loop (Phase 6)
```
pytest + Flask test client walks all six steps with a golden client's files
→ asserts the review screen shows expected mapping rows, the confirm action
persists to mappings.json, and the final XML matches the regression diff.
```

### What is NOT a loop
The MCA Validation Tool V5.1 is Windows-only — it cannot run inside the autonomous cycle. Treat it as the human-run final gate: after each phase milestone, you (Lakshmanan) run the generated XML through V5.1 on the ThinkPad and feed errors back as new test cases. Every V5.1 error becomes a permanent validator rule so it can never recur silently.

---

## 6. Anti-Hallucination Guardrails (build these IN, not around)

1. **Constrained generation only.** The LLM never produces an element name as free text. `matcher/classify.py` sends the candidate list from `retrieve.py` and forces a choice by index (or "NONE"). Output parsed strictly; anything else = automatic red flag, never a silent fallback.
2. **DB is the only truth.** Any element, axis, member, or ELR used anywhere must resolve in `taxonomy.db`. A failed lookup is an exception, never a warning. This catches both LLM and code hallucinations.
3. **Temperature 0, structured output.** Matcher calls use JSON-schema-constrained responses; retries on parse failure are capped at 2, then red-flag.
4. **Mapping memory outranks the model.** If `mappings.json` has a confirmed mapping for a normalized line-item label, the matcher is not called. Deterministic beats probabilistic wherever determinism exists.
5. **Confidence is computed, not self-reported.** Never use "the LLM said it's confident". Green requires ALL of: retrieval score gap over runner-up above threshold, type/period/balance compatibility, calc-rollup consistency with sibling mappings, and (if returning client) agreement with last year. Anything less degrades to amber.
6. **Numbers never pass through the LLM.** Extraction of figures is deterministic (pdfplumber/openpyxl). The LLM may assist with label normalization and textblock boundary detection only. Every extracted number must be re-locatable in the source (store page/cell coordinates) — the review screen shows the source snippet so the CS verifies against reality, not against a transcription.
7. **Fail closed.** Any unmapped line item, unbalanced rollup, or missing mandatory element blocks generation. There is no "generate anyway" path.
8. **Audit trail.** Every mapping decision stored with provenance: {source: memory|matcher|manual, confidence, model+prompt hash, timestamp, confirmed_by}. Required for CS liability defense and for debugging matcher regressions.
9. **For Claude Code itself:** the CLAUDE.md below forbids inventing taxonomy facts, requires reading legacy/real files before porting, and bans editing read-only folders.

---

## 7. CLAUDE.md (copy this verbatim into the repo root)

```markdown
# CLAUDE.md — xbrl-cs-tool operating rules

## Hard rules (zero exceptions)
1. NEVER modify anything under taxonomy/ or legacy/ — read-only reference.
2. NEVER hardcode XBRL element names, axes, members, or ELR URIs in code or
   tests, except in tests/ where they assert against data/taxonomy.db.
   If you need an element, query taxonomy.db. If it's not there, STOP and
   report — do not guess or invent.
3. NEVER write code that lets an LLM response introduce an element name that
   was not in the candidate list sent to it.
4. NEVER weaken a validator to make a test pass. Fix the generator.
5. All numeric extraction is deterministic code. LLM assists with text only.
6. Work phase by phase per HANDOFF.md Section 8. Do not start a phase until
   the previous phase's acceptance criteria in TODO.md are checked off.
7. Update TODO.md at the end of every working session: what passed, what's
   red, exact next step.
8. Every new module gets pytest coverage in the same session it's written.
9. Before porting any legacy behaviour, read the actual legacy file first.
   Cite the legacy path in the commit message.
10. Commit after every green loop iteration. Small commits, descriptive
    messages. Never commit with failing tests without a WIP: prefix.
11. If real taxonomy parsing reveals structures the indexer misses, extend
    indexer.py + schema — never special-case downstream.
12. Secrets (ANTHROPIC_API_KEY) come from .env, never committed.

## Context
- Product spec, stack, loops, guardrails: HANDOFF.md (read fully at session start)
- taxonomy.db is built by: python taxonomy_index/indexer.py taxonomy/ data/taxonomy.db
- Golden filings in data/golden/ are MCA-accepted ground truth.
```

---

## 8. Phase Plan with Acceptance Criteria

Run phases strictly in order. Each phase = one or more Claude Code sessions. Acceptance criteria are the session goals.

### Phase 1H — Harden indexer against real taxonomy (½ day)
- Run `indexer.py` on `taxonomy/`; fix real-world parse failures (Loop A)
- **Accept when:** Loop A assertions green; `data/taxonomy.db` committed stats logged in TODO.md (element/label/arc counts)

### Phase 2 — Matcher + mapping memory (2–3 days)
- `matcher/retrieve.py` (FTS + CamelCase expansion + synonym table for Indian terminology: "Sundry Debtors"→TradeReceivables etc. — synonyms stored in a data file, seeded from golden filings, not hardcoded guesses)
- `matcher/classify.py` (Anthropic API, constrained choice, JSON schema)
- `matcher/confidence.py` (computed confidence per Guardrail 5)
- `matcher/memory.py` (per-client store, normalization of line-item labels)
- `tests/build_gold_set.py` + Loop B harness
- **Accept when:** Loop B targets hit on golden set; zero wrong-greens

### Phase 3 — Engine refactor (2–3 days)
- Port legacy generator into `engine/` per Section 4 refactors
- Data-driven contexts; DB-verified emission
- **Accept when:** regenerated Syed Modern instance passes regression diff (Loop C) against the golden XML

### Phase 4 — Extraction (2–3 days)
- Excel template path first (reliable), then PDF tables (pdfplumber), then DOCX textblocks
- Source-coordinate tracking for every figure (Guardrail 6)
- **Accept when:** golden client's source documents → extracted line items match the figures in the golden XML to the rupee

### Phase 5 — Validators (1–2 days)
- `structural.py` (mandatory elements per AOC-4 business rules, schema/type checks)
- `calculation.py` (rollups from calc linkbase, BS equation)
- `semantic.py` (YoY magnitude flags, sign-vs-balance checks, missing-note detection)
- **Accept when:** validators catch 10 deliberately-injected errors (test seeds them) and pass clean on golden filings

### Phase 6 — Flask wizard (3–4 days)
- Six steps per PRD 1.4; Step 4 gets the design effort
- Audit log on every confirm action
- **Accept when:** Loop D E2E green; you complete a full filing for a real new client end-to-end, run it through MCA V5.1 on the ThinkPad, and it validates

### Phase 7 — Pilot hardening (ongoing)
- File 3–5 real clients; every V5.1 error → permanent validator rule + regression case
- Then decide: Ind-AS taxonomy, multi-user, Mac Mini/Ollama local matcher

---

## 9. First Claude Code prompt (paste to start)

> Read HANDOFF.md and CLAUDE.md fully. Start Phase 1H: run
> `python taxonomy_index/indexer.py taxonomy/ data/taxonomy.db`, examine
> failures, and iterate Loop A until the assertions in
> tests/test_indexer.py (write them first from HANDOFF Section 5 Loop A)
> pass. Do not touch any other phase. Finish by updating TODO.md with
> the real element/label/arc counts and committing.

---

*End of handover. The Phase 1 indexer package (xbrl_phase1_taxonomy_index.zip) and this document are the two artifacts to place in the repo before the first session.*
