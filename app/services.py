"""
Wizard pipeline orchestration — ties the real Phase 1-5 components together:

  extraction (Phase 4) -> matcher (Phase 2) -> review rows
  confirm -> per-client mapping memory + audit log (Guardrail 8)
  generate -> engine (Phase 3) -> validators (Phase 5)

No numbers pass through the LLM (rule 5): extraction is deterministic;
the matcher only proposes element NAMES for human confirmation.
"""

import os
import re
import json
import hashlib
import functools
import html as _html
import logging
from dataclasses import dataclass, field, asdict
from decimal import Decimal, ROUND_HALF_UP
from typing import List, Optional

from datetime import date, timedelta

from extraction.excel import (extract_statements, detect_scale_hint,  # noqa: F401
                              section_sheet_candidates)
from matcher.match import Matcher
from matcher.classify import Classifier, OFFLINE_MODEL
from matcher.memory import ClientMemory, NATURES, STANDALONE
from matcher.normalize import normalize_label, tokens
from extraction.notes import (SCALES as _SCALES,                     # noqa: F401
                              note_totals as _note_totals)
from matcher.confidence import (PRIOR_MIN_FIGURE, FIRM_MIN_CLIENTS,
                                source_confidence)
from matcher.firm_memory import FirmMemory, _POSITIONAL
from engine.load import parse_instance, instance_taxonomy
from engine.complete import (dedupe_facts, tie_calculations, tie_note_details,
                             reference_scale_findings)
from engine.mca_complete import complete_mca_structure
from engine.instance import InstanceBuilder
from engine.facts import Fact, standard_units, derive_unit, is_numeric
from engine.contexts import ReportingPeriod, generate_base_contexts
from validators import validate_all

# statement display order for the review screen
SECTION_ORDER = {"BS": 0, "PL": 1, "CFS": 2}
SECTION_TITLE = {"BS": "Balance Sheet", "PL": "Statement of Profit & Loss",
                 "CFS": "Cash Flow Statement"}


def _is_note(section) -> bool:
    """A Review section that holds a note's lines, not a statement's — the
    breakdown of one statement line (app/note_lines.py)."""
    from app import note_lines
    return note_lines.is_note(section)


def section_title(section, db=None) -> str:
    """The heading of a Review section: a statement's title, or — given the
    taxonomy — "Note — breakdown of <the statement line>"."""
    if db is not None and _is_note(section):
        from app import note_lines
        return note_lines.title(db, section)
    return SECTION_TITLE.get(section, section)

# Plain-English descriptions of validator codes for the generate screen. The
# raw code stays visible in the UI (tests rely on it); this only adds a
# one-line "what it means" + "how to fix it" for the non-technical CS.
FRIENDLY_ERRORS = {
    # notes that break a statement line into its parts (app/note_lines.py)
    "NOTE_BREAKDOWN_OPEN": {
        "what": "A note that breaks a statement line into its parts still has "
                "lines you have not decided, so none of that note is filed.",
        "fix": "On Review, confirm each line of the note or mark it not filed. "
               "This does not hold up the filing."},
    "NOTE_BREAKDOWN_NOT_TIED": {
        "what": "A note in the workbook could not be matched to a statement "
                "line, so its lines are not offered or filed.",
        "fix": "Check the note's total against the statement line it explains, "
               "and that the note's title is that line's caption."},
    "NOTE_BREAKDOWN_DROPPED": {
        "what": "You confirmed lines of a note earlier, but the statement line "
                "it breaks down is no longer filed under an element with parts.",
        "fix": "Re-confirm the statement line on Review, then run Process "
               "again to refresh the note's lines."},
    "NOTE_BREAKDOWN_FAILED": {
        "what": "The notes that break statement lines down could not be read; "
                "none is filed. The statements are unaffected.",
        "fix": "Nothing to do for this filing — please report it."},
    "NOTE_PART_MISFIT": {
        "what": "A note line is confirmed as an element that is not a part of "
                "its statement line.",
        "fix": "Re-pick that line on Review from the note's own list."},
    "NOTE_PART_ALREADY_FILED": {
        "what": "A note's lines add up to a different figure from the one the "
                "filing already carries for the same element.",
        "fix": "The figure already filed stands. Check which is right: re-pick "
               "the note line, or correct the line or schedule it clashes with."},
    "NOTE_PART_OVER_PARTS": {
        "what": "One line of a note is confirmed as a total, and other lines of "
                "the same note as that total's parts.",
        "fix": "Re-pick the line as a part beside the others (often an "
               "“others” element)."},
    "NOTE_SUBTOTAL_ADDED": {
        "what": "A sub-total between a note's parts and the statement line was "
                "filed as the sum of those parts, so every level adds up.",
        "fix": "Nothing to do unless the sub-total looks wrong — then check "
               "the note lines beneath it on Review."},
    "ACCEPTED_SUBTOTAL_FILLED": {
        "what": "A subtotal the MCA-accepted filing carries was filed because "
                "your own confirmed lines add up to the same figure. The value "
                "filed is the accepted filing's.",
        "fix": "Check the subtotal and the lines beneath it on Preview. "
               "Nothing to do if they match the accounts."},
    "CALC_SUBTOTAL_ADDED": {
        "what": "A missing sub-total was filed as the sum of its confirmed "
                "parts so a filed total adds up in the taxonomy's calculation.",
        "fix": "Check the named parts on Preview. Re-pick a line on Review if "
               "one of them is wrong."},
    "CALC_TIED": {
        "what": "A filed total was a rounding amount off the sum of its filed "
                "components. MCA requires exact addition, so the total was set "
                "to that sum.",
        "fix": "Check the affected totals on Preview; the change is at most the "
               "filing's rounding unit per component."},
    "MCA_STRUCTURE_ADDED": {
        "what": "MCA's table/calculation rules expect grouping sub-totals and "
                "at least one detail under some statement lines. Missing ones "
                "were completed from the filed lines (a sum) or by filing the "
                "line whole under its residual 'other' bucket.",
        "fix": "Check the named facts on Preview. If the workbook has a finer "
               "split, confirm those note lines on Review and regenerate; the "
               "residual bucket will then be replaced by the actual detail."},
    "TRADE_RECEIVABLES_SECURITY_ASSUMED": {
        "what": "The workbook does not classify trade receivables as secured, "
                "unsecured or doubtful. The whole balance was filed as "
                "unsecured considered good so MCA's table is complete.",
        "fix": "If any receivable is secured or doubtful, reclassify it on "
               "Review and regenerate."},
    "MCA_PRIOR_MOVEMENT_NIL": {
        "what": "MCA's tangible/intangible table asks for the prior year's "
                "movement; this workbook has only the current year's movement "
                "columns, so the prior-year cell was filed as nil.",
        "fix": "Check the prior-year movement in the fixed-assets schedule. If "
               "it was not nil, add it and regenerate."},
    "DISCLOSURES_CARRIED": {
        "what": "Some 'whether the company…' disclosures were not answered in "
                "the profile, so last year's accepted filing's answer was "
                "carried forward.",
        "fix": "Check them on Disclosures and change any that no longer apply "
               "(a new subsidiary, related-party transaction, CSR obligation, …)."},
    "MCA_NIL_DISCLOSURE": {
        "what": "Mandatory disclosures that the workbook does not print were "
                "filed as nil — deposits, unpaid dividends, share-application "
                "money, contingent liabilities and similar items a private "
                "company commonly has none of.",
        "fix": "Check them on Disclosures. If any is not nil, enter the figure "
               "and regenerate."},
    "SCALE_AGAINST_REFERENCE": {
        "what": "The filing's figures are a power of ten off the same-year "
                "accepted reference XML — usually the workbook is in rupees "
                "but the Sheets step says Thousands (or the reverse).",
        "fix": "Open Sheets and set each statement to the scale its cells are "
               "actually in, then Process and Generate again. Never file this "
               "XML."},
    "NOTE_LINES_COMBINED": {
        "what": "Several lines of a note are confirmed as the same element and "
                "are filed as one figure, their sum.",
        "fix": "Nothing to do if that is intended; otherwise re-pick one of "
               "the lines on Review."},
    "NOTE_PRIOR_YEAR_NOT_FILED": {
        "what": "A note's previous-year figures do not add up to its statement "
                "line's previous-year figure, so only this year's are filed.",
        "fix": "Check the note's previous-year column in the workbook."},
    "MANDATORY_MISSING": {
        "what": "A fact the MCA taxonomy requires on every filing is missing.",
        "fix": "Company name, address and listed status come from Company "
               "details (Step 1); totals come from confirming the statement "
               "lines on Review (or, when the workbook doesn't print a total, "
               "its derived total there). Fill it in, then generate again."},
    "ELEMENT_UNKNOWN": {
        "what": "A tagged element isn't recognised in the C&I taxonomy.",
        "fix": "Re-pick that line item from the element list on the Review "
               "screen."},
    "PERIOD_MISMATCH": {
        "what": "A figure is reported against the wrong period (e.g. a "
                "year-end balance placed in a full-year period).",
        "fix": "On Review, confirm the item maps to an element of the correct "
               "period type."},
    "UNIT_MISSING": {
        "what": "A monetary or numeric fact has no unit (INR or shares).",
        "fix": "Regenerate — units are added automatically; if it persists, "
               "the element mapping is wrong, so re-pick it on Review."},
    "UNIT_UNEXPECTED": {
        "what": "A fact carries a unit the taxonomy doesn't expect for that "
                "element.",
        "fix": "Re-check the mapping on Review — a non-monetary item may be "
               "mapped to a monetary element."},
    "CALC_ROLLUP": {
        "what": "A subtotal doesn't equal the sum of the parts filed for it, "
                "as the taxonomy's calculation rules require.",
        "fix": "Check the component figures in your workbook add up to the "
               "subtotal. If the line you mapped is itself a total, map it to "
               "the part element instead (the total is then derived) and mark "
               "any zero duplicate “Not filed” on Review. Then generate again."},
    "CALC_ROUNDING": {
        "what": "A subtotal is off the sum of its parts only by '000 rounding "
                "(each figure is rounded on its own).",
        "fix": "Allowed here, but MCA's validation tool may flag it. To tie "
               "exactly, adjust the subtotal (or one component) in your "
               "workbook by the amount shown, as accepted filings do."},
    "TYPE_INVALID": {
        "what": "A value doesn't fit its element's type — e.g. a number where "
                "a date belongs, or a word outside the taxonomy's allowed list. "
                "MCA's validation tool would reject the file.",
        "fix": "Correct it where it was entered (Company details, the "
               "disclosures, or the line's element on Review), then generate "
               "again."},
    "NOTE_ROUNDING_SPREAD": {
        "what": "Each note line is rounded on its own, so a long note can miss "
                "its statement line by a few thousand. MCA rejects any "
                "difference, so the rounding was put on the note's largest "
                "line. The statement's own figure is untouched.",
        "fix": "Nothing to do unless a line must keep its exact printed "
               "figure — then correct the note in the workbook."},
    "BS_EQUATION_ROUNDING": {
        "what": "The balance sheet is out by a small amount in one of its "
                "columns. It is inside the filing's rounding, so our own "
                "checks pass it — but MCA's validation tool allows no "
                "difference at all and will reject the file.",
        "fix": "Correct that column in the workbook so it adds up exactly, "
               "then process and generate again."},
    "FIGURE_SCALE_SUSPECT": {
        "what": "A tagged amount is exactly 100 or 1,000 times a figure the "
                "filing's own text states — the usual sign of rupees typed "
                "into a box that was in thousands or lakhs.",
        "fix": "Check the figure against the signed accounts or annexure and "
               "correct the one that is wrong. MCA's tool cannot see this."},
    "TEXT_CHARACTER_LOST": {
        "what": "An amount in a text block begins with “?” where a rupee sign "
                "belongs. The character was lost before the text reached this "
                "filing — usually by an earlier tool writing it out wrongly.",
        "fix": "Retype that text on Disclosures (the board's report, the "
               "auditor's report or the CSR card), then generate again."},
    "FIGURES_DISAGREE": {
        "what": "Two figures in the filing contradict each other.",
        "fix": "Check both against the signed accounts and correct the wrong "
               "one on Disclosures or Review."},
    "MCA_V51_REQUIRED": {
        "what": "MCA's validation tool requires these elements and the filing "
                "does not carry them.",
        "fix": "Most are filled once every note line is confirmed on Review. "
               "What is left is answered on Disclosures."},
    "MCA_V51_DETAIL": {
        "what": "A line is filed with none of its detail. MCA needs at least "
                "one detail line under each of these.",
        "fix": "Confirm that line's note on Review so its breakdown is filed."},
    "MCA_V51_REQUIRES": {
        "what": "MCA requires another element beside one that is filed.",
        "fix": "Confirm the statement line it belongs to, or answer it on "
               "Disclosures."},
    "MCA_V51_DUPLICATE": {
        "what": "Two rows of a table carry the same value where MCA requires "
                "it to be unique — usually the same party entered twice, once "
                "with its name misspelt.",
        "fix": "On Disclosures, correct the first row and remove the duplicate "
               "instead of adding a second one."},
    "MCA_V51_TABLE": {
        "what": "A table row is missing something MCA requires of every row "
                "(a date of birth, a shareholding, a turnover).",
        "fix": "Fill the missing details on Company details or Disclosures."},
    "MCA_V51_MOVEMENT": {
        "what": "An asset balance is filed at a year end without that year's "
                "movement, which MCA rejects.",
        "fix": "Check the fixed-asset schedule has both years' columns."},
    "MCA_V51_PAIR": {
        "what": "A figure is filed for one year only. MCA wants both years.",
        "fix": "Check the workbook's prior-year column for that line."},
    "MCA_V51_HTML": {
        "what": "A text block uses HTML tags MCA's checker rejects.",
        "fix": "Report this — the tool cleans report HTML and should have "
               "caught it."},
    "MCA_REQUIRED_UNANSWERED": {
        "what": "MCA requires these and they are not in the workbook, the "
                "reports or last year's filing. Nothing was guessed.",
        "fix": "Answer them on Disclosures, or confirm the note line that "
               "carries the figure on Review."},
    "MCA_WAITS_FOR_NOTE": {
        "what": "MCA requires these and the workbook's note for their line "
                "still has lines to confirm, so nothing was filed for them "
                "(filing 0 could be wrong).",
        "fix": "Confirm the note's lines on Review; they are then filed from "
               "the workbook."},
    "MCA_NIL_DISCLOSURE": {
        "what": "Required by MCA, not printed in the workbook, and the filed "
                "figures prove them nil, so they are filed as 0.",
        "fix": "Nothing to do unless one of them is not nil — then confirm "
               "its line on Review."},
    "MCA_PROFILE_DIFFERS": {
        "what": "A person's details differ between Company details and last "
                "year's accepted filing. Nothing was overwritten.",
        "fix": "Check which is right on Company details."},
    "MCA_NOT_IN_BOARD_REPORT": {
        "what": "The board's report makes no such disclosure, so each is "
                "filed as 'Not applicable'.",
        "fix": "If one does apply to the company, enter it on Disclosures."},
    "MCA_COMPLETION_FAILED": {
        "what": "The MCA completion step could not run. The rest of the "
                "filing is unaffected.",
        "fix": "Report this."},
    "NIL_UNKNOWN": {
        "what": "Some note disclosures (e.g. quoted/unquoted investments, "
                "receivables over six months) weren't filed because the "
                "statements don't show whether they are nil.",
        "fix": "Confirm all balance-sheet lines on Review. If the company has "
               "investments, their breakdown comes from the investments "
               "note."},
    "PY_DIFFERS": {
        "what": "A prior-year figure differs from the same figure in last "
                "year's filing.",
        "fix": "Fine if the comparative was restated; otherwise check the "
               "line's element and the workbook's prior-year column."},
    "PY_MOSTLY_DIFFERS": {
        "what": "Most prior-year figures differ from last year's filing.",
        "fix": "Usually the wrong workbook, sheet or scale — re-check them "
               "on the sheet-picker and Upload steps."},
    "LAST_YEAR_PERIOD": {
        "what": "The uploaded last-year XML isn't the previous year's filing.",
        "fix": "Upload the filing for the previous year to get the prior-year "
               "cross-check."},
    "LAST_YEAR_TAXONOMY": {
        "what": "The uploaded last-year XML is an Ind-AS filing; this filing "
                "uses the C&I (Indian GAAP) taxonomy, so its figures and "
                "elements cannot be used.",
        "fix": "Upload this company's C&I filing, or start an Ind-AS filing "
               "for this year. The rest of this filing is unaffected."},
    "XML_FIDELITY": {
        "what": "The XML written to disk doesn't read back exactly as built.",
        "fix": "Nothing is filed. This is a tool fault — report it."},
    "LINES_COMBINED": {
        "what": "Several statement lines are filed as one element, added "
                "together — as you chose on Review.",
        "fix": "Nothing to do if that is how the accepted filing reports them."},
    "SIGN_UNVERIFIED": {
        "what": "A negative cash-flow line is filed where its sign can't be "
                "checked: the element is in no sum, or it can be a payment "
                "or a refund and the workbook's totals didn't settle which.",
        "fix": "On Review, pick the version of the element classified as "
               "operating / investing / financing activities, and confirm "
               "the other lines of its total."},
    "NOTE_CLASS_UNMAPPED": {
        "what": "A line of a note schedule (a reserve component, an asset "
                "class) matches no taxonomy member in the binding, so it "
                "isn't filed.",
        "fix": "If it carries a real balance, add its caption to the "
               "member binding in data/profile_fields.json, or ask for it "
               "to be added."},
    "NOTE_DIFFERS": {
        "what": "A note schedule's total doesn't equal the statement line it "
                "breaks down (share capital, reserves, inventories, fixed "
                "assets). Both come from your workbook; they disagree.",
        "fix": "Check the note against the statement in the workbook. Both "
               "figures are filed as shown."},
    "NOTE_NOT_TIED": {
        "what": "A note schedule on a separate sheet totals to the statement "
                "line at no scale (rupees, thousands, lakhs…), so its unit "
                "can't be established — it is not filed.",
        "fix": "Check the note's figures and unit in the workbook; the "
               "statement line itself is filed."},
    "NOTE_ROLLFORWARD": {
        "what": "The note's closing balance isn't its opening balance plus "
                "the year's movements — the workbook's note doesn't add up.",
        "fix": "Check the note in the workbook; the filing carries the "
               "figures as the workbook shows them."},
    "NOTE_NOT_FILED": {
        "what": "Part of a note schedule is left out because the workbook "
                "doesn't prove it — a par value that isn't stated, a share "
                "count the note doesn't bear out, or last year's figures "
                "that don't tie to the statement.",
        "fix": "Check the note in the workbook. If the figures are right, "
               "state the missing detail in the note (for example the par "
               "value per share) and process the workbook again."},
    "NOTE_SUBCLASS_ASSUMED": {
        "what": "The workbook doesn't say whether these assets were bought "
                "or built in-house, so the tool filed them under its "
                "default sub-class.",
        "fix": "Check the sub-class named in the message is right for this "
               "company before you sign off."},
    "NOTE_CLASS_AMBIGUOUS": {
        "what": "The taxonomy places this class under more than one parent "
                "(or none) in this note, so only the class itself and the "
                "total are filed — no parent class.",
        "fix": "Nothing to do unless MCA's tool asks for the parent class."},
    "SIGN_NORMALISED": {
        "what": "The workbook shows this line with the sign of its effect (an "
                "outflow in brackets); MCA files the amount in the taxonomy's "
                "convention, so the sign was turned.",
        "fix": "Nothing to do if the line is right — check it once against "
               "the accounts."},
    "TOTAL_NOT_CONFIRMED": {
        "what": "A total MCA requires isn't printed in your workbook, but it "
                "can be computed from the lines you confirmed.",
        "fix": "On Review, check the parts under “Totals the workbook doesn't "
               "print” and confirm the total."},
    "READING_NOT_SEEN": {
        "what": "The workbook was read twice — by the standard reader, whose "
                "statement figures are filed, and by reading its layout — and "
                "the two disagree on a statement figure, or on which sheet "
                "holds the statement.",
        "fix": "Look at the cell or sheet named, then on the Questions page "
               "either say you have seen it and the workbook (or the sheet "
               "you chose) is right, or upload a corrected workbook."},
    "CLASSIFIED_NOT_TIED": {
        "what": "The classified lines of a note do not add up to the statement "
                "line the note breaks down, so the classified figures filed "
                "would not agree with the statement.",
        "fix": "On Classify, confirm every line of the note (and only its "
               "lines); if the note itself does not add up to the statement, "
               "correct the workbook and upload it again."},
    "NOTE_LINE_NOT_IN_NOTE": {
        "what": "A line classified earlier turns out to lie outside its note "
                "(below the note's total), so it is no longer filed there.",
        "fix": "Nothing to do if the line was never part of that note; "
               "otherwise check the note's layout in the workbook."},
    "TIEOUT_INCOMPLETE": {
        "what": "Figures in the statements were not read (an unusual layout, "
                "e.g. a side-by-side balance sheet, or formulas saved without "
                "their results), so the filing would silently miss them.",
        "fix": "Follow the message: re-save the workbook in Excel, or lay the "
               "statement out one column per year (or use the template), "
               "then upload again."},
    "UNCONFIRMED_LINES": {
        "what": "Statement lines carrying figures haven't been confirmed, so "
                "the filing would silently leave them out.",
        "fix": "On Review, confirm each line's element — or, if a line must "
               "not be filed (a working total, a duplicate), mark it "
               "“Not filed”."},
    "SHARES_FRACTIONAL": {
        "what": "A number-of-shares element holds a figure with a fraction — "
                "usually earnings per share filed under a share-count tag.",
        "fix": "On Review, re-pick that line's element: EPS lines take the "
               "per-share element (Basic / Diluted earnings per share)."},
    "MAPPING_MISFIT": {
        "what": "A confirmed statement line is mapped to an element that can't "
                "hold its amount (text/date, the wrong period type, or an "
                "element that belongs to a note or another statement), so it "
                "was not filed.",
        "fix": "Re-pick that line's element on Review, then generate again."},
    "BS_EQUATION": {
        "what": "The balance sheet doesn't balance — total assets don't equal "
                "total equity and liabilities.",
        "fix": "Correct the figures in your workbook so assets equal equity "
               "plus liabilities."},
    "CONTEXT_UNDEFINED": {
        "what": "A fact refers to a reporting context that wasn't defined in "
                "the document.",
        "fix": "Regenerate; if it persists, a note or dimensional mapping is "
               "incomplete — confirm it on the Classify screen."},
    "YOY_ANOMALY": {
        "what": "A figure moved sharply from last year.",
        "fix": "Confirm the change is genuine; no action is needed if the "
               "movement is expected."},
    "SIGN_UNUSUAL": {
        "what": "A figure has an unusual sign for its element (e.g. a negative "
                "where a positive is normal).",
        "fix": "Check the figure's sign against your workbook."},
    "EXTREME_VALUE": {
        "what": "A figure is far outside the usual range for its element.",
        "fix": "Verify the figure and its scale (full rupees, not '000)."},
}


@dataclass
class ReviewRow:
    label: str                       # as it reads in the accounts
    section: str
    cy_value: Optional[Decimal]
    py_value: Optional[Decimal]
    source: str                      # e.g. "BS!E13"
    proposed_element: Optional[str]
    confidence: str                  # green | amber | red
    reasons: List[str] = field(default_factory=list)
    candidates: List[dict] = field(default_factory=list)  # {element,label}
    note_ref: Optional[str] = None
    prompt_hash: Optional[str] = None
    model: Optional[str] = None
    hint: str = ""                   # plain-English guidance for the CS
    is_unlabelled: bool = False      # subtotal/blank-label row
    from_memory: bool = False        # mapping carried from a prior filing
    side: Optional[str] = None       # BS: liabilities | assets (from headings)
    # what each proposal source said: {"last_year": [elements], "ai": element,
    # "firm": {"element", "clients"}, "search": element} — absent when silent
    sources: dict = field(default_factory=dict)
    # a line of a note (app/note_lines.py): {"title", "of" (the statement
    # line it breaks down), "of_section", "parent", "unit", "reader", "py"}
    note: Optional[dict] = None


def _hint(level, classify_status, reasons, has_label, from_memory=False) -> str:
    """Turn internal confidence reasons into one plain-English sentence."""
    if not has_label:
        return ("No printed name — this is usually a total or subtotal (e.g. "
                "Total assets, Current liabilities). Totals are required in "
                "the filing: search for the matching total and confirm it.")
    if from_memory:
        return "Reused from this client's last filing — confirm it still applies, or re-pick if the accounts changed."
    if classify_status == "no_candidates":
        return "No match found — type in the box to search, then pick the right element."
    if level == "green":
        return ""
    joined = " ".join(reasons)
    if level == "amber":
        if "period mismatch" in joined:
            return "This element doesn't fit this statement's period — please check."
        if "opening balance" in joined:
            return ("Opening balance — filed at last year-end (the previous "
                    "31 March), not this year's.")
        if "gap" in joined:
            return "A few similar elements scored close — confirm this is the right one."
        if "balance" in joined:
            return "The debit/credit side looks unusual for this element — double-check."
        if "differs from last year" in joined:
            return "This differs from last year's mapping — confirm the change is intended."
        return "Please review and confirm."
    # red
    if "period mismatch" in joined:
        return "The best match doesn't fit this statement's period — you must choose the right element."
    return "You must choose the correct element before generating."


def make_matcher(db, memory=None, offline=False) -> Matcher:
    """Real LLM matcher when ANTHROPIC_API_KEY is set; otherwise (or with
    offline=True) a deterministic retrieval-only matcher (propose retrieval
    #1) so the wizard and Loop D run offline. Confidence is computed
    identically either way."""
    if os.environ.get("ANTHROPIC_API_KEY") and not offline:
        return Matcher(db, memory=memory)
    top1 = Classifier(decide_fn=lambda prompt: '{"choice": 0}',
                      model=OFFLINE_MODEL)
    return Matcher(db, classifier=top1, memory=memory)


def _src(ref) -> str:
    if ref is None:
        return ""
    if ref.cell:
        return f"{ref.sheet}!{ref.cell}"
    if ref.page:
        return f"p.{ref.page}"
    return ref.document


def review_label(li) -> str:
    """A line item's base review label: its printed label, or a positional
    stand-in for rows without one (subtotals)."""
    if li.label and li.label.strip():
        return li.label.strip()
    return f"(unnamed total · {li.section} row {li.row})"


