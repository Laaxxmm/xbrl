"""Shared validator helpers: rules loading (fail closed) + a prepared FactSet."""

import json
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Dict, List, Set, Tuple


def to_decimal(v):
    """Numeric value of a fact, or None. Fact values arrive as clean XBRL
    numeric strings, Decimals, or numbers (booleans are not numeric)."""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, Decimal):
        return v
    try:
        return Decimal(str(v).strip())
    except (InvalidOperation, ValueError, AttributeError):
        return None


def load_rules(path: str, db) -> dict:
    """Load validator_rules.json and fail closed if any element it names is
    absent from taxonomy.db (mandatory list + balance identities)."""
    with open(path, encoding="utf-8") as f:
        rules = json.load(f)
    names = set(rules.get("mandatory_always", []))
    if rules.get("rounding_element"):
        names.add(rules["rounding_element"])
    for bi in rules.get("balance_identities", []):
        names.update(bi.get("left", []))
        names.update(bi.get("right", []))
    for els in rules.get("statement_extra_elements", {}).values():
        names.update(els)
    bad = sorted(n for n in names if db.element(n) is None)
    if bad:
        raise LookupError(
            f"validator_rules.json names elements absent from taxonomy.db: {bad}")
    elrs = {u for us in rules.get("statement_elrs", {}).values() for u in us}
    if elrs:
        known = {r[0] for r in db.con.execute("SELECT uri FROM elrs")}
        if elrs - known:
            raise LookupError("validator_rules.json names ELRs absent from "
                              f"taxonomy.db: {sorted(elrs - known)}")
    return rules


@dataclass
class FactSet:
    """A fact set prepared once for all validators."""
    facts: list
    contexts: Dict[str, object]                  # id -> Context
    present: Set[str]                            # element local names with any fact
    numeric: Dict[Tuple[str, str], Decimal]      # (element, context_id) -> value
    nondim_context_ids: Set[str]

    @classmethod
    def build(cls, facts, contexts, db) -> "FactSet":
        by_id = {c.id: c for c in contexts}
        present, numeric = set(), {}
        for f in facts:
            present.add(f.element)
            if not f.is_nil:
                d = to_decimal(f.value)
                if d is not None:
                    numeric[(f.element, f.context_id)] = d
        nondim = {c.id for c in contexts if not getattr(c, "dims", ())}
        return cls(facts=facts, contexts=by_id, present=present,
                   numeric=numeric, nondim_context_ids=nondim)
