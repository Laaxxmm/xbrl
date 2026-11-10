"""
Whole-statement matcher — one model call maps every row of a statement.

The model sees the statement title, each row's caption with its printed
heading (and balance-sheet side), and a numbered list of the statement's own
element family. It answers ONLY through a tool call carrying, per row, an
INDEX into that list or null. We map index -> element ourselves, so no model
text can introduce an element (CLAUDE.md rule 3); anything that isn't a valid
in-range integer for a known row fails closed to None for that row.

Labels only (rule 5): no figures, no company name, no CIN — the signature has
no place to pass one. Measured 10 Nov 2026 against MCA-accepted filings (121
lines, three clients): claude-fable-5-2 119, claude-sonnet-4-6 118, versus
about 75-80% for the one-caption-at-a-time matcher. The system prompt, row
format and candidate format are that experiment's; change them only with a
re-measurement.

Never raises: an API error, a missing tool call or a malformed answer returns
status "failed" with every row None, for the caller to fall back on.
"""

import os
import re
import json
import hashlib
import logging
from dataclasses import dataclass
from typing import Optional

STATEMENT_MODEL = "claude-fable-5-2"      # default; env XBRL_MATCHER_MODEL overrides
_TIMEOUT = 90.0                           # one call per statement, bounded;
                                          # no SDK retry: three statements run
                                          # in one web request
# a figure inside a caption: 3+ digits, or digits joined by , or .
_FIGURE = re.compile(r"\d[\d,.]*\d{2,}|\d{3,}|\d+[,.]\d+")
# ponytail: one call per statement, no chunking. An answer costs ~15 output
# tokens a row, so 8000 covers ~500 rows; a longer statement comes back
# truncated -> status "failed" (fail closed). Split rows into chunks then.
_MAX_TOKENS = 8000

_SYSTEM = (
    "You are an Indian Company Secretary tagging a Schedule III financial statement to the MCA "
    "C&I (Indian GAAP) XBRL taxonomy. For each numbered row choose the ONE element, by its index "
    "in the candidate list, that the row's figure is filed under — or null when no candidate is "
    "right. Use the row's heading and its neighbours to decide: a sub-line belongs under its "
    "heading; a cash-flow row is a movement or adjustment, never a balance. Each row takes the "
    "most specific correct element. Answer only by calling map_rows, one entry per row.")

_TOOL = {
    "name": "map_rows",
    "description": "Record the chosen candidate index for every row.",
    "input_schema": {"type": "object", "properties": {"choices": {
        "type": "array", "items": {
            "type": "object",
            "properties": {"row": {"type": "integer"},
                           "choice": {"type": ["integer", "null"]}},
            "required": ["row", "choice"]}}}, "required": ["choices"]},
}


@dataclass
class StatementRow:
    index: int                      # caller's row id, returned unchanged
    label: str                      # caption as printed
    heading: Optional[str] = None   # nearest printed heading above the row
    side: Optional[str] = None      # balance sheet only: "liabilities" | "assets"


@dataclass
class StatementMapResult:
    choices: dict                   # {row index: element local name or None}
    status: str                     # ok | failed | no_candidates | no_rows
    model: str                      # the model that decided
    prompt_hash: str                # sha256(model + "\n" + prompt) — audit trail
    error: Optional[str] = None     # short reason when failed (never a key)


def _is_index(v, n) -> bool:
    # bool is an int subclass — reject it explicitly
    return isinstance(v, int) and not isinstance(v, bool) and 0 <= v < n


def _render(db, title: str, rows: list, cands: list) -> str:
    # captions and headings only (rule 5): a figure written inside one
    # ("10,000 equity shares of Rs. 10 each") is masked before it leaves
    one_line = lambda s: _FIGURE.sub("#", " ".join(str(s).split()))
    lines = [f"Statement: {one_line(title)}", "", "Candidates:"]
    for i, name in enumerate(cands):
        label = next((l["label"] for l in db.labels(name)
                      if l["role"] == "label" and l["lang"] == "en"), name)
        balance = db.element(name).get("balance")
        lines.append(f"[{i}] {name} — {label}" + (f" ({balance})" if balance else ""))
    lines += ["", "Rows (in statement order):"]
    for n, r in enumerate(rows):        # numbered by position, not caller's id
        lines.append(f"row {n}: " + (f"[{one_line(r.side)}] " if r.side else "")
                     + (f"under '{one_line(r.heading)}' — " if r.heading else "")
                     + one_line(r.label))
    return "\n".join(lines)