def review_labels(items) -> list:
    """The labels line items are shown, confirmed and remembered under —
    aligned with `items`. A printed label repeated within one statement (the
    two 'TOTAL' rows of a balance sheet) gets its row appended, else both rows
    share one confirmation and e.g. Assets can never be filed. Review and
    generation MUST both use this, or confirmations miss their rows."""
    from collections import Counter
    base = [review_label(li) for li in items]
    # captions that differ only in case/spacing/hyphens normalise to ONE memory
    # key — so they count as repeats too ("Short-term loans and advances" vs
    # "Short Term Loans and advances" in one cash flow are two lines)
    seen = Counter((li.section, normalize_label(b)) for li, b in zip(items, base))
    return [f"{b} · {li.section} row {li.row}"
            if seen[(li.section, normalize_label(b))] > 1 else b
            for li, b in zip(items, base)]


_LABEL_KEYS = {}
# balance-sheet headings -> which side the lines below sit on (Schedule III
# vertical form, and the older "sources / application of funds" form)
_BS_SIDES = {"equity and liabilities": "liabilities", "liabilities": "liabilities",
             "sources of funds": "liabilities", "assets": "assets",
             "application of funds": "assets"}
_SIDE_BALANCE = {"liabilities": "credit", "assets": "debit"}

# A Schedule III bucket that names no concept of its own — "(ii) Others" under
# "(a) Trade payables". Matched on its own it retrieves the bare taxonomy
# element `Others`, which is a DEBIT asset bucket; the figure belongs to the
# heading's element (TradePayables). Such a line is only ever filed through
# the heading above it, never as `Others`.
_GENERIC_BUCKETS = frozenset({
    "others", "other", "others specify", "other specify", "any other",
    "miscellaneous", "other items", "others including",
})


def is_generic_bucket(label: str) -> bool:
    return normalize_label(label) in _GENERIC_BUCKETS


_OPENING_BALANCE = re.compile(
    r"\b(?:beginning of(?: the)? (?:year|period)|opening cash)\b")


def is_opening_balance(label: str, section: str = None) -> bool:
    """A cash-flow OPENING balance row ("cash and cash equivalents at the
    beginning of the year"). Its current-year figure is the PRIOR year-end
    balance, so it files in the prior-year instant context — not this year's
    (the accepted filings place it at the previous 31 March)."""
    return (section == "CFS"
            and bool(_OPENING_BALANCE.search(normalize_label(label))))


_OPENING_NOTE = ("opening balance — files at the previous year end "
                 "(last 31 March), not this year's")

_ENUM_NUM = re.compile(r"^\s*\(?\d{1,2}\)?[.)]?\s")
_ENUM_ROMAN = re.compile(r"^\s*\((i{1,3}|iv|v|vi{0,3}|ix|x{1,3})\)\s", re.IGNORECASE)
_ENUM_ALPHA = re.compile(r"^\s*\([a-z]\)\s", re.IGNORECASE)


def _enum_level(label: str) -> int:
    """Depth implied by a Schedule III numbering prefix ("(1)" 1, "(a)" 2,
    "(ii)" 3, none 0) — the one structural signal the workbook gives without
    reading cell indentation."""
    s = label or ""
    if _ENUM_NUM.match(s):
        return 1
    if _ENUM_ROMAN.match(s):
        return 3
    if _ENUM_ALPHA.match(s):
        return 2
    return 0


def _heading_for(items, index: int):
    """The nearest printed heading above a row at a shallower enumeration
    depth — "(ii) Others" -> "(a) Trade payables". None when the workbook
    gives no such heading."""
    level = _enum_level(items[index].label)
    for j in range(index - 1, -1, -1):
        prev = items[j]
        if prev.section != items[index].section:
            break
        if not prev.label or not prev.label.strip():
            continue
        if _enum_level(prev.label) < max(level, 2) or level == 0:
            return prev.label.strip()
    return None


def statement_items(xlsx_path: str, db, overrides=None) -> list:
    """The valued primary-statement line items, with labels the workbook
    wrapped over two rows joined (see extraction.excel.merge_wrapped_labels).
    The one source for Review (process) and Generate, so both see the same
    lines under the same labels."""
    from extraction.excel import merge_wrapped_labels, label_key
    path = db.con.execute("PRAGMA database_list").fetchone()[2]
    if path not in _LABEL_KEYS:
        _LABEL_KEYS[path] = frozenset(
            label_key(r[0]) for r in db.con.execute(
                "SELECT label FROM labels WHERE lang='en'"))
    result = extract_statements(xlsx_path, overrides)
    merged = merge_wrapped_labels(result.line_items, _LABEL_KEYS[path])
    side = {}
    for li in merged:                       # BS side from its own headings
        if li.section == "BS" and not li.has_value():
            side["BS"] = _BS_SIDES.get(normalize_label(li.label), side.get("BS"))
        li.side = side.get(li.section)
    for i, li in enumerate(merged):         # heading above a numbered sub-line
        if is_generic_bucket(li.label):
            li.heading = _heading_for(merged, i)
    return [li for li in merged if li.has_value()]


def propose_for_line(matcher, db, li, lab=None, prior=None):
    """(match, confidence level, reasons) for one statement line. Green needs
    every computed signal (Guardrail 5): numeric candidates only (the line
    carries a figure); the statement's period type (BS instant, P&L duration
    — a mismatch is red); the balance-sheet side from its headings (equity
    and liabilities credit, assets debit); agreement with the element last
    year's accepted filing used for this line's prior-year figure (prior);
    and a cash-flow line is never auto-green as a balance (instant) element —
    only opening/closing cash is one. (The sibling-rollup signal needs the
    whole statement: see _rollup_signals.)

    A generic bucket ("(ii) Others") is matched on the heading above it and
    filed under that heading's element — never as the bare `Others` element,
    which is a debit asset bucket that silently misfiled trade payables."""
    if _is_note(li.section):            # a note's line: one of its line's parts
        from app import note_lines
        return note_lines.propose(matcher, db, li, lab)
    if is_generic_bucket(li.label) and not li.heading:
        return (None, "red",
                ["a generic 'Others' line with no heading above it — "
                 "pick the line it belongs to"])
    query = li.heading if is_generic_bucket(li.label) else li.label
    m = matcher.match(query, memory_label=lab or li.label, numeric_only=True,
                      section=li.section,
                      expected_period_type=_STATEMENT_PERIOD.get(li.section),
                      expected_balance=_SIDE_BALANCE.get(li.side),
                      prior_year_element=prior)
    level, reasons = m.confidence.level, list(m.confidence.reasons)
    if is_opening_balance(li.label, li.section):
        reasons.append(_OPENING_NOTE)
    if query != li.label:
        if level == "green":
            level = "amber"
        reasons.append(f"generic sub-line — filed under its heading "
                       f"'{li.heading}'")
    if (li.section == "CFS" and level == "green" and m.source != "memory"
            and m.element and db.element(m.element)["period_type"] == "instant"):
        level = "amber"
        reasons.append("cash-flow line proposed as a balance (instant) element")
    if (level == "green" and m.source != "memory"
            and m.provenance.get("model") == OFFLINE_MODEL
            and not any("agrees with last year" in r for r in reasons)):
        # without the AI model a proposal is only the closest search hit —
        # audit #2: 3 of 17 offline greens were wrong
        level = "amber"
        reasons.append("proposed without the AI model (offline) — confirm by eye")
    return m, level, reasons


def _figures_at(nondim: dict, facts, end) -> dict:
    """{exact figure, '000-rounded figure: {elements}} for one period end."""
    from engine.profile import _round_thousands
    from validators.util import to_decimal
    out = {}
    for f in facts:
        c = nondim.get(f.context_id)
        v = to_decimal(f.value) if c and c.period[-1] == end else None
        if v not in (None, 0):
            for key in (int(v), _round_thousands(v)):
                if key:                   # under 500 rounds to 0: every small
                    out.setdefault(key, set()).add(f.element)   # fact would share it
    return out


def accepted_elements(accepted_xml: str, rp) -> tuple:
    """(this year's figures, last year's figures) from an uploaded accepted
    filing — {exact or '000-rounded figure: {elements}}, one instance parsed.

    Both maps are built when the file carries both years (a client often
    uploads the filing MCA accepted for the very year being filed, as Skynet
    and Syeds did); each map is empty when its period is not in the file. An
    instance for some other year yields two empty maps: the only evidence a
    figure gives is for the period it is filed in."""
    _, ctx, _, facts, _ = parse_instance(accepted_xml)
    nondim = {c.id: c for c in ctx if not c.dims}
    if not nondim:
        return {}, {}
    ends = {c.period[-1] for c in nondim.values()}
    if not ends & {rp.cy_end, rp.py_end}:
        return {}, {}
    return (_figures_at(nondim, facts, rp.cy_end),
            _figures_at(nondim, facts, rp.py_end))


def last_year_elements(last_year_xml: str, rp) -> dict:
    """{rounded figure: {elements}} from last year's accepted filing, when it
    IS the previous year's (its current year == our prior year): a line whose
    prior-year figure appears there tells us the element used for it."""
    _, ctx, _, facts, _ = parse_instance(last_year_xml)
    nondim = {c.id: c for c in ctx if not c.dims}
    if not nondim or max(c.period[-1] for c in nondim.values()) != rp.py_end:
        return {}
    return _figures_at(nondim, facts, rp.py_end)


def accepted_figures(accepted_xml: str, rp) -> dict:
    """{(element, context): figure} for the non-dimensional monetary facts an
    accepted filing carries in the two years this filing covers. The context is
    the filing's own (I_CY, D_PY, …), so the same parsed instance serves as
    this year's accepted filing, last year's, or both (each column is taken
    from the period it is filed in — never from the other)."""
    from validators.util import to_decimal
    _, ctx, _, facts, _ = parse_instance(accepted_xml)
    nondim = {c.id: c for c in ctx if not c.dims}
    out = {}
    for f in facts:
        c = nondim.get(f.context_id)
        if c is None or f.unit_id != "INR":
            continue
        p = c.period
        if p[0] == "instant":
            key = "I_CY" if p[1] == rp.cy_end else ("I_PY" if p[1] == rp.py_end else None)
        else:
            key = "D_CY" if p[2] == rp.cy_end else ("D_PY" if p[2] == rp.py_end else None)
        v = to_decimal(f.value) if key else None
        if v is not None:
            out[(f.element, key)] = v
    return out


def accepted_subtotals(filed: dict, db, accepted: dict) -> list:
    """Optional primary-statement subtotals the accepted filing carries that
    this filing's own confirmed parts compute to the same figure (within the
    filing's rounding band) — so a filing is as complete as the one MCA
    accepted without inventing a value.

    Only intermediates can qualify: a total needs at least one present child
    in the calculation linkbase, and the accepted filing must carry the total
    for that context. Adding one can unlock the next (working capital ->
    reconcile profit or loss -> cash from operations), so the pass repeats.
    Required totals are not this path's business (Review derives those).
    Returns [{element, context, value, section, parts}]."""
    from engine.rounding import current_quantum
    from validators.util import to_decimal
    groups = _primary_calc_groups(db)
    section_of = {}
    for section in SECTION_ORDER:
        for el in statement_family(db, section) or ():
            section_of.setdefault(el, section)
    half = current_quantum() / 2
    work, out = dict(filed), []
    for _ in range(24):
        added = 0
        for parent, by_elr in groups.items():
            section = section_of.get(parent)
            if not section:
                continue
            for kids in by_elr.values():
                for ctx in _BASE["instant"] + _BASE["duration"]:
                    slot = (parent, ctx)
                    want = accepted.get(slot)
                    if slot in work or want is None:
                        continue
                    present = [(c, w) for c, w in kids if (c, ctx) in work]
                    if not present:
                        continue
                    total = sum((w * to_decimal(work[(c, ctx)]) for c, w in present),
                                Decimal(0))
                    if abs(want - total) > half * (len(present) + 1):
                        continue
                    work[slot] = want
                    out.append({"element": parent, "context": ctx, "value": want,
                                "section": section,
                                "parts": [(c, to_decimal(work[(c, ctx)]))
                                          for c, _ in present]})
                    added += 1
        if not added:
            break
    return out


def _figure_for(value, section, figure_map):
    """The elements an accepted filing carried this figure under, or None.
    Either sign on the cash flow only: the accounts print an outflow as a
    negative, the filing carries it as a positive “purchase of…” /
    “repayment of…” element. Elsewhere a sign is part of the figure.
    A note prints a deduction in brackets; the filing carries its amount."""
    from engine.profile import _round_thousands
    from decimal import ROUND_HALF_UP
    if not figure_map or value in (None, 0):
        return None
    signs = (1, -1) if section == "CFS" or _is_note(section) else (1,)
    at = lambda k: set().union(*(figure_map.get(s * k, set()) for s in signs)) if k else set()
    # the exact rupee figure first; the '000-rounded one only when that misses
    return (at(int(Decimal(value).quantize(Decimal(1), ROUND_HALF_UP)))
            or at(_round_thousands(value)) or None)


def _prior_for(li, prior_map):
    return _figure_for(li.py_value, li.section, prior_map)


def _descendants(db, element, _seen=None):
    seen = _seen if _seen is not None else set()
    for r in db.calc_children(element):
        if r["child"] not in seen:
            seen.add(r["child"])
            _descendants(db, r["child"], seen)
    return seen


def _rollup_signals(items, elements, db) -> dict:
    """{index: (ok, reason)} — the sibling-rollup check (Guardrail 5). When a
    named line equals the sum of the run of rows directly above it, the
    workbook says it totals them; then every row in that run must be
    proposed as an element that rolls up into the total's element (calc
    linkbase, any depth). The side judged wrong loses green: the rows
    that don't roll in — or the total, when most rows roll into one other
    common total instead. (ok None = informational only.)"""
    out = {}
    for i, li in enumerate(items):
        parent = elements[i]
        if not parent or not li.label.strip() or not li.cy_value:
            continue                          # all-zero blocks "tie" trivially
        run, total, j = [], Decimal(0), i - 1
        while (j >= 0 and items[j].section == li.section and items[j].row is not None
               and items[j].row == items[j + 1].row - 1 and items[j].cy_value is not None):
            total += items[j].cy_value
            run.append(j)
            if len(run) >= 2 and abs(total - li.cy_value) <= 1:
                break
            j -= 1
        else:
            continue
        if (abs(total - li.cy_value) > 1 or any(elements[k] is None for k in run)
                or sum(1 for k in run if items[k].cy_value) < 2
                or parent in {elements[k] for k in run}):
            continue      # unproposed rows; or a roll-forward (opening + change
                          # = closing of the SAME element), which isn't a calc
        kids = _descendants(db, parent)
        stray = [k for k in run if elements[k] not in kids]
        if not stray:
            out[i] = (True, f"ties with the {len(run)} lines above (rollup)")
            continue
        # who is wrong — the total or its rows? If most rows roll into one
        # OTHER common total, the total's own proposal is the odd one out;
        # otherwise the rows that don't roll in are.
        common = (set.intersection(*[_ancestors(db, elements[k]) for k in run])
                  if len(stray) * 2 > len(run) else set())
        if common:
            out[i] = (False, f"the {len(run)} lines above add up to this total and "
                             f"roll into {' / '.join(sorted(common)[:2])}, not {parent}")
            continue
        out[i] = (None, f"the {len(run)} lines above add up to this total; "
                        f"{len(stray)} of them don't roll into {parent}")
        for k in stray:
            out[k] = (False, f"adds into '{li.label.strip()}' ({parent}) but is "
                             f"proposed as {elements[k]}, which doesn't roll into it")
    return out


def _ancestors(db, element) -> set:
    """Every calc-linkbase total an element rolls into, at any depth."""
    seen, todo = set(), [element]
    while todo:
        for (parent,) in db.con.execute(
                "SELECT DISTINCT parent FROM calculation WHERE child=?", (todo.pop(),)):
            if parent not in seen:
                seen.add(parent)
                todo.append(parent)
    return seen


def _map_statements(db, items, mapper) -> tuple:
    """({item index: element}, {section: result}) — the AI's whole-statement
    choices: ONE call per statement over every labelled row. Captions,
    headings and balance-sheet side only (rule 5): a StatementRow has no
    place for a figure, a company name or a CIN. An element is kept only if
    it was in the candidate list we sent (rule 3)."""
    from matcher.statement_map import StatementRow
    if items and _is_note(items[0].section):    # notes: one call per statement's notes
        from app import note_lines
        return note_lines.map_notes(db, items, mapper)
    picks, runs = {}, {}
    for section in SECTION_ORDER:
        rows = [StatementRow(i, li.label.strip(), li.heading, li.side)
                for i, li in enumerate(items)
                if li.section == section and li.label and li.label.strip()]
        if not rows:
            continue
        cands = sorted(e for e in statement_family(db, section) or ()
                       if element_fits_row(db, e, section) is None
                       and not db.element(e).get("abstract"))
        runs[section] = res = mapper(db, section, SECTION_TITLE[section], rows, cands)
        if res.status == "ok":
            picks.update((i, e) for i, e in res.choices.items() if e in cands)
    return picks, runs


def _line_sources(db, li, lab, m, prior, ai, firm, twin=None, same=None) -> dict:
    """What each independent source says this line's element is (JSON-ready,
    ReviewRow.sources): the accepted filing for THIS year, when the uploaded
    instance carries it — the elements that carried this line's own figure
    and can sit on this row; last year's accepted filing — the elements that
    carried this line's prior-year figure and can sit on this row; the AI's
    whole-statement choice; what this company's CS confirmed for the line on
    its other statements (twin: standalone <-> consolidated); other clients'
    confirmations of the caption; and the search proposal."""
    out = {}
    rec = twin.lookup(lab, li.section) if twin is not None else None
    # as firm memory: only a row-by-row confirmation counts (a bulk "confirm
    # all green" is the AI's own pick) and never a row-number caption
    if (rec and rec.get("element")
            and (rec.get("provenance") or {}).get("source") == "manual"
            and not _POSITIONAL.search(rec.get("label") or lab)
            and element_fits_row(
                db, rec["element"], li.section, li.side) is None):
        out["twin"] = {"element": rec["element"], "nature": twin.nature}
    this_year = sorted(e for e in same or ()
                       if element_fits_row(db, e, li.section, li.side) is None)
    if this_year:
        out["same_year"] = this_year
    last = sorted(e for e in prior or ()
                  if element_fits_row(db, e, li.section, li.side) is None)
    if last:
        out["last_year"] = last
    if ai:
        out["ai"] = ai
    # a caption that names no concept ("Others") or repeats in the statement
    # means different things in different accounts: nothing to learn from
    hit = (firm.lookup(li.label, li.section, li.side)
           if firm and not is_generic_bucket(li.label)
           and lab == (li.label or "").strip() else None)
    if hit:
        out["firm"] = {"element": hit[0], "clients": hit[1]}
    if m is not None and m.source != "memory" and m.element:
        out["search"] = m.element
    return out


def _one_line(db, elements) -> bool:
    """True when the elements are one statement line seen at several levels:
    a single element, or one of them is a total the others all sum into
    (calc linkbase, any depth) — a total equal to its only breakdown. Two
    unrelated lines that merely share a figure are not."""
    elements = set(elements)
    return len(elements) == 1 or any(
        elements - {root} <= _descendants(db, root) for root in elements)


def _caption_match(db, element, caption) -> float:
    """How alike a caption and an element's standard label read (0..1)."""
    a, b = set(tokens(caption)), set(tokens(_std_label(db, element)))
    return len(a & b) / len(a | b) if a and b else 0.0


def _choose(db, li, m, src) -> tuple:
    """(element, origin, how) — the first proposal source that yields one:
    the client's own confirmed memory; the accepted filing for THIS year;
    last year's accepted filing; the AI's whole-statement choice; firm
    memory; today's search proposal. When an accepted filing carried the
    figure under several elements, the AI's pick among them, else the firm's,
    else the one reading most like the caption (ties: search rank, then
    name)."""
    if m is not None and m.source == "memory":
        return m.element, "memory", None
    same = src.get("same_year", [])
    last = src.get("last_year", [])
    ai = src.get("ai")
    if ai and element_fits_row(db, ai, li.section, li.side):
        ai = None                   # wrong side of the balance sheet: unfileable
    firm = src.get("firm", {}).get("element")
    twin = src.get("twin", {}).get("element")
    for found, origin in ((same, "same_year"), (last, "last_year")):
        if len(found) == 1:
            return found[0], origin, None
        if not found:
            continue
        if ai in found:
            return ai, origin, "the AI's choice among them"
        if twin in found:
            return twin, origin, (f"what you confirmed for the "
                                  f"{src['twin']['nature']} statements")
        if firm in found:
            return firm, origin, "what other clients filed"
        rank = [c.element for c in m.candidates] if m is not None else []
        caption = li.heading if is_generic_bucket(li.label) and li.heading else li.label
        return (min(found, key=lambda e: (-_caption_match(db, e, caption),
                                          rank.index(e) if e in rank else len(rank), e)),
                origin, "the closest to this caption" if (caption or "").strip()
                else "listed first, with no caption to tell them apart")
    if ai:
        return ai, "ai", None
    if twin:
        return twin, "twin", None
    if firm:
        return firm, "firm", None
    return (m.element if m is not None else None), "search", None


def _grade(db, li, base, src, element, origin, how, rollup, ai_asked) -> tuple:
    """(level, reasons) for a proposed line. Memory and "nothing proposed"
    keep the level they came with. Otherwise green needs two independent
    sources behind the SAME element and nothing against it (thresholds:
    matcher.confidence.GREEN_SOURCES / GREEN_MIN_SOURCES); a proposal that is
    only the search hit keeps every downgrade propose_for_line gave it and
    can no longer be green on its score alone.

    One exception, because it is not an opinion: when the accepted filing for
    THIS year carries this line's own figure under exactly one element that
    can sit on this row, that settles the line — the AI naming another
    element cannot outrank the filing MCA accepted for the same year."""
    level, reasons = base
    if origin == "memory" or not element:
        # a caption-only confirmation from before statement-aware memory is a
        # PROPOSAL (Matcher marks it amber, "confirm again"), never a fact.
        # The accepted filing for THIS year is not an opinion to weigh against
        # it: when its figure names this element exactly, it settles the line
        # (17 HPL 2023-24 lines were stuck amber only because of the old key).
        same = src.get("same_year", [])
        settled = (element in same and len(same) == 1
                   and _one_line(db, same)
                   and abs(li.cy_value or 0) >= PRIOR_MIN_FIGURE
                   and not is_generic_bucket(li.label))
        if origin == "memory" and level != "green" and settled:
            reasons = [r for r in reasons
                       if "before statement-aware" not in r]
            reasons.append(f"the accepted filing for this year used {element} "
                           f"for this figure — that settles the old "
                           f"caption-only confirmation")
            return "green", reasons
        if origin == "memory" and same and level != "green":
            if len(same) == 1 and same[0] != element:
                reasons.append(f"the accepted filing for this year used "
                               f"{same[0]} for this figure, not {element}")
            elif len(same) > 1:
                reasons.append("the accepted filing for this year used "
                               f"{' / '.join(same)} for this figure — a human "
                               f"decides among them")
        return level, reasons
    ok, why = rollup or (None, None)
    last, ai, firm = src.get("last_year", []), src.get("ai"), src.get("firm")
    twin = src.get("twin")
    same = src.get("same_year", [])
    differs = None                      # the AI named another fileable element
    # an accepted filing backs the element only when its figure identifies
    # ONE line (a single element, or one total with the breakdowns that sum
    # into it) and is large enough not to collide at the filing's rounding —
    # otherwise the AI's pick among unrelated elements would count twice
    prior_ok = (element in last and _one_line(db, last)
                and abs(li.py_value or 0) >= PRIOR_MIN_FIGURE)
    same_ok = (element in same and _one_line(db, same)
               and abs(li.cy_value or 0) >= PRIOR_MIN_FIGURE)
    settled = same_ok and len(same) == 1
    backing = {name for name, yes in (
        ("same_year", same_ok), ("last_year", prior_ok), ("ai", ai == element),
        ("firm", bool(firm) and firm["element"] == element
         and firm["clients"] >= FIRM_MIN_CLIENTS),
        ("twin", bool(twin) and twin["element"] == element),
        ("rollup", ok is True)) if yes}
    said = []
    if len(same) == 1:
        said.append(f"the accepted filing for this year used {element} for "
                    f"this figure")
    elif same:
        said.append(f"the accepted filing for this year used "
                    f"{' / '.join(same)} for this figure — {element} is {how}")
    if len(last) == 1:
        said.append(f"last year's filing used {element} for this figure")
    elif last:
        said.append(f"last year's filing used {' / '.join(last)} for this "
                    f"figure — {element} is {how}")
    if ai == element:
        said.append("the AI chose it too" if (last or same)
                    else f"the AI chose {element}")
    elif ai and element_fits_row(db, ai, li.section, li.side):
        said.append(f"the AI chose {ai}, which belongs on the other side of "
                    "this statement")
    elif ai and settled:
        # the accepted filing for this year is not a second opinion to weigh
        # against the model's: its figure identifies this one line exactly
        said.append(f"the AI chose {ai}, but the accepted filing for this "
                    f"year used {element} for the same figure")
    elif ai:                            # only an accepted filing outranks it
        differs = (f"the AI chose {ai} instead — the accepted filing was "
                   f"accepted, so {element} is proposed")
        said.append(differs)
    elif ai_asked:
        said.append("the AI found no element for this line in the "
                    "statement's list")
    if twin:
        said.append(f"confirmed for the {twin['nature']} statements as {twin['element']}")
    if firm:
        n = firm["clients"]
        said.append(f"{n} other client{'s' if n != 1 else ''} filed this "
                    f"caption as {firm['element']}")
    if why:
        said.append(why)
    if origin == "search":
        reasons = reasons + said
        if level == "green":            # the search score alone is not enough
            level = "amber"
            reasons.append("only the search match backs this — confirm by eye")
        return level, reasons
    blockers = [b for b in (
        element_fits_row(db, element, li.section, li.side),
        why if ok is False else None,
        differs,                        # two sources disagree: a human decides
        ("a generic 'Others' sub-line — check the element by eye"
         if is_generic_bucket(li.label) else None)) if b]
    reasons = said + [b for b in blockers if b not in said]
    level = ("green" if settled and not blockers
             else source_confidence(backing, blockers))
    if (level == "green" and li.section == "CFS"
            and db.element(element)["period_type"] == "instant"):
        level = "amber"
        reasons.append("cash-flow line proposed as a balance (instant) element")
    elif level != "green" and not blockers:
        reasons.append("only one source backs this so far — check and confirm")
    if is_opening_balance(li.label, li.section):
        reasons.append(_OPENING_NOTE)
    return level, reasons


