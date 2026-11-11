"""
Compare our generated instance with a reference instance for the SAME company
and year (the XML a filing vendor produced, or the one MCA accepted), fact by
fact, in words a Company Secretary can act on.

A fact is identified by element + period + the set of its dimensions — never
by context id or unit id, which differ between tools. Every element, axis and
role this module reads comes from taxonomy.db and data/validator_rules.json;
none is named here (CLAUDE.md rule 2). Pure functions, no Flask.

    result = compare_instances("generated.xml", "reference.xml", db)
    result["ok"], result["headline"]["sentence"], result["sections"]
"""

import html
import io
import re
from collections import Counter
from datetime import date
from decimal import Decimal, InvalidOperation

from engine.contexts import ExplicitDim
from engine.load import parse_instance
from engine.namespaces import split_qname
from engine.rounding import LEVELS
from validators import DEFAULT_RULES
from validators.util import load_rules

# What can be said about one fact, in the order a reader should see them.
BUCKETS = {            # bucket: (what it means, badge colour, words after a count)
    "differs":        ("Different value", "red", "different value"),
    "opposite_sign":  ("Opposite sign", "red", "opposite sign"),
    "moved":          ("Filed under another element", "red", "under another element"),
    "rounding":       ("Same figure, rounding differs", "amber", "rounding differs"),
    "unit":           ("Same figure, unit differs", "amber", "unit differs"),
    "missing_number": ("Figure missing from ours", "amber", "figures missing"),
    "missing_text":   ("Text missing from ours", "amber", "text missing"),
    "extra_number":   ("Only in ours", "info", "only in ours"),
    "extra_text":     ("Only in ours (text)", "info", "text only in ours"),
    "same":           ("Same", "green", "same"),
    "missing_zero":   ("Zero only in the reference", "neutral", "zeros only in the reference"),
    "extra_zero":     ("Zero only in ours", "neutral", "zeros only in ours"),
}
_ORDER = {b: i for i, b in enumerate(BUCKETS)}
# The screen's filter: which buckets each choice keeps.
FILTERS = {
    "all": set(BUCKETS),
    "differences": {"differs", "opposite_sign", "moved", "rounding", "unit",
                    "extra_number", "extra_text"},
    "numbers": {"missing_number"},
}
# Buckets that are counted, not read: shown folded away inside a section.
QUIET = ("same", "missing_zero", "extra_zero")

TEXT_PREVIEW = 120
# "Filed under another element" pairs a missing figure with an unmatched one of
# ours by value alone, so round or small figures (face value 10, 1,000, 2
# directors) would pair by coincidence. A figure needs this many significant
# digits before a pairing is attempted.
MOVED_MIN_DIGITS = 3

_TAG = re.compile(r"<[^>]+>")
_CODE = re.compile(r"^\[[^\]]*\]\s*")
_SUFFIX = re.compile(r"\s*\[[^\]]+\]$")


# ------------------------------------------------------------------ reading
def _text(value) -> str:
    """A text fact as a reader sees it: markup stripped, whitespace collapsed."""
    return " ".join(html.unescape(_TAG.sub(" ", value or "")).split())


def _unit(u):
    """(what the unit is, whether it is money), independent of prefixes/ids."""
    local = lambda m: (m or "").split(":")[-1].lower()
    if u.is_compound():
        return f"{local(u.numerator)}/{local(u.denominator)}", False
    return local(u.measure), (u.measure or "").lower().startswith("iso4217:")


def _load(src) -> dict:
    """One instance -> {cin, facts: identity -> fact, period, level-ready}."""
    cin, contexts, units, facts, _ = parse_instance(
        io.BytesIO(src) if isinstance(src, (bytes, bytearray)) else src)
    ctx = {c.id: c for c in contexts}
    unit = {u.id: _unit(u) for u in units}
    out, duplicates = {}, 0
    for f in facts:
        c = ctx.get(f.context_id)
        if c is None:                      # a fact pointing at no context
            continue
        per, dims = c.signature()
        key = (f.element, per, dims)
        if key in out:                     # the same fact stated twice
            duplicates += 1
            continue
        num = None
        if f.unit_id is not None and not f.is_nil:
            try:
                num = Decimal((f.value or "").strip())
            except InvalidOperation:
                num = None
        out[key] = {"element": f.element, "ctx": c, "num": num,
                    "text": None if num is not None else _text(f.value),
                    "unit": unit.get(f.unit_id, (None, False))}
    durations = [c.period for c in contexts if c.period[0] == "duration"]
    period = max(durations, key=lambda p: (p[2], p[1]), default=None)
    return {"cin": (cin or "").strip().upper(), "facts": out,
            "duplicates": duplicates, "period": period}


