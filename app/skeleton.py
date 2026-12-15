"""
Last year's accepted filing as the skeleton of this year's (Stream G).

A workbook hands us two columns of the primary statements. An accepted filing
carries much more, and two kinds of it can be filled without guessing:

1. PRIOR-YEAR FIGURES. About half of a filing is last year's column, and last
   year's filing already holds those very facts as ITS current-year and
   year-end facts — accepted by MCA. prior_year_carry() offers every numeric
   one this year's generation did not produce, rebuilt in this filing's
   contexts. Ours always wins, and a line this year's accounts restate takes
   its whole breakdown with it; nothing is converted between rounding levels;
   of last year's own earlier-year column only the opening balances of a
   movement this filing reports are taken; a carried fact that raises any
   validator finding is left out and reported.
2. ZEROS. zero_cells() offers a 0 only for a dimension-less balance at this
   year end that was 0 in last year's filing, and only where it is PROVABLE
   (a total we file equals the lines filed under it exactly, so its other
   lines are 0) or STANDING (0 in both years of last year's filing, on the
   face of a statement every line of which is filed). Nothing else gets a
   zero.

Neither is filed by itself: complete() turns each set into ONE decision for
the CS, bound to the exact set (set_key) — a changed set asks again.

Pure functions. No element, axis, member or role is named here (CLAUDE.md
rule 2): they come from taxonomy.db, data/validator_rules.json and the
filings themselves.
"""

import functools
import hashlib
import json
from collections import defaultdict
from decimal import Decimal

from engine.contexts import Context, ExplicitDim, TypedDim, base_periods
from engine.facts import Fact, derive_unit, is_numeric
from engine.load import parse_instance
from engine.namespaces import resolve_qname, split_qname
from validators import DEFAULT_RULES, validate_all
from validators.calculation import _calc_groups
from validators.model import Severity
from validators.util import load_rules, to_decimal

CARRY, ZEROS = "carry", "zeros"              # the two decisions
KINDS = (CARRY, ZEROS)
STORE = "skeleton_decisions"                 # profile.json: {fy: {kind: answer}}
PRIOR = ("D_PY", "I_PY", "I_PPY")            # base periods a carried fact may sit in
# I_PPY is last year's OWN prior-year column: a whole third balance sheet,
# which accepted filings do not carry. Only what the taxonomy presents with
# this label role (an opening balance) is taken from it, and only beside a
# movement or closing balance of the same roll-forward.
OPENING_LABEL = "periodStartLabel"
# A zero is offered only for a balance at this year end. Not for the prior
# year: that column is last year's filing fact for fact (the carry), so the
# two decisions never depend on each other. Not for a flow: measured on the
# three reference filings (10 Nov 2026, last year simulated), a P&L or
# cash-flow amount can sit inside another line of the workbook (flows: 6 of 7
# provable zeros right, 17 of 19 standing; balances: 15 of 15, 10 of 10). Not
# outside last year's filing: a provable zero for a cell it does not carry
# was a cell the accepted filing does not carry either (578 of 578).
ZERO_AT = ("I_CY",)
# A standing zero needs the cell at 0 in this many consecutive years of last
# year's filing (its current and its previous year).
STANDING_YEARS = 2


# ------------------------------------------------------------------ reading
def _periods(rp, keys) -> set:
    """The named base periods, as Context.signature() writes a period."""
    return {Context("", "", p).signature()[0]
            for k, p in base_periods(rp).items() if k in keys}