def _say(reasons) -> str:
    s = "; ".join(reasons)
    return s[:1].upper() + s[1:] + ("" if s.endswith(".") else ".")


def process_filing(xlsx_path: str, db, memory=None, matcher=None,
                   overrides=None, fy: str = None,
                   last_year_xml: str = None, prior_map: dict = None,
                   same_map: dict = None,
                   statement_mapper=None, note_lines=None,
                   note_report: dict = None, _lines=None) -> List[ReviewRow]:
    """Extract primary statements and propose an element for each valued line
    item. Returns review rows ordered by statement. overrides = the CS's
    sheet/scale picks (see extraction.excel.extract_statements).

    A line's proposal is the first source that yields one (see _choose): the
    client's confirmed memory; the accepted filing for THIS year (fy +
    last_year_xml when that instance carries this year's periods, or same_map
    — {figure: {elements}}, the shape accepted_elements returns); last year's
    accepted filing (prior_map, the same shape); the AI mapping each
    statement in one call (statement_mapper, default
    matcher.statement_map.map_statement when ANTHROPIC_API_KEY is set); what
    the firm's other clients confirmed for the caption; then search. A
    statement the AI could not map falls back to the per-caption matcher.

    After the statements' rows come the lines of every note that breaks one
    statement line into its parts (app/note_lines.py), each note its own
    section, proposed by this same function (_lines = those lines).
    note_lines: the layout read's proven lines per note title
    (app.reading.note_lines), when there is one; else the rule reader.
    note_report: a dict that receives what became of the notes — "untied"
    (proven notes matched to no statement line) and, if reading the notes
    failed, "error"; the statements' rows are then returned as without notes."""
    matcher = matcher or make_matcher(db, memory)
    rows = []
    items = _lines if _lines is not None else statement_items(xlsx_path, db, overrides)
    labels = review_labels(items)
    if fy and last_year_xml and instance_taxonomy(last_year_xml) == "ind-as":
        logging.warning("last-year XML is an Ind-AS filing, not a C&I source: %s",
                        last_year_xml)
        last_year_xml = None
    if prior_map is None or same_map is None:
        if fy and last_year_xml:
            try:
                this_year, last_year = accepted_elements(
                    last_year_xml, reporting_period_from_fy(fy))
                same_map = same_map if same_map is not None else this_year
                prior_map = prior_map if prior_map is not None else last_year
            except Exception as exc:      # unreadable upload: signal just absent
                logging.warning("accepted XML unreadable (%s): %s",
                                type(exc).__name__, last_year_xml)
        prior_map = {} if prior_map is None else prior_map
        same_map = {} if same_map is None else same_map
    if statement_mapper is None and os.environ.get("ANTHROPIC_API_KEY"):
        from matcher import statement_map       # lazy: only with the AI on
        statement_mapper = statement_map.map_statement
    ai, runs = (_map_statements(db, items, statement_mapper)
                if statement_mapper else ({}, {}))
    mapped = {sec for sec, res in runs.items() if res.status == "ok"}
    # a statement the AI mapped needs no per-caption model call (~80 a
    # filing): search alone supplies its dropdown candidates. One whose call
    # FAILED gets search too — the API is down or out of credit, and ~80
    # more calls each waiting on a timeout would hang the request; its rows
    # carry OFFLINE_MODEL, so Review says the AI could not be reached
    asked = {sec for sec, res in runs.items() if res.status in ("ok", "failed")}
    search = make_matcher(db, memory, offline=True) if asked else matcher
    firm = (FirmMemory(memory.clients_root, db, skip_cin=memory.cin)
            if memory is not None else None)
    # this company's other statements (standalone <-> consolidated): what its
    # CS confirmed there is one proposal source here — never this filing's
    # confirmation (each nature keeps its own memory, matcher.memory)
    twin = memory.twin() if isinstance(memory, ClientMemory) else None
    lines = []
    for i, (li, lab) in enumerate(zip(items, labels)):
        prior = _prior_for(li, prior_map)
        same = _figure_for(li.cy_value, li.section, same_map)
        m, level, reasons = (
            propose_for_line(search if li.section in asked else matcher,
                             db, li, lab, prior)
            if li.label and li.label.strip() else (None, "red", []))
        src = _line_sources(db, li, lab, m, prior, ai.get(i), firm, twin, same)
        lines.append((m, (level, reasons), src) + _choose(db, li, m, src))
    # an unnamed total's proposal (from last year's filing) is a suggestion
    # for the CS, not evidence about its neighbours: keep it out of the runs
    signals = _rollup_signals(items, [ln[3] if li.label and li.label.strip() else None
                                      for ln, li in zip(lines, items)], db)
    for i, (li, lab) in enumerate(zip(items, labels)):
        has_label = bool(li.label and li.label.strip())
        m, base, src, element, origin, how = lines[i]
        run = runs.get(li.section) if li.section in mapped else None
        level, reasons = _grade(db, li, base, src, element, origin, how,
                                signals.get(i), run is not None and has_label)
        status = m.classify.status if (m and m.classify) else "no_candidates"
        from_memory = origin == "memory"
        cands = m.candidates[:8] if m else []
        # a memory hit short-circuits retrieval (candidates=[]); still populate
        # the dropdown so the CS can re-pick this year if the accounts changed
        if from_memory and not cands and has_label:
            cands = matcher.retriever.retrieve(li.label, limit=8)
        # only what can be confirmed on this row: a search hit that is not
        # this statement's (a gratuity-plan movement on a cash-flow line)
        # would only be refused when the CS picked it
        cands = [{"element": c.element, "label": c.standard_label} for c in cands
                 if element_fits_row(db, c.element, li.section, li.side) is None]
        # every element a source named is offered, whichever one is proposed
        ai_el = src.get("ai")
        if ai_el and element_fits_row(db, ai_el, li.section, li.side):
            ai_el = None                # can't be confirmed on this row
        named = [element, *src.get("last_year", []), ai_el,
                 src.get("twin", {}).get("element"), src.get("firm", {}).get("element")]
        have = {c["element"] for c in cands}
        cands = [{"element": e, "label": _std_label(db, e)}
                 for e in dict.fromkeys(named) if e and e not in have] + cands
        # provenance: the AI call that covered this row, else the per-caption
        # matcher's (OFFLINE_MODEL when no model decided — never credit the AI)
        # In a statement the AI mapped, the model is credited only for the
        # rows whose proposal IS its pick; the rest name no model.
        in_run = run is not None and has_label and not from_memory
        by_ai = in_run and src.get("ai") == element
        prov = {} if in_run else (m.provenance if m else {})
        rows.append(ReviewRow(
            label=lab,
            section=li.section,
            cy_value=li.cy_value, py_value=li.py_value,
            source=_src(li.cy_source or li.py_source),
            proposed_element=element,
            confidence=level, reasons=reasons,
            candidates=cands,
            note_ref=li.note_ref,
            prompt_hash=run.prompt_hash if by_ai else prov.get("prompt_hash"),
            model=run.model if by_ai else prov.get("model"),
            hint=(_say(reasons) if origin in ("same_year", "last_year", "ai",
                                              "twin", "firm")
                  and level == "amber"
                  else _hint(level, status, reasons, has_label, from_memory)),
            is_unlabelled=not has_label, from_memory=from_memory,
            side=li.side, sources=src))
    # stable sort by statement only: within each statement the rows keep the
    # workbook's own order, so the CS can tick them off against the accounts
    rows.sort(key=lambda r: SECTION_ORDER.get(r.section, 99))
    if _lines is None:
        from app import note_lines as breakdowns
        try:
            rows += breakdowns.review_rows(
                xlsx_path, db, items, labels, [ln[3] for ln in lines], memory, note_lines,
                lambda found: process_filing(xlsx_path, db, memory, matcher,
                                             prior_map=prior_map,
                                             same_map=same_map,
                                             statement_mapper=statement_mapper, _lines=found),
                note_report)
        except Exception as exc:          # the notes are an extra: never lose the statements
            logging.exception("note breakdowns could not be read: %s", xlsx_path)
            if note_report is not None:
                note_report["error"] = type(exc).__name__
    return rows


def load_classification_notes(db):
    """Notes whose dimensional classification the CS confirms, from
    data/profile_fields.json — DB-validated (element + each axis)."""
    from engine.profile import DEFAULT_FIELDS
    with open(DEFAULT_FIELDS, encoding="utf-8") as f:
        notes = json.load(f).get("classification_notes", [])
    for n in notes:
        if db.element(n["element"]) is None:
            raise LookupError(f"classification note element absent: {n['element']}")
        for ax in n["axes"]:
            if db.element(ax["qname"].split(":")[-1]) is None:
                raise LookupError(f"classification axis absent: {ax['qname']}")
            if ax.get("rollup"):         # its hierarchy is the note's own role(s): must resolve
                from engine.profile import domain_parents
                domain_parents(db, ax["qname"].split(":")[-1], n.get("roles"))
    return notes


def load_footnote_notes(db):
    """Sub-ledger-breakup footnote bindings (element + note_title) from
    data/profile_fields.json — each element validated against taxonomy.db
    (fail closed, Guardrail 2). No element name is hardcoded here."""
    from engine.profile import DEFAULT_FIELDS
    with open(DEFAULT_FIELDS, encoding="utf-8") as f:
        notes = json.load(f).get("footnote_notes", [])
    for n in notes:
        if db.element(n["element"]) is None:
            raise LookupError(f"footnote note element absent: {n['element']}")
    return notes


def _indian_commas(n) -> str:
    """Indian digit grouping (last 3, then pairs): 648626000 -> '64,86,26,000'."""
    n = int(n)
    s = str(abs(n))
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        groups.insert(0, head)
        s = ",".join(groups) + "," + tail
    return ("-" + s) if n < 0 else s


def _footnote_html(note_title, end_date, rows, total) -> str:
    """Clean XHTML breakup: title line + bordered Particulars/period table with
    a row per note line ('000-rounded, '-' for zero) and a Total = fact value."""
    out = [f"<div>{_html.escape(note_title)}</div>",
           '<table class="bordered">',
           # MCA's footnote schema allows only <td> inside a <tr>: a <th>
           # header cell is rejected outright (Syeds 2024-25, errors 29-30)
           f"<tr><td>Particulars</td><td>{end_date.strftime('%d %B %Y')}</td></tr>"]
    for label, amt in rows:
        cell = "-" if int(amt) == 0 else _indian_commas(amt)
        out.append(f"<tr><td>{_html.escape(label)}</td><td>{cell}</td></tr>")
    out.append(f"<tr><td>Total</td><td>{_indian_commas(total)}</td></tr></table>")
    return "".join(out)


READER_NAME = {"layout": "the reading of the workbook's layout",
               "standard": "the standard reader"}


def note_lines_with_reader(xlsx_path: str, title: str, layout_lines=None) -> tuple:
    """(lines, reader) for a named note: its value lines ([NoteLine]) and
    who read them — "layout" when app.reading.note_lines() holds a note of
    that title, else "standard" (the rule reader's extract_note_lines,
    exactly as before the layout read existed).

    layout_lines must be app.reading.note_lines(): only notes that passed
    its gate (extraction.layout.proven_note_lines — the title cell says this
    title, the lines end at and add up to the note's own total, the proof
    ran and holds no doubt about the note). Never the raw read_notes()
    output. Titles are compared as normalised captions."""
    from extraction.notes import extract_note_lines
    want = normalize_label(title)
    for found, lines in (layout_lines or {}).items():
        if lines and normalize_label(found) == want:
            return lines, "layout"
    return extract_note_lines(xlsx_path, title), "standard"


def note_lines_for(xlsx_path: str, title: str, layout_lines=None) -> list:
    """The lines of note_lines_with_reader()."""
    return note_lines_with_reader(xlsx_path, title, layout_lines)[0]


def classified_tie_issues(classified_notes, facts, db) -> list:
    """The gate the classified note facts never had: the lines classified
    under a note must add up to the statement figure the note breaks down —
    the same tie that decides a footnote breakup (the footnote_notes binding
    of that note title; the filing's rounding). Where they do not, a warning
    naming the note, who read its lines and both sums ([(code, message)]).
    classified_notes = [(note title, reader, sum of classified lines, lines
    in the note)]. No statement figure filed -> nothing to compare."""
    from engine.profile import _round_thousands
    ties = {normalize_label(b["note_title"]): b["element"] for b in load_footnote_notes(db)}
    out = []
    for title, reader, total, n_lines in classified_notes:
        element = ties.get(normalize_label(title))
        stmt = next((f for f in facts if f.element == element
                     and f.context_id in ("I_CY", "D_CY")), None) if element else None
        if stmt is None:
            continue
        try:
            filed, rounded = Decimal(str(stmt.value)), Decimal(str(_round_thousands(total)))
        except ArithmeticError:
            continue
        if rounded != filed:
            logging.warning("classified note not tied: %s (%s) %s vs %s",
                            title, reader, rounded, filed)
            out.append((
                "CLASSIFIED_NOT_TIED",
                f"The lines classified under “{title}” (the note has {n_lines}, read by "
                f"{READER_NAME[reader]}) add up to {rounded:,}, but the "
                f"statement line the note breaks down, {_std_label(db, element)}, is filed "
                f"as {filed:,}. Classify every line of the note on Classify, "
                f"or check the note against the statement."))
    return out


def _attach_footnote_notes(facts, xlsx_path, rp, db, note_lines=None):
    """Attach each footnote_notes note's sub-ledger breakup as an XHTML footnote
    to the primary fact whose emitted value equals the '000-rounded sum of the
    note lines. The value match IS the tie-out gate — if nothing ties, no
    footnote is attached (a wrong breakup is never emitted). CY always; PY only
    when the note carries a PY column that ties to a PY primary fact.
    note_lines: the layout read's lines per note title (see note_lines_for)."""
    from engine.profile import _round_thousands
    for binding in load_footnote_notes(db):
        element, title = binding["element"], binding["note_title"]
        lines = note_lines_for(xlsx_path, title, note_lines)
        if not lines:
            continue                       # no detail -> no footnote (status quo)
        periods = [("_CY", rp.cy_end, lambda l: l.value)]
        if any(l.py_value is not None for l in lines):
            periods.append(("_PY", rp.py_end, lambda l: l.py_value))
        for suffix, end_date, sel in periods:
            total = _round_thousands(sum(
                (v for v in (sel(l) for l in lines) if v is not None), Decimal(0)))
            target = next((f for f in facts
                           if f.element == element and f.footnote is None
                           and f.context_id.endswith(suffix)
                           and str(f.value) == str(total)), None)
            if target is None:             # tie-out failed / no such primary fact
                logging.warning("footnote skipped (no tie-out): %s%s total=%s",
                                element, suffix, total)
                continue
            rows = [(l.label, _round_thousands(sel(l) or 0)) for l in lines]
            target.footnote = _footnote_html(title, end_date, rows, total)


def classify_lines(xlsx_path: str, db, memory, note_lines=None) -> list:
    """For the classify screen: each note's value lines with, per axis, a
    proposed member (matcher-assisted) + the full constrained option list and
    the current confirmation. note_lines: the layout read's lines per note
    title (see note_lines_for)."""
    from matcher.members import propose_members, axis_member_options
    out = []
    for note in load_classification_notes(db):
        rows = []
        lines, reader = note_lines_with_reader(xlsx_path, note["note_title"], note_lines)
        for line in lines:
            # "is not None": a memory with no statement mapping yet is falsy
            rec = memory.classification_lookup(line.label) if memory is not None else None
            axes = []
            for ax in note["axes"]:
                proposed = propose_members(db, ax["qname"], line.label, limit=1)
                top = proposed[0]["member"] if proposed else None
                selected = (rec["members"].get(ax["qname"]) if rec else None) or top
                axes.append({"qname": ax["qname"], "label": ax["label"],
                             "options": axis_member_options(db, ax["qname"]),
                             "selected": selected})
            rows.append({"label": line.label, "value": str(line.value),
                         "source": f"{line.source.sheet}!{line.source.cell}",
                         "element": note["element"],
                         "confirmed": rec is not None, "axes": axes})
        out.append({"id": note["id"], "title": note["note_title"], "rows": rows,
                    "reader": reader, "read_by": READER_NAME[reader]})
    return out


def confirm_classification(memory, label, element, members, *, confirmed_by,
                           app_con=None, cin=None, fy=None):
    rec = memory.confirm_classification(label, element, members,
                                        confirmed_by=confirmed_by)
    if app_con is not None:
        from app import db as appdb
        appdb.log_audit(app_con, cin, fy, "classify", label=label,
                        element=element, confirmed_by=confirmed_by, nature=memory.nature)
    return rec


# a statement row's figure is a balance (BS) or a flow (P&L); the cash-flow
# statement legitimately mixes both (opening/closing cash are balances)
_STATEMENT_PERIOD = {"BS": "instant", "PL": "duration"}


def element_fits_row(db, element: str, section: str = None, side: str = None):
    """None when `element` can carry a primary-statement row's figure, else a
    plain-English reason. Confirming is a trust boundary: an amount must never
    be filed under a text/date element, the wrong period type, or — on the
    balance sheet — the wrong side (a debit asset bucket such as `Others` on a
    credit liability line)."""
    e = db.element(element) if element else None
    if e is None:
        return "That element isn't in the C&I taxonomy."
    if _is_note(section):               # a note's line: a part of its statement line
        from app import note_lines
        return note_lines.fits(db, element, section)
    if not is_numeric(e["data_type"]):
        return (f"{element} holds text or a date, not an amount — "
                "pick an amount element.")
    want = _STATEMENT_PERIOD.get(section)
    if want and e["period_type"] != want:
        kind = "Balance-sheet" if section == "BS" else "P&L"
        return (f"{element} is a {e['period_type']} element; {kind} figures "
                f"need a {want} one.")
    want_balance = _SIDE_BALANCE.get(side) if section == "BS" else None
    if want_balance and e.get("balance") and e["balance"] != want_balance:
        return (f"{element} is a {e['balance']}-balance element, but this line "
                f"sits on the {side} side of the balance sheet, which takes a "
                f"{want_balance}-balance element.")
    family = statement_family(db, section)
    if family is not None and element not in family:
        title = SECTION_TITLE.get(section, section)
        return (f"{element} isn't a {title} line or a breakdown of one in the "
                f"taxonomy — it belongs to a note or another statement. Pick "
                f"the {title}'s own element.")
    return None


@functools.lru_cache(maxsize=None)
def statement_family(db, section: str):
    """Elements a primary-statement row may carry: everything presented in
    the statement's ELRs (data/validator_rules.json) plus, transitively,
    everything that sums into them in the calculation linkbase. None when
    the section has no statement ELRs configured (no restriction).
    Blocks what's schema-valid but wrong: a note/disclosure element
    (gratuity-plan expense, EPS reconciliation, unclaimed deposits) or a
    balance-sheet balance on a cash-flow movement row."""
    from validators import DEFAULT_RULES
    from validators.util import load_rules
    if _is_note(section):               # a note section's family is its candidate set
        from app import note_lines
        return note_lines.family(db, section)
    rules = load_rules(DEFAULT_RULES, db)
    elrs = rules.get("statement_elrs", {}).get(section)
    if not elrs:
        return None
    marks = ",".join("?" * len(elrs))
    family = {r[0] for r in db.con.execute(
        f"SELECT child FROM presentation WHERE elr IN ({marks})", elrs)}
    if section not in rules.get("statement_no_calc_descendants", ()):
        todo = list(family)
        while todo:
            for r in db.calc_children(todo.pop()):
                if r["child"] not in family:
                    family.add(r["child"])
                    todo.append(r["child"])
    # a few elements (cash components, taxes paid) live only in the notes
    # cash-flow ELR but are filed on the cash flow's face; nothing else from
    # that ELR may reach a statement row (validator_rules.json).
    family.update(rules.get("statement_extra_elements", {}).get(section, ()))
    return frozenset(family)


def bulk_confirm_section(memory, rows: list, section: str, *, confirmed_by,
                         app_con=None, cin=None, fy=None) -> int:
    """Confirm every GREEN proposal in a statement section in one action
    (saves the CS clicking each row). Amber/red rows always need a per-row
    decision — bulk-accepting them filed nonsense in the readiness audit.
    Also skips rows with no element or one that can't carry the row's
    figure (wrong type/period)."""
    n = 0
    for r in rows:
        if r.get("section") != section or r.get("confidence") != "green":
            continue
        element = r.get("confirmed_element") or r.get("proposed_element")
        if not element or element_fits_row(memory.db, element, section,
                                           r.get("side")):
            continue
        confirm_mapping(memory, r["label"], element, confirmed_by=confirmed_by,
                        source="matcher", confidence=r.get("confidence"),
                        app_con=app_con, cin=cin, fy=fy, section=section)
        n += 1
    return n


def confirm_mapping(memory: ClientMemory, label: str, element: str, *,
                    confirmed_by: str, source: str = "manual",
                    confidence: str = None, model: str = None,
                    prompt_hash: str = None, app_con=None, cin=None, fy=None,
                    section: str = None, combine: bool = False):
    """Persist a confirmed mapping (memory) and record it in the audit log."""
    rec = memory.confirm(label, element, source=source, confidence=confidence,
                         model=model, prompt_hash=prompt_hash,
                         confirmed_by=confirmed_by, section=section, combine=combine)
    if app_con is not None:
        from app import db as appdb
        appdb.log_audit(app_con, cin, fy, "confirm", label=label,
                        element=element, source=source, confidence=confidence,
                        model=model, prompt_hash=prompt_hash,
                        confirmed_by=confirmed_by, nature=memory.nature)
    return rec


def generate_from_instance(xml_path: str, db) -> dict:
    """Round-trip path (also used to regenerate from last year's XML): parse a
    complete instance, re-emit through the DB-verified engine, and validate."""
    cin, contexts, units, facts, _footnotes = parse_instance(xml_path)
    builder = InstanceBuilder(db)
    xml = builder.to_bytes(cin, contexts, units, facts)
    report = validate_all(facts, contexts, db)
    return {"cin": cin, "xml": xml, "report": report,
            "fact_count": len(facts), "context_count": len(contexts)}


def rows_to_dicts(rows: List[ReviewRow]) -> list:
    """JSON-serializable review rows (Decimals -> str) for caching/render."""
    out = []
    for r in rows:
        d = asdict(r)
        d["cy_value"] = str(r.cy_value) if r.cy_value is not None else None
        d["py_value"] = str(r.py_value) if r.py_value is not None else None
        out.append(d)
    return out


def _statement_sheets(xlsx_path, overrides=None) -> set:
    """The sheets read as this filing's statements — notes annexed under
    them are read too; other statement copies (older years) never are."""
    return set(extract_statements(xlsx_path, overrides).meta["sections"].values())


def _statement_years(xlsx_path, overrides=None) -> dict:
    """{section: the year its sheet is headed} — what the workbook says it is
    as at, for the wrong-year gate (extraction.excel._statement_year)."""
    return extract_statements(xlsx_path, overrides).meta.get("years") or {}


def _intangible_sub_class_note(db) -> str:
    """What a CS must know when the intangible schedule is filed: the
    sub-class every row goes under is the binding's, not the workbook's."""
    member = _fields_cfg()["intangible_schedule"]["sub_member"]
    label = re.sub(r"\s*\[[^\]]+\]$", "", _std_label(db, member))
    return (f"Intangible assets are filed as “{label}” — the workbook "
            f"does not say; change it if they were purchased (the sub-class is set in the "
            f"note-schedule binding, data/profile_fields.json).")


def note_schedule_summary(xlsx_path: str, db, overrides=None, memory=None) -> List[dict]:
    """Read-only view of the note schedules the generator picks up from the
    Note BS / Note PL sheets, so the CS can see what was captured (and how each
    class maps to a taxonomy member) before generating. Figures are shown in
    rupees exactly as they will file (scale_notes); each section says what
    unit the note was written in and whether it ties to its statement line.
    Robust to a workbook that lacks any given note."""
    from extraction.notes import (extract_share_capital, extract_reserves,
                                   extract_inventories, extract_ppe_schedule,
                                   extract_intangible_schedule)
    from engine.profile import (share_class_member, reserve_component_member,
                                 inventory_class_member, ppe_class_member,
                                 intangible_class_member)

    def _src(s):
        return f"{s.sheet}!{s.cell}" if s and s.cell else (s.sheet if s else "")

    def _num(v):
        """Readable figure for the on-screen check (display only)."""
        if v is None:
            return "—"
        try:
            d = Decimal(str(v))
        except (ArithmeticError, ValueError, TypeError):
            return str(v)
        return f"{d:,.0f}" if d == d.to_integral_value() else f"{d:,.2f}"

    def _try(fn):
        try:
            return fn()
        except Exception:
            return None

    sections = []
    stmts = _statement_sheets(xlsx_path, overrides)
    found = {"share_capital_classes": _try(lambda: extract_share_capital(xlsx_path, stmts)),
             "reserves_components": _try(lambda: extract_reserves(xlsx_path, stmts)) or [],
             "inventory_classes": _try(lambda: extract_inventories(xlsx_path, stmts)),
             "ppe": _try(lambda: extract_ppe_schedule(xlsx_path, stmts)) or [],
             "intangible": _try(lambda: extract_intangible_schedule(xlsx_path, stmts)) or []}
    scales = _try(lambda: scale_notes(found, xlsx_path, db, memory, overrides)) or {}

    def _unit(kind):
        info = scales.get(kind) or {}
        k = info.get("scale", 1)
        unit = {1: "rupees", 1000: "thousands", 100000: "lakhs", 10000000: "crores"}.get(k, f"x {k:,}")
        s = f"Written in {unit}" + (f" (x {k:,})" if k != 1 else "") + f" — {info.get('basis', 'unit not checked')}"
        if info.get("ok") is False:
            s += (f". Differs from the statement: note {info['note']:,.0f} vs line {info['statement']:,.0f}"
                  + ("" if info.get("filed") else " — NOT FILED"))
        elif info.get("ok") is None and memory is not None:
            s += ". Confirm the statement line on Review to check it."
        return {"text": s, "ok": info.get("ok"), "filed": info.get("filed", True)}

    n = found["share_capital_classes"]
    if n:
        m = share_class_member(n.class_label, db)
        sections.append({"title": "Share capital", "member_axis": "share class",
            "unit": _unit("share_capital_classes"),
            "rows": [
                {"label": f"{n.class_label} — issued capital",
                 "value": _num(n.issued_value), "source": _src(n.source), "member": m},
                {"label": f"{n.class_label} — authorised capital",
                 "value": _num(n.authorised_value), "source": _src(n.source), "member": m},
            ]})
    rows = []
    for n in found["reserves_components"]:
        m = reserve_component_member(n.component_label, db)
        rows.append({"label": f"{n.component_label} — closing", "value": _num(n.closing),
                     "source": _src(n.source), "member": m})
        if n.profit is not None:
            rows.append({"label": f"{n.component_label} — profit for the year",
                         "value": _num(n.profit), "source": _src(n.source), "member": m})
    if rows:
        sections.append({"title": "Reserves & surplus", "member_axis": "reserve component",
                         "unit": _unit("reserves_components"), "rows": rows})
    n = found["inventory_classes"]
    if n:
        m = inventory_class_member(n.component_label, db)
        sections.append({"title": "Inventories", "member_axis": "inventory class",
            "unit": _unit("inventory_classes"),
            "rows": [{"label": n.component_label, "value": _num(n.value),
                      "source": _src(n.source), "member": m}]})
    for kind, title, member_of in (
            ("ppe", "Property, plant & equipment (by class)", ppe_class_member),
            ("intangible", "Intangible assets (by class)", intangible_class_member)):
        rows = [{"label": a.label,
                 "value": f"gross {_num(a.gross_closing)} · acc. dep. {_num(a.accumulated_closing)}",
                 "source": _src(a.source), "member": member_of(a.label, db)}
                for a in found[kind] if kind == "ppe" or a.gross_closing or a.accumulated_closing]
        if rows:
            sections.append({"title": title, "member_axis": "asset class",
                             "unit": _unit(kind), "rows": rows})
            if kind == "intangible":         # the sub-class applied, said where it is seen
                sections[-1]["sub_class"] = _intangible_sub_class_note(db)
                sections[-1]["unit"]["text"] += ". " + sections[-1]["sub_class"]
    return sections


