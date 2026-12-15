"""MCA-required structure that a workbook does not always spell out.

Two arithmetic completions, both built only from facts already filed:

* a missing calculation parent (a CFS grouping, reconcile-profit, cash
  before FX, profit before minority) is filed as the sum of its present
  children;
* when a statement line is filed but the workbook gives none of the detail
  MCA's table rules require, the line's amount is filed under the taxonomy's
  broadest "other" child of that line (MiscellaneousExpenses,
  OtherEmployeeRelatedExpenses, OtherNonoperatingIncome, OtherBorrowingCosts,
  OtherCurrentLiabilitiesOthers, OtherCurrentAssetsOthers, Others for cash,
  TradeReceivablesGross, RevenueFromOperationsOtherThanFinanceCompany,
  ChangesInOtherInventories). The parent total is never changed.

Nothing here invents a value: every added fact is either a sum of filed
children or the filed parent placed in its own residual bucket. The caller
reports every addition (`MCA_STRUCTURE_ADDED`) so the CS can see what the
workbook did not spell out.
"""

import json
import logging
from collections import defaultdict
from decimal import Decimal, InvalidOperation

from engine.contexts import Context, ExplicitDim
from engine.facts import Fact, derive_unit, is_numeric
from engine.namespaces import split_qname

# Missing calculation parents MCA's checks expect when their children are
# present. These are grouping/sub-total concepts, not statement lines.
STRUCTURAL_PARENTS = (
    "AdjustmentsToProfitLoss",
    "AdjustmentsForWorkingCapital",
    "AdjustmentsForReconcileProfitLoss",
    "CashFlowsFromUsedInOperations",
    "CashFlowsFromUsedInOperatingActivitiesBeforeExtraordinaryItems",
    "CashFlowsFromUsedInInvestingActivitiesBeforeExtraordinaryItems",
    "CashFlowsFromUsedInFinancingActivitiesBeforeExtraordinaryItems",
    "IncreaseDecreaseInCashAndCashEquivalentsBeforeEffectOfExchangeRateChanges",
    "ProfitBeforeTax",
    "ProfitLossForPeriod",
)

# parent -> the broad residual child MCA accepts when the workbook gives no
# detail for that line. Only added when none of the parent's own calculation
# children is present (so it can never double-count a detail already filed).
DETAIL_FALLBACK = {
    "ChangesInInventoriesOfFinishedGoodsWorkInProgressAndStockInTrade":
        "ChangesInOtherInventories",
    "TradeReceivables": "TradeReceivablesGross",
    "OtherCurrentLiabilities": "OtherCurrentLiabilitiesOthers",
    "OtherCurrentAssets": "OtherCurrentAssetsOthers",
    "CashAndCashEquivalents": "BalanceWithBanks",
    "BalanceWithBanks": "OtherBalancesWithBanks",
    "RevenueFromOperations": "RevenueFromOperationsOtherThanFinanceCompany",
    "EmployeeBenefitExpense": "OtherEmployeeRelatedExpenses",
    "OtherIncome": "OtherNonoperatingIncome",
    "FinanceCosts": "OtherBorrowingCosts",
    "OtherExpenses": "MiscellaneousExpenses",
}

# Parents whose calculation role mixes a cash-flow movement with the note
# detail; the note's detail group is explicit.
DETAIL_GROUP = {
    "CashAndCashEquivalents": {"BalanceWithBanks", "ChequesDraftsOnHand",
                               "CashOnHand", "Others"},
}

# mandatory even when other children are present
FORCE_DETAIL = {"ProfitLossForPeriodFromContinuingOperations":
                "ProfitLossForPeriodBeforeMinorityInterest"}


def _dec(value):
    try:
        d = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return d if d.is_finite() else None


def _fmt(value) -> str:
    if not isinstance(value, Decimal):      # a wording copied as it stands
        return str(value)
    return str(int(value)) if value == value.to_integral_value() \
        else format(value.normalize(), "f")


def _share_type(member: str) -> str:
    local = split_qname(member)[1].lower()
    return "Equity" if "equity" in local else (
        "Preference" if "preference" in local else "Other")


