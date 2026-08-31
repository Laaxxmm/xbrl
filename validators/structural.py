"""
Structural validation - mandatory elements, schema/type consistency,
date checks, nil-fact rules, context uniqueness, unit consistency,
dimensional completeness, and presentation consistency.

Ports and extends legacy/xbrl_generator/validators/business_rules.py
(_validate_mandatory_elements), but the mandatory list is data-driven
(data/validator_rules.json, DB-validated) rather than hardcoded, and every
emitted concept's existence / period type / unit is checked against
taxonomy.db.

Phase E additions (MCA V5.1 pre-compliance):
- validate_dates: date validity, start<end, FY April 1, period <= 15 months
- validate_nil_facts: mandatory elements should be nil-emitted if absent,
  nillable=0 elements must not be nil
- validate_context_uniqueness: duplicate context signatures (error),
  orphan contexts (warning)
- validate_unit_consistency: monetary->INR, perShare->INR/shares, unused units
- validate_dimensions: axes/members exist in DB, typed domains valid
- validate_presentation: missing entire ELR, parent missing but children present
"""

from collections import defaultdict
from datetime import date, timedelta
from typing import Dict, List, Set, Tuple

from engine.contexts import ExplicitDim, TypedDim
from engine.facts import is_numeric
from engine.namespaces import split_qname
from validators.model import Finding, Severity


# ------------------------------------------------------------------
# Original structural validator (E0)
# ------------------------------------------------------------------
def validate_structural(fs, db, rules) -> list:
    findings = []

    def add(code, sev, msg, element=None, context_id=None, **detail):
        findings.append(Finding(code, sev, msg, element, context_id, detail))

    # 1) every fact's element must resolve in taxonomy.db (Guardrail 2)
    for f in fs.facts:
        e = db.element(f.element)
        if e is None:
            add("ELEMENT_UNKNOWN", Severity.ERROR,
                f"Element not in taxonomy: {f.element}", element=f.element,
                context_id=f.context_id)
            continue

        # 2) context must exist
        ctx = fs.contexts.get(f.context_id)
        if ctx is None:
            add("CONTEXT_UNDEFINED", Severity.ERROR,
                f"Fact references undefined context {f.context_id!r}",
                element=f.element, context_id=f.context_id)
            continue

        # 3) period-type consistency (a duration element cannot sit in an
        #    instant context — structurally invalid XBRL)
        if e["period_type"] != ctx.period[0]:
            add("PERIOD_MISMATCH", Severity.ERROR,
                f"{f.element} is {e['period_type']} but its context is "
                f"{ctx.period[0]}", element=f.element, context_id=f.context_id)

        # 4) unit consistency
        if not f.is_nil:
            numeric = is_numeric(e["data_type"])
            if numeric and f.unit_id is None:
                add("UNIT_MISSING", Severity.ERROR,
                    f"Numeric {f.element} ({e['data_type']}) has no unit",
                    element=f.element, context_id=f.context_id)
            elif not numeric and f.unit_id is not None:
                add("UNIT_UNEXPECTED", Severity.ERROR,
                    f"Non-numeric {f.element} ({e['data_type']}) carries a unit",
                    element=f.element, context_id=f.context_id)

    # 5) mandatory elements present (AOC-4 always-required)
    for m in rules.get("mandatory_always", []):
        if m not in fs.present:
            add("MANDATORY_MISSING", Severity.ERROR,
                f"Mandatory element missing from the filing: {m}", element=m)

    return findings


# ------------------------------------------------------------------
# E2: Date validation
# ------------------------------------------------------------------
_MAX_FY_MONTHS = 15  # Indian companies can have extended FY up to 15 months


def _context_period_dates(ctx) -> Tuple:
    """Return (start_date, end_date) for a context. For instant, start=end."""
    if ctx.period[0] == "instant":
        return ctx.period[1], ctx.period[1]
    else:
        return ctx.period[1], ctx.period[2]


def _context_signature(ctx) -> Tuple:
    """Build a hashable signature from a context's period + dimensions."""
    per = ctx.period
    if per[0] == "instant":
        per_sig = ("instant", per[1].isoformat())
    else:
        per_sig = ("duration", per[1].isoformat(), per[2].isoformat())
    dim_sigs = []
    for d in (ctx.dims or ()):
        if isinstance(d, ExplicitDim):
            dim_sigs.append(("explicit", d.axis, d.member))
        elif isinstance(d, TypedDim):
            dim_sigs.append(("typed", d.axis, d.domain, str(d.value)))
    return (per_sig, tuple(sorted(dim_sigs)))


