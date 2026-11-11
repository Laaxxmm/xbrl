#!/usr/bin/env python3
"""Mapping-accuracy scoreboard and regression gate.

Runs the real review pipeline (app.services.process_filing) over every client
that has a workbook AND the MCA-accepted filing of the same year, from EMPTY
client memory, and scores each statement line's proposed element against the
element the accepted filing actually carries that line's figure under.

The headline is WRONG GREENS: a green row is one the CS is invited to accept
without looking, so a green that disagrees with the accepted filing is the
one failure this tool must never ship. Target: zero. Exit code 1 on any.

    python3 scripts/accuracy.py                     # offline (no API key)
    python3 scripts/accuracy.py --prior simulated   # + last year's filing
    python3 scripts/accuracy.py --live              # real model, key from .env
    python3 scripts/accuracy.py --client NAME --json out.json --min-right 90
    python3 scripts/accuracy.py --notes             # the note lines instead
                                                    # (app/note_lines.py), read
                                                    # by the rule reader only

The client set is data/clients/_accuracy_set.json (gitignored: client names
and paths never land in a tracked file). An entry may say "nature":
"consolidated" (default standalone); its accepted XML must be that nature.
No element names live in this file (CLAUDE.md rule 2): truth comes from the
accepted filings, fit from taxonomy.db.
"""

import argparse
import contextlib
import copy
import inspect
import json
import os
import sys
import tempfile
import warnings
from collections import Counter
from decimal import Decimal, ROUND_HALF_UP

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

DEFAULT_CONFIG = os.path.join(REPO, "data", "clients", "_accuracy_set.json")
TAXONOMY_DB = os.path.join(REPO, "data", "taxonomy.db")
BANDS = ("green", "amber", "red")
MAX_TRUTH = 3          # more filed elements than this share the figure: no usable answer
KEY = "ANTHROPIC_API_KEY"


# ------------------------------------------------------------------ truth
def _rupees(v) -> int:
    return int(Decimal(v).quantize(Decimal(1), ROUND_HALF_UP))


def _thousands(v) -> int:
    return int((Decimal(v) / 1000).quantize(Decimal(1), ROUND_HALF_UP)) * 1000


def _same(filed, v) -> bool:
    """A filed figure equals a workbook figure when it is that figure rounded
    to the rupee or to the thousand, either sign (filings flip presentation
    signs). A filed zero never matches: a sub-500 line rounds to 0 thousand
    and would otherwise 'match' every nil fact in the filing."""
    return bool(filed) and v is not None and abs(filed) in (abs(_rupees(v)), abs(_thousands(v)))


def filed_figures(xml_path: str) -> dict:
    """{element: {period end date: int figure}} for the NON-dimensional
    numeric facts of an accepted filing (a statement line is never filed on a
    dimensional context)."""
    from engine.load import parse_instance
    _, contexts, _, facts, _ = parse_instance(xml_path)
    ends = {c.id: c.period[-1] for c in contexts if not c.dims}
    out = {}
    for f in facts:
        if f.context_id in ends:
            try:
                out.setdefault(f.element, {})[ends[f.context_id]] = int(Decimal(str(f.value)))
            except Exception:            # text, date, nil: not a figure
                pass
    return out


def truth_elements(db, filed: dict, section: str, cy_value, py_value, cy_end, py_end) -> set:
    """THE CONTRACT: the right answers for one statement line.

    The elements the MCA-accepted filing of the SAME year carries this line's
    figure under:
      * the element's current-year fact equals the line's current-year figure
        (rupee or '000 rounding, either sign — see _same);
      * AND, when the line has a non-zero prior-year figure and the element
        has a prior-year fact, those agree too (a coincidental current-year
        collision rarely survives both years);
      * AND the element can carry a row of this statement at all:
        app.services.element_fits_row(db, element, section) is None.

    A line with no (or a zero) current-year figure has no truth. Callers score
    a line only when 1 <= len(truth) <= MAX_TRUTH (see scorable): an empty set
    means the filing does not carry the figure on a statement element, a large
    one means the figure is too common to say which element is this line's.
    A proposal is RIGHT when it is in this set."""
    from app.services import element_fits_row
    if cy_value in (None, 0):
        return set()
    out = set()
    for element, by_end in filed.items():
        if not _same(by_end.get(cy_end), cy_value):
            continue
        py_filed = by_end.get(py_end)
        if py_value not in (None, 0) and py_filed is not None and not _same(py_filed, py_value):
            continue
        if element_fits_row(db, element, section) is None:
            out.add(element)
    return out


