"""
Complete what MCA V5.1 requires that the statements do not carry.

Runs on the final fact list (after statements, notes, schedules, last year's
skeleton and engine.mca_complete). Each fact it adds comes from a named
source, and every addition is reported by source so the CS can read back
exactly what was completed:

  report        the board's report, section by section (extraction.
                report_sections): financial summary, state of affairs,
                dividend, reserves, CSR, related parties, deposits, internal
                controls, risk management, number of board meetings, …
  not_in_report a Section 134 disclosure the board's report does not make is
                filed as "Not applicable" (the report must make it when it
                applies), listed for the CS
  last_year     last year's accepted filing: its current-year booleans ARE
                this filing's prior-year booleans; a director's date of birth,
                PAN and qualification by DIN (standing facts); an inventory
                class's mode of valuation
  period        the reporting period's own dates for the prior year
  signing       the board meeting that approved the accounts, from the date the
                directors signed them
  nil           a required amount the workbook has no line for, filed as 0 —
                only when the filed figures PROVE it nil, and never for a memo
                line whose figure also sits inside another filed line
  pairing       a figure filed for one year only whose other year is nil

Nothing here invents a non-zero amount, and no rule here names an element:
the lists come from data/mca_v51_rules.json and data/report_sections.json.
"""

from collections import defaultdict
from decimal import Decimal, InvalidOperation

from engine.contexts import Context
from engine.facts import Fact, derive_unit
from engine.namespaces import split_qname

NIL_TEXT_MARK = "not_in_report"


def _dec(v):
    try:
        d = Decimal(str(v))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return d if d.is_finite() else None


def person(name) -> str:
    """A person's name for matching: no honorific, no punctuation, upper case
    ('Mr.Yang Zhijun' == 'YANG ZHIJUN')."""
    import re
    t = re.sub(r"[^A-Za-z ]", " ", str(name or "")).upper()
    t = re.sub(r"^\s*(MR|MRS|MS|MISS|DR|SHRI|SMT|KUMARI)\b", " ", t)
    return " ".join(t.split())


def _year(ctx, rp):
    end = ctx.period[-1]
    return "cy" if end == rp.cy_end else ("py" if end == rp.py_end else None)


def _plain_ctx(contexts, rp, period_type, year, cin):
    """The filing's own non-dimensional context for a year and period type,
    created when the filing has none yet."""
    want = {("instant", "cy"): ("instant", rp.cy_end),
            ("instant", "py"): ("instant", rp.py_end),
            ("duration", "cy"): ("duration", rp.cy_start, rp.cy_end),
            ("duration", "py"): ("duration", rp.py_start, rp.py_end)}[(period_type, year)]
    for c in contexts:
        if not c.dims and c.period == want:
            return c.id
    cid = {"instant": "I_", "duration": "D_"}[period_type] + year.upper()
    contexts.append(Context(id=cid, entity_cin=cin, period=want))
    return cid


def _calc_roles(db) -> dict:
    """{child: [(role, parent, [siblings in that role], {name: weight})]}."""
    groups = defaultdict(dict)
    for r in db.con.execute("SELECT elr, parent, child, weight FROM calculation"):
        groups[(r["elr"], r["parent"])][r["child"]] = Decimal(str(r["weight"]))
    out = defaultdict(list)
    for (elr, parent), kids in groups.items():
        for k in kids:
            out[k].append((elr, parent, [c for c in kids if c != k], kids))
    return out


def last_year_view(last_contexts, last_facts, rp):
    """What last year's accepted filing says, keyed for reuse here:
    plain[(element, 'cy'|'py' of LAST year)] = value, and typed rows
    {axis: [{element: value}]} of its current year."""
    ctx = {c.id: c for c in last_contexts}
    plain, rows = {}, defaultdict(lambda: defaultdict(dict))
    for f in last_facts:
        c = ctx.get(f.context_id)
        if c is None:
            continue
        end = c.period[-1]
        when = "cy" if end == rp.py_end else ("py" if end == rp.ppy_end else None)
        if when is None:
            continue
        if not c.dims:
            plain[(f.element, when)] = f.value
            continue
        if when == "cy":
            key = tuple(sorted((split_qname(d.axis)[1],
                                getattr(d, "value", None) or split_qname(d.member)[1])
                               for d in c.dims))
            rows[key][f.element] = f.value
    return plain, rows


