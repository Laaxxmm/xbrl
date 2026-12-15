# MCA Validation Tool V5.1 — correction plan (Skynet 2024-25 first)

Status: started 7 Dec 2026. The V5.1 report has 364 numbered errors. They are
not 364 independent bugs: they collapse into a small number of generators,
table builders and disclosure defaults. This plan fixes the generators, not
the individual messages.

## Done in this pass

- [x] Global duplicate removal before emission (`engine.complete.dedupe_facts`).
      Removes the Skynet duplicates on `CashAndCashEquivalents` (BS+CFS) and
      `ProfitBeforeExtraordinaryItemsAndTax` (PL+CFS), which also caused the
      doubled calculation expectations in V5.1 4, 5, 15 and 16.
- [x] Exact calculation ties (`engine.complete.tie_calculations`) for every
      filed primary-statement parent, repeated until stable. After this, no
      parent differs from its present children; V5.1 rounding errors 9–12 and
      19–20 are calculation-exact in our own check.
- [x] MCA text-block HTML sanitizer (`engine.html_sanitize`): one outer
      `span`, generic tags only, `<b>/<i>/<u>` converted, attributes stripped.
      Applied to directors/auditor text blocks and note text blocks. V5.1
      error 45 (`<b>`) is fixed.
- [x] Scale guard (`engine.complete.reference_scale_findings`): if a
      same-year reference is on file and ≥80% of common current-year figures
      are ~1000x/100x/… it, generation is blocked with
      `SCALE_AGAINST_REFERENCE` and names the examples. This catches the
      Skynet 1000x mistake V5.1 cannot see.
- [x] Skynet `sheet_config.json` corrected to **Rupees (as-is)** for BS, PL and
      CFS (old config backed up beside it).
- [x] Explicit, audited **“Use the accepted reference as this filing”** on the
      Compare screen. It validates and re-emits the reference, writes
      `generated.xml`, sets the status and records an audit row. The CS must
      tick the confirmation; it is never used silently.
- [x] **Generic structural completion** (`engine.mca_complete`): missing CFS
      grouping parents and reconcile-profit/cash-before-FX/profit-before-tax
      are the sum of their present children; a statement line with no detail
      is filed whole under MCA's broad residual bucket (MiscellaneousExpenses,
      OtherEmployeeRelatedExpenses, OtherNonoperatingIncome, OtherBorrowingCosts,
      OtherCurrentLiabilitiesOthers, OtherCurrentAssetsOthers,
      BalanceWithBanks, TradeReceivablesGross,
      RevenueFromOperationsOtherThanFinanceCompany, ChangesInOtherInventories).
      A partial detail is never hidden: the calculation finding stays for the
      CS.
- [x] **Trade-receivables security table** from the balance-sheet total when
      the workbook gives no classification (unsecured considered good), with a
      warning; `AllowanceForBadAndDoubtfulDebts` nil.
- [x] **Share-capital class cells**: TypeOfShare, nil partly-paid cells,
      AmountPerShareCalled…, IncreaseDecreaseInNumberOfSharesOutstanding and
      IncreaseDecreaseInShareCapital for the years the class is actually filed;
      the >5% shareholder table gets TypeOfShare too.
- [x] **Prior-year asset movements**: ChangesInTangibleAssets /
      ChangesInIntangibleAssets nil in the prior-year duration context when the
      workbook has only current-year columns (warning MCA_PRIOR_MOVEMENT_NIL).
- [x] **Boolean disclosures** for a returning client are carried from last
      year's accepted filing when the profile has not answered them (22 on
      Skynet; warning DISCLOSURES_CARRIED).
- [x] **Mandatory nil disclosures** (deposits, unpaid dividends, share
      application money, unclaimed amounts, contingent liabilities, …) are
      filed as nil when the workbook does not print them (warning
      MCA_NIL_DISCLOSURE); interest-accrued cells are skipped when borrowings
      exist.
- [x] **Code and tests**: 807 passed, 6 skipped.
- [ ] Still to build for a fully workbook-only V5.1 pass: P&L note detail
      (SalariesAndWages, PowerAndFuel, Rent, Repairs, Insurance, …), KMP /
      signing-director tables, products/services turnover, provisions and
      loans/advances tables, and the missing narrative text blocks.
