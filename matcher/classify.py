"""
Constrained classifier — stage 2 of the matcher.

The LLM's ONLY job is to pick the best element from the candidate list
retrieval already produced, BY INDEX, or decline (null). It never emits an
element name as free text, so it cannot introduce a concept retrieval
didn't surface (Guardrails 1 & 3). We map the returned integer back to
candidates[index].element ourselves — any element-shaped text the model
writes is ignored.

Robustness (Guardrail 3): the live API call uses FORCED tool-use with a
JSON-schema-constrained tool whose only input is an index (0..n-1) or null,
so the model cannot return prose, a name, or anything off-task, and the index
is range-checked by the schema itself. Temperature 0; retries capped at 2; a
missing tool call, a non-integer choice, or an out-of-range index all fail
closed to a red flag (element=None). Models that refuse forced tool_choice
(and temperature) are asked to call the same tool with tool_choice auto; any
text they write is ignored — only a tool call with a valid index counts. The offline decide_fn seam keeps a
lenient text parser for tests / no-API runs.

The module imports with no Anthropic SDK and no API key present: the client
is created lazily on first real call, and tests inject a `decide_fn` seam
(prompt -> raw model text) so the whole pipeline is exercisable offline.
"""

import os
import re
import json
import hashlib
import logging
from dataclasses import dataclass

# Matcher classification model + decoding params (HANDOFF Section 3 stack).
# Override with XBRL_MATCHER_MODEL in .env. Measured 3 Oct 2026 on 108 lines
# with accepted-filing ground truth: sonnet-4-6 87, opus-4-6 88 (1.8x
# slower), opus-5-5 82 — all greens right; offline top-1 79.
DEFAULT_MODEL = "claude-sonnet-4-6"
# provenance label when no model decided (no API key, or the circuit breaker
# fell back to retrieval #1) — the audit trail must never credit the AI
OFFLINE_MODEL = "offline-top1"
DEFAULT_MAX_RETRIES = 2
_MAX_TOKENS = 64

_SYSTEM = (
    "You map one financial-statement line item to exactly one XBRL taxonomy "
    "element chosen from a fixed, numbered candidate list — or you decline. "
    "Rules: choose by INDEX only; never invent or rename an element; if no "
    "candidate is a correct match, decline. Respond with JSON only."
)


@dataclass
class ClassifyResult:
    element: str            # chosen candidate's element name, or None
    index: int              # chosen index, or None
    status: str             # chosen | none | parse_failed | no_candidates
    model: str
    prompt_hash: str        # sha256(model + prompt) — stored in audit trail
    attempts: int
    raw: str                # last raw model text (audit/debug), or None

    @property
    def chose(self) -> bool:
        return self.status == "chosen"