def read_last_year(last_year_xml, cin, rp, rounding_element):
    """(filing, None) when the upload is THIS company's filing for exactly the
    previous year, else (None, why). `why` is None where prior_year_findings
    already tells the CS (unreadable, another year). filing = {"contexts":
    {id: Context}, "facts": [Fact], "level": its declared rounding level}."""
    if not last_year_xml:
        return None, None
    try:
        filed_by, contexts, _, facts, _ = parse_instance(last_year_xml)
    except Exception:                        # an upload: anything can be wrong
        return None, None
    ends = [c.period[-1] for c in contexts if not c.dims]
    if not ends or max(ends) != rp.py_end:
        return None, None
    if (filed_by or "").strip().upper() != (cin or "").strip().upper():
        return None, (f"The uploaded last-year XML was filed by {filed_by}, not this "
                      f"company ({cin}) — nothing was carried from it.")
    level = next((str(f.value).strip() for f in facts
                  if f.element == rounding_element and not f.is_nil and f.value), None)
    return {"contexts": {c.id: c for c in contexts}, "facts": facts, "level": level}, None


@functools.lru_cache(maxsize=None)
def _members(db, axis: str) -> frozenset:
    return frozenset(db.axis_members(axis))


def _dims_ok(db, dims) -> bool:
    """Every axis and typed domain resolves in taxonomy.db, and every member
    belongs to its axis there (the `dimensions` table) — a context the
    taxonomy does not allow is never rebuilt."""
    for d in dims:
        try:
            resolve_qname(d.axis)
        except KeyError:
            return False
        axis = split_qname(d.axis)[1]
        if db.element(axis) is None:
            return False
        if isinstance(d, ExplicitDim):
            if split_qname(d.member)[1] not in _members(db, axis):
                return False
        elif db.typed_domain(split_qname(d.domain)[1]) is None:
            return False
    return True


def _numeric(db, element, period_kind):
    """(unit id, decimals) when the element can carry a figure in a context of
    this period kind, per the engine's conventions; else None."""
    e = db.element(element)
    if e is None or e["abstract"] or e["period_type"] != period_kind:
        return None
    unit = derive_unit(e["data_type"])
    return unit if unit[0] else None


@functools.lru_cache(maxsize=None)
def _roll_forwards(db) -> dict:
    """{element the taxonomy presents as an opening balance: the lines of its
    roll-forward (itself as the closing balance, and the movements presented
    beside it)}."""
    out = {}
    for elr, parent, child in db.con.execute(
            "SELECT elr, parent, child FROM presentation WHERE preferred_label = ?",
            (OPENING_LABEL,)).fetchall():
        out.setdefault(child, {child}).update(r[0] for r in db.con.execute(
            "SELECT child FROM presentation WHERE elr = ? AND parent = ?", (elr, parent)))
    return out


class _Contexts:
    """This filing's contexts by signature; makes the ones it lacks."""

    def __init__(self, contexts, cin):
        self.cin, self.new = cin, []
        self.ids = {c.id for c in contexts}
        self.by_sig = {}
        for c in contexts:
            self.by_sig.setdefault(c.signature(), c)

    def get(self, period, dims) -> Context:
        probe = Context("", self.cin, period, tuple(dims))
        hit = self.by_sig.get(probe.signature())
        if hit is None:
            n = len(self.new) + 1
            while f"LY{n}" in self.ids:
                n += 1
            hit = Context(f"LY{n}", self.cin, period, tuple(dims))
            self.ids.add(hit.id)
            self.by_sig[hit.signature()] = hit
            self.new.append(hit)
        return hit


# -------------------------------------------------------------- consistency
def _findings(facts, contexts, db) -> tuple:
    """Everything every validator says about a fact set, as (gaps, others):
    gaps = {(total, context, role): (how far apart, only a rounding drift?)}
    for the calculation checks; others = {(code, element, context)} for every
    other warning or error."""
    gaps, others = {}, set()
    for f in validate_all(facts, contexts, db).findings:
        d = f.detail
        if "parent" in d or "left" in d:
            a, b = (d["parent"], d["sum"]) if "parent" in d else (d["left"], d["right"])
            gaps[(f.element, f.context_id, d.get("elr") or d.get("id"))] = (
                abs(Decimal(a) - Decimal(b)), f.code == "CALC_ROUNDING")
        elif f.severity in (Severity.WARNING, Severity.ERROR):
            others.add((f.code, f.element, f.context_id))
    return gaps, others


