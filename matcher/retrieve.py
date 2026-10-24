"""
Constrained retrieval — stage 1 of the matcher.

Given a human line-item label, produce a ranked, bounded candidate list of
REAL taxonomy elements. This list is the ONLY thing the classifier may
choose from (Guardrail 1): nothing downstream can introduce an element that
retrieval did not surface.

Signals combined:
  - FTS5 over element names + labels (the index already CamelCase-splits
    element names, so "RevenueFromOperations" is searchable as words).
  - Query expansion: a synonym hit adds the target element's standard-label
    words to the FTS query, pulling in related concepts FTS alone would miss.
  - Synonym injection: a synonym hit also injects its element directly as a
    strong candidate, so acronyms/Indian terms ("CWIP", "Sundry Debtors")
    reach the list even when no label text matches.

Scoring: FTS uses -bm25 (higher = better; the #1-vs-#2 gap is meaningful and
feeds computed confidence). Synonym-backed candidates are lifted above the
FTS field but still compared by the real gap downstream; an exact synonym
phrase is listed first in the ORDER (the firm's table is explicit), never
given a score it didn't earn, so a synonym that FTS ranked lower stays amber.
Retrieval RANKS; it never decides — confidence.py and the classifier do.
"""

import os
from dataclasses import dataclass, asdict

from matcher.normalize import tokens
from matcher.synonyms import SynonymTable, SYNONYMS_PATH
from engine.facts import is_numeric

# tokens too generic to drive an FTS query (kept in the index, dropped from
# the query so "other income" doesn't match every element labelled "other").
_STOP = {"and", "or", "of", "the", "for", "to", "in", "on", "at", "by",
         "a", "an", "as", "is", "from", "with"}

# Synonyms aid RECALL, not confidence. A synonym hit (a) expands the FTS
# query with the target's label words and (b) guarantees the target is in the
# candidate list — but it never manufactures a score gap. Confidence comes
# from genuine FTS separation, so a synonym pointing at one of several
# near-equal concepts (e.g. "cash and cash equivalents" -> three cash
# concepts) stays amber for the human, instead of a confident wrong-green.


@dataclass
class Candidate:
    element: str          # clean local name (the tag)
    qname: str            # prefix:name
    namespace: str
    standard_label: str
    data_type: str
    period_type: str      # instant | duration
    balance: str          # debit | credit | None
    is_text_block: bool
    score: float          # higher = better
    source: str           # fts | synonym | fts+synonym

    def as_dict(self):
        return asdict(self)


class Retriever:
    def __init__(self, db, synonyms: SynonymTable = None):
        self.db = db
        self.synonyms = synonyms if synonyms is not None else SynonymTable.empty()

    @classmethod
    def from_db(cls, db, synonyms_path: str = SYNONYMS_PATH) -> "Retriever":
        syn = (SynonymTable.load(synonyms_path, db)
               if os.path.exists(synonyms_path) else SynonymTable.empty())
        return cls(db, syn)

    # ---- query building ------------------------------------------------
    def _query_terms(self, label: str, synonym_elements) -> list:
        terms = [t for t in tokens(label) if len(t) >= 2 and t not in _STOP]
        # expand with the standard-label words of each synonym-matched element
        for el in synonym_elements:
            row = self.db.element(el)
            if not row:
                continue
            std = self._standard_label(el)
            terms += [t for t in tokens(std)
                      if len(t) >= 2 and t not in _STOP]
        # dedupe, preserve order
        seen, out = set(), []
        for t in terms:
            if t not in seen:
                seen.add(t)
                out.append(t)
        return out

    def _standard_label(self, element: str) -> str:
        for lab in self.db.labels(element):
            if lab["role"] == "label" and lab["lang"] == "en":
                return lab["label"]
        return ""

    # ---- main ----------------------------------------------------------
    def retrieve(self, label: str, limit: int = 15,
                 period_type: str = None, monetary_only: bool = False,
                 numeric_only: bool = False, section: str = None) -> list:
        synonym_elements = self.synonyms.expand(label, section)
        terms = self._query_terms(label, synonym_elements)

        # element -> Candidate (best/merged)
        found = {}
        max_fts = 0.0

        # 1) FTS — score = -bm25 (higher = better; #1-vs-#2 gap is meaningful)
        if terms:
            match = " OR ".join(f'"{t}"' for t in terms)
            try:
                rows = self.db.con.execute(
                    "SELECT element_name, standard_label, "
                    "       bm25(element_search) AS rank "
                    "FROM element_search WHERE element_search MATCH ? "
                    "ORDER BY rank LIMIT ?", (match, limit * 5)).fetchall()
            except Exception:
                rows = []
            for r in rows:
                name = (r["element_name"] or "").split(" ", 1)[0]
                score = -float(r["rank"])
                cand = self._make_candidate(name, score=score, source="fts",
                                            std_label=r["standard_label"])
                if cand:
                    found[cand.element] = cand
                    max_fts = max(max_fts, score)

        # 2) synonyms = recall only. Mark merged hits (no score change so the
        #    gap stays honest); inject a missing target tied for the top so it
        #    is considered, but never above the FTS field.
        inject = max_fts if max_fts > 0 else 1.0
        for el in synonym_elements:
            if el in found:
                found[el].source = "fts+synonym"
            else:
                cand = self._make_candidate(el, score=inject, source="synonym")
                if cand:
                    found[cand.element] = cand

        cands = list(found.values())

        # 3) optional compatibility filters
        if period_type:
            cands = [c for c in cands if c.period_type == period_type]
        if monetary_only:
            cands = [c for c in cands if c.data_type == "monetaryItemType"]
        if numeric_only:                # a figure can only go to a number
            cands = [c for c in cands if is_numeric(c.data_type)]

        # 4) rank + bound. An exact synonym phrase (the firm's curated table
        #    says THIS label means THIS element) is listed first, but keeps
        #    its own score: if FTS ranked something else higher, the gap goes
        #    negative and the row stays amber for the human. Ordering is a
        #    retrieval hint; the level is still computed from the real scores.
        cands.sort(key=lambda c: (c.element in synonym_elements, c.score),
                   reverse=True)
        return cands[:limit]

    def _make_candidate(self, name: str, score: float, source: str,
                        std_label: str = None) -> Candidate:
        e = self.db.element(name)
        if e is None or e.get("abstract"):
            return None    # never offer a non-existent or abstract concept
        if std_label is None:
            std_label = self._standard_label(name)
        return Candidate(
            element=e["name"],
            qname=e["qname"],
            namespace=e["namespace"],
            standard_label=std_label or "",
            data_type=e["data_type"],
            period_type=e["period_type"],
            balance=e["balance"],
            is_text_block=bool(e["is_text_block"]),
            score=score,
            source=source,
        )
