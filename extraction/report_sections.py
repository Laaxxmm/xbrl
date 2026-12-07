"""
The board's report and the auditor's report, read section by section.

An AOC-4 filing carries the board's report twice: whole (one text block) and
cut into the Section 134 disclosures MCA requires one by one (financial
summary, state of affairs, dividend, reserves, CSR, related parties, deposits,
internal financial controls, risk management, …). The uploaded documents are
also often not what their slot says: an AGM notice before the board's report,
cover pages before the auditor's report. This reader finds where each report
starts, cuts it at its headings and maps each section to its element by the
heading's words (data/report_sections.json — no element names in code).

Pure functions over .docx files. Nothing is guessed: a section the report
does not have is reported as absent; the caller decides what that means.
"""

import functools
import html
import json
import os
import re

from dataclasses import dataclass, field

CONFIG = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                      "data", "report_sections.json")
_HEADING_MAX = 160
_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
          "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12}
_NUMBERED = re.compile(r"^\s*\(?([0-9]{1,3}|[ivxlc]{1,4}|[a-z])[.)]\s*", re.I)


@functools.lru_cache(maxsize=None)
def config(path: str = CONFIG) -> dict:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def check_config(db, path: str = CONFIG) -> None:
    """Fail closed when a configured element is not in taxonomy.db."""
    cfg = config(path)["directors_report"]
    names = [s["element"] for key in ("sections", "numbers", "annexures")
             for s in cfg.get(key, [])] + cfg.get("not_present_elements", [])
    bad = sorted({n for n in names if db.element(n) is None})
    if bad:
        raise LookupError(f"report_sections.json names absent from taxonomy.db: {bad}")


def _clean(text: str) -> str:
    """A heading as words: numbering, punctuation and case dropped."""
    text = _NUMBERED.sub("", text or "")
    text = text.replace("’", "'").strip().rstrip(":").strip()
    return re.sub(r"\s+", " ", text).lower()


def _is_heading(p) -> bool:
    if p.rows:
        return False
    t = (p.text or "").strip()
    if not t or len(t) > _HEADING_MAX:
        return False
    return p.is_heading or t.endswith(":") or (t.isupper() and len(t) > 3) \
        or bool(_NUMBERED.match(t) and len(t) < 90)


def _match(patterns, text) -> bool:
    return any(re.search(p, text, re.I) for p in patterns)


@dataclass
class Block:
    """A paragraph or a table of the document, in reading order."""
    text: str
    is_heading: bool = False
    rows: list = field(default_factory=list)       # a table: rows of cell texts


def _paragraphs(path):
    """The document body in reading order: paragraphs and tables interleaved
    (a table is one block whose text is its rows joined)."""
    try:
        from docx import Document
        from docx.table import Table
        from docx.text.paragraph import Paragraph
        doc = Document(path)
    except Exception:                    # an unreadable upload: nothing found in it
        return []
    out = []
    for child in doc.element.body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            p = Paragraph(child, doc)
            style = (p.style.name or "") if p.style is not None else ""
            text = p.text.strip()
            if text:
                out.append(Block(text, "heading" in style.lower()))
        elif tag == "tbl":
            rows = []
            for r in Table(child, doc).rows:
                cells = []
                for c in r.cells:
                    t = c.text.strip()
                    if not cells or cells[-1] != t:      # merged cells repeat their text
                        cells.append(t)
                if any(cells):
                    rows.append(cells)
            if rows:
                out.append(Block("; ".join(" ".join(c for c in r if c) for r in rows),
                                 rows=rows))
    return out


def _start(paras, starts) -> int:
    """Index of the paragraph where the report proper begins, or -1."""
    for i, p in enumerate(paras):
        if _match(starts, _clean(p.text)) and len((p.text or "").strip()) <= _HEADING_MAX:
            return i
    return -1


def _table(rows) -> str:
    body = "".join("<tr>" + "".join(f"<td>{html.escape(c)}</td>" for c in r) + "</tr>"
                   for r in rows)
    return f"<table>{body}</table>"


def _span(paras) -> str:
    """Blocks as MCA's text-block HTML: one span, paragraphs separated by a
    line break, tables as tables."""
    parts, text = [], []
    for p in paras:
        if p.rows:
            if text:
                parts.append("<br />".join(text))
                text = []
            parts.append(_table(p.rows))
        elif (p.text or "").strip():
            text.append(html.escape(p.text.strip()))
    if text:
        parts.append("<br />".join(text))
    return "<span>" + "".join(parts) + "</span>" if parts else ""


def _plain(paras) -> str:
    return " ".join(p.text.strip() for p in paras if (p.text or "").strip())


def _tail(heading: str) -> str:
    """What a heading says after its title: '(B) Technology Absorption – Nil'
    -> 'Nil'. '' when it says nothing more."""
    m = re.search(r"\s[–—-]\s*(\S.*)$", heading or "")
    return m.group(1).strip() if m else ""


