"""
How the workbook was read — the layout pass (extraction/layout.py) kept per
filing, off the request thread, and what the wizard takes from it.

The rule-based readers stay the source of every filed statement figure. A
layout read is used for three things only: which sheet / unit to offer on the
Sheets step, verify()'s proof as questions for the CS, and the lines of the
generic notes. Whenever there is no layout for exactly this workbook — no API
key, the call failed, it is still running, a new workbook was uploaded —
every function here answers "nothing" and the wizard behaves as it did.

Files, in the filing folder (all dropped when a new workbook is uploaded):
    layout.json       {workbook_sha256, run, status: running|ok|failed, error,
                       started_at, finished_at, pid, layout: Layout.to_dict()}
    reading.json      {key, findings: [verify() finding + "id"]}
    reading_ack.json  {finding id: {by, at, code, message}}
"""

import os
import json
import time
import uuid
import hashlib
import logging
import threading

from extraction import layout_ai
from extraction.layout import (Layout, UNITS, proven_note_lines, read_layout, read_notes,
                               read_statements, verify)

LAYOUT_FILE, FINDINGS_FILE, ACK_FILE = "layout.json", "reading.json", "reading_ack.json"
FILES = (LAYOUT_FILE, FINDINGS_FILE, ACK_FILE)
# a pass makes at most _MAX_CALLS calls of _TIMEOUT seconds: past that the
# thread is gone (server restarted, process killed) and "running" is a lie
RUNNING_TIMEOUT = layout_ai._MAX_CALLS * layout_ai._TIMEOUT + 60
# a pass asked for by hand costs a model call each time: not while one runs,
# not straight after a failure, and only a few times for one workbook
RESTART_WAIT, RESTART_MAX = 60, 3
_LOG = logging.getLogger(__name__)
_HASHES = {}
_LOCK = threading.Lock()         # one writer of layout.json at a time (this process)


def workbook_hash(xlsx_path: str) -> str:
    """sha256 of the workbook's bytes (remembered per path + mtime + size)."""
    st = os.stat(xlsx_path)
    key = (os.path.abspath(xlsx_path), st.st_mtime_ns, st.st_size)
    if key not in _HASHES:
        with open(xlsx_path, "rb") as fh:
            _HASHES.clear()                       # one workbook at a time is plenty
            _HASHES[key] = hashlib.sha256(fh.read()).hexdigest()
    return _HASHES[key]


