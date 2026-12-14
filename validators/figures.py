"""
Figures that contradict the filing's own words, or look entered at the
wrong scale.

MCA's validation tool checks that a figure is tagged correctly, never that it
is right: a filing can say "nothing was spent on CSR" in the signed annexure
and tag Rs 771 crore beside it, and pass. Two checks here read the filing
against itself:

  scale_findings     a tagged amount that is exactly 100x or 1000x a figure
                     written in the filing's own text — the classic "rupees
                     typed into a lakhs box" and "rupees typed into a
                     thousands box". Found in a real filing: the CSR
                     obligation of Rs 77,10,316 tagged as Rs 7,71,03,16,000.
  agreement_findings a pair of elements the filing's structure says must
                     agree, from data/mca_v51_rules.json (`cross_checks`) —
                     never named in code.

Both are WARNINGS: only the CS can say which of the two figures is right.
"""

import re
from decimal import Decimal, InvalidOperation

from validators.model import Finding, Severity

# Only amounts the text itself marks as RUPEES are compared: "Rs 77,10,316",
# "INR 77,10,316", "77,10,316/-". A figure in a table of a statement shown in
# thousands carries no such mark, and a tag 1000x it is right, not suspect.
_NUM = r"\d{1,3}(?:,\d{2,3})+(?:\.\d+)?|\d{4,}(?:\.\d+)?"
_RUPEES = re.compile(rf"(?:\u20b9|Rs\.?|INR)\s*({_NUM})|({_NUM})\s*/-", re.I)
_TAG = re.compile(r"<[^>]+>")
SCALES = (Decimal(100), Decimal(1000), Decimal(10000000))


def _dec(v):
    try:
        d = Decimal(str(v))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return d if d.is_finite() else None


def text_amounts(value) -> set:
    """Every amount a piece of the filing's text states IN RUPEES."""
    plain = _TAG.sub(" ", str(value or "")).replace("\xa0", " ")
    out = set()
    for a, b in _RUPEES.findall(plain):
        d = _dec((a or b).replace(",", ""))
        if d is not None and d != 0:
            out.add(abs(d))
    return out


def scale_findings(facts, db, limit: int = 40) -> list:
    """[Finding] for every tagged amount that is exactly 100x, 1000x or 1
    crore times a figure the filing's own text states — and whose own value
    the text does not state anywhere. Each names both numbers so the CS can
    see which is meant."""
    said, numeric = {}, []                # amount -> the texts that state it
    for f in facts:
        e = db.element(f.element)
        if e is None:
            continue
        if e.get("is_text_block") or e["data_type"] in ("stringItemType",):
            for amount in text_amounts(f.value):
                said.setdefault(amount, set()).add(f.element)
        elif f.unit_id == "INR" and not f.is_nil:
            v = _dec(f.value)
            if v:
                numeric.append((f, abs(v)))
    hits = []
    for f, v in numeric:
        if v in said:
            continue                      # the text states this very figure
        for scale in SCALES:
            if v / scale in said:
                hits.append((f, v, scale, said[v / scale]))
                break
    # A note that PRINTS its figures in thousands states many of them, each
    # exactly 1,000 below the tag: that is how the accounts are presented,
    # not a mistake. A real scale error is an isolated amount (the Skynet CSR
    # obligation). So a text that explains three or more different tagged
    # amounts at the same scale is taken as a presentation scale and left
    # alone — Syeds 2024-25 raised ten of these before this rule.
    seen = {}
    for _f, v, scale, texts in hits:
        for t in texts:
            seen.setdefault((t, scale), set()).add(v)
    out = []
    for f, v, scale, texts in hits:
        if any(len(seen[(t, scale)]) >= 3 for t in texts):
            continue
        smaller = v / scale
        out.append(Finding(
            "FIGURE_SCALE_SUSPECT", Severity.WARNING,
            f"{f.element} is filed as {v:,.0f}, exactly {scale:,.0f} times "
            f"{smaller:,.0f} — a figure this filing's own text states. "
            f"Check which is meant: an amount typed into a box that was in "
            f"thousands or lakhs comes out this way.",
            element=f.element, context_id=f.context_id))
        if len(out) >= limit:
            break
    return out


#   "?77,10,316" / "\ufffd77,10,316" — a currency symbol lost when the text was
#   written out in a single-byte encoding. Relyon's Skynet 2024-25 file carries
#   seven of these; a filing that copies such a file carries them too.
_LOST = re.compile(r"[?\ufffd](?=\s?\d{1,3}(?:,\d{2,3})+|\s?\d{4,})")


def text_findings(facts, db, limit: int = 20) -> list:
    """[Finding] for text that has lost a character before an amount."""
    out = []
    for f in facts:
        e = db.element(f.element)
        if e is None or not (e.get("is_text_block") or e["data_type"] == "stringItemType"):
            continue
        plain = _TAG.sub(" ", str(f.value or ""))
        hits = _LOST.findall(plain)
        if not hits:
            continue
        where = _LOST.search(plain)
        out.append(Finding(
            "TEXT_CHARACTER_LOST", Severity.WARNING,
            f"{f.element}: {len(hits)} amount{'s' if len(hits) != 1 else ''} in this "
            f"text begin with “?” where a rupee sign belongs — e.g. "
            f"“{plain[where.start():where.start() + 24].strip()}”. The character was "
            f"lost before the text reached this filing; retype it on Disclosures.",
            element=f.element, context_id=f.context_id))
        if len(out) >= limit:
            break
    return out


def agreement_findings(facts, contexts, db, rules) -> list:
    """[Finding] for each pair in `cross_checks` that does not agree. Rules:
    "equal" (a must equal b), "not_above" (a must not exceed b), and
    "zero_together" (either both are 0 or neither is)."""
    cfg = (rules or {}).get("cross_checks") or {}
    by_ctx = {c.id: c for c in contexts}
    plain = {}
    for f in facts:
        c = by_ctx.get(f.context_id)
        if c is None or c.dims or f.is_nil:
            continue
        v = _dec(f.value)
        if v is not None:
            plain.setdefault((f.element, c.period[-1]), v)
    dated = {}                            # (element, end) -> total across rows
    for f in facts:
        c = by_ctx.get(f.context_id)
        if c is None or not c.dims or f.is_nil:
            continue
        v = _dec(f.value)
        if v is not None:
            key = (f.element, c.period[-1])
            dated[key] = dated.get(key, Decimal(0)) + v

    def value(name, end):
        return plain.get((name, end), dated.get((name, end)))

    ends = {c.period[-1] for c in contexts if not c.dims}
    out = []
    for kind in ("equal", "not_above", "zero_together"):
        for rule in cfg.get(kind, []):
            for end in sorted(ends):
                a, b = value(rule["a"], end), value(rule["b"], end)
                if a is None or b is None:
                    continue
                bad = (kind == "equal" and a != b) \
                    or (kind == "not_above" and a > b) \
                    or (kind == "zero_together" and (a == 0) != (b == 0))
                if bad:
                    out.append(Finding(
                        "FIGURES_DISAGREE", Severity.WARNING,
                        f"{rule['a']} is {a:,.0f} and {rule['b']} is {b:,.0f} at "
                        f"{end} — {rule['says']}", element=rule["a"]))
    return out


def check(facts, contexts, db, rules=None) -> list:
    """All three checks, for the generation report."""
    return (scale_findings(facts, db) + text_findings(facts, db)
            + agreement_findings(facts, contexts, db, rules))
