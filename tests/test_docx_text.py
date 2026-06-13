"""Tests for extraction.docx_text — auditor/director report extraction."""

import os

import pytest

from extraction.docx_text import extract_docx, DocxText, Paragraph

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(REPO_ROOT, "data", "clients", "U51909KA2021PTC153732",
                   "filings", "2024-25", "source")
AUDIT = os.path.join(SRC, "Syed modern AUDIT REPORT - 2025.docx")
DIRECTOR = os.path.join(SRC, "Syeds Modern Director Report.docx")


@pytest.fixture(scope="module")
def audit():
    return extract_docx(AUDIT)


@pytest.fixture(scope="module")
def director():
    return extract_docx(DIRECTOR)


def test_audit_report_extracts_content(audit):
    assert len(audit.paragraphs) > 10
    assert audit.contains("Independent Auditor")
    assert audit.contains("Opinion")
    assert audit.document.endswith(".docx")


def test_director_report_extracts_content(director):
    assert len(director.paragraphs) > 10
    assert director.contains("Board of Directors") or director.contains("Director")


def test_paragraphs_carry_provenance_index(audit):
    indices = [p.index for p in audit.paragraphs]
    assert indices == sorted(indices)          # document order preserved
    assert all(isinstance(p.index, int) for p in audit.paragraphs)


def test_to_html_is_escaped_once_and_wrapped(audit):
    htmltext = audit.to_html()
    assert htmltext.startswith("<p>") or htmltext.startswith("<p><b>")
    # any literal angle brackets from the source text are escaped, so no raw
    # unescaped tag from content leaks; entities are single-escaped (no &amp;lt;)
    assert "&amp;lt;" not in htmltext
    assert "&lt;/p&gt;" not in htmltext         # we emit real <p>, not entities


def test_plain_text_join(director):
    pt = director.plain_text()
    assert isinstance(pt, str) and len(pt) > 200
    assert "\n" in pt


def test_to_html_table_structure_when_present(audit, director):
    # at least one of the reports tends to carry a table; if so it renders rows
    for doc in (audit, director):
        if doc.tables:
            html = doc.to_html()
            assert "<table" in html and "<tr>" in html and "<td>" in html
            break