def validate_dates(fs, db) -> list:
    findings = []

    def add(code, sev, msg, element=None, context_id=None, **detail):
        findings.append(Finding(code, sev, msg, element, context_id, detail))

    seen_durations = set()  # track (start, end) to avoid duplicate checks
    for ctx_id, ctx in fs.contexts.items():
        start_d, end_d = _context_period_dates(ctx)

        # Validate dates are actual date objects
        if not isinstance(start_d, date) or not isinstance(end_d, date):
            add("DATE_INVALID_FORMAT", Severity.ERROR,
                f"Context {ctx_id} has invalid date format",
                context_id=ctx_id)
            continue

        if ctx.period[0] == "duration":
            sig = (start_d, end_d)
            if sig in seen_durations:
                continue
            seen_durations.add(sig)

            # Check start < end
            if start_d >= end_d:
                add("DATE_START_AFTER_END", Severity.ERROR,
                    f"Reporting period start {start_d} is not before end {end_d}",
                    context_id=ctx_id)

            # Check period <= 15 months
            period_days = (end_d - start_d).days
            max_days = _MAX_FY_MONTHS * 30  # approximate
            if period_days > max_days:
                add("DATE_PERIOD_TOO_LONG", Severity.ERROR,
                    f"Reporting period exceeds {_MAX_FY_MONTHS} months "
                    f"({period_days} days from {start_d} to {end_d})",
                    context_id=ctx_id)
            elif period_days > 365:  # > 12 months
                add("DATE_EXTENDED_PERIOD", Severity.WARNING,
                    f"Reporting period exceeds 12 months "
                    f"({period_days} days from {start_d} to {end_d}) — "
                    f"extended financial year",
                    context_id=ctx_id)

            # Check FY starts on April 1 (Indian FY requirement)
            if start_d.month != 4 or start_d.day != 1:
                add("DATE_FY_START_NOT_APRIL", Severity.WARNING,
                    f"Reporting period starts on {start_d}, not April 1 — "
                    f"Indian companies should report FY starting April 1",
                    context_id=ctx_id)

    return findings


# ------------------------------------------------------------------
# E3: Nil-fact rules
# ------------------------------------------------------------------
def validate_nil_facts(fs, db, rules) -> list:
    findings = []

    def add(code, sev, msg, element=None, context_id=None, **detail):
        findings.append(Finding(code, sev, msg, element, context_id, detail))

    # For mandatory elements that are NOT present in the filing,
    # they should be nil-emitted (xsi:nil="true")
    for m in rules.get("mandatory_always", []):
        if m not in fs.present:
            add("MANDATORY_NIL_MISSING", Severity.WARNING,
                f"Mandatory element {m} is absent and should be "
                f"nil-emitted (xsi:nil='true')", element=m)

    # Check: if an element has nillable=0 in the DB, it MUST NOT be nil
    for f in fs.facts:
        if not f.is_nil:
            continue
        e = db.element(f.element)
        if e is None:
            continue  # ELEMENT_UNKNOWN already caught by validate_structural
        if e.get("nillable") == 0:
            add("NIL_ON_NONNILLABLE", Severity.ERROR,
                f"Element {f.element} has nillable=0 in taxonomy and "
                f"cannot be nil", element=f.element, context_id=f.context_id)

    return findings


# ------------------------------------------------------------------
# E4: Context uniqueness
# ------------------------------------------------------------------
def validate_context_uniqueness(fs, db) -> list:
    findings = []

    def add(code, sev, msg, element=None, context_id=None, **detail):
        findings.append(Finding(code, sev, msg, element, context_id, detail))

    # Collect referenced context IDs from facts
    referenced_ctx_ids = set()
    for f in fs.facts:
        referenced_ctx_ids.add(f.context_id)

    # Build context signature -> [context_id] mapping
    sig_map: Dict[Tuple, List[str]] = defaultdict(list)
    for ctx_id, ctx in fs.contexts.items():
        sig = _context_signature(ctx)
        sig_map[sig].append(ctx_id)

    # Check for duplicate signatures
    for sig, ctx_ids in sig_map.items():
        if len(ctx_ids) > 1:
            for cid in ctx_ids[1:]:
                add("DUPLICATE_CONTEXT", Severity.ERROR,
                    f"Context {cid} has the same signature (period + dimensions) "
                    f"as {ctx_ids[0]} — duplicate contexts are not allowed",
                    context_id=cid,
                    detail={"duplicate_of": ctx_ids[0],
                            "all_ids": ctx_ids})

    # Check for orphan contexts (defined but not used by any fact)
    for ctx_id in fs.contexts:
        if ctx_id not in referenced_ctx_ids:
            add("ORPHAN_CONTEXT", Severity.WARNING,
                f"Context {ctx_id} is defined but not referenced by any fact",
                context_id=ctx_id)

    return findings