def _read_by(db, rules, element, role) -> set:
    """The elements one check reads: a total and its direct children in that
    role; for a balance identity, its two sides."""
    if element:
        return {element} | {r["child"] for r in db.calc_children(element)
                            if r["elr"].split("/")[-1] == role}
    return {e for bi in rules.get("balance_identities", []) if bi["id"] == role
            for e in bi["left"] + bi["right"]}


def keep_consistent(facts, contexts, added, db, rules) -> tuple:
    """(kept, dropped) of `added` [(Fact, Context)] such that no validator
    (validators.validate_all) is worse with `kept` than without.

    Calculation: no new finding and no wider gap. Where an added fact opens a
    gap, the added facts that check reads (the total, its direct children)
    are dropped — and, unless the gap is only a rounding drift, every added
    fact beneath a dropped child too: a breakdown is not trusted once the
    line it breaks down does not fit. Every other validator: an added fact
    that is the subject of a new warning or error (a sign the taxonomy does
    not expect, a type problem, a duplicate) is dropped.

    dropped = [(Fact, Context, the failing total or the finding's code)]. A
    fact generation produced is never touched, and no check is loosened."""
    from app.services import _descendants
    gaps0, others0 = _findings(facts, contexts, db)
    kept, dropped = list(added), []
    all_ctx = list({c.id: c for c in list(contexts) + [c for _, c in added]}.values())
    while kept:
        gaps, others = _findings(facts + [f for f, _ in kept], all_ctx, db)
        worse = [(k, drift) for k, (gap, drift) in gaps.items()
                 if gap > gaps0.get(k, (Decimal(0),))[0]]
        doomed = {}
        for (element, ctx_id, role), drift in worse:
            here = {f.element for f, _ in kept if f.context_id == ctx_id}
            family = _read_by(db, rules, element, role) & here
            if not drift:
                family = family.union(*(_descendants(db, e) for e in family - {element}))
            for f, _ in kept:
                if f.context_id == ctx_id and f.element in family:
                    doomed.setdefault(id(f), element or role)
        if worse and not doomed:             # cannot name the cause: take none
            doomed = {id(f): None for f, _ in kept}
        subjects = {(el, ctx): code for code, el, ctx in others - others0}
        for f, _ in kept:
            if (f.element, f.context_id) in subjects:
                doomed.setdefault(id(f), subjects[(f.element, f.context_id)])
        if not doomed:
            break
        dropped += [(f, c, doomed[id(f)]) for f, c in kept if id(f) in doomed]
        kept = [(f, c) for f, c in kept if id(f) not in doomed]
    return kept, dropped


# --------------------------------------------------------- prior-year carry
@functools.lru_cache(maxsize=1)
def _this_year_only() -> frozenset:
    """Elements MCA accepts for THIS year only — it rejects them for the
    previous year ("X is not applicable for previous year"). Last year's
    filing holds them as its own current year, so they are never carried
    (data/mca_v51_rules.json)."""
    import json as _json
    import os as _os
    path = _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))),
                         "data", "mca_v51_rules.json")
    try:
        with open(path, encoding="utf-8") as fh:
            return frozenset((_json.load(fh).get("current_year_only") or {}).get("elements", []))
    except (OSError, ValueError):
        return frozenset()


