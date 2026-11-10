"""
Layout pass — the AI says WHERE things are in a workbook; it never sees a figure.

Every client lays out its financial-statement workbook differently, and the
rule-based readers (extraction/excel.py, extraction/notes.py) needed a new
rule for each. Here the division of labour is the one matcher/statement_map.py
proved for element mapping: the model understands the layout, code reads the
figures (extraction/layout_read.py), arithmetic proves nothing was missed.

describe_workbook() renders the workbook as text (large tables of records —
ledgers, registers, trial balances — as their first rows and shape) with every
numeric cell
replaced by a token (# number, #0 zero, #y a whole number that looks like a
year, #d a date) — CLAUDE.md rule 5: no figure leaves the machine. A figure
written inside a text cell is masked too; calendar years and dates in text
stay, because a column heading's date is layout, not a figure. Company
identifiers (CIN, PAN, e-mail) are masked. Formula cells are not marked: the
cached-value read cannot tell them apart without loading the workbook twice.

read_layout() makes one model call (more only when the workbook does not fit
one prompt, or the model asks to see a large sheet in full) and returns
coordinates and classifications from fixed vocabularies. Everything the model
returns is validated against the workbook — sheet exists, rows and cells in
range, a column named once, kinds / roles / units from the vocabularies — and
whatever fails is dropped with a recorded reason. Which year a column is for
is read by code from its heading; the model's current/previous choice is
corrected when the headings say otherwise.

Never raises: an API error, a missing tool call or a malformed answer returns
status "failed" with an empty layout, for the caller to fall back on.
"""

import os
import re
import json
import time
import hashlib
import logging
import datetime
from collections import Counter
from dataclasses import asdict, dataclass, field
from typing import Optional

from openpyxl.utils import get_column_letter, column_index_from_string

from extraction.grid import open_book
from extraction.model import parse_decimal
from extraction.notes import header_text as _heading_text
from matcher.statement_map import FIGURE

LAYOUT_MODEL = "claude-fable-5-2"         # default; env XBRL_MATCHER_MODEL overrides
_TIMEOUT = 300.0                          # one call per workbook, bounded
_MAX_TOKENS = 20000                       # a truncated answer fails closed (the
                                          # SDK refuses more without streaming)
_MAX_CALLS = 4                            # prompts per workbook, look-closer included
_TEXT_MAX = 60                            # characters of a text cell shown
_SHEET_CAP = 20000                        # a sheet rendering longer than this is
_SHEET_HEAD = 3500                        #   shown as its first rows + its shape;
_TABLE_MIN = 8000                         # so is a shorter one that is a table of
_TABLE_SHARE = 0.4                        #   records: this share of rows one shape
_CALL_CAP = 190000                        # characters of sheets per prompt

# ---- fixed vocabularies ---------------------------------------------------
STATEMENT_KINDS = {"balance_sheet": "BS", "profit_and_loss": "PL", "cash_flow": "CFS"}
NOTE_KINDS = ("share_capital", "reserves_and_surplus", "inventories", "fixed_assets",
              "shareholders", "long_term_borrowings", "other_note")
UNITS = {"rupees": 1, "thousands": 1000, "lakhs": 100000, "millions": 1000000,
         "crores": 10000000, "unknown": None}
SHEET_ROLES = ("statement", "notes", "statement_and_notes", "older_year_copy",
               "scaled_copy", "working", "other")
_BASE_ROLES = ("caption", "note_ref", "cy", "py", "older_year", "working", "ignore")
PPE_ROLES = ("gross_opening", "additions", "disposals", "gross_closing",
             "accumulated_opening", "charge_for_year", "accumulated_closing", "net")
HOLDER_ROLES = ("shares", "percent")
COLUMN_ROLES = {"fixed_assets": ("caption", "note_ref", "ignore") + PPE_ROLES,
                "shareholders": ("caption", "ignore") + HOLDER_ROLES}
_RESERVE_ROWS = ("component", "opening", "profit", "dividend",
                 "transfer_to_general_reserve", "bonus", "addition", "deduction", "closing")
ROW_ROLES = {"BS": ("total_liabilities", "total_assets"),
             "share_capital": ("authorised", "issued", "total", "ignore"),
             "reserves_and_surplus": _RESERVE_ROWS + ("total", "ignore")}
_OTHER_ROWS = ("total", "ignore")         # every other note

