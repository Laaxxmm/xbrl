"""
Synonym table — Indian-terminology retrieval aid for the matcher.

Real Indian financial statements say "Sundry Debtors", "Net Block", "PAT",
"CWIP" — the taxonomy says TradeReceivables, TangibleAssets,
ProfitLossForPeriod, CapitalWorkInProgress. FTS over standard labels alone
will not bridge that gap, so we seed a synonym table from the firm's
hand-curated legacy mapping file.

Critical guardrails (HANDOFF Section 6, CLAUDE.md rule 2):
  - This is a *retrieval aid only*. A synonym hit INJECTS its element into
    the candidate list; it never decides the mapping. Disambiguation is left
    to the classifier + computed confidence.
  - Every element named in the table MUST resolve in taxonomy.db. The seed
    builder drops legacy elements that don't, and the runtime loader
    re-validates and raises (fail closed) — a stale data file can never
    smuggle a non-existent element into the pipeline.
  - An entry may be scoped to one statement ("section": "CFS"). The same
    printed words can mean different elements on the balance sheet and in the
    cash flow, so a section-scoped entry overrides the phrase-wide one there
    and nowhere else.

Build (one-off, regenerate when legacy mappings change):
    python matcher/synonyms.py            # writes data/synonyms.json + report
"""

import os
import json
from collections import defaultdict

from matcher.normalize import normalize_label

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LEGACY_MAPPINGS = os.path.join(
    REPO_ROOT, "legacy", "xbrl_generator", "mappings", "element_mappings.json")
SYNONYMS_PATH = os.path.join(REPO_ROOT, "data", "synonyms.json")

# Corrections to the firm's legacy table, each validated against taxonomy.db at
# build time. `section` scopes an entry to one statement (None = any).
#
# The legacy file mapped BOTH cash phrases to the aggregate
# CashAndBankBalances. The accepted filings (Syeds / HPL / Skynet) file the
# balance-sheet line under CashAndBankBalances but the CASH-FLOW closing
# balance under CashAndCashEquivalents, and the "cash in hand" line under
# CashOnHand — the same words mean different elements in different statements.
CURATED = [
    ("cash in hand", "CashOnHand", None),
    ("cash and cash equivalents", "CashAndCashEquivalents", "CFS"),
    # the standard cash-flow opening/closing rows. FTS corrupts "at the end
    # of year" into an unclaimed-deposits element, so the firm's table names
    # the element explicitly (the same words, singular or plural, either
    # statement phrasing).
    ("cash and cash equivalent at the beginning of year",
     "CashAndCashEquivalents", "CFS"),
    ("cash and cash equivalents at the beginning of the year",
     "CashAndCashEquivalents", "CFS"),
    ("cash and cash equivalents at the beginning of period",
     "CashAndCashEquivalents", "CFS"),
    ("cash and cash equivalent at the end of year",
     "CashAndCashEquivalents", "CFS"),
    ("cash and cash equivalents at the end of the year",
     "CashAndCashEquivalents", "CFS"),
    ("cash and cash equivalents at the end of period",
     "CashAndCashEquivalents", "CFS"),
]

SECTIONS = {None, "BS", "PL", "CFS"}


def build_seed(legacy_path: str, db) -> dict:
    """Read the firm's legacy element_mappings.json and turn its label
    patterns into DB-validated (phrase -> element) synonyms.

    Returns {"synonyms": [...], "dropped": [...]} where dropped lists legacy
    element names that do NOT resolve in taxonomy.db (a finding in itself —
    these were wrong/renamed mappings the static file carried silently).
    """
    with open(legacy_path, "r", encoding="utf-8") as f:
        raw = json.load(f)

    seen = set()
    synonyms = []
    dropped = set()
    for m in raw.get("mappings", []):
        element = m.get("element")
        if not element:
            continue
        if db.element(element) is None:
            dropped.add(element)
            continue
        for pattern in m.get("patterns", []):
            phrase = normalize_label(pattern)
            if not phrase:
                continue
            # skip a phrase that is just the element's own standard label
            # tokens in disguise? no — keep; FTS handles standard labels,
            # synonyms add the *non-standard* variants. dedupe (phrase,element).
            key = (phrase, element)
            if key in seen:
                continue
            seen.add(key)
            synonyms.append(
                {"phrase": phrase, "element": element, "source": "legacy_curated"})

    synonyms.sort(key=lambda e: (e["phrase"], e["element"]))
    # curated corrections: a phrase-wide entry REPLACES the legacy target; a
    # section-scoped one only overrides inside that statement, so the generic
    # legacy mapping still serves the others
    whole = {p for p, _, sec in CURATED if sec is None}
    synonyms = [s for s in synonyms if s["phrase"] not in whole]
    for phrase, element, section in sorted(CURATED,
                                           key=lambda c: (c[0], c[2] or "")):
        if db.element(element) is None:
            raise LookupError(f"curated synonym target {element!r} is absent "
                              "from taxonomy.db")
        if section not in SECTIONS:
            raise LookupError(f"curated synonym section {section!r} for "
                              f"{phrase!r} is not one of {sorted(map(str, SECTIONS))}")
        entry = {"phrase": phrase, "element": element, "source": "curated"}
        if section:
            entry["section"] = section
        synonyms.append(entry)
    synonyms.sort(key=lambda e: (e["phrase"], e.get("section") or "",
                                 e["element"]))
    return {"synonyms": synonyms, "dropped": sorted(dropped)}


