"""Whole-instance completion rules that MCA's calculation checks demand.

These run on the FINAL fact list, after every generator (statements, notes,
skeleton, disclosures) has added its facts:

* `dedupe_facts` — one fact per (element, context, unit). A cash balance
  legitimately appears on the balance sheet and again as the cash-flow
  closing balance; XBRL needs it once. MCA V5.1 reports the second as a
  duplicate, and its calculation check then counts both (Skynet's
  CashAndBankBalances was expected to be 2x the cash).
* `tie_calculations` — a filed parent must equal the sum of the children it
  files. Filings round each line independently, so a printed total can be
  ±1,000 from its rounded components; MCA reports that as an error even
  though our own validator calls it rounding. Nudge the parent to the sum
  when the gap is inside the filing's rounding band; a larger gap is a real
  inconsistency and is left for validation to report.

Neither function invents a figure: dedupe removes an identical second fact,
and tie only replaces a parent whose present children already compute it.
"""

from collections import defaultdict
from decimal import Decimal, InvalidOperation

from engine.contexts import Context
from engine.facts import Fact, Unit, derive_unit
from engine.rounding import current_quantum


def _decimal(value):
    try:
        d = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return d if d.is_finite() else None


def _format(value: Decimal) -> str:
    if value == value.to_integral_value():
        return str(int(value))
    return format(value.normalize(), "f")


def dedupe_facts(facts: list) -> list:
    """Keep the first fact for each (element, context, unit).

    Equal duplicates are removed. A conflicting duplicate is left in place so
    the validator's DUPLICATE_CONFLICT blocks the filing: silently choosing one
    of two different values would be guessing.
    """
    kept, seen = [], {}
    for f in facts:
        key = (f.element, f.context_id, f.unit_id)
        first = seen.get(key)
        if first is None:
            seen[key] = f
            kept.append(f)
            continue
        a, b = _decimal(first.value), _decimal(f.value)
        if a is not None and b is not None:
            same = a == b
        else:
            same = str(first.value) == str(f.value)
        if not same:                 # conflict: keep both for the validator
            kept.append(f)
    return kept


def merge_missing_reference_facts(facts: list, contexts: list, units: list,
                                  reference_xml: str, db, cin: str,
                                  prefer_reference: bool = False,
                                  drop_extras: bool = False) -> tuple:
    """Add facts present in an accepted same-company/year reference but absent
    from our filing. Returns (contexts, units, facts, added, skipped).

    This is an explicit *completion* tool, not a silent copy: the caller must
    show `added` to the CS. A fact that already exists is never overwritten
    unless `prefer_reference` is set (the CS chose the accepted reference for
    this filing); `drop_extras` keeps only facts the reference carries.
    Text blocks are sanitised for the MCA HTML checker.
    """
    from engine.load import parse_instance
    from engine.html_sanitize import sanitize_text_block

    ref_cin, ref_ctxs, ref_units, ref_facts, _ = parse_instance(reference_xml)
    if (ref_cin or "").strip().upper() != (cin or "").strip().upper():
        raise ValueError(f"reference is for {ref_cin!r}, not {cin!r}")

    ctx_by_id = {c.id: c for c in contexts}
    ctx_by_sig = {c.signature(): c for c in contexts}
    unit_by_key = {_unit_key(u): u.id for u in units}

    def _fact_context(ref_ctx):
        sig = ref_ctx.signature()
        if sig in ctx_by_sig:
            return ctx_by_sig[sig]
        new_id = f"ref_{ref_ctx.id}"
        n = 2
        while new_id in ctx_by_id or any(c.id == new_id for c in contexts):
            new_id = f"ref_{ref_ctx.id}_{n}"
            n += 1
        clone = Context(id=new_id, entity_cin=cin, period=ref_ctx.period,
                        dims=ref_ctx.dims, entity_scheme=ref_ctx.entity_scheme)
        contexts.append(clone)
        ctx_by_id[new_id] = clone
        ctx_by_sig[sig] = clone
        return clone

    def _fact_unit(ref_fact):
        ref_unit = ref_unit_by_id.get(ref_fact.unit_id)
        if ref_unit is None:
            return ref_fact.unit_id, ref_fact.decimals
        key = _unit_key(ref_unit)
        if key in unit_by_key:
            return unit_by_key[key], ref_fact.decimals
        uid = f"ref_{ref_unit.id}"
        n = 2
        while uid in unit_by_key.values():
            uid = f"ref_{ref_unit.id}_{n}"
            n += 1
        units.append(Unit(id=uid, measure=ref_unit.measure,
                          numerator=ref_unit.numerator,
                          denominator=ref_unit.denominator))
        unit_by_key[key] = uid
        return uid, ref_fact.decimals

    ref_unit_by_id = {u.id: u for u in ref_units}
    our_by_key = {(f.element, ctx_by_id[f.context_id].signature()): f
                  for f in facts if f.context_id in ctx_by_id}
    ref_keys = set()
    added, skipped = [], 0
    for f in ref_facts:
        ref_ctx = next((c for c in ref_ctxs if c.id == f.context_id), None)
        if ref_ctx is None:
            skipped += 1
            continue
        key = (f.element, ref_ctx.signature())
        ref_keys.add(key)
        if db.element(f.element) is None:
            skipped += 1
            continue
        unit_id, decimals = _fact_unit(f)
        value = f.value
        if db.element(f.element).get("is_text_block"):
            value = sanitize_text_block(value)
        if unit_id is None:
            decimals = None
        existing = our_by_key.get(key)
        if existing is not None:
            if not prefer_reference:
                continue
            existing.value = value
            existing.unit_id = unit_id
            existing.decimals = decimals
            existing.is_nil = f.is_nil
            added.append({"element": f.element, "context": existing.context_id,
                          "value": value, "replaced": True,
                          "text": bool(db.element(f.element).get("is_text_block")),
                          "zero": _decimal(value) == 0
                          if _decimal(value) is not None else False})
            continue
        ctx = _fact_context(ref_ctx)
        fact = Fact(element=f.element, context_id=ctx.id, value=value,
                    unit_id=unit_id, decimals=decimals, is_nil=f.is_nil)
        facts.append(fact)
        our_by_key[key] = fact
        added.append({"element": f.element, "context": ctx.id,
                      "value": value, "replaced": False,
                      "text": bool(db.element(f.element).get("is_text_block")),
                      "zero": _decimal(value) == 0 if _decimal(value) is not None
                      else False})
    if drop_extras:
        facts = [f for f in facts
                 if (f.element, ctx_by_id[f.context_id].signature()) in ref_keys]
    return contexts, units, facts, added, skipped


