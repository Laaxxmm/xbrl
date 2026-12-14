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

# generic words that match many members and add noise to classification
# (kept "loan"/"deposit"/"bank" etc. — those distinctions are meaningful)
_STOP = {"and", "or", "of", "the", "for", "to", "in", "on", "at", "by", "a",
         "an", "as", "is", "from", "with", "member", "advances", "advance"}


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


def propose_members(db, axis_qname: str, label: str, limit: int = 6) -> list:
    """Ranked member candidates of `axis_qname` for a line `label`. Scored by
    how much of the line's distinctive words the member covers (stemmed,
    stopword-filtered), then by overlap fraction. Deterministic (no LLM);
    the CS confirms. 'loans'/'advances'/'from' are treated as noise so e.g.
    'Loan from Directors' favours 'Loans...from directors' over 'Deposits...'."""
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
        out.append({"member": e["qname"], "label": mlabel, "overlap": overlap,
                    "score": round(coverage, 4), "jaccard": round(jaccard, 4)})
    out.sort(key=lambda x: (x["overlap"], x["score"], x["jaccard"]), reverse=True)
    return out[:limit]


def axis_member_options(db, axis_qname: str) -> list:
    """All members of an axis as {member (qname), label} — the full constrained
    dropdown the CS picks from when the proposal is wrong.

    The axis's DEFAULT member is never offered: XBRL forbids it in a context,
    so picking it files nothing on that axis and MCA rejects the table. Syeds
    2024-25 had all five borrowings classified under it, which cost thirteen
    validation errors."""
    axis_local = split_qname(axis_qname)[1]
    default = db.axis_default(axis_local)
    opts = []
    for m in db.axis_members(axis_local):
        e = db.element(m)
        if e is not None and m != default:
            opts.append({"member": e["qname"], "label": _standard_label(db, m)})
    opts.sort(key=lambda x: x["label"])
    return opts