# ---------------------------------------------------------------- taxonomy
def _taxonomy(db, rules) -> dict:
    """Everything the grouping needs, read once: standard labels, the roles
    each element is presented in, each role's title, the statement roles."""
    from app.services import SECTION_TITLE
    labels = {r[0]: r[1] for r in db.con.execute(
        "SELECT element_name, label FROM labels WHERE role='label' AND lang='en'")}
    title = {r[0]: r[1] or r[0] for r in db.con.execute(
        "SELECT uri, definition FROM elrs")}
    roles = {}
    for child, elr in db.con.execute("SELECT DISTINCT child, elr FROM presentation"):
        roles.setdefault(child, []).append(elr)
    for v in roles.values():
        v.sort(key=lambda u: title.get(u, u))          # "[100100] ..." order
    statement = {}                                      # role -> (order, title)
    for i, (key, uris) in enumerate(rules.get("statement_elrs", {}).items()):
        for u in uris:
            statement[u] = (i, SECTION_TITLE.get(key, key))
    return {"labels": labels, "title": title, "roles": roles,
            "statement": statement}


def _section(element, ctx, tx):
    """Where a CS would look for this fact: (sort key, title, kind)."""
    own = tx["roles"].get(element, [])
    axis_roles = [u for d in ctx.dims
                  for u in tx["roles"].get(split_qname(d.axis)[1], [])]
    if axis_roles:                         # a note table: the axis decides
        pick = [u for u in own if u in axis_roles] or axis_roles
    else:                                  # a plain line: its statement first
        pick = [u for u in own if u in tx["statement"]] or own
    if not pick:
        return (2, ""), "Other facts", "other"
    uri = pick[0]
    if uri in tx["statement"]:
        order, name = tx["statement"][uri]
        return (0, order), name, "statement"
    name = tx["title"].get(uri, uri)
    return (1, name), _CODE.sub("", name), "note"


def _label(name, tx):
    return tx["labels"].get(name, name)


def _detail(ctx, tx) -> str:
    """The fact's dimensions in words (member labels, typed values)."""
    parts = []
    for d in ctx.dims:
        axis = _SUFFIX.sub("", _label(split_qname(d.axis)[1], tx))
        if isinstance(d, ExplicitDim):
            parts.append(_SUFFIX.sub("", _label(split_qname(d.member)[1], tx)))
        else:
            parts.append(f"{axis} {d.value}")
    return " · ".join(sorted(parts))


def _day(d) -> str:
    """A date (or the ISO text a context signature carries) as 31 Mar 2025."""
    try:
        d = d if isinstance(d, date) else date.fromisoformat(str(d))
    except ValueError:
        return str(d)
    return d.strftime("%d %b %Y").lstrip("0")


def _period(per) -> str:
    if per[0] == "instant":
        return f"at {_day(per[1])}"
    return f"{_day(per[1])} to {_day(per[2])}"


# ---------------------------------------------------------------- comparing
def _show(f):
    if f is None:
        return None
    if f["num"] is not None:
        return format(f["num"], "f")
    t = f["text"]
    return t if len(t) <= TEXT_PREVIEW else t[:TEXT_PREVIEW].rstrip() + "…"


def _unit_of_rounding(ours, ref, level_unit) -> Decimal:
    """The coarsest unit either figure is kept to: the precision each is
    written at (116251984.15 is kept to the paisa, 116251984 to the rupee)
    and, for money, the coarser rounding level the two filings declare."""
    written = [Decimal(1).scaleb(f["num"].as_tuple().exponent) for f in (ours, ref)]
    money = ours["unit"][1] and ref["unit"][1]
    return max(*written, level_unit if money else Decimal(0))


def _figures(a, b, unit) -> str:
    """How two figures relate. Less than one rounding `unit` apart is the same
    figure at a different rounding: 41,014,809.59 in rupees and 41,015,000 in
    thousands. A whole unit apart (670,245,000 against 670,244,000 when both
    are in thousands) is a different filed figure."""
    if a == b:
        return "same"
    if abs(a - b) < unit:
        return "rounding"
    if a and b and (a == -b or abs(a + b) < unit):
        return "opposite_sign"
    return "differs"