def report_html(path: str, source: str) -> str:
    """The report from its own start to its end, as text-block HTML — the
    whole board's report without the AGM notice before it, the auditor's
    report without the cover pages. '' when the document has no such start."""
    cfg = config().get(source) or {}
    paras = _paragraphs(path)
    i = _start(paras, cfg.get("start", []))
    if i < 0:
        return ""
    end = len(paras)
    for j in range(i + 1, len(paras)):
        if cfg.get("end") and _match(cfg["end"], _clean(paras[j].text)) and _is_heading(paras[j]):
            end = j
            break
    return _span(paras[i:end])


def find_report(paths) -> tuple:
    """(path, start index) of the first document that holds the board's
    report — whichever slot it was uploaded in. (None, -1) when none does."""
    starts = config()["directors_report"]["start"]
    for path in paths:
        if not path or not os.path.exists(path):
            continue
        paras = _paragraphs(path)
        i = _start(paras, starts)
        if i >= 0:
            return path, i
    return None, -1


def sections(paths) -> dict:
    """{element: {"value", "heading", "kind": "text"|"html"|"number"}} for
    every Section 134 disclosure the board's report holds, from the first of
    `paths` that holds a board's report. Annexures (the CSR report) are read
    too, for the CSR policy and committee."""
    cfg = config()["directors_report"]
    path, i = find_report(paths)
    if path is None:
        return {}
    paras = _paragraphs(path)
    mapped = [h for s in cfg["sections"] + cfg.get("numbers", []) + cfg.get("annexures", [])
              for h in s["headings"]]
    stops = mapped + cfg.get("boundaries", [])
    end_at = len(paras)
    for j in range(i + 1, len(paras)):
        if _is_heading(paras[j]) and _match(cfg.get("end", []), _clean(paras[j].text)):
            end_at = j
            break

    def cut(lo, hi):
        """[(heading text, body paragraphs)] between lo and hi, split at the
        headings that start a section of their own."""
        out, cur, body = [], None, []
        for p in paras[lo:hi]:
            if _is_heading(p) and _match(stops, _clean(p.text)):
                if cur is not None:
                    out.append((cur, body))
                cur, body = p.text.strip(), []
            elif cur is not None:
                body.append(p)
        if cur is not None:
            out.append((cur, body))
        return out

    found = {}

    def take(specs, parts):
        for spec in specs:
            if spec["element"] in found:
                continue
            for heading, body in parts:
                if not _match(spec["headings"], _clean(heading)):
                    continue
                if "pattern" in spec:
                    m = re.search(spec["pattern"], _plain(body), re.I)
                    if not m:
                        continue
                    n = m.group(1).lower()
                    found[spec["element"]] = {"value": int(_WORDS.get(n, n)), "heading": heading,
                                              "kind": "number"}
                elif spec.get("text"):
                    text = " ".join(t for t in (_tail(heading), _plain(body)) if t)
                    if text:
                        found[spec["element"]] = {"value": text, "heading": heading,
                                                  "kind": "text"}
                else:
                    tail = _tail(heading)
                    value = _span(([Block(tail)] if tail else []) + list(body))
                    if value:
                        found[spec["element"]] = {"value": value, "heading": heading,
                                                  "kind": "html"}
                if spec["element"] in found:
                    break

    body_parts = cut(i, end_at)
    take(cfg["sections"], body_parts)
    take(cfg.get("numbers", []), body_parts)
    take(cfg.get("annexures", []), cut(end_at, len(paras)) if end_at < len(paras) else [])
    return found


def accounting_policies(policy_html: str) -> dict:
    """{element: text-block HTML} — the accounting-policy note cut at each
    Accounting Standard's heading, each standard's part filed as the text
    block MCA asks for that standard. A standard whose part says nothing
    beyond its heading is left out."""
    cfg = config().get("accounting_policies") or {}
    if not policy_html or not cfg:
        return {}
    # the note as lines of text in reading order: a line ends at every block
    # element and every <br>; table cells are joined with " | "
    text = str(policy_html)
    text = re.sub(r"(?i)<br\s*/?>", "\n", text)
    text = re.sub(r"(?i)</(p|div|li|tr|h[1-6]|table|ul|ol)>", "\n", text)
    text = re.sub(r"(?i)</t[dh]>", " | ", text)
    text = html.unescape(re.sub(r"<[^>]+>", " ", text)).replace("\xa0", " ")
    lines = []
    for raw in text.split("\n"):
        line = " ".join(raw.replace("•", " ").split()).strip(" |")
        if line and (not lines or lines[-1] != line):
            lines.append(line)
    head = re.compile(cfg["heading"], re.I)
    parts, cur = {}, None
    for line in lines:
        m = head.match(line)
        if m:
            cur = m.group(1)
            parts.setdefault(cur, [line])
            continue
        if cur is not None and line not in parts[cur]:
            parts[cur].append(line)
    out = {}
    for number, body in parts.items():
        if len(" ".join(body[1:]).strip()) < 3:
            continue                      # a heading with nothing under it
        value = "<span>" + "<br />".join(html.escape(b) for b in body) + "</span>"
        for element in cfg.get("standards", {}).get(number, []):
            out[element] = value
    return out
