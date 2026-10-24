"""
Structural validation — mandatory elements, schema/type consistency.

Ports and extends legacy/xbrl_generator/validators/business_rules.py
(_validate_mandatory_elements), but the mandatory list is data-driven
(data/validator_rules.json, DB-validated) rather than hardcoded, and every
emitted concept's existence / period type / unit is checked against
taxonomy.db.
"""

import re
from datetime import date

from engine.facts import is_numeric, derive_unit
from validators.model import Finding, Severity
from validators.util import to_decimal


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

    # 5) mandatory elements present (AOC-4 always-required) — as the filing's
    #    own figure for THIS year: a plain (undimensioned) fact in a context
    #    ending at the reporting date. A breakdown (ProfitLossForPeriod under
    #    the Surplus reserve, ShareCapital by class) or last year's figure
    #    alone doesn't answer the question.
    plain = [c for c in fs.contexts.values() if c.id in fs.nondim_context_ids]
    cy_end = max((c.period[-1] for c in plain), default=None)
    filed_cy = {f.element for f in fs.facts if f.context_id in fs.nondim_context_ids
                and fs.contexts[f.context_id].period[-1] == cy_end}
    for m in rules.get("mandatory_always", []):
        if m in filed_cy:
            continue
        if m in fs.present:
            add("MANDATORY_MISSING", Severity.ERROR,
                f"Mandatory element {m} is filed only under a breakdown or for "
                f"last year — the statement's own figure for this year is "
                f"missing", element=m)
        else:
            add("MANDATORY_MISSING", Severity.ERROR,
                f"Mandatory element missing from the filing: {m}", element=m)

    # 6) inconsistent duplicates: the same element in the same (s-equal)
    #    context and unit with DIFFERENT values — the filing would state two
    #    answers to one question. Equal duplicates are legal XBRL.
    seen = {}
    for f in fs.facts:
        if f.is_nil:
            continue
        ctx = fs.contexts.get(f.context_id)
        if ctx is None:
            continue                      # already reported as CONTEXT_UNDEFINED
        key = (f.element, ctx.signature(), f.unit_id)
        num = to_decimal(f.value)
        val = num if num is not None else str(f.value or "").strip()
        first = seen.setdefault(key, (val, f.context_id))
        if first[0] != val:
            add("DUPLICATE_CONFLICT", Severity.ERROR,
                f"{f.element} has two different values for the same period "
                f"({first[0]} vs {val})", element=f.element,
                context_id=f.context_id)

    # 7) every value must be valid for its element's type — what an XML
    #    schema check (MCA's tool) rejects: a non-number in a numeric
    #    element, a non-date in a date, a non-boolean, a value outside a
    #    taxonomy enumeration or off a PAN/DIN/CIN-style format facet
    for f in fs.facts:
        if f.is_nil or f.value is None:
            continue
        e = db.element(f.element)
        if e is None:
            continue                      # already ELEMENT_UNKNOWN
        bad = _type_problem(str(f.value).strip(), e["data_type"], db)
        if bad:
            add("TYPE_INVALID", Severity.ERROR,
                f"{f.element} = {str(f.value)[:40]!r} {bad}",
                element=f.element, context_id=f.context_id)
            continue
        # 8) a share count is a whole number — 2.99 under a shares element is
        #    a per-share figure (EPS) on the wrong tag. Schema-valid, so MCA's
        #    tool files it silently; no accepted filing has a fractional count.
        n = to_decimal(f.value)
        if (derive_unit(e["data_type"])[0] == "Shares" and n is not None
                and n != n.to_integral_value()):
            add("SHARES_FRACTIONAL", Severity.ERROR,
                f"{f.element} = {f.value} is a number of shares, which can't "
                f"have a fraction — this looks like a per-share figure (EPS)",
                element=f.element, context_id=f.context_id)

    return findings


_DATE = re.compile(r"\d{4}-\d{2}-\d{2}(Z|[+-]\d{2}:\d{2})?")


def _type_problem(v: str, data_type: str, db):
    """Why a lexical value is invalid for an item type, or None."""
    if is_numeric(data_type):
        return None if to_decimal(v) is not None else "is not a number"
    if data_type == "dateItemType":
        if not _DATE.fullmatch(v):
            return "is not a date (YYYY-MM-DD)"
        try:
            date.fromisoformat(v[:10])
        except ValueError:
            return "is not a real date"
        return None
    if data_type == "booleanItemType":
        return None if v in ("true", "false", "1", "0") else "is not true/false"
    facets = db.type_facets(data_type)
    if facets.get("enumeration") and v not in facets["enumeration"]:
        return f"is not one of the allowed values {facets['enumeration']}"
    if facets.get("length") and len(v) != int(facets["length"][0]):
        return f"must be {facets['length'][0]} characters"
    if facets.get("pattern") and not any(re.fullmatch(p, v) for p in facets["pattern"]):
        return "is not in the required format"
    return None