def search_elements(db, query: str, limit: int = 8, section: str = None,
                    side: str = None) -> List[dict]:
    """Constrained free-text search over taxonomy.db so the CS can find the
    right element when the proposed dropdown is wrong (a red row would
    otherwise be a dead end). Every result is a real element that can carry
    the row's figure (amount type, statement's period); the confirm route
    re-validates (Guardrail 3 — the human picks from the taxonomy, no name is
    ever free-generated)."""
    if not query or len(query.strip()) < 2:
        return []
    out, seen = [], set()
    for r in db.search(query.strip(), limit=limit * 6):
        name = (r.get("element_name") or "").split(" ", 1)[0]
        if not name or name in seen or element_fits_row(db, name, section, side):
            continue
        seen.add(name)
        out.append({"element": name, "label": r.get("standard_label") or name})
        if len(out) >= limit:
            break
    return out


def reporting_period_from_fy(fy: str, year_end: str = None) -> ReportingPeriod:
    """'2024-25' -> reporting periods. Defaults to the Indian financial year
    (1 April .. 31 March). Pass `year_end` as 'MM-DD' (or an ISO date) for any
    other year end — '12-31' for a calendar year, '06-30' for a June year end.
    For a Jan–Mar year end the period closes in start_year+1; otherwise it
    closes in start_year (so '2024-25' + '12-31' is calendar 2024)."""
    start_year = int(fy.split("-")[0])
    mm, dd = 3, 31
    if year_end:
        md = year_end[5:] if len(year_end) >= 10 else year_end
        try:
            mm, dd = (int(x) for x in md.split("-"))
            date(2000, mm, dd)                    # validate the month/day
        except (ValueError, TypeError):
            raise LookupError(f"financial year end {year_end!r} is not a "
                              "month-day such as '12-31'") from None
    end_year = start_year + 1 if (mm, dd) <= (3, 31) else start_year

    def _on(year):
        try:
            return date(year, mm, dd)
        except ValueError:                        # 29 February in a common year
            return date(year, mm, 28)

    cy_end = _on(end_year)
    cy_start = _on(end_year - 1) + timedelta(days=1)
    py_end = _on(end_year - 1)
    py_start = _on(end_year - 2) + timedelta(days=1)
    ppy_end = _on(end_year - 2)             # the previous year's opening instant
    return ReportingPeriod(cy_start, cy_end, py_start, py_end, ppy_end)


def _period_of(ctx):
    return ctx.period if ctx.period[0] == "instant" else tuple(ctx.period)


def prior_year_findings(facts, contexts, rp, last_year_xml):
    """Cross-check this filing's PRIOR-year figures against last year's
    filing (when uploaded): its current year is our prior year. Differences
    are warnings — comparatives can be restated — but most of them differing
    points at a wrong workbook, scale or sheet. A last-year file for some
    other year is reported, never silently compared."""
    from validators.model import Finding, Severity
    from engine.profile import _round_thousands
    from validators.util import to_decimal
    _, lctx, _, lfacts, _ = parse_instance(last_year_xml)
    nondim = {c.id: c for c in lctx if not c.dims}
    ends = [c.period[-1] for c in nondim.values()]
    if not ends:
        return []
    if max(ends) != rp.py_end:
        return [Finding("LAST_YEAR_PERIOD", Severity.WARNING,
                        f"The uploaded last-year XML covers the year ending "
                        f"{max(ends)}, not {rp.py_end} — prior-year figures were "
                        f"not checked against it. Upload the filing for the "
                        f"year ending {rp.py_end}.")]
    theirs = {}
    for f in lfacts:
        c = nondim.get(f.context_id)
        v = to_decimal(f.value) if c is not None and not f.is_nil else None
        if v is not None:
            theirs[(f.element, _period_of(c))] = v
    ours = {c.id: c for c in contexts if not c.dims}
    out, compared = [], 0
    for f in facts:
        c = ours.get(f.context_id)
        if c is None or f.context_id not in ("I_PY", "D_PY"):
            continue
        mine, prev = to_decimal(f.value), theirs.get((f.element, _period_of(c)))
        if mine is None or prev is None:
            continue
        compared += 1
        if mine != prev and mine != _round_thousands(prev):
            out.append(Finding("PY_DIFFERS", Severity.WARNING,
                               f"{f.element}: prior year {mine:,} here, "
                               f"{prev:,} in last year's filing",
                               element=f.element, context_id=f.context_id))
    if compared >= 5 and len(out) > compared / 2:
        out.insert(0, Finding("PY_MOSTLY_DIFFERS", Severity.WARNING,
                              f"{len(out)} of {compared} prior-year figures differ "
                              f"from last year's filing — check the workbook, "
                              f"the sheet picked and its scale."))
    return out


def fidelity_findings(xml: bytes, facts) -> list:
    """Read the instance just written back in and demand every fact equals
    what the engine meant to write — what is filed is what was checked."""
    import io
    from validators.model import Finding, Severity
    from validators.util import to_decimal
    _, _, _, back, _ = parse_instance(io.BytesIO(xml))
    def key(f):
        v = to_decimal(f.value)
        return (f.element, f.context_id,
                v if v is not None else " ".join(str(f.value or "").split()))
    want = set(map(key, (f for f in facts if not f.is_nil)))   # equal duplicates
    got = set(map(key, (f for f in back if not f.is_nil)))     # are legal XBRL
    if want == got:
        return []
    missing = sorted(want - got, key=repr)[:3]
    return [Finding("XML_FIDELITY", Severity.ERROR,
                    f"The written XML does not read back as built "
                    f"({len(want)} facts meant, {len(got)} read back; e.g. "
                    f"{missing}). Nothing was filed — report this.")]


def _required_numeric(db, open_statements=()) -> list:
    """The validator's mandatory elements that carry figures (totals) — less
    those of a statement that still has unresolved lines: a total is only
    ever derived from the COMPLETE set of confirmed lines of its statement
    (balance-sheet totals are instants, P&L totals durations)."""
    from validators import DEFAULT_RULES
    from validators.util import load_rules
    stmt = {"instant": "BS", "duration": "PL"}
    out = []
    for e in load_rules(DEFAULT_RULES, db).get("mandatory_always", []):
        el = db.element(e)
        if is_numeric(el["data_type"]) and stmt.get(el["period_type"]) not in open_statements:
            out.append(e)
    return out


_BASE = {"instant": ("I_CY", "I_PY"), "duration": ("D_CY", "D_PY")}


def _calc_value_fn(filed: dict, db):
    """(value, subtotals) over a {(element, context): value} map. A missing
    element is computed from the calculation linkbase, recursively; the role
    with the most computable parts wins, so no part is counted twice."""
    from validators.util import to_decimal
    memo = {}

    def value(e, ctx, depth=0):
        if (e, ctx) in filed:
            return to_decimal(filed[(e, ctx)]), None
        if (e, ctx) in memo or depth > 8:
            return memo.get((e, ctx), (None, None))
        by_role = {}
        for r in db.calc_children(e):
            by_role.setdefault(r["elr"], []).append(
                (r["child"], Decimal(str(r["weight"])).normalize()))   # 1.0 -> 1
        best = []
        for kids in by_role.values():
            got = [(c, w, v) for c, w in kids for v in [value(c, ctx, depth + 1)[0]]
                   if v is not None]
            if len(got) > len(best):
                best = got
        memo[(e, ctx)] = ((sum((w * v for _, w, v in best), Decimal(0)),
                           [(c, w * v) for c, w, v in best]) if best else (None, None))
        return memo[(e, ctx)]

    def subtotals(e, ctx):
        """Computed (not filed) sub-totals the derivation of e rests on — they
        are filed with it, or the calc check sees parts that don't add up."""
        found = []
        for c, _ in memo.get((e, ctx), (None, []))[1] or []:
            if (c, ctx) not in filed and memo.get((c, ctx), (None, None))[1]:
                found.append((c, memo[(c, ctx)][0]))
                found += subtotals(c, ctx)
        return found

    return value, subtotals


def derive_totals(filed: dict, db, wanted) -> list:
    """Required totals the confirmed lines don't file, computed from them by
    the taxonomy's calculation rules (recursively — a missing sub-total is
    itself summed from its parts). filed = {(element, context): Decimal}.
    Per total, the calculation role with the most computable parts is used,
    so no part is counted twice. Returns [{element, label, values: {ctx:
    Decimal}, parts: {ctx: [(child, signed Decimal)]}}] for totals that have
    a current-year value."""
    value, subtotals = _calc_value_fn(filed, db)
    out = []
    for e in wanted:
        el = db.element(e)
        ctxs = _BASE[el["period_type"]]
        if any((e, c) in filed for c in ctxs):
            continue
        vals, parts, subs = {}, {}, {}
        for c in ctxs:
            v, p = value(e, c)
            if v is not None and p:
                vals[c], parts[c], subs[c] = v, p, subtotals(e, c)
        if ctxs[0] in vals:
            label = next((l["label"] for l in db.labels(e)
                          if l["role"] == "label" and l["lang"] == "en"), e)
            out.append({"element": e, "label": label, "values": vals, "parts": parts,
                        "subtotals": subs})
    return out


def derived_values_key(values: dict) -> dict:
    """Canonical {context: "123000"} of a derived total — what the CS saw and
    confirmed; a later change needs a new confirmation."""
    return {c: format(Decimal(v).normalize(), "f") for c, v in sorted(values.items())}


# ---- completing a FILED total's calculation tree -----------------------
# A total that is filed must equal the sum of the children it files, or any
# XBRL calculation processor reads the gap as an inconsistency — it does not
# care that the missing child is an intermediate sub-total. Workbooks often
# print a sub-total that the CS maps into its parent (Skynet's "fixed assets"
# row combined into NoncurrentAssets), or print only a leaf (cash and cash
# equivalents) where the statement's total needs the next level up
# (CashAndBankBalances). Both leave a hole. When the hole can be filled from
# the confirmed parts, fill it; the parent's own printed total is the check.
_PRIMARY_ELRS = ("BalanceSheet", "StatementOfProfitAndLoss", "CashFlow")


def _primary_calc_groups(db) -> dict:
    """{parent: {elr: [(child, weight)]}} for the primary statements only —
    note and disclosure linkbases are not rolls the filing must show."""
    out = {}
    for r in db.con.execute("SELECT elr, parent, child, weight FROM calculation"):
        if not any(h in r["elr"] for h in _PRIMARY_ELRS):
            continue
        out.setdefault(r["parent"], {}).setdefault(r["elr"], []).append(
            (r["child"], Decimal(str(r["weight"]))))
    return out


def _calc_gaps(filed: dict, groups: dict, half: Decimal) -> list:
    """[(parent, elr, ctx, present sum, present count, missing children)] for
    every filed primary-statement total whose present children don't add up
    beyond the filing's rounding band."""
    from validators.util import to_decimal
    gaps = []
    for parent, by_elr in groups.items():
        for elr, kids in by_elr.items():
            for ctx in _BASE["instant"] + _BASE["duration"]:
                pv = filed.get((parent, ctx))
                if pv is None:
                    continue
                present = [(c, w) for c, w in kids if (c, ctx) in filed]
                if not present:
                    continue
                total = sum((w * to_decimal(filed[(c, ctx)]) for c, w in present),
                            Decimal(0))
                if abs(to_decimal(pv) - total) <= half * (len(present) + 1):
                    continue
                gaps.append((parent, elr, ctx, total, len(present),
                             [(c, w) for c, w in kids if (c, ctx) not in filed]))
    return gaps


def calc_subtotals_to_fill(filed: dict, db, skip=()) -> list:
    """Missing sub-totals that make a FILED primary-statement total add up.

    Only a child that the confirmed lines can compute, and whose addition
    closes the gap without opening another, is proposed. `skip` keeps the
    required totals the CS must confirm on Review out of the automatic path.
    Returns [{element, values, parts, subtotals, parents}] with values for
    just the contexts where the sub-total is needed.
    """
    from validators.util import to_decimal
    from engine.rounding import current_quantum
    groups = _primary_calc_groups(db)
    value, subtotals = _calc_value_fn(filed, db)
    half = current_quantum() / 2
    work = dict(filed)
    chosen = {}
    for _ in range(24):
        gaps = _calc_gaps(work, groups, half)
        if not gaps:
            break
        before = {(p, e, c) for p, e, c, *_ in gaps}
        pick = None
        for parent, elr, ctx, total, present_n, missing in gaps:
            pv = to_decimal(work[(parent, ctx)])
            for child, weight in missing:
                if child in skip or (child, ctx) in work:
                    continue
                v, parts = value(child, ctx)
                if v is None or not parts:
                    continue
                if abs(pv - (total + weight * v)) > half * (present_n + 1):
                    continue
                trial = dict(work)
                trial[(child, ctx)] = v
                after = {(p, e, c) for p, e, c, *_ in _calc_gaps(trial, groups, half)}
                if after < before:            # fewer gaps, no new ones
                    pick = (child, ctx, v, parts, subtotals(child, ctx), parent)
                    break
            if pick:
                break
        if not pick:
            break
        child, ctx, v, parts, subs, parent = pick
        work[(child, ctx)] = v
        d = chosen.setdefault(child, {"element": child, "values": {}, "parts": {},
                                      "subtotals": {}, "parents": set()})
        d["values"][ctx] = v
        d["parts"][ctx] = parts
        d["subtotals"][ctx] = subs
        d["parents"].add(parent)
    return list(chosen.values())


def confirmed_line_values(xlsx_path: str, db, memory, overrides=None,
                          rounded=True) -> dict:
    """{(element, context): value as filed} for the statement lines confirmed
    so far — what the Review screen derives missing totals from (rounded=False:
    the workbook's full-rupee figure, in the filing's sign). Lines the CS chose
    to combine sum into one value, exactly as generation files them."""
    from engine.profile import _round_thousands
    filed, combined, monetary = {}, set(), {}
    items = statement_items(xlsx_path, db, overrides)
    labels = review_labels(items)
    els = []
    for li, lab in zip(items, labels):
        el = memory.element_for(lab, li.section)
        els.append(el if el and not element_fits_row(db, el, li.section, li.side)
                   else None)
    signs = presentation_signs(items, els, db)          # same convention as filed
    for idx, (li, el) in enumerate(zip(items, els)):
        if not el:
            continue
        e = db.element(el)
        mult = signs.get(idx, (1, None))[0]
        rec = memory.lookup(labels[idx], li.section) or {}
        cy_ctx, py_ctx = _BASE[e["period_type"]]
        for ctx, v in ((cy_ctx, li.cy_value), (py_ctx, li.py_value)):
            if v is None:
                continue
            v = v * mult
            key = (el, ctx)
            monetary[key] = e["data_type"] == "monetaryItemType"
            if key in filed and (rec.get("combine") or key in combined):
                filed[key] += v                   # one fact, the sum (as filed)
                combined.add(key)
            else:
                filed.setdefault(key, v)
                if rec.get("combine"):
                    combined.add(key)
    if rounded:                                   # round the SUM, as generation does
        for key in filed:
            if monetary.get(key):
                filed[key] = _round_thousands(filed[key])
    return filed


def _path_weight(db, child, parent, depth=0):
    """Product of calc weights from child up to parent (+1 / -1), or None
    when child doesn't roll into parent."""
    if child == parent:
        return 1
    if depth > 8:
        return None
    for p, w in db.con.execute("SELECT DISTINCT parent, weight FROM calculation "
                               "WHERE child=?", (child,)):
        up = _path_weight(db, p, parent, depth + 1)
        if up is not None:
            return int(w) * up
    return None


def _cash_outflow(db, element) -> bool:
    """Subtracted in EVERY calc relationship, all of them cash-flow sums: a
    cash outflow, filed as a positive amount (accepted filings: never
    negative). P&L elements the sums subtract (tax expense) can be
    legitimately negative — a net tax credit — so they're not included."""
    rows = db.con.execute("SELECT elr, weight FROM calculation WHERE child=?",
                          (element,)).fetchall()
    return bool(rows) and all(w == -1 and "cashflow" in elr.lower() for elr, w in rows)


def presentation_signs(items, elements, db) -> dict:
    """{row index: (multiplier, why)} — lines whose figure the workbook shows
    with the sign of its EFFECT on a total ("Purchase of fixed assets
    (10,553,000)", "Add/(Less): Deferred tax (4,244,214)") while the filing
    carries the amount in the taxonomy's convention (accepted filings: an
    element the taxonomy only subtracts is always filed positive).
    Decided from the workbook's own arithmetic: for each confirmed total,
    the confirmed lines above it that roll into it (headings may sit
    between) — if their PLAIN sum ties to the total and the taxonomy-
    weighted sum doesn't, the workbook shows effects, so lines the taxonomy
    subtracts on the way to that total are flipped. If the weighted sum
    ties, figures are already in convention. A bracketed cash-flow line in
    a block too short to decide (its neighbour unfiled) follows the rest of
    the cash flow when every decided block there shows effects. Fallback: a
    subtract-only element shown negative is filed as its amount."""
    from decimal import Decimal as D
    out, style, open_runs = {}, {}, {}
    for i, li in enumerate(items):
        P = elements[i]
        if not P or not li.label.strip() or li.cy_value is None:
            continue
        run, ws, decided = [], [], None
        for j in range(i - 1, -1, -1):
            lj = items[j]
            if lj.section != li.section or li.row - lj.row > 15:
                break
            if not any(v for v in (lj.cy_value, lj.py_value)):
                continue                  # a zero/blank row says nothing; skip it
            if not elements[j]:
                break
            w = _path_weight(db, elements[j], P)
            if w is None or elements[j] == P:
                break
            run.append(j); ws.append(w)
            if len(run) < 2 or -1 not in ws:
                continue
            decided = None
            for attr in ("cy_value", "py_value"):
                total = getattr(li, attr)
                vals = [getattr(items[k], attr) or D(0) for k in run]
                if total is None or not any(v for v, w in zip(vals, ws) if w == -1):
                    continue                     # no subtracted figure: says nothing
                plain, signed = sum(vals), sum(w * v for w, v in zip(ws, vals))
                if abs(signed - total) <= 1:
                    decided = "convention"
                elif abs(plain - total) <= 1:
                    decided = decided or "effects"
            if decided == "effects":
                for k, w in zip(run, ws):
                    if w == -1:
                        out[k] = (-1, f"shown with its effect on '{li.label.strip()}'; "
                                      f"the taxonomy subtracts it there, so the "
                                      f"amount is filed")
            if decided:
                style.setdefault(li.section, set()).add(decided)
                break
        if not decided:                   # nearest total first: it sets the weight
            for k, w in zip(run, ws):
                open_runs.setdefault(k, (w, li.label.strip()))
    for k, (w, total) in open_runs.items():
        # cash flows only (a P&L mixes 'Less: expenses' amounts with
        # 'Add/(Less)' effects — Skynet) and only a bracketed outflow
        if (k not in out and w == -1 and items[k].section == "CFS"
                and style.get("CFS") == {"effects"}
                and any(v is not None and v < 0 for v in (items[k].cy_value, items[k].py_value))):
            out[k] = (-1, f"the rest of this statement shows each line's effect on "
                          f"its total; the taxonomy subtracts it in '{total}', so "
                          f"the amount is filed")
    for i, li in enumerate(items):
        if i not in out and elements[i] and _cash_outflow(db, elements[i]) and any(
                v is not None and v < 0 for v in (li.cy_value, li.py_value)):
            out[i] = (-1, "a cash outflow — the taxonomy subtracts it in the cash "
                          "flow, so its amount is filed (accepted filings never "
                          "carry it negative)")
    return out




def _ties_to(db) -> dict:
    """{schedule kind: statement element its total must equal} from the
    DB-validated bindings (ties_to in profile_fields.json)."""
    cfg = _fields_cfg()
    out = {"ppe": cfg["ppe_schedule"].get("ties_to"),
           "intangible": cfg.get("intangible_schedule", {}).get("ties_to")}
    for sch in cfg["explicit_schedules"]:
        out[sch["id"]] = sch.get("ties_to")
    bad = sorted(e for e in out.values() if e and db.element(e) is None)
    if bad:
        raise LookupError(f"profile_fields.json ties_to names elements absent "
                          f"from taxonomy.db: {bad}")
    return out


def scale_notes(found: dict, xlsx_path, db, memory, overrides=None) -> dict:
    """Put every note schedule in rupees, by evidence — never a default.
    found = {kind: note(s)} (share_capital_classes, reserves_components,
    inventory_classes, ppe). A note on a chosen statement sheet starts at
    that statement's CS-confirmed scale; then its total must TIE to the
    statement line it breaks down (ties_to). On a separate sheet the tie
    decides the scale (rupees / '000 / lakhs / crores); no tie at any scale
    -> not filed. Returns {kind: {"scale", "basis", "ok", "filed",
    "note", "statement"}} and scales the notes in place."""
    sheet_scale = {c["sheet"]: int(c.get("scale") or 1)
                   for c in (overrides or {}).values() if c.get("sheet")}
    lines = (confirmed_line_values(xlsx_path, db, memory, overrides, rounded=False)
             if memory is not None else {})
    ties = _ties_to(db)
    out = {}
    for kind, notes in found.items():
        if not notes:
            continue
        first = notes[0] if isinstance(notes, list) else notes
        sheet = first.source.sheet if first.source else None
        on_statement = sheet in sheet_scale
        k0 = sheet_scale.get(sheet, 1)
        cy, py = _note_totals(kind, notes)
        stmt = lines.get((ties[kind], "I_CY")) if ties.get(kind) else None
        info = {"scale": k0, "basis": ("the " + ("statement's confirmed scale"
                                               if on_statement else "sheet's own unit")),
                "ok": None, "filed": True, "note": cy, "statement": stmt}
        if stmt not in (None, 0) and cy not in (None, 0):
            def fit(k):                      # how far note x k is from the line
                return abs(cy * k - stmt) / abs(stmt)
            k = min([k0] + list(_SCALES), key=lambda k: (fit(k) > Decimal("0.25"), fit(k), k != k0))
            if fit(k) <= Decimal("0.25"):    # the scale is settled by the tie
                info["scale"] = k
                tol = max(Decimal(k), abs(stmt) * Decimal("0.001"))
                info["ok"] = abs(cy * k - stmt) <= tol
                info["basis"] = ("ties to the " if info["ok"] else "nearest to the ") + ties[kind] + " line"
            elif on_statement:
                info["ok"] = False           # CS-confirmed unit, figures disagree
            else:
                info["ok"], info["filed"] = False, False
        for n in notes if isinstance(notes, list) else [notes]:
            n.scaled(info["scale"])
        info["note"] = None if cy is None else cy * info["scale"]
        out[kind] = info
    return out


def _profit_from_statement(reserves, xlsx_path, db, memory, overrides=None):
    """A reserves note listing balances only (HPL) shows no movement. When
    exactly one component's change for the year equals the confirmed P&L
    profit (within Rs 1), that change IS the year's profit: file it so —
    evidence from the workbook's own figures, never a default."""
    from extraction.notes import MOVES as _MOVES
    cfg = _fields_cfg()
    profit_el = next((m["element"] for sch in cfg["explicit_schedules"]
                      if sch["source"] == "reserves_components"
                      for m in sch["fields"] if m["field"] == "profit"), None)
    if not reserves or profit_el is None:
        return
    lines = confirmed_line_values(xlsx_path, db, memory, overrides, rounded=False)
    for year, ctx in (("cy", "D_CY"), ("py", "D_PY")):
        profit = lines.get((profit_el, ctx))
        if profit is None:
            continue
        hits = [n for n in reserves
                if not any(k in getattr(n, year) for k in _MOVES)
                and getattr(n, year).get("opening") is not None
                and getattr(n, year).get("closing") is not None
                and abs(getattr(n, year)["closing"] - getattr(n, year)["opening"] - profit) <= 1]
        if len(hits) == 1:
            getattr(hits[0], year)["profit"] = profit


def _std_label(db, element) -> str:
    return next((l["label"] for l in db.labels(element)
                 if l["role"] == "label" and l["lang"] == "en"), element)


