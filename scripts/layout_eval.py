#!/usr/bin/env python3
"""Layout-reader measurement: the AI layout pass + deterministic read
(extraction/layout.py) against the rule-based readers, on real workbooks.

Read-only over client data; everything it writes goes to --out (never next
to a workbook). For each workbook it runs the rule-based readers and the
layout reader and reports, per statement and per note schedule, the figures
both read and agree on / read differently / only one read, the proof
findings, tokens and seconds. Where the accuracy config names the
MCA-accepted filing of the same year, statement and note figures are also
scored against it (present in the filing, the way scripts/accuracy.py
matches a figure).

    python3 scripts/layout_eval.py --out DIR              # replay saved answers
    python3 scripts/layout_eval.py --out DIR --live       # real model, key from .env
    python3 scripts/layout_eval.py --out DIR --live --only NAME --max-calls 5

Every model answer is saved under --out/answers keyed by its prompt, so a
re-run replays it and spends nothing. Workbooks: data/clients/_accuracy_set.json
(gitignored) plus every other distinct data/clients/*/filings/*/uploads/financials_*.xlsx.
No client name, path or element name lives in this file (CLAUDE.md rule 2):
elements come from data/profile_fields.json, truth from the accepted filings.
"""

import argparse
import glob
import hashlib
import json
import os
import sys
import time
import warnings
from decimal import Decimal

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for p in (REPO, os.path.join(REPO, "scripts")):
    if p not in sys.path:
        sys.path.insert(0, p)

KEY = "ANTHROPIC_API_KEY"
SCALES = (1, 1000, 100000, 10000000)


# ---------------------------------------------------------------- workbooks
def workbooks() -> list:
    """The accuracy set, then every other distinct uploaded workbook."""
    import accuracy
    from extraction.grid import open_book
    out, seen = [], set()

    def shape(path):
        wb = open_book(path)
        return tuple((ws.title, ws.max_row, ws.max_column) for ws in wb.worksheets)
    cfg = accuracy.load_config() if os.path.exists(accuracy.DEFAULT_CONFIG) else []
    for c in cfg:
        if os.path.exists(c["workbook"]):
            seen.add(shape(c["workbook"]))
            out.append(dict(c, accepted_xml=c["accepted_xml"]
                            if os.path.exists(c["accepted_xml"]) else None))
    for path in sorted(glob.glob(os.path.join(
            REPO, "data", "clients", "*", "filings", "*", "uploads", "financials_*.xlsx"))):
        sig = shape(path)
        if sig in seen:
            continue
        seen.add(sig)
        parts = path.split(os.sep)
        out.append({"name": f"{parts[-5][-6:]}-{parts[-3]}", "workbook": path, "fy": parts[-3],
                    "accepted_xml": None, "sheets": None})
    return out


# ---------------------------------------------------------------- the model
class Recorder:
    """decide_fn that replays a saved answer for a prompt, or (live) asks the
    model once and saves it. Counts calls and tokens actually spent."""

    def __init__(self, folder, live, budget):
        self.folder, self.live, self.budget = folder, live, budget
        self.calls = self.tokens_in = self.tokens_out = self.seconds = 0
        os.makedirs(folder, exist_ok=True)

    def __call__(self, prompt):
        from extraction import layout_ai
        model = os.environ.get("XBRL_MATCHER_MODEL") or layout_ai.LAYOUT_MODEL
        key = hashlib.sha256((model + "\n" + layout_ai._SYSTEM + "\n" + prompt).encode()).hexdigest()
        path = os.path.join(self.folder, key[:24] + ".json")
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                saved = json.load(f)
            self.tokens_in += saved["usage"]["input_tokens"]       # what it cost when asked
            self.tokens_out += saved["usage"]["output_tokens"]
            self.seconds += saved["usage"].get("seconds", 0)
            return saved["answer"]
        if not self.live:
            raise RuntimeError("no saved answer for this prompt (run with --live)")
        if self.calls >= self.budget:
            raise RuntimeError(f"API call budget of {self.budget} spent")
        usage = {"input_tokens": 0, "output_tokens": 0}
        self.calls += 1
        t0 = time.monotonic()
        try:
            answer = layout_ai._ask(None, model, prompt, usage)
        finally:
            self.tokens_in += usage["input_tokens"]
            self.tokens_out += usage["output_tokens"]
        usage["seconds"] = round(time.monotonic() - t0, 1)
        self.seconds += usage["seconds"]
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"model": model, "usage": usage, "answer": answer}, f, indent=1)
        return answer


