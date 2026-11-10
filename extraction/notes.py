"""
Note-schedule extraction (Phase 7).

The primary statements (BS/PL/CFS) carry one figure per line; the *notes*
break those figures down — share capital by class, reserves by component, PPE
movement, etc. — and those breakdowns are what populate the dimensional
contexts in the filing. This module reads them deterministically, one note at
a time, each figure keeping its source cell (Guardrail 6 / rule 5).

First note: share capital. The number of shares is taken as value ÷ par value
(the prose share counts are often mistyped); this is exactly how the figure is
reported in the instance and reconciles to the golden.
"""

import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Optional

from openpyxl.utils import get_column_letter

from extraction.model import SourceRef, parse_decimal
from matcher.normalize import normalize_label
from extraction.grid import open_book

_YEAR = re.compile(r"(?:19|20)\d{2}")
PAR = re.compile(r"(?:face value|par value)\s*of\s*rs\.?\s*([\d,]+)", re.I)


def _mul(v, k):
    return None if v is None else v * k


@dataclass
class ShareCapitalNote:
    class_label: str                 # e.g. "Equity shares"
    par_value: Decimal
    authorised_value: Optional[Decimal]
    issued_value: Optional[Decimal]
    authorised_shares: Optional[Decimal]
    issued_shares: Optional[Decimal]
    source: SourceRef                # the issued-capital cell
    scale: int = 1                   # rupees per unit the note is written in

    def scaled(self, k: int):
        """Convert a note written in '000 / lakhs to rupees (in place); share
        counts follow from value ÷ par."""
        self.scale, k = self.scale * k, Decimal(k)
        self.authorised_value = _mul(self.authorised_value, k)
        self.issued_value = _mul(self.issued_value, k)
        self.authorised_shares = (self.authorised_value / self.par_value) if self.authorised_value else None
        self.issued_shares = (self.issued_value / self.par_value) if self.issued_value else None
        return self

    def as_schedule_entry(self, member: str) -> dict:
        """Shape the note into a share_capital_classes schedule entry."""
        return {
            "member": member,
            "share_capital": self.issued_value,
            "value_shares_authorised": self.authorised_value,
            "shares_authorised": self.authorised_shares,
            "value_shares_issued": self.issued_value,
            "shares_issued": self.issued_shares,
            "value_shares_subscribed_fully_paid": self.issued_value,
            "shares_subscribed_fully_paid": self.issued_shares,
            "par_value_per_share": self.par_value,
        }


def _find_title(ws, title_norm, start=1):
    """(row, col) of a note title cell — normalised text equal to title_norm
    in the first columns — at or below `start`, else (None, None)."""
    for r in range(start, ws.max_row + 1):
        for c in range(1, min(ws.max_column, 6) + 1):
            v = ws.cell(r, c).value
            if isinstance(v, str) and normalize_label(v) == title_norm:
                return r, c
    return None, None


def _row_text(ws, r, c0, width=4):
    """(raw, normalised) label of a note row: the first text cell from the
    note's title column rightwards — note layouts often indent line labels
    one or two columns in from the title (HPL)."""
    for c in range(c0, c0 + width):
        v = ws.cell(r, c).value
        if isinstance(v, str) and v.strip() and not re.fullmatch(r"\(?[a-z0-9ivx]{1,4}[).]", v.strip(), re.I):
            return v, normalize_label(v)
    return None, ""


def _note_value_columns(ws, start, span=4):
    """Current/previous-year columns for a note's sub-table, by the years in
    the few header rows under the note title (current year = max year) — or,
    failing that, in the nearest header rows ABOVE it (notes annexed under a
    statement share one 'Particulars / 31.03.2025' header, Skynet)."""
    body = range(start, min(start + 30, ws.max_row) + 1)

    def year_cols(r0, r1):
        """Columns dated in rows r0..r1-1 that ALSO carry figures in the note
        — a year inside a description ('(2023 : 10,000,000) Equity shares')
        doesn't make a text column a year column."""
        dated, out = [], []
        for c in range(1, ws.max_column + 1):
            # header TEXT only: a figure like 19525.64 in the body must never
            # read as the year 1952 (Skynet's inventories note took last
            # year's column that way)
            text = " ".join(t for t in (header_text(ws.cell(r, c).value)
                                        for r in range(max(r0, 1), r1)) if t)
            years = _YEAR.findall(text)
            if not years:
                continue
            dated.append(max(int(y) for y in years))
            if any(isinstance(ws.cell(r, c).value, (int, float))
                   and not isinstance(ws.cell(r, c).value, bool) for r in body):
                out.append((c, dated[-1]))
        # a header whose newest-year column carries no figures here belongs
        # to another table (a shareholding pattern above): keep looking
        if dated and max(dated) not in {y for _, y in out}:
            return []
        return out
    cols = year_cols(start, start + span)
    for up in range(1, 250):                  # up to the shared header
        if cols:
            break
        cols = year_cols(start - up - 1, start - up + 1)
    cols.sort(key=lambda x: x[1], reverse=True)
    cy = cols[0][0] if cols else None
    py = cols[1][0] if len(cols) > 1 else None
    return cy, py


