"""
Reading the reports — the directors' report, the auditor's report and the
sign-off block under the balance sheet — for the details the profile asks for
(directors, the auditor, signing and meeting dates, the CARO clauses).

Division of labour, as everywhere in this tool:

    lines   = read_docx(path, doc) / read_signoff(xlsx, sheet)   code: text + location
    tokens  = find_tokens(lines, facets)       code: every identifier and date, by pattern
    units   = caro_units(lines)                code: the CARO annexure cut by its numbering
    reading = assign(lines, tokens, units, spec)   ONE model call: which is whose, BY INDEX
    reading = by_pattern(lines, tokens, spec)      no model: only what stands alone

The model sees the text with EVERY identifier and date replaced by a tag and
every other number — in digits or in words — by '#', and answers through a
tool whose every value is an
integer: a line number, a tag number, an index into a list we gave it. Code
maps each back and drops — with a recorded reason — anything out of range,
of the wrong kind, failing the field's own format check, not printed beside
the person it is given to, or outside the dates a signature of this year can
carry. A name is cut out of the document line the model points at; no text
the model writes is ever used. Nothing here knows a profile field or an XBRL
element: the caller's `spec` (app/report_reading.py) says what to ask for.

Never raises for a model failure: assign() returns status "failed".
"""

import os
import re
import json
import hashlib
import logging
import datetime
from dataclasses import dataclass, asdict

from matcher.statement_map import FIGURE

READ_MODEL = "claude-fable-5-2"           # default; env XBRL_MATCHER_MODEL overrides
_TIMEOUT = 240.0                          # one call per filing, off the request thread
_MAX_TOKENS = 8000                        # the answer is indices only; truncated = failed
DOCS = {"directors_report": "Directors' report", "auditors_report": "Auditor's report",
        "financials": "Balance sheet sign-off"}
POINTABLE = ("DIN", "PAN", "FRN", "MEMBERSHIP", "DATE")


@dataclass
class Line:
    doc: str                        # a DOCS key
    where: str                      # "paragraph 41" | "table 3, row 2, cell 1" | "BS!C58"
    text: str                       # as printed (spaces folded, tabs kept)
    pos: tuple                      # ("p", n) | ("t", table, row, cell, n) | ("x", row, col)
    num: tuple = None               # a Word-numbered paragraph's (list id, level)


@dataclass
class Token:
    kind: str                       # POINTABLE, or UDIN | CIN | EMAIL | CODE | FIGURE
    value: str                      # normalised: ISO date, upper-case id, zero-padded DIN
    line: int                       # index into the lines
    start: int
    end: int


# ---- the documents as located lines ----------------------------------------
def _fold(text) -> str:
    return "\t".join(" ".join(part.split()) for part in str(text).split("\t")).strip()


def read_docx(path: str, doc: str) -> list:
    """Every non-empty paragraph and table-cell paragraph of a .docx, in the
    document's own order. ponytail: tables nested inside a cell and numbering
    that comes from a paragraph STYLE (not the paragraph itself) are not read."""
    from docx import Document          # lazy, like extraction/docx_text.py
    from docx.table import Table
    lines, p, t = [], 0, 0

    def num_of(par):
        ppr = par._p.pPr
        npr = ppr.numPr if ppr is not None else None
        if npr is None or npr.numId is None:
            return None
        return (npr.numId.val, npr.ilvl.val if npr.ilvl is not None else 0)

    for item in Document(path).iter_inner_content():
        if isinstance(item, Table):
            t += 1
            for r, row in enumerate(item.rows, start=1):
                seen, c = set(), 0
                for cell in row.cells:             # a merged cell repeats: read it once
                    if id(cell._tc) in seen:
                        continue
                    seen.add(id(cell._tc))
                    c += 1
                    for n, par in enumerate(cell.paragraphs):
                        text = _fold(par.text)
                        if text:
                            lines.append(Line(doc, f"table {t}, row {r}, cell {c}", text,
                                              ("t", t, r, c, n)))
        else:
            p += 1
            text = _fold(item.text)
            if text:
                lines.append(Line(doc, f"paragraph {p}", text, ("p", p), num_of(item)))
    return lines


_SIGNOFF = re.compile(r"as per (?:our|my)\b.{0,40}\breport|on behalf of the board|"
                      r"for and on behalf", re.I)
_SIGNOFF_ROWS = 20


def read_signoff(xlsx_path: str, sheet: str, after_row: int = 0) -> list:
    """The sign-off block under a statement: the cells of the _SIGNOFF_ROWS
    rows from the first "As per our report of even date" / "For and on behalf
    of the Board" below `after_row`. [] when the sheet has none. A date cell
    reads as its ISO date, a whole number of 5-8 digits (a DIN or membership
    number typed as a number) as its digits; other figures are not read."""
    from extraction.grid import open_book
    from openpyxl.utils import get_column_letter
    book = open_book(xlsx_path)
    if sheet not in book.sheetnames:
        return []
    grid = book[sheet].load()
    top = min((r for (r, _), cell in grid.items() if r > after_row
               and isinstance(cell.value, str) and _SIGNOFF.search(cell.value)), default=None)
    if top is None:
        return []
    lines = []
    for (r, c), cell in sorted(grid.items()):
        if not top <= r < top + _SIGNOFF_ROWS:
            continue
        v = cell.value
        if isinstance(v, (datetime.datetime, datetime.date)):
            text = (v.date() if isinstance(v, datetime.datetime) else v).isoformat()
        elif isinstance(v, str):
            text = _fold(v)
        elif isinstance(v, (int, float)) and not isinstance(v, bool) \
                and float(v).is_integer() and 10 ** 4 <= v < 10 ** 8:
            text = str(int(v))
        else:
            continue
        if text:
            lines.append(Line("financials", f"{sheet.strip()}!{get_column_letter(c)}{r}",
                              text, ("x", r, c)))
    return lines


