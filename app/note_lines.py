"""
Note breakdowns — the plain (dimension-less) notes that break ONE statement
line into its parts ("Other expenses" into rent, power, repairs…), mapped the
way a statement's lines are and filed under the parts' own elements.

Nothing here is a second mechanism: a note's lines go through
app.services.process_filing (the same sources, the same green rule) as their
own Review section, and are confirmed through the same handlers.

  lines       a note is used only when it TIES: its lines add up, at one of
              the units of extraction.notes.SCALES, to the figure of a
              balance-sheet / P&L line (tie_notes). Lines come from the
              layout read when proven (app.reading.note_lines), else from
              the rule reader under the statement line's own caption.
  section     NOTE_<element the tied statement line is filed as>. Its family
              (what a line may be confirmed as) is that element's calculation
              descendants — any depth, any role; numeric, same period type,
              not abstract. A line that only repeats the total is marked
              "Not filed"; the statement line's own element is never a part.
  proposals   last year's filing, the AI (one call for the balance sheet's
              notes, one for the P&L's; captions only), firm memory, then the
              closest of the family by name. Nothing outside the family can
              be proposed or confirmed (CLAUDE.md rule 3).
  filing      once EVERY line of a note is confirmed or marked "Not filed",
              each confirmed part is filed in its statement line's contexts,
              in rupees at the note's proven unit, lines of one element
              added together. Whether the parts add up to the statement line
              is the calculation validator's business, untouched.
"""

import re
import functools
from dataclasses import dataclass, field
from decimal import Decimal

from engine.facts import Fact, derive_unit, is_numeric
from extraction.model import LineItem
from extraction.notes import SCALES, extract_note_lines
from matcher.normalize import normalize_label, tokens
from validators.model import Severity
from validators.util import to_decimal

PREFIX = "NOTE_"
_BATCH = "NOTES_"                 # the AI call's name: NOTES_BS / NOTES_PL
_SEARCH_MIN = 0.6                 # caption-to-label likeness below which search proposes nothing
READERS = {"layout": "the reading of the workbook's layout", "standard": "the standard reader"}


def is_note(section) -> bool:
    return bool(section) and str(section).startswith(PREFIX)


def parent_of(section: str) -> str:
    return section[len(PREFIX):]


@functools.lru_cache(maxsize=None)
def parts(db, parent: str) -> frozenset:
    """What a line of a note under `parent` can be proposed as: the elements
    that sum into it in the calculation linkbase and can carry its figure."""
    from app.services import _descendants
    top = db.element(parent)
    out = set()
    for name in _descendants(db, parent) if top else ():
        e = db.element(name)
        if (e and is_numeric(e["data_type"]) and not e.get("abstract")
                and e["period_type"] == top["period_type"]):
            out.add(name)
    return frozenset(out)


def family(db, section: str) -> frozenset:
    """What a line of the section may be proposed or confirmed as."""
    return parts(db, parent_of(section))


def fits(db, element: str, section: str):
    """None when a line of this note can be confirmed as `element`, else why not."""
    from app.services import _std_label
    if element in family(db, section):
        return None
    if element == parent_of(section):
        return (f"{element} is the statement line itself, already filed there. A line "
                f"that only repeats the total is marked not filed.")
    return (f"{element} is not a part of {_std_label(db, parent_of(section))} in the "
            f"taxonomy's calculations, so this note's lines cannot be filed under it. "
            f"Pick one of its parts.")


@functools.lru_cache(maxsize=None)
def _parents(db) -> dict:
    """{(role, child): {parents}} of the calculation linkbase."""
    up = {}
    for elr, parent, child in db.con.execute("SELECT elr, parent, child FROM calculation"):
        up.setdefault((elr, child), set()).add(parent)
    return up


