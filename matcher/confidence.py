"""
Computed confidence — stage 3 of the matcher (Guardrail 5).

Confidence is COMPUTED from objective signals, never self-reported by the
LLM. Green (auto-fold) requires ALL of:
  - retrieval separation: the chosen candidate beats its runner-up by a
    clear margin (or stands alone / is a unique synonym hit);
  - structural compatibility: the chosen element's period type matches the
    context it must sit in (a duration element cannot live in an instant
    context — that is a hard structural error, so a mismatch is RED), and
    its balance sign matches expectation;
  - prior-year agreement: for a returning client, the chosen element equals
    last year's confirmed mapping for the same line item.

Anything short of all-green degrades to amber ("look at this") or, for a
structural impossibility or no decision at all, red ("you must decide").
There is no path by which the LLM's own stated confidence raises the level.

A primary-statement line needs more than its own search score: it is green
only when independent sources agree on the element (source_confidence below;
app.services._grade applies it).
"""

from dataclasses import dataclass, field

# chosen must beat runner-up by >= this fraction of its own score
DEFAULT_GAP_THRESHOLD = 0.15

GREEN, AMBER, RED = "green", "amber", "red"

# --- statement lines: the green rule (app.services.process_filing) ---------
# A proposal is green only when at least GREEN_MIN_SOURCES of GREEN_SOURCES
# independently back the SAME element and nothing contradicts it:
#   same_year  the accepted filing for THIS year carried this line's own
#              figure under the element (when the uploaded instance holds
#              this year's periods). Its figure identifying exactly one line
#              settles the row on its own (app.services._grade)
#   last_year  last year's accepted filing carried this line's prior-year
#              figure under the element
#   ai         the AI's whole-statement choice (matcher.statement_map)
#   firm       other clients of the firm confirmed this caption as the element
#   twin       this company's CS confirmed the line as the element on its
#              OTHER statements (standalone <-> consolidated) — one source,
#              like firm memory: never a green on its own
#   rollup     the line ties with the rows it totals (calc linkbase)
# Tune here after measuring against accepted filings.
GREEN_SOURCES = ("same_year", "last_year", "ai", "firm", "twin", "rollup")
GREEN_MIN_SOURCES = 2
# "firm" counts only when this many OTHER clients each confirmed the caption
# by hand (a bulk "confirm all green" is the model's own pick, not a second
# opinion)
FIRM_MIN_CLIENTS = 2
# "last_year" backs a green only for a figure of at least this many rupees:
# last year's filing is matched at its rounding, and small figures collide
# (every amount under 1,500 files as 1,000)
PRIOR_MIN_FIGURE = 10000


def source_confidence(backing, blockers=()) -> str:
    """GREEN when enough independent sources back the proposed element and
    nothing contradicts it; otherwise AMBER (a human confirms by eye)."""
    n = len(set(backing) & set(GREEN_SOURCES))
    return GREEN if n >= GREEN_MIN_SOURCES and not blockers else AMBER


@dataclass
class Confidence:
    level: str                       # green | amber | red
    score: float                     # 0..1, telemetry/sorting only
    reasons: list = field(default_factory=list)
    factors: dict = field(default_factory=dict)


def compute_confidence(*, candidates, chosen_index, classify_status,
                       expected_period_type=None, expected_balance=None,
                       prior_year_element=None, rollup_ok=None,
                       gap_threshold=DEFAULT_GAP_THRESHOLD) -> Confidence:
    """Pure function. See module docstring for the green criteria.

    rollup_ok: optional calc-linkbase rollup consistency from the validators
    (Phase 5). None = not checked; False degrades to amber.
    """
    reasons, factors = [], {}

    # --- no decision at all -> red -------------------------------------
    if classify_status != "chosen" or chosen_index is None:
        return Confidence(RED, 0.0,
                          [f"no element chosen (status={classify_status})"],
                          {"classify_status": classify_status})
    chosen = candidates[chosen_index]
    factors["element"] = chosen.element

    # --- retrieval separation ------------------------------------------
    others = [c for j, c in enumerate(candidates) if j != chosen_index]
    if not others:
        gap_ratio, gap_ok = None, True
        reasons.append("only candidate")
    else:
        s1 = float(chosen.score)
        s2 = max(float(c.score) for c in others)
        denom = abs(s1) if s1 != 0 else 1.0
        gap_ratio = (s1 - s2) / denom
        gap_ok = gap_ratio >= gap_threshold
        reasons.append(
            f"gap {gap_ratio:.2f} {'>=' if gap_ok else '<'} {gap_threshold}")
    factors["gap_ratio"] = gap_ratio
    factors["gap_ok"] = gap_ok

    # --- structural compatibility --------------------------------------
    period_ok = True
    if expected_period_type:
        period_ok = (chosen.period_type == expected_period_type)
        factors["period_ok"] = period_ok
        if not period_ok:
            reasons.append(
                f"period mismatch: element is {chosen.period_type}, "
                f"context needs {expected_period_type}")

    balance_ok = True
    if expected_balance and chosen.balance:
        balance_ok = (chosen.balance == expected_balance)
        factors["balance_ok"] = balance_ok
        if not balance_ok:
            reasons.append(
                f"balance mismatch: element is {chosen.balance}, "
                f"expected {expected_balance}")

    # --- prior-year agreement (returning client) -----------------------
    prior_ok = None
    if prior_year_element:
        prior = ({prior_year_element} if isinstance(prior_year_element, str)
                 else set(prior_year_element))     # equal figures: any of them
        prior_ok = chosen.element in prior
        factors["prior_ok"] = prior_ok
        reasons.append("agrees with last year's filing" if prior_ok
                       else "last year's filing used "
                            f"{' / '.join(sorted(prior))} for this figure")

    if rollup_ok is not None:
        factors["rollup_ok"] = rollup_ok
        if not rollup_ok:
            reasons.append("calc rollup inconsistent with siblings")

    # --- level decision ------------------------------------------------
    # a period-type mismatch is a hard structural error -> red
    if not period_ok:
        level = RED
    elif not gap_ok or not balance_ok or prior_ok is False or rollup_ok is False:
        level = AMBER
    else:
        level = GREEN

    score = _score(level, gap_ratio)
    factors["level"] = level
    return Confidence(level, score, reasons, factors)


def _score(level: str, gap_ratio) -> float:
    """Numeric score for telemetry/sorting; level dominates, gap refines."""
    if level == RED:
        return 0.1
    if level == AMBER:
        return 0.5
    # green: 0.8 floor, rising with separation (capped)
    g = 0.0 if gap_ratio is None else min(max(gap_ratio, 0.0), 1.0)
    return round(0.8 + 0.2 * g, 4)
