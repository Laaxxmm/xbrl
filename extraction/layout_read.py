"""
Deterministic read, proof and export for a workbook whose layout is known.

read_statements() / read_notes() read figures from exactly the cells a Layout
(extraction/layout_ai.py) names, into the types the pipeline already consumes
(LineItem / ExtractionResult; the note dataclasses of extraction/notes.py),
every figure keeping its sheet!cell. No model is involved here (CLAUDE.md
rule 5).

verify() is the proof, by arithmetic and cross-reading only: every figure in
a declared range is accounted for, printed totals equal the lines above them,
the balance sheet's two sides agree, each note ties to its statement line at
some unit, and the rule-based readers (extraction/excel.py, notes.py) read
the same figures. Whatever fails is a finding — a plain sentence and the
cells involved — for the CS to answer; nothing is silently dropped.

to_standard_workbook() writes what was read in the tool's own template
layout (extraction/template.py) with each figure's source cell beside it;
extract_statements() reads it back unchanged.
"""

import contextlib
import os
import re
import threading
from collections import Counter
from decimal import Decimal

from openpyxl import Workbook
from openpyxl.utils import column_index_from_string, get_column_letter

from extraction.excel import OUTLINE, HEADER_LABELS, display_divisor, extract_statements
from extraction.grid import open_book
from extraction.layout_ai import UNITS, _heading_years, _year_like
from extraction.model import ExtractionResult, LineItem, SourceRef, parse_decimal
from extraction.notes import (InventoriesNote, NoteLine, PPEAssetClass, ReservesNote,
                              ShareCapitalNote, Shareholder, ENUM, MOVES, PAR, SCALES,
                              note_totals)
from extraction.template import TEMPLATE_VERSION, HEADER
from extraction.tieout import is_amounts
from matcher.normalize import normalize_label

SECTION_SHEETS = {"BS": "Balance Sheet", "PL": "Profit and Loss", "CFS": "Cash Flow"}
_NOTE_KEYS = {"share_capital": "share_capital_classes",
              "reserves_and_surplus": "reserves_components",
              "inventories": "inventory_classes", "fixed_assets": "ppe",
              "shareholders": "shareholders"}
_LINE_KINDS = ("long_term_borrowings", "other_note")
_PAR_EACH = re.compile(r"(?:of|@)\s*(?:rs\.?|₹|inr)\s*([\d,]+)(?:\s*/-)?\s*(?:each|per share)", re.I)
_RESERVE_KIND = {"opening": "opening", "closing": "closing", "profit": "profit",
                 "dividend": "dividend", "transfer_to_general_reserve": "transfer_gr",
                 "bonus": "bonus", "addition": "other", "deduction": "other"}
_PPE_FIELDS = {"gross_closing": "gross_closing", "accumulated_closing": "accumulated_closing",
               "gross_opening": "gross_opening", "additions": "additions",
               "disposals": "disposals", "accumulated_opening": "accumulated_opening",
               "charge_for_year": "depreciation"}
_PPE_SUMMED = ("additions", "disposals", "charge_for_year")   # may span two columns
# a caption that IS a total — not Schedule III's "total outstanding dues of …" lines
_TOTAL_CAPTION = re.compile(r"(sub ?)?total\b(?! outstanding dues)")


def _ref(c, r) -> str:
    return f"{get_column_letter(c)}{r}"


def _fig(ws, r, cols):
    """(figure, column) of the first of `cols` holding one on row r."""
    for c in cols:
        v = parse_decimal(ws.cell(r, c).value)
        if v is not None:
            return v, c
    return None, None


def _dated_first(ws, reg, cols) -> list:
    """A year's columns, the one its heading dates first: on a row where two
    hold figures the dated column is the statement's own (rule reader too)."""
    top = reg.header_row or max(1, reg.first_row - 4)
    return sorted(cols, key=lambda c: not _heading_years(ws, c, top, reg.first_row - 1))


def _label_fn(ws, reg, block=1, figure_roles=("cy", "py")):
    """row -> caption: the caption column's text, else (indented layouts) the
    rightmost text left of the block's figures; outline markers aren't labels."""
    cap = reg.col("caption", block)
    # a column of outline marks the layout calls 'ignore' still holds the odd
    # heading caption; only figure and note-number columns never do
    other = {c.col for c in reg.columns if c.role not in ("caption", "ignore")}
    figs = [c.col for c in reg.columns if c.block == block and c.role in figure_roles]
    left = max([c.col for c in reg.columns if c.block < block], default=0) + 1
    first_val = min(figs) if figs else ws.max_column + 1

    def label(r):
        v = ws.cell(r, cap).value
        if isinstance(v, str) and v.strip() and not OUTLINE.match(v.strip()):
            return " ".join(v.split())
        for c in range(first_val - 1, left - 1, -1):
            if c == cap or c in other:
                continue
            t = ws.cell(r, c).value
            if isinstance(t, str) and t.strip() and not OUTLINE.match(t.strip()):
                return " ".join(t.split())
        return v.strip() if isinstance(v, str) else ""
    return label


# ---------------------------------------------------------------- statements
def _statement_lines(ws, reg, document) -> list:
    items = []
    for b in reg.blocks():
        label, note_col = _label_fn(ws, reg, b), reg.col("note_ref", b)
        cy_cols = _dated_first(ws, reg, reg.cols("cy", b))
        py_cols = _dated_first(ws, reg, reg.cols("py", b))
        for r in range(reg.first_row, reg.last_row + 1):
            text = label(r)
            (cy, cy_c), (py, py_c) = _fig(ws, r, cy_cols), _fig(ws, r, py_cols)
            if not text and cy is None and py is None:
                continue                              # blank spacer row
            note = ws.cell(r, note_col).value if note_col else None
            items.append(LineItem(
                label=text, section=reg.kind, cy_value=cy, py_value=py,
                cy_source=SourceRef(document, ws.title, _ref(cy_c, r)) if cy is not None else None,
                py_source=SourceRef(document, ws.title, _ref(py_c, r)) if py is not None else None,
                note_ref=str(note).strip() if note not in (None, "") else None, row=r))
    return items


