"""
Semantic validation — the layer competitors don't have (PRD 1.3).

YoY magnitude anomalies, balance-sheet sign checks, and implausible
magnitudes. All findings are WARNING/INFO: they route human attention
("look at this") without blocking generation. Every check is derived from
the data + taxonomy.db metadata — no element names are hardcoded.
"""

from decimal import Decimal

from validators.model import Finding, Severity

_EXTREME = Decimal(10) ** 15          # > 1000 trillion: data-entry error
_YOY_FACTOR = Decimal(10)             # order-of-magnitude YoY swing


def _cy_py_context_pairs(fs):
    """(current, prior) non-dimensional context ids, for instant and duration
    separately — newest two of each by date."""
    insts, durs = [], []
    for cid in fs.nondim_context_ids:
        c = fs.contexts[cid]
        if c.period[0] == "instant":
            insts.append((c.period[1], cid))
        else:
            durs.append((c.period[2], cid))
    insts.sort(reverse=True)
    durs.sort(reverse=True)
    pairs = []
    if len(insts) >= 2:
        pairs.append((insts[0][1], insts[1][1]))
    if len(durs) >= 2:
        pairs.append((durs[0][1], durs[1][1]))
    return pairs


def validate_semantic(fs, db) -> list:
    # cash outflows: subtracted in every calc relationship, all of them
    # cash-flow sums — never negative in accepted filings (P&L elements the
    # sums subtract, like tax expense, can be negative: a net tax credit)
    rel = {}
    for child, elr, w in db.con.execute("SELECT child, elr, weight FROM calculation"):
        rel.setdefault(child, []).append(w == -1 and "cashflow" in elr.lower())
    subtract_only = {c for c, oks in rel.items() if all(oks)}
    findings = []

    # YoY magnitude anomalies (the "₹2L last year, ₹2Cr this year" flag)
    for cy_ctx, py_ctx in _cy_py_context_pairs(fs):
        for (elem, ctx), cy in fs.numeric.items():
            if ctx != cy_ctx:
                continue
            py = fs.numeric.get((elem, py_ctx))
            if py is None or py == 0:
                continue
            ratio = abs(cy / py)
            if ratio >= _YOY_FACTOR or ratio <= (1 / _YOY_FACTOR):
                findings.append(Finding(
                    "YOY_ANOMALY", Severity.WARNING,
                    f"{elem} changed more than 10x year-on-year: {py} -> {cy}",
                    element=elem, context_id=cy_ctx,
                    detail={"cy": str(cy), "py": str(py)}))

    # per-fact sign + magnitude
    for f in fs.facts:
        if f.is_nil:
            continue
        d = fs.numeric.get((f.element, f.context_id))
        if d is None:
            continue
        e = db.element(f.element)
        if e is None:
            continue
        if abs(d) > _EXTREME:
            findings.append(Finding(
                "EXTREME_VALUE", Severity.WARNING,
                f"{f.element} has an implausibly large value: {d}",
                element=f.element, context_id=f.context_id))
        if (e["data_type"] == "monetaryItemType"
                and e["period_type"] == "instant" and d < 0):
            findings.append(Finding(
                "SIGN_UNUSUAL", Severity.WARNING,
                f"{f.element} is negative on the balance sheet: {d}",
                element=f.element, context_id=f.context_id))
        if d < 0 and f.element in subtract_only:
            # accepted filings never carry these negative: the taxonomy
            # subtracts them, so a negative is an outflow filed as shown
            findings.append(Finding(
                "SIGN_CONVENTION", Severity.ERROR,
                f"{f.element} is filed negative ({d}) but it is a cash "
                f"outflow the taxonomy subtracts — file the amount (positive)",
                element=f.element, context_id=f.context_id))

    return findings