def _value_near(ws, label_row, value_col, lookahead=3):
    """First numeric value in `value_col` on the label row or the next rows."""
    for r in range(label_row, label_row + lookahead + 1):
        v = parse_decimal(ws.cell(r, value_col).value)
        if v is not None:
            return v, SourceRef(document=None, sheet=ws.title,
                                cell=f"{get_column_letter(value_col)}{r}")
    return None, None


def _extract_from_sheet(ws, start=1) -> Optional[ShareCapitalNote]:
    note_row, note_col = _find_title(ws, "share capital", start)
    if note_row is None:
        return None

    cy_col, _ = _note_value_columns(ws, note_row)
    if cy_col is None:
        return None

    authorised = issued = None
    auth_src = issued_src = None
    par = None
    for r in range(note_row, min(note_row + 30, ws.max_row) + 1):
        raw, text = _row_text(ws, r, note_col)
        if isinstance(raw, str) and par is None:
            m = PAR.search(raw)
            if m:
                par = Decimal(m.group(1).replace(",", ""))
        if authorised is None and "authorised" in text:
            authorised, auth_src = _value_near(ws, r, cy_col)
        if issued is None and "issued" in text and ("subscribed" in text or "paid" in text):
            issued, issued_src = _value_near(ws, r, cy_col)
    if issued is None and authorised is None:
        return None

    par = par or Decimal(10)         # equity par defaults to Rs.10 if unstated
    return ShareCapitalNote(
        class_label="Equity shares", par_value=par,
        authorised_value=authorised, issued_value=issued,
        authorised_shares=(authorised / par) if authorised else None,
        issued_shares=(issued / par) if issued else None,
        source=issued_src or auth_src)


def extract_share_capital(xlsx_path: str, statement_sheets=()) -> Optional[ShareCapitalNote]:
    """Find and read the share-capital note from any sheet of the workbook."""
    return _scan(xlsx_path, _extract_from_sheet, statement_sheets)


# ---------------------------------------------------------------- reserves
MOVES = ("profit", "other", "dividend", "transfer_gr", "bonus")


@dataclass
class ReservesNote:
    """One reserve component (Surplus, General reserve…) of the reserves note:
    {kind: figure} per year — opening, profit, other (signed effect),
    dividend / transfer_gr / bonus (appropriated amounts), closing."""
    component_label: str             # e.g. "Surplus in the Statement of Profit and Loss"
    cy: dict
    py: dict
    source: SourceRef
    scale: int = 1

    def scaled(self, k: int):
        self.scale, k = self.scale * k, Decimal(k)
        for y in (self.cy, self.py):
            for key, v in list(y.items()):
                y[key] = _mul(v, k)
        return self

    opening = property(lambda self: self.cy.get("opening"))
    profit = property(lambda self: self.cy.get("profit"))
    closing = property(lambda self: self.cy.get("closing"))

    @staticmethod
    def _year(y: dict) -> dict:
        out = {"reserves_closing": y.get("closing")}
        if any(k in y for k in MOVES):
            p, oa, d, t, b = (y.get(k, 0) for k in MOVES)
            out.update(profit=y.get("profit"), additions=p + oa, other_additions=oa,
                       other_appropriations=0, transfer_general_reserve=t,
                       dividend=d or None, appropriations_dividend=d + t,
                       appropriation_bonus=b, changes=p + oa - d - t - b)
        elif y.get("closing") is not None and y.get("opening") is not None:
            out["changes"] = y["closing"] - y["opening"]     # balances only (HPL)
        return out

    def rollforward_gap(self, year="cy"):
        """closing - (opening + the year's movements), when the note shows
        all three; None otherwise. Non-zero = the note doesn't add up."""
        y = getattr(self, year)
        e = self._year(y)
        if y.get("opening") is None or y.get("closing") is None or "additions" not in e:
            return None
        return y["closing"] - y["opening"] - e["changes"]

    def as_schedule_entry(self, member: str) -> dict:
        entry = {"member": member, **self._year(self.cy), "py": self._year(self.py)}
        if self.py.get("opening") is not None:              # balance a year earlier
            entry["ppy"] = {"reserves_closing": self.py["opening"]}
        return entry