# ---------------------------------------------------------------- truth
def filed_values(xml_path) -> tuple:
    """({element: {int value}} for every numeric fact, [(element, int value)]
    for the facts on dimensional contexts) of an accepted filing."""
    from engine.load import parse_instance
    _, contexts, _, facts, _ = parse_instance(xml_path)
    dims = {c.id: bool(c.dims) for c in contexts}
    every, dimensional = {}, []
    for f in facts:
        try:
            v = int(Decimal(str(f.value)))
        except Exception:
            continue
        every.setdefault(f.element, set()).add(v)
        if dims.get(f.context_id):
            dimensional.append((f.element, v))
    return every, dimensional


def schedule_elements() -> dict:
    """{schedule key: {elements}} from data/profile_fields.json."""
    with open(os.path.join(REPO, "data", "profile_fields.json"), encoding="utf-8") as f:
        cfg = json.load(f)
    out = {"ppe": {cfg["ppe_schedule"]["element"], *cfg["ppe_schedule"]["movement_elements"].values()}}
    for sch in cfg["explicit_schedules"]:
        out[sch["id"]] = {m["element"] for m in sch["fields"]}
    return out


def filing_values(notes: dict) -> dict:
    """{schedule: [figures as they would file]} for one reader's notes."""
    out = {}
    sc = notes.get("share_capital_classes")
    if sc:
        out["share_capital_classes"] = list(sc.as_schedule_entry("m").values())[1:]
    rows = []
    for n in notes.get("reserves_components") or []:
        e = n.as_schedule_entry("m")
        rows += [v for k, v in e.items() if k not in ("member", "py", "ppy")]
        rows += list(e.get("py", {}).values()) + list(e.get("ppy", {}).values())
    out["reserves_components"] = rows
    inv = notes.get("inventory_classes")
    if inv:
        out["inventory_classes"] = [inv.value]
    rows = []
    for a in notes.get("ppe") or []:
        rows += [a.gross_closing, a.accumulated_closing, a.gross_opening, a.additions, a.disposals,
                 a.accumulated_opening, a.depreciation, a.gross_closing - a.accumulated_closing]
        if a.gross_opening is not None and a.accumulated_opening is not None:
            rows.append(a.gross_opening - a.accumulated_opening)
    out["ppe"] = rows
    return {k: [Decimal(v) for v in vs if isinstance(v, (int, Decimal)) and v != 0]
            for k, vs in out.items() if vs}


def score_notes(notes, every, dimensional, elements) -> dict:
    """Per schedule: how many figures read are in the filing under the
    schedule's elements, and how many of the filing's dimensional facts of
    those elements the reading reproduces — at the unit that fits best."""
    import accuracy
    out = {}
    for key, figures in filing_values(notes).items():
        els = elements.get(key, set())
        filed = set().union(*(every.get(e, set()) for e in els)) if els else set()
        facts = [v for e, v in dimensional if e in els and v]
        best = None
        for k in SCALES:
            vals = [f * k for f in figures]
            found = sum(any(accuracy._same(fv, v) for fv in filed) for v in vals)
            covered = sum(any(accuracy._same(fv, v) for v in vals) for fv in facts)
            if best is None or (found, covered) > (best["found"], best["covered"]):
                best = {"scale": k, "read": len(vals), "found": found,
                        "filed_facts": len(facts), "covered": covered}
        out[key] = best
    return out


def score_statements(result, every, scale_of) -> dict:
    """Per statement: valued current-year figures present anywhere in the filing."""
    import accuracy
    filed = set().union(*every.values()) if every else set()
    out = {}
    for li in result.line_items:
        if li.cy_value in (None, 0):
            continue
        t = out.setdefault(li.section, {"read": 0, "found": 0})
        t["read"] += 1
        v = li.cy_value * scale_of(li.section)
        t["found"] += any(accuracy._same(fv, v) for fv in filed)
    return out


