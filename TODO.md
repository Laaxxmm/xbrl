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

## Phase 4 — Extraction  ✅ DONE (13 Jun 2026)
- [x] extraction/model.py — neutral LineItem + SourceRef (per-figure provenance)
      + shared deterministic parse_decimal
- [x] extraction/excel.py — openpyxl BS/PL/CFS extraction with cell coordinates
- [x] extraction/docx_text.py — auditor/director report paragraphs + tables → HTML
- [x] extraction/pdf.py — pdfplumber table extraction with page provenance
- [x] Source docs committed under data/clients/<CIN>/filings/2024-25/source/
- [x] 16 Phase-4 tests; full suite 198 passed, 1 skipped (live LLM)

**Acceptance (golden client source → golden XML):**
- Extraction fidelity: figures read exactly to the paisa with correct cell
  coordinates (ShareCapital BS!E13 = 51000000; Revenue PL!G11 = 2448621470.28);
  every figure carries a re-locatable SourceRef (Guardrail 6).
- Reconciliation: **10/11 key primary figures match the filed golden XML
  exactly** at its '000 rounding; all 11 within one rounding unit. The lone
  delta — OtherIncome 6,878,133 → filed 6,879,000 — is a documented manual
  rounding adjustment in the filing, not an extraction error.
- Scale finding: the Excel is in **full rupees** (despite some sheets'
  misleading "'000" labels); the golden XML rounded to nearest 1000 (decimals=-1).

**Numbers never pass through the LLM** (rule 5 / Guardrail 6): all figure
parsing is deterministic openpyxl/pdfplumber.

**Known boundary — PDF:** the bundled golden PDF is the MCA *XBRL-rendered*
readout, not audited statements; its monetary figures aren't clean table cells,
so PDF figure-reconciliation is deferred until a real audited-FS PDF is
available. extraction/pdf.py is the capability (deterministic tables + page
provenance), smoke-tested on structure/labels.

**Not yet wired:** extraction → matcher → engine end-to-end (notes/dimensional
schedules, fixed-asset movement, share-capital classes) — primary BS/PL/CFS
line items are extracted; note schedules feed Phase 6's full filing flow.

## Phase 5 — Validators  ✅ DONE (13 Jun 2026)
- [x] engine/load.py — reusable instance parser (shared by Loop C + validators)
- [x] data/validator_rules.json — mandatory_always (20, DB+golden calibrated) +
      balance identities; fail-closed loader
- [x] validators/model.py — Severity / Finding / ValidationReport
- [x] validators/structural.py — element-in-DB, period-type, unit, mandatory
- [x] validators/calculation.py — per-ELR calc rollups + BS equation
- [x] validators/semantic.py — YoY magnitude, sign-on-instant-monetary, extreme
- [x] 13 acceptance tests; full suite 211 passed, 1 skipped (live LLM)

**Acceptance (HANDOFF Section 8):**
- Validators pass **clean on the golden** — 0 errors (14 YoY warnings, all
  legitimate "look at this" flags on note items with large swings).
- **10 deliberately-injected errors each caught** by the expected rule:
  MANDATORY_MISSING, ELEMENT_UNKNOWN, PERIOD_MISMATCH, UNIT_MISSING,
  UNIT_UNEXPECTED, CALC_ROLLUP, BS_EQUATION, YOY_ANOMALY, SIGN_UNUSUAL,
  EXTREME_VALUE.

**Key findings driving the design:**
- Calc rollups MUST be checked per-(ELR, parent): aggregating a parent's
  children across all ELRs double-counts (sum = 2× parent). Per-ELR, all 73
  rollups present in the golden tie to exactly zero residual.
- The BS equation (Assets = EquityAndLiabilities) is a cross-root identity not
  in the calc linkbase → kept in data/validator_rules.json (DB-validated).