def prior_year_carry(facts, contexts, rp, cin, last, db, rules, level) -> dict:
    """Numeric facts of last year's filing that sit in one of this filing's
    prior-year periods (matched on dates) and that generation did not
    produce, rebuilt for this filing: {"add": [(Fact, Context)], "contexts":
    new ones, "dropped": [(Fact, Context, why)], "note": why nothing is
    carried, and counts of what was not taken — "ours": cells we already
    file; "ours_differ": of those, with another value; "restated": a line
    this year's accounts restate, or its breakdown; "earlier": last year's
    own prior-year column, other than opening balances; "typed_skipped"}."""
    from app.services import _descendants
    out = {"add": [], "contexts": [], "dropped": [], "ours": 0, "ours_differ": 0,
           "restated": 0, "earlier": 0, "typed_skipped": 0, "imprecise": 0,
           "note": None}
    # Another declared level is not itself a conversion: a figure that is
    # already an exact multiple of THIS filing's unit is carried as it stands
    # (Skynet: last year declared Lakhs, its figures were exact thousands).
    # A figure that would need rounding to this level is never carried.
    exact_only = last["level"] != level
    if exact_only:
        from engine.rounding import is_valid_level, level_quantum
        quantum = level_quantum(level) if is_valid_level(level) else None
        if quantum is None:
            out["note"] = (f"Last year's filing is in {last['level'] or 'an undeclared rounding'}"
                           f", this one in {level} — prior-year figures were not carried.")
            return out
    by_id = {c.id: c for c in contexts}
    ours = {}
    for f in facts:
        c = by_id.get(f.context_id)
        if c is not None:
            ours.setdefault((f.element, c.signature()), to_decimal(f.value))
    # ponytail: typed members (director 2, shareholder 3) are numbered by each
    # tool as it pleases, so one is carried only on an axis this filing does
    # not use at all; align members by their naming text (as
    # app.compare._align_typed does) if those facts start to matter.
    typed_here = {(d.axis, d.domain) for f in facts if f.context_id in by_id
                  for d in by_id[f.context_id].dims if isinstance(d, TypedDim)}
    wanted, seen, theirs = _periods(rp, PRIOR), set(), []
    for f in last["facts"]:
        lc = last["contexts"].get(f.context_id)
        value = None if f.is_nil else to_decimal(f.value)
        if lc is None or value is None or lc.signature()[0] not in wanted:
            continue
        unit = _numeric(db, f.element, lc.period[0])
        key = (f.element, lc.signature())
        if unit is None or key in seen or not _dims_ok(db, lc.dims):
            continue                         # text, a date, or not in this taxonomy
        if f.element in _this_year_only():
            out["this_year_only"] = out.get("this_year_only", 0) + 1
            continue                         # MCA rejects it for the prior year
        if exact_only and unit[0] == "INR" and value % quantum != 0:
            out["imprecise"] += 1            # would need rounding: never carried
            continue
        seen.add(key)
        theirs.append((f, lc, value, unit, key))

    # a line this year's accounts restate (ours differs, in any context):
    # last year's breakdown of it — by member or by the lines that sum into
    # it — breaks down a figure this filing no longer reports
    restated = defaultdict(set)              # period -> the line and all beneath it
    for f, lc, value, _, key in theirs:
        if key in ours and ours[key] != value:
            restated[key[1][0]] |= {f.element} | _descendants(db, f.element)

    opening = _periods(rp, ("I_PPY",))
    closing = _periods(rp, ("I_PY", "D_PY"))
    rolls, made = _roll_forwards(db), _Contexts(contexts, cin)
    for f, lc, value, unit, key in theirs:
        period = key[1][0]
        if key in ours:                      # ours wins
            out["ours"] += 1
            out["ours_differ"] += ours[key] != value
        elif f.element in restated[period]:
            out["restated"] += 1
        elif period in opening and f.element not in rolls:
            out["earlier"] += 1
        elif any(isinstance(d, TypedDim) and (d.axis, d.domain) in typed_here
                 for d in lc.dims):
            out["typed_skipped"] += 1
        else:
            ctx = made.get(lc.period, lc.dims)
            out["add"].append((Fact(element=f.element, context_id=ctx.id,
                                    value=str(f.value).strip(), unit_id=unit[0],
                                    decimals=unit[1]), ctx))
    while True:
        out["add"], gone = keep_consistent(facts, contexts, out["add"], db, rules)
        out["dropped"] += gone
        # an opening balance stays only beside its roll-forward: a movement or
        # closing balance of it, for the same members, that this filing files
        filed = set(ours) | {(f.element, c.signature()) for f, c in out["add"]}
        lone = {id(f) for f, c in out["add"] if c.signature()[0] in opening and not any(
            (e, (p, c.signature()[1])) in filed for e in rolls[f.element] for p in closing)}
        if not lone:
            break
        out["earlier"] += len(lone)
        out["add"] = [(f, c) for f, c in out["add"] if id(f) not in lone]
    _carry_row_identifiers(out, last, ours, db, made)
    used = {c.id for _, c in out["add"]}
    out["contexts"] = [c for c in made.new if c.id in used]
    return out