# ---------------------------------------------------------------- one workbook
def measure(cfg, rec) -> dict:
    from extraction.excel import extract_statements
    from extraction.layout import (read_layout, read_statements, read_notes, verify,
                                   compare_with_rules, rule_notes, to_standard_workbook)
    path, ov = cfg["workbook"], cfg.get("sheets")
    out = {"name": cfg["name"], "fy": cfg.get("fy")}
    t0 = time.monotonic()
    rule = extract_statements(path, ov)
    rnotes = rule_notes(path, rule.meta["sections"].values())
    out["rule_seconds"] = round(time.monotonic() - t0, 2)
    try:
        out["rule_sections_unaided"] = extract_statements(path).meta["sections"]
    except Exception as e:
        out["rule_sections_unaided"] = f"failed: {type(e).__name__}"
    out["rule_sections"] = rule.meta["sections"]

    before = (rec.calls, rec.tokens_in, rec.tokens_out, rec.seconds)
    layout = read_layout(path, decide_fn=rec)
    out["layout"] = {"status": layout.status, "error": layout.error, "model": layout.model,
                     "prompts": layout.usage["calls"], "api_calls": rec.calls - before[0],
                     "tokens_in": rec.tokens_in - before[1], "tokens_out": rec.tokens_out - before[2],
                     "model_seconds": round(rec.seconds - before[3], 1),
                     "dropped": layout.dropped, "corrections": layout.corrections,
                     "partial_sheets": layout.partial_sheets, "sheets": layout.sheets,
                     "statements": {s.kind: {"sheet": s.sheet, "rows": [s.first_row, s.last_row],
                                             "unit": s.unit, "unit_cell": s.unit_cell, "years": s.years,
                                             "columns": [(c.col, c.role, c.block) for c in s.columns]}
                                    for s in layout.statements},
                     "notes": [{"kind": n.kind, "title": n.title, "sheet": n.sheet,
                                "rows": [n.first_row, n.last_row], "statement_row": n.statement_row,
                                "columns": [(c.col, c.role) for c in n.columns]}
                               for n in layout.notes]}
    t0 = time.monotonic()
    statements = read_statements(path, layout)
    notes = read_notes(path, layout)
    out["read_seconds"] = round(time.monotonic() - t0, 2)
    t0 = time.monotonic()
    findings = verify(path, layout, statements, notes, ov)
    out["verify_seconds"] = round(time.monotonic() - t0, 2)
    out["units"] = statements.meta["units"]
    cmp = compare_with_rules(path, statements, notes, ov)
    out["compare"] = cmp
    if statements.meta["sections"] and rule.meta["sections"] != statements.meta["sections"]:
        # the readers chose different sheets: also compare them on the layout's
        same = {s: {"sheet": t, "scale": 1} for s, t in statements.meta["sections"].items()}
        out["compare_same_sheets"] = compare_with_rules(path, statements, notes, same)
    out["findings"] = findings
    proof = [f for f in findings if not f["code"].startswith(("RULE_", "LAYOUT_READER", "CAPTION_"))]
    out["proof_counts"] = {}
    for f in proof:
        out["proof_counts"][f["code"]] = out["proof_counts"].get(f["code"], 0) + 1
    if layout.status == "ok" and statements.line_items:
        std = to_standard_workbook(statements, notes,
                                   os.path.join(rec.folder, "..", f"{cfg['name']}_standard.xlsx"))
        key = lambda res: [(li.section, li.label, li.cy_value, li.py_value, li.note_ref)
                           for li in res.line_items]
        a, b = key(statements), key(extract_statements(std))
        out["round_trip"] = {"lines": len(a), "lost": sum(x != y for x, y in zip(a, b)) + abs(len(a) - len(b))}
    if cfg.get("accepted_xml"):
        every, dimensional = filed_values(cfg["accepted_xml"])
        elements = schedule_elements()
        rule_scale = lambda s: int(((ov or {}).get(s) or {}).get("scale") or 1)
        lay_scale = lambda s: statements.meta["units"].get(s, {}).get("suggested_scale", 1)
        out["filing"] = {
            "statements": {"rules": score_statements(rule, every, rule_scale),
                           "layout": score_statements(statements, every, lay_scale),
                           "layout_as_written": score_statements(statements, every, lambda s: 1)},
            "notes": {"rules": score_notes(rnotes, every, dimensional, elements),
                      "layout": score_notes(notes, every, dimensional, elements)}}
    return out