def error_decisions(report, derivable, filed, items, labels, confirmed, db) -> tuple:
    """Turn the errors a CS can settle in one click into DECISIONS, each
    absorbing the rollup errors that are only its consequences (Skynet: 5
    red boxes for 2 decisions). Returns (decisions, absorbed findings).
    - derived: a required total the workbook doesn't print, computed from
      the confirmed lines; the rollups above it that differ by exactly that
      amount are its consequences.
    - remap: a printed line mapped to a TOTAL element while its only filed
      part is a 0 line — file the line as the part, the 0 line not filed."""
    from engine.rounding import current_quantum
    tol = current_quantum() * 2
    rollups = [f for f in report.errors if f.code == "CALC_ROLLUP"]
    decisions, absorbed = [], []

    def gap(f):
        try:
            return abs(Decimal(f.detail["parent"]) - Decimal(f.detail["sum"]))
        except (KeyError, ArithmeticError, TypeError):
            return None

    for d in derivable:                   # ---- confirm a derived total
        value = d["values"].get("D_CY", d["values"].get("I_CY"))
        below = _descendants(db, d["element"])
        consequences = [f for f in rollups if f not in absorbed
                        and d["element"] in _descendants(db, f.element) | {f.element}
                        and f.context_id in d["values"]
                        and gap(f) is not None
                        and abs(gap(f) - abs(Decimal(d["values"][f.context_id]))) <= tol]
        for f in report.errors:
            if f.code == "TOTAL_NOT_CONFIRMED" and f.element == d["element"]:
                consequences.append(f)
        absorbed.extend(consequences)
        decisions.append({
            "kind": "derived", "element": d["element"],
            "title": f"{d['label']} isn't printed in the workbook",
            "detail": f"From your confirmed lines it is {value:,}"
                      + (f" (last year {d['values']['D_PY']:,})" if "D_PY" in d["values"] else "")
                      + ". Confirm it and the filing is regenerated.",
            "button": f"Confirm {value:,} as {d['label']}",
            "resolves": len(consequences)})

    seen = set()
    for f in rollups:                     # ---- a line mapped to a total, part = 0
        if f in absorbed or f.element in seen:
            continue
        parts = f.detail.get("parts") or []
        if not parts or any(Decimal(v) != 0 for _, v in parts):
            continue
        zero_els = {c for c, _ in parts}
        rows = [i for i, e in enumerate(confirmed) if e == f.element]
        zero_rows = [i for i, e in enumerate(confirmed) if e in zero_els]
        if len(rows) != 1 or len(zero_els) != 1 or not zero_rows:
            continue
        i, part = rows[0], next(iter(zero_els))
        if element_fits_row(db, part, items[i].section, items[i].side):
            continue
        seen.add(f.element)
        mine = [g for g in rollups if g.element == f.element and g not in absorbed]
        absorbed.extend(mine)
        li = items[i]
        decisions.append({
            "kind": "remap", "label": labels[i], "section": li.section, "element": part,
            "exclude": [labels[j] for j in zero_rows],
            "title": f"'{labels[i]}' is mapped to a total; its only part is a 0 line",
            "detail": f"'{labels[i]}' ({li.cy_value:,.0f}) is filed as "
                      f"{_std_label(db, f.element)}, whose only filed part, "
                      + " / ".join(f"'{labels[j]}'" for j in zero_rows)
                      + f", is 0 — so the total doesn't add up. File the line as "
                      f"{_std_label(db, part)} and mark the 0 line not filed.",
            "button": f"File '{labels[i][:40]}' as {_std_label(db, part)}",
            "resolves": len(mine)})
    return decisions, absorbed


def _has_figure(li) -> bool:
    return any(v not in (None, 0) for v in (li.cy_value, li.py_value))


LEVEL_BY_FY = "level_of_rounding_by_fy"   # profile: {fy: level} — see below


def filing_level_override(memory, fy: str = None) -> dict:
    """{"level_of_rounding": this year's own answer} when the year HAS one,
    else {} — so a screen or a build uses the filing's level where it was
    given, and behaves exactly as before where it was not."""
    own = (load_profile(memory).get(LEVEL_BY_FY) or {}).get(fy) if fy else None
    from engine.rounding import is_valid_level
    return {"level_of_rounding": own} if is_valid_level(own) else {}


def filing_rounding_level(memory, fy: str = None) -> str:
    """THIS FILING's level of rounding, default Thousands.

    Each year's accounts choose their own: Skynet's 2023-24 accounts are in
    lakhs and its 2024-25 accounts in rupees. The level therefore belongs to
    the filing, not to the client — kept in profile[LEVEL_BY_FY][fy], with
    the client-wide `level_of_rounding` as what a year without its own answer
    (and every filing made before this was split) uses. Asked without a year,
    the client-wide answer stands.

    Everything that shows or confirms a derived total must use it: the Review
    screen's figures and the generator's must be the same, or a confirmation
    is stored for values the generator never computes."""
    from engine.rounding import DEFAULT_LEVEL, is_valid_level
    prof_path = os.path.join(memory.dir, "profile.json")
    profile = {}
    if os.path.exists(prof_path):
        try:
            with open(prof_path, encoding="utf-8") as f:
                profile = json.load(f) or {}
        except (OSError, ValueError):
            profile = {}
    for chosen in ((profile.get(LEVEL_BY_FY) or {}).get(fy) if fy else None,
                   profile.get("level_of_rounding")):
        if is_valid_level(chosen):
            return chosen
    return DEFAULT_LEVEL


def generate_from_confirmed(xlsx_path: str, fy: str, cin: str, memory, db,
                            report_docx: dict = None, overrides=None,
                            last_year_xml: str = None, note_lines=None,
                            reference_xml: str = None) -> dict:
    """Forward path — see _generate_from_confirmed. The filing's rounding
    level (profile['level_of_rounding'], default Thousands) is applied to the
    whole build: values, decimals and calc tolerance all follow it.
    note_lines: the layout read's lines per generic note title, when the
    workbook's layout was read (see note_lines_for); None = the rule reader.
    reference_xml: the same-year accepted instance on file, used only to
    detect a scale (10^n) mistake, never as a source."""
    from engine.rounding import rounding_level
    with rounding_level(filing_rounding_level(memory, fy)):
        return _generate_from_confirmed(xlsx_path, fy, cin, memory, db,
                                        report_docx, overrides, last_year_xml,
                                        note_lines, reference_xml)


