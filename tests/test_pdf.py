"""Smoke tests for extraction.pdf — deterministic table extraction + page
provenance. Figure-level reconciliation is intentionally NOT asserted here:
the bundled golden PDF is the XBRL-rendered readout, not audited statements
(see extraction/pdf.py)."""

import os

import pytest

from extraction.pdf import extract_tables

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PDF = os.path.join(REPO_ROOT, "data", "clients", "U51909KA2021PTC153732",
                   "filings", "2024-25", "source",
                   "Syeds Modern Rice Mills Financials310325.pdf")


@pytest.fixture(scope="module")
def head():
    # first two pages carry the identity table; bounded for speed
    return extract_tables(PDF, max_pages=2)


def test_extracts_table_rows(head):
    assert len(head.line_items) > 5


def test_recovers_identity_labels(head):
    labels = " || ".join(li.norm_label for li in head.line_items)
    assert "name of company" in labels
    assert "corporate identity number" in labels


def test_every_row_has_page_provenance(head):
    for li in head.line_items:
        assert isinstance(li.row, int) and li.row >= 1
        if li.cy_value is not None:
            assert li.cy_source and li.cy_source.page == li.row
            assert li.cy_source.document.endswith(".pdf")


def test_targeted_page_selection():
    only_pg1 = extract_tables(PDF, pages=[1])
    assert only_pg1.line_items
    assert {li.row for li in only_pg1.line_items} == {1}
