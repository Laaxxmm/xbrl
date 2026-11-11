"""
What this year's reports say — extraction/reports.py run once per set of
uploaded documents, off the request thread, and kept in the filing folder.

Follows app/reading.py: a status record with a run token, one writer at a
time, a "running" that outlived its process is failed, restarts by hand are
limited. The record belongs to exactly these documents (their hashes), this
financial year end and whether the AI was on; any other set is no record.
Without an API key the pass still runs, by pattern only (reports.by_pattern).

Nothing here files anything: offer() hands app/services the values with
their source lines, to be QUOTED beside the boxes and accepted one by one or
with the page's one button — the same plumbing as last year's filing.

    report_reading.json  {key, run, status, error, started_at, finished_at,
                          pid, restarts, mode, sheet, notes, lines, ids,
                          result: reports.assign() / by_pattern()}
"""

import os
import json
import time
import uuid
import hashlib
import logging
import datetime
import threading
from collections import Counter

from app.reading import _read, _write, _alive, RESTART_WAIT, RESTART_MAX
from extraction import reports

FILE = "report_reading.json"
SLOTS = ("directors_report", "auditors_report", "financials")
RUNNING_TIMEOUT = reports._TIMEOUT + 120
SIGNING_DAYS = 400                # a year's reports are signed within this of its end
_LOG = logging.getLogger(__name__)
_LOCK = threading.Lock()
_HASHES = {}

# How the reports answer each profile field (field names of
# data/profile_fields.json; the input kind, the options and the format of each
# come from the taxonomy through services._entity_sections). A field not
# listed is never read from a report: addresses, PANs, amounts, the auditor's
# category. "alone": may be offered without the AI when it is the only one.
_HOW = {
    "directors": {
        "name": {},
        "designation": {"printed": True},
        "din": {"near": "name"},
        "date_signing_board_report": {"docs": ("directors_report",), "alone": True},
        "date_signing_fs": {"docs": ("financials",), "alone": True}},
    "auditors": {
        "name_of_audit_firm": {},
        "name_signing": {},
        "frn": {"kind": "FRN", "near": "name_of_audit_firm", "alone": True},
        "membership_no": {"kind": "MEMBERSHIP", "near": "name_signing", "alone": True},
        "date_signing_audit_report": {"docs": ("auditors_report",), "even": True, "alone": True},
        "date_signing_bs": {"docs": ("financials",), "alone": True}},
}


def id_fields(source) -> list:
    """The fields of a section that identify its rows beyond the taxonomy's
    own formats (a firm registration number, a membership number)."""
    return [f for f, how in _HOW.get(source, {}).items() if how.get("kind")]


def spec_for(db, fy_end: datetime.date) -> dict:
    """reports.assign()'s spec, built from the fields the profile can hold."""
    from app import services
    cfg = services._fields_cfg()
    label = lambda el: next((l["label"] for l in db.labels(el)
                             if l["role"] == "label" and l["lang"] == "en"), el)
    sections, facets = [], {}
    for ent in services._entity_sections(db, cfg, "company_entities"):
        fields = []
        for f in ent["fields"]:
            how = _HOW.get(ent["source"], {}).get(f["field"])
            if how is None:
                continue
            ask = {"select": "option", "date": "date"}.get(
                f["kind"], "id" if f["patterns"] or f["length"] or how.get("kind") else "line")
            field = {"field": f["field"], "label": f["label"], "ask": ask, **how}
            if ask == "option":
                field["options"] = f["options"]
            if ask == "id" and (f["patterns"] or f["length"]):
                field["check"] = lambda raw, f=f: services._clean_company_value(f, raw)[0]
                facets.setdefault(f["field"].upper(), f["patterns"])
            fields.append(field)
        sections.append({"source": ent["source"], "title": ent["title"], "fields": fields})
    pan = next((f["patterns"] for ent in services._entity_sections(db, cfg, "company_entities")
                for f in ent["fields"] if f["field"] == "pan"), [])
    caro = cfg.get("caro_disclosures")
    return {
        "sections": sections,
        "dates": [{"element": m["element"], "label": label(m["element"])}
                  for m in cfg.get("disclosures", [])
                  if db.element(m["element"])["data_type"] == "dateItemType"],
        "caro": caro and {"clauses": [{"element": c["element"], "label": label(c["element"])}
                                      for c in caro["clauses"]],
                          "options": services._caro_options(db, caro["axis"])},
        "window": ((fy_end + datetime.timedelta(days=1)).isoformat(),
                   (fy_end + datetime.timedelta(days=SIGNING_DAYS)).isoformat()),
        "facets": {"DIN": facets.get("DIN", []), "PAN": pan},
    }