def scorable(truth: set) -> bool:
    return 0 < len(truth) <= MAX_TRUTH


def simulated_prior_map(filed: dict, py_end) -> dict:
    """What last year's accepted filing would have told us, rebuilt from THIS
    year's accepted filing's prior-year column: {int figure: {elements}}, the
    shape app.services.last_year_elements returns (exact and '000-rounded)."""
    out = {}
    for element, by_end in filed.items():
        v = by_end.get(py_end)
        if v:
            out.setdefault(v, set()).add(element)
            out.setdefault(_thousands(v), set()).add(element)
    return out


# ---------------------------------------------------------------- pipeline
def load_config(path: str = DEFAULT_CONFIG) -> list:
    with open(path, encoding="utf-8") as f:
        clients = json.load(f)["clients"]
    from matcher.memory import NATURES, STANDALONE
    for c in clients:
        for k in ("workbook", "accepted_xml"):
            c[k] = c[k] if os.path.isabs(c[k]) else os.path.join(REPO, c[k])
        c.setdefault("nature", STANDALONE)     # the statements scored: standalone / consolidated
        if c["nature"] not in NATURES:
            raise ValueError(f"{c['name']}: nature must be one of {NATURES}")
    return clients


def missing_inputs(path: str = DEFAULT_CONFIG) -> str:
    """'' when the config and every file it names exist, else what is absent
    (client data is not in git — the gate skips cleanly without it)."""
    if not os.path.exists(path):
        return f"accuracy config absent: {path}"
    gone = [c["name"] for c in load_config(path)
            if not (os.path.exists(c["workbook"]) and os.path.exists(c["accepted_xml"]))]
    return f"client files absent for: {', '.join(gone)}" if gone else ""


def pipeline_accepts_prior_map() -> bool:
    from app.services import process_filing
    return "prior_map" in inspect.signature(process_filing).parameters


@contextlib.contextmanager
def workbooks_read_once():
    """Inside the block each workbook is parsed once however many modes are
    scored — openpyxl's load is ~95% of a run, and the gate scores two modes.
    Every caller still gets its own copy of the extraction, so nothing one
    run does to the line items reaches the next.
    # ponytail: swaps app.services.extract_statements for the block; if the
    # pipeline stops calling it by that name the gate is merely slower."""
    from app import services
    real, cache = services.extract_statements, {}

    def once(path, overrides=None):
        key = (path, json.dumps(overrides, sort_keys=True))
        if key not in cache:
            cache[key] = real(path, overrides)
        return copy.deepcopy(cache[key])

    services.extract_statements = once
    try:
        yield
    finally:
        services.extract_statements = real


def _source_elements(db, value) -> set:
    """Element names inside one ReviewRow.sources value, whatever its shape
    (a name, a list of names, a dict keyed by or holding names)."""
    if isinstance(value, str):
        return {value} if db.element(value) is not None else set()
    if isinstance(value, dict):
        value = list(value.keys()) + list(value.values())
    if isinstance(value, (list, tuple, set, frozenset)):
        return set().union(*(_source_elements(db, v) for v in value)) if value else set()
    return set()


def score_client(db, cfg: dict, prior: str = "none", notes: bool = False) -> list:
    """One record per labelled line with a non-zero current-year figure:
    the statements' lines, or (notes) the lines of the notes that break a
    statement line down — truth then is among that line's parts, and the
    records are grouped as N-BS / N-PL."""
    from app.services import process_filing, reporting_period_from_fy
    from matcher.memory import ClientMemory
    rp = reporting_period_from_fy(cfg["fy"], cfg.get("year_end"))
    from app.services import nature_mismatch
    wrong = nature_mismatch(cfg["accepted_xml"], cfg["nature"], "The accepted XML")
    if wrong:                                 # truth from the other statements
        raise ValueError(f"{cfg['name']}: {wrong}")
    filed = filed_figures(cfg["accepted_xml"])
    kwargs = {}
    if prior == "simulated" and pipeline_accepts_prior_map():
        kwargs["prior_map"] = simulated_prior_map(filed, rp.py_end)
    with tempfile.TemporaryDirectory() as root:      # empty memory, never a real client's
        memory = ClientMemory("ACCURACY-" + cfg["name"], clients_root=root, db=db,
                              nature=cfg["nature"])
        rows = process_filing(cfg["workbook"], db, memory=memory,
                              overrides=cfg.get("sheets"), fy=cfg["fy"], **kwargs)
    out = []
    for r in rows:
        note = getattr(r, "note", None)
        if (r.is_unlabelled or not r.label.strip() or r.cy_value in (None, 0)
                or bool(note) != notes):
            continue
        truth = truth_elements(db, filed, r.section, r.cy_value, r.py_value, rp.cy_end, rp.py_end)
        sources = getattr(r, "sources", None) or {}
        out.append({
            "client": cfg["name"], "section": "N-" + note["of_section"] if note else r.section,
            "label": r.label,
            "proposed": r.proposed_element, "confidence": r.confidence,
            "truth": sorted(truth), "scored": scorable(truth),
            "right": r.proposed_element in truth,
            "model": r.model, "prompt_hash": r.prompt_hash,
            "sources": {k: sorted(_source_elements(db, v)) for k, v in sources.items()
                        if _source_elements(db, v)},
        })
    return out