def _loose(text) -> str:
    return re.sub(r"[\W_]+", "", text).casefold()


def _judge(ours, ref, level_unit) -> tuple:
    """(bucket, note) for a fact both files carry."""
    if ours["num"] is None or ref["num"] is None:
        if ours["num"] is not None or ref["num"] is not None:
            return "differs", "One file has a number here, the other has text"
        if ours["text"] == ref["text"]:
            return "same", ""
        return "differs", ("Same words — only capitals, spacing or punctuation differ"
                           if _loose(ours["text"]) == _loose(ref["text"]) else "")
    unit = _unit_of_rounding(ours, ref, level_unit)
    b = _figures(ours["num"], ref["num"], unit)
    if b == "differs":
        gap = ours["num"] - ref["num"]
        near = " — one rounding unit apart" if abs(gap) <= unit else ""
        return b, (f"Ours is {'higher' if gap > 0 else 'lower'} by "
                   f"{abs(gap):,f}{near}")
    if b == "same" and ours["unit"][0] != ref["unit"][0]:
        return "unit", (f"Same figure, unit differs: ours {ours['unit'][0]}, "
                        f"reference {ref['unit'][0]}")
    return b, {"same": "", "rounding": "Same figure, rounding differs",
               "opposite_sign": "Same amount, opposite sign"}[b]


def _align_typed(ours, reference) -> dict:
    """Typed members (director 1, 2, ...; related party 1, 2, ...) are numbered
    by each tool as it pleases, so "director 1" in one file may be "director
    3" in the other. Renumber OURS to the reference's numbering wherever a
    member of ours agrees with a member of theirs on more facts than with any
    other; members that agree with none keep their number."""
    def members(facts):
        out = {}                           # (axis, domain) -> value -> {rest: figure}
        for (el, per, dims), f in facts.items():
            for d in dims:
                if d[0] == "typed":
                    out.setdefault(d[1:3], {}).setdefault(d[3], {})[
                        (el, per, dims - {d})] = (f["num"], f["text"])
        return out
    mine, theirs = members(ours), members(reference)
    rename = {}                            # (axis, domain, our value) -> their value
    for axis in mine.keys() & theirs.keys():
        scores = sorted(
            ((sum(1 for k, v in fa.items() if fb.get(k) == v), u == v, u, v)
             for u, fa in mine[axis].items() for v, fb in theirs[axis].items()),
            key=lambda t: (-t[0], not t[1], t[2], t[3]))
        took_u, took_v = set(), set()
        for score, _, u, v in scores:
            if score and u not in took_u and v not in took_v:
                took_u.add(u), took_v.add(v)
                rename[(*axis, u)] = v
        for u in mine[axis].keys() - took_u:       # no counterpart: stay apart
            if u in took_v:
                rename[(*axis, u)] = f"{u} (ours)"
    if not any(k[2] != v for k, v in rename.items()):
        return ours
    out = {}
    for (el, per, dims), f in ours.items():
        dims = frozenset((*d[:3], rename.get(d[1:], d[3])) if d[0] == "typed" else d
                         for d in dims)
        out[(el, per, dims)] = f
    return out


def _absent(f, side) -> str:
    if f["num"] is None:
        return f"{side}_text"
    return f"{side}_zero" if f["num"] == 0 else f"{side}_number"


def _level(side, element):
    """The rounding level an instance declares for itself, if it is one the
    engine knows."""
    for (el, _, _), f in side["facts"].items():
        if el == element and f["text"] in LEVELS:
            return f["text"]
    return None


