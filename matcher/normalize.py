"""
Deterministic line-item label normalization.

Shared by the synonym table (phrase keys), the per-client mapping memory
(lookup keys), and retrieval (query building). It MUST be stable: the same
human label always maps to the same key, so a confirmed mapping keeps
matching across sessions and across minor punctuation/spacing differences
in how a CS types a line item.

Rules (all lossless-enough for matching, never for display):
  - lowercase
  - drop apostrophes entirely  ("shareholders' funds" -> "shareholders funds",
    "shareholder's" -> "shareholders") so possessives collapse together
  - "&" -> " and "
  - strip a leading note/enumeration marker  ("3.", "(a)", "iv)", "note 5 -")
  - every other non-alphanumeric char -> space
  - collapse runs of whitespace, strip ends
"""

import re
import unicodedata

# leading enumeration: "3.", "3)", "(a)", "a.", "iv)", "note 5", "note 5 -"
_LEADING_ENUM = re.compile(
    r"""^\s*
        (?:note\s+)?            # optional 'note' prefix
        \(?                     # optional opening paren
        (?:\d{1,3}|[ivxlcdm]{1,5}|[a-z])  # number / roman / single letter
        \)?[.):\-]*             # optional close paren and separators
        \s+                     # must be followed by space (so 'iva' isn't eaten)
    """,
    re.IGNORECASE | re.VERBOSE,
)

_APOSTROPHES = dict.fromkeys(map(ord, "'’‘ʼ`"), None)
_NON_ALNUM = re.compile(r"[^a-z0-9]+")
_WS = re.compile(r"\s+")


def normalize_label(text: str) -> str:
    """Normalize a financial-statement line-item label to a match key.

    Returns "" for empty/None input.
    """
    if not text:
        return ""
    # canonical unicode form, drop accents
    s = unicodedata.normalize("NFKD", str(text))
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = s.lower()
    s = s.translate(_APOSTROPHES)        # remove apostrophes (no space)
    s = s.replace("&", " and ")
    # strip one leading enumeration marker (run twice for "(a) (i)" style)
    for _ in range(2):
        new = _LEADING_ENUM.sub("", s)
        if new == s:
            break
        s = new
    s = _NON_ALNUM.sub(" ", s)
    s = _WS.sub(" ", s).strip()
    return s


def tokens(text: str) -> list:
    """Normalized whitespace-split tokens of a label (>=1 char kept)."""
    n = normalize_label(text)
    return n.split() if n else []