def _unit_info(ws, reg) -> dict:
    """What the figures are written in: the unit the layout names, the cell
    that says so, and what the CELLS hold (Excel display scaling '#,##0,'
    shows thousands while storing rupees — extraction.excel.display_divisor)."""
    votes = Counter()
    for c in reg.cols("cy") + reg.cols("py"):
        for r in range(reg.first_row, reg.last_row + 1):
            cell = ws.cell(r, c)
            v = parse_decimal(cell.value)
            if v is not None and abs(v) >= 1000:
                votes[display_divisor(cell.number_format)] += 1
    divisor = votes.most_common(1)[0][0] if votes else 1
    factor = UNITS.get(reg.unit)
    return {"unit": reg.unit, "factor": factor, "display_divisor": divisor,
            "cell": f"{ws.title}!{reg.unit_cell}" if reg.unit_cell else None,
            "suggested_scale": 1 if divisor > 1 else (factor or 1)}


def read_statements(xlsx_path: str, layout, scales=None) -> ExtractionResult:
    """BS / PL / CFS line items from the cells the layout names — the same
    ExtractionResult extract_statements() returns (meta: sections, headers),
    plus meta["units"] (declared unit and the scale to suggest to the CS)
    and meta["years"]. Figures are as written unless scales = {section:
    factor} says otherwise (the CS's confirmed scale, as extract_statements'
    overrides); source cells are never touched."""
    document = os.path.basename(xlsx_path)
    wb = open_book(xlsx_path)
    items, meta = [], {"sections": {}, "headers": {}, "units": {}, "years": {}, "reader": "layout"}
    for reg in layout.statements:
        ws = wb[reg.sheet]
        lines = _statement_lines(ws, reg, document)
        if not lines:
            continue
        k = int((scales or {}).get(reg.kind) or 1)
        if k != 1:
            for li in lines:
                li.cy_value = None if li.cy_value is None else li.cy_value * k
                li.py_value = None if li.py_value is None else li.py_value * k
        meta["sections"][reg.kind] = reg.sheet
        meta["headers"][reg.kind] = (reg.header_row or reg.first_row - 1, reg.col("caption", 1))
        meta["units"][reg.kind] = _unit_info(ws, reg)
        meta["years"][reg.kind] = dict(reg.years)
        items += lines
    return ExtractionResult(document=document, line_items=items, meta=meta)


# ---------------------------------------------------------------- notes
class _Trace:
    """What one note region gave: the cells read (for the completeness
    proof) and its own arithmetic (sum of lines against the printed total)."""

    def __init__(self, reg):
        self.region, self.cells, self.key = reg, set(), None
        self.sum_cy = self.total_cy = self.total_cell = None
        self.totals, self.values, self.sums = [], [], {}   # line notes; fixed assets
        self.total_named = False     # line notes: the lines end at the note's own total row

    def read(self, ws, r, cols):
        v, c = _fig(ws, r, cols)
        if v is not None:
            self.cells.add(_ref(c, r))
        return v, (SourceRef(None, ws.title, _ref(c, r)) if v is not None else None)


def _share_capital(ws, reg, tr):
    cy = reg.cols("cy")

    def amount(role):
        for r, _ in reg.rows_with(role):          # the figure may sit a row or
            for rr in range(r, min(r + 3, reg.last_row) + 1):     # two under its heading
                v, src = tr.read(ws, rr, cy)
                if v is not None:
                    return v, src
        return None, None
    authorised, a_src = amount("authorised")
    issued, i_src = amount("issued")
    if issued is None and authorised is None:
        return None
    par = None
    for r in range(reg.first_row, reg.last_row + 1):
        for c in range(1, ws.max_column + 1):
            v = ws.cell(r, c).value
            m = (PAR.search(v) or _PAR_EACH.search(v)) if isinstance(v, str) else None
            if m and par is None:
                par = parse_decimal(m.group(1))
    par = par or Decimal(10)             # equity par defaults to Rs.10 if unstated
    return ShareCapitalNote(
        class_label="Equity shares", par_value=par, authorised_value=authorised,
        issued_value=issued, authorised_shares=(authorised / par) if authorised else None,
        issued_shares=(issued / par) if issued else None, source=i_src or a_src)


def _reserves(ws, reg, tr):
    label, cy_cols, py_cols = _label_fn(ws, reg), reg.cols("cy"), reg.cols("py")
    comps, cur = [], None
    for r in range(reg.first_row, reg.last_row + 1):
        role = reg.row_role(r)
        if role in (None, "ignore"):
            continue
        (cy, src), (py, _) = tr.read(ws, r, cy_cols), tr.read(ws, r, py_cols)
        vals = {"cy": cy, "py": py}
        if role == "total":              # one block: its total is its closing
            tr.total_cy, tr.total_cell = cy, src.cell if src else None
            if len(comps) == 1 and "closing" not in cur["cy"]:
                for y, v in vals.items():
                    if v is not None:
                        cur[y]["closing"] = v
                cur["src"] = src or cur["src"]
            continue
        if role == "component" or cur is None:
            cur = {"label": (label(r) if role == "component" else reg.title).rstrip(":").strip(),
                   "cy": {}, "py": {}, "src": None}
            comps.append(cur)
        kind = "closing" if role == "component" else _RESERVE_KIND[role]
        for y, v in vals.items():
            if v is None or (v == 0 and kind in MOVES):
                continue                 # a movement of nil is no movement: a
            if role == "deduction":      # balances-only note stays balances-only
                v = -abs(v)              # transferred out / less: reduces it
            elif kind in ("dividend", "transfer_gr", "bonus"):
                v = abs(v)               # appropriated amounts
            cur[y][kind] = cur[y].get(kind, 0) + v if kind in MOVES else v
        if kind == "closing" and src is not None:
            cur["src"] = src
        cur["first"] = cur.get("first") or src
    out = []
    for c in comps:
        if not any(c["cy"].values()) and not any(c["py"].values()):
            continue                     # an empty component (no reserve)
        if "opening" not in c["cy"] and "closing" in c["py"]:
            c["cy"]["opening"] = c["py"]["closing"]
        out.append(ReservesNote(c["label"], c["cy"], c["py"], c["src"] or c.get("first")))
    closings = [n.cy.get("closing") for n in out if n.cy.get("closing") is not None]
    tr.sum_cy = sum(closings) if closings else None
    return out