_SYSTEM = (
    "You are reading the LAYOUT of an Indian company's financial-statement workbook so that a "
    "program can read its figures. Each sheet is shown as rows of cells: the row number, then "
    "each cell as its column letter followed by its text in quotes. Figures are hidden from you: "
    "# is a number, #0 a zero, #y a whole number that looks like a year, #d a date; E..H# means "
    "every cell from E to H is a number. You never see or return a figure — only where things "
    "are. Answer only by calling record_layout.\n\n"
    "STATEMENTS. Report the balance sheet, the statement of profit and loss and the cash flow "
    "statement of the LATEST financial year, each at most once. When the workbook holds the same "
    "statement more than once, take the latest year; between same-year copies take the one in "
    "full rupees. header_row is the row of column headings (Particulars / dates). first_row to "
    "last_row is the statement body: its first line under the headings to its last line (the "
    "final total, or earnings per share) — never the signatures or notes underneath. columns: "
    "give EVERY column that holds captions or figures in those rows, each once, as "
    "COLUMN:role — caption (every column holding line captions or headings), note_ref (note "
    "numbers), cy (current year), py (previous year), older_year, working (differences, "
    "percentages, workings), ignore. When one year's figures are spread over two columns (line "
    "items in an inner column, sub-totals in the next) give both the same role. Only a "
    "side-by-side balance sheet (liabilities left, assets right) has blocks: write the right "
    "block's columns as COLUMN:role:2, each block with its own caption, cy and py. unit is the unit the figures are "
    "WRITTEN in, with unit_cell the cell that says so (unknown when nothing says). For the "
    "balance sheet give rows as ROW:role: the row of the total of equity and liabilities "
    "(total_liabilities) and the row of the total of assets (total_assets).\n\n"
    "NOTES. Report each note schedule of that same year, wherever it sits (its own sheet or "
    "under a statement): kind share_capital, reserves_and_surplus, inventories, fixed_assets "
    "(the property, plant and equipment / tangible assets movement schedule), shareholders "
    "(holders of more than 5%), long_term_borrowings, or other_note for any other note whose "
    "lines add up to one line of the balance sheet or the statement of profit and loss — not "
    "accounting policies, narrative, related parties, ratios, ageing, segment or other "
    "disclosure tables. title is the note's heading as printed, title_cell its cell. "
    "first_row to last_row runs from the first line under the title to the note's own total; "
    "where one note number holds several schedules, each with its own total, report each "
    "separately. columns: only the columns to be read (caption, cy, py — or the roles below). "
    "statement_row is the row, in the statement named by statement (balance_sheet unless "
    "said), of the line this note breaks down.\n"
    "- share_capital rows: authorised = the row whose figure is the authorised capital amount; "
    "issued = the row whose figure is the issued, subscribed and paid-up amount.\n"
    "- reserves_and_surplus rows: one role per row that matters — component (a reserve's "
    "heading: Surplus, General reserve…; it may carry the balance itself), opening, profit (the "
    "year's profit or loss), dividend, transfer_to_general_reserve, bonus, addition, deduction "
    "(any other movement in or out), closing, total (of all reserves).\n"
    "- fixed_assets: first_row to last_row covers the tangible asset classes and their total, "
    "not intangible assets or capital work in progress. Column roles: caption, gross_opening, "
    "additions, disposals, gross_closing, accumulated_opening, charge_for_year, "
    "accumulated_closing, net, ignore (rates, adjustments, anything else). Mark the total row "
    "with rows role total.\n"
    "- shareholders: caption = the holder's name, shares and percent = the CURRENT year's "
    "number of shares and holding percentage; everything else ignore.\n"
    "- every other kind: mark the note's own total row with rows role total.\n\n"
    "SHEETS. List only the sheets that are statement, notes, statement_and_notes, "
    "older_year_copy (a statement or schedule of an earlier year) or scaled_copy (the same "
    "year rewritten in another unit; copy_of names the sheet it copies). Every sheet you leave "
    "out is taken as a working (trial balances, ledgers, registers, tax and other workings). A "
    "sheet marked 'rows not shown' is a large table: list it in look_closer only if its first "
    "rows show it holds a statement or a note schedule. Sheets are named by their S number; "
    "columns by letter; rows by number.")