# ---- identifiers and dates, by pattern -------------------------------------
_MON = ("jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
        "sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?")
_MONTH = {m: i for i, m in enumerate(
    "jan feb mar apr may jun jul aug sep oct nov dec".split(), start=1)}
_ORD = r"(?:\s*(?:st|nd|rd|th)\b)?"
_DATES = (      # (pattern, order of its groups as day/month/year)
    (re.compile(r"(?<![\d/.-])(\d{4})-(\d{2})-(\d{2})(?![\d-])"), "ymd"),
    (re.compile(rf"(?<!\d)(\d{{1,2}}){_ORD}\s*(?:day\s+of\s+)?[\s,.-]*\b({_MON})\b\.?"
                rf"[\s,.-]*(\d{{4}})(?!\d)", re.I), "dmy"),
    (re.compile(rf"\b({_MON})\b\.?\s*(\d{{1,2}}){_ORD}\s*,?\s*(\d{{4}})(?!\d)", re.I), "mdy"),
    (re.compile(r"(?<![\d/.-])(\d{1,2})\s?[./-]\s?(\d{1,2})\s?[./-]\s?(\d{4}|\d{2})"
                r"(?![\d/-]|\.\d)"), "dmy"),
)
# formats the taxonomy does not give (it has facets for DIN and PAN only):
# the ICAI firm registration number (six digits and the region letter, an LLP's
# with its suffix), a membership number after its label, the 18-character UDIN
_PLAIN = (
    ("CIN", re.compile(r"(?<![A-Za-z0-9])[LU]\d{5}[A-Z]{2}\d{4}[A-Z]{3}\d{6}(?![A-Za-z0-9])")),
    ("UDIN", re.compile(r"(?<![A-Za-z0-9])\d{8}(?=[A-Z0-9]*[A-Z])[A-Z0-9]{10}(?![A-Za-z0-9])")),
    ("EMAIL", re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")),
)
_FRN = re.compile(r"(?<![A-Za-z0-9])(\d{6}[NSEWC](?:\s?/\s?[NSEWC]-?\d{5,6})?)(?![A-Za-z0-9])")
_MEMBERSHIP = re.compile(r"(?:\bmembership|\bmem\.|\bM\.?)\s*(?:no\b|number\b|num\b)?"
                         r"[^0-9A-Za-z]{0,6}(\d{5,6})(?!\d)", re.I)
_MEMBERSHIP_WORD = re.compile(r"membership|\bmem\.|\bM\.?\s*no\b", re.I)
_DIN_LABEL = re.compile(r"\bDIN\b[^0-9A-Za-z]{0,6}(\d{7})(?![0-9A-Za-z])")
# anything else that mixes letters with three or more digits (a GSTIN, an SRN,
# an account number): never shown, never offered
_CODE = re.compile(r"(?<![A-Za-z0-9])(?=[A-Za-z0-9]*[A-Za-z])(?=(?:[A-Za-z]*\d){3})"
                   r"[A-Za-z0-9]+(?![A-Za-z0-9])")


def parse_date(match, order):
    """ISO date of a _DATES match, or None when it is not a calendar date.
    Day first, as Indian reports write it; month first only when the day-first
    reading is impossible (09/30/2025). A two-digit year is 20yy."""
    g = dict(zip(order, match.groups()))
    try:
        d, y = int(g["d"]), int(g["y"])
        m = int(g["m"]) if g["m"].isdigit() else _MONTH[g["m"][:3].lower()]
        if g["m"].isdigit() and m > 12 >= d:
            d, m = m, d
        return datetime.date(y + 2000 if y < 100 else y, m, d).isoformat() \
            if 1900 <= (y + 2000 if y < 100 else y) <= 2100 else None
    except (ValueError, KeyError):
        return None


def find_tokens(lines: list, facets: dict) -> list:
    """Every identifier, date, e-mail and figure in the lines, each with its
    place. facets = {"DIN": [...], "PAN": [...]}: the taxonomy's own pattern
    facets for those two (the caller reads them from taxonomy.db). A DIN
    printed after its label with seven digits has lost its leading zero and
    is read with it. Where two readings overlap the more specific wins."""
    shaped = [(k, re.compile(rf"(?<![A-Za-z0-9])(?:{'|'.join(facets[k])})(?![A-Za-z0-9])"))
              for k in ("PAN", "DIN") if facets.get(k)]
    out = []
    for n, line in enumerate(lines):
        found, s = [], line.text            # (start, end, kind, value), best first
        for kind, rx in _PLAIN:
            found += [(m.start(), m.end(), kind, m.group().upper()) for m in rx.finditer(s)]
        for rx, order in _DATES:
            for m in rx.finditer(s):
                iso = parse_date(m, order)
                if iso:
                    found.append((m.start(), m.end(), "DATE", iso))
        found += [(m.start(1), m.end(1), "FRN", re.sub(r"\s", "", m.group(1)))
                  for m in _FRN.finditer(s)]
        found += [(m.start(1), m.end(1), "MEMBERSHIP", m.group(1))
                  for m in _MEMBERSHIP.finditer(s) if _MEMBERSHIP_WORD.search(m.group())]
        if any(k == "DIN" for k, _ in shaped):
            found += [(m.start(1), m.end(1), "DIN", "0" + m.group(1))
                      for m in _DIN_LABEL.finditer(s)]
        for kind, rx in shaped:
            found += [(m.start(), m.end(), kind, m.group().upper()) for m in rx.finditer(s)]
        found += [(m.start(), m.end(), "CODE", "") for m in _CODE.finditer(s)]
        found += [(m.start(), m.end(), "FIGURE", "") for m in FIGURE.finditer(s)]
        taken = []
        for a, b, kind, value in found:     # in priority order: first claim keeps the span
            if all(b <= x or a >= y for x, y, _, _ in taken):
                taken.append((a, b, kind, value))
        out += [Token(kind, value, n, a, b) for a, b, kind, value in sorted(taken)]
    return out


# What the token patterns do not catch must not reach the model either: a
# figure of one or two digits ("Rs 5 per share"), a number split by spaces, a
# day and month without a year, an amount or a day written in words.
_ORDINAL = (r"(?:(?:twenty|thirty)[\s-]?)?(?:first|second|third|fourth|fifth|sixth|seventh|"
            r"eighth|ninth)|tenth|eleventh|twelfth|(?:thir|four|fif|six|seven|eigh|nine)teenth|"
            r"twentieth|thirtieth")
_DAY_MONTH = re.compile(
    rf"(?<![A-Za-z0-9])(?:\d{{1,2}}{_ORD}|(?:{_ORDINAL})\b)\s*(?:day\s+of\s+)?[\s,.-]*"
    rf"\b(?:{_MON})\b\.?|\b(?:{_MON})\b\.?\s*\d{{1,2}}{_ORD}(?!\d)", re.I)
_NUMBER = ("zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|"
           "fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|fou?rty|fifty|"
           "sixty|seventy|eighty|ninety|hundreds?|thousands?|lakhs?|lacs?|crores?|millions?|"
           "billions?")
# ponytail: every number word goes, a count too ("one director" -> "# director");
# nothing is read back from the masked text, so over-masking costs nothing
_IN_WORDS = re.compile(rf"\b(?:{_NUMBER})\b(?:[\s,-]+(?:and\s+)?(?:{_NUMBER})\b)*", re.I)


def _scrub(text: str) -> str:
    """The text between two tags with every number taken out of it."""
    text = _IN_WORDS.sub("#", _DAY_MONTH.sub("#", text))
    return re.sub(r"\d+", "#", text)


def masked(lines: list, tokens: list) -> list:
    """Each line as the model sees it: an identifier it may point at is
    ⟦IDn⟧, a date ⟦DATEn⟧ (n = the token's index), a UDIN / CIN / e-mail /
    other code its bare tag, a figure '#'. Outside the tags NO digit is left
    at all, and no day-and-month or number written in words (_scrub)."""
    by_line = {}
    for n, t in enumerate(tokens):
        by_line.setdefault(t.line, []).append((n, t))
    out = []
    for i, line in enumerate(lines):
        parts, at = [], 0
        for n, t in sorted(by_line.get(i, []), key=lambda nt: nt[1].start):
            tag = "#" if t.kind == "FIGURE" else \
                f"⟦DATE{n}⟧" if t.kind == "DATE" else \
                f"⟦ID{n}⟧" if t.kind in POINTABLE else f"⟦{t.kind}⟧"
            parts += [_scrub(line.text[at:t.start]), tag]
            at = t.end
        out.append("".join(parts) + _scrub(line.text[at:]))
    return out


# ---- the CARO annexure, cut by its numbering -------------------------------
_ANNEXURE = re.compile(r"^\W{0,3}annexure\b", re.I)
# "(i)", "(xvi)", "i)", or a bare capital numeral set off by a tab or two
# spaces ("VII<tab>a.") — never the pronoun "I" of a sentence
_CLAUSE = re.compile(r"^(?:\(\s*[ivx]{1,6}\s*\)|[ivx]{1,6}\)|[IVX]{1,6}[.)]?(?=\s*\t|\s{2,}))",
                     re.I)
_SUB = re.compile(r"^\(?[a-h]\)|^[a-h]\.\s", re.I)
_ENDS = re.compile(r"^(?:for\b|note\s*:|place\b|dated?\b|chartered accountants)", re.I)
_MIN_CLAUSES = 10


def caro_units(lines: list) -> list:
    """The clause texts of the CARO annexure as (first line, last line) index
    pairs, in order: every numbered clause whole, then — inside a clause with
    lettered parts — each part. Clauses are found by their numbering alone: a
    typed roman numeral at the start of a paragraph, or a paragraph Word
    numbers at the annexure's top list level. The annexure is the "Annexure…"
    section of the auditor's report with the most such clauses; fewer than
    _MIN_CLAUSES and nothing is cut (an offer withheld, not a guess)."""
    idx = [i for i, l in enumerate(lines) if l.doc == "auditors_report"]
    heads = [i for i in idx if _ANNEXURE.match(lines[i].text) and lines[i].pos[0] == "p"]
    best = []
    for k, head in enumerate(heads):
        stop = heads[k + 1] if k + 1 < len(heads) else idx[-1] + 1
        body = [i for i in idx if head < i < stop]
        top = next((lines[i].num for i in body if lines[i].num), None)
        starts = [i for i in body if lines[i].pos[0] == "p"
                  and (_CLAUSE.match(lines[i].text) or (top and lines[i].num == top))]
        if len(starts) > len(best):
            end = next((i for i in body if i > starts[-1] and _ENDS.match(lines[i].text)), stop)
            best = [(a, b - 1) for a, b in zip(starts, starts[1:] + [end])]
    if len(best) < _MIN_CLAUSES:
        return []
    units = list(best)
    for a, b in best:
        subs = [i for i in range(a, b + 1) if lines[i].pos[0] == "p" and (
            _SUB.match(_CLAUSE.sub("", lines[i].text).lstrip())
            or (i > a and lines[i].num is not None))]
        if len(subs) >= 2:
            units += [(x, y - 1) for x, y in zip(subs, subs[1:] + [b + 1])]
    return units


# ---- a name, cut out of the line that holds it -----------------------------
_TITLE = re.compile(r"^(?:for and on behalf of|for|m/s|messrs|mrs|mr|ms|miss|dr|shri|smt|sri|"
                    r"prof|c\.\s?a|ca|c\.\s?s|cs)(?:\.\s*|,\s*|\s+|$)", re.I)
_ROLE = re.compile(r"\b(?:director|chairman|chairperson|secretary|partner|proprietor|"
                   r"proprietrix|chartered|accountants?|auditors?|din|membership|signatory|"
                   r"manager|officer|address|place|dated?|udin|firm|regn|registration|name|"
                   r"designation|behalf|board|report|sd)\b", re.I)
_NAME = re.compile(r"[A-Za-z][A-Za-z.&'’ -]*")


def name_in(text: str, spans=()):
    """The one name a line holds, as printed, or None. The line is cut at its
    tags (`spans`), brackets, tabs, colons, commas and dashes; a leading
    "For" / "M/s" / "Mr." is taken off each piece; a piece naming a role
    ("Managing Director", "Chartered Accountants") is not a name. Exactly one
    piece of one to seven words must remain — a sentence, or a line holding
    two names, gives None."""
    s = text
    for a, b in sorted(spans, reverse=True):
        s = s[:a] + "|" + s[b:]
    s = re.sub(r"\([^)]*\)|\[[^\]]*\]", "|", s)
    names = []
    for piece in re.split(r"[|\t:;,()\[\]]|\s[-–—]\s", s):
        piece = piece.strip(" .-–—'\"“”")
        while True:
            cut = _TITLE.sub("", piece, count=1).strip(" .-–—'\"“”")
            if cut == piece:
                break
            piece = cut
        words = piece.split()
        if (_NAME.fullmatch(piece) and 1 <= len(words) <= 7 and not _ROLE.search(piece)
                and any(len(w.strip(".")) > 1 for w in words)):
            names.append(piece)
    return names[0] if len(names) == 1 else None


def norm(text) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", str(text).lower().replace("&", " and ")).split())


def mentions(lines: list, text: str) -> list:
    """Indices of the lines that print `text` (whole words, any case)."""
    want = f" {norm(text)} "
    return [i for i, l in enumerate(lines) if want.strip() and want in f" {norm(l.text)} "]


def distance(lines: list, i: int, j: int, reach: int = 4):
    """How far apart two lines are printed, or None when they are not beside
    each other. In one table cell: next to nothing; in one table row: half a
    step; down one column of a table or sheet: the rows between (a sheet
    allows the next column too); otherwise the lines between, up to `reach`.
    Two cells of a table or sheet in different rows AND columns are apart."""
    a, b = lines[i], lines[j]
    if a.doc != b.doc:
        return None
    if i == j:
        return 0
    pa, pb = a.pos, b.pos
    if pa[0] == pb[0] == "t" and pa[1] == pb[1]:
        if pa[2:4] == pb[2:4]:
            return 0.1 * abs(pa[4] - pb[4])
        if pa[2] == pb[2]:
            return 0.5
        return abs(pa[2] - pb[2]) if pa[3] == pb[3] and abs(pa[2] - pb[2]) <= reach else None
    if pa[0] == pb[0] == "x":
        rows, cols = abs(pa[1] - pb[1]), abs(pa[2] - pb[2])
        return rows + 0.5 * cols if cols <= 1 and rows <= reach + 2 else None
    return abs(i - j) if abs(i - j) <= reach else None


# a number's label is not a name, though name_in — made to cut a name out of
# the line the model points at — lets it through ("FRN: 123456W", "M. No.")
_LABEL = re.compile(r"(?:\b(?:icai|icsi|frn|mrn|m|mem|reg|cp|cop|pan|cin|gstin|tan|acs|fcs|aca|"
                    r"fca|nos?|number|mob|mobile|tel|phone|e-?mail|pin)\b[\s.]*)+", re.I)


def name_lines(lines: list, tokens: list) -> set:
    """The index of every line that holds one name — whoever is listed in the
    model's answer. A line that is only a number's label is not one."""
    spans = {}
    for t in tokens:
        spans.setdefault(t.line, []).append((t.start, t.end))
    found = ((i, name_in(l.text, spans.get(i, ()))) for i, l in enumerate(lines))
    return {i for i, name in found if name and not _LABEL.fullmatch(name)}


def _cell(line) -> tuple:
    """(table or None for a sheet, row, column) of a table or sheet line."""
    p = line.pos
    return (p[1], p[2], p[3]) if p[0] == "t" else (None, p[1], p[2])


def owner(lines: list, names: set, p: int, reach: int = 4):
    """The name line the identifier printed on line p belongs to, or None.
    `names`: name_lines() — every name in the documents, not only those the
    model chose to list, so a person it left out still owns their number.

    On the line itself, that name. In a table or sheet, the one name of its
    row. Otherwise the nearest name ABOVE it — in its cell, its column (a
    sheet: or the column to its left, a label beside its value) or its run of
    paragraphs: sign-offs are name / designation / number blocks, and a number
    is never the next block's, however few lines away that name is. A row of
    two names, a row and a column naming different people, a name further
    than `reach` (distance): None."""
    if p in names:
        return p
    me = lines[p]
    if me.pos[0] == "p":
        up = next((i for i in range(p - 1, -1, -1) if i in names and lines[i].doc == me.doc), None)
        found = {up} if up is not None and lines[up].pos[0] == "p" else set()
    else:
        g, r, c = _cell(me)
        grid = {i: _cell(lines[i])[1:] for i in names if lines[i].doc == me.doc
                and lines[i].pos[0] == me.pos[0] and _cell(lines[i])[0] == g}
        if (r, c) in grid.values():         # the paragraphs of one cell: a block of its own
            found = {max((i for i, rc in grid.items() if rc == (r, c) and i < p), default=None)}
        else:
            found = {i for i, rc in grid.items() if rc[0] == r}
            if len(found) > 1:
                return None
            for col in (c, c - 1) if me.pos[0] == "x" else (c,):
                up = [i for i, rc in grid.items() if rc[1] == col and rc[0] < r]
                if up:
                    found.add(max(up, key=lambda i: (grid[i][0], i)))
                    break
    found.discard(None)
    if len(found) != 1:
        return None
    (o,) = found
    return o if distance(lines, o, p, reach) is not None else None


# ---- what to ask for: the caller's spec ------------------------------------
# spec = {
#   "sections": [{"source", "title", "fields": [field, ...]}],   first field = the row's name
#   "dates":    [{"element", "label"}],                           dated details
#   "caro":     {"clauses": [{"element", "label"}], "options": [(member, label)]} | None,
#   "window":   (iso, iso)      a signature of this year falls inside it
# }
# field = {"field", "label", "ask": "line" | "id" | "date" | "option", and
#   id:     "check": value -> cleaned value or None; "kind": the token kind when
#           the field has no format of its own; "near": the name field it is printed beside
#   date:   "docs": the documents its date may come from; "even": True when it
#           must be a date of the balance-sheet sign-off if that block has one
#   option: "options": [...]; "printed": True when its words must stand beside the name
#   any:    "alone": True when by_pattern may offer it standing alone}
def _fields(sec, ask):
    return [f for f in sec["fields"] if f["ask"] == ask]


def tool_for(spec: dict) -> dict:
    """The answer's schema: integers and nulls only, one array per section."""
    index = {"type": ["integer", "null"]}
    props = {sec["source"]: {"type": "array", "items": {
        "type": "object", "additionalProperties": False,
        "properties": {f["field"]: index for f in sec["fields"]},
        "required": [f["field"] for f in sec["fields"]]}} for sec in spec["sections"]}
    props["dates"] = {"type": "array", "items": {
        "type": "object", "additionalProperties": False,
        "properties": {"field": {"type": "integer"}, "date": index},
        "required": ["field", "date"]}}
    props["caro"] = {"type": "array", "items": {
        "type": "object", "additionalProperties": False,
        "properties": {"clause": {"type": "integer"}, "text": index, "remark": index},
        "required": ["clause", "text", "remark"]}}
    return {"name": "record_reading",
            "description": "Record which line and which tag belongs to whom, by number only.",
            "input_schema": {"type": "object", "additionalProperties": False,
                             "properties": props, "required": list(props)}}


_SYSTEM = (
    "You are an Indian Company Secretary preparing a company's MCA AOC-4 XBRL filing. You are "
    "given this year's directors' report, auditor's report and the sign-off block under the "
    "balance sheet, one numbered line at a time (L0, L1, …). Every identifier has been replaced "
    "by a tag ⟦IDn⟧ and every date by ⟦DATEn⟧; figures are '#'. Say which line and which tag "
    "belongs to whom — ONLY by number — by calling record_reading once. Rules:\n"
    "- A name is given as the L number of a line that holds that name and little else: a "
    "signature block or a table cell, never a sentence.\n"
    "- An identifier or a date is given as the n of its tag ⟦IDn⟧ / ⟦DATEn⟧; a choice as its "
    "index in the list shown for it.\n"
    "- One entry per person: every director and key managerial person the documents show in "
    "office, and the statutory auditor who signs this year's audit report. An identifier goes "
    "to the person it is printed with.\n"
    "- A signing date goes ONLY to a person who signs that document: the date the directors' "
    "report is signed (at its end, not the AGM notice) to the directors named in ITS sign-off; "
    "the date in the balance-sheet sign-off to those who sign THERE. The auditor's report date "
    "is the date in the auditor's report's own signature block.\n"
    "- CARO: for each clause listed, the index of the clause text that reports on it and the "
    "index of the remark the auditor's words amount to; null for both when the annexure does "
    "not report on it.\n"
    "- Give null wherever the documents do not say. Never guess.")


def render(lines: list, tokens: list, units: list, spec: dict) -> str:
    """The prompt: the lists the answer indexes into, then every line, masked."""
    out = []
    for sec in spec["sections"]:
        for f in _fields(sec, "option"):
            out += [f"{sec['title']} — {f['label']} ({sec['source']}[].{f['field']}):"] + \
                   [f"[{i}] {o}" for i, o in enumerate(f["options"])] + [""]
    if spec.get("dates"):
        out += ["Dated details (dates[].field):"] + \
               [f"[{i}] {d['label']}" for i, d in enumerate(spec["dates"])] + [""]
    caro = spec.get("caro")
    if caro and units:
        out += ["CARO clauses to report (caro[].clause):"] + \
               [f"[{i}] {c['label']}" for i, c in enumerate(caro["clauses"])] + [""]
        out += ["Auditor's remark (caro[].remark):"] + \
               [f"[{i}] {label}" for i, (_, label) in enumerate(caro["options"])] + [""]
        out += ["CARO clause texts, as the annexure numbers them (caro[].text):"] + \
               [f"[{i}] L{a}" + (f" to L{b}" if b > a else "") for i, (a, b) in enumerate(units)] + [""]
    doc = None
    for i, (line, text) in enumerate(zip(lines, masked(lines, tokens))):
        if line.doc != doc:
            doc = line.doc
            out += ["", f"== {DOCS[doc]} =="]
        out.append(f"L{i} [{line.where}] {text}")
    return "\n".join(out)


def _ask(client, model: str, prompt: str, tool: dict, usage: dict) -> dict:
    if client is None:
        import anthropic                # lazy: module imports without the SDK
        client = anthropic.Anthropic(timeout=_TIMEOUT, max_retries=0)
    # tool_choice auto, as matcher/statement_map.py: newer models reject a forced tool
    msg = client.messages.create(
        model=model, max_tokens=_MAX_TOKENS, system=_SYSTEM, tools=[tool],
        tool_choice={"type": "auto"}, messages=[{"role": "user", "content": prompt}])
    u = getattr(msg, "usage", None)
    usage["input_tokens"] = getattr(u, "input_tokens", 0) or 0
    usage["output_tokens"] = getattr(u, "output_tokens", 0) or 0
    if getattr(msg, "stop_reason", None) == "max_tokens":
        raise ValueError("answer truncated at max_tokens")
    calls = [b.input for b in getattr(msg, "content", None) or []
             if getattr(b, "type", None) == "tool_use" and isinstance(b.input, dict)]
    if not calls:
        raise ValueError("no tool call")
    return calls[0]


# ---- index -> value, or dropped with a reason ------------------------------
def _is_index(v, n) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and 0 <= v < n


def _source(lines, i) -> dict:
    return {"doc": lines[i].doc, "where": lines[i].where, "line": lines[i].text}


def _in_window(iso, spec) -> bool:
    lo, hi = spec["window"]
    return lo <= iso <= hi


def _apply(raw, lines, tokens, units, spec) -> dict:
    """The model's indices mapped back. Returns {"rows", "disclosures",
    "caro", "dropped"}; every refusal is in "dropped" as {"what", "reason"}."""
    if isinstance(raw, str):
        raw = json.loads(raw)
    if not isinstance(raw, dict):
        raise ValueError("malformed answer")
    dropped = []
    drop = lambda what, reason: dropped.append({"what": what, "reason": reason})
    spans = {}
    for t in tokens:
        spans.setdefault(t.line, []).append((t.start, t.end))
    sheet_dates = {t.value for t in tokens if t.kind == "DATE"
                   and lines[t.line].doc == "financials" and _in_window(t.value, spec)}
    names = name_lines(lines, tokens)     # all of them: an identifier is weighed against each
    udin = {t.value[2:8] for t in tokens if t.kind == "UDIN"}
    signoffs = _signoff_dates(lines, tokens)
    out = {"rows": {}, "disclosures": {}, "caro": {}, "dropped": dropped}
    signed = set()

    for sec in spec["sections"]:
        first, rows = sec["fields"][0]["field"], []
        answers = raw.get(sec["source"])
        for n, ans in enumerate(answers if isinstance(answers, list) else []):
            if not isinstance(ans, dict):
                continue
            what = f"{sec['source']}[{n}]"
            row = {"values": {}, "sources": {}, "_ans": ans, "_what": what, "_names": {}}
            for f in _fields(sec, "line"):
                i = ans.get(f["field"])
                if i is None:
                    continue
                if not _is_index(i, len(lines)):
                    drop(f"{what}.{f['field']}", "line number out of range")
                    continue
                name = name_in(lines[i].text, spans.get(i, ()))
                if name is None:
                    drop(f"{what}.{f['field']}", "the line does not hold one name")
                    continue
                row["values"][f["field"]], row["sources"][f["field"]] = name, _source(lines, i)
                row["_names"][f["field"]] = sorted(set(mentions(lines, name)) | {i})
            if first not in row["values"]:
                if any(v is not None for v in ans.values()):
                    drop(what, "no name: the row is not offered")
                continue
            if any(norm(r["values"][first]) == norm(row["values"][first]) for r in rows):
                drop(what, "the same name twice")
                continue
            rows.append(row)

        for row in rows:
            ans, what = row["_ans"], row["_what"]
            for f in _fields(sec, "id"):
                i = ans.get(f["field"])
                if i is None:
                    continue
                tag = f"{what}.{f['field']}"
                if not _is_index(i, len(tokens)):
                    drop(tag, "tag number out of range")
                    continue
                tok = tokens[i]
                if tok.kind not in POINTABLE or tok.kind == "DATE" \
                        or (f.get("kind") and tok.kind != f["kind"]):
                    drop(tag, f"wrong kind of tag ({tok.kind.lower()})")
                    continue
                value = f["check"](tok.value) if f.get("check") else tok.value
                if value is None:
                    drop(tag, "not in the format the taxonomy gives this field")
                    continue
                if f.get("kind") == "MEMBERSHIP" and udin and tok.value not in udin:
                    # a UDIN carries its signatory's membership number: any
                    # other one in the documents is somebody else's
                    drop(tag, "not the membership number the UDIN carries")
                    continue
                # somewhere it is printed, it belongs to one of THIS row's name
                # lines — being closer to it than to the others the model listed
                # is not enough. Any of the row's names: an auditor's entry is
                # the firm AND its signing partner, and a registration number
                # printed under the partner's name is still that auditor's.
                mine = {o for found in row["_names"].values() for o in found}
                places = [t.line for t in tokens if (t.kind, t.value) == (tok.kind, tok.value)]
                if not any(owner(lines, names, p) in mine for p in places):
                    drop(tag, "not printed beside that name (or it is under another's)")
                    continue
                row["values"][f["field"]], row["sources"][f["field"]] = value, _source(lines, tok.line)
            for f in _fields(sec, "option"):
                i = ans.get(f["field"])
                if i is None:
                    continue
                tag = f"{what}.{f['field']}"
                if not _is_index(i, len(f["options"])):
                    drop(tag, "choice out of range")
                    continue
                at = None
                if f.get("printed"):
                    around = [j for j in range(len(lines)) if any(
                        distance(lines, o, j, 2) is not None
                        for names in row["_names"].values() for o in names)]
                    said = lambda o: [j for j in around
                                      if f" {norm(o)} " in f" {norm(lines[j].text)} "]
                    at = said(f["options"][i])
                    longer = [o for o in f["options"] if o != f["options"][i]
                              and f" {norm(f['options'][i])} " in f" {norm(o)} " and said(o)]
                    if not at or longer:
                        drop(tag, "not what is printed beside the name")
                        continue
                    if any(o != f["options"][i] and f" {norm(f['options'][i])} " in f" {norm(o)} "
                           for o in f["options"]):
                        # reports write the bare word of every kind of it
                        # ("Director" of an additional or whole-time director)
                        drop(tag, "too general a word to tell which of the choices it is")
                        continue
                row["values"][f["field"]] = f["options"][i]
                if at:
                    row["sources"][f["field"]] = _source(lines, at[0])
            for f in _fields(sec, "date"):
                i = ans.get(f["field"])
                if i is None:
                    continue
                tag = f"{what}.{f['field']}"
                if not _is_index(i, len(tokens)):
                    drop(tag, "tag number out of range")
                    continue
                tok = tokens[i]
                if tok.kind != "DATE":
                    drop(tag, f"wrong kind of tag ({tok.kind.lower()})")
                elif not _in_window(tok.value, spec):
                    drop(tag, "not a date this year's report can be signed on")
                elif f.get("docs") and lines[tok.line].doc not in f["docs"]:
                    drop(tag, "the date is not in the document this field is signed in")
                elif i not in signoffs:
                    # a board-meeting date in the body, near the directors' table
                    drop(tag, "the date is not in a sign-off block")
                elif not any(lines[o].doc == lines[tok.line].doc
                             and (lines[o].doc == "financials" or abs(o - tok.line) <= 15)
                             for names in row["_names"].values() for o in names):
                    drop(tag, "the person is not named in that sign-off")
                elif f.get("even") and sheet_dates and tok.value not in sheet_dates:
                    drop(tag, "the balance-sheet sign-off carries a different date")
                else:
                    row["values"][f["field"]] = tok.value
                    row["sources"][f["field"]] = _source(lines, tok.line)
                    signed.add(tok.value)
        # one identifier, one person
        for f in _fields(sec, "id"):
            seen = {}
            for row in rows:
                seen.setdefault(row["values"].get(f["field"]), []).append(row)
            for value, same in seen.items():
                if value is not None and len(same) > 1:
                    for row in same:
                        del row["values"][f["field"]], row["sources"][f["field"]]
                        drop(f"{row['_what']}.{f['field']}", "given to two people")
        out["rows"][sec["source"]] = [{"values": r["values"], "sources": r["sources"]}
                                      for r in rows]

    seen = {}
    for ans in raw.get("dates") if isinstance(raw.get("dates"), list) else []:
        if isinstance(ans, dict) and _is_index(ans.get("field"), len(spec.get("dates") or [])):
            seen.setdefault(ans["field"], []).append(ans.get("date"))
    for k, picks in seen.items():
        el, i = spec["dates"][k]["element"], picks[0]
        if i is None and len(picks) == 1:
            continue
        if len(set(picks)) > 1 or not _is_index(i, len(tokens)):
            drop(f"dates.{el}", "tag number out of range or answered twice")
        elif tokens[i].kind != "DATE":
            drop(f"dates.{el}", f"wrong kind of tag ({tokens[i].kind.lower()})")
        elif not _in_window(tokens[i].value, spec):
            drop(f"dates.{el}", "not a date this year's report can be signed on")
        elif tokens[i].value not in signed:
            drop(f"dates.{el}", "not a date anyone signed on")
        else:
            out["disclosures"][el] = {"value": tokens[i].value,
                                      "source": _source(lines, tokens[i].line)}

    caro, seen = spec.get("caro"), {}
    for ans in (raw.get("caro") if caro and isinstance(raw.get("caro"), list) else []):
        if isinstance(ans, dict) and _is_index(ans.get("clause"), len(caro["clauses"])):
            seen.setdefault(ans["clause"], []).append((ans.get("text"), ans.get("remark")))
    for k, picks in seen.items():
        el, (u, r) = caro["clauses"][k]["element"], picks[0]
        if (u, r) == (None, None) and len(picks) == 1:
            continue
        if len(set(picks)) > 1 or not _is_index(u, len(units)) \
                or not _is_index(r, len(caro["options"])):
            drop(f"caro.{el}", "clause text or remark out of range, or answered twice")
            continue
        a, b = units[u]
        text = "\n".join(lines[i].text for i in range(a, b + 1))
        if "not applicable" in norm(caro["options"][r][1]) and "not applicable" not in norm(text):
            # "has not raised…" / "is not required to…": filings call these
            # favourable as often as not applicable — the CS chooses
            drop(f"caro.{el}", "not applicable is not what the clause says in words")
            continue
        out["caro"][el] = {"member": caro["options"][r][0], "text": text,
                           "source": {"doc": lines[a].doc, "line": lines[a].text,
                                      "where": lines[a].where + (
                                          f" to {lines[b].where}" if b > a else "")}}
    return out


def assign(lines: list, tokens: list, units: list, spec: dict, *,
           model: str = None, client=None, decide_fn=None) -> dict:
    """One model call: which name, identifier and date is whose.

    decide_fn : offline/test seam — callable(prompt) -> the tool input as a
                dict or JSON string. When given, the API is never touched.
    Returns {"status": ok | failed, "error", "model", "prompt_hash", "usage",
    "rows": {source: [{"values", "sources"}]}, "disclosures": {element:
    {"value", "source"}}, "caro": {element: {"member", "text", "source"}},
    "dropped": [{"what", "reason"}]}. Never raises."""
    model = model or os.environ.get("XBRL_MATCHER_MODEL") or READ_MODEL
    prompt = render(lines, tokens, units, spec)
    usage = {"input_tokens": 0, "output_tokens": 0}
    base = {"model": model, "usage": usage, "mode": "ai",
            "prompt_hash": hashlib.sha256((model + "\n" + prompt).encode("utf-8")).hexdigest()}
    try:
        raw = decide_fn(prompt) if decide_fn is not None else \
            _ask(client, model, prompt, tool_for(spec), usage)
        return {**base, "status": "ok", "error": None,
                **_apply(raw, lines, tokens, units, spec)}
    except Exception as e:              # timeout / rate limit / bad answer: never crash
        error = " ".join(str(x) for x in (
            type(e).__name__, getattr(e, "status_code", ""), str(e)[:200]) if x != "")
        logging.getLogger(__name__).warning("AI report reading failed (%s)", error)
        return {**base, "status": "failed", "error": error,
                "rows": {}, "disclosures": {}, "caro": {}, "dropped": []}


# ---- without the model: only what stands alone -----------------------------
_DATE_LABEL = re.compile(r"^\W*dated?\b", re.I)
_SIGNS = re.compile(r"chartered accountants|on behalf of the board|by order of the board", re.I)


_UNDER_FRN = 6                            # lines of a signature block below its FRN


def _signoff_dates(lines: list, tokens: list) -> list:
    """Indices of the date tokens printed in a sign-off block: on a line that
    begins "Date" / "Dated", or a line that is nothing but the date within
    eight lines of a signature (an identifier, "Chartered Accountants",
    "…of the Board")."""
    anchors = [t.line for t in tokens if t.kind in ("DIN", "FRN", "MEMBERSHIP", "UDIN")] + \
              [i for i, l in enumerate(lines) if _SIGNS.search(l.text)]
    out = []
    for n, t in enumerate(tokens):
        line = lines[t.line]
        if t.kind != "DATE":
            continue
        bare = not line.text[:t.start].strip(" :-") and not line.text[t.end:].strip(" .")
        if _DATE_LABEL.match(line.text) or (bare and any(
                lines[a].doc == line.doc and abs(a - t.line) <= 8 for a in anchors)):
            out.append(n)
    return out


def signoff_dates(lines: list, tokens: list, doc: str, spec: dict) -> dict:
    """{iso date: token} for the dates of this year's sign-offs in a document:
    in a sign-off block (_signoff_dates) and inside the window."""
    out = {}
    for n in _signoff_dates(lines, tokens):
        t = tokens[n]
        if lines[t.line].doc == doc and _in_window(t.value, spec):
            out.setdefault(t.value, t)
    return out


def by_pattern(lines: list, tokens: list, spec: dict) -> dict:
    """What the patterns settle without anyone saying which is whose: per
    section, the fields marked "alone" whose value is the ONLY one of its
    kind — the one firm registration number, the one membership number (the
    one the UDIN carries when a UDIN is printed; without a UDIN, the one in
    the auditor's signature block under the FRN — never a company
    secretary's), the one date in a document's sign-offs. Returns {"defaults": {source: {"values", "sources",
    "match": the identifiers among them}}} — values with no name to them:
    the caller attaches them to a row it can identify, or only quotes them."""
    udin = {t.value[2:8] for t in tokens if t.kind == "UDIN"}
    frns = [t.line for t in tokens if t.kind == "FRN"
            and lines[t.line].doc in ("auditors_report", "financials")]
    sheet = set(signoff_dates(lines, tokens, "financials", spec))
    out = {}
    for sec in spec["sections"]:
        values, sources, match = {}, {}, {}
        for f in sec["fields"]:
            if not f.get("alone"):
                continue
            if f["ask"] == "id":
                found = {t.value: t for t in tokens if t.kind == f.get("kind") and (
                    t.kind != "MEMBERSHIP" or (t.value in udin if udin else any(
                        a <= t.line and distance(lines, a, t.line, _UNDER_FRN) is not None
                        for a in frns)))}
                value = f["check"](next(iter(found))) if len(found) == 1 and f.get("check") \
                    else next(iter(found)) if len(found) == 1 else None
                if value is not None:
                    match[f["field"]] = value
            elif f["ask"] == "date":
                found = {}
                for doc in f.get("docs") or ():
                    found.update(signoff_dates(lines, tokens, doc, spec))
                value = next(iter(found)) if len(found) == 1 else None
                if value and f.get("even") and sheet and value not in sheet:
                    value = None
            else:
                continue
            if value is not None:
                values[f["field"]] = value
                sources[f["field"]] = _source(lines, found[next(iter(found))].line)
        if values:
            out[sec["source"]] = {"values": values, "sources": sources, "match": match}
    return {"status": "ok", "error": None, "mode": "patterns", "rows": {},
            "disclosures": {}, "caro": {}, "dropped": [], "defaults": out}


def lines_to_json(lines) -> list:
    return [asdict(l) for l in lines]


def lines_from_json(data) -> list:
    return [Line(d["doc"], d["where"], d["text"], tuple(d["pos"]),
                 tuple(d["num"]) if d.get("num") else None) for d in data]