def _inventories(ws, reg, tr):
    label, cy = _label_fn(ws, reg), reg.cols("cy")
    component = value = src = total = None
    parts = []
    for r in range(reg.first_row, reg.last_row + 1):
        role = reg.row_role(r)
        if role == "ignore":
            continue
        text, (v, s) = label(r), tr.read(ws, r, cy)
        if role == "total" or normalize_label(text) == "total" or (not text and v is not None and parts):
            total, tr.total_cell = v, s.cell if s else None     # labelled or not
            break
        if v is None:
            continue
        parts.append(v)
        if v and value is None:          # first stock component carrying stock
            component, value, src = text, v, s
    if value is None:
        return None
    tr.sum_cy, tr.total_cy = sum(parts), total
    return InventoriesNote(component_label=component or "Closing stock", value=value,
                           source=src, total=total if total is not None else sum(parts))


def _ppe(ws, reg, tr):
    label = _label_fn(ws, reg, figure_roles=tuple(_PPE_FIELDS))
    cols = {role: reg.cols(role) for role in _PPE_FIELDS}

    def get(r, role):
        vals = [parse_decimal(ws.cell(r, c).value) for c in cols[role]]
        vals = [v for v in vals if v is not None]
        if not vals:
            return None
        return sum(vals) if role in _PPE_SUMMED else vals[0]
    rows, sums = [], {}
    for r in range(reg.first_row, reg.last_row + 1):
        raw = label(r)
        if reg.row_role(r) in ("total", "ignore") or not raw \
                or normalize_label(raw).startswith("total"):
            continue
        gross = get(r, "gross_closing")
        if gross is None:
            continue
        got = {f: get(r, role) for role, f in _PPE_FIELDS.items()}
        for role in _PPE_FIELDS:
            tr.cells |= {_ref(c, r) for c in cols[role]
                         if parse_decimal(ws.cell(r, c).value) is not None}
            if got[_PPE_FIELDS[role]] is not None:
                sums[role] = sums.get(role, 0) + got[_PPE_FIELDS[role]]
        got["accumulated_closing"] = got["accumulated_closing"] or Decimal(0)
        rows.append(PPEAssetClass(label=ENUM.sub("", raw).strip(), scale=1, **got,
                                  source=SourceRef(None, ws.title, _ref(cols["gross_closing"][0], r))))
    tr.sums = sums
    return rows


def _holders(ws, reg, tr):
    label, pc, sc = _label_fn(ws, reg, figure_roles=("shares", "percent")), \
        reg.cols("percent"), reg.cols("shares")
    rows = []
    for r in range(reg.first_row, reg.last_row + 1):
        text = label(r)
        if reg.row_role(r) in ("total", "ignore") or not text \
                or normalize_label(text).startswith("total"):
            continue
        p, src = tr.read(ws, r, pc)
        if p is None:
            continue                     # a share-class heading
        rows.append((text.strip(), tr.read(ws, r, sc)[0], p, src))
    scale = 100 if rows and max(p for _, _, p, _ in rows) > 1 else 1
    return [Shareholder(n, s, (p / scale).quantize(Decimal("0.0001")), src)
            for n, s, p, src in rows if p / scale > Decimal("0.05")]


def _note_lines(ws, reg, tr):
    """A note's captioned lines. A row captioned 'Total' (or given that role)
    is the note's total, and the note ENDS there: whatever the layout's range
    holds beneath it belongs to another table and is not read (verify()
    reports those figures as unread). Figures with no caption are sub-totals
    (the last one stands for the total when none is captioned). A line with
    only a previous-year figure is nil this year."""
    label, cy, py = _label_fn(ws, reg), reg.cols("cy"), reg.cols("py")
    lines, named, last = [], None, None
    for r in range(reg.first_row, reg.last_row + 1):
        role, text = reg.row_role(r), label(r)
        if role == "ignore":
            continue
        # 'Total' is often written in a figure column beside its figure
        words = [normalize_label(ws.cell(r, c).value) for c in cy + py
                 if isinstance(ws.cell(r, c).value, str)]
        own_total = role == "total" or normalize_label(text) == "total" or (
            not text and "total" in words)
        (v, s), (pv, _) = tr.read(ws, r, cy), tr.read(ws, r, py)
        if own_total and v is None:
            continue                     # a 'Total' heading with no figure on its row
        if own_total:                    # the note's own total: its lines end here
            named = last = (v, s.cell)
            tr.totals.append(last)
            tr.total_named = True
            break
        if not text:
            word = any(_TOTAL_CAPTION.match(w) for w in words)
            if v is not None:
                last = (v, s.cell)
                tr.totals.append(last)
                named = named or (last if word else None)
        elif v is not None or pv is not None:
            lines.append(NoteLine(
                label=text, value=v if v is not None else Decimal(0), py_value=pv,
                source=s or SourceRef(None, ws.title, _ref(cy[0], r))))
    tr.total_cy, tr.total_cell = named or last or (None, None)
    tr.sum_cy = sum(l.value for l in lines) if lines else None
    tr.values = [l.value for l in lines if l.value]
    return lines


_READERS = {"share_capital": _share_capital, "reserves_and_surplus": _reserves,
            "inventories": _inventories, "fixed_assets": _ppe, "shareholders": _holders}


def read_notes(xlsx_path: str, layout) -> dict:
    """The note schedules the layout names, in the shapes the pipeline uses:
    share_capital_classes (ShareCapitalNote | None), reserves_components
    ([ReservesNote]), inventory_classes (InventoriesNote | None), ppe
    ([PPEAssetClass]) — the dict app.services.scale_notes() takes — plus
    shareholders ([Shareholder]) and note_lines ({note title: [NoteLine]} for
    long-term borrowings and every other note). Figures are as written; the
    key "_trace" (bookkeeping for verify, not a note) lists the cells read."""
    document = os.path.basename(xlsx_path)
    wb = open_book(xlsx_path)
    out = {"share_capital_classes": None, "reserves_components": [], "inventory_classes": None,
           "ppe": [], "shareholders": [], "note_lines": {}, "_trace": []}
    for reg in layout.notes:
        ws, tr = wb[reg.sheet], _Trace(reg)
        if reg.kind in _LINE_KINDS:
            got = _note_lines(ws, reg, tr)
            tr.key = reg.title or reg.kind.replace("_", " ")
            if got and tr.key not in out["note_lines"]:
                out["note_lines"][tr.key] = got
        else:
            tr.key = _NOTE_KEYS[reg.kind]
            if out[tr.key]:
                continue                 # a second schedule of one kind: first wins
            got = _READERS[reg.kind](ws, reg, tr)
            out[tr.key] = got
        for n in got if isinstance(got, list) else [got] if got else []:
            if getattr(n, "source", None) is not None:
                n.source = SourceRef(document, n.source.sheet, n.source.cell)
        out["_trace"].append(tr)
    return out


