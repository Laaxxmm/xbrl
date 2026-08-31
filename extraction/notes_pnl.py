"""
P&L note extraction (Phase D3).

Breakdowns of P&L line items from their note sheets: other expenses,
employee benefit expense, cost of materials consumed. Each follows the same
pattern as extraction/notes.py (share capital, reserves, inventories) —
deterministic, no LLM, every figure carries its source cell (Guardrail 6).
"""

from dataclasses import dataclass
from decimal import Decimal
from typing import Optional

from extraction.model import SourceRef, parse_decimal
from extraction.notes import _scan, _note_value_columns, _value_near, NoteLine
from matcher.normalize import normalize_label


# ---------------------------------------------------------------- Other Expenses
@dataclass
class OtherExpensesNote:
    """Breakdown of 'Other expenses' from the P&L note. Each line is a
    separate cost category (administrative, selling, general, etc.)."""
    lines: list  # list[NoteLine]
    source: Optional[SourceRef] = None


def _extract_other_expenses_from_sheet(ws) -> Optional[OtherExpensesNote]:
    note_row = note_col = None
    for r in range(1, ws.max_row + 1):
        for c in range(1, min(ws.max_column, 6) + 1):
            v = ws.cell(r, c).value
            if isinstance(v, str) and normalize_label(v) == "other expenses":
                note_row, note_col = r, c
                break
        if note_row:
            break
    if note_row is None:
        return None
    cy_col, _ = _note_value_columns(ws, note_row)
    if cy_col is None:
        return None
    lines = []
    src = None
    for r in range(note_row + 1, min(note_row + 40, ws.max_row) + 1):
        raw = ws.cell(r, note_col).value
        text = normalize_label(raw if isinstance(raw, str) else "")
        if text == "total":
            break
        if text in ("", "particulars", "other expenses"):
            continue
        v, s = _value_near(ws, r, cy_col, lookahead=0)
        if v is not None and isinstance(raw, str):
            lines.append(NoteLine(label=raw.strip(), value=v, source=s))
            if src is None:
                src = s
    if not lines:
        return None
    return OtherExpensesNote(lines=lines, source=src)


def extract_other_expenses(xlsx_path: str) -> Optional[OtherExpensesNote]:
    """Find and read the other-expenses note from any sheet."""
    return _scan(xlsx_path, _extract_other_expenses_from_sheet)


# ---------------------------------------------------------------- Employee Benefit Expense
@dataclass
class EmployeeBenefitExpenseNote:
    """Breakdown of 'Employee benefit expense' from the P&L note."""
    lines: list  # list[NoteLine]
    source: Optional[SourceRef] = None


def _extract_employee_benefit_from_sheet(ws) -> Optional[EmployeeBenefitExpenseNote]:
    note_row = note_col = None
    for r in range(1, ws.max_row + 1):
        for c in range(1, min(ws.max_column, 6) + 1):
            v = ws.cell(r, c).value
            if isinstance(v, str) and normalize_label(v) == "employee benefit expense":
                note_row, note_col = r, c
                break
        if note_row:
            break
    if note_row is None:
        return None
    cy_col, _ = _note_value_columns(ws, note_row)
    if cy_col is None:
        return None
    lines = []
    src = None
    for r in range(note_row + 1, min(note_row + 30, ws.max_row) + 1):
        raw = ws.cell(r, note_col).value
        text = normalize_label(raw if isinstance(raw, str) else "")
        if text == "total":
            break
        if text in ("", "particulars", "employee benefit expense"):
            continue
        v, s = _value_near(ws, r, cy_col, lookahead=0)
        if v is not None and isinstance(raw, str):
            lines.append(NoteLine(label=raw.strip(), value=v, source=s))
            if src is None:
                src = s
    if not lines:
        return None
    return EmployeeBenefitExpenseNote(lines=lines, source=src)


def extract_employee_benefit_expense(xlsx_path: str) -> Optional[EmployeeBenefitExpenseNote]:
    """Find and read the employee-benefit-expense note from any sheet."""
    return _scan(xlsx_path, _extract_employee_benefit_from_sheet)


# ---------------------------------------------------------------- Cost of Materials Consumed
@dataclass
class CostOfMaterialsNote:
    """Breakdown of 'Cost of materials consumed' from the P&L note."""
    lines: list  # list[NoteLine]
    source: Optional[SourceRef] = None