def _unit_key(u: Unit):
    return (u.measure, u.numerator, u.denominator)


def reference_scale_findings(facts: list, contexts: list, reference_xml: str,
                             db, rp) -> list:
    """Detect a filing whose primary figures are a power of ten times the
    same-year reference (the Skynet 2024-25 case: workbook in rupees, Sheets
    step set to Thousands). Returns [] or one finding dict.

    Only current-year, non-dimensional INR facts are compared; a handful of
    coincidences is not enough — at least five common figures and 80% of them
    must sit within 5% of 1000x/100x/10000x/100000x.
    """
    from engine.load import parse_instance
    ref_cin, ref_ctxs, _, ref_facts, _ = parse_instance(reference_xml)
    our_ctx = {c.id: c for c in contexts}
    ref_ctx = {c.id: c for c in ref_ctxs}

    def fig(contexts_by_id, fs):
        out = {}
        for f in fs:
            c = contexts_by_id.get(f.context_id)
            if c is None or c.dims or f.unit_id != "INR" or f.value in (None, ""):
                continue
            end = c.period[-1]
            if end == rp.cy_end:
                try:
                    out[(f.element, end)] = Decimal(str(f.value))
                except InvalidOperation:
                    pass
        return out

    ours, ref = fig(our_ctx, facts), fig(ref_ctx, ref_facts)
    ratios = []
    for key in set(ours) & set(ref):
        if ref[key] == 0:
            continue
        ratios.append(ours[key] / ref[key])
    if len(ratios) < 5:
        return []
    for power in (1000, 100, 10000, 100000):
        near = [r for r in ratios if power * 0.95 <= r <= power * 1.05]
        if len(near) >= 5 and len(near) / len(ratios) >= 0.8:
            examples = sorted(
                ((ours[k], ref[k], k[0]) for k in set(ours) & set(ref)
                 if ref[k] != 0 and power * 0.95 <= ours[k] / ref[k] <= power * 1.05),
                key=lambda t: -abs(t[1]))[:3]
            return [{"power": power, "near": len(near), "total": len(ratios),
                     "examples": examples}]
    return []