def between(db, part: str, parent: str) -> set:
    """The sub-totals on a calculation path from `part` up to `parent` inside
    ONE role — the levels a filing must carry for each to add up from the
    one below. (A total of another role that merely shares the part is not
    one: the cash-flow statement's cash total is no level of a balance-sheet
    note.)"""
    up, out = _parents(db), set()

    def climb(role, node, path):
        for p in up.get((role, node), ()):
            if p == parent:
                out.update(path)
            elif p not in path and len(path) < 8:
                climb(role, p, path | {p})
    for role in {r for r, child in up if child == part}:
        climb(role, part, frozenset())
    return out


def title(db, section: str) -> str:
    from app.services import _std_label
    return f"Note — breakdown of {_std_label(db, parent_of(section))}"


# ---- which notes break down which statement line ------------------------
@dataclass
class TiedNote:
    title: str                    # as printed
    reader: str                   # layout | standard
    index: int                    # the statement line it breaks down (index in items)
    parent: str                   # the element that line is filed / proposed as
    unit: int                     # rupees per unit of the note's figures
    sign: int                     # -1 when the note prints the other sign
    py: object                    # its prior-year column ties too (None: it has none)
    lines: list = field(default_factory=list)     # [LineItem] in rupees, section NOTE_<parent>

    @property
    def section(self) -> str:
        return PREFIX + self.parent


def _statement_sheet(name) -> bool:
    from extraction.excel import _section_for_sheet
    return bool(_section_for_sheet(name)) and not {"note", "notes"} & set(
        normalize_label(name).split())


def _tolerance(unit, n, figure) -> Decimal:
    # half a unit for every figure added up, never more than 1% of the line
    return max(Decimal(1), min(Decimal(unit) * (n + 1) / 2, abs(figure) / 100))


def _unit(total, figure, n):
    """The unit at which a note's total is the statement figure, or None."""
    return next((k for k in SCALES
                 if abs(abs(total * k) - abs(figure)) <= _tolerance(k, n, figure)), None)


@functools.lru_cache(maxsize=None)
def _label_words(db, element) -> frozenset:
    from app.services import _std_label
    return frozenset(tokens(_std_label(db, element)))


def likeness(db, element, caption) -> float:
    """How alike a caption and an element's standard label read (0..1) —
    app.services._caption_match, with the label's words remembered."""
    a, b = set(tokens(caption)), _label_words(db, element)
    return len(a & b) / len(a | b) if a and b else 0.0


def _reads_like(db, parent, lines) -> int:
    """How many of a note's lines read (by the search threshold) like a part
    of `parent` — the evidence that a note belongs under a statement line."""
    family_ = parts(db, parent) if parent else ()
    return sum(1 for l in lines
               if any(likeness(db, e, l.label) >= _SEARCH_MIN for e in family_))


def _printed(lines, unit) -> Decimal:
    """Half the last digit the note prints, in rupees (at least half a rupee):
    what "the same figure" means when no caption vouches for a tie."""
    places = max((max(0, -l.value.as_tuple().exponent) for l in lines), default=0)
    return max(Decimal("0.5"), Decimal(unit) / 10 ** min(places, 2) / 2)


def _sheet(lines):
    return next((l.source.sheet for l in lines if l.source), None)