def _reserve_kind(text: str, transfer_ctx: bool):
    """What a reserves-note row is: a movement kind, 'transfer_heading',
    or None (a component heading)."""
    if any(w in text for w in ("opening", "as per last balance sheet", "beginning",
                               "brought forward")):
        return "opening"
    if any(w in text for w in ("closing", "balance at the end", "carried forward")):
        return "closing"
    if ("profit" in text or "loss" in text) and ("year" in text or "period" in text) \
            and "transferred from" not in text:
        return "profit"
    if "dividend" in text:
        return "dividend"
    if "bonus" in text:
        return "bonus"
    if "general reserve" in text and (transfer_ctx or ("transfer" in text and "from" not in text)):
        return "transfer_gr"
    if re.fullmatch(r"(transferred|transfer) to", text):
        return "transfer_heading"
    if transfer_ctx or text.split()[0] in ("add", "less", "transferred", "transfer"):
        return "other"
    return None


def _extract_reserves_from_sheet(ws, start=1) -> Optional[list]:
    """Every reserve component of the note, both years. Reads three layouts:
    one Surplus block closed by its Total (Syeds); a block per component
    with opening / profit / transfers / closing rows (Skynet); a list of
    components with their balances (HPL)."""
    note_row, note_col = _find_title(ws, "reserves and surplus", start)
    if note_row is None:
        return None
    cy_col, py_col = _note_value_columns(ws, note_row)
    if cy_col is None:
        return None
    comps, cur, transfer_ctx = [], None, False
    for r in range(note_row + 1, min(note_row + 60, ws.max_row) + 1):
        raw, text = _row_text(ws, r, note_col)
        if not text:
            continue
        if text == "particulars" or re.match(r"(note|sch)\b", text):
            if comps:
                break                        # the next note's header
            continue
        vals = {"cy": parse_decimal(ws.cell(r, cy_col).value),
                "py": parse_decimal(ws.cell(r, py_col).value) if py_col else None}
        src = SourceRef(document=None, sheet=ws.title,
                        cell=f"{get_column_letter(cy_col)}{r}")
        if text.startswith("total"):         # one block: its total is its closing
            if len(comps) == 1 and "closing" not in cur["cy"]:
                for y in ("cy", "py"):
                    if vals[y] is not None:
                        cur[y]["closing"] = vals[y]
                cur["src"] = src
            break
        kind = _reserve_kind(text, transfer_ctx)
        if kind == "transfer_heading":
            transfer_ctx = True
            continue
        if kind is None:                     # a component heading (+ balance, HPL)
            cur = {"label": raw.strip().rstrip(":").strip(), "cy": {}, "py": {}, "src": None}
            comps.append(cur)
            transfer_ctx = False
            kind = "closing"
        if cur is None:
            continue
        for y, v in vals.items():
            if v is None:
                continue
            if kind == "other" and (transfer_ctx or text.startswith("less")):
                v = -abs(v)                  # transferred out / less: reduces it
            elif kind in ("dividend", "transfer_gr", "bonus"):
                v = abs(v)                   # appropriated amounts
            cur[y][kind] = cur[y].get(kind, 0) + v if kind in MOVES else v
        if kind == "closing" and any(v is not None for v in vals.values()):
            cur["src"] = src
            transfer_ctx = False
    out = []
    for c in comps:
        if not any(c["cy"].values()) and not any(c["py"].values()):
            continue                         # an empty component (no reserve)
        if "opening" not in c["cy"] and "closing" in c["py"]:
            c["cy"]["opening"] = c["py"]["closing"]
        out.append(ReservesNote(c["label"], c["cy"], c["py"], c["src"]))
    return out or None


def extract_reserves(xlsx_path: str, statement_sheets=()) -> list:
    """Every reserve component of the reserves-and-surplus note, from any
    sheet ([] when there is none)."""
    return _scan(xlsx_path, _extract_reserves_from_sheet, statement_sheets) or []