# columns and rows travel as short strings ('C:caption E:cy F:cy G:py'): a
# third of the tokens of a list of objects, and an answer is ~125 tokens a
# second. Every entry is still checked against the vocabularies above.
_REGION = {"sheet": {"type": "integer"}, "header_row": {"type": ["integer", "null"]},
           "first_row": {"type": "integer"}, "last_row": {"type": "integer"},
           "unit": {"type": "string", "enum": list(UNITS)},
           "unit_cell": {"type": ["string", "null"]},
           "columns": {"type": "string", "description":
                       "Space-separated COLUMN:role, e.g. 'C:caption D:note_ref E:cy F:cy G:py'; "
                       "COLUMN:role:2 for the right block of a side-by-side balance sheet. Roles: "
                       + ", ".join(_BASE_ROLES + PPE_ROLES + HOLDER_ROLES)},
           "rows": {"type": "string", "description":
                    "Space-separated ROW:role, e.g. '24:total_liabilities 42:total_assets'. Roles: "
                    + ", ".join(dict.fromkeys(ROW_ROLES["BS"] + ROW_ROLES["share_capital"]
                                              + ROW_ROLES["reserves_and_surplus"]))}}
_TOOL = {
    "name": "record_layout",
    "description": "Record where the statements and note schedules are. Coordinates only.",
    "input_schema": {"type": "object", "properties": {
        "statements": {"type": "array", "items": {"type": "object", "properties": {
            "kind": {"type": "string", "enum": list(STATEMENT_KINDS)}, **_REGION},
            "required": ["kind", "sheet", "first_row", "last_row", "columns"]}},
        "notes": {"type": "array", "items": {"type": "object", "properties": {
            "kind": {"type": "string", "enum": list(NOTE_KINDS)},
            "title": {"type": "string"}, "title_cell": {"type": ["string", "null"]},
            "statement": {"type": "string", "enum": list(STATEMENT_KINDS)},
            "statement_row": {"type": ["integer", "null"]}, **_REGION},
            "required": ["kind", "sheet", "first_row", "last_row", "columns"]}},
        "sheets": {"type": "array", "items": {"type": "object", "properties": {
            "sheet": {"type": "integer"},
            "role": {"type": "string", "enum": list(SHEET_ROLES)},
            "copy_of": {"type": ["integer", "null"]}}, "required": ["sheet", "role"]}},
        "look_closer": {"type": "array", "items": {"type": "integer"}}},
        "required": ["statements", "notes", "sheets"]},
}


# ---- the layout, as validated ---------------------------------------------
@dataclass
class Column:
    col: int                        # 1-based column index
    role: str
    block: int = 1                  # 2 = right block of a side-by-side balance sheet


@dataclass
class Region:
    """One statement or note schedule: where it is and what each column is."""
    kind: str                       # BS | PL | CFS | a NOTE_KINDS member
    sheet: str                      # sheet title, exactly as in the workbook
    first_row: int
    last_row: int
    columns: list = field(default_factory=list)       # [Column]
    rows: list = field(default_factory=list)          # [(row, role, block)]
    header_row: Optional[int] = None
    title: str = ""                 # a note's heading as printed
    title_cell: Optional[str] = None
    unit: str = "unknown"           # a UNITS key: what the figures are written in
    unit_cell: Optional[str] = None
    years: dict = field(default_factory=dict)         # {"cy": 2025, "py": 2024, "title":
                                                      # 2025}, read from the headings
    statement: str = "BS"           # notes: the statement its line is on
    statement_row: Optional[int] = None               # notes: that line's row

    def cols(self, role, block=None) -> list:
        return [c.col for c in self.columns
                if c.role == role and block in (None, c.block)]

    def col(self, role, block=None):
        found = self.cols(role, block)
        return found[0] if found else None

    def blocks(self) -> list:
        return sorted({c.block for c in self.columns})

    def rows_with(self, role) -> list:
        return [(r, b) for r, ro, b in self.rows if ro == role]

    def row_role(self, row):
        return next((ro for r, ro, _ in self.rows if r == row), None)


