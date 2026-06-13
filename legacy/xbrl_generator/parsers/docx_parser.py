"""
DOCX Parser for XBRL Text Blocks

Extracts text content from Word documents (Directors Report, Auditors Report,
Accounting Policies) and converts to HTML-escaped format for XBRL text blocks.
"""

from pathlib import Path
from typing import Optional


def parse_docx_to_html(docx_path: str) -> str:
    """
    Parse a DOCX file and convert to HTML-escaped string for XBRL text blocks.

    Args:
        docx_path: Path to the .docx file

    Returns:
        HTML-escaped string suitable for XBRL text block facts
    """
    try:
        from docx import Document
    except ImportError:
        return "&lt;p&gt; \tDocument content not available (python-docx not installed)&lt;/p&gt;"

    path = Path(docx_path)
    if not path.exists() or not path.suffix.lower() == '.docx':
        return "&lt;p&gt; \tDocument not found&lt;/p&gt;"

    try:
        doc = Document(docx_path)
    except Exception as e:
        return f"&lt;p&gt; \tError reading document: {str(e)}&lt;/p&gt;"

    html_parts = []

    for para in doc.paragraphs:
        text = para.text.strip()
        if not text:
            continue

        # Escape HTML entities
        text = text.replace("&", "&amp;")
        text = text.replace("<", "&lt;")
        text = text.replace(">", "&gt;")
        text = text.replace('"', "&quot;")

        # Determine tag based on paragraph style
        style_name = (para.style.name or "").lower()
        if 'heading' in style_name:
            html_parts.append(f"&lt;p&gt; \t&lt;b&gt;{text}&lt;/b&gt;&lt;/p&gt;")
        else:
            html_parts.append(f"&lt;p&gt; \t{text}&lt;/p&gt;")

    # Also extract tables
    for table in doc.tables:
        html_parts.append("&lt;table class=&quot;bordered&quot;&gt;")
        html_parts.append(" \t&lt;tbody&gt;")
        for row in table.rows:
            html_parts.append(" \t\t&lt;tr&gt;")
            for cell in row.cells:
                cell_text = cell.text.strip()
                cell_text = cell_text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
                html_parts.append(f" \t\t\t&lt;td&gt; \t\t\t\t {cell_text}&lt;/td&gt;")
            html_parts.append(" \t\t&lt;/tr&gt;")
        html_parts.append(" \t&lt;/tbody&gt;")
        html_parts.append("&lt;/table&gt;")

    if not html_parts:
        return "&lt;p&gt; \tNo content&lt;/p&gt;"

    return " ".join(html_parts)


def parse_docx_plain_text(docx_path: str) -> str:
    """Extract plain text from DOCX (for previewing in the UI)."""
    try:
        from docx import Document
    except ImportError:
        return "python-docx not installed"

    path = Path(docx_path)
    if not path.exists():
        return "File not found"

    try:
        doc = Document(docx_path)
        paragraphs = [p.text.strip() for p in doc.paragraphs if p.text.strip()]
        return "\n".join(paragraphs)
    except Exception as e:
        return f"Error: {str(e)}"