# ---------------------------------------------------------------- comparison
def flatten_notes(notes: dict) -> dict:
    """{schedule: {figure name: Decimal}} — one flat view of any reader's
    notes, for comparing two readers or scoring against a filing."""
    key, flat = normalize_label, {}
    sc = notes.get("share_capital_classes")
    if sc:
        flat["share_capital_classes"] = {k: getattr(sc, k) for k in (
            "authorised_value", "issued_value", "par_value") if getattr(sc, k) is not None}
    flat["reserves_components"] = {
        f"{key(n.component_label)}|{y}|{k}": v for n in notes.get("reserves_components") or []
        for y in ("cy", "py") for k, v in getattr(n, y).items() if v is not None}
    inv = notes.get("inventory_classes")
    if inv:
        flat["inventory_classes"] = {k: getattr(inv, k) for k in ("value", "total")
                                     if getattr(inv, k) is not None}
    flat["ppe"] = {f"{key(a.label)}|{f}": getattr(a, f) for a in notes.get("ppe") or []
                   for f in _PPE_FIELDS.values() if getattr(a, f) is not None}
    flat["shareholders"] = {f"{key(h.name)}|{f}": getattr(h, f)
                            for h in notes.get("shareholders") or []
                            for f in ("shares", "percentage") if getattr(h, f) is not None}
    for title, lines in (notes.get("note_lines") or {}).items():
        seen, d = Counter(), {}
        for l in lines:
            n = key(l.label)
            seen[n] += 1
            for y, v in (("cy", l.value), ("py", l.py_value)):
                if v is not None:
                    d[f"{n}#{seen[n]}|{y}"] = v
        flat[f"note: {key(title)}"] = d
    return {k: v for k, v in flat.items() if v}


def rule_notes(xlsx_path: str, statement_sheets=(), titles=()) -> dict:
    """The rule-based note readers' output in read_notes()'s shape. A reader
    that raises reads nothing (as app.services.note_schedule_summary)."""
    from extraction import notes as N

    def safe(fn, *a):
        try:
            return fn(xlsx_path, *a)
        except Exception:
            return None
    sheets = set(statement_sheets)
    lines = {t: safe(N.extract_note_lines, t) for t in titles}
    return {"share_capital_classes": safe(N.extract_share_capital, sheets),
            "reserves_components": safe(N.extract_reserves, sheets) or [],
            "inventory_classes": safe(N.extract_inventories, sheets),
            "ppe": safe(N.extract_ppe_schedule, sheets) or [],
            "shareholders": safe(N.extract_shareholders, sheets) or [],
            "note_lines": {t: l for t, l in lines.items() if l}}


def _diff(rule: dict, new: dict) -> dict:
    both = set(rule) & set(new)
    return {"equal": sorted(k for k in both if rule[k] == new[k]),
            "different": sorted((k, str(rule[k]), str(new[k])) for k in both if rule[k] != new[k]),
            "only_rules": sorted((k, str(rule[k])) for k in set(rule) - both),
            "only_layout": sorted((k, str(new[k])) for k in set(new) - both)}


def _statement_figures(result, section) -> dict:
    """{caption (its n-th occurrence in the statement) | year: value}."""
    out, seen = {}, Counter()
    for li in result.line_items:
        if li.section != section or not li.has_value():
            continue
        n = normalize_label(li.label)
        seen[n] += 1
        for y, v in (("cy", li.cy_value), ("py", li.py_value)):
            if v is not None:
                out[f"{n or '(no caption)'}#{seen[n]}|{y}"] = v
    return out


def compare_with_rules(xlsx_path: str, statements, notes, overrides=None) -> dict:
    """Both readers' figures side by side. {"statements": {section: diff},
    "notes": {schedule: diff}, "captions": [...]} where a diff is {equal,
    different, only_rules, only_layout, rule_sheet, layout_sheet}. Compared
    as written: the rule reader's CS scale (overrides) is not applied."""
    ov = {s: {**o, "scale": 1} for s, o in (overrides or {}).items() if o} or None
    try:
        rule = extract_statements(xlsx_path, ov)
    except Exception:                    # the rule reader could not read it at all
        rule = ExtractionResult(os.path.basename(xlsx_path))
    out = {"statements": {}, "notes": {}, "captions": []}
    for section in SECTION_SHEETS:
        rs, ls = rule.meta.get("sections", {}).get(section), statements.meta["sections"].get(section)
        if rs is None and ls is None:
            continue
        same = rs == ls
        d = _diff(_statement_figures(rule, section), _statement_figures(statements, section))
        d.update(rule_sheet=rs, layout_sheet=ls)
        out["statements"][section] = d
        if same:                         # one cell, two captions
            cap = lambda res: {li.cy_source.cell if li.cy_source else li.py_source.cell: li.label
                               for li in res.line_items if li.section == section and li.has_value()}
            a, b = cap(rule), cap(statements)
            out["captions"] += [(section, f"{rs}!{c}", a[c], b[c])
                                for c in sorted(set(a) & set(b)) if a[c] != b[c]]
    titles = list((notes or {}).get("note_lines") or {})
    old = flatten_notes(rule_notes(xlsx_path, rule.meta.get("sections", {}).values(), titles))
    new = flatten_notes(notes or {})
    for k in sorted(set(old) | set(new)):
        out["notes"][k] = _diff(old.get(k, {}), new.get(k, {}))
    return out


# ---------------------------------------------------------------- proof
def _finding(code, severity, message, cells=(), **detail) -> dict:
    return {"code": code, "severity": severity, "message": message,
            "cells": list(cells), "detail": detail}


def _close(a, b) -> bool:
    return abs(a - b) <= (Decimal("0.01") if a != a.to_integral_value()
                          or b != b.to_integral_value() else 0) + \
        (Decimal("0.5") if (a == a.to_integral_value()) != (b == b.to_integral_value()) else 0)


def _nonzero(ws, r, c):
    v = parse_decimal(ws.cell(r, c).value)
    return v if v not in (None, 0) else None