def _generate_from_confirmed(xlsx_path: str, fy: str, cin: str, memory, db,
                             report_docx: dict = None, overrides=None,
                             last_year_xml: str = None, note_lines=None,
                             reference_xml: str = None) -> dict:
    """Forward path: build an instance from the CONFIRMED (label -> element)
    mappings + extracted values, then validate. Only confirmed primary line
    items become facts (fail closed — Guardrail 7: unmapped items are not
    emitted), so the validator report typically still flags missing mandatory
    company-identity facts until the rest of the filing is captured. Returns
    the emitted XML, the report, and the count of unmapped valued rows."""
    from engine.profile import (company_facts, dimensional_facts,
                                 explicit_schedule_facts, shareholder_facts,
                                 caro_disclosure_facts, trade_receivables_facts,
                                 share_class_member,
                                 reserve_component_member, inventory_class_member)
    from extraction.notes import (extract_share_capital, extract_reserves,
                                  extract_inventories)

    # client profile (company master + directors/auditor); may be absent.
    # financial_year_end ('MM-DD') lets a client whose year doesn't close on
    # 31 March file correctly; the default is the Indian FY.
    profile = load_profile(memory)
    # the level of rounding this filing declares is its own year's, where the
    # year has its own answer (see filing_rounding_level)
    profile = {**profile, **filing_level_override(memory, fy)}
    rp = reporting_period_from_fy(fy, profile.get("financial_year_end"))
    # boolean applicability disclosures a returning client answered last year:
    # carry only what the profile has not answered, and warn so the CS can
    # change any that no longer apply.
    carried_disclosures = []
    if last_year_xml:
        from engine.profile import carry_disclosure_booleans
        try:
            carried_disclosures = carry_disclosure_booleans(
                profile, last_year_xml, db)
        except Exception:
            logging.exception("disclosure carry could not be read")
    # an Ind-AS instance cannot supply C&I elements or figures. Classify it
    # from its namespaces and ignore it as a source, with a visible warning
    # (Yuken's 2025-26 upload is an Ind-AS filing next to a C&I workbook).
    last_year_taxonomy = None
    if last_year_xml and instance_taxonomy(last_year_xml) == "ind-as":
        last_year_taxonomy = "ind-as"
        last_year_xml = None
    contexts = generate_base_contexts(rp, cin)
    units = standard_units()
    facts, unmapped = [], 0
    profile.setdefault("cin", cin)
    profile.setdefault("reporting_start_date", rp.cy_start.isoformat())
    profile.setdefault("reporting_end_date", rp.cy_end.isoformat())
    # the filing's own nature (Start screen), never a profile answer: the
    # standalone and consolidated filings share one company profile
    profile[NATURE_FIELD] = nature_option(db, getattr(memory, "nature", STANDALONE))

    # share-capital schedule sourced from the workbook's note (overrides any
    # placeholder in profile.json) — real figures, with their source cell
    stmts = _statement_sheets(xlsx_path, overrides)
    from extraction.notes import extract_ppe_schedule, extract_intangible_schedule
    scn = extract_share_capital(xlsx_path, stmts)
    reserves = extract_reserves(xlsx_path, stmts)
    inv = extract_inventories(xlsx_path, stmts)
    ppe_rows = extract_ppe_schedule(xlsx_path, stmts)
    ia_rows = extract_intangible_schedule(xlsx_path, stmts)
    # every note in rupees, by evidence: the statement's confirmed scale and
    # the tie to the statement line it breaks down (Skynet's lakhs notes
    # filed as 0 before this)
    found = {"share_capital_classes": scn, "reserves_components": reserves,
             "inventory_classes": inv, "ppe": ppe_rows, "intangible": ia_rows}
    scales = scale_notes(found, xlsx_path, db, memory, overrides)
    stmt_lines = (confirmed_line_values(xlsx_path, db, memory, overrides, rounded=False)
                  if memory is not None else {})

    def tied(kind, year, element=None):
        """Is the note's total for a year the statement's line? True / False,
        or None when the statement has no such line (not there, or not
        confirmed). To the rupee, or a hundredth of the unit the note is
        written in."""
        stmt = stmt_lines.get((element or _ties_to(db).get(kind), "I_CY" if year == "cy" else "I_PY"))
        if stmt is None:
            return None
        total = _note_totals(kind, found[kind])[year == "py"]
        return total is not None and \
            abs(total - stmt) <= max(Decimal(1), Decimal(scales[kind]["scale"]) / 100)

    def proven(kind, element=None):
        # this year's total IS the line, and so is last year's wherever the
        # statement shows last year (a class closed out in the year still
        # ties at closing: only the opening shows a row is missing)
        return tied(kind, "cy", element) is True and tied(kind, "py", element) is not False

    # a note whose totals ARE its statement line is complete: only then are
    # the classes above its rows and the company totals filed (sums of rows)
    complete = {kind: proven(kind) for kind in scales}
    # ...or, when a statement shows fixed assets as one line, the schedule's
    # total is the whole of that line (nothing else is in it)
    whole_of = _fields_cfg()["ppe_schedule"].get("whole_of")
    if whole_of and "ppe" in scales and tied("ppe", "cy") is None:
        complete["ppe"] = proven("ppe", whole_of)
    note_issues = []
    if carried_disclosures:
        note_issues.append(("DISCLOSURES_CARRIED",
                            f"{len(carried_disclosures)} 'whether the company…' "
                            f"disclosures were carried from last year's filing: "
                            + ", ".join(sorted(carried_disclosures)[:8])
                            + (" …" if len(carried_disclosures) > 8 else "")
                            + ". Check them on Disclosures; change any that no "
                              "longer apply."))
    _TITLES = {"share_capital_classes": "Share capital", "reserves_components": "Reserves",
               "inventory_classes": "Inventories", "ppe": "Fixed assets",
               "intangible": "Intangible assets"}
    for kind, info in scales.items():
        if info["ok"] is False:
            note_issues.append(("NOTE_DIFFERS" if info["filed"] else "NOTE_NOT_TIED",
                                f"{_TITLES[kind]} note: its total {info['note']:,.0f} "
                                f"({'x ' + format(info['scale'], ',') + ' ' if info['scale'] != 1 else ''}"
                                f"as written) is not the statement's {info['statement']:,.0f}"
                                + ("" if info["filed"] else " at any scale — not filed")))
    skip = {kind for kind, info in scales.items() if not info["filed"]}
    if scn is not None and "share_capital_classes" not in skip:
        member = share_class_member(scn.class_label, db)
        if member:
            entry = dict(scn.as_schedule_entry(member),
                         rollup=complete.get("share_capital_classes", False))
            # these figures outrank last year's accepted filing when it is
            # carried forward, so last year's column is filed only when it IS
            # the statement's previous-year line
            py_tied = tied("share_capital_classes", "py") is True
            if "py" in entry and not py_tied:
                del entry["py"]
                note_issues.append(("NOTE_NOT_FILED", "Share capital note: its previous-year "
                                    "figures are not filed — the previous-year share capital "
                                    "in the note is not the statement's previous-year line "
                                    "(or that line is not confirmed)."))
            note_issues += [("NOTE_NOT_FILED", f"Share capital note: {p}.")
                            for p in scn.problems(prior_year=py_tied)]
            profile["share_capital_classes"] = [entry]

    # reserves-and-surplus schedule: every component of the note, both years
    rsv_entries = []
    if "reserves_components" in skip:
        reserves = []
    _profit_from_statement(reserves, xlsx_path, db, memory, overrides)
    for n in reserves:
        member = reserve_component_member(n.component_label, db)
        if member:
            rsv_entries.append(n.as_schedule_entry(member))
        else:
            note_issues.append(("NOTE_CLASS_UNMAPPED", f"Reserves note: "
                                f"'{n.component_label}' matches no reserve component "
                                f"in the taxonomy binding, so it isn't filed."))
        for y, year in (("cy", "this year"), ("py", "last year")):
            gap = n.rollforward_gap(y)
            if gap is not None and abs(gap) > 1:
                note_issues.append(("NOTE_ROLLFORWARD", f"Reserves note, "
                                    f"'{n.component_label}' ({year}): the closing balance "
                                    f"is {gap:,.0f} off opening + the year's movements."))
    if rsv_entries:
        whole = complete.get("reserves_components", False) and len(rsv_entries) == len(reserves)
        profile["reserves_components"] = [dict(e, rollup=whole) for e in rsv_entries]

    # inventories schedule from the note (stock-in-trade class)
    if inv is not None and "inventory_classes" not in skip:
        member = inventory_class_member(inv.component_label, db)
        if member:
            profile["inventories_classes"] = [inv.as_schedule_entry(member)]

    # fixed-assets schedule by class: balances, the year's movements, and —
    # when the schedule is complete — the classes above and the company totals.
    # Its intangible section is filed only when it ties to its own line.
    from engine.profile import ppe_class_member, intangible_class_member, asset_schedule_facts
    for kind, rows, member_of, schedule, what in (
            ("ppe", ppe_rows, ppe_class_member, "ppe_schedule", "Fixed-assets schedule"),
            ("intangible", ia_rows if complete.get("intangible") else [],
             intangible_class_member, "intangible_schedule",
             "Fixed-assets schedule, intangible assets")):
        classes, no_member = [], []
        for a in ([] if kind in skip else rows):
            member = member_of(a.label, db)
            if member:
                classes.append({"member": member, "label": a.label, "gross": a.gross_closing,
                                "accumulated": a.accumulated_closing,
                                "gross_opening": a.gross_opening,
                                "additions": a.additions, "disposals": a.disposals,
                                "accumulated_opening": a.accumulated_opening,
                                "depreciation": a.depreciation,
                                "accumulated_disposals": a.accumulated_disposals})
            elif any(getattr(a, f) for f in a.FIGURES):    # any figure: an opening, a disposal
                no_member.append(a.label)
        for label in no_member:
            note_issues.append(("NOTE_CLASS_UNMAPPED", f"{what}: "
                                f"'{label}' matches no asset class in the taxonomy "
                                f"binding, so it isn't filed."
                                + (" The classes above the other rows and the schedule's "
                                   "totals are left out too: without this row they would "
                                   "not add up." if classes and complete.get(kind) else "")))
        if kind == "intangible":             # a class with no figure is not one the company has
            classes = [c for c in classes
                       if any(v for k, v in c.items() if k not in ("member", "label"))]
        if classes:
            gctx, gfacts = asset_schedule_facts(
                classes, db, rp, cin, schedule=schedule,
                rollup=complete.get(kind, False) and not no_member, issues=note_issues)
            contexts.extend(gctx)
            facts.extend(gfacts)
            if kind == "intangible":
                note_issues.append(("NOTE_SUBCLASS_ASSUMED", _intangible_sub_class_note(db)))

    # multi-axis classifications the CS confirmed (borrowings etc.)
    from engine.profile import classified_facts, _round_thousands
    from extraction.notes import extract_note_lines
    classifications, classified_notes = [], []
    for note in load_classification_notes(db):
        lines, reader = note_lines_with_reader(xlsx_path, note["note_title"], note_lines)
        # previous-year column too; the members above each line's own and the
        # note's totals only once every figured line of the note is classified
        # — and they add up to the statement line the note breaks down, this
        # year and (where the statement shows it) last year: the same tie
        # CLASSIFIED_NOT_TIED warns about
        whole = all(memory.classification_lookup(l.label) for l in lines if l.value or l.py_value)
        line_el = next((b["element"] for b in load_footnote_notes(db)
                        if normalize_label(b["note_title"]) == normalize_label(note["note_title"])), None)
        for ctx, total in (("I_CY", sum((l.value or 0 for l in lines), Decimal(0))),
                           ("I_PY", sum((l.py_value or 0 for l in lines), Decimal(0)))):
            stmt = stmt_lines.get((line_el, ctx))
            if (stmt is None and ctx == "I_CY") or (
                    stmt is not None and _round_thousands(total) != _round_thousands(stmt)):
                whole = False
        up = next((ax["qname"] for ax in note["axes"] if ax.get("rollup") and whole), None)
        mine = [{"element": rec["element"], "value": line.value, "members": rec["members"],
                 "py_value": line.py_value, "rollup_axis": up, "rollup_roles": note.get("roles")}
                for line in lines
                for rec in [memory.classification_lookup(line.label)] if rec]
        classifications += mine
        if mine:
            classified_notes.append((note["note_title"], reader,
                                     sum((c["value"] for c in mine), Decimal(0)), len(lines)))
        if reader == "layout":
            # the layout read ends a note at its own total; a line classified
            # earlier from the rule reader's longer list is no longer filed —
            # said, never dropped silently
            kept = {normalize_label(l.label) for l in lines}
            for old in extract_note_lines(xlsx_path, note["note_title"]):
                if normalize_label(old.label) not in kept and \
                        memory.classification_lookup(old.label):
                    note_issues.append((
                        "NOTE_LINE_NOT_IN_NOTE",
                        f"“{old.label}” ({old.source.sheet}!{old.source.cell}) was "
                        f"classified under “{note['note_title']}” earlier, but that "
                        f"note's lines are now read by {READER_NAME[reader]}, which "
                        f"shows it is not a line of the note, so it is no longer "
                        f"filed there. Check it on Classify."))
    if classifications:
        cctx, cfacts = classified_facts(classifications, db, rp, cin, issues=note_issues)
        contexts.extend(cctx)
        facts.extend(cfacts)

    facts.extend(company_facts(profile, db))
    # entity-level disclosure tail (CARO/CSR/related-party booleans, enums,
    # narrative + board-meeting-date disclosures) from profile['disclosures']
    from engine.profile import (disclosure_facts, nilable_monetary_facts,
                                 note_textblock_facts)
    facts.extend(disclosure_facts(profile, db))
    # note explanatory textblocks (accounting policies, EPS, tax, …)
    facts.extend(note_textblock_facts(profile, db))
    # trade-receivables security table: if the CS gave no classification, use
    # the balance-sheet total as 'unsecured considered good' (the note's
    # default) so MCA's mandatory classification table is present. A secured or
    # doubtful balance must be reclassified on Review.
    if not profile.get("trade_receivables"):
        tr_cy = stmt_lines.get(("TradeReceivables", "I_CY"))
        tr_py = stmt_lines.get(("TradeReceivables", "I_PY"))
        if tr_cy is not None or tr_py is not None:
            profile["trade_receivables"] = {"cy": tr_cy, "py": tr_py}
            note_issues.append(("TRADE_RECEIVABLES_SECURITY_ASSUMED",
                                "Trade receivables are filed as unsecured "
                                "considered good because the workbook gives no "
                                "security classification. Reclassify any secured "
                                "or doubtful balance on Review."))
    for gen in (dimensional_facts, explicit_schedule_facts, shareholder_facts,
                caro_disclosure_facts, trade_receivables_facts):
        gctx, gfacts = gen(profile, db, rp)
        contexts.extend(gctx)
        facts.extend(gfacts)

    # narrative disclosures from the auditor/director report DOCX
    if report_docx:
        from engine.profile import textblock_facts
        facts.extend(textblock_facts(report_docx, db, profile=profile))

    from engine.profile import _round_thousands
    items = statement_items(xlsx_path, db, overrides)
    labels = review_labels(items)
    misfits = []
    pending = {}                     # section -> labels of unresolved lines
    confirmed = [memory.element_for(lab, li.section) for li, lab in zip(items, labels)]
    signs = presentation_signs(items, [e if e and not element_fits_row(db, e, li.section, li.side)
                                       else None for e, li in zip(confirmed, items)], db)
    line_counts = {}                 # statement -> [filed, lines to file]
    unfiled = set()                  # statements with a figure that is not filed
    combined = {}                    # (statement, element, ctx) -> first fact + sum
    emitted_keys = set()             # exact duplicate facts (opening == closing)
    for idx, (li, lab) in enumerate(zip(items, labels)):
        element = confirmed[idx]
        fits = bool(element) and not element_fits_row(db, element, li.section, li.side)
        if li.label.strip() and _has_figure(li) and not fits:
            unfiled.add(li.section)  # unconfirmed, misfit — or marked "Not filed"
        if (li.label.strip() and _has_figure(li)
                and not memory.is_excluded(lab, li.section)):
            n = line_counts.setdefault(li.section, [0, 0])
            n[1] += 1
            if fits:
                n[0] += 1
        if element is None:
            if li.label and li.label.strip() and not memory.is_excluded(lab, li.section):
                unmapped += 1                   # unnamed subtotals aren't gaps
                # fail closed: a line carrying a figure must be confirmed or
                # deliberately excluded — never silently left out
                if _has_figure(li) and not memory.is_excluded(lab, li.section):
                    pending.setdefault(li.section, []).append(lab)
            continue
        e = db.element(element)
        if e is None:
            continue
        misfit = element_fits_row(db, element, li.section, li.side)
        if misfit:                  # a stale/older confirmation: never file it
            misfits.append((lab, li.section, element, misfit))
            continue
        instant = e["period_type"] == "instant"
        unit_id, decimals = derive_unit(e["data_type"])
        monetary = e["data_type"] == "monetaryItemType"

        mult = signs.get(idx, (1, None))[0]

        def _v(value):
            # full-rupee figures filed at the FILING's level of rounding
            # (engine/rounding.py), so primaries round consistently with the
            # note schedules -> a uniform filing whose calc rollups still tie
            # at that precision; sign in the taxonomy's convention
            # (presentation_signs)
            value = value * mult
            if monetary:
                return str(_round_thousands(value))
            if str(decimals) == "2":            # per-share / percent: as declared
                return str(Decimal(value).quantize(Decimal("0.01"), ROUND_HALF_UP))
            return str(value)

        rec = memory.lookup(lab, li.section) or {}
        opening = instant and is_opening_balance(li.label, li.section)
        if opening:
            # the opening balance is the PRIOR year-end instant; its
            # prior-year column belongs to the year before this filing's
            # two-year window, so it is not filed (no accepted instance
            # carries a third-year cash balance)
            columns = (("I_PY", li.cy_value),)
        elif instant:
            columns = (("I_CY", li.cy_value), ("I_PY", li.py_value))
        else:
            columns = (("D_CY", li.cy_value), ("D_PY", li.py_value))
        for ctx, raw in columns:
            if raw is None:
                continue
            slot = (li.section, element, ctx)
            twin = (is_generic_bucket(li.label)
                    and any(is_generic_bucket(x)
                            for x in combined.get(slot, {}).get("labels", [])))
            if slot in combined and (rec.get("combine") or combined[slot]["combine"]
                                     or twin):
                # the CS chose "add this line to it", or two generic buckets
                # of one heading: one fact, the sum (never a duplicate tag)
                g = combined[slot]
                g["raw"] += raw * mult
                g["labels"].append(lab)
                g["fact"].value = (str(_round_thousands(g["raw"])) if monetary
                                   else str(g["raw"]))
                continue
            fact = Fact(element=element, context_id=ctx, value=_v(raw),
                        unit_id=unit_id, decimals=decimals)
            # the opening balance and the prior-year closing balance are the
            # same instant by definition (both = last 31 March): file ONE fact
            key = (li.section, element, ctx, str(fact.value))
            if key in emitted_keys:
                continue
            emitted_keys.add(key)
            facts.append(fact)
            combined.setdefault(slot, {"raw": raw * mult, "labels": [lab], "fact": fact,
                                       "combine": bool(rec.get("combine"))})
    # required totals the workbook doesn't print: filed as the sum of their
    # confirmed parts once the CS has confirmed that (Review), else reported
    filed = {(f.element, f.context_id): f.value for f in facts}
    derivable, emitted = [], set(filed)
    for d in derive_totals(filed, db, _required_numeric(db, set(pending))):
        if not memory.derived_confirmed(d["element"], derived_values_key(d["values"])):
            derivable.append(d)
            continue
        for ctx, v in d["values"].items():
            for el, val in [(d["element"], v)] + d["subtotals"].get(ctx, []):
                if (el, ctx) in emitted:
                    continue
                emitted.add((el, ctx))
                unit_id, decimals = derive_unit(db.element(el)["data_type"])
                facts.append(Fact(element=el, context_id=ctx,
                                  value=format(Decimal(val).normalize(), "f"),
                                  unit_id=unit_id, decimals=decimals))

    # complete the calculation tree of FILED totals: a total whose present
    # children don't add up is a calculation inconsistency for any XBRL
    # processor. Fill a missing sub-total only when the confirmed parts can
    # compute it and it closes the gap; a required total still waits for the
    # CS's confirmation (it was reported above instead).
    skip = set(_required_numeric(db, set(pending))) | {d["element"] for d in derivable}
    filed = {(f.element, f.context_id): f.value for f in facts}
    structural = calc_subtotals_to_fill(filed, db, skip)
    for d in structural:
        for ctx, v in d["values"].items():
            for el, val in [(d["element"], v)] + d["subtotals"].get(ctx, []):
                if (el, ctx) in emitted:
                    continue
                emitted.add((el, ctx))
                unit_id, decimals = derive_unit(db.element(el)["data_type"])
                facts.append(Fact(element=el, context_id=ctx,
                                  value=format(Decimal(val).normalize(), "f"),
                                  unit_id=unit_id, decimals=decimals))

    # optional primary-statement subtotals the ACCEPTED filing carries, when
    # our own confirmed parts compute the same figure: the filing is then as
    # complete as the one MCA accepted (Syeds: working-capital and reconcile
    # subtotals, cash from operations) without inventing a value. Every figure
    # is the accepted filing's, and only where our parts agree with it. A
    # required total never takes this path (Review derives it).
    completion = []
    accepted = {}
    if last_year_xml:
        try:
            accepted = accepted_figures(last_year_xml, rp)
            if accepted:
                filed = {(f.element, f.context_id): f.value for f in facts}
                for d in accepted_subtotals(filed, db, accepted):
                    if (d["element"], d["context"]) in emitted:
                        continue
                    if d["element"] in skip:
                        continue
                    emitted.add((d["element"], d["context"]))
                    unit_id, decimals = derive_unit(
                        db.element(d["element"])["data_type"])
                    facts.append(Fact(
                        element=d["element"], context_id=d["context"],
                        value=format(Decimal(d["value"]).normalize(), "f"),
                        unit_id=unit_id, decimals=decimals))
                    completion.append(d)
        except Exception as exc:      # unreadable upload: the filing is unaffected
            logging.warning("accepted subtotals not used (%s): %s",
                            type(exc).__name__, last_year_xml)

    # the parts of each statement line that its note breaks it into, as the
    # CS confirmed them on Review (app/note_lines.py)
    from app import note_lines as breakdowns
    open_note_parents = []            # statement lines whose note waits for the CS
    try:
        breakdown_facts, breakdown_issues = breakdowns.confirmed_facts(
            xlsx_path, db, memory, items, labels, confirmed, signs, facts, note_lines,
            open_parents=open_note_parents)
    except Exception as exc:              # the filing is then exactly as without notes
        logging.exception("note breakdowns could not be filed: %s", xlsx_path)
        breakdown_facts, breakdown_issues = [], [breakdowns.failed(exc)]
    facts.extend(breakdown_facts)

    # nil-able disclosures (investments note, aged receivables): filed only
    # when the statements or the CS make them known — after the primaries
    filed = {(f.element, f.context_id): f.value for f in facts}
    # a misfit line's figure isn't filed, so it can't vouch that the company
    # has none of a nil-able item (audit: HPL's investments line under a
    # refused element made quoted investments file 0 against 3,975,380)
    bs_complete = not any(li.section == "BS" and li.label.strip()
                          and memory.element_for(lab, li.section) is None
                          and not memory.is_excluded(lab, li.section)   # resolved too
                          for li, lab in zip(items, review_labels(items))) \
        and not any(sec == "BS" for _, sec, _, _ in misfits)
    nil_facts, nil_unknown = nilable_monetary_facts(profile, db, filed, bs_complete)
    facts.extend(nil_facts)

    # last year's accepted filing as a skeleton (app/skeleton.py): prior-year
    # figures the workbook doesn't supply, and zeros that are provable or
    # standing. Each is ONE decision; only what the CS accepted is added. A
    # statement counts as complete when every labelled line with a figure is
    # FILED — a line marked "Not filed" that carries a figure is an amount
    # the filing leaves out, so its statement cannot vouch for a zero. A cell
    # left NIL_UNKNOWN above, or a total awaiting the CS's confirmation, is
    # never zero-filled.
    from app import skeleton
    try:
        skel = skeleton.complete(
            facts, contexts, rp=rp, cin=cin, db=db, last_year_xml=last_year_xml,
            answers=(profile.get(skeleton.STORE) or {}).get(_skeleton_key(memory, fy)),
            complete_sections={s for s, (n, _) in line_counts.items() if n} - unfiled,
            never_zero=set(nil_unknown) | {d["element"] for d in derivable})
    except Exception as exc:         # never let it stop a filing; the log has the trace
        logging.exception("skeleton: last year's filing could not be used")
        skel = {"facts": [], "contexts": [], "decisions": [], "findings": [(
            "LAST_YEAR_NOT_USED", f"Last year's filing could not be used "
            f"({type(exc).__name__}) — nothing was carried from it and no zero is "
            f"offered. The rest of the filing is unaffected; report this.")]}
    contexts.extend(skel["contexts"])
    facts.extend(skel["facts"])

    # sub-ledger breakup footnotes (tie-out gated) — attach to the primary fact
    # whose emitted value ties to the '000-rounded note sum
    _attach_footnote_notes(facts, xlsx_path, rp, db, note_lines)
    note_issues += classified_tie_issues(classified_notes, facts, db)

    # MCA's table/calculation rules expect grouping parents and at least one
    # detail under several statement lines. Fill only what the filed facts
    # already prove: a parent as the sum of its present children, a line's
    # total in its residual "other" bucket when the workbook gives no detail.
    facts, mca_added = complete_mca_structure(facts, contexts, db, rp,
                                              open_parents=set(open_note_parents))

    # what MCA V5.1 requires that the statements do not carry: the board's
    # report section by section, last year's accepted answers, the period's own
    # dates, nil for a required amount the workbook has no line for — each
    # reported by its source (engine/mca_required.py)
    from validators import mca_v51
    from engine.mca_required import complete_required, last_year_view
    from extraction.report_sections import sections as read_report_sections
    from extraction.notes import extract_shareholders
    required_notes = {}
    try:
        v51_rules = mca_v51.rules(db)
        found_sections = read_report_sections(list((report_docx or {}).values()))
        last_view = None
        if last_year_xml:
            _, lctx, _, lfacts, _ = parse_instance(last_year_xml)
            last_view = last_year_view(lctx, lfacts, rp)
        holders = [{"name": h.name, "shares": h.shares, "percentage": h.percentage}
                   for h in extract_shareholders(xlsx_path, stmts)]
        facts, contexts, required_notes = complete_required(
            facts, contexts, db, rp, cin=cin, rules=v51_rules, profile=profile,
            report=found_sections, last_year=last_view, shareholders=holders,
            statement_elements={e for e in confirmed if e},
            carried={id(f) for f in skel["facts"]},
            open_parents=set(open_note_parents),
            never_nil=set(nil_unknown),
            derived={(a["element"], a["context"]) for a in mca_added if a.get("residual")},
            answers=profile.get(MCA_ANSWERS) or {})
        _write_mca_pending(xlsx_path, db, required_notes.get("pending") or [])
    except Exception as exc:          # never let it stop a filing
        logging.exception("MCA required-element completion failed")
        required_notes = {"failed": [type(exc).__name__]}

    # XBRL needs one fact per (element, context, unit); a cash balance shown on
    # both the balance sheet and the cash flow is the same fact. Then MCA's
    # calculation check demands every filed parent equal its present children
    # exactly — our per-line rounding can leave a ±1,000 gap.
    from engine.html_sanitize import sanitize_text_block
    for f in facts:
        if f.element and db.element(f.element).get("is_text_block"):
            f.value = sanitize_text_block(f.value)
    facts = dedupe_facts(facts)
    facts, tied = tie_calculations(facts, db)
    # a note's rounded lines must add up to the line they break down, exactly
    # — MCA rejects a difference of even one unit. The statement line is
    # audited, so the rounding goes on the note's largest line.
    facts, note_moved = tie_note_details(
        facts, db, statement_elements={e for e in confirmed if e})

    # a filing whose values are a power of ten off the same-year reference is
    # a scale mistake, not an accounting one: block it while the CS can still
    # change the Sheets scale (V5.1 cannot see this).
    scale_findings = []
    if reference_xml:
        try:
            scale_findings = reference_scale_findings(
                facts, contexts, reference_xml, db, rp)
        except Exception as exc:      # reference is a check only; never fatal
            logging.warning("reference scale check skipped (%s): %s",
                            type(exc).__name__, reference_xml)

    builder = InstanceBuilder(db)
    xml = builder.to_bytes(cin, contexts, units, facts)
    report = validate_all(facts, contexts, db)
    from validators.model import Severity
    for finding in scale_findings:
        made = "; ".join(f"{el} {ours:,.0f} vs reference {ref:,.0f}"
                         for ours, ref, el in finding["examples"])
        report.add("SCALE_AGAINST_REFERENCE", Severity.ERROR,
                   f"{finding['near']} of {finding['total']} current-year figures "
                   f"are about {finding['power']}x the accepted reference XML "
                   f"({made}). The workbook and the Sheets step disagree on the "
                   f"scale: open Sheets, set the statements to the scale the "
                   f"workbook cells are actually in, then process and generate "
                   f"again. Do not file this XML.", element=None)
    if tied:
        report.add("CALC_TIED", Severity.WARNING,
                   f"{tied} calculated total{'s' if tied != 1 else ''} differed "
                   f"from the sum of their filed components by the filing's "
                   f"rounding amount and were set to that sum, as MCA's "
                   f"calculation check requires. Check the affected totals on "
                   f"Preview.", element=None)
    if mca_added:
        general = [a for a in mca_added
                   if not a.get("prior_nil") and not a.get("nil_default")]
        prior = [a for a in mca_added if a.get("prior_nil")]
        nils = [a for a in mca_added
                if a.get("nil_default") and not a.get("prior_nil")]
        if general:
            names = sorted({a["element"] for a in general})
            shown = ", ".join(names[:10]) + (" …" if len(names) > 10 else "")
            report.add("MCA_STRUCTURE_ADDED", Severity.WARNING,
                       f"{len(general)} MCA-required grouping/detail fact"
                       f"{'s' if len(general) != 1 else ''} were completed from "
                       f"the filed lines: {shown}. A grouping is the sum of its "
                       f"filed children; a line with no detail is filed whole under "
                       f"its residual bucket. Check them on Preview.", element=None)
        if nils:
            names = sorted({a["element"] for a in nils})
            shown = ", ".join(names[:10]) + (" …" if len(names) > 10 else "")
            report.add("MCA_NIL_DISCLOSURE", Severity.WARNING,
                       f"{len(nils)} mandatory disclosure"
                       f"{'s' if len(nils) != 1 else ''} the workbook does not "
                       f"print were filed as nil: {shown}. This is the common "
                       f"position for a private company, but check them on "
                       f"Disclosures before signing off.", element=None)
        if prior:
            names = sorted({a["element"] for a in prior})
            report.add("MCA_PRIOR_MOVEMENT_NIL", Severity.WARNING,
                       f"{len(prior)} prior-year asset-movement cell"
                       f"{'s' if len(prior) != 1 else ''} ({', '.join(names)}) "
                       f"have no column in this workbook and were filed as nil "
                       f"so MCA's tangible/intangible table is complete. Check "
                       f"them on Preview; enter last year's movement on the "
                       f"fixed-assets schedule if it was not nil.", element=None)
    if note_moved:
        shown = "; ".join(f"{el} {was} -> {now}" for el, _c, was, now in note_moved[:8])
        report.add("NOTE_ROUNDING_SPREAD", Severity.WARNING,
                   f"{len(note_moved)} note line"
                   f"{'s' if len(note_moved) != 1 else ''} moved by the rounding "
                   f"difference so the note adds up to its statement line exactly, "
                   f"as MCA requires: {shown}"
                   + (" …" if len(note_moved) > 8 else ""))
    said = {
        "report": ("MCA_FROM_BOARD_REPORT", "read from the board's report"),
        "policies": ("MCA_FROM_ACCOUNTING_POLICIES",
                     "cut from the accounting-policy note by Accounting Standard"),
        "not_in_report": ("MCA_NOT_IN_BOARD_REPORT",
                          "filed as 'Not applicable' because the board's report makes no "
                          "such disclosure — correct any that applies on Disclosures"),
        "last_year": ("MCA_FROM_LAST_YEAR",
                      "taken from last year's accepted filing (its current year is this "
                      "filing's prior year; a director's standing details by DIN)"),
        "period": ("MCA_FROM_PERIOD", "the prior year's own dates"),
        "signing": ("MCA_FROM_SIGNING",
                    "the board meeting that approved the accounts, dated the day the "
                    "directors signed them"),
        "nil": ("MCA_NIL_DISCLOSURE",
                "required by MCA, not printed in the workbook, filed as nil"),
        "pairing": ("MCA_PAIRED_NIL", "filed for one year only; the other year is nil"),
        "pairing_calc": ("MCA_PAIRED_FROM_CALC",
                         "filed for one year only; the other year is what the taxonomy's "
                         "calculation makes it from the filed lines"),
        "single_product": ("MCA_SINGLE_PRODUCT",
                           "the only principal product: its turnover is revenue from "
                           "operations"),
        "workbook": ("MCA_FROM_WORKBOOK_NOTE", "read from the workbook's shareholding note"),
        "dropped": ("MCA_CARRIED_DROPPED",
                    "carried from last year with no figure this year, so left out (MCA "
                    "rejects one year without the other)"),
        "conflicts": ("MCA_PROFILE_DIFFERS",
                      "the profile disagrees with last year's accepted filing — check "
                      "which is right on Company details"),
        "unanswered": ("MCA_REQUIRED_UNANSWERED",
                       "required by MCA and not found in the workbook, the reports or "
                       "last year's filing — answer on Disclosures"),
        "failed": ("MCA_COMPLETION_FAILED", "could not be completed — report this"),
        "note_open": ("MCA_WAITS_FOR_NOTE",
                      "required by MCA and held back because the workbook's note for its "
                      "line still has lines to confirm on Review — confirm the note and "
                      "they are filed from it"),
    }
    for source, entries in sorted(required_notes.items()):
        if not entries or source not in said:
            continue
        code, what = said[source]
        shown = "; ".join(dict.fromkeys(entries))
        report.add(code, Severity.WARNING,
                   f"{len(set(entries))} {what}: {shown[:900]}"
                   + (" …" if len(shown) > 900 else ""), element=None)
    # figures that contradict the filing's own words, or look entered at the
    # wrong scale — what MCA's tool cannot see (validators/figures.py)
    try:
        from validators import figures as figure_checks
        report.extend(figure_checks.check(facts, contexts, db, mca_v51.rules(db)))
    except Exception:
        logging.exception("figure cross-check failed")

    # the V5.1 pre-check: one finding per rule, not one per element, so the
    # Generate screen stays readable when a filing is far from complete
    try:
        for code, found in mca_v51.by_rule(mca_v51.check(facts, contexts, db, rp)).items():
            shown = "; ".join(dict.fromkeys(f.message for f in found))
            report.add(code, Severity.WARNING,
                       f"{len(found)} {mca_v51.RULE_TITLES.get(code, 'MCA V5.1 finding')}"
                       f" — {shown[:900]}" + (" …" if len(shown) > 900 else ""),
                       element=found[0].element)
    except Exception:
        logging.exception("MCA V5.1 pre-check failed")
    if last_year_taxonomy == "ind-as":
        report.add("LAST_YEAR_TAXONOMY", Severity.WARNING,
                   "The uploaded last-year XML is an Ind-AS filing, but this "
                   "is a C&I (Indian GAAP) filing. Its figures and elements "
                   "were not used; upload the C&I filing, or start an Ind-AS "
                   "filing for this company.", element=None)
    # the workbook must be for THIS filing's year. An internally consistent
    # 2023-24 workbook tagged into a 2024-25 filing passes every arithmetic
    # check and files the wrong year — the one thing validation cannot see.
    for section, year in sorted(_statement_years(xlsx_path, overrides).items()):
        if year == rp.cy_end.year:
            continue
        report.add("WRONG_YEAR_WORKBOOK", Severity.ERROR,
                   f"The {SECTION_TITLE.get(section, section)} sheet is headed "
                   f"31 March {year}, but this filing is for the year ending "
                   f"{rp.cy_end:%d %B %Y}. That is a different year's workbook: "
                   f"upload the {fy} workbook, or start the {year - 1}-"
                   f"{str(year)[-2:]} filing and tag it there.", element=None)
    for d in structural:
        years = {"I_CY": "current year", "D_CY": "current year",
                 "I_PY": "previous year", "D_PY": "previous year"}
        shown = ", ".join(f"{v:,} ({years.get(ctx, ctx)})"
                          for ctx, v in sorted(d["values"].items()))
        parent = " / ".join(sorted(d["parents"]))
        parts = d["parts"].get("I_CY", d["parts"].get("D_CY", []))
        made = " + ".join(f"{c} {v:,}" for c, v in parts[:8])
        report.add("CALC_SUBTOTAL_ADDED", Severity.WARNING,
                   f"{d['element']} ({shown}) was not a confirmed line, but "
                   f"{parent} is filed and the taxonomy adds {d['element']} "
                   f"into it. Filed it automatically as the sum of its "
                   f"confirmed parts: {made}. Check those parts on Preview.",
                   element=d["element"])
    if completion:
        by_section = {}
        for d in completion:
            by_section.setdefault(d["section"], {}).setdefault(
                d["element"], []).append(d)
        for section, found in sorted(by_section.items(),
                                     key=lambda kv: SECTION_ORDER.get(kv[0], 9)):
            names = sorted(found)
            shown = ", ".join(names[:6]) + (" …" if len(names) > 6 else "")
            contexts = sorted({d["context"] for ds in found.values() for d in ds},
                              key=("I_CY", "I_PY", "D_CY", "D_PY").index)
            report.add("ACCEPTED_SUBTOTAL_FILLED", Severity.WARNING,
                       f"{SECTION_TITLE.get(section, section)}: filed {len(names)} "
                       f"subtotal{'s' if len(names) != 1 else ''} the accepted "
                       f"filing carries and your confirmed lines add up to — "
                       f"{shown} ({', '.join(contexts)}). They aren't printed in "
                       f"the workbook; the figures are the accepted filing's. "
                       f"Check Preview.", element=None)
    report.extend(fidelity_findings(xml, facts))
    for code, msg in note_issues + skel["findings"]:
        report.add(code, Severity.WARNING, msg)
    for code, msg, severity in breakdown_issues:
        report.add(code, severity, msg)
    if last_year_xml:
        try:
            report.extend(prior_year_findings(facts, contexts, rp, last_year_xml))
        except Exception:                       # unreadable upload: say so
            report.add("LAST_YEAR_PERIOD", Severity.WARNING,
                       "The uploaded last-year XML could not be read — prior-"
                       "year figures were not checked against it.")
    # the completeness gate blocks: a figure in the statements that was never
    # read can't be confirmed, so it would be silently absent from the filing
    from extraction.tieout import tieout_report
    for sh in tieout_report(xlsx_path, overrides)["sheets"]:
        if sh["uncached"]:
            report.add("TIEOUT_INCOMPLETE", Severity.ERROR,
                       f"{sh['sheet']}: {len(sh['uncached'])} formula cells have no "
                       f"saved result (e.g. {', '.join(sh['uncached'][:3])}), so they "
                       f"read as empty. Open the workbook in Excel, Save, and "
                       f"upload it again.")
        if sh["missed"]:
            cells = ", ".join(f"{m['cell']} ({m['value']})" for m in sh["missed"][:5])
            report.add("TIEOUT_INCOMPLETE", Severity.ERROR,
                       f"{sh['sheet']}: {len(sh['missed'])} figures in the statement "
                       f"were not read — {cells}.")
    for idx, (mult, why) in sorted(signs.items()):
        li = items[idx]
        if confirmed[idx] and any(v not in (None, 0) for v in (li.cy_value, li.py_value)):
            shown = " / ".join(f"{yr} {v:,.0f}" for yr, v in
                               (("this year", li.cy_value), ("last year", li.py_value)) if v)
            report.add("SIGN_NORMALISED", Severity.WARNING,
                       f"'{labels[idx]}' ({SECTION_TITLE.get(li.section, li.section)}) "
                       f"shown {shown} is filed with the opposite sign under "
                       f"{confirmed[idx]} — {why}.", element=confirmed[idx])
    for (section, el, ctx), g in combined.items():
        if len(g["labels"]) > 1 and ctx in ("I_CY", "D_CY"):
            report.add("LINES_COMBINED", Severity.WARNING,
                       f"{SECTION_TITLE.get(section, section)}: "
                       + " + ".join(f"'{x}'" for x in g["labels"])
                       + f" filed together as {el} (you chose to add them).", element=el)
    cfs_filed = {e for e, li in zip(confirmed, items) if e and li.section == "CFS"}
    for idx, (li, lab) in enumerate(zip(items, labels)):
        el = confirmed[idx]
        if not (el and li.section == "CFS" and idx not in signs
                and any(v is not None and v < 0 for v in (li.cy_value, li.py_value))):
            continue
        if _descendants(db, el) & cfs_filed:
            continue                      # a total of filed parts: its sign follows them
        rels = db.con.execute("SELECT elr, weight FROM calculation WHERE child=?",
                              (el,)).fetchall()
        kids = [r["child"] for r in db.calc_children(el)]
        if not rels and kids and not any(
                w == -1 and "cashflow" in elr.lower() for k in kids
                for elr, w in db.con.execute("SELECT elr, weight FROM calculation "
                                             "WHERE child=?", (k,))):
            continue                      # a two-way total (net change in cash)
        if not rels:                      # in no sum, or a payments total (tax paid)
            report.add("SIGN_UNVERIFIED", Severity.WARNING,
                       f"'{lab}' (Cash Flow Statement) is negative and {el} is in no "
                       f"cash-flow sum, so its sign can't be checked. Prefer the "
                       f"element classified under operating / investing / financing "
                       f"activities, which the taxonomy sums.", element=el)
        elif any(w == -1 and "cashflow" in elr.lower() for elr, w in rels):
            # paid-or-refund elements: negative is legitimate only as a refund
            report.add("SIGN_UNVERIFIED", Severity.WARNING,
                       f"'{lab}' (Cash Flow Statement) is filed negative under {el}, "
                       f"which the cash flow subtracts — that files a net refund / "
                       f"receipt. If the workbook shows a payment in brackets, confirm "
                       f"the other lines of its total on Review so the workbook's "
                       f"own arithmetic can settle the sign.", element=el)
    if derivable:                     # say exactly how, instead of "missing"
        names = {d["element"] for d in derivable}
        report.findings = [f for f in report.findings if not (
            f.code == "MANDATORY_MISSING" and f.element in names)]
        for d in derivable:
            cy = next(iter(d["values"].values()))
            again = (" It changed since you confirmed it."
                     if memory.derived_confirmed(d["element"]) else "")
            report.add("TOTAL_NOT_CONFIRMED", Severity.ERROR,
                       f"{d['label']} isn't printed in the workbook; from your "
                       f"confirmed lines it is {cy:,}.{again} Confirm it under "
                       f"\u201cTotals the workbook doesn't print\u201d on Review.",
                       element=d["element"])
    for section, labs in pending.items():
        shown = ", ".join(f"'{x}'" for x in labs[:6])
        more = f" and {len(labs) - 6} more" if len(labs) > 6 else ""
        report.add("UNCONFIRMED_LINES", Severity.ERROR,
                   f"{SECTION_TITLE.get(section, section)}: {len(labs)} line"
                   f"{'s' if len(labs) != 1 else ''} with figures not confirmed — "
                   f"{shown}{more}.")
    if nil_unknown:
        report.add("NIL_UNKNOWN", Severity.WARNING,
                   "Not filed — not known from the statements: "
                   + ", ".join(nil_unknown) + ". Confirm every balance-sheet "
                   "line (a company with none of these then files 0), or the "
                   "note's breakdown when the total isn't 0.")
    for lab, section, element, why in misfits:   # fail closed, never dropped
        report.add("MAPPING_MISFIT", Severity.ERROR,
                   f"'{lab}' ({SECTION_TITLE.get(section, section)}) is confirmed "
                   f"as {why} Re-pick it on Review.", element=element)
    decisions, absorbed = error_decisions(report, derivable, filed, items, labels, confirmed, db)
    return {"cin": cin, "xml": xml, "report": report,
            "fact_count": len(facts), "unmapped": unmapped, "facts": facts,
            "coverage": filing_coverage(facts, {s: tuple(n) for s, n in line_counts.items()}),
            "decisions": decisions + skel["decisions"], "absorbed": absorbed}


def _skeleton_key(memory, fy: str) -> str:
    """Where profile.json keeps one filing's skeleton answers: the profile is
    the company's, shared by its standalone and consolidated filings."""
    nature = getattr(memory, "nature", STANDALONE)
    return fy if nature == STANDALONE else f"{fy}-{nature}"


def answer_skeleton(memory, fy: str, kind: str, key: str, answer: str, *, confirmed_by,
                    count: int = None):
    """The CS's yes / no to one of app.skeleton's two decisions, kept per
    filing in profile.json and bound to the exact set it was given for (key):
    generation applies a yes only while it computes that same set, so a stale
    or unknown key adds nothing — a yes whose list has since changed is
    warned about and asked again. count = how many facts the list had (what
    that warning quotes)."""
    from app import skeleton
    from matcher.memory import _utc_now_iso
    if not confirmed_by:
        raise ValueError("a decision needs the CS's name (confirmed_by)")
    if kind not in skeleton.KINDS or answer not in ("yes", "no") or not key:
        raise ValueError("not a decision this filing offers")
    profile = load_profile(memory)
    profile.setdefault(skeleton.STORE, {}).setdefault(_skeleton_key(memory, fy), {})[kind] = {
        "key": key, "answer": answer, "count": count, "confirmed_by": confirmed_by,
        "timestamp": _utc_now_iso()}
    _write_profile(memory, profile)


