"""
Layout-driven reading of a financial-statement workbook (Stream H).

    layout     = read_layout(xlsx)                   # AI: where things are
    statements = read_statements(xlsx, layout)       # code: the figures
    notes      = read_notes(xlsx, layout)
    findings   = verify(xlsx, layout, statements, notes)     # arithmetic: the proof
    to_standard_workbook(statements, notes, out_path)        # "how we read it"

The AI half is extraction/layout_ai.py (figures masked, coordinates only,
validated against the workbook); the deterministic half is
extraction/layout_read.py. This module is the one import the pipeline needs.
"""

from extraction.layout_ai import (                                   # noqa: F401
    LAYOUT_MODEL, STATEMENT_KINDS, NOTE_KINDS, UNITS, SHEET_ROLES, COLUMN_ROLES,
    PPE_ROLES, HOLDER_ROLES, ROW_ROLES, Column, Region, Layout,
    describe_workbook, mask_text, read_layout)
from extraction.layout_read import (                                 # noqa: F401
    SECTION_SHEETS, read_statements, read_notes, verify, compare_with_rules,
    flatten_notes, rule_notes, proven_note_lines, to_standard_workbook)