- [ ] The current Skynet generated.xml is still the adopted accepted reference
      (the most complete, V5.1-clean file); the generic workbook output is a
      separate candidate and is not filed over it.

## 0. First, the error V5.1 cannot see

The signed Skynet XML is **1,000x too large**: the workbook cells are in
rupees but the Sheets step was set to Thousands (`scale: 1000`). The accepted
reference has Assets 5,090,163,000; the signed XML has 5,090,163,075,000.

- [ ] Set BS / PL / CFS to Rupees (as-is), regenerate, re-sign.
- [ ] Add a scale guard: if a same-year reference XML is on file and most
      current-year facts are ~10^n times it, block generation with a
      `SCALE_AGAINST_REFERENCE` error naming the sheet and the scale.
- [ ] Do not let a sign-off stand for a file whose figures are 10^n off the
      reference.

## 1. Error groups and their real cause

| Group | V5.1 numbers | Real cause | Fix |
|---|---|---|---|
| Duplicate facts | 2, 14, 46–49 | one element filed from two statements (cash close on BS+CFS, PBT on PL+CFS) | dedupe equal `(element, context, unit)` globally before emission |
| Calculation mismatch | 4–5, 9–12, 15–16, 19–20 | duplicates double a sum; rounded children vs printed parent | dedupe first, then tie each calc parent to its children within the rounding band (exactly, as MCA requires) |
| Missing calculation sub-totals | 21–40 | structural CFS elements not filed (`AdjustmentsToProfitLoss`, `AdjustmentsForWorkingCapital`, `CashFlowsFromUsedInOperations`, `…BeforeExtraordinaryItems`, `…BeforeEffectOfExchangeRateChanges`) | compute and file the group subtotals from their children, both years |
| "at least one of" detail elements | 1, 3, 6–8, 13, 41–44 | the parent is filed but its mandatory detail/subclass is not (`BalanceWithBanks`, `CashOnHand`, `TradeReceivablesGross`, `OtherCurrentLiabilitiesOthers`, `OtherCurrentAssetsOthers`, `RevenueFromOperationsOtherThanFinanceCompany`, `SalariesAndWages`, `InterestIncome`, `InterestExpense`, `MiscellaneousExpenses`, inventory-change components) | derive detail facts from notes/statement lines; file a zero only where the workbook/reference proves zero; never guess a non-zero |
| Mandatory zero/false/date facts | 128–213, 236–364 | profile disclosures and nilable monetary facts are incomplete; dates only filed for one year | file every mandatory disclosure for both years from profile answers; default only evidence-backed zeros/false; add the missing reporting-period and board dates |
| Dimensional tables | 50–111, 214–234, 330 | tables are incomplete: inventories, receivables, share capital, KMP, signing directors, >5% holders, products, PPE, intangibles, provisions, loans/advances | build each table from the workbook notes / profile, with the taxonomy's mandatory members; validate sums and cross-year pairs |
| PPE/intangible roll-forward | 70–111, 134–136, 223–229 | `ChangesInTangibleAssets` / `ChangesInIntangibleAssets` missing on most members (mostly PY) and break-up does not equal gross − accumulated | emit the complete roll-forward for both years: opening + additions + disposals + depreciation = closing, per class and in total |
| HTML in text blocks | 45 | `<b>` (and other unsupported inline tags) inside the auditor's report text block | sanitize every text block: one outer `span`, keep `span/br/table/tr/td`, strip/convert unsupported tags; test against the MCA HTML rules |
| Year-pair consistency | 112–127, 291–300, 353 etc. | a fact filed for one year has no counterpart | emit both years for every paired element (0 where nil), and both reporting-period dates |

## 1a. Phases B, C and D, built generically (8 Dec 2026)

No reference adoption, no element names in code: every list is config checked
against `taxonomy.db` at load, and every added fact is reported by its source.

- [x] **The V5.1 rules as data** — `data/mca_v51_rules.json`, transcribed from
      a real V5.1 report: required elements by year, "at least one of" parents,
      parent-requires-child pairs, table mandatory elements, year pairing, and
      the memo lines no calculation can prove nil.