def compare_instances(ours, reference, db, rules_path: str = DEFAULT_RULES,
                      nature: str = None) -> dict:
    """Compare two instances (paths or bytes). Always returns a dict: on
    refusal {"ok": False, "error": plain English}; otherwise the headline and
    the facts grouped by the section a CS knows. nature: this filing's
    (standalone / consolidated) — a reference of the other is refused."""
    def refuse(msg):
        return {"ok": False, "error": msg}
    try:
        a = _load(ours)
    except Exception as e:                 # noqa: BLE001 - any unreadable file
        return refuse(f"Our generated XML could not be read ({type(e).__name__}). "
                      "Generate it again.")
    try:
        b = _load(reference)
    except Exception as e:                 # noqa: BLE001 - untrusted upload
        return refuse("The reference file could not be read as an XBRL filing "
                      f"for this taxonomy ({type(e).__name__}). Upload the "
                      "instance XML itself, not a zip, PDF or form.")
    if a["cin"] != b["cin"]:
        return refuse(f"The reference is for a different company (CIN {b['cin']}); "
                      f"this filing is for {a['cin']}. Nothing was compared.")
    if nature:
        from app.services import nature_in, UNKNOWN_NATURE
        theirs = nature_in((f["element"], f["text"]) for f in b["facts"].values())
        if theirs not in (nature, UNKNOWN_NATURE):
            return refuse(f"The reference is the company's {theirs or 'unrecognised'} "
                          f"filing; this is the {nature} filing. Nothing was compared.")
    if a["period"] != b["period"]:
        say = lambda p: _period(p) if p else "no reporting period"
        return refuse("The reference is for a different reporting period "
                      f"({say(b['period'])}); this filing covers "
                      f"{say(a['period'])}. Nothing was compared.")

    rules = load_rules(rules_path, db)
    tx = _taxonomy(db, rules)
    levels = {"ours": _level(a, rules.get("rounding_element")),
              "reference": _level(b, rules.get("rounding_element"))}
    level_unit = max((LEVELS[v]["quantum"] for v in levels.values() if v),
                     default=Decimal(0))
    a["facts"] = _align_typed(a["facts"], b["facts"])

    rows = []                              # (key, bucket, note, ours, ref)
    for key, ref in b["facts"].items():
        mine = a["facts"].get(key)
        if mine is None:
            rows.append([key, _absent(ref, "missing"), "", None, ref])
        else:
            rows.append([key, *_judge(mine, ref, level_unit), mine, ref])
    extras = [[key, _absent(f, "extra"), "", f, None]
              for key, f in a["facts"].items() if key not in b["facts"]]

    # second pass: a figure the reference files that we file elsewhere
    pool = [x for x in extras if x[1] == "extra_number"]
    for row in rows:
        ref = row[4]
        if row[1] != "missing_number" or len(
                ref["num"].normalize().as_tuple().digits) < MOVED_MIN_DIGITS:
            continue
        key = row[0]
        hits = [x for x in pool if x[0][1] == key[1] and x[0][0] != key[0]
                and x[3]["unit"][0] == ref["unit"][0]
                and _figures(x[3]["num"], ref["num"],
                             _unit_of_rounding(x[3], ref, level_unit))
                in ("same", "rounding")]
        if not hits:
            continue
        hit = next((x for x in hits if x[0][2] == key[2]), hits[0])  # same dims first
        pool.remove(hit)
        extras.remove(hit)
        row[1], row[3] = "moved", hit[3]
        row[2] = (f"We file this figure under {_label(hit[0][0], tx)} "
                  f"({hit[0][0]})")
        row.append(hit[0][0])

    sections = {}
    for key, bucket, note, mine, ref, *other in rows + extras:
        f = ref or mine
        sort, title, kind = _section(key[0], f["ctx"], tx)
        s = sections.setdefault(title, {"title": title, "kind": kind, "_sort": sort,
                                        "counts": Counter(), "rows": []})
        s["counts"][bucket] += 1
        s["rows"].append({
            "bucket": bucket, "element": key[0], "label": _label(key[0], tx),
            "detail": _detail(f["ctx"], tx), "period": _period(key[1]),
            "kind": "number" if f["num"] is not None else "text",
            "ours": _show(mine), "reference": _show(ref),
            "note": note or BUCKETS[bucket][0],
            "ours_element": other[0] if other else None,
            "ours_label": _label(other[0], tx) if other else None})
    ordered = sorted(sections.values(), key=lambda s: s.pop("_sort"))
    for s in ordered:
        s["counts"] = dict(s["counts"])
        s["rows"].sort(key=lambda r: (_ORDER[r["bucket"]], r["label"],
                                      r["detail"], r["period"]))

    n = Counter(r[1] for r in rows + extras)
    in_statements = sum(s["counts"].get("missing_number", 0)
                        for s in ordered if s["kind"] == "statement")
    headline = {
        "reference_facts": len(b["facts"]), "our_facts": len(a["facts"]),
        "same": n["same"], "rounding": n["rounding"], "unit_differs": n["unit"],
        "differs": n["differs"],
        "opposite_sign": n["opposite_sign"], "moved": n["moved"],
        "missing_numbers": n["missing_number"],
        "missing_numbers_statements": in_statements,
        "missing_numbers_notes": n["missing_number"] - in_statements,
        "missing_zeros": n["missing_zero"], "missing_text": n["missing_text"],
        "extra_numbers": n["extra_number"], "extra_text": n["extra_text"],
        "extra_zeros": n["extra_zero"],
    }
    headline["sentence"] = _sentence(headline, levels)
    return {"ok": True, "error": None, "cin": a["cin"],
            "period": _period(a["period"]) if a["period"] else None,
            "rounding": levels,
            "duplicates_ignored": {"ours": a["duplicates"],
                                   "reference": b["duplicates"]},
            "headline": headline, "buckets": {k: v[0] for k, v in BUCKETS.items()},
            "sections": ordered}