def tie_calculations(facts: list, db, rounds: int = 24) -> tuple:
    """Make every filed calculation parent equal its present children.

    Returns (facts, changed_count). A parent is changed only when one of its
    primary-statement calculation roles is present and the difference is
    within the filing's rounding band for that many present children. This is
    repeated because a tied sub-total can make its own parent tie next.
    """
    half = current_quantum() / 2
    by_key = {(f.element, f.context_id): f for f in facts}
    groups = defaultdict(dict)            # parent -> elr -> [(child, weight)]
    for r in db.con.execute(
            "SELECT elr, parent, child, weight FROM calculation"):
        if not any(h in r["elr"] for h in ("BalanceSheet",
                                           "StatementOfProfitAndLoss", "CashFlow")):
            continue
        groups[r["parent"]].setdefault(r["elr"], []).append(
            (r["child"], Decimal(str(r["weight"]))))

    changed = 0
    for _ in range(rounds):
        progress = 0
        for parent, by_elr in groups.items():
            contexts = {ctx for (el, ctx) in by_key if el == parent}
            for ctx in contexts:
                pfact = by_key.get((parent, ctx))
                pv = _decimal(pfact.value) if pfact is not None else None
                if pv is None:
                    continue
                choices = []
                for kids in by_elr.values():
                    present = [(c, w) for c, w in kids
                               if (c, ctx) in by_key
                               and _decimal(by_key[(c, ctx)].value) is not None]
                    if not present:
                        continue
                    total = sum((w * _decimal(by_key[(c, ctx)].value)
                                 for c, w in present), Decimal(0))
                    if abs(pv - total) <= half * (len(present) + 1):
                        choices.append((total, len(present)))
                if not choices:
                    continue
                totals = {t for t, _ in choices}
                if len(totals) != 1:
                    continue              # two roles disagree: leave it
                total = totals.pop()
                if abs(pv - total) == 0:
                    continue
                pfact.value = _format(total)
                changed += 1
                progress += 1
        if not progress:
            break
    return facts, changed


def tie_note_details(facts: list, db, statement_elements=frozenset()) -> tuple:
    """Make a NOTE's detail add up to the line it breaks down, exactly.

    Returns (facts, [(element, context, from, to)]). Each note line is
    rounded on its own, so a note of twenty lines can miss its statement line
    by a few thousand — MCA rejects that outright, and its accepted filings
    tie to the rupee (Skynet 2024-25: 138 calculation checks, 0 inexact).

    The statement line is AUDITED, so it is never moved: the rounding
    difference goes on the largest line of the note, the one it distorts
    least, and only when the whole difference is inside the rounding band for
    that many lines. Every adjustment is returned so the CS is told.
    """
    half = current_quantum() / 2
    by_key = {(f.element, f.context_id): f for f in facts}
    groups = defaultdict(dict)
    for r in db.con.execute("SELECT elr, parent, child, weight FROM calculation"):
        if any(h in r["elr"] for h in ("BalanceSheet", "StatementOfProfitAndLoss",
                                       "CashFlow")):
            continue                      # tie_calculations owns the statements
        groups[r["parent"]].setdefault(r["elr"], []).append(
            (r["child"], Decimal(str(r["weight"]))))

    moved = []
    for parent, by_elr in groups.items():
        for ctx in {ctx for (el, ctx) in by_key if el == parent}:
            pfact = by_key.get((parent, ctx))
            pv = _decimal(pfact.value) if pfact is not None else None
            if pv is None:
                continue
            for kids in by_elr.values():
                present = [(c, w) for c, w in kids if (c, ctx) in by_key
                           and _decimal(by_key[(c, ctx)].value) is not None]
                if len(present) < 2:
                    continue              # a single line: nothing to spread onto
                total = sum((w * _decimal(by_key[(c, ctx)].value) for c, w in present),
                            Decimal(0))
                diff = pv - total
                if diff == 0 or abs(diff) > half * (len(present) + 1):
                    continue              # exact already, or a real gap: leave it
                # a note line is moved before a statement line; when every
                # part is itself a statement line (cash = bank + cash on
                # hand) the parts are still what rounding distorts, so the
                # largest part takes it and the audited TOTAL never moves
                takers = [(c, w) for c, w in present if c not in statement_elements]
                takers = takers or present
                child, weight = max(
                    takers, key=lambda cw: (abs(_decimal(by_key[(cw[0], ctx)].value)),
                                            cw[0]))
                fact = by_key[(child, ctx)]
                was = _decimal(fact.value)
                fact.value = _format(was + diff / weight)
                moved.append((child, ctx, _format(was), fact.value))
    return facts, moved