def report(res: dict) -> str:
    lay = res["layout"]
    out = [f"=== {res['name']} (FY {res['fy']}) — layout {lay['status']}"
           + (f": {lay['error']}" if lay["error"] else ""),
           f"  model {lay['model']}; prompts {lay['prompts']} (asked live this run: {lay['api_calls']}), "
           f"tokens in/out {lay['tokens_in']}/{lay['tokens_out']}; "
           f"seconds: rules {res['rule_seconds']}, layout call {lay['model_seconds']}, "
           f"read {res['read_seconds']}, verify {res['verify_seconds']}",
           f"  rule reader sheets (as configured): {res['rule_sections']}",
           f"  rule reader sheets (unaided):       {res['rule_sections_unaided']}",
           "  layout sheets:                      "
           + str({k: v["sheet"] for k, v in lay["statements"].items()}),
           "  units: " + str({k: (v["unit"], v["cell"], "suggest x%s" % v["suggested_scale"])
                              for k, v in res["units"].items()}),
           ""]
    for name, title in (("compare", "rule reader as configured"),
                        ("compare_same_sheets", "rule reader pointed at the layout's sheets")):
        if name not in res:
            continue
        out.append(f"  {('vs ' + title)[:46]:<46}{'equal':>6}{'differ':>7}{'rules-only':>11}{'layout-only':>12}")
        for group in ("statements", "notes"):
            for key, d in res[name][group].items():
                out.append(f"  {key[:46]:<46}{len(d['equal']):>6}{len(d['different']):>7}"
                           f"{len(d['only_rules']):>11}{len(d['only_layout']):>12}")
        out.append(f"  captions differing on a shared cell: {len(res[name]['captions'])}")
    out.append(f"  proof findings: {res['proof_counts'] or 'none'}")
    if "round_trip" in res:
        out.append(f"  standard workbook read back by the rule reader: {res['round_trip']['lines']} lines, "
                   f"{res['round_trip']['lost']} lost or changed")
    if lay["dropped"]:
        out.append(f"  layout answers dropped: {len(lay['dropped'])}")
        out += [f"    - {d['where']}: {d['reason']}" for d in lay["dropped"]]
    out += [f"    ~ corrected {d['where']}: {d['reason']}" for d in lay["corrections"]]
    if "filing" in res:
        f = res["filing"]
        out.append("  against the accepted filing (figures read / found in it):")
        for who in ("rules", "layout", "layout_as_written"):
            out.append(f"    statements {who:<18}" + "  ".join(
                f"{s} {t['found']}/{t['read']}" for s, t in f["statements"][who].items()))
        for who in ("rules", "layout"):
            for key, t in f["notes"][who].items():
                out.append(f"    notes {who:<7}{key:<24} read {t['found']}/{t['read']} in filing; "
                           f"filed facts covered {t['covered']}/{t['filed_facts']} (x{t['scale']})")
    return "\n".join(out)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", required=True, help="folder for answers, results and exports")
    ap.add_argument("--live", action="store_true", help="ask the model for prompts not saved yet")
    ap.add_argument("--only", help="one workbook by name")
    ap.add_argument("--max-calls", type=int, default=10, help="API calls this run may spend")
    ap.add_argument("--list", action="store_true", help="list the workbooks and stop")
    a = ap.parse_args(argv)
    os.makedirs(a.out, exist_ok=True)
    if a.live:
        from dotenv import load_dotenv
        load_dotenv(os.path.join(REPO, ".env"), override=True)
        if not os.environ.get(KEY):
            raise SystemExit(f"--live needs {KEY} in .env")
    rec = Recorder(os.path.join(a.out, "answers"), a.live, a.max_calls)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")               # openpyxl style chatter
        books = [b for b in workbooks() if a.only in (None, b["name"])]
        if a.list:
            print("\n".join(f"{b['name']}: accepted filing {'yes' if b['accepted_xml'] else 'no'}"
                            for b in books))
            return 0
        for cfg in books:
            res = measure(cfg, rec)
            with open(os.path.join(a.out, f"{cfg['name']}.json"), "w", encoding="utf-8") as f:
                json.dump(res, f, indent=1, default=str)
            print(report(res) + "\n")
    print(f"API calls spent this run: {rec.calls}; tokens in/out over all prompts "
          f"(saved answers included) {rec.tokens_in}/{rec.tokens_out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