def _carry_row_identifiers(out, last, ours, db, made) -> None:
    """A carried row of a table keeps the words that identify it.

    Only figures are carried above, because only figures can be checked. But
    a table's row is not a row without its name: MCA asks for the
    shareholder's name, the type of share and the country beside the holding,
    and rejects the row when they are missing ("mandatory element(s)
    ['TypeOfShare','NameOfShareholder', …] is/are not present", Syeds
    2024-25). So for every DIMENSIONAL row this carry files into, last year's
    own non-numeric facts for that same row come too — never a figure, never
    a date, and never over anything this filing already says.
    """
    rows = {c.signature() for _f, c in out["add"] if c.dims}
    if not rows:
        return
    have = {(f.element, c.signature()) for f, c in out["add"]} | set(ours)
    taken = 0
    for f in last["facts"]:
        lc = last["contexts"].get(f.context_id)
        if lc is None or not lc.dims or lc.signature() not in rows:
            continue
        e = db.element(f.element)
        if e is None or f.is_nil or e["abstract"]:
            continue
        if is_numeric(e["data_type"]) or e["data_type"] == "dateItemType":
            continue                         # a figure or a date: never carried here
        key = (f.element, lc.signature())
        if key in have or not str(f.value or "").strip():
            continue
        have.add(key)
        ctx = made.get(lc.period, lc.dims)
        out["add"].append((Fact(element=f.element, context_id=ctx.id,
                                value=str(f.value).strip()), ctx))
        taken += 1
    out["identifiers"] = taken


# -------------------------------------------------------------------- zeros
def _face(db, rules, section) -> set:
    """Elements presented on the face of a primary statement."""
    elrs = rules.get("statement_elrs", {}).get(section) or []
    marks = ",".join("?" * len(elrs))
    return {r[0] for r in db.con.execute(
        f"SELECT child FROM presentation WHERE elr IN ({marks})", elrs)} if elrs else set()