def preview_html(rows) -> str:
    """Minimal human-readable preview of the confirmed mappings, grouped by
    statement. Accepts ReviewRow objects or the cached review.json dicts.
    Every printed value is escaped: a workbook label is untrusted text."""
    def g(row, key, default=None):
        return row.get(key, default) if isinstance(row, dict) else getattr(row, key, default)

    def esc(v):
        return "" if v is None else _html.escape(str(v))

    by_section = {}
    for r in rows:
        by_section.setdefault(g(r, "section"), []).append(r)

    parts = [
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width, initial-scale=1'>"
        "<meta name='color-scheme' content='light'>"
        "<title>Filing preview</title><style>"
        ":root{--ink:#101b2d;--ink-2:#334155;--muted:#5b6b80;--line:#dfe5ee;"
        "--soft:#f5f8fc;--brand:#2357d9}"
        "*{box-sizing:border-box}"
        "body{margin:0;padding:28px 24px 48px;background:#fff;color:var(--ink);"
        "font:14px/1.55 -apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Arial,sans-serif;"
        "-webkit-font-smoothing:antialiased}"
        ".sheet{max-width:900px;margin:0 auto}"
        ".eyebrow{margin:0 0 6px;color:var(--brand);font-size:11.5px;font-weight:800;"
        "letter-spacing:.08em;text-transform:uppercase}"
        "h1{margin:0 0 6px;font-size:26px;line-height:1.2;letter-spacing:-.02em}"
        ".lead{margin:0 0 4px;color:var(--muted);font-size:14px;max-width:70ch}"
        ".meta{margin:0;color:var(--muted);font-size:12.5px}"
        ".rule{height:1px;background:var(--line);border:0;margin:20px 0}"
        "h2{margin:26px 0 2px;font-size:17px;letter-spacing:-.01em;"
        "break-after:avoid-page}"
        "h2 .count{color:var(--muted);font-size:12.5px;font-weight:600;letter-spacing:0}"
        "table{border-collapse:collapse;width:100%;margin:8px 0 4px;font-size:13px}"
        "thead{display:table-header-group}"
        "tr{break-inside:avoid}"
        "th{background:var(--soft);color:var(--muted);font-size:10.5px;font-weight:800;"
        "letter-spacing:.05em;text-transform:uppercase;text-align:left;"
        "border-bottom:1px solid var(--line);padding:7px 9px}"
        "td{border-bottom:1px solid var(--line);padding:7px 9px;text-align:left;"
        "vertical-align:top}"
        "tbody tr:last-child td{border-bottom:0}"
        "td.num,th.num{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}"
        "td.element{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;"
        "font-size:11.5px;overflow-wrap:anywhere}"
        ".empty{color:var(--muted);padding:18px 0}"
        ".foot{margin-top:28px;padding-top:14px;border-top:1px solid var(--line);"
        "color:var(--muted);font-size:11.5px}"
        ".sr-only{position:absolute;width:1px;height:1px;padding:0;margin:-1px;"
        "overflow:hidden;clip:rect(0,0,0,0);white-space:nowrap;border:0}"
        "@page{margin:16mm}"
        "@media print{body{padding:0;font-size:11.5px}"
        "h2{break-after:avoid}.sheet{max-width:none}"
        "th{background:#f2f4f7 !important;-webkit-print-color-adjust:exact;"
        "print-color-adjust:exact}}"
        "</style></head><body><div class='sheet'>"
        "<p class='eyebrow'>AOC-4 XBRL · C&amp;I Taxonomy 2016</p>"
        "<h1>Filing preview</h1>"
        "<p class='lead'>Proposed element for each statement line. Print this page "
        "to save it as a PDF.</p>"
        f"<p class='meta'>{len(rows)} statement line"
        f"{'' if len(rows) == 1 else 's'} across {len(by_section)} statement"
        f"{'' if len(by_section) == 1 else 's'}.</p>"
        "<hr class='rule'>"
    ]

    for section in sorted(by_section, key=lambda s: SECTION_ORDER.get(s, 99)):
        rows_here = by_section[section]
        title = esc((g(rows_here[0], "note") or {}).get("title") and
                    f"Note — {g(rows_here[0], 'note')['title']}"
                    or SECTION_TITLE.get(section, section))
        parts.append(
            f"<h2>{title} <span class='count'>· {len(rows_here)} line"
            f"{'' if len(rows_here) == 1 else 's'}</span></h2>"
            "<table>"
            f"<caption class='sr-only'>{title}: line item, MCA element, "
            "current year and previous year figures</caption>"
            "<thead><tr><th scope='col'>Line item</th><th scope='col'>Element</th>"
            "<th scope='col' class='num'>Current year</th>"
            "<th scope='col' class='num'>Previous year</th></tr></thead><tbody>")
        for r in rows_here:
            parts.append(
                f"<tr><td>{esc(g(r, 'label'))}</td>"
                f"<td class='element'>{esc(g(r, 'proposed_element'))}</td>"
                f"<td class='num'>{esc(g(r, 'cy_value'))}</td>"
                f"<td class='num'>{esc(g(r, 'py_value'))}</td></tr>")
        parts.append("</tbody></table>")

    if not rows:
        parts.append("<p class='empty'>No statement lines were captured for this filing.</p>")
    parts.append(
        "<p class='foot'>Preview only — the filed figures are the confirmed mappings "
        "in the generated XBRL instance, not this page.</p>"
        "</div></body></html>")
    return "".join(parts)


# ---- company details (Step 1) --------------------------------------------
# profile.json is the company's, shared by its standalone and consolidated
# filings — except what each filing's own reports say: its disclosures, CARO
# answers, note texts and "not this year" dismissals. Standalone keeps those
# at the top level (as before natures); another nature keeps its own under
# its name ({"consolidated": {"caro": ...}}). load_profile gives one filing's
# view and _write_profile splits it back, so neither can fill or hide the
# other's.
_PER_FILING = ("disclosures", "caro", "note_textblocks", "carry_forward_settled")


def _read_profile(memory) -> dict:
    path = os.path.join(memory.dir, "profile.json")
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def load_profile(memory) -> dict:
    raw = _read_profile(memory)
    nature = getattr(memory, "nature", STANDALONE)
    view = {k: v for k, v in raw.items() if k not in NATURES}
    if nature != STANDALONE:
        for k in _PER_FILING:
            view.pop(k, None)
        view.update(raw.get(nature) or {})
    return view


def _pattern_hint(pattern: str) -> str:
    """'[A-Z][A-Z][0-9]' -> 'AA9' — a readable shape for a format error."""
    return pattern.replace("[A-Z]", "A").replace("[0-9]", "9")


def _input_spec(db, bindings: list, mandatory: set) -> dict:
    """One input for a profile field bound to one or more elements. The
    strictest binding wins: an enumeration on any element makes it a
    dropdown, any format facet applies — the same value feeds them all."""
    facets, dts = {}, []
    for m in bindings:
        dt = db.element(m["element"])["data_type"]
        dts.append(dt)
        own = db.type_facets(dt)
        if m.get("format_as"):
            own = {**own, **db.type_facets(m["format_as"])}
            if not db.type_facets(m["format_as"]):
                raise LookupError(f"format_as type {m['format_as']!r} has no "
                                  "facets in taxonomy.db")
        for k, v in own.items():
            facets.setdefault(k, v)
    options = facets.get("enumeration", [])
    if options:
        kind = "select"
    elif "booleanItemType" in dts:
        kind = "bool"
    elif "dateItemType" in dts:
        kind = "date"
    elif any(is_numeric(dt) for dt in dts):
        kind = "number"
    else:
        kind = "textarea" if any(m.get("multiline") for m in bindings) else "text"
    first = bindings[0]
    label = next((m["label"] for m in bindings if m.get("label")), None) or next(
        (l["label"] for l in db.labels(first["element"])
         if l["role"] == "label" and l["lang"] == "en"), first["element"])
    fixed = next((m["fixed"] for m in bindings if "fixed" in m), None)
    if fixed is not None and options and fixed not in options:
        raise LookupError(f"fixed value {fixed!r} for {first['element']} is not "
                          f"one of the taxonomy's {options}")
    return {"field": first["field"], "element": first["element"], "label": label,
            "kind": kind, "options": options, "fixed": fixed is not None,
            "fixed_value": fixed, "default": first.get("default"),
            "patterns": facets.get("pattern", []),
            "length": int(facets["length"][0]) if "length" in facets else None,
            "required": any(m["element"] in mandatory for m in bindings),
            "prefill": first.get("prefill")}


def _company_config(db, filing=None):
    """(identity inputs, entity sections). Fields the filing supplies are not
    inputs; those named in `filing` ({field: value}) are SHOWN, fixed at that
    value (the nature of report: the filing's own, set on Start)."""
    from engine.profile import load_profile_fields, DEFAULT_FIELDS
    from validators import DEFAULT_RULES
    from validators.util import load_rules
    mandatory = set(load_rules(DEFAULT_RULES, db).get("mandatory_always", []))
    with open(DEFAULT_FIELDS, encoding="utf-8") as f:
        cfg = json.load(f)
    filing = filing or {}
    identity = [{**_input_spec(db, [m], mandatory), "fixed": True,
                 "fixed_value": filing[m["field"]], "fixed_by": "filing"}
                if m.get("from") == "filing" else _input_spec(db, [m], mandatory)
                for m in load_profile_fields(DEFAULT_FIELDS, db)
                if m.get("from") != "filing" or m["field"] in filing]
    return identity, _entity_sections(db, cfg, "company_entities", mandatory)


def _entity_sections(db, cfg, key, mandatory=frozenset()) -> list:
    """Repeatable row sections (directors, auditor, shareholders…) from the
    config list `key`: fields from the dimensional_groups binding of the
    section's source, or from a named schedule (`fields_from`)."""
    out = []
    for ent in cfg.get(key, []):
        by_field = {}
        if ent.get("fields_from"):
            for m in cfg[ent["fields_from"]]["fields"]:
                by_field.setdefault(m["field"], []).append(m)
        for g in cfg["dimensional_groups"]:
            if g["source"] == ent["source"]:
                for m in g["fields"]:
                    by_field.setdefault(m["field"], []).append(m)
        if not by_field:
            raise LookupError(f"{key} source {ent['source']!r} has no field binding")
        for ms in by_field.values():
            if any(db.element(m["element"]) is None for m in ms):
                raise LookupError(f"profile_fields.json names elements absent "
                                  f"from taxonomy.db: {[m['element'] for m in ms]}")
        out.append({**ent, "fields": [_input_spec(db, ms, mandatory)
                                      for ms in by_field.values()]})
    return out


def _section_rows(ent, profile, posted, prefill=None, carried=None):
    """The rows of one repeatable section: the saved ones (or, with nothing
    saved, the workbook's) and one blank. Last year's filing is never a form
    row: beside an empty input of a row it also lists sits what it said
    (`last_year`), and the rows it lists that are not saved come separately
    as `last_year` — a read-only list the CS adds from, one click a row."""
    from app.carry_forward import same_entity
    read_from = None
    if posted is not None:
        rows = [{f["field"]: posted.get(f"{ent['source']}-{i}-{f['field']}", "")
                 for f in ent["fields"]} for i in range(_posted_rows(posted, ent))]
    else:
        rows = list(profile.get(ent["source"], []))
        if not rows and prefill:              # nothing saved: offer the workbook's
            rows, read_from = prefill["rows"], prefill
    rows = [r for r in rows if any(str(v).strip() for v in r.values() if v is not None)]
    if ent.get("fixed_rows"):            # a table whose rows ARE fixed members
        rows = (rows + [{}] * ent["fixed_rows"])[:ent["fixed_rows"]]
    else:
        rows.append({})
    draft = (carried or {}).get("draft") or {}
    documents = (carried or {}).get("documents")
    offered = _offered_rows(ent, draft, documents)
    alone = ((documents or {}).get("defaults") or {}).get(ent["source"])
    ids, first = _entity_ids(ent)

    def line(row):
        o = next((o for o in offered
                  if same_entity(row, {**o["values"], **o["then"]}, ids, first)), None)
        out = []
        for f in ent["fields"]:
            k, read = f["field"], None
            if o and o["sources"].get(k):         # this year's documents say
                read = {"value": o["values"][k], "source": o["sources"][k]}
            elif alone and k in alone["values"] and not any(
                    row.get(m) and str(row[m]).upper() != str(v).upper()
                    for m, v in alone["match"].items()):
                read = {"value": alone["values"][k], "source": alone["sources"][k]}
            then = {**o["values"], **o["then"]}.get(k) if o else None
            out.append(_hinted(_shown(f, row.get(k)), row.get(k) in (None, ""), then,
                               bool(o) and k in o["values"], read))
        return out

    # the workbook's rows already carry last year's names: don't list them twice
    listed = [] if read_from else [
        {"row": i["row"], "summary": i["value"], "source": i["source"], "flag": i["flag"],
         "fields": {k: _form_value(v) for k, v in i["_value"].items()}}
        for i in (carried or {}).get("items", []) if i["group"] == ent["source"]]
    return {**ent, "read_from": read_from, "rows": [line(r) for r in rows],
            "last_year": listed}


_TITLES = {"mr", "mrs", "ms", "miss", "dr", "shri", "smt", "sri", "m", "s"}


def _name_key(name) -> tuple:
    """First and last word of a person's name, titles dropped — 'Anil K
    Rao' and 'ANIL KUMAR RAO' share ('anil', 'rao')."""
    words = [w for w in normalize_label(str(name or "")).split() if w not in _TITLES]
    return (words[0], words[-1]) if words else ()


def _last_year_holders(last_year_xml) -> list:
    """The >5% shareholders as last year's accepted filing states them —
    {field: value} per holder (name, PAN, country, shares…) at its latest
    date; fields and axis from the shareholder_schedule binding."""
    cfg = _fields_cfg()["shareholder_schedule"]
    by_el = {m["element"]: m["field"] for m in cfg["fields"]}
    _, ctx, _, facts, _ = parse_instance(last_year_xml)
    member = {}
    for c in ctx:
        for d in c.dims:
            if getattr(d, "member", None) and d.axis.split(":")[-1] == cfg["name_axis"]:
                member[c.id] = (d.member, c.period[-1])
    holders = {}
    for f in facts:
        if f.context_id in member and f.element in by_el and f.value not in (None, ""):
            m, end = member[f.context_id]
            h = holders.setdefault(m, {})
            if end >= h.get("_end", {}).get(by_el[f.element], end):
                h[by_el[f.element]] = f.value
                h.setdefault("_end", {})[by_el[f.element]] = end
    return [{k: v for k, v in h.items() if k != "_end"} for h in holders.values()]


def workbook_prefill(xlsx_path, overrides=None, last_year_xml=None) -> dict:
    """Disclosure lists the workbook itself carries — today the shareholders
    holding more than 5% (share-capital note) — offered on the Disclosures
    page until the CS saves the list. A holder found in last year's accepted
    filing (same share count, or same first and last name) takes its name,
    PAN and country from there; this year's shares and % stay the
    workbook's. {source: {"rows", "from", "matched"}}."""
    from extraction.notes import extract_shareholders, extract_share_capital
    from validators.util import to_decimal
    try:
        stmts = _statement_sheets(xlsx_path, overrides)
        holders = extract_shareholders(xlsx_path, stmts)
        capital = extract_share_capital(xlsx_path, stmts)
    except Exception:                          # unreadable: the CS enters them
        return {}
    if not holders:
        return {}
    # share COUNTS on a sheet written in lakhs are in lakhs too (Skynet's
    # "95" = 95,00,000 shares): scale them when that makes count x par agree
    # with the holder's share of the issued capital
    sheet_scale = {c["sheet"]: int(c.get("scale") or 1)
                   for c in (overrides or {}).values() if c.get("sheet")}
    if capital is not None and capital.issued_value and capital.source:
        capital.scaled(sheet_scale.get(capital.source.sheet, 1))
    for h in holders:
        k = sheet_scale.get(h.source.sheet, 1) if h.source else 1
        if k > 1 and h.shares and capital is not None and capital.issued_shares:
            expect = h.percentage * capital.issued_shares
            if abs(h.shares * k - expect) < abs(h.shares - expect):
                h.shares = h.shares * k
    known = []
    if last_year_xml:
        try:
            known = _last_year_holders(last_year_xml)
        except Exception:                      # unreadable upload: skip the match
            known = []
    def unique(key, h):
        """The one last-year holder sharing h's key — only when no other
        holder on either side shares it (two equal holdings never swap)."""
        mine = key(h)
        if mine in (None, ()):
            return None
        theirs = [k for k in known if key(k) == mine]
        return theirs[0] if len(theirs) == 1 and [key(o) for o in holders].count(mine) == 1 \
            else None
    by_name = lambda o: _name_key(o.get("name") if isinstance(o, dict) else o.name)
    by_shares = lambda o: to_decimal(o.get("shares")) if isinstance(o, dict) else o.shares
    rows, matched = [], 0
    for h in holders:
        row = {"name": h.name, "shares": h.shares, "percentage": h.percentage}
        hit = unique(by_name, h) or unique(by_shares, h)
        if hit:
            known.remove(hit)
            matched += 1
            row.update({f: hit[f] for f in ("name", "pan", "country") if hit.get(f)})
        rows.append(row)
    src = holders[0].source
    return {"shareholders": {"rows": rows, "from": f"{src.sheet.strip()}!{src.cell}",
                             "matched": matched}}


def _parse_section(form, ent, errors):
    """The posted rows of one repeatable section, validated — or None when
    the section wasn't on the form (never wipe it)."""
    if not any(k.startswith(ent["source"] + "-") for k in form):
        return None
    kept = []
    for i in range(_posted_rows(form, ent)):
        key = lambda fld: f"{ent['source']}-{i}-{fld}"
        raws = {f["field"]: str(form.get(key(f["field"])) or "").strip()
                for f in ent["fields"]}
        blank = not any(raws.values())
        if form.get(key("_remove")) or (blank and not ent.get("fixed_rows")):
            continue
        row, n = {}, len(kept) + 1
        for f in ent["fields"]:
            if raws[f["field"]]:
                value, err = _clean_company_value(f, raws[f["field"]])
                if err:
                    errors.append(f"{ent['singular'].capitalize()} {n}: {err}")
                row[f["field"]] = value
        first = ent["fields"][0]
        # a fixed table keeps its rows in place (row 2 IS the second member),
        # and a row left blank simply files nothing
        if not raws[first["field"]] and not ent.get("fixed_rows"):
            errors.append(f"{ent['singular'].capitalize()} {n}: {first['label']} is required.")
        kept.append(row)
    while kept and not kept[-1]:         # a fixed table left blank at the end
        kept.pop()
    return kept


