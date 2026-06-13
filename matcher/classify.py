"""
Constrained classifier — stage 2 of the matcher.

The LLM's ONLY job is to pick the best element from the candidate list
retrieval already produced, BY INDEX, or decline (null). It never emits an
element name as free text, so it cannot introduce a concept retrieval
didn't surface (Guardrails 1 & 3). We map the returned integer back to
candidates[index].element ourselves — any element-shaped text the model
writes is ignored.

Robustness (Guardrail 3): temperature 0, strict JSON parse, retries capped
at 2; an unparseable response, a non-integer choice, or an out-of-range
index all fail closed to a red flag (element=None) rather than guessing.

The module imports with no Anthropic SDK and no API key present: the client
is created lazily on first real call, and tests inject a `decide_fn` seam
(prompt -> raw model text) so the whole pipeline is exercisable offline.
"""

import re
import json
import hashlib
from dataclasses import dataclass

# Matcher classification model + decoding params (HANDOFF Section 3 stack).
DEFAULT_MODEL = "claude-sonnet-4-6"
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
                 model: str = DEFAULT_MODEL,
                 max_retries: int = DEFAULT_MAX_RETRIES):
        """
        client    : an Anthropic client (optional; created lazily if needed)
        decide_fn : test/offline seam — callable(prompt:str) -> raw text.
                    When given, the real API is never touched.
        """
        self._client = client
        self._decide_fn = decide_fn
        self.model = model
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
    def _invoke(self, prompt: str) -> str:
        if self._decide_fn is not None:
            return self._decide_fn(prompt)
        return self._invoke_api(prompt)

    def _invoke_api(self, prompt: str) -> str:
        if self._client is None:
            import anthropic  # lazy: module imports without the SDK installed
            self._client = anthropic.Anthropic()
        msg = self._client.messages.create(
            model=self.model,
            max_tokens=_MAX_TOKENS,
            temperature=0,
            system=_SYSTEM,
            messages=[{"role": "user", "content": prompt}],
        )
        # concatenate any text blocks
        parts = []
        for block in getattr(msg, "content", []) or []:
            text = getattr(block, "text", None)
            if text:
                parts.append(text)
        return "".join(parts)

    # ---- parsing -------------------------------------------------------
    @staticmethod
    def _parse_choice(raw: str, n: int):
        """Return (index|None_for_decline, ok). ok=False means unparseable or
        out of range — caller retries / fails closed. A valid decline is
        (None, True)."""
        if raw is None:
            return None, False
        text = raw.strip()
        # tolerate ```json fences / surrounding prose: grab the first {...}
        m = re.search(r"\{.*?\}", text, re.DOTALL)
        if not m:
            return None, False
        try:
            obj = json.loads(m.group(0))
        except (ValueError, TypeError):
            return None, False
        if not isinstance(obj, dict) or "choice" not in obj:
            return None, False
        choice = obj["choice"]
        if choice is None:
            return None, True                      # explicit decline
        # bool is an int subclass — reject it explicitly
        if isinstance(choice, bool) or not isinstance(choice, int):
            return None, False                     # name/string/float -> invalid
        if 0 <= choice < n:
            return choice, True
        return None, False                         # out-of-range / hallucinated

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
            raw = self._invoke(prompt)
            idx, ok = self._parse_choice(raw, n)
            if ok:
                if idx is None:
                    return ClassifyResult(None, None, "none", self.model,
                                          phash, attempts, raw)
                # element comes ONLY from the candidate list — never the text
                return ClassifyResult(candidates[idx].element, idx, "chosen",
                                      self.model, phash, attempts, raw)
        return ClassifyResult(None, None, "parse_failed", self.model,
                              phash, attempts, raw)
