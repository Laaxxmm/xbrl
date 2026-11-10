"""
Carry-forward reader — last year's accepted filing as a profile-shaped draft.

Almost everything the Company-details and Disclosures screens ask for is
already inside the XBRL the client filed last year. This module runs the
bindings in data/profile_fields.json in reverse (element -> profile field) and
returns the values in the shape profile.json uses, so the screens can offer
them instead of asking the CS to retype them.

Nothing here writes anything: the draft is a set of PROPOSALS. A value is
taken at the filing's latest period, cleaned by the same checks the screens
apply to typed input, and left out when it is missing or fails them — never
guessed. No element, axis or member name appears in this file (rule 2): they
all come from profile_fields.json and taxonomy.db.
"""

import json

from engine.facts import is_numeric
from engine.load import parse_instance
from engine.profile import DEFAULT_FIELDS
from matcher.normalize import normalize_label

STANDING, THIS_YEAR = "standing", "this_year"


class UnreadableFiling(ValueError):
    """The uploaded file is not an XBRL instance this tool can parse."""


def carry_class(db, bindings: list) -> str:
    """Is a bound profile field a STANDING detail (name, PAN, address, policy
    text — true until someone changes it) or THIS_YEAR's (a date, an amount,
    a percentage, a balance — true only for the year it was filed)? From the
    taxonomy where it can tell: a date or numeric type, or an instant
    (balance) element, is this year's. A binding's "carry" marker overrides
    it for the cases the taxonomy cannot tell (a date of birth)."""
    marks = {m["carry"] for m in bindings if m.get("carry")}
    if marks - {STANDING, THIS_YEAR} or len(marks) > 1:
        raise LookupError(f"profile_fields.json 'carry' must be '{STANDING}' or "
                          f"'{THIS_YEAR}' for {bindings[0]['element']}: {sorted(marks)}")
    if marks:
        return marks.pop()
    for m in bindings:
        e = db.element(m["element"])
        if (e["data_type"] == "dateItemType" or is_numeric(e["data_type"])
                or e["period_type"] == "instant"):
            return THIS_YEAR
    return STANDING


def same_entity(a: dict, b: dict, ids: list, first: str) -> bool:
    """Are two rows the same director / auditor / party? By a shared
    identifier (a field the taxonomy gives a fixed format: DIN, PAN) when
    both carry one, otherwise by the row's first field (the name)."""
    shared = [f for f in ids if a.get(f) and b.get(f)]
    if shared:
        return any(str(a[f]).upper() == str(b[f]).upper() for f in shared)
    return bool(a.get(first)) and \
        normalize_label(str(a.get(first))) == normalize_label(str(b.get(first) or ""))


def as_profile(draft: dict) -> dict:
    """The draft with last year's year-specific values folded back in — the
    profile that would regenerate last year's facts. For checks only; the
    screens never fill a year-specific value."""
    out = {k: v for k, v in draft.items() if k not in ("last_year_values", "period_end")}
    for k, v in draft.get("last_year_values", {}).items():
        if isinstance(v, list):
            out[k] = [{**row, **extra} for row, extra in zip(out.get(k, []), v)]
        elif isinstance(v, dict):
            out[k] = {**out.get(k, {}), **v}
        else:
            out[k] = v
    return out


def _local(qname: str) -> str:
    return qname.split(":")[-1]


def _order(key: str):
    """Rows in the filing's own order: by row number when the key is one
    ('2' before '10'), any other key after those, alphabetically."""
    return (0, int(key), "") if key.isdigit() else (1, 0, key)