def _write_profile(memory, profile):
    """Save one filing's view (load_profile): its own per-filing values go
    to its place, the other filing's are kept as they are on disk."""
    import tempfile
    profile.setdefault("cin", memory.cin)
    nature = getattr(memory, "nature", STANDALONE)
    raw = _read_profile(memory)
    out = {k: v for k, v in profile.items() if k not in NATURES}
    if nature != STANDALONE:
        for k in _PER_FILING:
            out.pop(k, None)
            if k in raw:
                out[k] = raw[k]
        out[nature] = {k: profile[k] for k in _PER_FILING if k in profile}
    for n in NATURES:
        if n not in (STANDALONE, nature) and n in raw:
            out[n] = raw[n]
    profile = out
    os.makedirs(memory.dir, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=memory.dir, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(profile, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
        os.chmod(tmp, 0o600)                 # holds PANs
        os.replace(tmp, os.path.join(memory.dir, "profile.json"))
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


def _shown(spec: dict, value) -> dict:
    if spec["fixed"]:
        v = spec["fixed_value"]
    elif value in (None, ""):
        v = spec.get("default") or ""       # never None: the template would print it
    else:
        v = value
    return {**spec, "value": v}


def _readable(kind, value) -> str:
    """A profile value as the CS would read it: Yes/No, 12 Aug 2024."""
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if kind == "date":
        try:
            return f"{date.fromisoformat(str(value)):%d %b %Y}"
        except ValueError:
            pass
    return str(value)


def _form_value(value) -> str:
    """A profile value as an input holds it."""
    return ("true" if value else "false") if isinstance(value, bool) else str(value)


def _hinted(shown: dict, empty: bool, then, standing: bool, read=None) -> dict:
    """An input with no answer of its own, with what last year's filing said
    quoted BESIDE it — never in it, so a Save cannot file it unseen.
    `last_year` is the line to show ("Last year: 12 Aug 2024");
    `last_year_raw` is what the "Use last year's" button copies in when the
    CS clicks it. A year-specific date or amount is only quoted; a standing
    detail, a wording or a choice can be copied."""
    if read is not None and not shown["fixed"]:
        # this year's documents outrank last year's filing and may be copied
        # in whatever the field: quoted with where it was read and the line
        from app.report_reading import cite
        return {**shown, "last_year_raw": _form_value(read["value"]),
                "last_year": f"{cite(read['source'])}: {_readable(shown['kind'], read['value'])}"
                             f" — “{read['source']['line'][:90]}”"}
    if then is None or not empty or shown["fixed"]:
        return shown
    out = {**shown, "last_year": f"Last year: {_readable(shown['kind'], then)}"}
    if standing or shown["kind"] not in ("date", "number"):
        out["last_year_raw"] = _form_value(then)
    return out


def company_fields(db, profile: dict, client_name: str = "", posted=None,
                   carried=None, filing=None):
    """(identity inputs, entity sections) for the company-details screen,
    entirely from data: the profile_fields.json bindings + the taxonomy —
    label, input kind from the element's data type, dropdown options and
    format from its type facets, required when validator_rules makes it
    mandatory. Filing-derived fields (CIN, period dates) are not inputs;
    engine-fixed ones (currency, rounding) are read-only. Each entity
    section (directors, auditor…) lists the saved rows plus one blank.
    `carried` (last_year_offer) quotes last year's filing beside each
    input the profile has no answer for — it fills nothing in. `filing`:
    filing-supplied values shown read-only (see _company_config)."""
    identity, entities = _company_config(db, filing)
    src = posted if posted is not None else profile
    draft = (carried or {}).get("draft") or {}
    then = draft.get("last_year_values", {})
    ident = []
    for spec in identity:
        field, v = spec["field"], src.get(spec["field"])
        empty = v in (None, "")
        if posted is None and empty and spec["prefill"] == "client_name":
            v = client_name
        ident.append(_hinted(_shown(spec, v), empty, draft.get(field, then.get(field)),
                             field in draft))
    return ident, [_section_rows(ent, profile, posted, carried=carried) for ent in entities]


def _posted_rows(form, ent) -> int:
    prefix = ent["source"] + "-"
    idx = [int(k[len(prefix):].split("-", 1)[0]) for k in form
           if k.startswith(prefix) and k[len(prefix):].split("-", 1)[0].isdigit()]
    return max(idx) + 1 if idx else 0


def _clean_company_value(f: dict, raw: str):
    """(value, error) for one posted company field, checked against its
    element's data type and taxonomy facets."""
    import re
    if f["kind"] == "select":
        return (raw, None) if raw in f["options"] else \
            (None, f"{f['label']}: choose one of the listed options.")
    if f["kind"] == "bool":
        return ({"true": True, "false": False}[raw], None) \
            if raw in ("true", "false") else (None, f"{f['label']}: choose Yes or No.")
    if f["kind"] == "date":
        try:
            return date.fromisoformat(raw).isoformat(), None
        except ValueError:
            return None, f"{f['label']} must be a date (YYYY-MM-DD)."
    if f["kind"] == "number":
        try:
            n = Decimal(raw.replace(",", ""))
        except ArithmeticError:
            return None, f"{f['label']} must be a number."
        if not n.is_finite():
            return None, f"{f['label']} must be a number."
        return (int(n) if n == n.to_integral_value() else str(n)), None
    if f["patterns"] or f["length"]:
        raw = raw.upper()
        if (f["length"] and len(raw) != f["length"]) or \
                (f["patterns"] and not any(re.fullmatch(p, raw) for p in f["patterns"])):
            shape = " or ".join(_pattern_hint(p) for p in f["patterns"]) or \
                f"{f['length']} characters"
            return None, f"{f['label']} must look like {shape}."
    return raw, None


def save_company(memory, form, db, client_name: str = "", fy: str = None) -> list:
    """Validate the posted company details; when all pass, merge them into
    profile.json (sections this screen doesn't own — disclosures, related
    parties… — untouched) and return []. Otherwise return plain-English
    errors and save nothing.

    The level of rounding is recorded against THIS filing's year as well as
    on the client: each year's accounts choose their own, and one year's
    answer must not change what another year files (Skynet's 2023-24 accounts
    are in lakhs, its 2024-25 accounts in rupees)."""
    profile = load_profile(memory)
    identity, entities = _company_config(db)
    errors, updates = [], {}
    for f in identity:
        if f["fixed"]:
            updates[f["field"]] = f["fixed_value"]
            continue
        raw = str(form.get(f["field"]) or "").strip()
        if not raw:
            if f["required"]:
                errors.append(f"{f['label']} is required.")
            updates[f["field"]] = f.get("default")
            continue
        value, err = _clean_company_value(f, raw)
        if err:
            errors.append(err)
        updates[f["field"]] = value
    for ent in entities:
        rows = _parse_section(form, ent, errors)
        if rows is not None:
            updates[ent["source"]] = rows
    if errors:
        return errors
    for k, v in updates.items():
        if v is None:
            profile.pop(k, None)
        else:
            profile[k] = v
    if fy and updates.get("level_of_rounding"):
        profile.setdefault(LEVEL_BY_FY, {})[fy] = updates["level_of_rounding"]
    _write_profile(memory, profile)
    return []


# ---- carry-forward from last year's filing ---------------------------------
# profile.json key: {period end of the filing read | key of the reading of this year's
# reports: [keys the CS said "not this year" to]} — see dismiss_carried
_SETTLED = "carry_forward_settled"
_CARRY_GROUP = {"disclosures": "disclosures", "note_textblocks": "notes"}
_LAST_YEAR = "last year's filing"             # an item's source when no document says it
OFFER_CHANGED = "The details on this page changed — reload it"


def _digest(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str).encode()).hexdigest()[:16]


def offer_version(items) -> str:
    """One token for the pending items a page (or one tick) shows. What a key
    saves can change after the page was drawn — the reports finish reading,
    a file is replaced — so every accept and dismiss posts the token back and
    is refused (OFFER_CHANGED) unless the same items still give the same one.
    An item's own `version` (_carried_items) covers the reading, last year's
    file and the value a tick saves; a list from anywhere else is hashed as
    it is."""
    return _digest([i.get("version") or i for i in items])


def _row_identity(ent) -> tuple:
    """(identifier fields, first field) of a repeatable section — what
    same_entity tells two rows apart by: the fields the taxonomy gives a
    fixed format (DIN, PAN), else the first (the name)."""
    return ([f["field"] for f in ent["fields"] if f["patterns"] or f["length"]],
            ent["fields"][0]["field"])


def _entity_ids(ent) -> tuple:
    """_row_identity, plus the identifiers the reports are read for that the
    taxonomy gives no format (firm registration and membership numbers)."""
    from app.report_reading import id_fields
    ids, first = _row_identity(ent)
    return ids + [f for f in id_fields(ent["source"]) if f not in ids], first


def _fuller(filed, printed) -> bool:
    """Is the name as filed last year at least as full as the one printed
    this year ('ASHA LAKSHMI RAO' against 'Asha L Rao')?"""
    words = lambda s: sum(1 for w in re.findall(r"[A-Za-z]+", str(s)) if len(w) > 1)
    return words(filed) >= words(printed)


_NOT_FOUND = "not found in this year's reports — resigned?"


def _offered_rows(ent, draft: dict, documents) -> list:
    """The rows of one section on offer, last year's filing and this year's
    documents reconciled: [{"key", "values": what accepting saves, "then":
    last year's year-specific values (quoted only), "sources": {field: where
    this year's documents print it}, "flag", "individual"}].
    A row in both (same DIN / FRN / membership number, else same name) is ONE
    row: last year's standing details with this year's on top — except the
    name, where the fuller of the two stays. A row only in last year's filing
    is flagged when the documents that would name it were read and do not. A
    row only in the documents is new — and when it carries no identifier
    (initials and a surname, the DIN not read) it cannot be told from anyone: its own
    tick, never the one button, and flagged when last year's filing has
    someone the documents name by number or full name only (the same
    person, most likely: accepting both would file him twice)."""
    from app.carry_forward import same_entity
    from app import report_reading as rr
    ids, first = _entity_ids(ent)
    src = ent["source"]
    found = [r for r in ((documents or {}).get("rows") or {}).get(src, [])
             if first in r["values"]]
    alone = ((documents or {}).get("defaults") or {}).get(src)
    covered = bool(documents) and rr.covers(documents, src)
    then_rows = (draft.get("last_year_values") or {}).get(src, [])
    out, used, unpaired = [], set(), []
    for n, row in enumerate(draft.get(src) or [], start=1):
        values, sources, flag = dict(row), {}, None
        hit = next((k for k, d in enumerate(found) if k not in used
                    and same_entity(d["values"], row, ids, first)), None)
        if hit is not None:
            used.add(hit)
            for f, v in found[hit]["values"].items():
                if not (f == first and _fuller(row[first], v)):
                    values[f], sources[f] = v, found[hit]["sources"].get(f)
        elif alone and any(row.get(f) for f in alone["match"]) and all(
                str(row[f]).upper() == str(v).upper()
                for f, v in alone["match"].items() if row.get(f)):
            values.update(alone["values"])
            sources.update(alone["sources"])
            unpaired.append(str(row[first]))
        elif covered and not rr.mentioned(documents, row, ids, first):
            flag = _NOT_FOUND
        else:                              # in the documents, but no row read from them is his
            unpaired.append(str(row[first]))
        out.append({"key": f"{src}::{n}", "values": values, "sources": sources, "flag": flag,
                    "individual": False, "then": then_rows[n - 1] if n <= len(then_rows) else {}})
    for k, d in enumerate(found, start=1):
        if k - 1 not in used:
            bare = not any(d["values"].get(f) for f in ids)
            out.append({"key": f"{src}::r{documents['key'][:6]}-{k}", "then": {},
                        "values": dict(d["values"]), "sources": dict(d["sources"]),
                        "individual": bare,
                        "flag": f"may be the same {ent['singular']} as {' or '.join(unpaired)} "
                                "in last year's filing" if bare and unpaired else None})
    return out


def _last_year_draft(memory, db, last_year_xml, fy, profile=None) -> tuple:
    """(carry_forward draft, None) for this filing's last-year XML, or
    ({}, why not): no file, unreadable, filed by another company, or not the
    PREVIOUS year's filing — another year's directors, auditor and answers
    are not this year's starting point, so nothing at all is taken from it."""
    from app.carry_forward import carry_forward, UnreadableFiling
    if not last_year_xml:
        return {}, ("Upload last year's XBRL on the Upload step and this page "
                    "shows what it said beside each box.")
    try:
        draft = carry_forward(last_year_xml, db)
    except UnreadableFiling:
        return {}, "The uploaded last-year XML could not be read — nothing was taken from it."
    if not draft:
        return {}, "The uploaded last-year XML has no reporting period — nothing was taken from it."
    if draft["cin"] != memory.cin:
        return {}, (f"The uploaded last-year XML was filed by {draft['cin']}, not this "
                    f"company ({memory.cin}) — nothing was taken from it.")
    end = date.fromisoformat(draft["period_end"])
    py_end = reporting_period_from_fy(
        fy, (load_profile(memory) if profile is None else profile).get("financial_year_end")).py_end
    if end != py_end:                      # the LAST_YEAR_PERIOD case
        return {}, (f"The uploaded last-year XML is for the year ending {end:%d %b %Y}, "
                    f"not the previous year ({py_end:%d %b %Y}) — nothing was taken from "
                    f"it. Upload the filing for the year ending {py_end:%d %b %Y}.")
    from app.report_reading import _sha
    return {**draft, "_file": _sha(last_year_xml)}, None   # which file: part of offer_version


def _carried_items(profile: dict, db, draft: dict, documents=None) -> list:
    """The values on offer that are still pending: STANDING ones from last
    year's filing, and whatever this year's documents say (a date or a remark
    of this year included — that is what they are read for). Pending = the
    profile holds no value for the field (no same-entity row, for a row) and
    the CS has not said "not this year" to it (dismiss_carried). One item per
    scalar answer, one per whole row. Public keys as carry_forward_pending
    documents; `_value` is what accepting saves; `version` changes whenever
    the item, the reading or last year's file does (offer_version)."""
    from app.carry_forward import same_entity
    from app.report_reading import cite
    if not draft and not documents:
        return []
    docs = documents or {}
    done = profile.get(_SETTLED) or {}
    settled = set(done.get(draft.get("period_end"), [])) | set(done.get(docs.get("key", "")[:16], []))
    items = []

    def add(key, group, label, value, shown, row=None, source=None, individual=False, flag=None):
        if key not in settled:
            text = " ".join(_html.unescape(re.sub(r"<[^>]+>", " ", shown)).split())
            item = {"key": key, "group": group, "label": label, "row": row,
                    "value": text if len(text) <= 200 else text[:200].rstrip() + "…",
                    "source": source or _LAST_YEAR, "flag": flag,
                    "individual": individual or bool(flag), "_value": value}
            items.append({**item, "version": _digest([docs.get("key"), draft.get("_file"), item])})

    said = lambda s: f"this year's {cite(s)[0].lower()}{cite(s)[1:]} — “{s['line'][:90]}”"
    identity, entities = _company_config(db)
    for f in identity:
        v = draft.get(f["field"])
        if v is not None and not f["fixed"] and profile.get(f["field"]) in (None, ""):
            add(f"company::{f['field']}", "company", f["label"], v, _readable(f["kind"], v))
    page = disclosure_page(db, {})                 # the page's inputs and labels
    # the CSR amounts and the two report text blocks are this year's own: last
    # year's filing is never quoted beside them, so they are not offered here
    for store, specs in (("disclosures", page["general"] + page["csr"] + page["reports"]),
                         ("note_textblocks", page["notes"])):
        for f in specs:
            read = (docs.get(store) or {}).get(f["element"])
            v = read["value"] if read else (draft.get(store) or {}).get(f["element"])
            if v is not None and (profile.get(store) or {}).get(f["element"]) in (None, ""):
                add(f["name"], _CARRY_GROUP[store], f["label"], v, _readable(f["kind"], v),
                    source=read and said(read["source"]))
    for c in page["caro"]:
        read = (docs.get("caro") or {}).get(c["element"])
        v = {"member": read["member"], "text": read["text"]} if read \
            else (draft.get("caro") or {}).get(c["element"])
        if v and c["element"] not in (profile.get("caro") or {}):
            # the remark the AI picked is a judgement: its own tick, never the one button
            add(f"caro::{c['element']}", "caro", c["label"], v,
                f"{dict(c['options'])[v['member']]}: {v['text']}",
                source=read and said(read["source"]), individual=bool(read))
    for ent in entities + page["sections"]:
        if ent.get("this_year_only"):
            continue      # this year's own figures (CSR): last year says nothing
        saved = list(profile.get(ent["source"]) or [])
        ids, first = _entity_ids(ent)
        for o in _offered_rows(ent, draft, documents):
            row = o["values"]
            hit = next((s for s in saved if same_entity(s, row, ids, first)), None)
            if hit is not None:                    # each saved row answers for one
                saved.remove(hit)
                continue
            where = sorted({cite(s) for s in o["sources"].values() if s})
            add(o["key"], ent["source"], ent["title"], row,
                "; ".join(f"{f['label']}: {_readable(f['kind'], row[f['field']])}"
                          for f in ent["fields"] if f["field"] in row),
                row=str(row[first]), flag=o["flag"], individual=o["individual"],
                source=where and ("this year's reports (" + "; ".join(where) + ")"
                                  + (" and last year's filing" if o["key"].split("::")[1].isdigit()
                                     else "")))
    return items


_PUBLIC = ("key", "group", "label", "value", "row", "source", "flag", "individual", "version")


def last_year_offer(memory, db, last_year_xml, fy, profile=None, documents=None,
                    report_docx=None) -> dict:
    """What the Company-details and Disclosures pages show of what was READ:
    {"draft": carry_forward's draft of last year's filing ({} when nothing is
    taken from the file), "documents": this year's reading
    (report_reading.offer) or None, "items": the values still pending
    (_carried_items), "note": why nothing is taken from a file, "year":
    '31 Mar 2024'}. The pages only QUOTE it, each value with its source; a
    value is saved when the CS types or copies it in and saves, presses the
    page's one button, or ticks it on the Questions page (accept_carried)."""
    profile = load_profile(memory) if profile is None else profile
    draft, note = _last_year_draft(memory, db, last_year_xml, fy, profile)
    note = " ".join([n for n in [note] + list((documents or {}).get("notes") or []) if n])
    read_reports = {}
    if report_docx:
        from engine.profile import report_textblocks
        try:
            read_reports = report_textblocks(report_docx, db)
        except Exception:         # an unreadable upload never breaks the page
            logging.exception("could not read the uploaded reports")
    return {"draft": draft, "documents": documents, "note": note or None,
            "items": _carried_items(profile, db, draft, documents),
            "report_textblocks": read_reports,
            "year": draft and f"{date.fromisoformat(draft['period_end']):%d %b %Y}"}


def carry_forward_pending(memory, db, last_year_xml, *, fy, documents=None) -> list:
    """Every profile value last year's filing or this year's documents offer
    that the CS has not yet saved:
    [{"key": <stable id>, "group": "company"|"directors"|"auditors"|"related_parties"|
               "products"|"shareholders"|"disclosures"|"caro"|"notes",
      "label": <plain-English field label>,
      "value": <display string, long text truncated to ~200 chars>,
      "row": <row label or None>,
      "source": "last year's filing" | "this year's … — “the line”",
      "flag": None | why it needs a look (not found in this year's reports;
              may be someone last year's filing already lists),
      "individual": True when it is accepted only on its own tick,
      "version": what a page posts back with the key (offer_version)}]
    From last year's filing: standing details only — a date, an amount or an
    answer about the year itself is never offered for acceptance — and only
    from the filing for the year before `fy`. From this year's documents:
    whatever was read. A whole row (a director, an auditor) is one item."""
    profile = load_profile(memory)
    draft, _ = _last_year_draft(memory, db, last_year_xml, fy, profile)
    return [{k: i[k] for k in _PUBLIC} for i in _carried_items(profile, db, draft, documents)]


def accept_carried(memory, db, last_year_xml, keys, *, confirmed_by, fy, documents=None) -> int:
    """Save the listed pending values into profile.json exactly as save_company /
    save_disclosures would (same validation, same atomic write, audited by the
    caller); returns how many were saved. A key that is not pending (unknown,
    already saved, dismissed) is skipped; a row is appended to its section
    with its offered fields only. An "individual" item (a CARO remark, a row
    this year's reports do not name, a row read from them without an
    identifier) is saved only when it is the one key asked for. This and typing a value in are the only ways anything that
    was read reaches the profile."""
    if not confirmed_by:
        raise ValueError("accepting last year's values needs the CS's name (confirmed_by)")
    keys = set(keys)
    profile = load_profile(memory)
    draft, _ = _last_year_draft(memory, db, last_year_xml, fy, profile)
    rows = {ent["source"] for key in ("company_entities", "disclosure_entities")
            for ent in _fields_cfg().get(key, [])}
    saved = 0
    for i in _carried_items(profile, db, draft, documents):
        if i["key"] not in keys or (i["individual"] and len(keys) > 1):
            continue
        store, name = i["key"].split("::", 1)
        if store == "company":
            profile[name] = i["_value"]
        elif store in rows:
            profile.setdefault(store, []).append(dict(i["_value"]))
        else:                                      # disclosures / note_textblocks / caro
            profile.setdefault(store, {})[name] = i["_value"]
        saved += 1
    if saved:
        _write_profile(memory, profile)
    return saved


def dismiss_carried(memory, db, last_year_xml, keys, *, confirmed_by, fy, documents=None) -> int:
    """"Not this year": the listed pending values are no longer offered (a
    director who resigned, a related party dropped). Records the keys under
    profile.json's carry_forward_settled and nothing else — no answer is
    saved or cleared; returns how many were dismissed (audited by the
    caller). What last year's filing said is settled for that filing; what
    this year's documents said only for this reading of them — a replaced
    report is read again and what it says is asked again."""
    if not confirmed_by:
        raise ValueError("dismissing last year's values needs the CS's name (confirmed_by)")
    keys = set(keys)
    profile = load_profile(memory)
    draft, _ = _last_year_draft(memory, db, last_year_xml, fy, profile)
    gone = [i for i in _carried_items(profile, db, draft, documents) if i["key"] in keys]
    for i in gone:
        bucket = draft["period_end"] if draft and i["source"] == _LAST_YEAR \
            else documents["key"][:16]
        done = profile.setdefault(_SETTLED, {})
        done[bucket] = sorted({i["key"], *done.get(bucket, [])})
    if gone:
        _write_profile(memory, profile)
    return len(gone)


# ---- disclosures + filing coverage ----------------------------------------
# ---- nature of report: standalone or consolidated --------------------------
# Each filing has one (Start screen; app.db). Its profile_fields.json binding
# is filled from the filing ("from": "filing"), like the CIN and the dates.
NATURE_FIELD = "nature_of_report"


def nature_element() -> str:
    """The element a filing states its nature under (profile_fields.json)."""
    return next(m["element"] for m in _fields_cfg()["company_identity"]
                if m["field"] == NATURE_FIELD)


def nature_option(db, nature: str) -> str:
    """The taxonomy's enumeration value that files a nature."""
    el = db.element(nature_element())
    hit = [o for o in db.type_facets(el["data_type"]).get("enumeration", [])
           if o.lower() == nature]
    if len(hit) != 1:
        raise LookupError(f"no {el['name']} value for {nature!r} in taxonomy.db")
    return hit[0]


UNKNOWN_NATURE = "unknown"


def nature_in(pairs) -> Optional[str]:
    """The nature a filing states, from its (element, value) pairs:
    UNKNOWN_NATURE when it states none (the fact is not mandatory — neither
    taxonomy.db nor validator_rules.json marks it — so a filing without it
    may be either, and is not refused); None when it states something that
    is neither."""
    el = nature_element()
    said = {str(v or "").strip().lower() for e, v in pairs if e == el}
    if not said:
        return UNKNOWN_NATURE
    return said.pop() if len(said) == 1 and said <= set(NATURES) else None


@functools.lru_cache(maxsize=32)
def _filed_nature(path, stamp):
    try:
        _, _, _, facts, _ = parse_instance(path)
    except Exception:                    # an upload: unreadable is said elsewhere
        return None
    return nature_in((f.element, f.value) for f in facts)


def filed_nature(xml_path: str) -> Optional[str]:
    """nature_in for an XML file (None when it can't be read); read once per
    version of the file."""
    st = os.stat(xml_path)
    return _filed_nature(xml_path, (st.st_mtime_ns, st.st_size))


def nature_mismatch(xml_path: str, nature: str, what: str) -> Optional[str]:
    """Why `what` (an uploaded filing) can't be used for a filing of this
    nature — it is the company's other statements — or None."""
    theirs = filed_nature(xml_path)
    if theirs in (None, UNKNOWN_NATURE, nature):
        return None
    return (f"{what} is the {theirs} filing; this is the {nature} filing. Nothing was "
            f"taken from it — upload the {nature} one.")


def _fields_cfg() -> dict:
    from engine.profile import DEFAULT_FIELDS
    with open(DEFAULT_FIELDS, encoding="utf-8") as f:
        return json.load(f)


def _caro_options(db, axis) -> list:
    """The auditor-remark members a CARO clause can carry (the axis' domain
    head excluded), with their taxonomy labels."""
    domain = {r[0] for r in db.con.execute(
        "SELECT to_el FROM dimensions WHERE from_el=? AND arcrole LIKE '%dimension-domain'",
        (axis.split(":")[-1],))}
    out = []
    for m in db.axis_members(axis):
        name = m.split(":")[-1]
        if name in domain:
            continue
        label = next((l["label"] for l in db.labels(name)
                      if l["role"] == "label" and l["lang"] == "en"), name)
        out.append((name, label))
    return out


MCA_ANSWERS = "mca_required_answers"   # profile store: "<element>|<year>" -> value
MCA_WHY = {
    "note_open": "the workbook's note for this line still has lines to confirm on Review",
    "memo": "its amount also sits inside another line, so only you can say what it is",
    "statements_incomplete": "a statement line is not confirmed, a misfit, or left out",
    "unproved": "the filed figures do not prove it is nil",
    "not_found": "not found in the workbook, the reports or last year's filing",
    "conditional": "required because one of the company's answers is Yes",
}


def mca_pending(filing_dir: str) -> list:
    """What the last generation asked the CS for (written beside it by
    _write_mca_pending): [{element, years, why, label}] — [] when nothing."""
    path = os.path.join(filing_dir, "mca_pending.json")
    try:
        with open(path, encoding="utf-8") as fh:
            items = json.load(fh)
    except (OSError, ValueError):
        return []
    return [i for i in items if isinstance(i, dict) and i.get("element")]


def _write_mca_pending(xlsx_path: str, db, pending: list) -> None:
    """Record, beside this filing, exactly what MCA requires and the CS must
    answer — so the Disclosures screen lists it without regenerating. Never
    lets a write failure stop generation."""
    try:
        base = os.path.dirname(os.path.dirname(os.path.abspath(xlsx_path)))
        items = []
        for p in pending:
            e = db.element(p["element"])
            if e is None:
                continue
            label = next((l["label"] for l in db.labels(p["element"])
                          if l["role"] == "label" and l["lang"] == "en"), p["element"])
            items.append({"element": p["element"], "years": sorted(p["years"]),
                          "why": p["why"], "label": label})
        path = os.path.join(base, "mca_pending.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(items, fh, indent=1, ensure_ascii=False)
    except Exception:
        logging.exception("could not record the MCA pending items")


def _mca_answer_fields(db, profile, pending) -> list:
    """One input per pending element and year: type, label and options from
    the taxonomy, value from the CS's saved answers."""
    out = []
    for item in pending or ():
        e = db.element(item["element"])
        if e is None:
            continue
        spec = _input_spec(db, [{"field": item["element"], "element": item["element"],
                                 "multiline": bool(e["is_text_block"])}], set())
        saved = profile.get(MCA_ANSWERS) or {}
        for year in item.get("years") or ():
            v = saved.get(f"{item['element']}|{year}")
            out.append({**_shown(spec, v),
                        "name": f"mca::{item['element']}|{year}",
                        "element": item["element"], "year": year,
                        "label": f"{spec['label']} — "
                                 f"{'this year' if year == 'cy' else 'last year'}",
                        "why": MCA_WHY.get(item.get("why"), "")})
    return out


def disclosure_page(db, profile: dict, posted=None, prefill=None, carried=None,
                    required=None) -> dict:
    """Everything a filing carries beyond the statements and company details,
    as inputs built from profile_fields.json + the taxonomy (like Company
    details): general disclosures (yes/no, dates, choices, narratives), the
    11 explanatory note texts, the 18 CARO clauses (auditor's remark type +
    text) and the shareholder / related-party / product lists. Values live
    in profile.json; an unanswered item is never filed or defaulted.
    `carried` (last_year_offer) quotes last year's filing beside each
    unanswered input (`last_year`) — it fills nothing in."""
    cfg = _fields_cfg()
    draft = (carried or {}).get("draft") or {}
    then = draft.get("last_year_values", {})
    docs = (carried or {}).get("documents") or {}

    def scalar(el, store):
        e = db.element(el)
        spec = _input_spec(db, [{"field": el, "element": el, "multiline":
                                 e["data_type"] == "stringItemType" or bool(e["is_text_block"])}],
                           set())
        name = f"{store}::{el}"
        v = posted.get(name) if posted is not None else (profile.get(store) or {}).get(el)
        standing = draft.get(store) or {}
        return {**_hinted(_shown(spec, v), v in (None, ""),
                          standing.get(el, (then.get(store) or {}).get(el)), el in standing,
                          (docs.get(store) or {}).get(el)),
                "name": name}

    caro_cfg = cfg["caro_disclosures"]
    options = _caro_options(db, caro_cfg["axis"])
    caro = []
    for c in caro_cfg["clauses"]:
        el = c["element"]
        rec = (profile.get("caro") or {}).get(el) or {}
        member = posted.get(f"caro::{el}::member", "") if posted is not None \
            else rec.get("member", "")
        text = posted.get(f"caro::{el}::text", "") if posted is not None else rec.get("text", "")
        from app.report_reading import cite
        read = None if member or text else (docs.get("caro") or {}).get(el)
        was = None if member or text else read or \
            (draft.get("caro") or {}).get(el) or (then.get("caro") or {}).get(el)
        caro.append({
            "element": el, "options": options, "member": member, "text": text,
            "label": next((l["label"] for l in db.labels(el)
                           if l["role"] == "label" and l["lang"] == "en"), el),
            "last_year": was and {**was, "remark": dict(options)[was["member"]],
                                  "says": cite(read["source"]) if read else "Last year",
                                  "read": bool(read)}})
    grouped = {}
    for m in cfg["disclosures"]:
        grouped.setdefault(m.get("group") or "general", []).append(
            scalar(m["element"], "disclosures"))
    # what this year's reports say, so the two report text blocks are shown as
    # they would be filed and can be corrected rather than guessed at
    read_reports = (carried or {}).get("report_textblocks") or {}
    for f in grouped.get("reports", []):
        if not str(f["value"] or "").strip() and read_reports.get(f["element"]):
            f["last_year"] = "Read from this year's report"
            f["last_year_raw"] = read_reports[f["element"]]
            f["read_value"] = read_reports[f["element"]]
    return {"general": grouped.get("general", []),
            "csr": grouped.get("csr", []),
            "reports": grouped.get("reports", []),
            "notes": [scalar(m["element"], "note_textblocks") for m in cfg["note_textblocks"]],
            "caro": caro,
            "required": _mca_answer_fields(db, profile, required),
            "sections": [_section_rows(ent, profile, posted, (prefill or {}).get(ent["source"]),
                                       carried)
                         for ent in _entity_sections(db, cfg, "disclosure_entities")]}


def save_disclosures(memory, form, db, required=None) -> list:
    """Validate and save the Disclosures page into profile.json — nothing is
    written if anything is invalid; sections not on the form are kept.
    `required` = the pending MCA items the page listed (services.mca_pending)."""
    profile = load_profile(memory)
    page = disclosure_page(db, profile, required=required)
    errors = []
    general = page["general"] + page["csr"] + page["reports"]
    for store, specs in (("disclosures", general), ("note_textblocks", page["notes"])):
        if not any(k.startswith(store + "::") for k in form):
            continue
        data = dict(profile.get(store) or {})
        for f in specs:
            raw = str(form.get(f["name"]) or "").strip()
            if not raw:
                data.pop(f["element"], None)            # unanswered: not filed
                continue
            value, err = _clean_company_value(f, raw)
            if err:
                errors.append(err)
            else:
                data[f["element"]] = value
        profile[store] = data
    if any(str(k).startswith("mca::") for k in form):
        data = dict(profile.get(MCA_ANSWERS) or {})
        for f in page.get("required") or []:
            raw = str(form.get(f["name"]) or "").strip()
            store_key = f"{f['element']}|{f['year']}"
            if not raw:
                data.pop(store_key, None)              # unanswered: not filed
                continue
            value, err = _clean_company_value(f, raw)
            if err:
                errors.append(err)
            else:
                data[store_key] = str(value).lower() if isinstance(value, bool) else value
        profile[MCA_ANSWERS] = data
    if any(k.startswith("caro::") for k in form):
        data = {}
        for c in page["caro"]:
            member = str(form.get(f"caro::{c['element']}::member") or "").strip()
            text = str(form.get(f"caro::{c['element']}::text") or "").strip()
            if not member and not text:
                continue
            if member not in {m for m, _ in c["options"]}:
                errors.append(f"{c['label']}: choose the auditor's remark.")
            elif not text:
                errors.append(f"{c['label']}: enter the auditor's text for this clause.")
            else:
                data[c["element"]] = {"member": member, "text": text}
        profile["caro"] = data
    for ent in _entity_sections(db, _fields_cfg(), "disclosure_entities"):
        rows = _parse_section(form, ent, errors)
        if rows is not None:
            profile[ent["source"]] = rows
    if errors:
        return errors
    _write_profile(memory, profile)
    return []


def filing_coverage(facts, line_counts: dict) -> list:
    """What this filing actually contains, section by section — "no errors"
    means the filed facts are consistent, not that every section is there.
    line_counts = {statement: (lines filed, lines with figures)}."""
    cfg = _fields_cfg()
    present = {f.element for f in facts}
    by_source = {}
    for g in cfg["dimensional_groups"]:
        by_source.setdefault(g["source"], set()).update(m["element"] for m in g["fields"])
    groups = [
        ("Company identity", {m["element"] for m in cfg["company_identity"]}, "wizard.company"),
        ("Directors and key managerial personnel", by_source.get("directors", set()), "wizard.company"),
        ("Statutory auditor", by_source.get("auditors", set()), "wizard.company"),
        ("General disclosures", {m["element"] for m in cfg["disclosures"]}, "wizard.disclosures"),
        ("CARO clauses", {c["element"] for c in cfg["caro_disclosures"]["clauses"]}, "wizard.disclosures"),
        ("Explanatory notes (text)", {m["element"] for m in cfg["note_textblocks"]}, "wizard.disclosures"),
        ("Shareholders holding more than 5%",
         {m["element"] for m in cfg["shareholder_schedule"]["fields"]}, "wizard.disclosures"),
        ("Related parties", by_source.get("related_parties", set()), "wizard.disclosures"),
        ("Principal products and services", by_source.get("products", set()), "wizard.disclosures"),
        ("Board's and auditor's report text", {t["element"] for t in cfg["textblocks"]}, "wizard.upload"),
    ]
    out = []
    for section, (filed, total) in line_counts.items():
        out.append({"title": f"{SECTION_TITLE.get(section, section)} lines", "filed": filed,
                    "of": total, "link": "wizard.review",
                    "status": "complete" if filed == total else ("empty" if not filed else "partial")})
    for title, els, link in groups:
        n = len(els & present)
        out.append({"title": title, "filed": n, "of": len(els), "link": link,
                    "status": "complete" if n == len(els) else ("empty" if not n else "partial")})
    return out