def _extract_cost_of_materials_from_sheet(ws) -> Optional[CostOfMaterialsNote]:
    note_row = note_col = None
    for r in range(1, ws.max_row + 1):
        for c in range(1, min(ws.max_column, 6) + 1):
            v = ws.cell(r, c).value
            if isinstance(v, str) and normalize_label(v) == "cost of materials consumed":
                note_row, note_col = r, c
                break
        if note_row:
            break
    if note_row is None:
        return None
    cy_col, _ = _note_value_columns(ws, note_row)
    if cy_col is None:
        return None
    lines = []
    src = None
    for r in range(note_row + 1, min(note_row + 30, ws.max_row) + 1):
        raw = ws.cell(r, note_col).value
        text = normalize_label(raw if isinstance(raw, str) else "")
        if text == "total":
            break
        if text in ("", "particulars", "cost of materials consumed"):
            continue
        v, s = _value_near(ws, r, cy_col, lookahead=0)
        if v is not None and isinstance(raw, str):
            lines.append(NoteLine(label=raw.strip(), value=v, source=s))
            if src is None:
                src = s
    if not lines:
        return None
    return CostOfMaterialsNote(lines=lines, source=src)


def extract_cost_of_materials(xlsx_path: str) -> Optional[CostOfMaterialsNote]:
    """Find and read the cost-of-materials-consumed note from any sheet."""
    return _scan(xlsx_path, _extract_cost_of_materials_from_sheet)


# ---------------------------------------------------------------- Finance Costs
@dataclass
class FinanceCostsNote:
    """Breakdown of ‘Finance costs’ from the P&L note."""
    lines: list  # list[NoteLine]
    source: Optional[SourceRef] = None


def _extract_finance_costs_from_sheet(ws) -> Optional[FinanceCostsNote]:
    note_row = note_col = None
    for r in range(1, ws.max_row + 1):
        for c in range(1, min(ws.max_column, 6) + 1):
            v = ws.cell(r, c).value
            if isinstance(v, str) and normalize_label(v) == "finance costs":
                note_row, note_col = r, c
                break
        if note_row:
            break
    if note_row is None:
        return None
    cy_col, _ = _note_value_columns(ws, note_row)
    if cy_col is None:
        return None
    lines = []
    src = None
    for r in range(note_row + 1, min(note_row + 20, ws.max_row) + 1):
        raw = ws.cell(r, note_col).value
        text = normalize_label(raw if isinstance(raw, str) else "")
        if text == "total":
            break
        if text in ("", "particulars", "finance costs"):
            continue
        v, s = _value_near(ws, r, cy_col, lookahead=0)
        if v is not None and isinstance(raw, str):
            lines.append(NoteLine(label=raw.strip(), value=v, source=s))
            if src is None:
                src = s
    if not lines:
        return None
    return FinanceCostsNote(lines=lines, source=src)


def extract_finance_costs(xlsx_path: str) -> Optional[FinanceCostsNote]:
    """Find and read the finance-costs note from any sheet."""
    return _scan(xlsx_path, _extract_finance_costs_from_sheet)


# ---------------------------------------------------------------- Earnings Per Share
@dataclass
class EPSNote:
    """EPS values from the earnings-per-share note."""
    basic: Optional[Decimal] = None
    diluted: Optional[Decimal] = None
    source: Optional[SourceRef] = None


def _extract_eps_from_sheet(ws) -> Optional[EPSNote]:
    note_row = note_col = None
    for r in range(1, ws.max_row + 1):
        for c in range(1, min(ws.max_column, 6) + 1):
            v = ws.cell(r, c).value
            if isinstance(v, str) and ("earning" in normalize_label(v)
                                       and "share" in normalize_label(v)):
                note_row, note_col = r, c
                break
        if note_row:
            break
    if note_row is None:
        return None
    cy_col, _ = _note_value_columns(ws, note_row)
    if cy_col is None:
        return None
    basic = diluted = None
    src = None
    for r in range(note_row, min(note_row + 15, ws.max_row) + 1):
        raw = ws.cell(r, note_col).value
        text = normalize_label(raw if isinstance(raw, str) else "")
        v, s = _value_near(ws, r, cy_col, lookahead=1)
        if v is None:
            continue
        if basic is None and ("basic" in text or "equity" in text):
            basic, src = v, s
        elif diluted is None and "diluted" in text:
            diluted = v
    if basic is None and diluted is None:
        return None
    return EPSNote(basic=basic, diluted=diluted, source=src)


def extract_eps(xlsx_path: str) -> Optional[EPSNote]:
    """Find and read the earnings-per-share note from any sheet.
    Returns an EPSNote with basic and diluted values (either may be None)."""
    return _scan(xlsx_path, _extract_eps_from_sheet)
