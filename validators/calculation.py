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

# residual tolerance — one '000 rounding unit; the golden ties to 0, this
# only absorbs legitimate rounding in other filings.
_ROLLUP_TOL = Decimal(1000)


def _calc_groups(db):
    groups = defaultdict(list)
    for elr, parent, child, w in db.con.execute(
            "SELECT elr, parent, child, weight FROM calculation"):
        groups[(elr, parent)].append((child, Decimal(str(w))))
    return groups


def validate_calculation(fs, db, rules) -> list:
    findings = []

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
            if abs(pv - total) > _ROLLUP_TOL:
                findings.append(Finding(
                    "CALC_ROLLUP", Severity.ERROR,
                    f"{parent} ({pv}) does not equal the sum of its components "
                    f"({total}) in context {ctx_id}",
                    element=parent, context_id=ctx_id,
                    detail={"parent": str(pv), "sum": str(total),
                            "elr": elr.split("/")[-1],
                            "present": len(present), "children": len(kids)}))

    # --- balance identities (e.g. Assets = Equity and Liabilities) --------
    for bi in rules.get("balance_identities", []):
        tol = Decimal(str(bi.get("tolerance", 0)))
        period = bi.get("period_type")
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
                    "BS_EQUATION", Severity.ERROR,
                    f"{bi['description']}: {L} vs {R} (difference {abs(L - R)}) "
                    f"in context {ctx_id}",
                    context_id=ctx_id,
                    detail={"left": str(L), "right": str(R), "id": bi["id"]}))
    return findings
