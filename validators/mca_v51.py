"""
A local mirror of the MCA Validation Tool V5.1 business rules for the C&I
AOC-4 (data/mca_v51_rules.json), so a filing can be checked before the CS
takes it to the Windows-only tool.

It never replaces V5.1: it covers the rule families V5.1 reported on a real
filing (required elements, at-least-one detail, parent-requires-child, table
mandatory elements, asset movement per year, year pairing, text-block HTML).
Every finding is a WARNING with an MCA_V51_ code, grouped one per rule so the
Generate screen can list them; the filing is not blocked by them (several need
a CS answer), but sign-off shows them.

Pure functions over (facts, contexts, db, rp). No element names in code: the
rules file names them and every name is checked against taxonomy.db.
"""

import functools
import json
import os
from collections import defaultdict

from engine.namespaces import split_qname
from validators.model import Finding, Severity

RULES_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                          "data", "mca_v51_rules.json")
ALLOWED_HTML = {"span", "br", "p", "table", "thead", "tbody", "tfoot", "tr", "td",
                "th", "ul", "ol", "li", "sup", "sub"}


@functools.lru_cache(maxsize=None)
def _load(path: str = RULES_PATH) -> dict:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def rules(db, path: str = RULES_PATH) -> dict:
    """The rules, with every element and axis checked against taxonomy.db."""
    r = _load(path)
    names = set()
    req = r["required"]
    names |= set(req["both"]) | set(req["cy"]) | set(req["py"])
    for k, v in req.get("when_true", {}).items():
        names |= {k, *v}
    names |= set(r.get("memo", {}).get("elements", []))
    names |= set(r.get("current_year_only", {}).get("elements", []))
    for pairs in (r.get("cross_checks") or {}).values():
        if isinstance(pairs, list):
            names |= {n for p in pairs for n in (p["a"], p["b"])}
    names |= set(r["at_least_one"]["parents"])
    names |= {n for p in r["requires"]["pairs"] for n in p}
    for t in r["tables"]["typed"]:
        names |= {t["axis"], *t["elements"]}
    for t in r["tables"]["explicit"]:
        names |= {*t["axes"], *t["elements"]}
    for t in r["tables"].get("unique", []):
        names |= {t["axis"], t["element"]}
    names |= set(r["pair_years"]["elements"])
    bad = sorted(n for n in names if db.element(n) is None)
    if bad:
        raise LookupError(f"mca_v51_rules.json names absent from taxonomy.db: {bad}")
    return r


def _base(ctx, rp):
    """'cy' / 'py' / None for a context's period."""
    end = ctx.period[-1]
    if end == rp.cy_end:
        return "cy"
    if end == rp.py_end:
        return "py"
    return None


def _children(db, parent) -> set:
    return {r["child"] for r in db.con.execute(
        "SELECT DISTINCT child FROM calculation WHERE parent=?", (parent,))}


def _axes(ctx) -> frozenset:
    return frozenset(split_qname(d.axis)[1] for d in ctx.dims)


def _html_problems(value) -> list:
    from lxml import etree, html
    text = str(value or "")
    if "<" not in text:
        return []
    try:
        root = html.fragment_fromstring(text, create_parent=False)
    except (etree.ParserError, etree.XMLSyntaxError, ValueError):
        return ["more than one root element"]
    out = []
    if etree.QName(root).localname.lower() not in ("span", "p", "table"):
        out.append(f"root element <{etree.QName(root).localname}>")
    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        name = etree.QName(el).localname.lower()
        if name not in ALLOWED_HTML:
            out.append(f"<{name}>")
    return sorted(set(out))