# ---------------------------------------------------------------- inventories
@dataclass
class InventoriesNote:
    component_label: str             # e.g. "Closing stock"
    value: Optional[Decimal]
    source: SourceRef
    total: Optional[Decimal] = None  # the note's total (all components)
    scale: int = 1

    def scaled(self, k: int):
        self.scale, k = self.scale * k, Decimal(k)
        self.value, self.total = _mul(self.value, k), _mul(self.total, k)
        return self

    def as_schedule_entry(self, member: str) -> dict:
        return {"member": member, "inventories": self.value}


def _extract_inventories_from_sheet(ws, start=1) -> Optional[InventoriesNote]:
    note_row, note_col = _find_title(ws, "inventories", start)
    if note_row is None:
        return None
    cy_col, _ = _note_value_columns(ws, note_row)
    if cy_col is None:
        return None

    component = value = src = total = None
    parts = []
    for r in range(note_row + 1, min(note_row + 12, ws.max_row) + 1):
        raw, text = _row_text(ws, r, note_col)
        v, s = _value_near(ws, r, cy_col, lookahead=0)
        if text == "total" or (not text and v is not None and parts):
            total = v                     # the note's own total (labelled or not)
            break
        if text in ("", "particulars", "inventories"):
            continue
        if v is not None:
            parts.append(v)
        if v and value is None:           # first stock component carrying stock
            component, value, src = raw, v, s
    if value is None:
        return None
    return InventoriesNote(component_label=component or "Closing stock",
                           value=value, source=src,
                           total=total if total is not None else sum(parts))


def extract_inventories(xlsx_path: str, statement_sheets=()) -> Optional[InventoriesNote]:
    """Find and read the inventories note from any sheet."""
    return _scan(xlsx_path, _extract_inventories_from_sheet, statement_sheets)


# ---------------------------------------------------------------- PPE schedule
@dataclass
class PPEAssetClass:
    label: str                       # e.g. "Plant & Machinery"
    gross_closing: Decimal
    accumulated_closing: Decimal
    source: SourceRef                # the gross-closing cell
    # movement (optional — only when the schedule exposes the columns)
    gross_opening: Optional[Decimal] = None
    additions: Optional[Decimal] = None
    disposals: Optional[Decimal] = None
    accumulated_opening: Optional[Decimal] = None
    depreciation: Optional[Decimal] = None
    scale: int = 1

    def scaled(self, k: int):
        self.scale, k = self.scale * k, Decimal(k)
        for f in ("gross_closing", "accumulated_closing", "gross_opening", "additions",
                  "disposals", "accumulated_opening", "depreciation"):
            setattr(self, f, _mul(getattr(self, f), k))
        return self


_YEAR_WORD = re.compile(r"\b((?:19|20)\d{2})\b")
_LABEL_HEADS = ("particulars", "description", "assets", "asset", "name of asset",
                "name of the asset", "class of assets", "nature of assets")
ENUM = re.compile(r"^\s*\(?(?:[ivxlc]+|\d+|[a-z])\s*[).]\s*", re.I)


def header_text(v) -> str:
    """Header cell as text; a year typed as a number (2024) counts."""
    if isinstance(v, str):
        return normalize_label(v)
    if hasattr(v, "year"):                       # a real date cell
        return str(v.year)
    if isinstance(v, int) and 1990 <= v <= 2100:
        return str(v)
    return ""


def _ppe_role(own: str, band: str):
    """(kind, role) of a schedule column from its own header text, the band
    over it (COST / DEPRECIATION / NET BLOCK) breaking ties: kind 'gross' or
    'acc'; role additions / disposals / depreciation / ('balance', key) — or
    None for a column the filing doesn't take (net, rates, adjustments)."""
    has = lambda t, *ws: any(w in t for w in ws)
    if re.search(r"\bnet\b", own):
        return None
    if has(own, "deprec", "amorti", "upto", "up to", "till"):
        kind = "acc"
    elif has(own, "gross", "cost"):
        kind = "gross"
    elif re.search(r"\bnet\b", band):
        return None
    else:
        kind = "acc" if has(band, "deprec", "amorti") else "gross"
    if has(own, "rate", "useful", "life", "method"):
        return None
    if "addition" in own:
        return kind, "additions" if kind == "gross" else "depreciation"
    if has(own, "deletion", "deduction", "disposal", "sale", "sold", "discard",
           "withdraw", "written off"):
        return kind, "disposals" if kind == "gross" else None
    if has(own, "adjust", "revaluation", "impairment", "business combination",
           "acquired", "transfer", "reclass", "retained"):
        return None
    if kind == "acc" and has(own, "for the year", "for the period", "charge",
                             "during the year", "provided"):
        return kind, "depreciation"
    years = [int(y) for y in _YEAR_WORD.findall(own)]
    if years:
        return kind, ("balance", max(years))
    if has(own, "opening", "beginning"):
        return kind, ("balance", float("-inf"))
    if has(own, "closing", "end of"):
        return kind, ("balance", float("inf"))
    return None


