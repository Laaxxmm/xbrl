"""
Calculation validation — calc-linkbase rollups + the balance-sheet equation.

Rollups are derived from taxonomy.db's calculation table, checked PER
(ELR, parent): aggregating a parent's children across all ELRs double-counts
(the same total rolls up in several linkbase roles), which would falsely flag
a correct filing. Per-ELR, every rollup present in the golden ties exactly.

The BS equation (Assets = Equity and Liabilities) is a cross-root identity
not expressed in the calc linkbase, so it comes from data/validator_rules.json
(balance_identities), DB-validated.
"""

from collections import defaultdict
from decimal import Decimal

from validators.model import Finding, Severity

# Monetary facts are rounded to the FILING's declared level (Actual / Thousands
# / Lakhs…), so each carries up to ±half a rounding unit. A rollup may drift by
# half a unit per fact involved (parent + each present child) and still be
# arithmetically honest. Drift inside that band is a WARNING, never silent: the
# MCA-accepted golden ties every rollup exactly (its filer nudged totals by
# ±1000), and its decimals="-1" lets a strict calculation processor treat any
# drift as an inconsistency.
def _rounding_half(fs, rules) -> Decimal:
    """Half the filing's rounding unit, from the level it declares. Falls back
    to '000 when the instance carries no declaration."""
    from engine.rounding import DEFAULT_LEVEL, LEVELS
    el = rules.get("rounding_element")
    level = next((str(f.value) for f in fs.facts
                  if el and f.element == el and not f.is_nil), None)
    spec = LEVELS.get(level) or LEVELS[DEFAULT_LEVEL]
    return spec["quantum"] / 2


def _calc_groups(db):
    groups = defaultdict(list)
    for elr, parent, child, w in db.con.execute(
            "SELECT elr, parent, child, weight FROM calculation"):
        groups[(elr, parent)].append((child, Decimal(str(w))))
    return groups


def validate_calculation(fs, db, rules) -> list:
    findings, warned = [], set()
    rounding_half = _rounding_half(fs, rules)
    level = next((str(f.value) for f in fs.facts
                  if rules.get("rounding_element")
                  and f.element == rules["rounding_element"] and not f.is_nil),
                 "Thousands")

    # --- per-ELR rollups, in non-dimensional contexts only ----------------
    for (elr, parent), kids in _calc_groups(db).items():
        for ctx_id in fs.nondim_context_ids:
            pv = fs.numeric.get((parent, ctx_id))
            if pv is None:
                continue
            present = [(c, w) for c, w in kids if (c, ctx_id) in fs.numeric]
            if not present:
                continue
            total = sum((w * fs.numeric[(c, ctx_id)] for c, w in present),
                        Decimal(0))
            diff = abs(pv - total)
            if diff and diff <= rounding_half * (len(present) + 1):
                if (parent, ctx_id) in warned:
                    continue
                warned.add((parent, ctx_id))
                findings.append(Finding(
                    "CALC_ROUNDING", Severity.WARNING,
                    f"{parent} ({pv}) is {diff} off the sum of its components "
                    f"({total}) in context {ctx_id} — within {level} rounding",
                    element=parent, context_id=ctx_id,
                    detail={"parent": str(pv), "sum": str(total),
                            "elr": elr.split("/")[-1], "present": len(present)}))
            elif diff:
                parts = ", ".join(f"{c} {fs.numeric[(c, ctx_id)]:,}"
                                  for c, _ in present[:6])
                zero_parts = pv and all(fs.numeric[(c, ctx_id)] == 0
                                        for c, _ in present)
                hint = (" — the printed line is mapped to this total while its "
                        "filed part is 0; map the line to the part instead"
                        if zero_parts else "")
                findings.append(Finding(
                    "CALC_ROLLUP", Severity.ERROR,
                    f"{parent} ({pv:,}) does not equal the sum of its "
                    f"components ({total:,}) in context {ctx_id} — filed: "
                    f"{parts}{hint}",
                    element=parent, context_id=ctx_id,
                    detail={"parent": str(pv), "sum": str(total),
                            "elr": elr.split("/")[-1],
                            "present": len(present), "children": len(kids),
                            "parts": [[c, str(fs.numeric[(c, ctx_id)])]
                                      for c, _ in present]}))

    # --- balance identities (e.g. Assets = Equity and Liabilities) --------
    # An identity is an ERROR unless the rules file says otherwise: a
    # cross-statement agreement that can be legitimately different (the
    # cash-flow closing balance vs the balance-sheet cash line) is a WARNING
    # the CS reads, not a block.
    for bi in rules.get("balance_identities", []):
        tol = Decimal(str(bi.get("tolerance", 0)))
        period = bi.get("period_type")
        severity = (Severity.WARNING if str(bi.get("severity", "")).upper()
                    == "WARNING" else Severity.ERROR)
        code = bi.get("code") or "BS_EQUATION"
        for ctx_id, ctx in fs.contexts.items():
            if ctx.dims:
                continue
            if period and ctx.period[0] != period:
                continue
            left = [fs.numeric.get((e, ctx_id)) for e in bi["left"]]
            right = [fs.numeric.get((e, ctx_id)) for e in bi["right"]]
            if any(v is None for v in left) or any(v is None for v in right):
                continue                       # only check when fully present
            L, R = sum(left, Decimal(0)), sum(right, Decimal(0))
            if abs(L - R) > tol:
                findings.append(Finding(
                    code, severity,
                    f"{bi['description']}: {L} vs {R} (difference {abs(L - R)}) "
                    f"in context {ctx_id}",
                    context_id=ctx_id,
                    detail={"left": str(L), "right": str(R), "id": bi["id"]}))
            elif L != R:
                # inside our rounding band, but MCA allows no difference at
                # all ("'EquityAndLiabilities' should be equal to 'Assets'",
                # Syeds 2024-25 I_PY, out by 1,000 and reported by nobody)
                findings.append(Finding(
                    code + "_ROUNDING", Severity.WARNING,
                    f"{bi['description']}: {L} vs {R} (difference {abs(L - R)}) "
                    f"in context {ctx_id}. This is inside the filing's rounding, "
                    f"but MCA's validation tool allows no difference at all and "
                    f"will reject it — correct the workbook's column so it adds up.",
                    context_id=ctx_id,
                    detail={"left": str(L), "right": str(R), "id": bi["id"]}))
    return findings