def zero_cells(facts, contexts, rp, db, rules, last, complete=(), never=()) -> dict:
    """Dimension-less balances at this year end that may be filed as 0:
    {"add": [(Fact, Context)], "why": {id(fact): ("provable", total) |
    ("standing", statement)}, "dropped": [...]}. Only cells that were 0 at
    last year's year end in last year's filing (`last`) — not absent from it,
    not a figure.

    complete: statements whose every labelled line with a figure is filed.
    never: elements the nil-able logic left unknown — they stay unknown."""
    never = set(never)
    by_sig = {}
    for c in contexts:
        if not c.dims:
            by_sig.setdefault(c.signature(), c)
    sig_of = {c.id: c.signature() for c in contexts if not c.dims}
    known, have, where = {}, set(), defaultdict(set)
    for f in facts:
        sig = sig_of.get(f.context_id)
        if sig is None:
            continue
        have.add((f.element, sig))
        v = None if f.is_nil else to_decimal(f.value)
        if v is not None:
            known.setdefault((f.element, sig), v)
            where[f.element].add(sig)
    zero_years = defaultdict(set)            # element -> year ends it was 0 at
    for f in last["facts"]:
        lc = last["contexts"].get(f.context_id)
        v = None if f.is_nil or lc is None or lc.dims else to_decimal(f.value)
        if v is not None and v == 0:
            zero_years[f.element].add(lc.period[-1])
    cells, why = {}, {}                      # (element, sig) -> Context; -> reason

    def can_offer(element, ctx) -> bool:
        key = (element, ctx.signature())
        return not (key in have or key in cells or element in never
                    or rp.py_end not in zero_years.get(element, ())
                    or _numeric(db, element, ctx.period[0]) is None)

    # ---- provable: a filed total equals its filed lines to the rupee, and
    # every line of it not filed is one the taxonomy adds (never subtracts) --
    at = _periods(rp, ZERO_AT)
    groups = _calc_groups(db)
    grew = True
    while grew:                              # downward through proven zeros only
        grew = False
        for (_, parent), kids in groups.items():
            for sig in list(where.get(parent, ())):
                if sig[0] not in at:
                    continue
                present = [(c, w) for c, w in kids if (c, sig) in known]
                absent = [(c, w) for c, w in kids if (c, sig) not in known]
                # no tolerance: inside a rounding band a real line of one
                # rounding unit would pass for 0; and a subtracted line can
                # cancel an added one without either being 0
                if (known[(parent, sig)] != sum((w * known[(c, sig)] for c, w in present),
                                                Decimal(0))
                        or any(w != 1 for _, w in absent)):
                    continue
                for child, _ in absent:
                    if can_offer(child, by_sig[sig]):
                        cells[(child, sig)], why[(child, sig)] = by_sig[sig], ("provable", parent)
                        known[(child, sig)] = Decimal(0)
                        where[child].add(sig)
                        grew = True

    # ---- standing: 0 in both years of last year's filing, on the face of
    # a statement whose every line with a figure is filed ------------------
    ends = set([rp.py_end, rp.ppy_end][:STANDING_YEARS])
    faces = {s: _face(db, rules, s) for s in sorted(complete)}
    for ctx in [c for sig, c in by_sig.items() if sig[0] in at]:
        for element, years in zero_years.items():
            section = next((s for s, face in faces.items() if element in face), None)
            if section and ends <= years and can_offer(element, ctx):
                key = (element, ctx.signature())
                cells[key], why[key] = ctx, ("standing", section)

    add = []
    for (element, _), ctx in cells.items():
        unit_id, decimals = _numeric(db, element, ctx.period[0])
        add.append((Fact(element=element, context_id=ctx.id, value="0",
                         unit_id=unit_id, decimals=decimals), ctx))
    reasons = {id(f): why[(f.element, c.signature())] for f, c in add}
    add, dropped = keep_consistent(facts, contexts, add, db, rules)
    return {"add": add, "why": reasons, "dropped": dropped}


# ---------------------------------------------------------------- decisions
def set_key(added) -> str:
    """What the CS is asked to accept, as one fingerprint: the same cells with
    the same figures give the same key; anything else asks again."""
    rows = sorted([f.element, repr(c.signature()[0]),
                   sorted(map(repr, c.signature()[1])), str(f.value)] for f, c in added)
    return hashlib.sha256(json.dumps(rows).encode()).hexdigest()


def _rows(added, db, why) -> list:
    """The expandable list: standard label, dimensions, period, figure, why."""
    from app.compare import _SUFFIX, _period
    from app.services import _std_label

    def dims(ctx):
        return " · ".join(sorted(
            _SUFFIX.sub("", _std_label(db, split_qname(d.member)[1]))
            if isinstance(d, ExplicitDim)
            else f"{_SUFFIX.sub('', _std_label(db, split_qname(d.axis)[1]))} {d.value}"
            for d in ctx.dims))
    rows = [{"element": f.element, "label": _std_label(db, f.element),
             "detail": dims(c), "period": _period(c.signature()[0]),
             "value": _shown(f.value), "why": why(f, c)} for f, c in added]
    return sorted(rows, key=lambda r: (r["label"], r["detail"], r["period"]))


def _shown(value) -> str:
    """A carried value as the decision list shows it: a figure with digit
    grouping, a word (a shareholder's name, a type of share) as it stands."""
    number = to_decimal(value)
    return f"{number:,}" if number is not None else str(value)[:60]