@dataclass
class Layout:
    document: str
    statements: list = field(default_factory=list)    # [Region], kind BS/PL/CFS, one each
    notes: list = field(default_factory=list)         # [Region]
    sheets: dict = field(default_factory=dict)        # {title: {"role", "copy_of"}}
    dropped: list = field(default_factory=list)       # [{"where", "reason"}]
    corrections: list = field(default_factory=list)   # [{"where", "reason"}]
    partial_sheets: list = field(default_factory=list)  # titles shown only in part
    status: str = "ok"              # ok | failed
    error: Optional[str] = None     # short reason when failed (never a key)
    model: str = ""
    prompt_hash: str = ""           # sha256(model + "\n" + every prompt sent)
    usage: dict = field(default_factory=dict)         # calls, tokens in/out, seconds

    def statement(self, section):
        return next((s for s in self.statements if s.kind == section), None)

    def notes_of(self, kind) -> list:
        return [n for n in self.notes if n.kind == kind]

    def to_dict(self) -> dict:
        """Plain data for json.dump (the wizard caches a layout per workbook)."""
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "Layout":
        """The Layout to_dict() wrote, back from JSON (row triples return as
        lists, so they are made tuples again). Unknown keys fail loudly: a
        cache written by another version is re-read, never half-used."""
        def region(d):
            return Region(**{**d, "columns": [Column(**c) for c in d.get("columns", [])],
                             "rows": [tuple(r) for r in d.get("rows", [])]})
        return cls(**{**data, "statements": [region(d) for d in data.get("statements", [])],
                      "notes": [region(d) for d in data.get("notes", [])]})


# ---- the workbook as text, figures masked ---------------------------------
# calendar labels a heading needs: a written date, or a 4-digit year standing
# alone (never the head of a figure like 2024.50 or 19525)
_CALENDAR = re.compile(r"(?<![\d.,])\d{1,2}[./-]\d{1,2}[./-]\d{2,4}(?![\d.,]\d)"
                       r"|(?<![\d.,])(?:19|20)\d{2}(?![.,]?\d)")
_IDENT = re.compile(r"\b[LU]\d{5}[A-Z]{2}\d{4}[A-Z]{3}\d{6}\b|\b[A-Z]{5}\d{4}[A-Z]\b|\S+@\S+\.\S+")


def mask_text(text) -> str:
    """A text cell as the model sees it: one line, identifiers and figures
    masked ('1,00,000 equity shares' -> '# equity shares'), dates and years
    kept ('As at 31.03.2025')."""
    s = _IDENT.sub("<id>", " ".join(str(text).split()))
    out, pos = [], 0
    for m in _CALENDAR.finditer(s):
        out += [FIGURE.sub("#", s[pos:m.start()]), m.group()]
        pos = m.end()
    out.append(FIGURE.sub("#", s[pos:]))
    return "".join(out)


def _year_like(v) -> bool:
    return float(v).is_integer() and 1900 <= v <= 2100


def _token(v) -> str:
    if isinstance(v, bool):
        return '"TRUE"' if v else '"FALSE"'
    if isinstance(v, (int, float)):
        if v != v or v == 0:
            return "#0" if v == 0 else "#"
        return "#y" if _year_like(v) else "#"
    if isinstance(v, (datetime.date, datetime.time, datetime.timedelta)):
        return "#d"
    d = parse_decimal(v) if isinstance(v, str) else None
    if d is not None and not (isinstance(v, str) and _CALENDAR.fullmatch(v.strip())):
        return "#0" if d == 0 else "#"            # a figure typed as text
    t = mask_text(v).replace('"', "'")
    return '"' + (t[:_TEXT_MAX] + "…" if len(t) > _TEXT_MAX else t) + '"'


def _row_line(r, cells) -> str:
    """'12 C"Trade payables" E# G#'; three or more neighbouring cells with
    the same figure token collapse to 'E..H#'."""
    cols, parts, i = sorted(cells), [], 0
    while i < len(cols):
        j = i
        while (j + 1 < len(cols) and cols[j + 1] == cols[j] + 1
               and cells[cols[i]].startswith("#") and cells[cols[j + 1]] == cells[cols[i]]):
            j += 1
        if j - i >= 2:
            parts.append(f"{get_column_letter(cols[i])}..{get_column_letter(cols[j])}{cells[cols[i]]}")
        else:
            parts += [f"{get_column_letter(cols[k])}{cells[cols[k]]}" for k in range(i, j + 1)]
        i = j + 1
    return f"{r} " + " ".join(parts)