def _unread(ws, reg, captured, read_roles, other_regions) -> list:
    """Completeness of one region: figures in its read columns nobody read,
    figures just outside its row range, and amount columns it never named."""
    out, sheet = [], ws.title
    read_cols = [c.col for c in reg.columns if c.role in read_roles]
    skip_rows = {r for r, ro, _ in reg.rows if ro in ("total", "ignore")}
    missed = [_ref(c, r) for r in range(reg.first_row, reg.last_row + 1) if r not in skip_rows
              for c in read_cols if _nonzero(ws, r, c) is not None and (sheet, _ref(c, r)) not in captured]
    what = SECTION_SHEETS.get(reg.kind, reg.title or reg.kind.replace("_", " "))
    if missed:
        out.append(_finding(
            "UNREAD_FIGURE", "error",
            f"{what}: {len(missed)} figure(s) inside the rows read were not taken "
            f"({', '.join(missed[:6])}{'…' if len(missed) > 6 else ''}). Is each one part of a line?",
            [f"{sheet}!{c}" for c in missed], region=reg.kind))
    if reg.kind in SECTION_SHEETS:
        taken = {r for o in other_regions if o.sheet == sheet and o is not reg
                 for r in range(min(o.first_row, o.header_row or o.first_row), o.last_row + 1)}
        look = [c.col for c in reg.columns if c.role in ("caption",) + tuple(read_roles)]
        stray = []
        for step, start, stop in ((1, reg.last_row + 1, ws.max_row + 1),
                                  (-1, reg.first_row - 1, reg.header_row or 0)):
            for r in range(start, stop, step):
                if r in taken or all(ws.cell(r, c).value is None for c in look):
                    break                # a gap, or the next table, ends the statement
                stray += [_ref(c, r) for c in read_cols if _nonzero(ws, r, c) is not None
                          and not (step < 0 and _year_like(_nonzero(ws, r, c)))]   # a heading's year
        if stray:
            out.append(_finding(
                "FIGURE_OUTSIDE_RANGE", "warning",
                f"{what}: figures sit directly next to the rows read "
                f"({reg.first_row}-{reg.last_row}) in the same columns: {', '.join(stray[:6])}"
                f"{'…' if len(stray) > 6 else ''}. Do they belong to the statement?",
                [f"{sheet}!{c}" for c in stray], region=reg.kind))
        named = {c.col for c in reg.columns}
        for c in range(1, ws.max_column + 1):
            if c in named:
                continue
            nums = [(r, v) for r in range(reg.first_row, reg.last_row + 1)
                    for v in [parse_decimal(ws.cell(r, c).value)] if v is not None]
            if nums and is_amounts(nums) and any(v for _, v in nums):
                out.append(_finding(
                    "UNNAMED_COLUMN", "warning",
                    f"{what}: column {get_column_letter(c)} holds {len(nums)} figure(s) beside "
                    "the statement that the layout did not explain. Is it a working column?",
                    [f"{sheet}!{_ref(c, r)}" for r, _ in nums[:20]], region=reg.kind))
    return out


def _totals(statements, section) -> list:
    """Printed totals against the lines above them. A total row is one
    captioned 'Total…' or carrying figures with no caption; it is proven when
    it equals a run of the lines above it under any structure a statement
    uses (leaves since the last total, the sub-totals, an inner column of
    items, a running total)."""
    out, segs = [], [[]]
    for li in statements.line_items:
        if li.section != section:
            continue
        if segs[-1] and li.row is not None and li.row <= segs[-1][-1].row:
            segs.append([])              # the right block of a side-by-side sheet
        segs[-1].append(li)
    is_total = lambda li: not li.label.strip() or bool(_TOTAL_CAPTION.match(normalize_label(li.label)))
    for seg in segs:
        for y in ("cy", "py"):
            rows = [(li, getattr(li, f"{y}_value"), getattr(li, f"{y}_source").cell.rstrip("0123456789"))
                    for li in seg if getattr(li, f"{y}_value") is not None]
            for i, (li, t, col) in enumerate(rows):
                if not is_total(li) or t == 0:
                    continue
                above = rows[:i][::-1]
                if not above:
                    continue

                def run(pick, stop=lambda e: False, start=Decimal(0)):
                    s, sums = start, []
                    for e in above:
                        if stop(e):
                            break
                        if pick(e):
                            s += e[1]
                            sums.append(s)
                    return sums
                same, tot = (lambda e: e[2] == col), (lambda e: is_total(e[0]))
                prev_same = next((e[1] for e in above if same(e)), Decimal(0))
                cands = (run(lambda e: same(e) and not tot(e), lambda e: same(e) and tot(e)),
                         run(lambda e: same(e) and not tot(e)), run(lambda e: same(e) and tot(e)),
                         run(same), run(lambda e: not same(e), same),
                         run(lambda e: not same(e), same, prev_same),
                         run(lambda e: not tot(e)), run(lambda e: not same(e) and not tot(e)))
                if any(_close(s, t) for sums in cands for s in sums):
                    continue
                near = min((s for sums in cands for s in sums), key=lambda s: abs(s - t), default=None)
                src = getattr(li, f"{y}_source")
                out.append(_finding(
                    "TOTAL_NOT_PROVEN", "warning",
                    f"{SECTION_SHEETS[section]}: the total at {src.sheet}!{src.cell}"
                    + (f" ('{li.label.strip()}')" if li.label.strip() else "")
                    + " is not the sum of the lines read above it"
                    + (f" (nearest sum is off by {abs(near - t)})" if near is not None else "")
                    + ". Was a line missed, or is this not a total?",
                    [f"{src.sheet}!{src.cell}"], section=section, year=y,
                    total=str(t), nearest=str(near) if near is not None else None))
    return out


def _sides(layout, statements) -> list:
    reg = layout.statement("BS")
    if reg is None:
        return []
    line = {}
    for role in ("total_liabilities", "total_assets"):
        rows = reg.rows_with(role)
        cands = [li for li in statements.line_items if li.section == "BS" and li.has_value()
                 and rows and li.row == rows[0][0]]
        if len(cands) > 1 and len(reg.blocks()) > 1:      # side by side: one row, two blocks
            cands = cands[rows[0][1] - 1:rows[0][1]]
        line[role] = cands[0] if cands else None
    a, b = line["total_liabilities"], line["total_assets"]
    if a is None or b is None or a is b:
        return [_finding("BS_TOTALS_NOT_LOCATED", "info",
                         "Balance Sheet: the two totals (equity and liabilities; assets) were not "
                         "both located, so the check that they agree was not made.")]
    out = []
    for y, label in (("cy", "current"), ("py", "previous")):
        va, vb = getattr(a, f"{y}_value"), getattr(b, f"{y}_value")
        if va is None or vb is None or _close(va, vb):
            continue
        sa, sb = getattr(a, f"{y}_source"), getattr(b, f"{y}_source")
        # under one unit of a rupee / thousands sheet is paise: say so, don't alarm
        small = abs(va - vb) < 1 and reg.unit in ("rupees", "thousands", "unknown")
        out.append(_finding(
            "BS_SIDES_DIFFER", "info" if small else "error",
            f"Balance Sheet: total equity and liabilities ({sa.sheet}!{sa.cell}) and total assets "
            f"({sb.sheet}!{sb.cell}) differ by {abs(va - vb)} for the {label} year.",
            [f"{sa.sheet}!{sa.cell}", f"{sb.sheet}!{sb.cell}"], year=y,
            liabilities=str(va), assets=str(vb)))
    return out