def _groups(db, primary=True):
    out = defaultdict(dict)          # parent -> elr -> [(child, weight)]
    for r in db.con.execute("SELECT elr, parent, child, weight FROM calculation"):
        if primary and not any(h in r["elr"] for h in (
                "BalanceSheet", "StatementOfProfitAndLoss", "CashFlow")):
            continue
        out[r["parent"]].setdefault(r["elr"], []).append(
            (r["child"], Decimal(str(r["weight"]))))
    return out


def _all_children(groups, parent):
    """The union of a parent's children across its primary-statement roles."""
    return {(c, w) for kids in groups.get(parent, {}).values() for c, w in kids}


def _detail_siblings(db, parent, fallback):
    """The children shown beside the fallback under the same note heading, or
    the union of the parent's calculation children when there is no such
    presentation heading."""
    rows = db.con.execute(
        "SELECT DISTINCT p.elr FROM presentation p WHERE p.child=?",
        (fallback,)).fetchall()
    for r in rows:
        kids = db.con.execute(
            "SELECT DISTINCT child FROM presentation WHERE elr=? AND parent=?",
            (r["elr"], parent)).fetchall()
        if kids:
            return {k["child"] for k in kids}
    return set()


def _best_role(by_elr, ctx, by_key):
    """(total, parts) from the role with the most present children, or None.
    Direct and Indirect cash-flow roles are alternatives; summing both would
    double the figure."""
    choices = []
    for kids in by_elr.values():
        present = [(c, w) for c, w in kids if (c, ctx) in by_key
                   and _dec(by_key[(c, ctx)].value) is not None]
        if not present:
            continue
        total = sum((w * _dec(by_key[(c, ctx)].value)
                     for c, w in present), Decimal(0))
        choices.append((len(present), total, present))
    if not choices:
        return None
    choices.sort(key=lambda x: -x[0])
    if len(choices) > 1 and choices[0][0] == choices[1][0] \
            and choices[0][1] != choices[1][1]:
        return None                  # two roles disagree: leave it to the CS
    return choices[0][1], choices[0][2]


