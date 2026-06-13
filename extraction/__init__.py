"""Source-document extraction (Phase 4).

Deterministic figure extraction (CLAUDE.md rule 5 / Guardrail 6): every
number comes from openpyxl/pdfplumber and carries a source coordinate so the
review screen shows the CS the original cell. The LLM is never in the numeric
path; it may only assist with label normalization and textblock boundaries.
"""
