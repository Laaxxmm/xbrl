"""
Dimension-member proposal — matcher assistance for the classification layer.

Multi-axis notes (borrowings, trade payables…) report a figure that the CS
must classify onto each of the note's axes (e.g. a loan is Long-term, From
Directors, Unsecured). This proposes the most likely member of an axis for a
note line label, by overlap of the line's words with each member's taxonomy
label. It RANKS candidates; the CS confirms — it never decides, and every
member is a real axis member from taxonomy.db (Guardrail 1/2).
"""

from matcher.normalize import tokens
from engine.namespaces import split_qname


def _standard_label(db, local):
    for lab in db.labels(local):
        if lab["role"] == "label" and lab["lang"] == "en":
            return lab["label"]
    return local


def propose_members(db, axis_qname: str, label: str, limit: int = 6) -> list:
    """Ranked member candidates of `axis_qname` for a line `label`. Each item:
    {member (qname), label, score, overlap}. Deterministic (no LLM)."""
    axis_local = split_qname(axis_qname)[1]
    line = set(tokens(label))
    out = []
    for m in db.axis_members(axis_local):
        e = db.element(m)
        if e is None:
            continue
        mlabel = _standard_label(db, m)
        mt = set(tokens(mlabel))
        if not mt:
            continue
        overlap = len(line & mt)
        union = len(line | mt) or 1
        out.append({"member": e["qname"], "label": mlabel,
                    "overlap": overlap, "score": round(overlap / union, 4)})
    out.sort(key=lambda x: (x["overlap"], x["score"]), reverse=True)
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
