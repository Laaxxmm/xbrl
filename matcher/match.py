"""
Matcher orchestrator — wires the stages into one decision per line item.

  memory (deterministic, Guardrail 4)  -> short-circuit if confirmed
  retrieve (constrained candidate list) -> classify (index-only) -> confidence

Returns a proposal with full provenance. It does NOT write to memory: a
mapping becomes "confirmed" only when a human accepts it in the review
screen (Guardrail 8 requires confirmed_by), via ClientMemory.confirm.
"""

from dataclasses import dataclass, field

from matcher.retrieve import Retriever
from matcher.classify import Classifier
from matcher.confidence import compute_confidence, Confidence, GREEN, AMBER


@dataclass
class MatchResult:
    label: str
    element: str                  # proposed element, or None
    confidence: Confidence
    source: str                   # memory | matcher
    candidates: list = field(default_factory=list)
    classify: object = None       # ClassifyResult, or None when from memory
    provenance: dict = field(default_factory=dict)


class Matcher:
    def __init__(self, db, retriever=None, classifier=None, memory=None):
        self.db = db
        self.retriever = retriever or Retriever.from_db(db)
        self.classifier = classifier or Classifier()
        self.memory = memory

    def match(self, label: str, *, expected_period_type=None,
              expected_balance=None, limit: int = 15,
              memory_label: str = None, numeric_only: bool = False,
              prior_year_element=None, section: str = None) -> MatchResult:
        # 1) confirmed memory outranks the model — deterministic replay.
        # memory_label: the row's unique review key when the printed label
        # repeats in one statement (two "TOTAL" rows must not share a mapping)
        if self.memory is not None:
            rec = self.memory.lookup(memory_label or label, section, legacy=True)
            if rec is not None:
                old = section is not None and "section" not in rec
                conf = (Confidence(AMBER, 0.5, ["confirmed in an earlier filing, before "
                                                "statement-aware memory — confirm again"],
                                   {"element": rec["element"], "source": "memory"})
                        if old else
                        Confidence(GREEN, 1.0, ["confirmed mapping (memory)"],
                                   {"element": rec["element"], "source": "memory"}))
                return MatchResult(
                    label=label, element=rec["element"], confidence=conf,
                    source="memory", candidates=[], classify=None,
                    provenance={"source": "memory",
                                "confidence": GREEN,
                                "confirmed_by": rec["provenance"].get("confirmed_by"),
                                "prior_timestamp": rec["provenance"].get("timestamp")})

        # 2) retrieve a bounded candidate list of real elements. We do NOT
        #    pre-filter by expected_period_type here: if the best match for a
        #    label is structurally incompatible with the context the caller
        #    expects, that must surface as a red flag for the human (step 4),
        #    not be silently hidden. (Retriever.retrieve still supports an
        #    explicit period_type filter for callers that want one.)
        # numeric_only: a statement line carries a figure, so text/date
        # concepts are never candidates (confirm would refuse them anyway)
        candidates = self.retriever.retrieve(label, limit=limit,
                                             numeric_only=numeric_only,
                                             section=section)

        # 3) classify by index (or decline) over exactly those candidates
        result = self.classifier.classify(label, candidates)

        # 4) compute confidence from objective signals
        conf = compute_confidence(
            candidates=candidates, chosen_index=result.index,
            classify_status=result.status,
            expected_period_type=expected_period_type,
            expected_balance=expected_balance,
            prior_year_element=prior_year_element)

        provenance = {
            "source": "matcher",
            "confidence": conf.level,
            "model": result.model,
            "prompt_hash": result.prompt_hash,
            "classify_status": result.status,
        }
        return MatchResult(
            label=label, element=result.element, confidence=conf,
            source="matcher", candidates=candidates, classify=result,
            provenance=provenance)