class Classifier:
    def __init__(self, client=None, decide_fn=None,
                 model: str = None,
                 max_retries: int = DEFAULT_MAX_RETRIES):
        """
        client    : an Anthropic client (optional; created lazily if needed)
        decide_fn : test/offline seam — callable(prompt:str) -> raw text.
                    When given, the real API is never touched.
        """
        self._client = client
        self._decide_fn = decide_fn
        self.model = model or os.environ.get("XBRL_MATCHER_MODEL") or DEFAULT_MODEL
        self.max_retries = max_retries

    # ---- prompt --------------------------------------------------------
    def _render(self, label: str, candidates: list) -> str:
        lines = [f"Line item: {label}", "", "Candidates:"]
        for i, c in enumerate(candidates):
            bits = []
            if getattr(c, "standard_label", ""):
                bits.append(f'"{c.standard_label}"')
            meta = "/".join(x for x in (c.period_type, c.balance) if x)
            if meta:
                bits.append(f"({meta})")
            lines.append(f"[{i}] {c.element} {' '.join(bits)}".rstrip())
        lines += [
            "",
            f'Return JSON only: {{"choice": <integer 0..{len(candidates) - 1} '
            'or null>}. Pick the single best element. If none is a correct '
            "match, use null.",
        ]
        return "\n".join(lines)

    def _prompt_hash(self, prompt: str) -> str:
        return hashlib.sha256(
            (self.model + "\n" + prompt).encode("utf-8")).hexdigest()

    # ---- model invocation ---------------------------------------------
    def _choice_tool(self, n: int) -> dict:
        """A single tool whose only input is an index (0..n-1) or null. With
        forced tool_choice the model CANNOT emit prose or any other shape, and
        the index is range-constrained by the JSON schema itself — the
        strongest form of 'never answer apart from the required work'."""
        return {
            "name": "select_element",
            "description": ("Record which candidate element best matches the "
                            "line item, by its index, or null if none fit."),
            "input_schema": {
                "type": "object",
                "properties": {"choice": {
                    "type": ["integer", "null"],
                    "minimum": 0, "maximum": max(n - 1, 0),
                    "description": f"Index 0..{n - 1} of the best candidate, "
                                   "or null if none is a correct match."}},
                "required": ["choice"],
                "additionalProperties": False,
            },
        }

    # consecutive API failures before the run drops to the offline top-1
    # matcher (same behaviour as no-key mode: retrieval #1, amber for review)
    _BREAKER_LIMIT = 3

    def _invoke(self, prompt: str, n: int):
        """Returns a dict (schema-enforced tool output from the API) or a str
        (the offline decide_fn seam, parsed leniently)."""
        self._fell_back = False
        if self._decide_fn is not None:
            return self._decide_fn(prompt)
        if getattr(self, "_api_dead", False):
            self._fell_back = True                 # provenance must say so
            return '{"choice": 0}'                 # circuit open: offline top-1
        try:
            out = self._invoke_api(prompt, n)
        except Exception as e:
            fails = getattr(self, "_api_fails", 0) + 1
            self._api_fails = fails
            if fails >= self._BREAKER_LIMIT:
                self._api_dead = True              # stop burning 40s per label
                # loud, once: an out-of-credit / revoked key / network outage
                # must not pass for "the AI chose amber" (re-run #5 live eval)
                logging.getLogger(__name__).warning(
                    "AI matcher unavailable after %d failed calls (%s %s: %s) — "
                    "falling back to search-only proposals", fails, type(e).__name__,
                    getattr(e, "status_code", ""), str(e)[:200])
            raise
        self._api_fails = 0
        return out

    def _invoke_api(self, prompt: str, n: int) -> dict:
        if self._client is None:
            import anthropic  # lazy: module imports without the SDK installed
            # bounded per-call: one hung/rate-limited call must stall a filing
            # by seconds, not minutes — on failure the caller falls back to
            # red/amber for the human (fail closed), so cutting off is safe
            self._client = anthropic.Anthropic(timeout=20.0, max_retries=1)
        tool = self._choice_tool(n)
        call = dict(model=self.model, max_tokens=_MAX_TOKENS, system=_SYSTEM,
                    tools=[tool], messages=[{"role": "user", "content": prompt}])
        msg = None
        if not getattr(self, "_auto_tool", False):
            try:
                msg = self._client.messages.create(
                    temperature=0,
                    tool_choice={"type": "tool", "name": tool["name"]}, **call)
            except Exception as e:
                # newer models refuse forced tool_choice / temperature: ask
                # them to call the same tool instead (index still validated)
                if not ("tool_choice" in str(e) or "temperature" in str(e)):
                    raise
                self._auto_tool = True
        if msg is None:
            call["messages"] = [{"role": "user", "content":
                                 prompt + f"\n\nAnswer only by calling {tool['name']}."}]
            msg = self._client.messages.create(tool_choice={"type": "auto"}, **call)
        for block in getattr(msg, "content", []) or []:
            if getattr(block, "type", None) == "tool_use":
                inp = getattr(block, "input", None)
                if isinstance(inp, dict):
                    return inp
        return {}                                  # no tool call -> fail closed

    # ---- parsing -------------------------------------------------------
    @staticmethod
    def _validate_choice(choice, n):
        """(index|None_for_decline, ok). Shared by the tool and text paths."""
        if choice is None:
            return None, True                      # explicit decline
        # bool is an int subclass — reject it explicitly
        if isinstance(choice, bool) or not isinstance(choice, int):
            return None, False                     # name/string/float -> invalid
        if 0 <= choice < n:
            return choice, True
        return None, False                         # out-of-range / hallucinated

    @classmethod
    def _parse_choice(cls, raw: str, n: int):
        """Lenient JSON parse for the offline decide_fn seam. ok=False means
        unparseable or out of range — caller retries / fails closed."""
        if raw is None:
            return None, False
        m = re.search(r"\{.*?\}", raw.strip(), re.DOTALL)
        if not m:
            return None, False
        try:
            obj = json.loads(m.group(0))
        except (ValueError, TypeError):
            return None, False
        if not isinstance(obj, dict) or "choice" not in obj:
            return None, False
        return cls._validate_choice(obj["choice"], n)

    # ---- main ----------------------------------------------------------
    def classify(self, label: str, candidates: list) -> ClassifyResult:
        if not candidates:
            return ClassifyResult(None, None, "no_candidates", self.model,
                                  self._prompt_hash(label), 0, None)
        prompt = self._render(label, candidates)
        phash = self._prompt_hash(prompt)
        n = len(candidates)
        raw = None
        attempts = 0
        for _ in range(self.max_retries + 1):
            attempts += 1
            try:
                out = self._invoke(prompt, n)
            except Exception:                      # timeout/rate-limit/network:
                out = ""                           # count as no decision (red
                continue                           # for the human), never crash
                                                   # the whole filing run
            if isinstance(out, dict):              # schema-enforced tool output
                raw = json.dumps(out)
                idx, ok = (self._validate_choice(out["choice"], n)
                           if "choice" in out else (None, False))
            else:                                  # offline text seam
                raw = out
                idx, ok = self._parse_choice(out, n)
            if ok:
                if idx is None:
                    return ClassifyResult(None, None, "none", self.model,
                                          phash, attempts, raw)
                # element comes ONLY from the candidate list — never the text
                decided_by = (OFFLINE_MODEL if getattr(self, "_fell_back", False)
                              else self.model)
                return ClassifyResult(candidates[idx].element, idx, "chosen",
                                      decided_by, phash, attempts, raw)
        return ClassifyResult(None, None, "parse_failed", self.model,
                              phash, attempts, raw)