def _ask(client, model: str, prompt: str) -> dict:
    """The model's tool input, merged over every map_rows call it made."""
    if client is None:
        import anthropic                # lazy: module imports without the SDK
        client = anthropic.Anthropic(timeout=_TIMEOUT, max_retries=0)
    # newer models reject forced tool_choice and temperature: tool_choice auto,
    # and the system prompt says to answer only through the tool
    msg = client.messages.create(
        model=model, max_tokens=_MAX_TOKENS, system=_SYSTEM, tools=[_TOOL],
        tool_choice={"type": "auto"}, messages=[{"role": "user", "content": prompt}])
    if getattr(msg, "stop_reason", None) == "max_tokens":
        raise ValueError("answer truncated at max_tokens")
    calls = [b.input for b in getattr(msg, "content", None) or []
             if getattr(b, "type", None) == "tool_use" and isinstance(b.input, dict)]
    if not calls:
        raise ValueError("no tool call")
    return {"choices": [c for inp in calls for c in inp.get("choices") or []]}


def _picks(out, n_rows: int, n_cands: int) -> dict:
    """{row position: candidate position or None}. A row keeps an answer only
    if every entry the model gave for it agrees; unknown rows are ignored."""
    if isinstance(out, str):
        out = json.loads(out)
    if not isinstance(out, dict) or not isinstance(out.get("choices"), list):
        raise ValueError("malformed answer")
    picks, conflicted = {}, set()
    for c in out["choices"]:
        if not isinstance(c, dict) or not _is_index(c.get("row"), n_rows):
            continue
        row, pick = c["row"], c.get("choice")
        pick = pick if _is_index(pick, n_cands) else None
        if row in picks and picks[row] != pick:
            conflicted.add(row)
        picks[row] = pick
    return {r: p for r, p in picks.items() if r not in conflicted}


def map_statement(db, section: str, title: str, rows: list, candidates: list, *,
                  model: str = None, client=None, decide_fn=None) -> StatementMapResult:
    """Map every row of one statement in a single model call.

    candidates : element local names, already restricted to the statement's
                 family by the caller. Names not in taxonomy.db are dropped.
    decide_fn  : offline/test seam — callable(prompt) -> the tool input
                 ({"choices": [{"row": int, "choice": int|None}, ...]}) as a
                 dict or JSON string. When given, the API is never touched.
    client     : an Anthropic client (optional; created lazily otherwise).
    """
    model = model or os.environ.get("XBRL_MATCHER_MODEL") or STATEMENT_MODEL
    rows = list(rows or [])
    choices = {r.index: None for r in rows}
    # sorted + de-duplicated: the same inputs always render the same prompt
    cands = sorted(e for e in set(candidates or []) if db.element(e))
    prompt = _render(db, title or section, rows, cands) if rows and cands else ""
    result = lambda status, error=None: StatementMapResult(
        choices, status, model,
        hashlib.sha256((model + "\n" + prompt).encode("utf-8")).hexdigest(), error)
    if not rows:
        return result("no_rows")
    if not cands:
        return result("no_candidates")
    try:
        out = decide_fn(prompt) if decide_fn is not None else _ask(client, model, prompt)
        picks = _picks(out, len(rows), len(cands))
    except Exception as e:              # timeout / rate limit / bad answer:
        error = " ".join(str(x) for x in (                # never crash a filing
            type(e).__name__, getattr(e, "status_code", ""), str(e)[:200]) if x != "")
        logging.getLogger(__name__).warning(
            "AI statement matcher failed for %s (%s) — no rows mapped", section, error)
        return result("failed", error)
    for n, r in enumerate(rows):
        # the element comes ONLY from the candidate list — never the model's text
        choices[r.index] = cands[picks[n]] if picks.get(n) is not None else None
    return result("ok")