def check(facts, contexts, db, rp, path: str = RULES_PATH) -> list:
    """[Finding] for every V5.1 rule the filing breaks."""
    r = rules(db, path)
    ctx = {c.id: c for c in contexts}
    out = []
    # what is filed, by (element, year) without dimensions and by context
    plain = defaultdict(set)                       # element -> {cy, py}
    in_ctx = defaultdict(set)                      # context id -> {elements}
    values = {}
    for f in facts:
        c = ctx.get(f.context_id)
        if c is None:
            continue
        in_ctx[c.id].add(f.element)
        if not c.dims:
            year = _base(c, rp)
            if year:
                plain[f.element].add(year)
                values[(f.element, year)] = f.value

    def add(code, msg, element=None):
        out.append(Finding(code, Severity.WARNING, msg, element=element))

    # 1. required elements
    req = r["required"]
    wanted = [(e, ("cy", "py")) for e in req["both"]] + [(e, ("cy",)) for e in req["cy"]] \
        + [(e, ("py",)) for e in req["py"]]
    for flag, needed in req.get("when_true", {}).items():
        if str(values.get((flag, "cy"), "")).lower() == "true":
            wanted += [(e, ("cy",)) for e in needed]
    for element, years in wanted:
        gone = [y for y in years if y not in plain[element]]
        if gone:
            add("MCA_V51_REQUIRED",
                f"{element} is required by MCA for "
                f"{' and '.join('this year' if y == 'cy' else 'last year' for y in gone)} "
                f"and is not filed.", element)

    # 2. at least one detail under a filed line
    for parent in r["at_least_one"]["parents"]:
        kids = _children(db, parent)
        for cid, els in in_ctx.items():
            if parent in els and not (kids & els):
                add("MCA_V51_DETAIL",
                    f"{parent} is filed in {cid} but none of its detail lines is "
                    f"(MCA needs at least one).", parent)

    # 3. A present -> B mandatory in the same context
    for a, b in r["requires"]["pairs"]:
        for cid, els in in_ctx.items():
            if a in els and b not in els:
                add("MCA_V51_REQUIRES",
                    f"{a} is filed in {cid}, so MCA requires {b} there too.", b)

    # 4. table mandatory elements
    for t in r["tables"]["typed"]:
        for cid, els in in_ctx.items():
            c = ctx[cid]
            if _axes(c) != {t["axis"]}:
                continue
            gone = [e for e in t["elements"] if e not in els]
            if gone:
                add("MCA_V51_TABLE",
                    f"{t['axis']} row {cid}: MCA requires {', '.join(gone)}.", gone[0])
    for t in r["tables"]["explicit"]:
        # V5.1 reads a row as its members at a date: the instant and the
        # duration context ending that day are one row
        want_axes = frozenset(t["axes"])
        rows, named = defaultdict(set), {}
        for cid, els in in_ctx.items():
            c = ctx[cid]
            if _axes(c) != want_axes:
                continue
            key = (c.signature()[1], c.period[-1])
            rows[key] |= els
            if c.period[0] == t["period"]:
                named[key] = cid
        for key, els in rows.items():
            if key not in named:
                continue                 # only rows the table's own period opens
            gone = [e for e in t["elements"] if e not in els]
            if gone:
                add("MCA_V51_TABLE",
                    f"{'/'.join(t['axes'])} row {named[key]}: MCA requires "
                    f"{', '.join(gone)}.", gone[0])

    # 4b. a value MCA requires to be unique on an axis, used twice
    for t in r["tables"].get("unique", []):
        seen = defaultdict(list)
        for f in facts:
            c = ctx.get(f.context_id)
            if c is None or f.element != t["element"] or t["axis"] not in _axes(c):
                continue
            value = str(f.value or "").strip().upper()
            if value:
                seen[value].append(c.id)
        for value, where in seen.items():
            if len(where) > 1:
                add("MCA_V51_DUPLICATE",
                    f"{t['element']} “{value}” is used by {len(where)} rows of "
                    f"{t['axis']} ({', '.join(where[:4])}) — {t['says']}", t["element"])

    # 5. an asset class balance at a year end needs that year's movement
    movement = {"TangibleAssets": "ChangesInTangibleAssets",
                "IntangibleAssets": "ChangesInIntangibleAssets"}
    by_sig = defaultdict(set)                     # (dims sig, year) -> elements
    for cid, els in in_ctx.items():
        c = ctx[cid]
        if not c.dims:
            continue
        year = _base(c, rp)
        if year:
            by_sig[(c.signature()[1], year, c.period[0])] |= els
    for (dims, year, kind), els in by_sig.items():
        if kind != "instant":
            continue
        for bal, change in movement.items():
            if bal in els and change not in by_sig.get((dims, year, "duration"), set()):
                add("MCA_V51_MOVEMENT",
                    f"{bal} is filed for a class at the end of "
                    f"{'this' if year == 'cy' else 'last'} year without that year's "
                    f"{change}.", change)

    # 6. year pairing
    for element in r["pair_years"]["elements"]:
        years = plain.get(element, set())
        if len(years) == 1:
            have = next(iter(years))
            add("MCA_V51_PAIR",
                f"{element} is filed for {'this' if have == 'cy' else 'last'} year "
                f"only; MCA wants both years.", element)

    # 7. text-block HTML
    for f in facts:
        e = db.element(f.element)
        if e is None or not e.get("is_text_block"):
            continue
        bad = _html_problems(f.value)
        if bad:
            add("MCA_V51_HTML",
                f"{f.element}: HTML MCA's checker rejects ({', '.join(bad[:5])}).",
                f.element)
    return out


RULE_TITLES = {
    "MCA_V51_REQUIRED": "elements MCA requires that are not filed",
    "MCA_V51_DETAIL": "filed lines with none of their detail",
    "MCA_V51_REQUIRES": "elements MCA requires beside one that is filed",
    "MCA_V51_TABLE": "table rows missing an element MCA requires",
    "MCA_V51_MOVEMENT": "asset balances without that year's movement",
    "MCA_V51_PAIR": "figures filed for one year only",
    "MCA_V51_HTML": "text blocks whose HTML MCA's checker rejects",
    "MCA_V51_DUPLICATE": "rows that repeat a value MCA requires to be unique",
}


def by_rule(findings) -> dict:
    """{code: [Finding]} of the MCA_V51_ findings, in the order they were
    raised — one group per rule for the Generate screen."""
    out = {}
    for f in findings:
        if f.code.startswith("MCA_V51_"):
            out.setdefault(f.code, []).append(f)
    return out


def summary(findings) -> dict:
    """{code: count} of the MCA_V51_ findings, for the Generate screen."""
    counts = defaultdict(int)
    for f in findings:
        if f.code.startswith("MCA_V51_"):
            counts[f.code] += 1
    return dict(counts)