def tally(records: list) -> dict:
    """The scoreboard numbers for any slice of records."""
    scored = [r for r in records if r["scored"]]
    t = {"lines": len(records), "scored": len(scored),
         "right": sum(r["right"] for r in scored),
         "no_proposal": sum(r["proposed"] is None for r in scored),
         "unscored": len(records) - len(scored),
         "unscored_no_match": sum(not r["truth"] for r in records),
         "unscored_ambiguous": sum(len(r["truth"]) > MAX_TRUTH for r in records),
         "unscored_green": sum(r["confidence"] == "green" for r in records if not r["scored"]),
         "bands": {}, "sources": {}}
    for band in BANDS:
        rows = [r for r in scored if r["confidence"] == band]
        t["bands"][band] = {"rows": len(rows), "right": sum(r["right"] for r in rows),
                            "wrong": sum(not r["right"] and r["proposed"] is not None for r in rows)}
    for name in sorted({k for r in scored for k in r["sources"]}):
        have = [r for r in scored if name in r["sources"]]
        t["sources"][name] = {"present": len(have),
                              "right": sum(bool(set(r["sources"][name]) & set(r["truth"])) for r in have)}
    return t


def run(config: str = DEFAULT_CONFIG, live: bool = False, prior: str = "none",
        client: str = None, db=None, notes: bool = False) -> dict:
    """Score the accuracy set. Offline removes the API key for the run (and
    puts it back after); live loads it from .env. Never prints the key."""
    clients = [c for c in load_config(config) if client in (None, c["name"])]
    if not clients:
        raise SystemExit(f"no client named {client!r} in {config}")
    had = os.environ.get(KEY)
    if live:
        from dotenv import load_dotenv
        load_dotenv(os.path.join(REPO, ".env"), override=True)   # .env is the source, not the shell
        if not os.environ.get(KEY):
            raise SystemExit(f"--live needs {KEY} in .env")
    else:
        os.environ.pop(KEY, None)
    try:
        from app.services import SECTION_ORDER
        from matcher.classify import OFFLINE_MODEL
        from taxonomy_index.query import TaxonomyDB
        db = db or TaxonomyDB(TAXONOMY_DB)
        accepted = pipeline_accepts_prior_map()
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")              # openpyxl style chatter
            records = [r for c in clients for r in score_client(db, c, prior, notes)]
    finally:
        if had is None:
            os.environ.pop(KEY, None)
        else:
            os.environ[KEY] = had
    sections = sorted({r["section"] for r in records}, key=lambda s: SECTION_ORDER.get(s, 99))
    pick = lambda **kv: [r for r in records if all(r[k] == v for k, v in kv.items())]
    return {
        "mode": "live" if live else "offline", "prior": prior,
        "prior_map_accepted": accepted,
        "prior_applied": prior == "simulated" and accepted,
        "row_sources_present": any(r["sources"] for r in records),
        "models": dict(Counter(r["model"] or "none" for r in records)),
        "api_calls": len({r["prompt_hash"] for r in records if r["prompt_hash"]
                          and r["model"] not in (None, OFFLINE_MODEL)}),
        "total": tally(records),
        "by_statement": {s: tally(pick(section=s)) for s in sections},
        "by_client": {c["name"]: {"total": tally(pick(client=c["name"])),
                                  "by_statement": {s: tally(pick(client=c["name"], section=s))
                                                   for s in sections}}
                      for c in clients},
        "wrong_greens": [r for r in records if r["scored"] and r["confidence"] == "green"
                         and not r["right"]],
        "rows": records,
    }