def _sha(path) -> str:
    st = os.stat(path)
    k = (os.path.abspath(path), st.st_mtime_ns, st.st_size)
    if k not in _HASHES:
        if len(_HASHES) > 16:
            _HASHES.clear()
        with open(path, "rb") as fh:
            _HASHES[k] = hashlib.sha256(fh.read()).hexdigest()
    return _HASHES[k]


def key_for(paths: dict, fy_end, ai: bool) -> str:
    """Identity of a reading: these documents' bytes, this year end, AI or not.
    None when no document is on file."""
    docs = [(s, _sha(paths[s])) for s in SLOTS if paths.get(s)]
    if not docs:
        return None
    return hashlib.sha256(json.dumps([docs, str(fy_end), bool(ai)]).encode()).hexdigest()


def status(filing_dir, key) -> dict:
    """{"state": none | running | ok | failed, "error", "restarts",
    "retry_in", "mode"} for the reading with this key (reading.status's rules)."""
    rec = _read(filing_dir, FILE) if key else None
    if not rec or rec.get("key") != key:
        return {"state": "none", "error": None, "restarts": 0, "retry_in": 0}
    state, restarts = rec.get("status"), int(rec.get("restarts") or 0)
    since = time.time() - float(rec.get("finished_at") or rec.get("started_at") or 0)
    failed = {"state": "failed", "restarts": restarts,
              "retry_in": max(0, int(RESTART_WAIT - since + 0.999))}
    if state == "running":
        age = time.time() - float(rec.get("started_at") or 0)
        if age > RUNNING_TIMEOUT or not _alive(rec.get("pid")):
            return {**failed, "error": "the read was interrupted before it finished"}
        return {"state": "running", "error": None, "restarts": restarts, "retry_in": 0}
    if state == "ok":
        return {"state": "ok", "error": None, "restarts": restarts, "retry_in": 0,
                "mode": rec.get("mode"), "notes": rec.get("notes") or []}
    return {**failed, "error": rec.get("error") or "no reason recorded"}


def _other_year(lines, tokens, fy_end):
    """The year end a document is written for, when it is not this one's: the
    most-printed date falling on the year-end day and month. None when it is
    this year's, or the document prints no year-end date at all."""
    ends = Counter(t.value for t in tokens if t.kind == "DATE"
                   and t.value[5:] == fy_end.isoformat()[5:])
    if not ends or ends[fy_end.isoformat()] >= max(ends.values()):
        return None
    return datetime.date.fromisoformat(ends.most_common(1)[0][0])


def read(paths: dict, spec: dict, fy_end, *, sheet=None, decide_fn=None, ai=False) -> dict:
    """The pass itself (synchronous): the record's content."""
    lines, notes = [], []
    for slot in SLOTS[:2]:
        if not paths.get(slot):
            continue
        ls = reports.read_docx(paths[slot], slot)
        other = _other_year(ls, reports.find_tokens(ls, spec["facets"]), fy_end)
        if other:                          # last year's report left on file: take nothing
            notes.append(f"The {reports.DOCS[slot].lower()} on file is for the year ending "
                         f"{other:%d %b %Y}, not this year ({fy_end:%d %b %Y}) — nothing "
                         "was taken from it.")
            continue
        lines += ls
    if paths.get("financials") and sheet:
        lines += reports.read_signoff(paths["financials"], sheet)
    tokens = reports.find_tokens(lines, spec["facets"])
    units = reports.caro_units(lines)
    if not lines:
        result = reports.by_pattern(lines, tokens, spec)
    elif ai:
        result = reports.assign(lines, tokens, units, spec, decide_fn=decide_fn)
    else:
        result = reports.by_pattern(lines, tokens, spec)
    return {"status": result["status"], "error": result.get("error"), "result": result,
            "mode": result.get("mode"), "sheet": sheet, "notes": notes,
            "lines": reports.lines_to_json(lines),
            "ids": sorted({t.value for t in tokens if t.kind in reports.POINTABLE[:4]})}