def _read(filing_dir, name):
    try:
        with open(os.path.join(filing_dir, name), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def _write(filing_dir, name, data):
    path = os.path.join(filing_dir, name)
    tmp = f"{path}.{uuid.uuid4().hex}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, default=str)
    os.replace(tmp, path)                         # a reader never sees half a file


def _alive(pid) -> bool:
    try:
        os.kill(int(pid), 0)
    except (ProcessLookupError, ValueError, TypeError):
        return False
    except OSError:                               # exists, not ours to signal
        return True
    return True


# ---- the pass ----------------------------------------------------------
def status(filing_dir, xlsx_path) -> dict:
    """{"state": none | running | ok | failed, "error", "restarts",
    "retry_in"} for THIS workbook. A record of another workbook is no
    record; a "running" whose process is gone or that is older than any pass
    can take is failed. restarts = passes asked for by hand so far;
    retry_in = seconds until a failed pass may be tried again."""
    rec = _read(filing_dir, LAYOUT_FILE) if xlsx_path else None
    if not rec or rec.get("workbook_sha256") != workbook_hash(xlsx_path):
        return {"state": "none", "error": None, "restarts": 0, "retry_in": 0}
    state, restarts = rec.get("status"), int(rec.get("restarts") or 0)
    since = time.time() - float(rec.get("finished_at") or rec.get("started_at") or 0)
    failed = {"state": "failed", "restarts": restarts,
              "retry_in": max(0, int(RESTART_WAIT - since + 0.999))}
    if state == "running":
        age = time.time() - float(rec.get("started_at") or 0)
        if age > RUNNING_TIMEOUT or not _alive(rec.get("pid")):
            return {**failed, "error": "the read was interrupted before it finished"}
        return {"state": "running", "error": None, "seconds": int(age),
                "restarts": restarts, "retry_in": 0}
    if state == "ok":
        return {"state": "ok", "error": None, "run": rec.get("run"),
                "restarts": restarts, "retry_in": 0}
    return {**failed, "error": rec.get("error") or "no reason recorded"}


def start(filing_dir, xlsx_path, *, run=None, decide_fn=None, by_hand=False) -> bool:
    """Begin the layout pass for this workbook unless one is running or done.
    run(job) runs it — a daemon thread by default; tests pass a synchronous
    runner. decide_fn is read_layout's offline seam. by_hand: asked for by
    the CS ("Try again" / "Read it") — refused within RESTART_WAIT seconds
    of a failure and after RESTART_MAX such passes for this workbook (each
    costs a model call; a new upload starts the count again). Returns
    whether a pass was started."""
    with _LOCK:
        st = status(filing_dir, xlsx_path)
        if st["state"] in ("running", "ok"):
            return False
        if by_hand and (st["restarts"] >= RESTART_MAX
                        or (st["state"] == "failed" and st["retry_in"] > 0)):
            return False
        sha, token = workbook_hash(xlsx_path), uuid.uuid4().hex
        _write(filing_dir, LAYOUT_FILE, {
            "workbook_sha256": sha, "run": token, "status": "running",
            "started_at": time.time(), "pid": os.getpid(),
            "restarts": st["restarts"] + (1 if by_hand else 0)})

    def job():
        try:
            layout = read_layout(xlsx_path, decide_fn=decide_fn)      # never raises
            done = {"status": layout.status, "error": layout.error, "layout": layout.to_dict()}
        except Exception as exc:                  # belt and braces: never "running" forever
            _LOG.exception("layout pass crashed for %s", xlsx_path)
            done = {"status": "failed", "error": type(exc).__name__, "layout": None}
        with _LOCK:                               # check the token and write as one step:
            now = _read(filing_dir, LAYOUT_FILE) or {}        # an abandoned pass never
            if now.get("run") != token:                       # overwrites a newer one
                return
            _write(filing_dir, LAYOUT_FILE, {**now, **done, "finished_at": time.time()})

    (run or (lambda j: threading.Thread(target=j, daemon=True, name="layout-pass").start()))(job)
    return True


def load_layout(filing_dir, xlsx_path):
    """The validated Layout of exactly this workbook, or None."""
    if not xlsx_path or status(filing_dir, xlsx_path)["state"] != "ok":
        return None
    try:
        return Layout.from_dict(_read(filing_dir, LAYOUT_FILE)["layout"])
    except Exception:                             # written by another version
        _LOG.exception("cached layout unreadable in %s", filing_dir)
        return None


# ---- job 1: which sheet, which unit ------------------------------------
_COPY = {"older_year_copy": "it holds an earlier year",
         "scaled_copy": "it is the same statement rewritten in another unit"}


def sheet_choices(layout, xlsx_path) -> dict:
    """What the layout read says about each statement, for the Sheets step:
    {"BS": {"sheet", "year", "unit", "unit_cell", "scale"}, ...,
     "copies": {sheet title: why it was not taken}}.
    scale is what the CELLS hold (1 when Excel only displays a scaled figure),
    or None when the unit is one the form does not offer / is not stated —
    a default for the CS to confirm, never applied here."""
    read = read_statements(xlsx_path, layout).meta.get("units", {})
    out = {"copies": {}}
    for reg in layout.statements:
        u = read.get(reg.kind) or {}
        out[reg.kind] = {
            "sheet": reg.sheet, "unit": reg.unit,
            "year": reg.years.get("cy") or reg.years.get("title"),
            "unit_cell": f"{reg.sheet}!{reg.unit_cell}" if reg.unit_cell else None,
            "scale": u.get("suggested_scale", UNITS.get(reg.unit)) if reg.unit != "unknown"
            else (1 if u.get("display_divisor", 1) > 1 else None)}
    for title, info in layout.sheets.items():
        if info.get("role") in _COPY:
            of = f" (a copy of “{info['copy_of']}”)" if info.get("copy_of") else ""
            out["copies"][title] = _COPY[info["role"]] + of
    return out


# ---- job 2: the proof --------------------------------------------------
def finding_id(f: dict) -> str:
    """A finding's identity: what it says about which cells. A finding that
    changes (another figure, another cell) is a new finding, asked again."""
    return hashlib.sha256(json.dumps([f["code"], f["message"], sorted(f.get("cells") or [])]
                                     ).encode("utf-8")).hexdigest()[:16]


def findings(filing_dir, xlsx_path, overrides=None):
    """verify()'s findings for the cached layout — arithmetic and
    cross-reading only, no model — each with its "id". Stored in
    reading.json and reused while the workbook, the layout run and the CS's
    sheet choice are the same. None when there is no layout to prove."""
    layout = load_layout(filing_dir, xlsx_path)
    if layout is None:
        return None
    key = hashlib.sha256(json.dumps(
        [workbook_hash(xlsx_path), status(filing_dir, xlsx_path).get("run"), overrides],
        sort_keys=True).encode("utf-8")).hexdigest()
    rec = _read(filing_dir, FINDINGS_FILE)
    if rec and rec.get("key") == key:
        return rec["findings"]
    try:
        found = verify(xlsx_path, layout, read_statements(xlsx_path, layout),
                       read_notes(xlsx_path, layout), overrides)
    except Exception:                             # the proof is an extra: never break a page
        _LOG.exception("reading proof failed for %s", xlsx_path)
        return None
    found = json.loads(json.dumps(found, default=str))
    for f in found:
        f["id"] = finding_id(f)
    _write(filing_dir, FINDINGS_FILE, {"key": key, "findings": found})
    return found


def acknowledged(filing_dir) -> dict:
    return _read(filing_dir, ACK_FILE) or {}


def acknowledge(filing_dir, ids, by, known: dict) -> int:
    """Record the CS's "seen — the workbook is right" for findings (by id)
    that are on the list now; returns how many were new."""
    acks, n = acknowledged(filing_dir), 0
    for fid in ids:
        if fid in known and fid not in acks:
            acks[fid] = {"by": by, "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                         "code": known[fid]["code"], "message": known[fid]["message"]}
            n += 1
    if n:
        _write(filing_dir, ACK_FILE, acks)
    return n


# ---- job 3: the lines of the generic notes -----------------------------
def note_lines(filing_dir, xlsx_path, overrides=None) -> dict:
    """{note title as printed: [NoteLine]} — the layout read's lines for the
    generic notes that may stand in for the rule reader's in the filing:
    only notes that pass extraction.layout.proven_note_lines (the title cell
    says that title, the lines end at and add up to the note's own total,
    and the proof — findings() for this workbook, layout run and sheet
    choice — ran and holds no doubt about the note). {} without a layout,
    without the proof, or when anything fails: the caller then reads the
    note with the rule reader, as before."""
    layout = load_layout(filing_dir, xlsx_path)
    if layout is None:
        return {}
    try:
        return proven_note_lines(xlsx_path, layout, read_notes(xlsx_path, layout),
                                 findings(filing_dir, xlsx_path, overrides))
    except Exception:
        _LOG.exception("layout note lines failed for %s", xlsx_path)
        return {}