def complete_required(facts, contexts, db, rp, *, cin, rules, profile=None,
                      report=None, last_year=None, shareholders=None,
                      statement_elements=(), carried=frozenset(),
                      open_parents=frozenset(), derived=frozenset(),
                      never_nil=frozenset(), answers=None) -> tuple:
    """(facts, contexts, notes) — notes = {source: [element, …]} of what was
    added, plus 'conflicts' (profile vs last year), 'unanswered' (required
    and not fillable) and 'pending' (a structured list of exactly what the CS
    is asked for, for the Disclosures screen). `rules` =
    validators.mca_v51.rules(db); `answers` = {"<element>|<year>": value} the
    CS entered for a pending item, which always win."""
    profile = profile or {}
    report = report or {}
    by_ctx = {c.id: c for c in contexts}
    have = defaultdict(set)                 # (element) -> {years} without dims
    key = {}
    for f in facts:
        c = by_ctx.get(f.context_id)
        if c is None:
            continue
        key[(f.element, f.context_id)] = f
        if not c.dims:
            y = _year(c, rp)
            if y:
                have[f.element].add(y)
    notes = defaultdict(list)
    plain_last, rows_last = last_year if last_year else ({}, {})

    def put(element, year, value, source, period_type=None):
        e = db.element(element)
        if e is None:
            return False
        if year in have[element]:
            return False
        cid = _plain_ctx(contexts, rp, period_type or e["period_type"], year, cin)
        by_ctx.setdefault(cid, next(c for c in contexts if c.id == cid))
        unit, decimals = derive_unit(e["data_type"])
        facts.append(Fact(element=element, context_id=cid, value=str(value),
                          unit_id=unit, decimals=decimals))
        key[(element, cid)] = facts[-1]
        have[element].add(year)
        notes[source].append(element if year == "cy" else f"{element} (last year)")
        return True

    req = rules["required"]
    wanted = [(e, ("cy", "py")) for e in req["both"]] + [(e, ("cy",)) for e in req["cy"]] \
        + [(e, ("py",)) for e in req["py"]]

    # what the CS is asked for: element -> {years: set, why: ...}. Every path
    # that leaves a required element unfilled records itself here, so the
    # Disclosures screen can list exactly what is needed and why.
    pending = {}

    def flag(element, year=None, why="unanswered"):
        entry = pending.setdefault(element, {"element": element, "years": set(),
                                             "why": why})
        if year:
            entry["years"].add(year)
        return entry

    # what is filed, by element and year, without dimensions
    roles = _calc_roles(db)

    def _plain_id(element, year):
        return next((cid for (el, cid) in key if el == element
                     and not by_ctx[cid].dims and _year(by_ctx[cid], rp) == year), None)

    def plain_value(element, year):
        f = next((f for (el, cid), f in key.items() if el == element
                  and not by_ctx[cid].dims and _year(by_ctx[cid], rp) == year), None)
        return None if f is None else _dec(f.value)

    # 0. the CS's own answers, from the Disclosures screen: they always win
    for name, value in (answers or {}).items():
        element, _, year = str(name).rpartition("|")
        e = db.element(element)
        if year not in ("cy", "py") or e is None:
            continue
        if e["data_type"] == "booleanItemType":
            value = str(value).strip().lower()
        if year in have[element]:
            filed = plain_value(element, year)
            if str(filed) != str(value):
                notes["conflicts"].append(
                    f"{element} ({'this year' if year == 'cy' else 'last year'}): your "
                    f"answer '{value}' differs from the figure filed from the "
                    f"workbook ('{filed}') — the workbook's figure stands")
            continue
        put(element, year, value, "answer")

    # 1. the board's report, section by section
    for element, found in report.items():
        if db.element(element) is None:
            continue
        put(element, "cy", found["value"], "report")

    # 1b. the accounting-policy note the CS accepted, cut by Accounting
    #     Standard: each standard's policy is the text block MCA asks for it
    from extraction.report_sections import accounting_policies, config as _rcfg
    src = (_rcfg().get("accounting_policies") or {}).get("source")
    policy = (profile.get("note_textblocks") or {}).get(src) if src else None
    if not policy and src:
        policy = next((f.value for (el, cid), f in key.items() if el == src), None)
    for element, value in accounting_policies(policy).items():
        if db.element(element) is not None:
            put(element, "cy", value, "policies")

    # 2. dates of the prior year, from the period itself
    for element, value in (("DateOfStartOfReportingPeriod", rp.py_start.isoformat()),
                           ("DateOfEndOfReportingPeriod", rp.py_end.isoformat())):
        if db.element(element) is not None and "cy" in have[element]:
            put(element, "py", value, "period")

    # 3. the board meeting that approved the accounts: the day the directors
    #    signed them (one date for every director who signed)
    signed = {d.get("date_signing_fs") for d in profile.get("directors", [])
              if d.get("date_signing_fs")}
    if len(signed) == 1 and db.element("DateOfBoardMeetingWhenFinalAccountsWereApproved"):
        put("DateOfBoardMeetingWhenFinalAccountsWereApproved", "cy", next(iter(signed)),
            "signing")

    # 4. last year's current-year answers are this filing's prior-year answers
    for element, years in wanted:
        if "py" not in years:
            continue
        e = db.element(element)
        if e is None or e["data_type"] != "booleanItemType":
            continue
        v = plain_last.get((element, "cy"))
        if v is not None:
            put(element, "py", str(v).strip().lower(), "last_year")

    # 5. a required amount the workbook has no line for: nil — unless a filed
    #    total it adds into, in some calculation role, would then be left
    #    with this nil as its only part (that total would not add up)
    def breaks(element, year):
        """True unless a nil for `element` is PROVABLE: every filed total it
        adds into (in any calculation role) is already explained by the parts
        filed beside it, to the filing's rounding. A total that nothing
        explains — a note not tied, a line left out, no detail at all — does
        not prove its missing parts are nil."""
        from engine.rounding import current_quantum
        half = current_quantum() / 2
        mine = roles.get(element, ())
        if mine and not any(plain_value(parent, year) is not None
                            for _elr, parent, _s, _w in mine):
            return True                  # a part of totals none of which is filed
        for _elr, parent, siblings, weights in mine:
            pv = plain_value(parent, year)
            if pv is None:
                continue
            # a residual bucket the tool filed is no evidence about the others
            present = [c for c in siblings if year in have[c]
                       and (c, _plain_id(c, year)) not in derived]
            if pv and not present:
                return True              # a filed total nothing at all explains
            parts = sum((weights[c] * (plain_value(c, year) or 0) for c in present),
                        Decimal(0))
            if abs(pv - parts) > half * (len(present) + 1):
                return True
        return False

    def lone_part(element, year):
        """True when a nil would be the ONLY filed part of a non-zero filed
        total in some role — the one way adding a nil changes a check."""
        for _elr, parent, siblings, _w in roles.get(element, ()):
            pv = plain_value(parent, year)
            if pv and not any(year in have[c] for c in siblings):
                return True
        return False

    def remainder(element, year):
        """The value that makes every role this element would break add up,
        when they agree on one: parent less its filed parts, over the
        element's weight. None when no role or the roles disagree."""
        found = set()
        for _elr, parent, siblings, weights in roles.get(element, ()):
            pv = plain_value(parent, year)
            if pv is None:
                continue
            parts = sum((weights[c] * (plain_value(c, year) or 0)
                         for c in siblings if year in have[c]), Decimal(0))
            found.add((pv - parts) / weights[element])
        return found.pop() if len(found) == 1 else None

    numeric = ("monetaryItemType", "sharesItemType", "pureItemType",
               "decimalItemType", "perShareItemType")
    # a part of a line whose workbook note still waits for the CS is the note's
    # to file: never nil it in the meantime (the note may hold its figure)
    from app.note_lines import parts as note_parts
    memo = set(rules.get("memo", {}).get("elements", ()))
    this_year_only = set((rules.get("current_year_only") or {}).get("elements", ()))
    waiting = set()
    for parent in open_parents:
        waiting |= set(note_parts(db, parent))
    for element, years in wanted:
        e = db.element(element)
        if e is None or e["data_type"] not in numeric:
            continue
        for year in years:
            if year in have[element]:
                continue
            if element in waiting:
                notes["note_open"].append(element)
                flag(element, year, "note_open")
                continue
            if element in memo:
                # its figure also sits inside another filed line, so the
                # statements adding up proves nothing about it
                notes["unanswered"].append(element)
                flag(element, year, "memo")
                continue
            if element in never_nil:
                # the statements cannot vouch for a nil here (a line is
                # unconfirmed, misfit or left out): never say 0 for the CS
                notes["unanswered"].append(element)
                flag(element, year, "statements_incomplete")
                continue
            if breaks(element, year):
                notes["unanswered"].append(element)
                flag(element, year, "unproved")
                continue
            put(element, year, 0, "nil")

    # 6. a Section 134 disclosure the board's report does not make
    from extraction.report_sections import config as report_config
    rcfg = report_config()["directors_report"]
    for element in rcfg.get("not_present_elements", []):
        if db.element(element) is not None:
            put(element, "cy", rcfg.get("not_present", "Not applicable"), NIL_TEXT_MARK)

    # 7. typed tables: a director's standing facts by DIN, from last year
    kmp_axis = "KeyManagerialPersonnelsAndDirectorsAxis"
    last_kmp = [r for k, r in rows_last.items() if any(ax == kmp_axis for ax, _ in k)]
    by_din = {str(r.get("DirectorIdentificationNumberOfKeyManagerialPersonnelOrDirector", "")).strip(): r
              for r in last_kmp if r.get("DirectorIdentificationNumberOfKeyManagerialPersonnelOrDirector")}
    by_name = {str(r.get("NameOfKeyManagerialPersonnelOrDirector", "")).strip().upper(): r
               for r in last_kmp if r.get("NameOfKeyManagerialPersonnelOrDirector")}
    standing = ("DateOfBirthOfKeyManagerialPersonnelOrDirector",
                "QualificationOfKeyManagerialPersonnelOrDirector",
                "PermanentAccountNumberOfKeyManagerialPersonnelOrDirector")
    nil_cells = ("SharesHeldByKeyManagerialPersonnelOrDirector",
                 "GrossSalaryToKeyManagerialPersonnelOrDirector",
                 "KeyManagerialPersonnelOrDirectorRemuneration")
    for c in list(contexts):
        if {split_qname(d.axis)[1] for d in c.dims} != {kmp_axis}:
            continue
        mine = {el: f for (el, cid), f in key.items() if cid == c.id}
        din = str(getattr(mine.get("DirectorIdentificationNumberOfKeyManagerialPersonnelOrDirector"),
                          "value", "") or "").strip()
        name = str(getattr(mine.get("NameOfKeyManagerialPersonnelOrDirector"),
                           "value", "") or "").strip().upper()
        then = by_din.get(din) or by_name.get(name) or {}
        for element in standing:
            if element in mine:
                if then.get(element) and str(then[element]).strip() != str(mine[element].value).strip():
                    notes["conflicts"].append(
                        f"{name or din}: {element} is '{mine[element].value}' in the profile "
                        f"but '{then[element]}' in last year's accepted filing")
                continue
            if then.get(element):
                facts.append(Fact(element=element, context_id=c.id, value=str(then[element])))
                key[(element, c.id)] = facts[-1]
                notes["last_year"].append(f"{element} ({name or din})")
            elif element != "PermanentAccountNumberOfKeyManagerialPersonnelOrDirector" or not din:
                notes["unanswered"].append(f"{element} ({name or din})")
        for element in nil_cells:
            if element not in mine and db.element(element) is not None:
                unit, decimals = derive_unit(db.element(element)["data_type"])
                facts.append(Fact(element=element, context_id=c.id, value="0",
                                  unit_id=unit, decimals=decimals))
                key[(element, c.id)] = facts[-1]
                notes["nil"].append(f"{element} ({name or din})")

    # 8. principal products: one product is the whole turnover
    prod_axis = "TypesOfPrincipalProductOrServicesAxis"
    rows = [c for c in contexts if {split_qname(d.axis)[1] for d in c.dims} == {prod_axis}]
    revenue = next((f.value for (el, cid), f in key.items() if el == "RevenueFromOperations"
                    and not by_ctx[cid].dims and _year(by_ctx[cid], rp) == "cy"), None)
    if len(rows) == 1 and revenue is not None:
        for element in ("TurnoverOfProductOrServiceCategory",
                        "TurnoverOfHighestContributingProductOrService"):
            if db.element(element) is not None and (element, rows[0].id) not in key:
                unit, decimals = derive_unit(db.element(element)["data_type"])
                facts.append(Fact(element=element, context_id=rows[0].id, value=str(revenue),
                                  unit_id=unit, decimals=decimals))
                key[(element, rows[0].id)] = facts[-1]
                notes["single_product"].append(element)

    # 9. >5% shareholders: holdings from the workbook's shareholding note
    for c in contexts:
        axes = {split_qname(d.axis)[1] for d in c.dims}
        if axes != {"NameOfShareholderAxis", "ClassesOfShareCapitalAxis"}:
            continue
        name_f = key.get(("NameOfShareholder", c.id))
        if name_f is None:
            continue
        hit = next((s for s in shareholders or ()
                    if person(s.get("name")) == person(name_f.value)), None)
        if not hit:
            continue
        inst = next((x for x in contexts if x.dims == c.dims and x.period[0] == "instant"
                     and x.period[-1] == c.period[-1]), None)
        if inst is None:
            inst = Context(id=f"{c.id}_I", entity_cin=c.entity_cin,
                           period=("instant", c.period[-1]), dims=c.dims)
            contexts.append(inst)
        for element, field in (("NumberOfSharesHeldInCompany", "shares"),
                               ("PercentageOfShareholdingInCompany", "percentage")):
            e = db.element(element)
            if e is None or hit.get(field) is None:
                continue
            target = inst.id if e["period_type"] == "instant" else c.id
            if (element, target) in key:
                continue
            unit, decimals = derive_unit(e["data_type"])
            facts.append(Fact(element=element, context_id=target, value=str(hit[field]),
                              unit_id=unit, decimals=decimals))
            key[(element, target)] = facts[-1]
            notes["workbook"].append(f"{element} ({hit.get('name')})")
        if ("TypeOfShare", c.id) not in key and db.element("TypeOfShare") is not None:
            member = next((d.member for d in c.dims
                           if split_qname(d.axis)[1] == "ClassesOfShareCapitalAxis"), "")
            local = split_qname(member)[1].lower()
            kind = "Equity" if "equity" in local else ("Preference" if "preference" in local
                                                       else "Other")
            facts.append(Fact(element="TypeOfShare", context_id=c.id, value=kind))
            key[("TypeOfShare", c.id)] = facts[-1]

    # 10. one year only: a nil one year is nil the other; a statement line the
    #     workbook shows for one year only is nil in the other
    for element, years in list(have.items()):
        e = db.element(element)
        if e is None or e["data_type"] not in numeric or len(years) != 1:
            continue
        year = next(iter(years))
        other = "py" if year == "cy" else "cy"
        f = next((f for (el, cid), f in key.items() if el == element
                  and not by_ctx[cid].dims and _year(by_ctx[cid], rp) == year), None)
        if f is None:
            continue
        value = _dec(f.value)
        if other == "py" and element in this_year_only:
            continue                     # MCA rejects it for the previous year
        if (value == 0 or element in statement_elements) and not lone_part(element, other):
            put(element, other, 0, "pairing")
        elif element in statement_elements and remainder(element, other) is not None:
            put(element, other, remainder(element, other), "pairing_calc")
        elif id(f) in carried:
            facts.remove(f)                # a carried figure with no twin this year
            have[element].discard(year)
            notes["dropped"].append(element)

    # what is still required and could not be completed
    for element, years in wanted:
        missing = [y for y in years if y not in have[element]]
        if missing and element not in notes["unanswered"]:
            notes["unanswered"].append(element)
        for year in missing:
            flag(element, year, "not_found")
    for cond, needed in req.get("when_true", {}).items():
        if any(str(f.value).lower() == "true" for (el, cid), f in key.items() if el == cond):
            for element in needed:
                if "cy" not in have[element]:
                    notes["unanswered"].append(element)
                    flag(element, "cy", "conditional")
    notes["pending"] = [{"element": e, "years": sorted(p["years"]), "why": p["why"]}
                        for e, p in sorted(pending.items())
                        if any(y not in have[e] for y in p["years"])]
    return facts, contexts, dict(notes)