def _plural(n, one, many=None) -> str:
    return f"{n:,} {one if n == 1 else (many or one + 's')}"


def _sentence(h, levels) -> str:
    """One honest sentence (or three) made only from the counts."""
    both = (h["same"] + h["rounding"] + h["unit_differs"] + h["differs"]
            + h["opposite_sign"])
    wrong = h["differs"] + h["opposite_sign"]
    if not both:
        first = "None of the reference's facts appear in our file"
    elif not wrong:
        first = (f"Every one of the {_plural(both, 'fact')} that both files "
                 "carry agrees")
    else:
        how = [f"{n:,} with {what}" for n, what in
               ((h["differs"], "a different value"),
                (h["opposite_sign"], "the opposite sign")) if n]
        first = (f"{wrong:,} of the {_plural(both, 'fact')} that both files "
                 f"carry disagree ({_join(how)})")
    be = lambda n: "is" if n == 1 else "are"
    if h["rounding"]:
        how = (f"both declare {levels['ours']}, but keep figures to different "
               "precision" if levels["ours"] and levels["ours"] == levels["reference"]
               else f"ours {levels['ours'] or 'not declared'}, reference "
                    f"{levels['reference'] or 'not declared'}")
        first += (f"; {h['rounding']:,} {be(h['rounding'])} the same figure at a "
                  f"different rounding ({how})")
    if h["unit_differs"]:
        first += (f"; {h['unit_differs']:,} {be(h['unit_differs'])} the same "
                  "figure in a different unit")
    out = [first + "."]
    if h["moved"]:
        out.append(f"{_plural(h['moved'], 'figure')} the reference files "
                   f"{'sits' if h['moved'] == 1 else 'sit'} under a different "
                   "element in ours.")
    missing = [(h["missing_numbers_statements"], "statement figure"),
               (h["missing_numbers_notes"], "note or disclosure figure"),
               (h["missing_zeros"], "zero"), (h["missing_text"], "text item")]
    said = [_plural(c, w, "zeros" if w == "zero" else None) for c, w in missing if c]
    if said:
        out.append("The reference carries " + _join(said) + " we do not file.")
    else:
        out.append("We file everything the reference files.")
    extra = h["extra_numbers"] + h["extra_text"]
    if extra:
        out.append(f"We file {_plural(extra, 'fact')} the reference does not.")
    return " ".join(out)


def _join(parts) -> str:
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]


# ------------------------------------------------------------------ reading it
def view_sections(result, show="all") -> list:
    """The sections as the screen lists them under one filter choice: the rows
    to read, and the rows that are only counted (agreeing facts, zeros) folded
    by bucket. Sections left empty by the filter are dropped."""
    keep = FILTERS.get(show, FILTERS["all"])
    out = []
    for s in result["sections"]:
        rows = [r for r in s["rows"] if r["bucket"] in keep]
        if not rows:
            continue
        out.append({"title": s["title"], "kind": s["kind"],
                    "counts": {b: c for b, c in s["counts"].items() if b in keep},
                    "rows": [r for r in rows if r["bucket"] not in QUIET],
                    "quiet": [(b, BUCKETS[b][2], [r for r in rows if r["bucket"] == b])
                              for b in QUIET if any(r["bucket"] == b for r in rows)]})
    return out