def _n(n, word) -> str:
    return f"{n:,} {word}{'' if n == 1 else 's'}"


def _settle(out, kind, added, contexts, answers, db, why, *, title, detail, button,
            filed, changed) -> None:
    """One decision, by what the CS last said about it:
    yes to exactly this set -> its facts are added, with a warning (`filed`);
    yes to another set      -> nothing added, a warning (`changed`: code and
                               noun), and the question is put again, blocking;
    no to exactly this set  -> offered still, marked declined;
    anything else           -> offered."""
    key = set_key(added) if added else None
    said = (answers or {}).get(kind) or {}
    same = said.get("key") == key
    if added and same and said.get("answer") == "yes":
        out["facts"] += [f for f, _ in added]
        out["contexts"] += contexts
        out["findings"].append(filed)
        return
    stale = said.get("answer") == "yes"      # for a list that is no longer the list
    if stale:
        code, noun = changed
        was = f"{said['count']:,} {noun}" if isinstance(said.get("count"), int) else noun
        out["findings"].append((code, (
            f"You said yes to {was} from last year's filing, but that list has changed "
            f"since (now {len(added):,}). Nothing from it is filed until you answer "
            f"again" + (" below." if added else " — and there is nothing left to offer."))))
    if added:
        if said and not same:
            detail = "This list has changed since you last answered. " + detail
        out["decisions"].append({
            "kind": kind, "key": key, "optional": True, "changed": stale,
            "declined": same and said.get("answer") == "no",
            "title": title, "detail": detail, "button": button, "resolves": 0,
            "count": len(added), "rows": _rows(added, db, why)})