- Legacy mandatory list had stale names (CorporateIdentificationNumber vs the
  taxonomy's CorporateIdentityNumber) and over-broad entries; recalibrated to
  the 20 elements that resolve in taxonomy.db AND appear in the accepted golden.

**No hardcoded element names in code (rule 2):** rules in data file, calc from
taxonomy.db, semantic from DB metadata. Findings are machine-readable
(code + plain-English message) for Phase 6's jump-to-fix UI.

## Phase 6 — Flask wizard  ✅ DONE (autonomous part) (13 Jun 2026)
- [x] app factory + app/db.py — SQLite app DB (clients, filings, audit_log)
- [x] app/services.py — extraction→matcher→review; confirm→memory+audit;
      generate (forward-from-confirmed + round-trip-from-instance) + validators
- [x] app/routes.py + Jinja2 templates — six steps, HTMX + Alpine via CDN
- [x] Step 4 review/confirm: two-column, green/amber/red badges, constrained
      element dropdown, inline semantic flags, grouped by statement
- [x] tests/test_services.py (7) + tests/test_wizard.py (Loop D, 2)
- [x] Full suite: 220 passed, 1 skipped (live LLM)

**Loop D acceptance (Flask test client, six steps, golden client):**
- Review screen shows mapping rows grouped by statement, with confidence and a
  constrained element dropdown.
- Confirm persists to per-client mappings.json AND writes an audit_log row
  with full provenance (source/confidence/model/prompt_hash/confirmed_by).
- Generate (round-trip path from the uploaded complete instance) → validators
  **clean** and the produced XML **diffs CLEAN against the golden**.
- Forward generation from only the confirmed primary line items is **fail
  closed**: blocks on missing mandatory facts (no "generate anyway" path).

**Offline by default:** without ANTHROPIC_API_KEY the wizard uses a
deterministic retrieval-#1 matcher (confidence computed identically); set the
key for live LLM disambiguation.

**Remaining for a real first filing (the non-autonomous gate):**
- Wire note/dimensional + company-identity + directors/auditor facts so the
  FORWARD path (extraction→generate) produces a complete instance, not just
  primaries. Today the clean full-filing generation is the round-trip path.
- Run a generated XML through **MCA Validation Tool V5.1 on the ThinkPad**
  (Windows-only; can't run in the loop). Every V5.1 error → a new validator
  rule + regression case (Phase 7).

## Phase 7 — Pilot hardening (ongoing)

### Resolve-all batch (15 Jun 2026; full suite 263 passed, 1 skipped)
- [x] Member-proposal tuning (stemming/coverage) — right member ranks first.
- [x] Primary '000 rounding — whole filing at one precision (Thousands).
- [x] Trade payables — NOT a gap: non-dimensional in this taxonomy (axis has
      no members); the primary mapping handles it.
- [x] Bulk-confirm per statement section (one click vs ~30 rows).
- [x] PPE-by-class breakdown (core net-block facts: gross/accumulated/net
      TangibleAssets per class, '000-tying); reconciles to golden; all 12
      contexts match. engine/profile.ppe_facts + extract_ppe_schedule +
      ppe_class_members binding.

### Resolve-balance batch (15 Jun 2026)
- [x] Returning-client (year-2) reuse: confirmed mappings from a prior filing
      replay deterministically (memory outranks matcher); rows tagged/badged
      '↻ reused', dropdown still populated so the CS can re-pick, plain hint.
- [x] Presentation-scale check: detect_scale_hint scans headers ('000/lakhs/
      crores); review shows an amber 'verify your figures' banner. Never
      auto-applied (golden declares ''000' but figures are absolute rupees).
- [x] Constrained element search for wrong/red rows: /search -> FTS over
      taxonomy.db -> pick -> confirm (re-validated). Guardrail 3 preserved.
- [x] Notes-captured view (/notes): read-only surface of the share-cap /
      reserves / inventories / PPE figures with source cells + member mapping.
      (Completes Task 26 with the earlier bulk-confirm.)

### Closed-out batch (15 Jun 2026)
- [x] PPE movement tail: opening gross/accumulated/net (prior-year-end) +
      current-year gross additions, gross disposals and depreciation charge,
      per class. extract_ppe_schedule reads the full movement grid (opening/
      additions/deletions/dep-for-year columns); ppe_movement_facts emits them
      '000-rounded. Reconciles to the golden: all 16 movement facts match on
      BOTH context and value (e.g. Vehicle additions 10,553,000; Plant
      depreciation 10,889,000; Computer disposal 1,000). The dozen always-zero
      movement elements are intentionally omitted — a missing calc child reads
      as 0, so the gross/accumulated rollups still tie.
- [x] Disclosure-facts tail — DONE via the CS-judgment route (see Phase 7
      disclosure_facts above): DB-validated binding, values from
      profile['disclosures'], never defaulted.

### Section B note schedules — all built (15 Jun 2026)
Each reconciles to the golden on context AND value; all profile-driven (config
binds field->element, DB-validated; values from per-client profile.json):
- [x] Investments note — nil-able monetary mechanism (CY+PY, default 0). #28
- [x] Related-party transactions — typed CategoriesOfRelatedParties (5 parties). #31
- [x] Product/segment — typed TypesOfPrincipalProductOrServices. #34
- [x] Shareholding >5% — explicit ClassesOfShareCapital × NameOfShareholder. #32
- [x] CARO clause disclosures — AuditorsQualifications axis (18 clauses). #33
- [x] Note explanatory textblocks (+ EPS textblock) — 11 narrative notes. #39 #35
- [x] Trade-receivables security classification + nil instants. #30
- [x] Borrowings sub-classification — confirm layer verified (classified_facts
      reproduces golden tags); 22 redundant tags are CS data via /classify. #38
- [x] Tax / expense / cash-flow detail (#29 #36 #37): NOT new generators —
      these are PRIMARY BS/PL/CFS lines (a separate generator would duplicate
      them). They emit through the primary path on CS confirmation; their
      narrative notes are covered by note_textblock_facts. Offline the matcher
      proposes poorly — good proposals need ANTHROPIC_API_KEY.
generalised dimensional_facts to resolve axis namespace from the DB (in-gaap
+ in-ca). Forward-build coverage 306 -> 416 facts without any confirmation.

### Readiness-audit blockers (3 Oct 2026, branch fix/local-blockers)
- [x] Generate is always forward; the prior-year XML is reference only and is
      never re-emitted as this year's filing. XML written only when clean;
      a stale generated.xml is removed when the build has errors.
- [x] Re-upload keeps one file per slot and clears workbook-derived artifacts.
- [x] Confirmed unnamed totals reach the filing (one label key for review and
      generate); repeated printed labels ("TOTAL" x2) get distinct keys.
- [x] Offline top-1 decisions are never credited to the AI model.
- [x] DUPLICATE_CONFLICT validator: same element + context + unit with two
      values is an ERROR (0 on golden + HPL; 36 caught in Syeds forward).
- [x] Classified lines in one bucket are summed into one fact.
- [x] Type/period guard on confirm, bulk confirm and search: an amount can
      only go to a numeric element of the statement's period type.
- [x] '000 rounding drift (decision: tolerate). Rollup off by <= 500 x
      (parent + present children) is a CALC_ROUNDING WARNING (once per
      total), beyond that still CALC_ROLLUP ERROR. Golden/HPL/Skynet: 0 drift.
      RISK to verify on MCA V5.1: every accepted filing ties exactly and
      declares decimals="-1"; if V5.1 flags drift, switch to deriving totals
      from rounded components (what the accepted filers did).
- [x] RED: Syeds mappings.json holds ~15 bad confirmations — reset/curate
      needs Lakshmanan's approval. (Done 3 Oct, next line.)
- [x] Syeds mappings reset (73 cleared, backup mappings.json.bak-2026-10-03,
      5 classifications kept). Wrong-year generated.xml (HPL 24-25, Syeds
      25-26) + Syeds review.json quarantined as *.stale-2026-10-03.

E2E real-client audit (3 Oct, ran on master a09d78c — before this branch).
Ordered build list for sample-client readiness:
- [x] BLOCKER Company-details step (/company, after Start): writes
      profile.json (merge, 0600, audited). Inputs built from the
      company_identity binding + taxonomy — type facets now indexed
      (type_facets table) for dropdowns/format checks; required = validator
      mandatory set; currency/rounding fixed to the engine's INR/'000.
      Directors/KMP + statutory auditor cards on the same page, from the
      dimensional_groups bindings (strictest binding wins: KMP designation
      enumeration, DIN/PAN/SRN formats); config key company_entities.
- [x] BLOCKER Scale safety. Root cause: "In Thousands" sheets store full
      rupees and only DISPLAY thousands (Excel format '#,##0,' — Syeds too).
      Default scale now comes from the cells (display_divisor), not the
      header; picker asks when cells hold a scaled unit, a sheet is for
      another year (no default — CS must choose), or a statement has several
      sheets. Unheaded inner amount column read (Skynet col E); note column
      and outline markers ("A", "ii") never used as labels; statement ends
      at the next "Particulars" table (notes on the same sheet). Tie-out
      scans EVERY amount column of the statement body; columns right of it
      listed (CY − PY working columns recognised). Skynet: 36/40 CY figures
      equal the accepted filing; remaining 4 are filer classification.
- [x] BLOCKER Performance: extraction/grid.py reads each sheet once into an
      in-memory grid, cached per file version (path+mtime+size). Skynet
      candidates + extraction + tie-out: >10 min -> ~2 s.
- [x] HIGH Bulk confirm greens only ("Confirm all green (n)"); generator
      refuses stale wrong-type mappings (MAPPING_MISFIT, blocking); new
      TYPE_INVALID rule checks every value against its element's type and
      taxonomy facets (0 on Syeds/HPL/Skynet accepted filings).
- [x] HIGH Nil-able disclosures filed only when known (statements, CS
      answer, a zero total, or a complete BS without the line); otherwise
      omitted with a NIL_UNKNOWN warning — no more invented 0 investments.
- [x] HIGH Two-row labels joined (merge_wrapped_labels: connectors, line
      refs, or the pair spells a taxonomy label) — Syeds 297,980,292 line,
      HPL profit-before-exceptional line.
- [x] MED Header-less statements: "Amount (Rs.)" heading row as header,
      single-year statement with subtotals in the unheaded column to the
      right. HPL at rupee precision: BS 19/19, PL 17/17, CFS 15/22 equal
      the accepted filing (rest = filer grouping).
- [ ] NOTE: HPL's accepted filings are in ACTUAL rupees; the engine always
      files '000 (LevelOfRounding fixed Thousands). Valid for MCA, but a
      change from the client's prior practice — decide per client?
- [x] Local security quick wins: TRUSTED_HOSTS localhost (DNS rebinding ->
      400), same-origin check on POST/PUT/PATCH/DELETE (CSRF -> 403),
      SameSite=Lax session cookie, htmx CDN pinned with SRI (verified in a
      browser), .env chmod 600.
- [x] Matcher re-tested with the live key (3 Oct): 108 statement lines whose
      figures identify the element in Syeds/HPL/Skynet accepted filings.
      Offline top-1 79/108; live claude-sonnet-4-6 87/108. After the new
      signals (numeric-only candidates, statement period gates confidence,
      CFS never green as an instant element) live greens are 10/10 right,
      reds 11/11 genuinely wrong, amber 89% right. Eval harness:
      scratchpad matcher_eval.py (not in repo).
- [x] Newer models: the classifier falls back to tool_choice auto when a
      model refuses forced tool_choice (index still validated). Model is a
      setting: XBRL_MATCHER_MODEL in .env (default claude-sonnet-4-6).
      Same 108 lines: sonnet-4-6 87, opus-4-6 88 (1.8x slower), opus-5-5 82
      (16 no-tool replies -> red); every model's greens 100% right.
- [ ] MCA V5.1 run on one generated XML (ThinkPad) — also settles rounding.
- [x] Guardrails v2 (3 Oct):
      • UNCONFIRMED_LINES (ERROR): every statement line with a non-zero
        figure must be confirmed or deliberately "Not filed" (audited
        exclusion, kept apart from mappings; confirming clears it).
      • XML_FIDELITY (ERROR): the written XML is read back and must equal
        the facts built.
      • Prior-year cross-check vs last year's filing: PY_DIFFERS /
        PY_MOSTLY_DIFFERS warnings; LAST_YEAR_PERIOD when the uploaded file
        is for another year.
      • Named CS sign-off of the exact XML (SHA-256) before download / final;
        a different file needs a new sign-off; audited with the hash.
      • Client data owner-only at rest (umask 077; clients dir 0700,
        app.db 0600).
- [x] Guardrail 5 signals connected (green needs all): BS side from its
      headings (E&L credit / assets debit), prior-year agreement with the
      element last year's accepted filing used for the line's PY figure,
      sibling rollup (a named total equal to the rows above: each row must
      roll into the total's element; zero blocks and same-element
      roll-forwards skipped). Real catches: Syeds "Deferred tax liabilities"
      as a debit element, HPL "Non-current investments" as
      NoncurrentLiabilities, Syeds financing lines as BS elements.
- [x] E2E re-audit #2 (3 Oct, b9518b6/dca5a0c, offline): all first-audit
      blockers/HIGHs fixed; Syeds with a tax-total row added -> clean XML,
      signed, downloaded, 110/115 filed values within Rs 1,000 of the
      accepted filing. VERDICT: no-go until P0 below. Report:
      scratchpad audit2/e2e.md.
P0 — before supervised sample-client testing:
- [x] NEW-1 Mandatory totals the workbook doesn't print (TaxExpense,
      NoncurrentAssets…) can't be filed: derive from confirmed parts via
      the calc linkbase, show on Review for confirmation.
- [x] NEW-2 Memory keyed by caption across statements: the same caption on
      BS and CFS collides (HPL: 9). Key by (statement, caption).
- [x] Format stress: close the two false "complete" holes — T-format BS
      second block (same-year columns ignored as "older"), formulas
      without cached values (read as empty).
- [x] NEW-8 Audit trail records the company name as confirmer — capture
      the CS's own name.
P1 — before any real filing:
- [x] NEW-3 Presentation signs filed as-is (CFS outflows, Add/Less) —
      sign from element semantics + a sign validator.
- [x] NEW-4 Offline greens can be wrong (3/17); Review calls green "safe".
- [x] NEW-5 "No errors" != complete filing (223 vs 1,569 facts): coverage
      report + input screens for CARO / directors' report / related
      parties / shareholders.
- [x] NEW-6 Several lines -> one element (sum) at confirm.
- [x] NEW-7 Forcing a "not this year" sheet should block, not warn.
P2 — format robustness (3 Oct, all built):
- [x] Statements found by their headings (unnamed sheets), one sheet holding
      several statements (sheet_blocks), side-by-side "T" balance sheets,
      header row within the first 40 rows, any sheet assignable on /sheets.
      Stress test: 70/70 figures on every layout but lakhs (69/70, CS
      confirms scale) and formulas saved without results (refused, loud).
      Real find: Skynet's FY 2024-25 cash flow is the sheet "AnnxA".
- [x] Notes beyond Syeds: indented labels, notes annexed under the chosen
      statement sheets, shared year header above, year-in-description guard.
- [x] Notes beyond Syeds (3 Oct): reserves note read per component, both
      years + the opening a year earlier (Syeds 19/19, Skynet 19/20 accepted
      facts; HPL's balances-only note gives closing + the year's change);
      fixed-assets schedules read by what each column header says (HPL and
      Skynet now file every class: HPL 27/27, Skynet 46/46 equal); >5%
      shareholders read from the share-capital note and offered on
      Disclosures until the CS saves them (all three match the filings).
      New warnings: NOTE_CLASS_UNMAPPED (HPL 'Sanitary & Plumbing'),
      NOTE_ROLLFORWARD (Skynet's reserves note is 108,024,169 off).
- [ ] PPE generator gap (all clients, V5.1-gated): accepted filings also
      carry ChangesInTangibleAssets, net-level movements, parent+child class
      duplicates (Plant+Factory, Vehicles+Motor vehicles) and the balance a
      year before last. Shareholder PY facts likewise.
Audit re-run #3 fixes (3 Oct): R2-1 derived sub-totals filed, R2-2 near-
duplicate captions, R2-4 speed, R2-5 value-bound derived totals, old
caption-only mappings are proposals only, R3-1/2/3 signs (zero rows,
income tax paid, net tax credits), EPS 2dp, honest banners.
Audit re-run #4 on 9a9a1b1 (3 Oct): all three clients clean + signed from
unmodified workbooks — Syeds 140/141, HPL 113/114, Skynet 127/129 filed
values match. GO for supervised testing (all three types). Fixed after it
(35d55e3, suite 362 passed, 1 skipped): R4-1 /process + /generate redirect
to /sheets until a valid sheet choice exists; R4-2 an undecided cash-flow
block follows its statement's style (Syeds PY income tax paid now
+3,921,000); R4-3 no SIGN_UNVERIFIED on totals, and paid-or-refund lines left
negative are warned, not silent; R4-4 combine prompt shows A + B = total.
Next step: the open notes items above.
Audit re-run #5 on e8ae7a3 (5 Oct): GO for all client types incl. wrong-year
uploads (R4-1 holds). Syeds 140/141, HPL 113/114, Skynet 127/129; reserves /
PPE / shareholder facts: no wrong values. N1 HIGH fixed after it: SIGN_UNVERIFIED
exempted any calc parent, so 'Income tax paid' under IncomeTaxesPaidRefund
filed -3,921,000 silently — now only a total with filed parts is exempt (a
two-way total like the net change in cash stays quiet). N2 done: a
balances-only reserves note (HPL) files the year's profit when exactly one
component's change equals the confirmed P&L profit (HPL 3 -> 10 Surplus
facts; PY movements aren't in HPL's workbook). N4 done: prefilled >5%
holders matched to last year's filing (unique name or share count) take
name, PAN and country from it (Syeds 2/2, HPL 3/3, Skynet 1/1). Open: N3 PY
shareholder facts + full PPE breakdown (V5.1-gated).
Accept-all accuracy audit (24 Oct, ~/Downloads/Reverse/complyrelax-xbrl/):
every proposal confirmed unread, output diffed fact-by-fact against the
MCA-accepted XML of the same year. Most wrong figures were already blocked
by ERRORs; 20 wrong facts filed SILENTLY. Fixed:
- SHARES_FRACTIONAL (structural ERROR): a share count with a fraction —
  EPS 2.99 had filed under BasicWeightedAverageShares (Syeds, Skynet). No
  accepted filing (267 share facts) has a fractional count.
- Row fit by statement family: element_fits_row now refuses an element
  outside the row's statement ELRs (validator_rules.json statement_elrs,
  ELR-checked at load) + their calc descendants. Caught: gratuity-plan
  expense as employee cost, EPS-reconciliation element for PBT, unclaimed
  deposits for cash, balances on CFS movement rows, TotalAssetsOfSubsidiary
  on "Total" rows. Scored on 1,762 row/candidate pairs: blocks 15/15 known
  wrongs; the 14 "matches" it blocks are value coincidences (P&L row under a
  CFS element etc.).
Result: silent wrong facts Syeds 5->3, HPL 4->3, Skynet 11->1 (what's left:
cash-change total 1,000 off by rounding, HPL AggregateAmountOfQuoted-
NoncurrentInvestments filed 0, one HPL CFS line the filing tags differently).
Wrong-element facts 15->3. NOTE: HPL's mappings.json holds 5 confirmations
the new rule refuses (TotalAssetsOfSubsidiary x2, MaximumAmountOutstanding...
MSME, SaleOfPlotsOfLand, DeferredTaxAssetDepreciation) — they now surface as
MAPPING_MISFIT on Review; the CS re-picks them.
HPL quoted-investments NIL default FIXED (24 Oct): root cause was
bs_complete counting a MAPPING_MISFIT balance-sheet line as resolved — its
figure isn't filed, yet "every BS line confirmed, none carries investments"
filed the investments note as 0 (HPL: quoted 0 vs 3,975,380). A BS misfit now
leaves the nil-able items NIL_UNKNOWN. Re-audit: HPL silent wrongs 3 -> 1
(left: one CFS line the filing tags differently). Accept-all exact matches
dip (Syeds 337->315) because the simulation never fixes its misfits; the
true zeros return once the CS re-picks them.
Per-filing rounding + audit-clearing pass (24 Oct, all green):
- Level of rounding is the FILING's, not the engine's: engine/rounding.py
  (ContextVar) drives value rounding, the XBRL `decimals` ('-1' at
  '000/Lakhs/…, '2' at Actual — what Syeds/Skynet vs HPL actually filed) and
  the calc validator's tolerance. The company screen now offers the
  taxonomy's six levels (default Thousands), and profile.json stores the
  pick. HPL's profile declares Actual (from its accepted filing's
  LevelOfRounding=Actual), so HPL files rupees again.
- A generic bucket ("(ii) Others" under "(a) Trade payables") is filed under
  its HEADING's element, never the bare `Others` element — an instant DEBIT
  asset bucket no accepted filing uses; Syeds' 48,697,689 is TradePayables
  (golden 48,698,000). No heading above it -> red, the CS picks.
- Balance-sheet side enforced at confirm / search / generate: a debit element
  cannot sit on the liabilities side (or vice versa), so `Others` can't land
  there even by hand.
- Year ends other than 31 March: profile['financial_year_end'] ('MM-DD').
- Synonyms: 'cash in hand' -> CashOnHand, and 'cash and cash equivalents'
  scoped by statement — CashAndBankBalances on the balance sheet, the
  cash-flow cash element on the CFS (the legacy table sent both phrases to
  the BS aggregate). An exact synonym phrase now leads the candidate list
  but keeps its real score, so 'Sundry debtors' proposes TradeReceivables
  (still amber: FTS liked a deferred-tax sub-line better) instead of greens
  on the wrong element. Unknown statement scopes fail closed at load.
- New CASH_TIE_OUT validator (WARNING): the cash-flow closing balance should
  agree with the balance-sheet cash line. Syeds' workbook says 26,636,000
  against 22,665,000; the accepted filing uses the balance-sheet figure in
  both. A warning (earmarked balances can explain a real difference), never
  silently filed. Rules-file identities are ERROR unless marked WARNING.
- Cash-flow opening balances file in the PRIOR year-end context (the row's
  "current year" figure is last 31 March); the closing row's prior-year
  column is that same instant and is deduped to one fact. The standard
  opening/closing cash labels are in the curated synonym table, so FTS can
  no longer send "at the end of year" to an unclaimed-deposits element.
- .xls uploads warn that display formats (the '000 scale hint) were lost in
  conversion — the CS checks the scale on /sheets.
- Preview of the filing (/preview, linked from Generate) shows the confirmed
  element per line and escapes workbook labels; Alpine pinned 3.17.5 + SRI;
  optional XBRL_ACCESS_PASSWORD shared-password gate (default off).
- Tests: tests/test_rounding.py (level, decimals, tolerance, end-to-end
  Actual vs Thousands build), heading/no-heading `Others`, side fit,
  year-end periods, cash-flow opening context + dedupe, preview escaping,
  auth gate, curated synonyms. Full suite: 402 passed, 1 skipped.

Still yours: MCA V5.1 run on one generated XML (ThinkPad); rotate the exposed
GitHub token and Anthropic key; XBRL_MATCHER_MODEL choice (default
claude-sonnet-4-6). PDF/Word financials input remains out of scope: the
upload screen asks for Excel (the extractor is the figure-accurate path);
extraction/pdf.py exists but is not wired into the wizard.

### Still open (V5.1-gated / judgment)
- [ ] PPE/borrowings class->member: currently default bindings; refine via the
      /classify confirm screen so the CS owns the judgment.
- [ ] Prior-year (FY-2) movement comparatives + the always-zero movement
      elements: emit only if V5.1 requires them (the source workbook doesn't
      carry FY-2 opening balances, and the zeros are otherwise optional).
- [ ] Remaining note detail (P&L breakdowns, related-party amounts, EPS,
      investments) — sequence against V5.1's mandatory set, not guesswork.

Forward-path completion (autonomous, toward a real first filing):
- [x] Company-master facts from profile.json (engine/profile.py +
      data/profile_fields.json, DB-validated binding). Forward generation now
      satisfies the 6 company-identity mandatory checks; a Syed profile.json is
      committed. (13 Jun 2026; full suite 224 passed, 1 skipped.)
- [x] Directors / auditor / KMP facts via typed contexts (engine/profile.py
      dimensional_facts + data/profile_fields.json dimensional_groups). Two
      directors emit under DirectorsSigningBoardReport / SigningFinancial-
      Statements / KMP axes; auditor under AuditorsAxis. Generated typed
      context signatures all occur in the golden. (13 Jun 2026; 227 passed.)
- [x] Textblock facts from the auditor/director report DOCX (engine/profile.py
      textblock_facts + data/profile_fields.json textblocks binding). The board
      and auditor report DOCX emit as DisclosureIn{BoardOfDirectors,Auditors}-
      ReportExplanatoryTextBlock under D_CY; wired into the wizard's forward
      generate. (13 Jun 2026; 230 passed.)
- [~] Dimensional note schedules — explicit-dimension pattern PROVEN end-to-end
      on share-capital-by-class (engine/profile.py explicit_schedule_facts +
      data/profile_fields.json explicit_schedules). ShareCapital + share counts
      land in the instant member context, ParValuePerShare in the duration one;
      both generated context signatures occur in the golden. (13 Jun 2026; 233
      passed.) The generator is generic — remaining schedules (PPE movement [3
      axes], related parties [typed], inventories, borrowings, reserves) are
      adding data-file bindings + sourcing their values (note-sheet extraction).
- [~] Note-sheet extraction — IN PROGRESS (extraction/notes.py):
      • Share capital note → authorised/issued value, par, shares=value/par;
        reconciles to golden exactly (G66).
      • Reserves note → Surplus component movement (opening/profit/closing);
        maps to Reserves/ProfitLossForPeriod/AdditionsToReserves/ChangesIn-
        Reserves; reconciles to golden (G115). Monetary schedule facts rounded
        to '000 (the filing's LevelOfRounding=Thousands); share counts/par
        untouched. (15 Jun 2026.)
      • Inventories note → stock-in-trade class value; maps to Inventories
        under ClassificationOfInventoriesAxis/StockInTradeMember; reconciles to
        golden (Notes BS-Asset G18). Note scan skips the BS/PL/CFS sheets so a
        primary line item can't shadow a note table.
      DETERMINISTIC single-axis notes done: share capital, reserves, inventories.

      FINDING — the rest are MULTI-AXIS CLASSIFICATION = CS JUDGMENT, not
      deterministic extraction:
      • Borrowings is a 3-axis cross-product (time × classification × secured/
        unsecured); the golden double-tags the same loan under several members
        (directors' loan = both Directors AND RelatedParties; Bank OD under 3
        classification members) plus partial-axis aggregations. The FIGURE is
        deterministic; WHICH members a loan maps to is judgment — the product's
        core review-and-confirm value, not automation. Trade payables aging,
        PPE classes are similar.
      DIMENSIONAL-CLASSIFICATION LAYER — BUILT (borrowings, 15 Jun 2026):
      • extraction/notes.py extract_note_lines() — a note's value lines
        (label + figure + source).
      • matcher/members.py propose_members()/axis_member_options() — rank an
        axis's members for a line label (deterministic word overlap; CS
        confirms), full constrained dropdown.
      • engine/profile.py classified_facts() — multi-axis facts (one explicit
        member per axis), monetary rounded to '000.
      • matcher/memory.py confirm_classification/classification_lookup — per
        client, audited, fail-closed on bad element/member.
      • app: /classify screen (per line, a dropdown per axis with a proposed
        default), /classify-confirm; wired into generate_from_confirmed.
      Verified: the directors' loan classified Long/Directors/Unsecured emits
      Borrowings = 46,857,000 under the exact 3-axis context the golden files.
      Remaining: add more classification notes (trade payables aging, PPE
      classes) as data-file config; tune member proposal (ties Deposits vs
      Loans-from-directors). Do NOT chase the golden's redundant multi-member
      tagging — the CS classifies once per line.
      Also pending: surface extracted note figures in the review screen for CS
      confirmation; primary '000 rounding (needs rollup-consistency handling so
      independently-rounded children still tie within tolerance).