def tie_notes(xlsx_path: str, db, items, elements, layout_lines=None) -> tuple:
    """([TiedNote], [untied], [orphaned]) for a workbook's notes against its
    balance-sheet and P&L lines (items = app.services.statement_items;
    elements = the element each is filed or proposed as, None when not
    settled). A line takes one note, a note one line.

    1. By name, for every note first: the line captioned like the note whose
       current-year figure the note's lines add up to, at one of SCALES
       (half a unit per figure, at most 1% of the line). Two notes named
       like one line: the one more of whose lines read like that line's
       parts; the other is not tied. A rule-reader note — found under a
       statement line's own caption — ties this way or not at all.
    2. A proven layout note that NO line is named like may still tie to a
       line left free, only when all of this holds: its total IS that line's
       figure, to the last digit the note prints, at a unit that the notes
       tied by name on the same sheet established (rupees when none did);
       no other statement line has that figure; and at least one of its
       lines reads like a part of that line. ("Rates and taxes" adding up to
       the inventories figure at lakhs is a coincidence, not a note.)

    untied: proven layout notes left out, each with why (a rule-reader miss
    is most often not a note at all: silent). orphaned: notes that tie to a
    line which is not settled, cannot carry its figure, or that the taxonomy
    does not break into parts (trade payables) — nothing to propose or
    file, and nothing to report unless the CS had confirmed its lines.
    Prior-year figures are kept only when they tie at the same unit."""
    from app import services as S
    targets = [i for i, li in enumerate(items)
               if li.section in S._STATEMENT_PERIOD and li.label and li.label.strip()
               and li.cy_value not in (None, 0)]
    cells = {(s.sheet, s.cell) for li in items for s in (li.cy_source, li.py_source) if s}
    notes = [(t, lines, "layout") for t, lines in (layout_lines or {}).items() if lines]
    seen = {normalize_label(t) for t, _, _ in notes}
    for i in targets:
        caption = items[i].label.strip()
        if normalize_label(caption) and normalize_label(caption) not in seen:
            seen.add(normalize_label(caption))
            lines = extract_note_lines(xlsx_path, caption)
            # a statement's own rows under its own caption are not a note:
            # not this filing's statement cells, nor any sheet named as a
            # statement (another year's copy — its rows "tie" by arithmetic)
            if lines and not any((l.source.sheet, l.source.cell) in cells
                                 or _statement_sheet(l.source.sheet) for l in lines):
                notes.append((caption, lines, "standard"))
    totals = [sum((l.value for l in lines), Decimal(0)) for _, lines, _ in notes]

    def usable(i):
        return bool(elements[i]) and not S.element_fits_row(
            db, elements[i], items[i].section, items[i].side)

    # 1. by name — every note before any unnamed tie
    claims = []
    for n, (name, lines, _) in enumerate(notes):
        for i in targets if totals[n] else ():
            k = _unit(totals[n], items[i].cy_value, len(lines)) \
                if normalize_label(items[i].label) == normalize_label(name) else None
            if k:
                claims.append((-_reads_like(db, elements[i] if usable(i) else None, lines),
                               n, i, k))
    chosen, taken, why = {}, set(), {}
    for _, n, i, k in sorted(claims):
        if n not in chosen and i not in taken:
            chosen[n] = (i, k)
            taken.add(i)
    for _, n, _, _ in claims:
        why.setdefault(n, "another note already breaks down the line it is named after")
    # 2. proven layout notes no line is named like, against the lines left
    units = {}
    for n, (_, k) in chosen.items():
        units.setdefault(_sheet(notes[n][1]), set()).add(k)
    for n, (name, lines, reader) in enumerate(notes):
        if reader != "layout" or n in why or not totals[n]:
            continue
        hits = [(i, k) for k in sorted(units.get(_sheet(lines), {1})) for i in targets
                if abs(abs(totals[n] * k) - abs(items[i].cy_value)) <= _printed(lines, k)]
        if len(hits) != 1:
            why[n] = ("more than one statement line shows its total" if hits
                      else "no statement line is named like it or shows exactly its total")
        elif hits[0][0] in taken:
            why[n] = "another note already breaks down the one line showing its total"
        elif usable(hits[0][0]) and parts(db, elements[hits[0][0]]) \
                and not _reads_like(db, elements[hits[0][0]], lines):
            why[n] = (f"only ‘{items[hits[0][0]].label.strip()}’ shows its total, and none of "
                      f"its lines reads like a part of that line")
        else:
            chosen[n] = hits[0]
            taken.add(hits[0][0])
    tied, untied, orphaned = [], [], []
    for n, (name, lines, reader) in enumerate(notes):
        if n not in chosen:
            if reader == "layout" and totals[n]:
                untied.append({"title": name, "lines": len(lines), "total": totals[n],
                               "why": why[n]})
            continue
        (i, k), total = chosen[n], totals[n]
        li, parent = items[i], elements[i]
        if not usable(i) or not parts(db, parent):
            orphaned.append({"title": name, "index": i,
                             "labels": {normalize_label(l.label) for l in lines}})
            continue
        py = [l.py_value for l in lines if l.py_value is not None]
        py_ties = None if not py or li.py_value in (None, 0) else \
            abs(abs(sum(py) * k) - abs(li.py_value)) <= _tolerance(k, len(lines), li.py_value)
        heading = name if normalize_label(name) == normalize_label(li.label) \
            else f"{name} (note to '{li.label.strip()}')"
        note = TiedNote(name, reader, i, parent, k, 1 if total * li.cy_value > 0 else -1, py_ties)
        for l in lines:
            if not l.value and not (py_ties and l.py_value):
                continue                  # nil in both years: nothing to map or file
            row = re.search(r"\d+", l.source.cell or "") if l.source else None
            note.lines.append(LineItem(
                label=l.label, section=note.section, cy_value=l.value * k,
                py_value=l.py_value * k if py_ties and l.py_value is not None else None,
                cy_source=l.source, row=int(row.group()) if row else None, heading=heading))
        tied.append(note)
    return tied, untied, orphaned