def complete(facts, contexts, *, rp, cin, db, last_year_xml=None, answers=None,
             complete_sections=(), never_zero=(), level=None) -> dict:
    """What generation adds from last year's filing, and what it asks first.

    Returns {"facts", "contexts": to append — only what the CS accepted;
    "findings": [(code, message)] warnings; "decisions": the open ones, in the
    shape the Generate screen's decisions have, plus key / rows / optional /
    declined / changed (a yes was given for an earlier list)}. answers = this
    filing's stored answers {kind: {"key", "answer", "count"}}. Without this
    company's filing for exactly the previous year, nothing is offered."""
    from app.services import SECTION_TITLE, _std_label
    from engine.rounding import current_level
    rules = load_rules(DEFAULT_RULES, db)
    out = {"facts": [], "contexts": [], "findings": [], "decisions": []}
    last, why_not = read_last_year(last_year_xml, cin, rp, rules.get("rounding_element"))
    if why_not:
        out["findings"].append(("LAST_YEAR_NOT_USED", why_not))
    got = {"add": [], "contexts": [], "dropped": [], "ours": 0, "ours_differ": 0,
           "restated": 0, "earlier": 0, "typed_skipped": 0, "note": None}
    zero = {"add": [], "why": {}}
    if last:
        got = prior_year_carry(facts, contexts, rp, cin, last, db, rules,
                               level or current_level())
        zero = zero_cells(facts, contexts, rp, db, rules, last,
                          complete=complete_sections, never=never_zero)
    if got["note"]:
        out["findings"].append(("PY_NOT_CARRIED", got["note"]))

    # ---- prior-year figures ------------------------------------------
    n = len(got["add"])
    zeros = sum(1 for f, _ in got["add"] if to_decimal(f.value) == 0)
    left = ""
    if got["restated"]:
        left += (f" {_n(got['restated'], 'figure')} not carried because this year's "
                 f"accounts restate the line (or the line they break down).")
    if got["dropped"]:
        reasons = {t for _, _, t in got["dropped"] if t}
        totals = sorted(_std_label(db, t) for t in reasons if db.element(t) is not None)
        codes = sorted(t for t in reasons if db.element(t) is None
                       and t not in {bi["id"] for bi in rules.get("balance_identities", [])})
        left += (f" {_n(len(got['dropped']), 'more figure')} left out"
                 + (f": with them {', '.join(totals[:4])}"
                    f"{' and others' if len(totals) > 4 else ''} would not add up to what "
                    f"this year's statements show for the prior year" if totals else "")
                 + (f"{';' if totals else ':'} the checks would flag them "
                    f"({', '.join(codes)})" if codes else "") + ".")
    if got["earlier"]:
        left += (f" {_n(got['earlier'], 'balance')} from the year before last not "
                 f"carried: only the opening balance of a movement this filing reports is.")
    if got["typed_skipped"]:
        left += (f" {_n(got['typed_skipped'], 'figure')} about numbered parties "
                 f"(directors, shareholders, related parties) not carried: this "
                 f"filing numbers them itself.")
    if got.get("imprecise"):
        left += (f" {_n(got['imprecise'], 'figure')} not carried: last year's filing "
                 f"declared another rounding level and these would need rounding "
                 f"to this one.")
    _settle(
        out, CARRY, got["add"], got["contexts"], answers, db,
        lambda f, c: ("opening balance in last year's filing"
                      if c.period[-1] == rp.ppy_end else "as filed last year"),
        title=f"Carry {_n(n, 'prior-year figure')} from last year's accepted filing "
              f"that this year's workbook doesn't supply?",
        detail=f"Last year's filing (year ended {rp.py_end:%d %b %Y}) carries them as "
               f"its own figures: {n - zeros:,} amounts and {zeros:,} zeros. Where this "
               f"year's statements already give a prior-year figure, yours is kept "
               f"({got['ours']:,} kept, {got['ours_differ']:,} of them different).{left} "
               f"Nothing is added unless you say yes.",
        button=f"Carry {_n(n, 'prior-year figure')}",
        filed=("PY_CARRIED", f"{_n(n, 'prior-year figure')} ({n - zeros:,} amounts, "
               f"{zeros:,} zeros) were carried from last year's accepted filing (year "
               f"ended {rp.py_end:%d %b %Y}), as you chose — this year's workbook "
               f"doesn't supply them.{left}"),
        changed=("PY_CARRY_CHANGED", "prior-year figures"))

    # ---- current-year zeros ------------------------------------------
    kinds = [zero["why"][id(f)][0] for f, _ in zero["add"]]
    p, s = kinds.count("provable"), kinds.count("standing")

    def why(f, c):
        kind, what = zero["why"][id(f)]
        if kind == "provable":
            return (f"0 last year; {_std_label(db, what)} equals the lines filed "
                    f"under it exactly")
        return (f"0 in both years of last year's filing; every "
                f"{SECTION_TITLE.get(what, what)} line with a figure is filed")
    one = p + s == 1
    said = "; ".join(x for x in (
        f"{p:,} follow{'s' if p == 1 else ''} by arithmetic — a total you file equals "
        f"the lines filed under it exactly, so its other lines are 0" if p else "",
        f"{s:,} {'was' if s == 1 else 'were'} 0 in both years of last year's filing, on "
        f"a statement where every line with a figure is filed (none left out)"
        if s else "") if x)
    _settle(
        out, ZEROS, zero["add"], [], answers, db, why,
        title=f"File {_n(p + s, 'zero')} that " + " / ".join(x for x in (
            f"follow{'s' if one else ''} from the totals already confirmed" if p else "",
            f"{'was' if one else 'were'} zero in both years of last year's filing"
            if s else "") if x) + "?",
        detail=f"{'It was' if one else 'All were'} 0 in last year's filing: {said}. "
               f"Read the list first — a line whose amount your workbook shows inside "
               f"another line is not a zero. No other blank is filled, and nothing is "
               f"added unless you say yes.",
        button=f"File {_n(p + s, 'zero')}",
        filed=("ZEROS_FILED", f"{_n(p + s, 'zero')} filed for lines that were 0 in last "
               f"year's filing, as you chose: {said}."),
        changed=("ZEROS_CHANGED", "zeros"))
    return out