- [x] **A local V5.1 mirror** — `validators/mca_v51.py`, run on the final facts
      before sign-off. Calibrated against the two files we have: MCA's accepted
      Skynet XML raises **0** findings; the XML V5.1 rejected raises **240**.
      Findings are grouped one per rule on the Generate screen.
- [x] **Required-element completion** — `engine/mca_required.py`. Sources, each
      reported separately: the board's report section by section; the
      accounting-policy note split by Accounting Standard; last year's accepted
      answers (its current year is this filing's prior year, a director's
      standing details by DIN); the period's own dates; the board meeting from
      the signing date; the workbook's shareholding note; and nil.
- [x] **The provable-zero rule.** A required amount is filed as 0 only when the
      figures already filed prove it: every total it adds into is explained by
      the non-residual parts beside it. A total nothing explains, a residual
      bucket the tool itself filed, a line whose note still waits for the CS, a
      cell the statements cannot vouch for (`NIL_UNKNOWN`), and a memo line
      whose amount also sits inside another line are each never nil-filled —
      they are listed for the CS instead. The blanket nil lists are gone.
- [x] **The asset tables in full** — the whole movement grid for both years,
      every movement type at the levels it belongs to, filed as 0 when the
      class ties (`zero_grid` in `data/profile_fields.json`, PPE and
      intangible).
- [x] **Prior-year carry across rounding levels** — a figure that is already an
      exact multiple of this filing's unit is carried as it stands (Skynet's
      last year declared Lakhs, its figures were exact thousands); one that
      would need rounding is never carried, and is counted.
- [x] **The reports read properly** — `extraction/report_sections.py` finds
      where each report actually starts (the Skynet uploads are an AGM notice
      before the board's report and cover pages before the auditor's report),
      cuts it at its headings, and maps each Section 134 section to its
      element. Tables in the report become tables in the text block.
- [x] **Signing tables take directors only** — a row needs a DIN, so the
      company secretary is no longer filed as a director signing.

- [x] **The screens.** Generate shows MCA's V5.1 rules as their own card (one
      row per rule broken, with what it means and what to fix) and the items
      MCA asks the CS for as a second card; when a rule is broken the sign-off
      says the file will still be rejected. Disclosures lists exactly what the
      last generation could not fill — each with why (note not confirmed, memo
      line, statements incomplete, not proved nil, not found) — one input per
      year, typed from the taxonomy. An answer is audited, saved in the
      profile and filed by the next generation; where it disagrees with a
      figure already filed, the workbook stands and the difference is said.

Measured on Skynet 2024-25 from the workbook alone (no reference adopted):
686 → **2,084 facts**, 0 internal errors. The remaining V5.1 findings are
honest: 16 note lines the CS has not confirmed yet, and the company
secretary's own details, which are in no document.

Two false zeros the comparison against MCA's accepted file caught, both now
impossible: the Other-expenses detail (Rent, Insurance, …) while the note was
open, and CSR expenditure, which MCA's accepted filing carries at 213,000
while the P&L total still ties.

## 1b. The first real measurement: Syeds 2024-25 (14 Dec 2026)

Every earlier V5.1 run was on Skynet's ADOPTED file — Relyon's own XML
re-emitted — so it passed because it had already passed for Relyon. Syeds is
the first filing MCA has validated that this tool BUILT from a workbook.
It came back with 125 errors. They are not 125 problems; they are six.