# ---- Review: the same proposal pipeline, on a note's lines --------------
def propose(matcher, db, li, lab):
    """(match, level, reasons) for one note line — what
    app.services.propose_for_line is for a statement line: the client's own
    confirmation first, else the part whose standard label reads most like
    the caption (search, restricted to the note's parts; never green)."""
    from app.services import is_generic_bucket
    from matcher.classify import ClassifyResult, OFFLINE_MODEL
    from matcher.confidence import Confidence, AMBER, GREEN, RED
    from matcher.match import MatchResult
    ranked = sorted(((likeness(db, e, li.label), e)
                     for e in parts(db, parent_of(li.section))), key=lambda t: (-t[0], t[1]))
    cands = [c for c in (matcher.retriever._make_candidate(e, score=s, source="fts")
                         for s, e in ranked[:8]) if c]
    rec = matcher.memory.lookup(lab, li.section) if matcher.memory is not None else None
    if rec is not None:
        why = ["confirmed mapping (memory)"]
        return (MatchResult(li.label, rec["element"], Confidence(GREEN, 1.0, why), "memory",
                            cands, None, {"source": "memory", "confidence": GREEN}),
                GREEN, why)
    clear = (ranked and ranked[0][0] >= _SEARCH_MIN and not is_generic_bucket(li.label)
             and (len(ranked) == 1 or ranked[0][0] > ranked[1][0]))
    element = ranked[0][1] if clear else None
    why = (["the part of this note's statement line that reads most like the caption"]
           if clear else ["no part of the statement line reads like this caption"])
    level = AMBER if clear else RED
    return (MatchResult(li.label, element, Confidence(level, 0.5 if clear else 0.0, why),
                        "matcher", cands,
                        ClassifyResult(element, 0 if clear else None,
                                       "chosen" if clear else "none", OFFLINE_MODEL, None, 0, None),
                        {"source": "matcher", "model": OFFLINE_MODEL}),
            level, why)


def map_notes(db, items, mapper) -> tuple:
    """({line index: element}, {section: result}) — the AI's choices for note
    lines, in the shape of app.services._map_statements: ONE call for the
    notes to the balance sheet and one for the notes to the P&L. A row is
    the line's caption under its note's title and the statement line it
    breaks down — captions only (rule 5). The candidates are the parts of
    every note in the call; a choice is kept only when it is a part of that
    row's own note (rule 3)."""
    from app import services as S
    from matcher.statement_map import StatementRow
    picks, runs = {}, {}
    for section, period in S._STATEMENT_PERIOD.items():
        mine = [i for i, li in enumerate(items) if li.label and li.label.strip()
                and db.element(parent_of(li.section))["period_type"] == period]
        if not mine:
            continue
        cands = sorted(set().union(*(parts(db, parent_of(items[i].section)) for i in mine)))
        res = mapper(db, _BATCH + section, f"Notes to the {S.SECTION_TITLE[section]}",
                     [StatementRow(i, items[i].label.strip(), items[i].heading) for i in mine],
                     cands)
        for i in mine:
            runs[items[i].section] = res
            pick = res.choices.get(i) if res.status == "ok" else None
            if pick in parts(db, parent_of(items[i].section)):
                picks[i] = pick
    return picks, runs


