"""
Dimension-member proposal — matcher assistance for the classification layer.

Multi-axis notes (borrowings, trade payables…) report a figure that the CS
must classify onto each of the note’s axes (e.g. a loan is Long-term, From
Directors, Unsecured). This proposes the most likely member of an axis for a
note line label, by overlap of the line’s words with each member’s taxonomy
label. It RANKS candidates; the CS confirms — it never decides, and every
member is a real axis member from taxonomy.db (Guardrail 1/2).
"""

import re

from matcher.normalize import tokens, normalize_label
from engine.namespaces import split_qname

# generic words that match many members and add noise to classification
# (kept "loan"/"deposit"/"bank" etc. — those distinctions are meaningful)
_STOP = {"and", "or", "of", "the", "for", "to", "in", "on", "at", "by", "a",
         "an", "as", "is", "from", "with", "member", "advances", "advance"}

_FTS_TOKEN = re.compile(r"[A-Za-z]{3,}")


def _stem(t: str) -> str:
    """Crude singular/plural fold so loan~loans, deposit~deposits match."""
    return t[:-1] if len(t) > 3 and t.endswith("s") else t


def _key_tokens(label: str) -> set:
    """Content tokens of a label: stemmed, with generic words dropped."""
    return {_stem(t) for t in tokens(label) if t not in _STOP}


def _standard_label(db, local):
    for lab in db.labels(local):
        if lab["role"] == "label" and lab["lang"] == "en":
            return lab["label"]
    return local


def _fts_score(query: str, text: str) -> float:
    """Simple FTS-like score: fraction of query tokens found in text.
    Used as a secondary signal when word-overlap is tied."""
    qtoks = {t.lower() for t in _FTS_TOKEN.findall(query)}
    if not qtoks:
        return 0.0
    hits = sum(1 for t in qtoks if t.lower() in text.lower())
    return hits / len(qtoks)


def propose_members(db, axis_qname: str, label: str, limit: int = 6) -> list:
    """Ranked member candidates of `axis_qname` for a line `label`. Scored by
    how much of the line’s distinctive words the member covers (stemmed,
    stopword-filtered), then by overlap fraction, then by FTS token
    coverage of the full standard label. Deterministic (no LLM); the CS
    confirms. ‘loans’/‘advances’/‘from’ are treated as noise so e.g.
    ‘Loan from Directors’ favours ‘Loans...from directors’ over ‘Deposits...’"""
    axis_local = split_qname(axis_qname)[1]
    line = _key_tokens(label)
    out = []
    for m in db.axis_members(axis_local):
        e = db.element(m)
        if e is None:
            continue
        mlabel = _standard_label(db, m)
        mt = _key_tokens(mlabel)
        if not mt:
            continue
        overlap = len(line & mt)
        coverage = overlap / (len(line) or 1)      # fraction of line covered
        jaccard = overlap / (len(line | mt) or 1)
        fts = _fts_score(label, mlabel)
        out.append({"member": e["qname"], "label": mlabel, "overlap": overlap,
                    "score": round(coverage, 4), "jaccard": round(jaccard, 4),
                    "fts": round(fts, 4)})
    out.sort(key=lambda x: (x["overlap"], x["score"], x["jaccard"], x["fts"]),
             reverse=True)
    return out[:limit]


def axis_member_options(db, axis_qname: str) -> list:
    """All members of an axis as {member (qname), label} — the full constrained
    dropdown the CS picks from when the proposal is wrong."""
    axis_local = split_qname(axis_qname)[1]
    opts = []
    for m in db.axis_members(axis_local):
        e = db.element(m)
        if e is not None:
            opts.append({"member": e["qname"], "label": _standard_label(db, m)})
    opts.sort(key=lambda x: x["label"])
    return opts


def get_axes_for_element(db, element_name: str) -> list:
    """Query taxonomy.db for all axes that dimensionally scope a given
    element. Returns a list of dicts:
    {axis_qname, axis_label, members: [{member, label}]}."""
    e = db.element(element_name)
    if e is None:
        return []
    # Walk the dimension arcs to find ELRs where this element is a domain-member,
    # then find hypercube-dimension arcs to identify axes.
    elrs_with_element = set()
    for row in db.con.execute(
        "SELECT DISTINCT elr FROM dimensions WHERE to_el=?",
        (element_name,)).fetchall():
        elrs_with_element.add(row[0])
    axes = []
    seen = set()
    for elr in elrs_with_element:
        for row in db.con.execute(
            "SELECT from_el, to_el FROM dimensions "
            "WHERE elr=? AND arcrole='hypercube-dimension'",
            (elr,)).fetchall():
            axis_local = row[1]
            if axis_local in seen:
                continue
            seen.add(axis_local)
            axis_e = db.element(axis_local)
            if axis_e is None:
                continue
            members = []
            for m in db.axis_members(axis_local):
                me = db.element(m)
                if me is not None:
                    members.append({"member": me["qname"],
                                   "label": _standard_label(db, m)})
            axes.append({"axis_qname": axis_e["qname"],
                        "axis_label": _standard_label(db, axis_local),
                        "members": members})
    return axes