def start(filing_dir, paths, spec, fy_end, *, sheet_fn=None, run=None, decide_fn=None,
          ai=False, by_hand=False) -> bool:
    """Begin the reading of these documents unless one is running or done
    (reading.start's rules; sheet_fn() names the balance-sheet sheet, called
    inside the pass). Returns whether a pass was started."""
    key = key_for(paths, fy_end, ai)
    if not key:
        return False
    with _LOCK:
        st = status(filing_dir, key)
        if st["state"] in ("running", "ok"):
            return False
        if by_hand and (st["restarts"] >= RESTART_MAX
                        or (st["state"] == "failed" and st["retry_in"] > 0)):
            return False
        token = uuid.uuid4().hex
        _write(filing_dir, FILE, {"key": key, "run": token, "status": "running",
                                  "started_at": time.time(), "pid": os.getpid(),
                                  "restarts": st["restarts"] + (1 if by_hand else 0)})

    def job():
        try:
            done = read(paths, spec, fy_end, sheet=sheet_fn() if sheet_fn else None,
                        decide_fn=decide_fn, ai=ai)
        except Exception as exc:               # never "running" forever
            _LOG.exception("report reading crashed in %s", filing_dir)
            done = {"status": "failed", "error": type(exc).__name__, "result": None}
        with _LOCK:
            now = _read(filing_dir, FILE) or {}
            if now.get("run") != token:        # an abandoned pass never overwrites a newer one
                return
            _write(filing_dir, FILE, {**now, **done, "finished_at": time.time()})

    (run or (lambda j: threading.Thread(target=j, daemon=True, name="report-pass").start()))(job)
    return True


def offer(filing_dir, key, sheet_now=None):
    """What services may offer from the reading with this key, or None (no
    reading, running, failed): {"key", "mode", "rows": {source: [{"values",
    "sources"}]}, "defaults": {source: {"values", "sources", "match"}},
    "disclosures", "caro", "notes", "lines", "ids"}. sheet_now: the sheet the
    CS files the balance sheet from — when the sign-off was read from another
    sheet, nothing that came from the workbook is offered."""
    if not key or status(filing_dir, key)["state"] != "ok":
        return None
    rec = _read(filing_dir, FILE)
    res = rec.get("result") or {}
    stale = bool(sheet_now and rec.get("sheet") and sheet_now != rec["sheet"])

    def keep(values, sources):
        ok = {f for f in values if not (stale and (sources.get(f) or {}).get("doc") == "financials")}
        return {f: values[f] for f in ok}, {f: s for f, s in sources.items() if f in ok}

    rows = {}
    for source, found in (res.get("rows") or {}).items():
        rows[source] = [dict(zip(("values", "sources"), keep(r["values"], r["sources"])))
                        for r in found]
    defaults = {}
    for source, d in (res.get("defaults") or {}).items():
        values, sources = keep(d["values"], d["sources"])
        if values:
            defaults[source] = {"values": values, "sources": sources, "match": d["match"]}
    dated = {el: v for el, v in (res.get("disclosures") or {}).items()
             if not (stale and v["source"]["doc"] == "financials")}
    notes, caro = rec.get("notes") or [], res.get("caro") or {}
    if not (any(rows.values()) or defaults or dated or caro or notes):
        return None                        # nothing read: the pages are as they were
    return {"key": key, "mode": rec.get("mode"), "rows": rows, "defaults": defaults,
            "disclosures": dated, "caro": caro, "notes": notes,
            "lines": reports.lines_from_json(rec.get("lines") or []),
            "ids": set(rec.get("ids") or [])}


def cite(source) -> str:
    """A source as the CS reads it: "Directors' report, paragraph 41" /
    "Balance sheet sign-off, BS!C58"."""
    return f"{reports.DOCS[source['doc']]}, {source['where']}" if source else ""


def covers(documents, source) -> bool:
    """Was a document read in which this section's people would be named?"""
    docs = {l.doc for l in documents["lines"]}
    return bool(docs & {"financials", "auditors_report" if source == "auditors"
                        else "directors_report"})


def mentioned(documents, row: dict, ids: list, first: str) -> bool:
    """Does a row of last year's filing appear anywhere in this year's
    documents — by an identifier, else by its name as printed?"""
    if any(str(row.get(f) or "").upper() in documents["ids"] for f in ids if row.get(f)):
        return True
    return bool(row.get(first)) and bool(reports.mentions(documents["lines"], row[first]))