def review_rows(xlsx_path: str, db, items, labels, elements, memory, layout_lines,
                propose_rows, report=None) -> list:
    """Review rows for the lines of every tied note, after the statements'.
    elements = what each statement line is confirmed or proposed as;
    propose_rows(lines) runs the statement pipeline over the notes' lines.
    Each row carries `note`: which note, which statement line, the unit.
    report (a dict, optional) receives "untied": the proven layout notes
    that could not be matched to a statement line, for Review to show."""
    from app.services import _std_label
    settled = [None if memory is not None and memory.is_excluded(lab, li.section) else el
               for li, lab, el in zip(items, labels, elements)]
    tied, untied, _ = tie_notes(xlsx_path, db, items, settled, layout_lines)
    if report is not None:
        report["untied"] = [{"title": u["title"], "lines": u["lines"], "why": u["why"]}
                            for u in untied]
    found = [(t, li) for t in tied for li in t.lines]
    if not found:
        return []
    rows = propose_rows([li for _, li in found])
    for row, (t, _) in zip(rows, found):          # same order: one section key for the sort
        row.note = {"title": t.title, "of": labels[t.index], "of_section": items[t.index].section,
                    "parent": t.parent, "unit": t.unit, "reader": t.reader, "py": t.py}
        if not row.proposed_element:
            row.hint = (f"No part of {_std_label(db, t.parent)} is suggested for this line — "
                        "pick one, or mark it not filed. The note is filed once every "
                        "line of it is settled.")
    return rows


# ---- Generate: the confirmed parts --------------------------------------
_YEAR_CONTEXTS = ("I_CY", "I_PY", "D_CY", "D_PY")
WARNING, ERROR = Severity.WARNING, Severity.ERROR


def failed(exc) -> tuple:
    """The one finding when the notes could not be read at all: the filing
    is exactly what it would be without them."""
    return ("NOTE_BREAKDOWN_FAILED",
            f"The notes that break statement lines down could not be read "
            f"({type(exc).__name__}) — none of them is filed. The statements and the "
            f"rest of the filing are unaffected; report this.", WARNING)


def _as_filed(db, element, value) -> str:
    """A rupee figure as the filing carries it (what the statement loop does)."""
    from decimal import ROUND_HALF_UP
    from engine.profile import _round_thousands
    kind = db.element(element)["data_type"]
    if kind == "monetaryItemType":
        return str(_round_thousands(value))
    if str(derive_unit(kind)[1]) == "2":
        return str(Decimal(value).quantize(Decimal("0.01"), ROUND_HALF_UP))
    return str(value)


def _dropped(db, memory, items, labels, confirmed, orphaned, live) -> list:
    """A note whose lines the CS confirmed earlier, now tied to a statement
    line that files nothing it can hang under: said, never dropped silently.
    "Confirmed earlier" = one note section, not one of the notes being filed
    now (`live`), holds confirmations for at least half of its captions — a
    caption shared with another note ("Others") is not this note's."""
    from collections import Counter
    from app import services as S
    out = []
    for o in orphaned:
        held = Counter(rec["section"] for rec in memory.all().values()
                       if is_note(rec.get("section")) and rec["section"] not in live
                       and normalize_label(rec.get("label")) in o["labels"])
        mine = range(max(held.values(), default=0))
        if len(mine) * 2 < max(len(o["labels"]), 1) or not mine:
            continue
        li, lab, el = items[o["index"]], labels[o["index"]], confirmed[o["index"]]
        reason = ("is marked not filed" if memory.is_excluded(lab, li.section)
                  else "is not confirmed" if not el
                  else f"is now confirmed as {el}, which cannot carry that line"
                  if S.element_fits_row(db, el, li.section, li.side)
                  else f"is now confirmed as {el}, which the taxonomy does not break into parts")
        out.append(("NOTE_BREAKDOWN_DROPPED",
                    f"Note “{o['title']}”: {len(mine)} of its lines were confirmed earlier, "
                    f"but the statement line it breaks down, ‘{lab}’, {reason} — so "
                    f"nothing of the note is filed.", WARNING))
    return out


