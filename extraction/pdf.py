"""
PDF table extraction (pdfplumber) — for financials delivered as PDF.

Deterministic: tables are read with pdfplumber and numeric cells parsed with
the shared parse_decimal; every figure carries its page number as provenance
(Guardrail 6). No LLM in the numeric path.

NOTE on the bundled golden PDF: data/clients/<CIN>/.../Financials310325.pdf is
the MCA *XBRL-rendered* readout (taxonomy-labelled tables), not the
accountant's audited statements — its monetary figures are not laid out as
clean table cells, so figure-level reconciliation against the golden XML is
neither clean nor meaningful (it would be circular). This module is the
general capability for a real audited-FS PDF; the Excel path
(extraction/excel.py) is the figure-accurate source for the golden client.
"""

import os

from extraction.model import LineItem, SourceRef, ExtractionResult, parse_decimal


def _clean(cell) -> str:
    return (cell or "").replace("\n", " ").strip()


def extract_tables(pdf_path: str, pages=None, max_pages=None) -> ExtractionResult:
    """Extract table rows as LineItems.

    pages: iterable of 1-based page numbers to read (default: all).
    max_pages: cap on number of pages read (applied after `pages`).
    Each row -> LineItem(label=first cell, cy/py = first two numeric cells),
    with the page recorded as provenance.
    """
    import pdfplumber

    document = os.path.basename(pdf_path)
    items = []
    with pdfplumber.open(pdf_path) as pdf:
        selected = ([p for i, p in enumerate(pdf.pages, 1) if i in set(pages)]
                    if pages is not None else list(pdf.pages))
        if max_pages is not None:
            selected = selected[:max_pages]
        for page in selected:
            pno = page.page_number          # 1-based
            for table in page.extract_tables() or []:
                for row in table or []:
                    if not row:
                        continue
                    label = _clean(row[0])
                    nums = [parse_decimal(_clean(c)) for c in row[1:]]
                    numeric = [n for n in nums if n is not None]
                    if not label and not numeric:
                        continue
                    cy = numeric[0] if numeric else None
                    py = numeric[1] if len(numeric) > 1 else None
                    items.append(LineItem(
                        label=label, section="PDF", cy_value=cy, py_value=py,
                        cy_source=SourceRef(document, page=pno) if cy is not None else None,
                        py_source=SourceRef(document, page=pno) if py is not None else None,
                        row=pno))
    return ExtractionResult(document=document, line_items=items,
                            meta={"pages_read": len(set(li.row for li in items))})
