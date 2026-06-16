"""
DOCX text extraction for textblock disclosures (auditor's/director's reports,
accounting policies).

Deterministic: paragraphs and tables are read verbatim from the document,
each paragraph keeping its index as provenance. The LLM is never used to
produce the text; at most it may later help choose textblock boundaries
(Guardrail 6 / rule 5). to_html() renders clean, ONCE-escaped HTML — the
engine's TextBlockFact escapes again at emission, so we do not pre-escape
into entities the way the legacy parser did.

Ported from legacy/xbrl_generator/parsers/docx_parser.py.
"""

import os
import html
from dataclasses import dataclass, field
from typing import List


@dataclass
class Paragraph:
    text: str
    index: int               # paragraph ordinal in the document (provenance)
    is_heading: bool = False
    style: str = ""


@dataclass
class DocxText:
    document: str
    paragraphs: List[Paragraph] = field(default_factory=list)
    tables: List[list] = field(default_factory=list)   # list of tables; each a list of rows; each a list of cell strings

    def plain_text(self) -> str:
        return "\n".join(p.text for p in self.paragraphs)

    def contains(self, substr: str) -> bool:
        s = substr.lower()
        return s in self.plain_text().lower()

    def to_html(self) -> str:
        """Clean HTML for a textblock fact (escaped once)."""
        parts = []
        for p in self.paragraphs:
            t = html.escape(p.text)
            parts.append(f"<p><b>{t}</b></p>" if p.is_heading else f"<p>{t}</p>")
        for table in self.tables:
            parts.append('<table class="bordered"><tbody>')
            for row in table:
                cells = "".join(f"<td>{html.escape(c)}</td>" for c in row)
                parts.append(f"<tr>{cells}</tr>")
            parts.append("</tbody></table>")
        return "".join(parts)


def extract_docx(path: str) -> DocxText:
    from docx import Document          # lazy: import only when used
    doc = Document(path)

    paragraphs = []
    for i, p in enumerate(doc.paragraphs):
        text = p.text.strip()
        if not text:
            continue
        style = p.style.name or "" if p.style else ""
        paragraphs.append(Paragraph(
            text=text, index=i, is_heading="heading" in style.lower(),
            style=style))

    tables = []
    for table in doc.tables:
        tables.append([[cell.text.strip() for cell in row.cells]
                       for row in table.rows])

    return DocxText(document=os.path.basename(path),
                    paragraphs=paragraphs, tables=tables)