class SynonymTable:
    """Runtime synonym lookup. Construct via load() so DB validation runs."""

    def __init__(self, entries):
        # phrase -> [(element, section or None)]
        self._map = defaultdict(list)
        for e in entries:
            self._map[e["phrase"]].append((e["element"], e.get("section")))

    @classmethod
    def load(cls, path: str, db) -> "SynonymTable":
        """Load the synonym data file and fail closed if any element in it
        no longer resolves in taxonomy.db, or a section is unknown."""
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        entries = data.get("synonyms", [])
        bad = sorted({e["element"] for e in entries
                      if db.element(e["element"]) is None})
        if bad:
            raise LookupError(
                f"synonyms.json names elements absent from taxonomy.db: {bad}. "
                "Rebuild with `python matcher/synonyms.py`.")
        bad_sec = sorted({e["section"] for e in entries
                          if e.get("section") not in SECTIONS})
        if bad_sec:
            raise LookupError(f"synonyms.json names unknown statements: {bad_sec}")
        return cls(entries)

    @classmethod
    def empty(cls) -> "SynonymTable":
        return cls([])

    def expand(self, label: str, section: str = None) -> set:
        """Element names whose synonym phrase exactly matches the normalized
        label, for this statement. A section-scoped entry (the same words
        meaning different elements in the balance sheet and the cash flow)
        wins over the phrase-wide one; with no section, only the phrase-wide
        entries apply. May be empty, or contain several (an ambiguous phrase
        the classifier must disambiguate)."""
        matches = self._map.get(normalize_label(label), [])
        scoped = {el for el, sec in matches if section and sec == section}
        if scoped:
            return scoped
        return {el for el, sec in matches if sec is None}

    def __len__(self):
        return sum(len(v) for v in self._map.values())

    @property
    def phrase_count(self):
        return len(self._map)


def _main():
    import sys
    sys.path.insert(0, REPO_ROOT)
    from taxonomy_index.query import TaxonomyDB

    db_path = os.path.join(REPO_ROOT, "data", "taxonomy.db")
    db = TaxonomyDB(db_path)
    seed = build_seed(LEGACY_MAPPINGS, db)
    out = {
        "version": "1.0",
        "taxonomy": "C&I Taxonomy 2016",
        "source": ("seeded from legacy/xbrl_generator/mappings/"
                   "element_mappings.json (firm-curated), every element "
                   "validated against data/taxonomy.db"),
        "synonyms": seed["synonyms"],
        "_dropped_legacy_elements": seed["dropped"],
    }
    os.makedirs(os.path.dirname(SYNONYMS_PATH), exist_ok=True)
    with open(SYNONYMS_PATH, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=2, ensure_ascii=False)
        f.write("\n")
    print(f"wrote {SYNONYMS_PATH}")
    print(f"  synonyms: {len(seed['synonyms'])} "
          f"phrase->element pairs over "
          f"{len({s['phrase'] for s in seed['synonyms']})} phrases")
    if seed["dropped"]:
        print(f"  DROPPED {len(seed['dropped'])} legacy elements not in "
              f"taxonomy.db (wrong/renamed in the static file):")
        for el in seed["dropped"]:
            print(f"    - {el}")


if __name__ == "__main__":
    _main()