@dataclass
class _SheetView:
    index: int                      # S number, 1-based
    title: str
    lines: list                     # every non-empty row, rendered
    partial: bool = False           # only the head is shown
    shown: list = None              # the lines actually sent

    def text(self) -> str:
        return "\n".join(self.shown)


def _sheet_views(book, full=()) -> list:
    views = []
    for i, ws in enumerate(book.worksheets, 1):
        rows = {}
        for (r, c), cell in ws.load().items():
            rows.setdefault(r, {})[c] = _token(cell.value)
        lines = [_row_line(r, rows[r]) for r in sorted(rows)]
        head = (f'## S{i} "{mask_text(ws.title)}" — ' + (
            f"rows 1-{ws.max_row}, columns A-{get_column_letter(ws.max_column)}, "
            f"{sum(len(v) for v in rows.values())} cells" if rows else "empty"))
        view = _SheetView(i, ws.title, lines, shown=[head] + lines)
        size = sum(len(l) + 1 for l in lines)
        # a ledger, register or trial balance repeats one row shape; statements
        # and notes (headings, lines, totals, gaps) never come near it
        shapes = Counter(re.sub(r'"[^"]*"', "T", l.split(" ", 1)[-1]) for l in lines)
        records = size > _TABLE_MIN and shapes.most_common(1)[0][1] >= _TABLE_SHARE * len(lines)
        if (size > _SHEET_CAP or records) and i not in full:
            kept, size = [], 0
            for l in lines:
                if size + len(l) > _SHEET_HEAD:
                    break
                kept.append(l)
                size += len(l) + 1
            nums = sum(t.startswith("#") for v in rows.values() for t in v.values())
            view.partial = True
            view.shown = [head] + kept + [
                f"… {len(lines) - len(kept)} more rows not shown "
                f"({nums} numbers, {sum(len(v) for v in rows.values()) - nums} text cells in the sheet)"]
        views.append(view)
    return views


def describe_workbook(xlsx_path: str) -> str:
    """The workbook as the model sees it: per sheet its name, used range and
    non-empty cells with A1 references, text verbatim (masked, truncated),
    every figure a token. Large tables are shown as their first rows and
    their shape. No numeric value appears in the result."""
    return "\n\n".join(v.text() for v in _sheet_views(open_book(xlsx_path)))


def _prompts(views) -> list:
    """Sheets packed into as few prompts as fit, in workbook order."""
    groups, cur, size = [], [], 0
    for v in views:
        n = len(v.text()) + 2
        if cur and size + n > _CALL_CAP:
            groups.append(cur)
            cur, size = [], 0
        cur.append(v)
        size += n
    if cur:
        groups.append(cur)
    out = []
    for k, g in enumerate(groups, 1):
        note = ("" if len(groups) == 1 else
                f"(Part {k} of {len(groups)} of the workbook: report what these sheets hold.)\n\n")
        out.append(note + "\n\n".join(v.text() for v in g))
    return out


# ---- the model call -------------------------------------------------------
def _ask(client, model: str, prompt: str, usage: dict) -> dict:
    """The model's tool input, merged over every record_layout call it made."""
    if client is None:
        import anthropic                # lazy: module imports without the SDK
        client = anthropic.Anthropic(timeout=_TIMEOUT, max_retries=0)
    # newer models reject forced tool_choice and temperature: tool_choice auto,
    # and the system prompt says to answer only through the tool
    msg = client.messages.create(
        model=model, max_tokens=_MAX_TOKENS, system=_SYSTEM, tools=[_TOOL],
        tool_choice={"type": "auto"}, messages=[{"role": "user", "content": prompt}])
    u = getattr(msg, "usage", None)
    usage["input_tokens"] += getattr(u, "input_tokens", 0) or 0
    usage["output_tokens"] += getattr(u, "output_tokens", 0) or 0
    if getattr(msg, "stop_reason", None) == "max_tokens":
        raise ValueError("answer truncated at max_tokens")
    calls = [b.input for b in getattr(msg, "content", None) or []
             if getattr(b, "type", None) == "tool_use" and isinstance(b.input, dict)]
    if not calls:
        raise ValueError("no tool call")
    return _merge(calls)


def _merge(answers) -> dict:
    out = {"statements": [], "notes": [], "sheets": [], "look_closer": []}
    for a in answers:
        if isinstance(a, str):
            a = json.loads(a)
        if not isinstance(a, dict):
            raise ValueError("malformed answer")
        for k in out:
            v = a.get(k)
            if v is None:
                continue
            if not isinstance(v, list):
                raise ValueError(f"malformed answer: {k} is not a list")
            out[k] += v
    return out