# ------------------------------------------------------------------
# E5: Unit consistency
# ------------------------------------------------------------------
_MONETARY_MEASURES = {"iso4217:inr"}
_SHARES_MEASURES = {"xbrli:shares"}
_PURE_MEASURES = {"xbrli:pure"}


def validate_unit_consistency(fs, db, units) -> list:
    findings = []

    def add(code, sev, msg, element=None, context_id=None, **detail):
        findings.append(Finding(code, sev, msg, element, context_id, detail))

    # Build unit_id -> Unit lookup
    unit_map = {u.id: u for u in units}

    # Collect which unit IDs are referenced by facts
    referenced_unit_ids = set()
    for f in fs.facts:
        if f.unit_id:
            referenced_unit_ids.add(f.unit_id)

    # Check each fact's unit against its data type
    for f in fs.facts:
        if f.is_nil or f.unit_id is None:
            continue
        e = db.element(f.element)
        if e is None:
            continue
        u = unit_map.get(f.unit_id)
        if u is None:
            continue  # unknown unit — not this validator's concern

        dt = e["data_type"]

        if dt == "monetaryItemType":
            # Must use INR (simple) or INR/pure (compound)
            if u.is_compound():
                num_measure = (u.numerator or "").lower()
                den_measure = (u.denominator or "").lower()
                if (num_measure not in _MONETARY_MEASURES
                        or den_measure not in _PURE_MEASURES):
                    add("UNIT_WRONG_MEASURE", Severity.ERROR,
                        f"Monetary element {f.element} uses unit {f.unit_id} "
                        f"({u.numerator}/{u.denominator}) — expected iso4217:INR/xbrli:pure "
                        f"or iso4217:INR",
                        element=f.element, context_id=f.context_id)
            else:
                measure = (u.measure or "").lower()
                if measure not in _MONETARY_MEASURES:
                    add("UNIT_WRONG_MEASURE", Severity.ERROR,
                        f"Monetary element {f.element} uses unit {f.unit_id} "
                        f"({u.measure}) — expected iso4217:INR",
                        element=f.element, context_id=f.context_id)

        elif dt == "perShareItemType":
            # Must use INR/shares (compound)
            if not u.is_compound():
                add("UNIT_WRONG_MEASURE", Severity.ERROR,
                    f"Per-share element {f.element} uses simple unit {f.unit_id} "
                    f"— expected compound iso4217:INR/xbrli:shares",
                    element=f.element, context_id=f.context_id)
            else:
                num_measure = (u.numerator or "").lower()
                den_measure = (u.denominator or "").lower()
                if (num_measure not in _MONETARY_MEASURES
                        or den_measure not in _SHARES_MEASURES):
                    add("UNIT_WRONG_MEASURE", Severity.ERROR,
                        f"Per-share element {f.element} uses unit {f.unit_id} "
                        f"({u.numerator}/{u.denominator}) — expected "
                        f"iso4217:INR/xbrli:shares",
                        element=f.element, context_id=f.context_id)

        elif dt == "sharesItemType":
            # Must use shares
            if u.is_compound():
                add("UNIT_WRONG_MEASURE", Severity.ERROR,
                    f"Shares element {f.element} uses compound unit {f.unit_id} "
                    f"— expected simple xbrli:shares",
                    element=f.element, context_id=f.context_id)
            else:
                measure = (u.measure or "").lower()
                if measure not in _SHARES_MEASURES:
                    add("UNIT_WRONG_MEASURE", Severity.ERROR,
                        f"Shares element {f.element} uses unit {f.unit_id} "
                        f"({u.measure}) — expected xbrli:shares",
                        element=f.element, context_id=f.context_id)

    # Check for unused units (defined but not referenced by any fact)
    for u in units:
        if u.id not in referenced_unit_ids:
            add("UNUSED_UNIT", Severity.WARNING,
                f"Unit {u.id} is defined but not referenced by any fact",
                detail={"unit_id": u.id})

    return findings