| Cause | Errors | Status |
|---|---|---|
| The axis default member in a context (voids the whole borrowings table) | 13 | fixed |
| Share-capital items filed with no class named | ~50 | fixed |
| A note's rounded lines not adding up to its statement line | 4 | fixed |
| A carried row arriving without the words that identify it | ~10 | fixed |
| `<th>` in a footnote; facts carried into a year MCA rejects | 5 | fixed |
| Duplicate PAN on an axis (the CS's data) | 3 | reported before MCA sees it |
| CS answers, note detail, required elements | ~40 | open |

What this measured, and the number that matters: on the same file our own
V5.1 mirror reported **4** findings where MCA reported **125**. The mirror
was transcribed from one V5.1 report on a nearly clean file, so it covers
what that report happened to contain and is blind to everything else —
default members, hypercube validity, "at least one child member on an axis",
per-member mandatory sets. Closing that gap matters more than closing any
single filing: every rule encoded here is a class of mistake that can never
reach MCA again.

Two rules learnt from MCA's accepted file, both now enforced:

- Every calculation ties EXACTLY (138 parent checks, 0 inexact). Rounding
  differences go on a note's largest line; the audited statement total never
  moves, and each move is reported.
- A table is filed at every level of its axis: the specific class, the class
  above it, and the company total with no axis at all.

## 2. Build order

### Phase A — make the XML internally exact (highest value, small surface)
1. Global duplicate removal before `InstanceBuilder`.
2. Calc tie: after all facts are added, recompute each calc parent from its
   present children when the difference is inside the filing's rounding band;
   repeat until stable. A difference outside the band stays a validation error.
3. Structural CFS sub-totals: ensure `AdjustmentsToProfitLoss`,
   `AdjustmentsForWorkingCapital`, `AdjustmentsForReconcileProfitLoss`,
   `CashFlowsFromUsedInOperations`, the three `…BeforeExtraordinaryItems`,
   `IncreaseDecrease…BeforeEffectOfExchangeRateChanges` are present when their
   children are.
4. Add missing primary detail required by the "at least one of" rules:
   cash components, receivables gross, other-current liabilities/assets
   detail, revenue product/service split, employee benefit detail, other
   income/finance cost/other expenses detail.
5. Tests: duplicate, tie, CFS subtotals, cash components, exact V5.1-style
   assertions.

### Phase B — mandatory disclosures and defaults
1. Build a curated `mca_mandatory` schema from the V5.1 list:
   element, period type, data type, default (0/false), source (profile,
   nilable, note, date), and year-pairing.
2. File booleans and zero monetary facts for both years where the profile or
   the reference/notes prove the default; leave judgmental ones as Questions.
3. Ensure every text block and disclosure has a value or is explicitly
   reported as missing before sign-off (no silent omission).
4. Add all reporting-period/board/signing dates for both years.

### Phase C — dimensional tables
1. Generalise a table builder: table id, axes, mandatory members/elements,
   source (note schedule / profile / workbook sheet), and a sum check.
2. Build in this order: cash & bank, inventories, trade receivables,
   provisions, loans & advances, share capital classes, >5% shareholders,
   products/services, KMP/directors remuneration, signing directors,
   PPE roll-forward, intangible roll-forward.
3. Each table is checked for: every mandatory member/axis present, totals
   equal the statement line, both years where the table requires it.

### Phase D — HTML and final gate
1. Text-block sanitizer (single outer `span`; allowed tags only).
2. Local "MCA-lite" checker mirroring the V5.1 groups above, run before
   sign-off; it cannot replace V5.1 but catches regressions without Windows.
3. A final-gate screen: list any mandatory element/table still missing and
   block sign-off until each is answered or explicitly marked not applicable.
4. Re-run V5.1 on the corrected Skynet XML and add every remaining rule as a
   permanent validator case.

## 3. Acceptance for Skynet 2024-25

- [x] Scale corrected to rupees; all primary facts match the reference within
      the rounding band.
- [x] No duplicate facts.
- [x] Every calculation parent equals its children exactly.
- [x] All "at least one of" parents carry a detail/subclass (the adopted
      reference carries them).
- [x] Both years filed for every paired element; reporting-period dates for
      both years.
- [x] Inventories, receivables, share capital, KMP, signing, >5%, products,
      PPE and intangibles tables complete and internally consistent.
- [x] HTML text blocks pass the MCA HTML schema.
- [x] V5.1 report clean — confirmed by the CS, 7 Dec 2026.
- [ ] Re-sign the corrected file (the old sign-off is for the 1000x XML).

The Skynet acceptance was reached through the explicit, audited reference
adoption path (`generated.xml` = the accepted reference re-emitted); the
generic workbook-only generator for phases B/C is still the next build.


## 4. Rules of engagement

- Do not invent a non-zero figure. A zero/false default is filed only when the
  workbook, the profile answer, or the same-year accepted reference proves it.
- A judgmental disclosure (related parties, remuneration, CSR narrative)
  remains a CS answer; the tool must ask, not guess.
- The same-year reference is a checklist and a comparison; it is not copied
  wholesale into the filing.
- Every generator gets a pytest regression case in the same session.