- [x] Refinement: mandatory-element check currently counts a fact in ANY
      context as "present"; tighten to require a NON-dimensional fact for the
      primary totals (golden stays clean; would catch a dimensional-only total).
      Done 5 Oct: a plain fact for THIS year (a breakdown or last year's alone
      doesn't count).
- [x] Once the above land, forward generation (extraction→generate) produces a
      complete instance that passes validators clean — not just the round-trip.
      (Audit re-runs #3/#4: Syeds, HPL, Skynet clean + signed.)

Generate decisions (27 Oct): Skynet's 5 red boxes were 2 decisions. The
Generate screen now turns errors a CS can settle in one click into decisions
(services.error_decisions), each absorbing the rollup errors that are only
its consequences: a required total the workbook doesn't print ("Confirm
4,200,000 as Tax expense"), and a line mapped to a TOTAL whose only filed
part is a 0 line ("File 'Depreciation' as Depreciation expense", the 0 line
marked not filed). POST /decide performs the same audited confirm / exclude
as Review and rebuilds the filing. Remaining errors are listed below the
decisions without the absorbed ones. Next: prefill directors / auditor /
CARO / note texts / lists from last year's XBRL and the two DOCX reports
(the 9 "empty" coverage sections).
Skynet FY 2023-24 notes fix (27 Oct): every note-schedule figure filed as
0 — the workbook (and its notes) are in lakhs, the CS confirmed the lakhs
scale for the statements, but notes ignored it and Lakhs rounding turned
1,000 -> 0 (share capital by class 0, reserves 0, inventories 0, all six
PPE classes 0, shares issued 100). Also the inventories note read LAST
year's column (19525.64 beside it parsed as the year 1952), and Reserves
filed two values for one period (ppy_end == py_end).
- services.scale_notes(): a note on a chosen statement sheet starts at that
  statement's confirmed scale; every note must TIE to the statement line it
  breaks down (ties_to in profile_fields.json: ShareCapital,
  ReservesAndSurplus, Inventories, TangibleAssets). On a separate sheet the
  tie decides the scale (rupees / '000 / lakhs / crores); a note that ties at
  no scale is NOT filed (NOTE_NOT_TIED); one that differs on the statement
  sheet is filed and flagged (NOTE_DIFFERS). Share counts on a lakhs sheet
  are scaled when count x par agrees with the holder's % of issued capital.
- Notes screen shows rupee figures as they will file, the unit each note was
  written in, and ties / differs / not filed per section.
- Year headers come from header TEXT only; a dated header whose newest-year
  column carries no figures (a shareholding pattern above) is skipped.
- reporting_period_from_fy: ppy_end is the previous year's opening instant.
Skynet 23-24 note facts vs the accepted FY 2024-25 filing's 31 Mar 2024
figures: 36 equal, 0 wrong (8 are FY 23-24 movements the later filing
carries as 0). Remaining generate errors are the CS's three actions above.
Skynet FY 2023-24 generation fix (26 Oct): the live workbook failed 9
calculation/mandatory errors that were the TOOL's fault, not the data's.
- Filed totals whose present calc children didn't add up — the workbook
  prints a sub-total the CS maps into its parent (fixed assets →
  NoncurrentAssets) or only a leaf where the statement needs the next level
  (cash & equivalents → CashAndBankBalances). services.calc_subtotals_to_fill()
  now completes the primary-statement calculation tree from the confirmed
  parts, but ONLY when the computed sub-total closes the gap without opening
  another, and reports each one as CALC_SUBTOTAL_ADDED (warning, with its
  parts) so it is never silent. Required totals (TaxExpense…) are excluded —
  they still go through the Review confirmation.
- Review derived totals were computed at the default '000 while generation
  used the profile's Lakhs, so a confirmed TaxExpense never matched and
  TOTAL_NOT_CONFIRMED survived a click the CS had made. Both sides now use
  services.filing_rounding_level(); confirmed_line_values rounds the SUM (as
  generation does) and combines lines marked 'combine'.
- CALC_ROLLUP names the filed parts and, when the printed line is mapped to
  the total while its part is 0, says to map the line to the part instead.
Skynet result: 9 errors → 5 with no data change (FixedAssets 23.3M and
CashAndBankBalances 111.2M auto-filed); the remaining 5 need the CS:
confirm TaxExpense (4,200,000), map "Depreciation" → DepreciationExpense,
mark "Adjusted depreciation for earlier years" Not filed. Then 0 errors,
245 facts, 28 warnings. Suite 402 passed, 1 skipped; four regression tests.

Mapping rebuild (10 Nov 2026) — why proposals were ~75% right and rarely green,
and what replaced it. Scoreboard: `python3 scripts/accuracy.py [--live]
[--prior simulated]` (121 scorable lines: Syeds 42, HPL 44, Skynet 35; truth =
the accepted filing of the same year; config data/clients/_accuracy_set.json,
gitignored). Gate: tests/test_accuracy_gate.py (zero wrong greens; floors).
- [x] A — matcher/statement_map.py: ONE AI call per statement (rows with
      heading + side, index-only choice from the statement's own family;
      captions only, figures inside a caption masked). Default model
      claude-fable-5-2 (XBRL_MATCHER_MODEL overrides). 9 calls a filing
      instead of ~80.
- [x] B — proposal sources in process_filing: own memory > last year's
      filing (elements that carried the line's prior-year figure) > AI >
      firm memory (other clients' hand-confirmed captions) > search.
      Green = two independent sources behind the same element and no
      blocker (matcher/confidence.py: GREEN_MIN_SOURCES, FIRM_MIN_CLIENTS=2,
      PRIOR_MIN_FIGURE). ReviewRow.sources feeds the UI.
- [x] C — scripts/accuracy.py + the gate.
- [x] Opus review fixes before commit: last year's filing backs a green only
      when its figure names ONE line (single element or a total with its
      breakdowns) and is >= Rs 10,000; either-sign match on the cash flow
      only; exact rupee before '000; no zero bucket; an AI pick that
      disagrees blocks green; firm memory = manual confirmations from >= 2
      clients; a failed AI call falls back to search (no ~80-call retry);
      model credited only for rows it decided; unnamed totals kept out of
      rollup runs.
Measured (live, Fable 5.2):           right   green  wrong-green  red
  before (search only)                 91/121     0       0         3
  after, no last-year filing          118/121     2       0         0
  after, with last-year (simulated)   119/121   101       0         0
Limits, stated plainly: (1) the last-year filing is SIMULATED from each
accepted filing's prior-year column — a real previous-year XML has
un-regrouped figures and may collide more; no real pair exists for these
three clients. (2) 52 of 173 labelled lines can't be scored (the filing
carries the figure under no element of that statement) — cash flow is scored
on about half its lines. (3) firm memory is not exercised by the scoreboard
(empty temp root). (4) a line counts right if the proposal is any of up to 3
truth elements.
Next (agreed 10 Nov): D carry-forward of company / directors / auditor /
CARO / disclosures / classifications from last year's XML + this year's
reports; E compare-with-a-filed-XML screen; F one page of questions for the
CS; H format converter (AI reads the layout with figures masked, code reads
the cells, arithmetic proves it; notes first); then G completeness (zeros,
note breakdowns) driven by E's missing-facts list.

Streams D / E / F (10 Nov 2026):
- [x] E — /compare: the generated XML against a filed XML of the same year,
      fact by fact (app/compare.py, scripts/compare_xml.py). 24 Oct Syeds
      output vs its accepted filing: 313 same, 16 differ; the filing has 800
      zeros, 158 text items, 281 figures (72 statement, 209 note) we don't file.
- [x] D — carry-forward from last year's filing (app/carry_forward.py): the
      bindings in profile_fields.json run in reverse. Offers 117 / 102 / 106
      of the 126 inputs on Company + Disclosures for the three accepted
      filings; round trip exact except directors where a filing lists
      different people per axis (generator numbers one list on all three).
      RULE (review blocker, fixed): a carried value is never in an input and
      never saved by a page Save — only "Use last year's" / "Add" (the CS
      copies it in) or a tick on /questions (accept_carried); "Not this year"
      dismisses (dismiss_carried). Offered only when the uploaded XML is
      exactly the previous year's and the same CIN. Dates, amounts and
      year-dependent yes/no answers are quoted, never tickable ("carry"
      marker in profile_fields.json).
- [x] F — /questions: every open doubt on one page (uncertain mappings as
      dropdowns naming who suggested what; agreed greens per statement;
      calculated totals; Generate's decisions; carried-forward ticks; missing
      mandatory details). Answers go through the Review handlers; undo only
      reverts what the page itself did. Linked from Review.
- [x] "Confirm all green" no longer overwrites a row the CS re-picked or
      marked Not filed.
- [ ] Not done: carry-forward of note classifications (Classify screen);
      reading this year's directors'/auditor's report .docx; unmapped note
      classes as questions; workbook_prefill still renders this year's
      shareholders as real form rows (same pattern as the fixed blocker —
      move to explicit Add/tick); Process still lands on Review (its tie-out
      / scale / AI-down banners are not on /questions yet).
Next: G completeness from last year's skeleton (prior-year column fact for
fact, zeros where last year's filing carried the cell and the section is
fully confirmed, note breakdowns), scored on /compare; H format converter.

Streams G / H (10 Nov 2026):
- [x] H — extraction/layout*.py (component, NOT wired yet): one AI call sees
      the workbook with every figure masked and returns coordinates only;
      code reads the cells into the existing types; verify() proves the
      reading; to_standard_workbook exports it. Five workbooks: same figures
      as the rule readers on the three reference clients (450 statement
      figures, four note schedules, 0 differences), right sheets picked
      unaided where the rule reader takes an older-year copy; 46-131 s and
      26k-168k tokens a workbook. Owner decision 10 Nov: send text as built
      (figures, CIN, PAN, e-mail masked; names and addresses are sent).
      To wire: sheet/column choice, verify() findings as questions, generic
      note lines; cache per workbook; run off the request thread.
- [x] G — app/skeleton.py: last year's accepted filing as the template.
      Prior-year figures carried fact for fact where this year's generation
      has none (same CIN, exactly the previous year, same rounding level);
      zeros only for dimension-less year-end balances where the total equals
      its filed lines EXACTLY, the sibling has weight +1 and the cell was 0
      in last year's filing, or (standing) 0 at both of last year's year
      ends on a statement every figured line of which is filed. Each set
      needs one yes from the CS (decision bound to the exact list; a changed
      list after a yes blocks until re-answered). Review fixes: nothing
      carried beneath a line this year's accounts restate; at the earlier
      year end only the taxonomy's opening-balance elements; a carried fact
      that raises any new validator finding is dropped; "Not filed" with a
      figure breaks completeness.
      Measured (accept-all offline, last year simulated incl. a full
      earlier-year column): carried 467 / 590 / 625, absent from the
      accepted filing 2 / 2 / 1, disagreeing 0; zeros offered 6 / 10 / 1,
      wrong 0. Same facts 375->835, 138->725, 209->823.
- [ ] Left by design: ~390-530 zeros a client (note tables, current-year
      plain cells) — "zero last year so zero now" was wrong 5-7 times a
      client on plain cells, 22-50 on note tables. Decide after MCA V5.1.
- [ ] 33 carried "number of..." facts differ from accepted filings in unit
      only (engine: Pure; filings: INR) — check derive_unit.
- [ ] Skynet's stored profile says Lakhs; its accepted filing is Thousands
      (the carry is refused across rounding levels).
- [ ] Typed-dimension rows (directors etc.) are not carried by the skeleton.
- [ ] Next build: note breakdowns — missing current-year figures across the
      three clients: tangible assets 147, share capital 116, income/expense
      sub-classification 106, liabilities/assets sub-classification 64.

Layout reader wired in (10 Nov 2026) — app/reading.py; the rule reader stays
the source of statement figures:
- [x] Runs once per workbook in a background thread after upload (AI key
      set), cached in the filing dir (layout.json keyed by the workbook's
      sha256; reading.json = verify() findings; reading_ack.json = "Seen").
      No key / failed / running / stale -> the wizard behaves as before.
- [x] /sheets: the layout's sheets pre-selected ("chosen by reading the
      workbook"), unit + the cell stating it; no scale pre-selected when the
      two readers' suggestions differ; wrong-year refusal and CS-confirmed
      scale unchanged; a late layout that disagrees sends the CS back to
      Sheets and says why.
- [x] verify() findings become questions ("How the workbook was read").
      Blocking until "Seen": the readers disagree on a filed statement
      figure, or the statement is filed from a sheet the layout did not
      choose. /download, /signoff, /final are held back while one is open.
- [x] Generic note lines come from the layout ONLY when proven: the title
      cell is the note's title, lines stop at the note's total and add up to
      it, and the proof holds nothing against that note; else the rule
      reader. (Review blocker: an overrunning region filed 620 for 500.)
      New warning CLASSIFIED_NOT_TIED when classified lines don't add up to
      the statement figure, whichever reader supplied them.
- [x] /reading.xlsx: "how we read your financials" in the template layout
      with source cells (captions written as text).
- [ ] Unmeasured: how many false-alarm reading questions real workbooks
      raise (one live workbook: 1, a note range). Note-line switch and the
      blocking path proven on synthetic workbooks only.
- [ ] Scale form offers rupees / thousands / lakhs only: a workbook in
      crores or millions is detected but cannot be converted.
- [ ] Process still lands on Review, not /questions.

Note breakdowns (10 Nov 2026):
- [x] N2 — dimensional schedules (engine/profile.py asset_schedule_facts,
      extraction/notes.py, profile_fields.json roles/rollups). Fixed assets:
      class movement totals, net-level movements, parent classes from the
      note's OWN role hierarchy, company totals; intangibles (balances);
      share capital (previous year, subscribed/paid-up/called, shares
      outstanding from the reconciliation, parent + company totals);
      reserves company total; borrowings previous year + members above +
      term x security totals once every line is classified.
      Three clients vs accepted filings: every figure filed in these notes
      equals the filing (0 differ, 0 extra). Missing non-zero figures
      154 / 208 / 202 -> 34 / 153 / 41.
      Withheld unless proven (review fixes): net movements need BOTH the
      gross and accumulated roll-forwards to the rupee (depreciation written
      back on disposals is read); parents/totals need this year's AND last
      year's totals to tie to the statement and no unmapped figured row; a
      member with two parents in the note's role gets no parent; share
      counts need a stated or borne-out par; previous-year share capital
      must tie; company totals need the note's own total to agree;
      borrowings totals need the lines to add up to the statement line.
      Intangible sub-class is a config default (warned every time).
- [x] N1 — plain note lines (app/note_lines.py): a note that ties to a
      statement line gets its own Review section NOTE_<element>; candidates
      are that element's calc descendants; same sources / green rule as
      statements (two extra AI calls a filing); nothing of a note files
      until every figured line is confirmed or Not filed. Live: 41/41
      scorable lines right, 34 green, 0 wrong greens; greens-only adds 24
      cells, 23 equal to the accepted filing (1 = Rs 1,000 rounding).
      Accept-all adds 157 cells, 98 equal — the rest mostly itemise what the
      provider lumped into an "others" element (amber; the CS decides).
      Review fixes: a rule-reader note ties only to the line it is named
      after; an unnamed layout note only on an exact tie + a line that reads
      like a part; named matches first.
- [ ] HPL: 'Sanitary & Plumbing' has no class binding -> fixed-asset
      parents/totals withheld (28); no par value in its note -> 28
      share-capital counts withheld; intangibles note title has a typo;
      borrowings lines indented (rule reader misses them).
- [ ] The balance a year before last (85 figures in the three filings) is
      not filed: the filings repeat the prior-year figure there.
- [ ] Layout reader does not read the depreciation-on-disposals column or a
      row with no closing balance (shows as a reader disagreement).
- [ ] Partly-paid / non-Rs-10 par: issued count still value / 10 as before
      (warned). Unit for an unnamed layout note comes from named notes on
      the same sheet, not the layout itself.
- [ ] Without a layout the rule reader ties notes only on Syeds.

Standalone / consolidated split (11 Nov 2026; 765 passed, 1 skipped;
accuracy 91/121, 0 wrong greens):
- [x] Nature chosen on Start; one filing per (CIN, FY, nature). Consolidated
      folder <fy>-consolidated/, own store under "consolidated" in
      mappings.json, own report-read values under profile["consolidated"]
      (disclosures, caro, note_textblocks, carry_forward_settled); company
      details shared. NatureOfReport filed from the filing, never the profile.
- [x] app.db migrate(): filings UNIQUE(cin, fy, nature), audit_log.nature;
      one transaction, re-checked under the lock.
- [x] Twin source: the other filing's HAND confirmation of a non-positional
      line, one supporting source only.
- [x] Each page carries cin|fy|nature; a POST for another filing -> 409.
      A POST with no token is still allowed (non-JS / test client).
- [x] Last-year XML / compare reference of the other nature refused; one
      stating no nature is accepted for either.
- [ ] DEPLOY: first start of this code migrates data/app.db and the old
      live code then fails on Start. Copy app.db, move xbrl-live and restart
      in one step — only when the owner says.
- [ ] Consolidated notes not built: subsidiary information [202800*],
      consolidated statements [202600*], goodwill on consolidation in the
      intangibles note (subtotals withheld when present). Needs a real
      consolidated workbook + accepted XML.

## 16 Nov — cash-flow family accuracy + Skynet 2024-25
- [x] A cash-flow row may carry the statement's presented movement lines,
      plus the cash components and taxes paid the MCA-accepted filings file
      there (`statement_extra_elements` in validator_rules.json). The notes
      cash-flow ELR is no longer a family, and the CFS calculation closure is
      off (`statement_no_calc_descendants`): InterestIncome, OtherIncome,
      DepreciationExpense and every other P&L line that sums into profit no
      longer fit a cash-flow row.
- [x] Skynet 2024-25 CFS matched to the accepted filing's structure (the five
      printed lines folded into OtherAdjustmentsToReconcileProfitLoss; three
      printed subtotals not filed): 0 errors, 466 facts, 27 warnings.
- [x] Skynet 2023-24 TaxExpense re-confirmed for its own year (4,244,000 /
      -256,000; the stored confirmation was 2024-25's): 0 errors, 439 facts,
      35 warnings.
- [x] A workbook headed for another year now blocks generation
      (WRONG_YEAR_WORKBOOK): HPL's 2024-25 filing holds a 31-03-2024 workbook
      and Yuken's holds a 31-03-2026 one, both otherwise internally
      consistent.
- [x] Derived-total confirmations are kept per value-set, so confirming one
      year no longer unconfirms another (TaxExpense for 2023-24 was invalidating
      2024-25).
- [ ] Syeds, HPL and Yuken 2024-25 are still wholly unconfirmed — no Review
      decisions at all (17 / 19 / 21 errors, all MANDATORY_MISSING,
      UNCONFIRMED_LINES and, for HPL/Yuken, WRONG_YEAR_WORKBOOK). Confirm all
      green per statement, then decide the amber/red rows. Nothing in the tool
      can file an unconfirmed line, and HPL/Yuken need the right year's
      workbook first.

16 Nov — accepted same-year filing as a proposal source (199420b):
- [x] `same_year` source: a figure the accepted filing for THIS year carried
      under exactly one fileable element settles the row green. Syeds 2024-25
      greens 5 -> 55.
- [x] Syeds 2024-25 generates with 0 errors (532 facts, 26 warnings). Every
      fact both filings carry matches MCA's accepted XML; the 9 that differ
      are ₹1,000 '000-rounding. CFS now follows the accepted structure:
      borrowing proceeds combined; odd operating / investing lines combined
      into OtherInflowsOutflows…; printed subtotals ("Operating profit before
      WC changes", "Cash generated from operations") and opening/closing cash
      rows marked not filed; TaxExpense derived total confirmed. Mappings
      recorded as source=matcher under Kiran (not "manual", so they don't feed
      firm/twin memory).
- [x] Item: workbook cash disagreement is now visible at sign-off. Review and
      Generate show every line marked "not filed" with the reason and who
      recorded it (Syeds: "workbook figure 26,636,095 does not equal the
      balance-sheet cash 22,664,851"). No new heuristic; the client question
      stays: ask why the cash-flow closing cash differs from the balance sheet.
- [x] Item: accepted-filing subtotals are filed when our own confirmed parts
      compute the same figure (new `accepted_figures` / `accepted_subtotals`,
      warning ACCEPTED_SUBTOTAL_FILLED). Syeds gains 20 facts (CFS
      AdjustmentsForWorkingCapital / AdjustmentsToProfitLoss /
      AdjustmentsForReconcileProfitLoss / CashFlowsFromUsedInOperations /
      …BeforeExtraordinaryItems / IncreaseDecrease…BeforeEffectOfExchangeRate
      and PL ProfitLossForPeriodBeforeMinorityInterest): 552 facts, still 0
      errors. Every common accepted fact matches but the same 9 ₹1,000
      rounding differences.
- [x] The same completion pass is safe for the other clients: Skynet 2024-25
      regenerates with 0 errors (482 facts, was 466) and 2023-24 with 0 errors
      (440 facts). Warnings say ACCEPTED_SUBTOTAL_FILLED once per statement.
- [ ] Syeds: note-breakdown detail remains incomplete (Rent, Insurance,
      Electricity, Bank charges, MiscellaneousExpenses parts …): our
      OtherExpenses total matches, but the accepted filing carries the note's
      individual lines too. Those figures exist in the workbook; the CS must
      confirm the note lines on Review (NOTE_BREAKDOWN_OPEN). Not derivable
      from the calc linkbase, so never auto-filled.
- [ ] HPL 2023-24: the correct workbook and accepted same-year XML are both
      present; /process now reads it (78 lines: 15 green / 60 amber / 3 red)
      and generation reports 17 errors — 14 mandatory totals + 3 unconfirmed
      sections. Next: confirm the greens per statement, then decide amber
      rows against the accepted filing. HPL 2024-25 still needs its real
      workbook (the upload is headed 31 March 2024 and blocks).
- [ ] Yuken 2025-26 reads but is an Ind-AS workbook in a C&I filing: 107
      unmapped lines and TIEOUT_INCOMPLETE (18 errors). Decide the taxonomy
      (Ind-AS) or supply a C&I-format workbook. Yuken 2024-25 has no workbook.

## 7 Dec — LAN access
- [x] Colleagues got HTTP 400 on `http://172.16.2.170:5001`: the server was
      bound to 0.0.0.0, but `XBRL_TRUSTED_HOSTS` still named the old DHCP
      address 172.16.1.97, so Flask refused every request whose Host was the
      current address. `app.trusted_hosts()` now adds this machine's current
      LAN address + hostname automatically whenever `XBRL_BIND_HOST` is not
      local; tests cover the DHCP change and a LAN Host header with a port.
      Share `http://172.16.2.170:5001` (plain HTTP — `https://` on this port
      fails; the dev server has no TLS).
- [ ] The same HTTP-400 trap on a colleague's first visit should be visible:
      Flask answers a bare 400 with no page. Consider a friendly 400 page when
      the Host is a loopback/private address (never for a foreign domain).
- [x] A caption-only confirmation from before statement-aware memory no longer
      downgrades a line the accepted same-year filing settles (HPL 2023-24
      greens 15 -> 31); when the two disagree the row stays amber and says so.
- [x] Ind-AS last-year XML is classified from its namespace declaration and
      ignored with LAST_YEAR_TAXONOMY instead of raising KeyError in the
      loader (Yuken 2025-26's upload). No raw traceback in the log.
- [x] Filing status is reconciled with `generated.xml` at startup: Syeds
      2025-26 no longer claims 'generated' with no file (its upload is the
      2024-25 workbook; status now has_errors), and Skynet 2024-25 now says
      generated because its file is there.
- [x] Automated all-client regression: `tests/test_client_filings.py` rebuilds
      every filing in data/app.db from its own workbook. A filing marked
      'generated' must still build with zero errors; open filings must not
      crash. 7 passed, 2 skipped (no workbook) on this machine.
- [ ] HPL 2023-24 still has 16 errors / 25 lines awaiting a CS decision after
      the 31 greens were confirmed: the zero-value lines, multi-candidate
      revenue/other-income rows, three unnamed CFS working totals, and the
      mandatory totals they feed. TaxExpense and the totals need Review.
- [x] Skynet 2024-25: MCA V5.1 **clean** after the scale correction and the
      accepted-reference adoption (CS confirmed, 7 Dec 2026). Current
      generated.xml = accepted reference re-emitted: 1,859 facts, 0 internal
      errors, no duplicate facts, no <b> in text blocks. Old 1000x XML and
      sign-off are backed up as `*.bak-wrong-scale-2026-12-07`.
- [ ] Skynet 2024-25: **re-sign** the corrected file. The old sign-off hash
      (dd86daf2…) belongs to the 1000x XML; the app shows it unsigned. Do not
      click "Regenerate from this workbook" unless the generic disclosures and
      tables (phases B/C) are complete.
- [x] MCA V5.1 phases B/C/D for the generic generator (8 Dec 2026). The V5.1
      rules are config (`data/mca_v51_rules.json`), a local mirror checks them
      before sign-off (`validators/mca_v51.py`: 0 findings on MCA's accepted
      Skynet XML, 240 on the one V5.1 rejected), and `engine/mca_required.py`
      fills what can be filled — board's report section by section, the
      accounting-policy note split by Accounting Standard, last year's accepted
      answers, the period's dates, the signing date, the shareholding note —
      each reported by source. A required amount is filed as 0 only where the
      filed figures prove it; everything else is listed for the CS. Asset
      tables file the whole movement grid. Skynet workbook-only: 686 → 2,084
      facts, 0 internal errors. Plan and measurements:
      docs/MCA_V5_1_CORRECTIONS.md.
- [x] Screens for the above (8 Dec 2026). Generate has a "MCA's validation
      tool (V5.1) — pre-check" card, one row per rule broken, and an "MCA asks
      for — your answers" card; the sign-off says when V5.1 will still reject
      the file. Disclosures has an "MCA requires these" card listing exactly
      what the last generation could not fill, with the reason, one input per
      year (type and options from the taxonomy); an answer is saved in the
      profile (`mca_required_answers`) and filed by the next generation.
      The list is written beside the filing at generation time
      (`mca_pending.json`), so the page needs no regeneration to show it.
- [x] Generic MCA structure built: CFS grouping parents, residual detail
      buckets, cash/bank components, trade-receivables security table,
      share-capital class type/zeros, >5% TypeOfShare, prior-year asset
      movements nil, 22 carried boolean disclosures and 56 mandatory nil
      disclosures. Skynet workbook-only output: 685+ facts, 0 internal errors
      (was 505). Remaining: P&L note detail, KMP/signing/products/provisions/
      loans tables, narrative text blocks.
- [ ] P&L note detail (`SalariesAndWages`, `PowerAndFuel`, `Rent`,
      `RepairsToBuilding/Machinery`, `Insurance`, …) comes from the workbook's
      note once the CS confirms its lines on Review. For Skynet 16 lines are
      still open, so those elements are reported `MCA_WAITS_FOR_NOTE` and are
      deliberately NOT filed as 0 (the earlier build did, which was wrong).

- [x] CSR, the board's report and the auditor's report are editable (8 Dec
      2026): a CSR card on Disclosures (obligation, spent, unspent, overheads,
      policy and committee text, the project table and the three-year net
      profit table), and both reports shown as they will be filed, correctable,
      with the CS's wording winning over the .docx. Nothing about this year's
      CSR is carried from last year.
- [x] New check for what MCA's tool cannot see (`validators/figures.py`): a
      tagged amount that is exactly 100x/1000x a figure the filing's own text
      states in rupees, and pairs of figures that contradict each other. On
      MCA's accepted Skynet file it reports exactly the four real errors (the
      CSR obligation of Rs 77,10,316 tagged as Rs 7,71,03,16,000 in three
      fields, and the contradiction that causes) and nothing false.
- [x] Bug fixed: the level of rounding was kept per CLIENT, so switching
      Skynet 2024-25 to rupees on 7 Dec silently changed what 2023-24 would
      file and unconfirmed its derived totals. Each filing now keeps its own
      (`profile['level_of_rounding_by_fy'][fy]`, client-wide value as the
      fallback); every existing filing's level was recorded from the XML it
      produced.
- [ ] Skynet: the workbook line "Corporate Social Responsibility Expenses"
      (Rs 2,13,091) is confirmed as MiscellaneousExpenses, so the CSR spend
      never reaches the CSR note — and the signed annexure says nothing was
      spent. The CS must settle which is right.

### MCA V5.1 on Syeds 2024-25 (14 Dec 2026) — 125 errors, the first real
### measurement of the GENERIC builder (every earlier V5.1 run was on the
### adopted Relyon copy, which passed because it was Relyon's own file)
- [x] The axis DEFAULT member was offered on Classify and picked for all five
      borrowings. XBRL forbids it in a context, so MCA voided the borrowings
      table: 13 errors. Never offered, and dropped wherever stored.
- [x] Share-capital items filed with no class named: ~50 errors. MCA files
      that table at every level of the axis (the specific class, the class
      above, the company total) and so do we now — Syeds 9 items wrong -> 0.
- [x] A note's rounded lines must add up to its statement line EXACTLY (MCA's
      accepted file: 138 calculation checks, 0 inexact). Our tie step only
      looked at BS/PL/CFS roles. `engine.complete.tie_note_details` now spreads
      the rounding onto the note's largest line, never the audited total, and
      reports every move (NOTE_ROUNDING_SPREAD). Syeds 136 checks, 0 inexact.
- [x] Footnote `<th>` cells (MCA's footnote schema allows only `<td>`).
- [x] Employee count / board meetings / % change in shares carried into the
      prior year, which MCA rejects (`current_year_only` in the rules file).
- [x] A carried ROW now keeps the words that identify it (name, type of
      share, country): only figures were carried, so MCA saw rows with a
      percentage and no name — errors 98-100.
- [x] Duplicate PAN on an axis is reported before MCA sees it. Syeds has
      related parties 6 and 7 duplicating 3 and 4 (same PANs, re-entered with
      the names spelt correctly instead of the originals being corrected).
- [ ] Still open on that report, roughly 50: "at least one of" note detail
      (1, 3, 4, 6, 9-11), required elements not filed (107-116), the
      prior-year balance sheet not balancing (117), tangible-asset totals by
      carrying amount (118-119), borrowings summation (120-121), and the
      table-presence rules (122-124). Most need a CS answer or the note
      detail confirmed on Review.
- [ ] **Our mirror is far weaker than MCA's.** On the same file: ours 4
      findings, MCA 125. Every V5.1 error must become a permanent check here,
      or the next filing repeats this. That is the gap to close, not just the
      125.

Manual / gated on you:
- [ ] Run a generated XML through MCA Validation Tool V5.1 on the ThinkPad
      (Windows-only). Every V5.1 error → a permanent validator rule + regression
      case. File 3–5 real clients.
- [x] Set ANTHROPIC_API_KEY + `pip install anthropic` to enable live LLM
      disambiguation and unskip the matcher live eval. (Live eval: Sonnet 4.6
      87/108, greens 10/10. The 5 Oct credit blocker is resolved: the 26 Oct
      Syeds run classified 78/85 lines with claude-sonnet-4-6; the other 7 are
      unlabelled totals with no candidates. Confidence for that run: 5 green /
      62 amber / 18 red — amber means the top-two candidates were close, not
      that the AI was absent. Review now shows the green count explicitly.)
- [ ] Then decide: Ind-AS taxonomy, multi-user auth/billing, Mac Mini/Ollama
      local matcher.

## Notes
- Golden filing in data/golden/: `Syeds Modern Rice Mills Financials310325.xml`
  (taken from ~/Downloads/Scripts/Tools/XBRL/New Syed modern mills/ — Lakshmanan
  to confirm this is the MCA-accepted filed version, and drop any other accepted
  XMLs into data/golden/).
- Source artifact locations differed from HANDOFF Section 2 (files had moved):
  taxonomy from `~/Downloads/Scripts/Tools/XBRL/1 - XBRL-All/XML generator/taxonomy`,
  legacy from `~/Projects/XBRL-Final-Execution` (verified identical to the
  Downloads copy).