def confirmed_facts(xlsx_path: str, db, memory, items, labels, confirmed, signs, facts,
                    layout_lines=None, open_parents: list = None) -> tuple:
    """(facts to add, [(code, message, severity)]) — the note parts the CS
    confirmed.

    items / labels / confirmed / signs are the statement loop's own (the
    element each line is confirmed as, its presentation sign); facts = what
    the filing holds so far. A note is filed only when it ties to a
    CONFIRMED statement line and every line of it with a figure is confirmed
    or marked "Not filed"; until then nothing of it is filed and a warning
    names it. A line confirmed as the statement line's own element is never
    filed. Parts of one element are added together. A part already in the
    filing is never filed again; where the two figures differ beyond the
    filing's rounding that is said for each year — a warning when the other
    figure is a statement line the CS confirmed (that decision stands), an
    error when the tool produced it (a calculated total, a schedule, another
    note): two of its own sources disagree and a human must look. A
    sub-total the taxonomy puts between a part and the statement line is
    filed, for the years this note files, as the sum of its filed parts."""
    from app import services as S
    from engine.rounding import current_quantum
    tied, untied, orphaned = tie_notes(xlsx_path, db, items, confirmed, layout_lines)
    issues = [("NOTE_BREAKDOWN_NOT_TIED",
               f"The note “{u['title']}” ({u['lines']} lines, adding up to {u['total']:,}) "
               f"is not broken down in the filing: {u['why']}.", WARNING) for u in untied]
    issues += _dropped(db, memory, items, labels, confirmed, orphaned,
                       {t.section for t in tied})
    note_labels = S.review_labels([li for t in tied for li in t.lines])
    have = {(f.element, f.context_id): f for f in facts if f.context_id in _YEAR_CONTEXTS}
    by_line = {el: lab for li, lab, el in zip(items, labels, confirmed)
               if el and not S.element_fits_row(db, el, li.section, li.side)}
    by_note = {}                          # (element, context) -> the note that filed it
    new, at, waiting = [], 0, []
    for t in tied:
        labs = note_labels[at:at + len(t.lines)]
        at += len(t.lines)
        caption = labels[t.index]
        chosen = [memory.element_for(lab, t.section) for lab in labs]
        todo = [lab for li, lab, el in zip(t.lines, labs, chosen)
                if S._has_figure(li) and not el and not memory.is_excluded(lab, t.section)]
        if todo:
            waiting.append(f"“{t.title}” ({len(todo)} of {len(t.lines)})")
            if open_parents is not None:
                open_parents.append(t.parent)    # its parts wait for the CS
            continue
        ctxs = S._BASE[db.element(t.parent)["period_type"]]
        sign = signs.get(t.index, (1, None))[0] * t.sign
        sums, names = {}, {}
        for li, lab, el in zip(t.lines, labs, chosen):
            if not el or el == t.parent:          # not filed / repeats the total
                continue
            if el not in parts(db, t.parent):
                issues.append(("NOTE_PART_MISFIT", f"“{lab}” (note “{t.title}”) is confirmed "
                               f"as {el}, which is not a part of {t.parent} — not filed. "
                               f"Re-pick it on Review.", WARNING))
                continue
            weight = S._path_weight(db, el, t.parent) or 1
            names.setdefault(el, []).append(lab)
            for ctx, v in zip(ctxs, (li.cy_value, li.py_value)):
                if v is not None:
                    sums[(el, ctx)] = sums.get((el, ctx), Decimal(0)) + v * sign * weight
        for el in sorted(names):
            beneath = sorted(e for e in names if e != el and el in between(db, e, t.parent))
            if beneath:               # said plainly; the calculation check still decides
                issues.append((
                    "NOTE_PART_OVER_PARTS",
                    f"Note “{t.title}”: " + " + ".join(f"'{x}'" for x in names[el])
                    + f" is confirmed as {el}, which the taxonomy makes the total of "
                    f"{', '.join(beneath)} — confirmed for other lines of this note. Both "
                    f"cannot stand: re-pick the line as a part beside them (often an "
                    f"“others” element), or {el} will not add up.", WARNING))
        added = []
        for (el, ctx), v in sums.items():
            value = _as_filed(db, el, v)
            if (el, ctx) in have:
                theirs = to_decimal(have[(el, ctx)].value)
                if theirs is not None and abs(theirs - Decimal(value)) > current_quantum():
                    own = (el, ctx) not in by_note and el in by_line
                    source = (f"the note “{by_note[(el, ctx)]}”" if (el, ctx) in by_note
                              else f"the statement line ‘{by_line[el]}’, which you confirmed"
                              if own else "a total the tool calculated or a note schedule")
                    issues.append((
                        "NOTE_PART_ALREADY_FILED",
                        f"Note “{t.title}” ({'this' if ctx == ctxs[0] else 'last'} year): its "
                        f"lines confirmed as {el} add up to {Decimal(value):,}, but the filing "
                        f"already carries {el} as {theirs:,} from {source}. That figure "
                        f"stands; the note's is not filed."
                        + ("" if own else " Two figures the tool itself filed disagree — "
                                          "check both before filing."),
                        WARNING if own else ERROR))
                continue
            unit_id, decimals = derive_unit(db.element(el)["data_type"])
            have[(el, ctx)] = fact = Fact(element=el, context_id=ctx, value=value,
                                          unit_id=unit_id, decimals=decimals)
            by_note[(el, ctx)] = t.title
            added.append(fact)
        # the levels between a part and the statement line — only for the
        # years in which this note files a part
        value_of, _ = S._calc_value_fn(
            {k: f.value for k, f in have.items() if to_decimal(f.value) is not None}, db)
        subtotals = []
        for el in sorted(set().union(*(between(db, f.element, t.parent) for f in added))
                         if added else ()):
            for ctx in sorted({f.context_id for f in added}):
                v, made_of = value_of(el, ctx) if (el, ctx) not in have else (None, None)
                if v is not None and made_of:
                    unit_id, decimals = derive_unit(db.element(el)["data_type"])
                    subtotals.append(Fact(element=el, context_id=ctx,
                                          value=format(Decimal(v).normalize(), "f"),
                                          unit_id=unit_id, decimals=decimals))
        for f in subtotals:
            have[(f.element, f.context_id)] = f
            by_note[(f.element, f.context_id)] = t.title
        new += added + subtotals
        if subtotals:
            which = sorted({f.element for f in subtotals})
            it = "it" if len(which) == 1 else "them"
            issues.append(("NOTE_SUBTOTAL_ADDED",
                           f"Note “{t.title}”: {', '.join(which)} filed as the sum of the "
                           f"confirmed parts beneath {it} — the taxonomy adds parts into "
                           f"{t.parent} through {it}.", WARNING))
        for el, labs_ in names.items():
            if len(labs_) > 1:
                issues.append(("NOTE_LINES_COMBINED",
                               f"Note “{t.title}”: " + " + ".join(f"'{x}'" for x in labs_)
                               + f" filed together as {el}.", WARNING))
        if t.py is False and added:
            issues.append(("NOTE_PRIOR_YEAR_NOT_FILED",
                           f"Note “{t.title}”: only this year's parts of ‘{caption}’ are "
                           f"filed — the note's previous-year figures do not add up to "
                           f"that line's previous-year figure.", WARNING))
    if waiting:
        issues.append(("NOTE_BREAKDOWN_OPEN",
                       "Note breakdowns not filed yet — lines still to confirm or mark not "
                       "filed on Review: " + "; ".join(waiting) + ". A note is filed once "
                       "every line of it is settled. (Lines missing from Review? Run "
                       "Process again — the note was read after Review was prepared, or "
                       "its statement line was re-picked.)", WARNING))
    return new, issues