# ------------------------------------------------------------------
# E6: Dimensional completeness
# ------------------------------------------------------------------
def validate_dimensions(fs, db) -> list:
    findings = []

    def add(code, sev, msg, element=None, context_id=None, **detail):
        findings.append(Finding(code, sev, msg, element, context_id, detail))

    # Collect all axes and their valid members from the DB
    # axis_local -> set of member_locals
    axis_member_map: Dict[str, Set[str]] = {}
    for row in db.con.execute(
            "SELECT from_el, to_el FROM dimensions "
            "WHERE arcrole IN ('dimension-domain', 'domain-member')").fetchall():
        axis_member_map.setdefault(row["from_el"], set()).add(row["to_el"])

    # Collect all typed domains from DB for quick lookup
    typed_domain_names = set()
    for row in db.con.execute("SELECT name FROM typed_domains").fetchall():
        typed_domain_names.add(row["name"])

    # For each fact in a dimensional context, validate dimensions
    checked_axes = set()  # avoid repeating axis-level checks
    for ctx_id, ctx in fs.contexts.items():
        if not ctx.dims:
            continue
        for dim in ctx.dims:
            if isinstance(dim, ExplicitDim):
                # Extract local names from QNames
                _, axis_local = split_qname(dim.axis)
                _, member_local = split_qname(dim.member)

                # Check axis exists in DB
                axis_el = db.element(axis_local)
                if axis_el is None:
                    add("DIM_INVALID_AXIS", Severity.ERROR,
                        f"Axis {axis_local} (from {dim.axis}) not found in "
                        f"taxonomy.db",
                        context_id=ctx_id,
                        detail={"axis": dim.axis})
                    continue

                # Check member is a valid member under this axis
                valid_members = axis_member_map.get(axis_local, set())
                # Walk through the chain: axis -> domain -> sub-domain -> member
                # The axis_members() method in TaxonomyDB does this walking
                all_valid = set()
                frontier = [axis_local]
                seen = set()
                while frontier:
                    cur = frontier.pop()
                    for to_el in axis_member_map.get(cur, set()):
                        if to_el not in seen:
                            seen.add(to_el)
                            all_valid.add(to_el)
                            frontier.append(to_el)

                if member_local not in all_valid:
                    add("DIM_INVALID_MEMBER", Severity.ERROR,
                        f"Member {member_local} is not a valid member under "
                        f"axis {axis_local}",
                        context_id=ctx_id,
                        detail={"axis": dim.axis, "member": dim.member})

            elif isinstance(dim, TypedDim):
                # Extract axis local name
                _, axis_local = split_qname(dim.axis)

                # Check axis exists in DB
                axis_el = db.element(axis_local)
                if axis_el is None:
                    add("DIM_INVALID_AXIS", Severity.ERROR,
                        f"Typed axis {axis_local} (from {dim.axis}) not found "
                        f"in taxonomy.db",
                        context_id=ctx_id,
                        detail={"axis": dim.axis})
                    continue

                # Check typed domain exists
                _, domain_local = split_qname(dim.domain)
                domain = db.typed_domain(domain_local)
                if domain is None:
                    add("DIM_INVALID_TYPED_DOMAIN", Severity.ERROR,
                        f"Typed domain {domain_local} (from {dim.domain}) not "
                        f"found in taxonomy.db",
                        context_id=ctx_id,
                        detail={"domain": dim.domain})

    return findings


# ------------------------------------------------------------------
# E7: Presentation consistency
# ------------------------------------------------------------------
def validate_presentation(fs, db) -> list:
    findings = []

    def add(code, sev, msg, element=None, context_id=None, **detail):
        findings.append(Finding(code, sev, msg, element, context_id, detail))

    # Load presentation trees for all ELRs
    elrs = db.elrs()
    if not elrs:
        return findings

    # Build presentation structure: elr -> {parent: [children]}
    pres_trees: Dict[str, Dict[str, List[str]]] = {}
    for elr_rec in elrs:
        uri = elr_rec["uri"]
        rows = db.statement_tree(uri)
        tree: Dict[str, List[str]] = defaultdict(list)
        parents_in_tree = set()
        for r in rows:
            tree[r["parent"]].append(r["child"])
            parents_in_tree.add(r["parent"])
            parents_in_tree.add(r["child"])
        pres_trees[uri] = dict(tree)

    # For each ELR, check if ALL facts are missing
    for elr_rec in elrs:
        uri = elr_rec["uri"]
        definition = elr_rec.get("definition", "")
        tree = pres_trees.get(uri, {})
        if not tree:
            continue

        # Skip ELRs that are not primary financial statement roles
        # (i.e., skip abstract/label roles)
        if "role/netLabel" in uri or "role/negated" in uri:
            continue

        # Collect all elements in this ELR's tree
        all_tree_elements = set(tree.keys())
        for children in tree.values():
            all_tree_elements.update(children)

        # Check if any element from this tree is present
        has_any = bool(all_tree_elements & fs.present)

        if not has_any:
            # Only warn for substantive ELRs (those with >= 3 elements)
            if len(all_tree_elements) >= 3:
                add("PRESENTATION_ELRS_EMPTY", Severity.WARNING,
                    f"No facts found for statement {definition}",
                    detail={"elr": uri})

        # Check parent missing but children present
        for parent, children in tree.items():
            children_present = [c for c in children if c in fs.present]
            if children_present and parent not in fs.present:
                add("PRESENTATION_PARENT_MISSING", Severity.WARNING,
                    f"Parent {parent} is missing but "
                    f"{len(children_present)} child(ren) are present",
                    element=parent,
                    detail={"elr": uri,
                            "present_children": children_present})

    return findings