# ---- validation -----------------------------------------------------------
def _int(v):
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def _col_index(v, ws):
    if not isinstance(v, str) or not re.fullmatch(r"[A-Za-z]{1,3}", v.strip()):
        return None
    c = column_index_from_string(v.strip().upper())
    return c if c <= ws.max_column else None


def _cell_ref(v, ws):
    """'B8' when it names a cell inside the sheet's used range, else None."""
    m = re.fullmatch(r"\$?([A-Za-z]{1,3})\$?(\d{1,7})", v.strip()) if isinstance(v, str) else None
    if not m or _col_index(m.group(1), ws) is None or not 1 <= int(m.group(2)) <= ws.max_row:
        return None
    return f"{m.group(1).upper()}{int(m.group(2))}"


def _heading_years(ws, col, top, bottom) -> list:
    years = []
    for r in range(max(top, 1), bottom + 1):
        years += [int(y) for y in re.findall(r"(?:19|20)\d{2}", _heading_text(ws.cell(r, col).value))]
    return years


def _entries(v, key) -> list:
    """Columns / rows as [{key, role, block}]: the answer's short string form
    ('E:cy F:cy:2'), or a list of objects."""
    if isinstance(v, str):
        out = []
        for part in v.replace(",", " ").split():
            bits = part.split(":")
            item = {key: bits[0], "role": bits[1] if len(bits) > 1 else None}
            if key == "row":
                item["row"] = int(bits[0]) if bits[0].isdigit() else bits[0]
            if len(bits) > 2:
                item["block"] = int(bits[2]) if bits[2].isdigit() else bits[2]
            span = re.fullmatch(r"([A-Za-z]{1,3})(?:\.\.|-)([A-Za-z]{1,3})", bits[0]) if key == "col" else None
            if span:                     # 'H..K:working', as the sheet view writes runs
                a, b = (column_index_from_string(x.upper()) for x in span.groups())
                out += [dict(item, col=get_column_letter(c)) for c in range(a, min(b, a + 60) + 1)]
            else:
                out.append(item)
        return out
    return [e for e in v if isinstance(e, dict)] if isinstance(v, list) else []