def carry_forward(last_year_xml: str, db, fields_path: str = DEFAULT_FIELDS) -> dict:
    """Last year's filing -> a draft in profile.json's shape.

    Top level holds the STANDING values: the company-identity fields, the row
    lists (directors, auditors, related_parties, products, shareholders) and
    the disclosures / caro / note_textblocks maps, plus "cin" as filed.
    "last_year_values" holds THIS_YEAR's values in the same shape (row lists
    index-aligned with the standing ones) — for a "last year: …" hint only.
    "period_end" is the ISO date the filing's latest period closes on.
    Fields the wizard does not ask for (filing-injected, engine-fixed) are
    not read."""
    from app.services import (_input_spec, _clean_company_value,
                              _entity_sections, _caro_options)
    with open(fields_path, encoding="utf-8") as f:
        cfg = json.load(f)
    try:
        cin, contexts, _, facts, _ = parse_instance(last_year_xml)
    except Exception as exc:                 # an uploaded file: anything can be wrong with it
        raise UnreadableFiling(f"{type(exc).__name__}: {exc}") from exc
    ends = [c.period[-1] for c in contexts if not c.dims] or \
        [c.period[-1] for c in contexts]
    if not ends:
        return {}
    latest = max(ends)
    ctx = {c.id: c for c in contexts if c.period[-1] == latest}
    by_ctx, plain = {}, {}                   # context -> {element: text}; no-dimension facts
    for f in facts:
        text = str(f.value).strip() if f.value is not None else ""
        if f.context_id in ctx and text:
            by_ctx.setdefault(f.context_id, {}).setdefault(f.element, text)
            if not ctx[f.context_id].dims:
                plain.setdefault(f.element, text)

    draft, hints = {"cin": cin}, {}

    def clean(spec, raw):
        value, err = _clean_company_value(spec, raw)
        return None if err else value

    def side(bindings):
        return hints if carry_class(db, bindings) == THIS_YEAR else draft

    for m in cfg.get("company_identity", []):
        if m.get("from") == "filing" or "fixed" in m or m["element"] not in plain:
            continue
        v = clean(_input_spec(db, [m], set()), plain[m["element"]])
        if v is not None:
            side([m])[m["field"]] = v

    for store in ("disclosures", "note_textblocks"):
        for m in cfg.get(store, []):
            el = m["element"]
            if el in plain:
                v = clean(_input_spec(db, [{"field": el, "element": el}], set()), plain[el])
                if v is not None:
                    side([m]).setdefault(store, {})[el] = v

    caro = cfg.get("caro_disclosures")
    if caro:
        remarks = {m for m, _ in _caro_options(db, caro["axis"])}
        found = {}
        for cid, vals in by_ctx.items():
            dims = ctx[cid].dims
            if len(dims) == 1 and _local(dims[0].axis) == caro["axis"] \
                    and _local(getattr(dims[0], "member", "") or "") in remarks:
                for c in caro["clauses"]:
                    if c["element"] in vals:
                        found.setdefault(c["element"], []).append(
                            {"member": _local(dims[0].member), "text": vals[c["element"]]})
        for c in caro["clauses"]:
            if len(found.get(c["element"], [])) == 1:   # under two remarks: unknown
                side([c]).setdefault("caro", {})[c["element"]] = found[c["element"]][0]

    for key in ("company_entities", "disclosure_entities"):
        for ent in _entity_sections(db, cfg, key):
            rows, extra = _rows(ent, cfg, db, ctx, by_ctx, clean)
            if rows:
                draft[ent["source"]], hints[ent["source"]] = rows, extra

    draft["last_year_values"] = hints
    draft["period_end"] = latest.isoformat()
    return draft


def _row_key(dim, wrap) -> str:
    """What numbers a row: the typed member's value, or the index inside an
    indexed explicit member's name (prefix + n + suffix, from the config)."""
    if getattr(dim, "value", None) is not None:
        return dim.value
    name = _local(dim.member)
    if wrap and name.startswith(wrap[0]) and name.endswith(wrap[1]):
        return name[len(wrap[0]):len(name) - len(wrap[1])]
    return name


def _rows(ent, cfg, db, ctx, by_ctx, clean):
    """One repeatable section's rows as filed: (standing rows, this-year rows).
    A section bound on several axes (a director signs the board report, signs
    the accounts and is listed as KMP) is ONE row per person: rows from
    different axes are joined by same_entity, rows on the same axis never."""
    # (the row's axis, its bindings, the only axes a row's context may carry,
    #  what wraps the row number in an indexed member's name)
    axes = []
    if ent.get("fields_from"):
        sch = cfg[ent["fields_from"]]
        axes.append((sch["name_axis"], sch["fields"], {sch["name_axis"], sch["class_axis"]},
                     (sch["member_prefix"], sch["member_suffix"])))
    axes += [(g["axis"], g["fields"], {g["axis"]}, None)
             for g in cfg["dimensional_groups"] if g["source"] == ent["source"]]
    specs = {f["field"]: f for f in ent["fields"]}
    first = ent["fields"][0]["field"]
    ids = [f["field"] for f in ent["fields"] if f["patterns"] or f["length"]]
    bound, merged = {}, []                   # field -> its bindings; rows of {field: [candidates]}
    for axis, bindings, allowed, wrap in axes:
        by_el = {}
        for m in bindings:
            if by_el.setdefault(m["element"], m["field"]) != m["field"]:
                raise LookupError(f"profile_fields.json binds {m['element']} to two "
                                  f"fields on {axis}: {by_el[m['element']]}, {m['field']}")
            bound.setdefault(m["field"], []).append(m)
        found = {}
        for cid, vals in by_ctx.items():
            dims = ctx[cid].dims
            # a row's context carries the row's axis and nothing foreign: a
            # fact cut by some other dimension as well is not this row's
            if not {_local(d.axis) for d in dims} <= allowed:
                continue
            for d in dims:
                if _local(d.axis) == axis:
                    row = found.setdefault(_row_key(d, wrap), {})
                    for el, v in vals.items():
                        if el in by_el:
                            row.setdefault(by_el[el], v)
        for k in sorted(found, key=_order):
            row = found[k]
            if not row:
                continue
            home = next((r for r in merged if axis not in r["_axes"] and same_entity(
                {f: c[0] for f, c in r.items() if f != "_axes"}, row, ids, first)), None)
            if home is None:
                home = {"_axes": set()}
                merged.append(home)
            home["_axes"].add(axis)
            for field, v in row.items():
                home.setdefault(field, []).append(v)
    rows, extra = [], []
    for r in merged:
        std, ty = {}, {}
        for field, candidates in r.items():
            if field == "_axes":
                continue
            # axes can word one field differently: the first wording the
            # field's (strictest) check accepts
            v = next((c for c in (clean(specs[field], x) for x in candidates)
                      if c is not None), None)
            if v is not None:
                (ty if carry_class(db, bound[field]) == THIS_YEAR else std)[field] = v
        if first in std:                     # a row the screen could not save is not offered
            rows.append(std)
            extra.append(ty)
    return rows, extra