def _times(k) -> str:
    return str(int(k)) if k >= 1 else f"1/{int(1 / k)}"


def _note_total(tr, notes):
    """The current-year figure a note must tie to its statement line with."""
    if tr.region.kind in _LINE_KINDS:
        return tr.total_cy if tr.total_cy is not None else tr.sum_cy
    if tr.region.kind == "shareholders" or not notes.get(tr.key):
        return None
    return note_totals(tr.key, notes[tr.key])[0]     # the pipeline's own definition


def _tie(tr, notes, statements) -> list:
    """A note's total against the statement line it breaks down, at whichever
    unit makes them agree (the unit choice of app.services.scale_notes)."""
    reg, total = tr.region, _note_total(tr, notes)
    name = reg.title or reg.kind.replace("_", " ")
    if total in (None, 0):
        return []
    lines = [li for li in statements.line_items
             if li.section == reg.statement and li.cy_value not in (None, 0)]
    others = [(t, c) for t, c in tr.totals if t and c != tr.total_cell]
    if others and reg.statement_row:     # a sub-total may be the statement's figure
        gap = lambda t: min((abs(abs(t * k) - abs(li.cy_value)) / abs(li.cy_value)
                             for li in lines if li.row == reg.statement_row
                             for k in (Decimal(a) / Decimal(b) for a in SCALES for b in SCALES)),
                            default=Decimal(1))
        best = min([(total, tr.total_cell)] + others, key=lambda tc: gap(tc[0]))
        if gap(best[0]) < Decimal("0.001") <= gap(total):
            total, tr.total_cell = best
    # the note and the statement may each be in any unit: every ratio of two
    factors = sorted({Decimal(a) / Decimal(b) for a in SCALES for b in SCALES})

    def fit(li):                         # (relative gap, factor) at the best unit;
        return min((abs(abs(total * k) - abs(li.cy_value)) / abs(li.cy_value), k)
                   for k in factors)     # size only: a note may print the other sign
    tol = lambda li, k: max(k if k > 1 else 0, abs(li.cy_value) * Decimal("0.001"), Decimal("0.01"))
    ties = lambda li: abs(abs(total * fit(li)[1]) - abs(li.cy_value)) <= tol(li, fit(li)[1])
    named = [li for li in lines if li.row == reg.statement_row]
    if not named:                        # no line named: a single line that ties is it
        hits = [li for li in lines if ties(li)]
        if len({li.row for li in hits}) != 1:
            return [_finding("NOTE_TIE_UNKNOWN", "info",
                             f"Note '{name}': the statement line it breaks down was not "
                             "identified, so its total was not checked against the statement.",
                             region=reg.kind, note_total=str(total))]
        named = hits
    li = min(named, key=fit)
    gap, k = fit(li)
    cells = [f"{li.cy_source.sheet}!{li.cy_source.cell}"] + (
        [f"{reg.sheet}!{tr.total_cell}"] if tr.total_cell else [])
    if ties(li):
        return [_finding("NOTE_TIES", "info",
                         f"Note '{name}' ties to '{li.label.strip()}' ({cells[0]})"
                         + ("" if k == 1 else f" when multiplied by {_times(k)}") + ".",
                         cells, region=reg.kind, key=tr.key, factor=str(k),
                         note_total=str(total), statement=str(li.cy_value))]
    return [_finding("NOTE_NOT_TIED", "error",
                     f"Note '{name}' adds up to {total} but its statement line "
                     f"'{li.label.strip()}' ({cells[0]}) shows {li.cy_value}: they agree at no unit"
                     f" (closest: x {_times(k)}, {gap:.1%} apart). Which is right?",
                     cells, region=reg.kind, key=tr.key, note_total=str(total),
                     statement=str(li.cy_value))]


def _combines(values, total, limit=12) -> bool:
    """True when `total` is every one of `values` added or deducted."""
    if _close(sum(values), total):
        return True
    if not 2 <= len(values) <= limit:
        return False
    return any(_close(sum(v if mask >> i & 1 else -v for i, v in enumerate(values)), total)
               for mask in range(1, 2 ** len(values) - 1))


def _note_arithmetic(ws, tr) -> list:
    reg, out = tr.region, []
    name = reg.title or reg.kind.replace("_", " ")
    if reg.kind == "fixed_assets":
        for r, _ in reg.rows_with("total"):
            for role, s in tr.sums.items():
                t, c = _fig(ws, r, reg.cols(role)[:1])
                if t is not None and not _close(s, t):
                    out.append(_finding(
                        "NOTE_TOTAL_MISMATCH", "warning",
                        f"Fixed assets: the {role.replace('_', ' ')} of the classes read add up to "
                        f"{s}, but the total row shows {t} ({reg.sheet}!{_ref(c, r)}). "
                        "Was a class missed?", [f"{reg.sheet}!{_ref(c, r)}"], region=reg.kind,
                        role=role, sum=str(s), total=str(t)))
    elif reg.kind in _LINE_KINDS:
        # proven when ANY total printed in the note is made of all its lines,
        # added or deducted ('Less: closing stock' is printed positive)
        if tr.values and tr.totals and not any(_combines(tr.values, t) for t, _ in tr.totals):
            out.append(_finding(
                "NOTE_TOTAL_MISMATCH", "warning",
                f"Note '{name}': the lines read add up to {tr.sum_cy}, but its total "
                f"({reg.sheet}!{tr.total_cell}) shows {tr.total_cy}. Was a line missed?",
                [f"{reg.sheet}!{tr.total_cell}"], region=reg.kind,
                sum=str(tr.sum_cy), total=str(tr.total_cy)))
    elif tr.sum_cy is not None and tr.total_cy is not None and not _close(tr.sum_cy, tr.total_cy):
        out.append(_finding(
            "NOTE_TOTAL_MISMATCH", "warning",
            f"Note '{name}': the lines read add up to {tr.sum_cy}, but its total "
            f"({reg.sheet}!{tr.total_cell}) shows {tr.total_cy}. Was a line missed?",
            [f"{reg.sheet}!{tr.total_cell}"], region=reg.kind,
            sum=str(tr.sum_cy), total=str(tr.total_cy)))
    return out