# ------------------------------------------------------------------ report
def format_report(res: dict) -> str:
    head = f"{'client':<10}{'stmt':<6}{'scored':>6}{'right':>6}{'%':>5}  " \
           f"{'green ok/bad':>12} {'amber ok/bad':>12} {'red ok/bad':>11}  {'no-prop':>7} {'unscored':>8}"

    def line(who, stmt, t):
        b = t["bands"]
        pct = f"{100 * t['right'] // t['scored']}%" if t["scored"] else "-"
        cell = lambda k: f"{b[k]['right']}/{b[k]['wrong']}"
        return (f"{who:<10}{stmt:<6}{t['scored']:>6}{t['right']:>6}{pct:>5}  "
                f"{cell('green'):>12} {cell('amber'):>12} {cell('red'):>11}  "
                f"{t['no_proposal']:>7} {t['unscored']:>8}")

    out = [f"Mapping accuracy - {res['mode']}, prior={res['prior']}"]
    if res["prior"] == "simulated" and not res["prior_map_accepted"]:
        out.append("  NOTE: process_filing does not accept prior_map yet - the simulated "
                   "last-year map was NOT applied; these are the prior=none numbers.")
    out.append(f"  pipeline: prior_map parameter {'present' if res['prior_map_accepted'] else 'absent'}; "
               f"row sources {'present' if res['row_sources_present'] else 'absent'}")
    out += ["", head, "-" * len(head)]
    for name, c in res["by_client"].items():
        out += [line(name, s, t) for s, t in c["by_statement"].items() if t["lines"]]
        out.append(line(name, "all", c["total"]))
        out.append("")
    out += [line("TOTAL", s, t) for s, t in res["by_statement"].items()]
    out.append(line("TOTAL", "all", res["total"]))
    t = res["total"]
    out += ["", f"scored {t['scored']} of {t['lines']} labelled lines with a figure; "
                f"{t['unscored']} could not be scored ({t['unscored_no_match']}: the accepted "
                f"filing carries the figure under no element of that statement; "
                f"{t['unscored_ambiguous']}: under more than {MAX_TRUTH}) - "
                f"{t['unscored_green']} of those are green and unverified.",
            f"first proposal right: {t['right']}/{t['scored']}; no proposal: {t['no_proposal']}"]
    wg = res["wrong_greens"]
    out += ["", f"WRONG GREENS: {len(wg)}" + ("" if wg else "  (target met)")]
    out += [f"  {r['client']} {r['section']}  {r['label'][:48]!r}: proposed {r['proposed']}, "
            f"filed as {' | '.join(r['truth'])}" for r in wg]
    if t["sources"]:
        out += ["", "proposal sources on scored lines (present / right when present):"]
        out += [f"  {k:<10} {v['present']:>4} / {v['right']:>4}" for k, v in t["sources"].items()]
    if res["mode"] == "live":
        out += ["", f"models in row provenance: {res['models']}",
                f"API calls (distinct model prompts in row provenance): {res['api_calls']}"]
    return "\n".join(out)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--offline", action="store_true", help="no API key (default)")
    mode.add_argument("--live", action="store_true", help="real model; key from .env")
    ap.add_argument("--prior", choices=("none", "simulated"), default="none",
                    help="simulated: last year's map from the accepted filing's prior-year facts")
    ap.add_argument("--config", default=DEFAULT_CONFIG)
    ap.add_argument("--client", help="run one client from the config")
    ap.add_argument("--json", metavar="PATH", help="write a machine-readable copy")
    ap.add_argument("--min-right", type=int, metavar="N",
                    help="fail when total first-proposal-right is below N")
    ap.add_argument("--notes", action="store_true",
                    help="score the lines of the note breakdowns instead of the statements'")
    a = ap.parse_args(argv)
    res = run(a.config, live=a.live, prior=a.prior, client=a.client, notes=a.notes)
    print(format_report(res))
    if a.json:
        with open(a.json, "w", encoding="utf-8") as f:
            json.dump(res, f, indent=1)
    failed = bool(res["wrong_greens"])
    if a.min_right is not None and res["total"]["right"] < a.min_right:
        print(f"\nFAIL: first proposal right {res['total']['right']} < --min-right {a.min_right}")
        failed = True
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