def _region(raw, section, book, drop, fix):
    """One validated Region, or None with the reason recorded."""
    where = f"{section} {raw.get('title') or ''}".strip()
    i = _int(raw.get("sheet"))
    if i is None or not 1 <= i <= len(book.worksheets):
        return drop(where, f"names sheet {raw.get('sheet')!r}, which is not in the workbook")
    ws = book.worksheets[i - 1]
    where = f"{where} on '{ws.title}'"
    first, last = _int(raw.get("first_row")), _int(raw.get("last_row"))
    if first is None or last is None or not 1 <= first <= last <= ws.max_row:
        return drop(where, f"rows {raw.get('first_row')!r}-{raw.get('last_row')!r} are outside "
                           f"the sheet (1-{ws.max_row})")
    allowed = COLUMN_ROLES.get(section, _BASE_ROLES)
    seen, clash, cols = {}, set(), []
    for c in _entries(raw.get("columns"), "col"):
        idx, role, block = _col_index(c.get("col"), ws), c.get("role"), c.get("block", 1)
        if idx is None:
            drop(where, f"column {c.get('col')!r} is outside the sheet")
        elif role not in allowed:
            drop(where, f"column {c.get('col')}: unknown role {role!r}")
        elif block not in (1, 2) or isinstance(block, bool):
            drop(where, f"column {c.get('col')}: unknown block {block!r}")
        elif idx in seen and seen[idx] != (role, block):
            clash.add(idx)
        elif idx not in seen:
            seen[idx] = (role, block)
            cols.append(Column(idx, role, block))
    for idx in sorted(clash):           # one column, two answers: fail closed
        drop(where, f"column {get_column_letter(idx)} is named twice with different roles")
    cols = [c for c in cols if c.col not in clash]
    reg = Region(kind=section, sheet=ws.title, first_row=first, last_row=last, columns=cols,
                 title=" ".join(str(raw.get("title") or "").split()))
    need = ("caption", "gross_closing") if section == "fixed_assets" else \
        ("caption", "percent") if section == "shareholders" else ("caption", "cy")
    for b in reg.blocks() or [1]:
        for role in need:
            if not reg.cols(role, b):
                return drop(where, f"no {role.replace('_', ' ')} column"
                            + (f" in block {b}" if b > 1 else ""))
    hr = _int(raw.get("header_row"))
    if hr is not None and not 1 <= hr <= first:
        drop(where, f"header row {hr} is not above the first row {first}")
        hr = None
    reg.header_row = hr
    reg.unit = raw.get("unit") if raw.get("unit") in UNITS else "unknown"
    if raw.get("unit") not in (None, *UNITS):
        drop(where, f"unknown unit {raw.get('unit')!r}")
    for key in ("unit_cell", "title_cell"):
        if raw.get(key) is not None:
            ref = _cell_ref(raw.get(key), ws)
            if ref is None:
                drop(where, f"{key.replace('_', ' ')} {raw.get(key)!r} is outside the sheet")
            setattr(reg, key, ref)
    roles = ROW_ROLES.get(section, _OTHER_ROWS if section not in STATEMENT_KINDS.values() else ())
    for r in _entries(raw.get("rows"), "row"):
        row, role = _int(r.get("row")), r.get("role")
        # a block only means something on a side-by-side sheet
        block = r.get("block", 1) if len(reg.blocks()) > 1 else 1
        if row is None or not first <= row <= last:
            drop(where, f"row {r.get('row')!r} ({role}) is outside rows {first}-{last}")
        elif role not in roles:
            drop(where, f"row {row}: unknown role {role!r}")
        elif block not in reg.blocks():
            drop(where, f"row {row}: unknown block {block!r}")
        elif (row, role, block) not in reg.rows:
            reg.rows.append((row, role, block))
    # the year each column is for comes from its own heading, never the model
    top = hr or max(1, first - 4)
    by_role = {role: [y for b in reg.blocks() for c in reg.cols(role, b)
                      for y in _heading_years(ws, c, top, first - 1)] for role in ("cy", "py")}
    cy, py = (max(by_role[k]) if by_role[k] else None for k in ("cy", "py"))
    if cy and py and cy < py:           # headings say the model has them backwards
        for c in reg.columns:
            c.role = {"cy": "py", "py": "cy"}.get(c.role, c.role)
        cy, py = py, cy
        fix(where, f"current / previous year columns swapped: the headings date them {cy} and {py}")
    # the year the statement's own title rows name ('…year ended 31st March 2025')
    titled = [y for c in range(1, min(ws.max_column, 30) + 1)
              for y in _heading_years(ws, c, max(1, (hr or first) - 8), first - 1)]
    reg.years = {k: v for k, v in (("cy", cy), ("py", py), ("title", max(titled, default=None))) if v}
    return reg


def _validate(raw, book, layout):
    def drop(where, reason):
        layout.dropped.append({"where": where, "reason": reason})

    def fix(where, reason):
        layout.corrections.append({"where": where, "reason": reason})

    n = len(book.worksheets)
    for s in raw["sheets"]:
        i = _int(s.get("sheet")) if isinstance(s, dict) else None
        if i is None or not 1 <= i <= n:
            drop("sheet list", f"names sheet {s.get('sheet') if isinstance(s, dict) else s!r}, "
                               "which is not in the workbook")
        elif s.get("role") not in SHEET_ROLES:
            drop(f"sheet '{book.sheetnames[i - 1]}'", f"unknown role {s.get('role')!r}")
        else:
            of = _int(s.get("copy_of"))
            layout.sheets[book.sheetnames[i - 1]] = {
                "role": s["role"],
                "copy_of": book.sheetnames[of - 1] if of and 1 <= of <= n and of != i else None}
    copies = {t for t, s in layout.sheets.items() if s["role"] in ("older_year_copy", "scaled_copy")}
    found = {}
    for raw_s in raw["statements"]:
        if not isinstance(raw_s, dict) or raw_s.get("kind") not in STATEMENT_KINDS:
            drop("statement", f"unknown kind {raw_s.get('kind') if isinstance(raw_s, dict) else raw_s!r}")
            continue
        reg = _region(raw_s, STATEMENT_KINDS[raw_s["kind"]], book, drop, fix)
        if reg is not None:
            found.setdefault(reg.kind, []).append(reg)
    for section in STATEMENT_KINDS.values():
        regs = found.get(section) or []
        # one statement each: not a sheet flagged as a copy, then the latest
        # year its own headings show, then the order given
        regs.sort(key=lambda g: (g.sheet in copies, -(g.years.get("cy") or 0)))
        for extra in regs[1:]:
            drop(f"{section} on '{extra.sheet}'", "a second copy of the statement "
                 f"(kept the one on '{regs[0].sheet}')")
        if regs:
            layout.statements.append(regs[0])
    for raw_n in raw["notes"]:
        if not isinstance(raw_n, dict) or raw_n.get("kind") not in NOTE_KINDS:
            drop("note", f"unknown kind {raw_n.get('kind') if isinstance(raw_n, dict) else raw_n!r}")
            continue
        reg = _region(raw_n, raw_n["kind"], book, drop, fix)
        if reg is None:
            continue
        reg.statement = STATEMENT_KINDS.get(raw_n.get("statement"), "BS")
        row, st = _int(raw_n.get("statement_row")), layout.statement(reg.statement)
        if row is not None:
            if st is not None and st.first_row <= row <= st.last_row:
                reg.statement_row = row
            else:
                drop(f"{reg.kind} {reg.title} on '{reg.sheet}'",
                     f"statement row {row} is not inside the {reg.statement} statement")
        layout.notes.append(reg)