def verify(xlsx_path: str, layout, statements, notes, overrides=None) -> list:
    """The proof. Findings ({code, severity, message, cells, detail}) for:
    a layout pass that failed or had answers dropped; a statement not found;
    figures in a declared range nobody read, next to it, or in a column the
    layout did not explain; printed totals that are not the sum of their
    lines; balance-sheet sides that differ; a note whose lines do not add to
    its total or whose total ties to its statement line at no unit; and every
    disagreement with the rule-based readers; a statement headed with another
    year than the rest (overrides: the sheets the CS
    picked for them). Severity error = wrong unless explained, warning = ask
    the CS, info = for the record (NOTE_TIES carries the unit factor)."""
    out = []
    if layout.status != "ok":
        out.append(_finding("LAYOUT_FAILED", "error",
                            f"The layout of {layout.document} could not be read ({layout.error})."))
    out += [_finding("LAYOUT_ANSWER_DROPPED", "warning",
                     f"Part of the layout answer was not usable and was ignored — {d['where']}: "
                     f"{d['reason']}.", **d) for d in layout.dropped]
    out += [_finding("LAYOUT_CORRECTED", "info", f"{d['where']}: {d['reason']}.", **d)
            for d in layout.corrections]
    for section, name in SECTION_SHEETS.items():
        if section not in statements.meta.get("sections", {}):
            out.append(_finding("STATEMENT_NOT_FOUND", "warning",
                                f"No {name.lower()} was found in the workbook.", section=section))
    year = {r.kind: r.years.get("cy") or r.years.get("title") for r in layout.statements}
    latest = max((y for y in year.values() if y), default=None)
    for section, y in year.items():
        if y and y != latest:            # a statement left over from another year
            reg = layout.statement(section)
            out.append(_finding(
                "STATEMENT_YEAR_DIFFERS", "warning",
                f"{SECTION_SHEETS[section]} on '{reg.sheet}' is headed {y}, but another statement "
                f"of this workbook is headed {latest}. Is it this year's?", section=section,
                year=y, latest=latest))
    wb = open_book(xlsx_path)
    captured = {(s.sheet, s.cell) for li in statements.line_items
                for s in (li.cy_source, li.py_source) if s is not None}
    regions = layout.statements + layout.notes
    for reg in layout.statements:
        out += _unread(wb[reg.sheet], reg, captured, ("cy", "py"), regions)
        out += _totals(statements, reg.kind)
    out += _sides(layout, statements)
    for tr in (notes or {}).get("_trace", []):
        reg, ws, mine = tr.region, wb[tr.region.sheet], []
        if reg.kind != "share_capital":  # by design it takes two figures of the note
            roles = tuple(_PPE_FIELDS) if reg.kind == "fixed_assets" else \
                ("percent",) if reg.kind == "shareholders" else \
                ("cy",) if reg.kind == "inventories" else ("cy", "py")
            mine += _unread(ws, reg, {(reg.sheet, c) for c in tr.cells}, roles, regions)
        mine += _note_arithmetic(ws, tr) + _tie(tr, notes, statements)
        for f in mine:                   # which note region the finding is about
            f["detail"].update(note=tr.key, at=f"{reg.sheet}!{reg.first_row}")
        out += mine
    cmp = compare_with_rules(xlsx_path, statements, notes, overrides)
    for group, name_of in (("statements", lambda k: SECTION_SHEETS[k]), ("notes", str)):
        for key, d in cmp[group].items():
            where = name_of(key)
            if group == "statements" and d["rule_sheet"] != d["layout_sheet"]:
                took = lambda sheet: f"'{sheet}'" if sheet else "no sheet"
                out.append(_finding(
                    "RULE_READER_OTHER_SHEET", "warning",
                    f"{where}: read from {took(d['layout_sheet'])} here; the rule-based reader "
                    f"takes {took(d['rule_sheet'])}. Which sheet is this year's statement?", section=key,
                    rule_sheet=d["rule_sheet"], layout_sheet=d["layout_sheet"]))
            out += [_finding("RULE_READER_DIFFERS", "error",
                             f"{where}: '{k}' reads {new} here but {old} by the rule-based reader.",
                             figure=k, rule=old, layout=new, group=key) for k, old, new in d["different"]]
            # the rule reader's generic note-line reader runs on past a note's
            # end (its own limit): what only it finds there is for the record
            out += [_finding("RULE_READER_ONLY", "info" if key.startswith("note: ") else "warning",
                             f"{where}: the rule-based reader finds '{k}' = {v}; this reading has "
                             "no such figure.", figure=k, rule=v, group=key) for k, v in d["only_rules"]]
            out += [_finding("LAYOUT_READER_ONLY", "info",
                             f"{where}: '{k}' = {v} is read here but not by the rule-based reader.",
                             figure=k, layout=v, group=key) for k, v in d["only_layout"]]
    out += [_finding("CAPTION_DIFFERS", "warning",
                     f"{SECTION_SHEETS[s]}: the figure at {cell} is captioned '{new}' here but "
                     f"'{old}' by the rule-based reader.", [cell], section=s, rule=old, layout=new)
            for s, cell, old, new in cmp["captions"]]
    return out


# findings that say a note region was not read soundly
_NOTE_DOUBTS = frozenset({"NOTE_TOTAL_MISMATCH", "UNREAD_FIGURE", "NOTE_NOT_TIED",
                          "FIGURE_OUTSIDE_RANGE", "RULE_READER_DIFFERS"})