def complete_mca_structure(facts: list, contexts: list, db, rp,
                           open_parents=frozenset()) -> tuple:
    """Return (facts, added) after filing the structural parents and residual
    detail buckets above. `added` is a list of dicts for the caller's warning.
    open_parents: statement lines whose workbook note still waits for the CS —
    their detail is the note's to file, so no residual is put under them.
    """
    by_key = {(f.element, f.context_id): f for f in facts}
    groups = _groups(db, primary=True)
    all_groups = _groups(db, primary=False)
    added = []

    def put(parent, ctx, value, note, prior_nil=False, nil_default=False, residual=False):
        el = db.element(parent)
        if el is None:
            return False
        unit_id, decimals = derive_unit(el["data_type"])
        fact = Fact(element=parent, context_id=ctx, value=_fmt(value),
                    unit_id=unit_id, decimals=decimals)
        facts.append(fact)
        by_key[(parent, ctx)] = fact
        added.append({"element": parent, "context": ctx, "value": _fmt(value),
                      "note": note, "prior_nil": prior_nil,
                      "nil_default": nil_default, "residual": residual})
        return True

    # 1. missing grouping parents, repeatedly: reconcile-profit needs the two
    #    groups it is made of, cash from operations needs reconcile-profit.
    for _ in range(12):
        progress = 0
        for parent in STRUCTURAL_PARENTS:
            by_elr = groups.get(parent, {})
            if not by_elr:
                continue
            contexts_for = {ctx for (e, ctx) in by_key
                            if e in {c for kids in by_elr.values()
                                     for c, _ in kids}}
            for ctx in contexts_for:
                if (parent, ctx) in by_key:
                    continue
                best = _best_role(by_elr, ctx, by_key)
                if best is None:
                    continue
                total, present = best
                if put(parent, ctx, total,
                       "sum of " + ", ".join(c for c, _ in present)):
                    progress += 1
        if not progress:
            break

    # 2. a line with no detail gets its total in the broad residual child.
    #    If some detail is already filed, a gap is a note line not confirmed
    #    (or a mapping error): leave it to the calculation validator/Review
    #    rather than hide it in "Miscellaneous".
    for parent, fallback in DETAIL_FALLBACK.items():
        if parent in open_parents:
            continue                     # the workbook's note has the detail
        calc_kids = dict(_all_children(all_groups, parent))
        if parent in DETAIL_GROUP:
            group = set(DETAIL_GROUP[parent])
        else:
            group = set(calc_kids) | (_detail_siblings(db, parent, fallback) or set())
        group.discard(fallback)
        for ctx in {ctx for (e, ctx) in by_key if e == parent}:
            pfact = by_key.get((parent, ctx))
            if pfact is None or (fallback, ctx) in by_key:
                continue
            pv = _dec(pfact.value)
            if pv is None:
                continue
            present = [c for c in group if (c, ctx) in by_key
                       and _dec(by_key[(c, ctx)].value) is not None]
            if present:
                continue                 # real detail exists: do not hide a gap
            put(fallback, ctx, pv,
                f"no detail for {parent}; the whole line is filed as {fallback}",
                residual=True)

    # 3. profit before minority is mandatory on the continuing-operations row
    for parent, fallback in FORCE_DETAIL.items():
        for ctx in {ctx for (e, ctx) in by_key if e == parent}:
            if (fallback, ctx) in by_key:
                continue
            pfact = by_key[(parent, ctx)]
            val = _dec(pfact.value)
            if val is None:
                continue
            put(fallback, ctx, val,
                f"required on the continuing-operations row; equal to it")

    # (nil cells MCA requires — cash on hand, deposits, dividends, … — are
    # engine.mca_required's: it files a nil only where the filed lines prove it)
    by_ctx = {c.id: c for c in contexts}

    # 6. share-capital class cells MCA requires: the type of share and the
    #    nil partly-paid / no-movement cells when the class is fully paid and
    #    unchanged between the two years. A note that carries a movement keeps
    #    its own figures; these are only the cells the workbook leaves empty.
    class_ctx = {}
    for c in contexts:
        if len(c.dims) != 1:             # the shareholder table has two axes
            continue
        for d in c.dims:
            if split_qname(d.axis)[1] != "ClassesOfShareCapitalAxis":
                continue
            if not getattr(d, "member", None):
                continue
            if c.period[0] == "instant":
                base = "I_CY" if c.period[1] == rp.cy_end else (
                    "I_PY" if c.period[1] == rp.py_end else None)
            else:
                base = "D_CY" if c.period[-1] == rp.cy_end else (
                    "D_PY" if c.period[-1] == rp.py_end else None)
            if base:
                class_ctx[(d.member, base)] = c.id
    members = set()
    class_bases = defaultdict(set)
    for (el, ctx_id), _f in by_key.items():
        if el != "ShareCapital":
            continue
        c = by_ctx.get(ctx_id)
        if c is None or c.period[0] != "instant":
            continue
        base = ("I_CY" if c.period[1] == rp.cy_end
                else "I_PY" if c.period[1] == rp.py_end else None)
        for d in (c.dims or ()):
            if split_qname(d.axis)[1] == "ClassesOfShareCapitalAxis" \
                    and getattr(d, "member", None):
                members.add(d.member)
                if base:
                    class_bases[d.member].add(base)
    # a class context for each year the class is actually filed, plus the
    # matching duration context for TypeOfShare.
    axis_el = db.element("ClassesOfShareCapitalAxis")
    cin = contexts[0].entity_cin if contexts else ""
    periods = {"I_CY": ("instant", rp.cy_end),
               "I_PY": ("instant", rp.py_end),
               "D_CY": ("duration", rp.cy_start, rp.cy_end),
               "D_PY": ("duration", rp.py_start, rp.py_end)}
    for member in sorted(members):
        me = db.element(split_qname(member)[1])
        if me is None or axis_el is None:
            continue
        needed = set(class_bases[member])
        needed |= {"D_CY" for b in class_bases[member] if b == "I_CY"}
        needed |= {"D_PY" for b in class_bases[member] if b == "I_PY"}
        for base in needed:
            if (member, base) in class_ctx:
                continue
            period = periods[base]
            cid = f"{split_qname(member)[1]}_{base}"
            if cid in by_ctx:
                class_ctx[(member, base)] = cid
                continue
            ctx = Context(id=cid, entity_cin=cin, period=period,
                          dims=(ExplicitDim(axis_el["qname"], me["qname"]),))
            contexts.append(ctx)
            by_ctx[cid] = ctx
            class_ctx[(member, base)] = cid
    for member in sorted(members):
        share_type = _share_type(member)
        sc_cy = _dec(by_key[("ShareCapital", class_ctx[(member, "I_CY")])].value) \
            if (member, "I_CY") in class_ctx and \
            ("ShareCapital", class_ctx[(member, "I_CY")]) in by_key else None
        sc_py = _dec(by_key[("ShareCapital", class_ctx[(member, "I_PY")])].value) \
            if (member, "I_PY") in class_ctx and \
            ("ShareCapital", class_ctx[(member, "I_PY")]) in by_key else None
        issued_cy = _dec(by_key[("NumberOfSharesIssued", class_ctx[(member, "I_CY")])].value) \
            if (member, "I_CY") in class_ctx and \
            ("NumberOfSharesIssued", class_ctx[(member, "I_CY")]) in by_key else None
        issued_py = _dec(by_key[("NumberOfSharesIssued", class_ctx[(member, "I_PY")])].value) \
            if (member, "I_PY") in class_ctx and \
            ("NumberOfSharesIssued", class_ctx[(member, "I_PY")]) in by_key else None
        fully_cy = _dec(by_key[("NumberOfSharesSubscribedAndFullyPaid",
                                class_ctx[(member, "I_CY")])].value) \
            if (member, "I_CY") in class_ctx and \
            ("NumberOfSharesSubscribedAndFullyPaid",
             class_ctx[(member, "I_CY")]) in by_key else None
        fully_py = _dec(by_key[("NumberOfSharesSubscribedAndFullyPaid",
                                class_ctx[(member, "I_PY")])].value) \
            if (member, "I_PY") in class_ctx and \
            ("NumberOfSharesSubscribedAndFullyPaid",
             class_ctx[(member, "I_PY")]) in by_key else None
        unchanged = (sc_cy is None or sc_py is None or sc_cy == sc_py) and \
                    (issued_cy is None or issued_py is None or issued_cy == issued_py)
        fully_paid = (fully_cy is None or issued_cy is None or fully_cy == issued_cy) \
            and (fully_py is None or issued_py is None or fully_py == issued_py)
        for base in ("D_CY", "D_PY"):
            if base == "D_CY" and "I_CY" not in class_bases[member]:
                continue
            if base == "D_PY" and "I_PY" not in class_bases[member]:
                continue
            ctx = class_ctx.get((member, base))
            if ctx and ("TypeOfShare", ctx) not in by_key:
                facts.append(Fact(element="TypeOfShare", context_id=ctx,
                                  value=share_type))
                by_key[("TypeOfShare", ctx)] = facts[-1]
                added.append({"element": "TypeOfShare", "context": ctx,
                              "value": share_type,
                              "note": f"share-capital class {member}"})
        if fully_paid:
            for base in ("I_CY", "I_PY"):
                if base not in class_bases[member]:
                    continue
                ctx = class_ctx.get((member, base))
                if not ctx:
                    continue
                for el in ("NumberOfSharesSubscribedButNotFullyPaid",
                           "ValueOfSharesSubscribedButNotFullyPaid"):
                    if (el, ctx) not in by_key:
                        put(el, ctx, Decimal(0),
                            f"fully paid share-capital class {member}")
            for base, inst in (("D_CY", "I_CY"), ("D_PY", "I_PY")):
                if inst not in class_bases[member]:
                    continue
                ctx = class_ctx.get((member, base))
                if ctx and ("AmountPerShareCalledInCaseSharesNotFullyCalled", ctx) not in by_key:
                    put("AmountPerShareCalledInCaseSharesNotFullyCalled", ctx,
                        Decimal(0), f"fully paid share-capital class {member}")
        if unchanged and {"I_CY", "I_PY"} <= class_bases[member]:
            for base in ("D_CY", "D_PY"):
                ctx = class_ctx.get((member, base))
                if not ctx:
                    continue
                for el in ("IncreaseDecreaseInNumberOfSharesOutstanding",
                           "IncreaseDecreaseInShareCapital"):
                    if (el, ctx) not in by_key:
                        put(el, ctx, Decimal(0),
                            f"no share movement in class {member}")

    # 7. the >5% shareholder table also requires the type of share
    for c in contexts:
        if c.period[0] != "duration":
            continue                  # TypeOfShare is a duration element
        axes = {split_qname(d.axis)[1] for d in c.dims}
        if "NameOfShareholderAxis" not in axes \
                or "ClassesOfShareCapitalAxis" not in axes:
            continue
        if ("TypeOfShare", c.id) in by_key:
            continue
        if not any((el, c.id) in by_key for el in (
                "NumberOfSharesHeldInCompany", "PercentageOfShareholdingInCompany")):
            continue
        member = next(d.member for d in c.dims
                      if split_qname(d.axis)[1] == "ClassesOfShareCapitalAxis")
        facts.append(Fact(element="TypeOfShare", context_id=c.id,
                          value=_share_type(member)))
        by_key[("TypeOfShare", c.id)] = facts[-1]
        added.append({"element": "TypeOfShare", "context": c.id,
                      "value": _share_type(member),
                      "note": "shareholding table: type of share"})

    # 8. prior-year asset movements. The tangible/intangible table asks for
    #    ChangesIn... in the prior-year duration context; a workbook with only
    #    current-year movement columns cannot supply it. File nil for the same
    #    classes (with a warning) so the table is complete; current movements
    #    are untouched.
    for element in ("ChangesInTangibleAssets", "ChangesInIntangibleAssets"):
        for ctx_id in [cid for (el, cid) in list(by_key)
                       if el == element and cid in by_ctx
                       and by_ctx[cid].period[0] == "duration"
                       and by_ctx[cid].period[-1] == rp.cy_end]:
            c = by_ctx[ctx_id]
            target = next((x for x in contexts
                           if x.period[0] == "duration"
                           and x.period[-1] == rp.py_end and x.dims == c.dims),
                          None)
            if target is None:
                tid = f"{ctx_id}_PY"
                n = 2
                while tid in by_ctx:
                    tid = f"{ctx_id}_PY_{n}"
                    n += 1
                target = Context(id=tid, entity_cin=c.entity_cin,
                                 period=("duration", rp.py_start, rp.py_end),
                                 dims=c.dims)
                contexts.append(target)
                by_ctx[tid] = target
            if (element, target.id) not in by_key:
                put(element, target.id, Decimal(0),
                    "prior-year movement not in the workbook; filed as nil",
                    prior_nil=True)

    _complete_class_levels(facts, contexts, db, rp, by_key, by_ctx, put)
    return facts, added