# ---- public entry ---------------------------------------------------------
def read_layout(xlsx_path: str, *, model: str = None, client=None, decide_fn=None) -> Layout:
    """Where the statements and note schedules are in a workbook.

    decide_fn : offline/test seam — callable(prompt) -> the tool input (the
                record_layout object) as a dict or JSON string. When given,
                the API is never touched.
    client    : an Anthropic client (optional; created lazily otherwise).
    """
    model = model or os.environ.get("XBRL_MATCHER_MODEL") or LAYOUT_MODEL
    layout = Layout(document=os.path.basename(xlsx_path), model=model,
                    usage={"calls": 0, "input_tokens": 0, "output_tokens": 0, "seconds": 0.0})
    sent, t0 = [], time.monotonic()

    def finish(status="ok", error=None):
        layout.status, layout.error = status, error
        layout.usage["seconds"] = round(time.monotonic() - t0, 2)
        layout.prompt_hash = hashlib.sha256(
            (model + "\n" + "\n\f\n".join(sent)).encode("utf-8")).hexdigest()
        return layout

    def ask(prompt):
        sent.append(prompt)
        layout.usage["calls"] += 1
        return _merge([decide_fn(prompt)]) if decide_fn is not None else \
            _ask(client, model, prompt, layout.usage)

    try:
        book = open_book(xlsx_path)
        views = _sheet_views(book)
        prompts = _prompts(views)
        if len(prompts) > _MAX_CALLS:
            raise ValueError(f"workbook needs {len(prompts)} prompts (limit {_MAX_CALLS})")
        raw = _merge([ask(p) for p in prompts])
        partial = {v.index for v in views if v.partial}
        closer = sorted({i for i in raw["look_closer"] if _int(i) in partial})
        if closer and len(sent) < _MAX_CALLS:       # a large sheet holds a statement
            more = _prompts([v for v in _sheet_views(book, full=closer) if v.index in closer])
            if len(more) <= _MAX_CALLS - len(sent):
                partial -= set(closer)              # now seen in full
            for p in more[:_MAX_CALLS - len(sent)]:
                extra = ask("(These sheets in full, as you asked: report what they hold.)\n\n" + p)
                for k in ("statements", "notes"):
                    raw[k] += extra[k]
                raw["sheets"] = [s for s in raw["sheets"] if not isinstance(s, dict)
                                 or s.get("sheet") not in closer] + extra["sheets"]
        layout.partial_sheets = [book.sheetnames[i - 1] for i in sorted(partial)]
        _validate(raw, book, layout)
    except Exception as e:              # timeout / rate limit / bad answer:
        error = " ".join(str(x) for x in (                # never crash a filing
            type(e).__name__, getattr(e, "status_code", ""), str(e)[:200]) if x != "")
        logging.getLogger(__name__).warning(
            "AI layout pass failed for %s (%s) — no layout", layout.document, error)
        layout.statements, layout.notes, layout.sheets = [], [], {}
        return finish("failed", error)
    return finish()