def proven_note_lines(xlsx_path: str, layout, notes: dict, findings) -> dict:
    """{note title: [NoteLine]} — the generic notes of read_notes() whose
    lines may stand in for the rule reader's in a filing. A note qualifies
    only when ALL of this holds (else it is left out, and the caller falls
    back to the rule reader):
    - the cell the layout names as the note's title (title_cell) reads, as a
      normalised caption, the same as the title the note is filed under —
      the model's own `title` text is never trusted — and sits directly
      above the note's rows (no figure between the title and the first row);
    - its lines end at the note's own total row, and add up to that printed
      total (to the workbook's own precision);
    - the proof ran: `findings` is verify()'s list for this workbook and
      layout (None = it did not run or failed), and holds no doubt about
      this note region (_NOTE_DOUBTS: unread figures, a total that does not
      add or tie, the two readers disagreeing on one of its figures)."""
    if findings is None:
        return {}
    wb, out = open_book(xlsx_path), {}
    doubted = {(f["detail"].get("note"), f["detail"].get("at")) for f in findings
               if f["code"] in _NOTE_DOUBTS and f.get("detail", {}).get("note")}
    differs = {f["detail"].get("group") for f in findings if f["code"] == "RULE_READER_DIFFERS"}
    for tr in notes.get("_trace", []):
        reg = tr.region
        lines = (notes.get("note_lines") or {}).get(tr.key)
        if reg.kind not in _LINE_KINDS or not lines or not reg.title_cell:
            continue
        m = re.fullmatch(r"([A-Z]+)(\d+)", reg.title_cell)
        printed = wb[reg.sheet].cell(int(m.group(2)), column_index_from_string(m.group(1))).value
        if not isinstance(printed, str) or normalize_label(printed) != normalize_label(tr.key) \
                or not normalize_label(tr.key):
            continue
        # … and that title heads THESE rows: it sits above them with no figure
        # of another table in between (a title cell borrowed from the note above)
        figures = reg.cols("cy") + reg.cols("py")
        if not int(m.group(2)) < reg.first_row or any(
                _nonzero(wb[reg.sheet], r, c) is not None
                for r in range(int(m.group(2)) + 1, reg.first_row) for c in figures):
            continue
        if not tr.total_named or tr.total_cy is None or tr.sum_cy is None \
                or not _close(tr.sum_cy, tr.total_cy):
            continue
        if (tr.key, f"{reg.sheet}!{reg.first_row}") in doubted \
                or f"note: {normalize_label(tr.key)}" in differs:
            continue
        if any(t.key == tr.key and t is not tr for t in notes["_trace"]):
            continue                     # two regions under one title: which is the note?
        out[tr.key] = lines
    return out


# ---------------------------------------------------------------- export
_SAVE_LOCK = threading.Lock()


@contextlib.contextmanager
def _exact_floats():
    """openpyxl writes a float to 16 significant digits; a formula's result
    can need 17 (53743739.284325875), and the figure read back would differ
    in its last digit. For the length of one save, floats are written with
    repr() — the shortest text that reads back as the same number. Falls back
    to openpyxl's own writing if its writer no longer exposes the hook."""
    import openpyxl.cell._writer as writer
    real = getattr(writer, "safe_string", None)
    if real is None:
        yield
        return
    with _SAVE_LOCK:
        writer.safe_string = lambda v: repr(v) if isinstance(v, float) else real(v)
        try:
            yield
        finally:
            writer.safe_string = real


def _cell_value(v):
    """A figure as the cell value that reads back as exactly that figure: a
    whole number, a float, or (more digits than a float carries) its text."""
    if not isinstance(v, Decimal):
        return v
    if v == v.to_integral_value():
        return int(v)
    return float(v) if Decimal(repr(float(v))) == v else str(v)


def _put(ws, r, c, v):
    """Write one cell. Text is written AS text: a caption or source that
    starts with '=' (or '+', '-', '@') must never become a formula in the
    file the CS opens."""
    cell = ws.cell(r, c)
    cell.value = v
    if isinstance(v, str):
        cell.data_type = "s"
        if v[:1] in "=+-@":
            cell.quotePrefix = True      # Excel shows it as typed text, never evaluates it
    return cell


def to_standard_workbook(statements, notes, path: str) -> str:
    """Write what was read as a workbook in the tool's own template layout
    (extraction.template): one sheet per statement — Particulars, Note,
    Current year, Previous year — plus the source cell of each figure, and a
    'Notes read' sheet. extract_statements(path) returns the same captions,
    figures and note references, in the same order."""
    wb = Workbook()
    wb.remove(wb.active)
    src = lambda s: f"{s.sheet}!{s.cell}" if s is not None else None
    for section, name in SECTION_SHEETS.items():
        lines = [li for li in statements.line_items if li.section == section
                 # a repeated column heading inside the range is not a line
                 and (li.has_value() or normalize_label(li.label) not in HEADER_LABELS)]
        if not lines:
            continue
        ws = wb.create_sheet(name)
        _put(ws, 1, 1, f"{name} — as read from {statements.document}")
        for c, head in enumerate(HEADER + ["Source", "Source (prior)"], 1):
            _put(ws, 2, c, head)
        # row 3 stays empty: the rule reader takes the row under the headings
        # as a second heading row, and a year in the first caption or source
        # cell there would pass for a dated column
        for r, li in enumerate(lines, 4):
            for c, v in enumerate((li.label or None, li.note_ref, _cell_value(li.cy_value),
                                   _cell_value(li.py_value), src(li.cy_source), src(li.py_source)), 1):
                if v is not None:
                    _put(ws, r, c, v)
        for c, width in zip("ABCDEF", (52, 8, 18, 18, 22, 22)):
            ws.column_dimensions[c].width = width
    flat = flatten_notes(notes or {})
    if flat:
        ws = wb.create_sheet("Notes read")
        for c, head in enumerate(("Schedule", "Item", "Value"), 1):
            ws.cell(1, c, head)
        r = 2
        for schedule, figures in flat.items():
            for item, v in figures.items():
                _put(ws, r, 1, schedule)
                _put(ws, r, 2, item)
                _put(ws, r, 3, _cell_value(v))
                r += 1
        ws.column_dimensions["A"].width, ws.column_dimensions["B"].width = 28, 60
    meta = wb.create_sheet("_meta")
    for r, (k, v) in enumerate([("template_version", TEMPLATE_VERSION),
                                ("source_document", statements.document)]
                               + [(f"unit_{s}", u.get("unit")) for s, u in
                                  (statements.meta.get("units") or {}).items()], 1):
        _put(meta, r, 1, k)
        _put(meta, r, 2, v)
    meta.sheet_state = "hidden"
    with _exact_floats():
        wb.save(path)
    return path