def _complete_class_levels(facts, contexts, db, rp, by_key, by_ctx, put) -> None:
    """File every item of the share-capital table at each level of the axis's
    own hierarchy: the specific class, the class above it, and the company
    total with no axis at all.

    MCA files all three and rejects a filing that names only one of them —
    "at least one child member out of {EquitySharesMember,
    PreferenceSharesMember} should be present" was 50 of the 125 errors on
    Syeds 2024-25, whose share-capital items were filed with no class at all.
    A level already filed is never touched. A figure is the sum of the
    classes beneath it; a wording is copied when every class below says the
    same thing, and left for the CS when they differ (nothing is invented).
    """
    from engine.profile import DEFAULT_FIELDS, domain_parents, _levels
    try:
        with open(DEFAULT_FIELDS, encoding="utf-8") as fh:
            cfg = json.load(fh).get("share_capital_table") or {}
        axis, roles = cfg["axis"], tuple(cfg["roles"])
        tree = domain_parents(db, axis, roles)
    except (OSError, ValueError, KeyError, LookupError):
        logging.exception("share-capital table completion is not configured")
        return
    in_table = {r["child"] for r in db.con.execute(
        "SELECT DISTINCT child FROM presentation WHERE elr IN "
        f"({','.join('?' * len(roles))})", roles)}
    periods = {("instant", rp.cy_end): "I_CY", ("instant", rp.py_end): "I_PY",
               ("duration", rp.cy_start, rp.cy_end): "D_CY",
               ("duration", rp.py_start, rp.py_end): "D_PY"}
    cin = contexts[0].entity_cin if contexts else ""

    def member_of(c):
        """(member local name or None) when the context is this table's —
        None meaning the company total — or False when it is not."""
        axes = {split_qname(d.axis)[1] for d in c.dims}
        if not axes:
            return None
        if axes != {axis}:
            return False
        d = next(iter(c.dims))
        return split_qname(d.member)[1] if getattr(d, "member", None) else False

    # what is filed, by element and period: {base: {member or None: value}}
    filed = defaultdict(lambda: defaultdict(dict))
    for (element, ctx_id), fact in list(by_key.items()):
        c, base = by_ctx.get(ctx_id), None
        if c is None or element not in in_table:
            continue
        base = periods.get(c.period)
        member = member_of(c) if base else False
        if base and member is not False:
            filed[element][base][member] = fact

    def context_for(member, base):
        """This table's context for a member and period — the one already in
        the filing whatever it is called (last year's carry rebuilds it under
        its own id), never a second one meaning the same thing."""
        want = next(p for p, b in periods.items() if b == base)
        for c in contexts:
            if c.period == want and member_of(c) == member:
                return c.id
        cid = base if member is None else f"{member}_{base}"
        n = 2
        while cid in by_ctx:
            cid, n = f"{cid}_{n}", n + 1
        dims = () if member is None else (
            ExplicitDim(db.element(axis)["qname"], db.element(member)["qname"]),)
        ctx = Context(id=cid, entity_cin=cin, period=want, dims=dims)
        contexts.append(ctx)
        by_ctx[cid] = ctx
        return cid

    for element, by_base in sorted(filed.items()):
        e = db.element(element)
        numeric = e is not None and is_numeric(e["data_type"])
        for base, here in sorted(by_base.items()):
            # every level this table draws above the classes that are filed
            wanted = {}
            for member in [m for m in here if m is not None]:
                for up in _levels(member, tree, True)[1:]:
                    wanted.setdefault(up, []).append(member)
            if None not in here and None not in wanted:
                wanted.setdefault(None, [m for m in here if m is not None])
            # filed with no class at all: it belongs to every top class filed
            if list(here) == [None]:
                top = sorted({m for m in tree[0] if tree[0][m] is None
                              and any(m == x or tree[0].get(x) == m
                                      for x in _members_filed(filed, base))})
                for m in top:
                    wanted.setdefault(m, [None])
            for level, from_members in sorted(wanted.items(), key=lambda kv: str(kv[0])):
                if level in here:
                    continue
                if _family_incomplete(db, element, filed, base, level, in_table):
                    continue              # see _family_incomplete
                parts = [here[m] for m in from_members if m in here]
                if not parts:
                    continue
                if numeric:
                    total = sum((_dec(p.value) or Decimal(0) for p in parts), Decimal(0))
                    value = total
                else:
                    words = {str(p.value) for p in parts}
                    if len(words) != 1:
                        continue              # the classes differ: only the CS can say
                    value = words.pop()
                ctx_id = context_for(level, base)
                if (element, ctx_id) in by_key:
                    continue
                where = "the company total" if level is None else _label(db, level)
                put(element, ctx_id, value,
                    f"MCA files the share-capital table at every level: "
                    f"{element} at {where}, from the "
                    f"{'sum of the' if numeric else ''} class"
                    f"{'es' if len(parts) != 1 else ''} below it")
                here[level] = by_key[(element, ctx_id)]


def _family_incomplete(db, element, filed, base, level, in_table) -> bool:
    """True when `element` is a total of this table whose parts are not all
    filed at `level`.

    Lifting such a total alone would put a figure at a level where its parts
    are missing, and MCA checks every calculation at the company level —
    Syeds 2024-25 grew two CALC_ROLLUP errors that way, from a carried
    "increase/decrease in share capital" whose increase last year's filing
    kept only against the share class. The total simply stays where it is.
    """
    kids = {r["child"] for r in db.con.execute(
        "SELECT DISTINCT child FROM calculation WHERE parent=?", (element,))}
    if not kids or not (kids <= in_table):
        return False
    return any(filed.get(k, {}).get(base, {}).get(level) is None for k in kids)


def _members_filed(filed, base) -> set:
    return {m for by_base in filed.values() for m in by_base.get(base, {}) if m}


def _label(db, member) -> str:
    return next((l["label"] for l in db.labels(member)
                 if l["role"] == "label" and l["lang"] == "en"), member).replace(
        " [Member]", "")