def _extract_ppe_from_sheet(ws, start=1) -> Optional[list]:
    """The fixed-assets schedule on a sheet, found by its header (a column of
    additions and a depreciation band), each column read by what its own
    header says — 'Balances as on 31/03/2025' (Syeds), 'As on 1st April
    2024' under COST (Skynet), 'Depreciation till 31/03/2023' (HPL). Classes
    run to the Total (intangible assets and CWIP are other schedules)."""
    ncol = min(ws.max_column, 30)
    texts = lambda r: [(c, header_text(ws.cell(r, c).value)) for c in range(1, ncol + 1)]
    for add_row in range(start, min(start + 200, ws.max_row) + 1):
        if any("addition" in t for _, t in texts(add_row)):
            rows = _ppe_grid(ws, start, add_row, ncol, texts)
            if rows:
                return rows
    return None


def _ppe_grid(ws, start, add_row, ncol, texts):
    band_words = ("gross", "cost", "deprec", "block", *_LABEL_HEADS)
    hr = add_row
    for r in range(add_row - 1, max(start, add_row - 3) - 1, -1):
        if any(any(w in t for w in band_words) for _, t in texts(r)):
            hr = r
    if not any("deprec" in t for r in range(hr, add_row + 3) for _, t in texts(r)):
        return None
    label_col = next((c for r in range(hr, add_row + 3) for c, t in texts(r)
                      if t in _LABEL_HEADS), None)
    if label_col is None:
        return None

    def is_data(r):
        lab = ws.cell(r, label_col).value
        return isinstance(lab, str) and lab.strip() and sum(
            parse_decimal(ws.cell(r, c).value) is not None
            for c in range(label_col + 1, ncol + 1)) >= 2
    first = next((r for r in range(add_row + 1, min(add_row + 15, ws.max_row) + 1)
                  if is_data(r)), None)
    if first is None:
        return None
    cols, balances = {}, {"gross": [], "acc": []}
    for c in range(label_col + 1, ncol + 1):
        own = " ".join(t for t in (header_text(ws.cell(r, c).value)
                                   for r in range(hr, first)) if t)
        if not own:
            continue
        band = []
        for r in range(hr, first):                # the band cell over this column
            for cc in range(c, label_col, -1):
                t = header_text(ws.cell(r, cc).value)
                if t:
                    band.append(t)
                    break
        role = _ppe_role(own, " ".join(band))
        if role is None or role[1] is None:
            continue
        kind, what = role
        if isinstance(what, tuple):
            balances[kind].append((what[1], c))
        else:
            cols.setdefault(what, c)
    for kind in ("gross", "acc"):
        b = sorted(balances[kind])
        if b:
            cols[f"{kind}_close"] = b[-1][1]
            if len(b) > 1:
                cols[f"{kind}_open"] = b[0][1]
    if not (cols.get("gross_close") and cols.get("acc_close")):
        return None
    rows = []
    for r in range(first, min(first + 60, ws.max_row) + 1):
        raw = ws.cell(r, label_col).value
        text = normalize_label(raw if isinstance(raw, str) else "")
        if text.startswith("total") or "intangible" in text or "capital work" in text:
            break
        if not text:
            continue
        get = lambda key: parse_decimal(ws.cell(r, cols[key]).value) if key in cols else None
        gross = get("gross_close")
        if gross is None:
            continue
        rows.append(PPEAssetClass(
            label=ENUM.sub("", raw).strip(), gross_closing=gross,
            accumulated_closing=get("acc_close") or Decimal(0),
            gross_opening=get("gross_open"), additions=get("additions"),
            disposals=get("disposals"), accumulated_opening=get("acc_open"),
            depreciation=get("depreciation"),
            source=SourceRef(None, ws.title, f"{get_column_letter(cols['gross_close'])}{r}")))
    return rows or None


def extract_ppe_schedule(xlsx_path: str, statement_sheets=()) -> list:
    """Asset-class rows of the PPE/fixed-assets movement note: closing gross
    block and closing accumulated depreciation per class (plus the movement
    columns the schedule has), with source cells. Net is derived (gross -
    accumulated) at generation so it ties at '000."""
    return _scan(xlsx_path, _extract_ppe_from_sheet, statement_sheets) or []


# ---------------------------------------------------------------- shareholders
_HOLDERS_TITLE = re.compile(r"name of (the )?share ?holders?|share ?holders? holding more than"
                            r"|shareholding pattern|(details|particulars) of share ?holders")


@dataclass
class Shareholder:
    name: str
    shares: Optional[Decimal]
    percentage: Decimal              # a fraction of the company: 0.8195
    source: SourceRef                # the holding-% cell


def _extract_holders_from_sheet(ws, start=1) -> Optional[list]:
    """Shareholders holding more than 5% (Schedule III), this year's
    columns: the table under 'Name of Shareholders' / 'Shareholding pattern'
    / 'Particulars of shareholders holding more than 5%'. Percentages
    written as 81.95 are read as the fraction 0.8195."""
    ncol = min(ws.max_column, 20)
    for t in range(start, ws.max_row + 1):
        hit = next((c for c in range(1, ncol + 1) if isinstance(ws.cell(t, c).value, str)
                    and _HOLDERS_TITLE.search(normalize_label(ws.cell(t, c).value))), None)
        if hit is None:
            continue
        pct, shares = {}, {}                      # year -> column
        for r in range(t, t + 5):
            for c in range(hit + 1, ncol + 1):
                v = ws.cell(r, c).value
                if not isinstance(v, str):
                    continue
                low = v.lower()
                years = []
                for rr in range(t, r + 1):        # the column's dated header
                    for cc in range(c, hit, -1):
                        h = ws.cell(rr, cc).value
                        if isinstance(h, str) and _YEAR_WORD.search(h):
                            years += [int(y) for y in _YEAR_WORD.findall(h)]
                            break
                y = max(years) if years else 0
                if "%" in low or "percent" in low or low.strip().endswith("holding"):
                    pct.setdefault(y, c)
                elif "shares" in low and ("no" in low or "number" in low or "held" in low):
                    shares.setdefault(y, c)
        if not pct:
            continue
        year = max(pct)
        pc, sc = pct[year], shares.get(year)
        rows = []
        for r in range(t + 1, min(t + 40, ws.max_row) + 1):
            raw, text = _row_text(ws, r, hit)
            p = parse_decimal(ws.cell(r, pc).value)
            if text.startswith("total") or (p is not None and not text):
                break                             # the total (labelled or not)
            if p is None or not text:
                continue                          # header / share-class heading
            rows.append([raw.strip(), parse_decimal(ws.cell(r, sc).value) if sc else None,
                         p, SourceRef(None, ws.title, f"{get_column_letter(pc)}{r}")])
        scale = 100 if rows and max(p for _, _, p, _ in rows) > 1 else 1
        holders = [Shareholder(n, s, (p / scale).quantize(Decimal("0.0001")), src)
                   for n, s, p, src in rows if p / scale > Decimal("0.05")]
        if holders:
            return holders
    return None


def extract_shareholders(xlsx_path: str, statement_sheets=()) -> list:
    """Shareholders holding more than 5%, from the share-capital note."""
    return _scan(xlsx_path, _extract_holders_from_sheet, statement_sheets) or []


# ---------------------------------------------------------------- generic note lines
@dataclass
class NoteLine:
    """One value-bearing line of a note (label + figure + source), for notes
    whose dimensional classification the CS confirms (borrowings, payables…).
    py_value carries the prior-year figure when the note exposes a PY column
    (used by the footnote tie-out); existing callers read label/value only."""
    label: str
    value: Decimal
    source: SourceRef
    py_value: Optional[Decimal] = None


def _extract_lines_from_sheet(ws, note_title_norm):
    note_row = note_col = None
    for r in range(1, ws.max_row + 1):
        for c in range(1, min(ws.max_column, 6) + 1):
            v = ws.cell(r, c).value
            if isinstance(v, str) and normalize_label(v) == note_title_norm:
                note_row, note_col = r, c
                break
        if note_row:
            break
    if note_row is None:
        return None
    cy_col, py_col = _note_value_columns(ws, note_row)
    if cy_col is None:
        return None
    lines = []
    for r in range(note_row + 1, min(note_row + 40, ws.max_row) + 1):
        raw = ws.cell(r, note_col).value
        text = normalize_label(raw if isinstance(raw, str) else "")
        if text == "total":
            break                          # note ends at its total
        if text in ("", "particulars", note_title_norm):
            continue
        v, s = _value_near(ws, r, cy_col, lookahead=0)
        if v is not None and isinstance(raw, str):
            pv = _value_near(ws, r, py_col, lookahead=0)[0] if py_col else None
            lines.append(NoteLine(label=raw.strip(), value=v, source=s, py_value=pv))
    return lines or None


def extract_note_lines(xlsx_path: str, note_title: str) -> list:
    """Value-bearing lines of a named note (e.g. 'Long-term borrowings'),
    each label + figure + source cell. The CS classifies each onto the note's
    dimension axes; the figure is deterministic, the classification is judgment."""
    import os
    from extraction.excel import _SECTION_ALIASES
    primary = {normalize_label(a) for al in _SECTION_ALIASES.values() for a in al}
    nt = normalize_label(note_title)
    wb = open_book(xlsx_path)
    try:
        for ws in wb.worksheets:
            if normalize_label(ws.title) in primary:
                continue
            lines = _extract_lines_from_sheet(ws, nt)
            if lines:
                doc = os.path.basename(xlsx_path)
                return [NoteLine(l.label, l.value,
                                 SourceRef(doc, l.source.sheet, l.source.cell),
                                 py_value=l.py_value)
                        for l in lines]
    finally:
        wb.close()
    return []


# ---------------------------------------------------------------- totals and units
SCALES = (1, 1000, 100000, 10000000)     # rupees, '000, lakhs, crores


def note_totals(kind, notes):
    """(current-year total, prior-year total) a note schedule carries, in
    the note's own unit — what must equal the statement line."""
    D0 = Decimal(0)
    if kind == "share_capital_classes":
        return notes.issued_value, None
    if kind == "reserves_components":
        cy = [n.cy.get("closing") for n in notes]; py = [n.py.get("closing") for n in notes]
        return (sum(v for v in cy if v is not None) if any(v is not None for v in cy) else None,
                sum(v for v in py if v is not None) if any(v is not None for v in py) else None)
    if kind == "inventory_classes":
        return notes.total if notes.total is not None else notes.value, None
    if kind == "ppe":
        cy = sum((a.gross_closing or D0) - (a.accumulated_closing or D0) for a in notes)
        py = [(a.gross_opening or D0) - (a.accumulated_opening or D0)
              for a in notes if a.gross_opening is not None]
        return cy, (sum(py) if py else None)
    return None, None


# ---------------------------------------------------------------- shared
def _below_statement(ws) -> int:
    """First row after the statement on a statement sheet."""
    from extraction.excel import _find_header_row, _statement_end
    hr, _ = _find_header_row(ws)
    return (_statement_end(ws, hr) + 1) if hr else ws.max_row + 1


def _scan(xlsx_path, extractor, statement_sheets=()):
    """Run a per-sheet extractor over the workbook; return the first hit with
    its source stamped with the document name. Statement sheets are only
    searched BELOW their statement (notes annexed under it, as Skynet does)
    and only the ones chosen for this filing (statement_sheets) — never an
    older-year copy ('Balance Sheet In Lakh'); their line items would
    otherwise shadow the note tables."""
    import os
    from extraction.excel import _SECTION_ALIASES, _section_for_sheet
    primary = {normalize_label(a) for aliases in _SECTION_ALIASES.values()
               for a in aliases}
    wb = open_book(xlsx_path)
    try:
        for ws in wb.worksheets:
            start = 1
            title = normalize_label(ws.title)
            statement = (title in primary or ws.title in statement_sheets or (
                _section_for_sheet(ws.title) and not {"note", "notes"} & set(title.split())))
            if statement:
                if ws.title not in statement_sheets:
                    continue                    # not this filing's statement sheet
                start = _below_statement(ws)
            note = extractor(ws, start)
            if note is not None:
                for n in note if isinstance(note, list) else [note]:
                    if getattr(n, "source", None):
                        n.source = SourceRef(
                            document=os.path.basename(xlsx_path),
                            sheet=n.source.sheet, cell=n.source.cell)
                return note
    finally:
        wb.close()
    return None
