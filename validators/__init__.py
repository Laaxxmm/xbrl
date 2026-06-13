"""
Pre-validation engine (Phase 5).

Runs structural, calculation, and semantic checks over the engine's neutral
fact set BEFORE generation, surfacing machine-readable findings with
plain-English messages. Validators never weaken to pass — a finding means
the generator (or the CS) must fix the cause (CLAUDE.md rule 4).

Rule data (mandatory elements, balance identities) lives in
data/validator_rules.json — no element names are hardcoded in this package
(rule 2); every name in the rules file is re-validated against taxonomy.db
at load and the loader fails closed if one is absent.
"""

import os

from validators.model import ValidationReport
from validators.util import FactSet, load_rules
from validators.structural import validate_structural
from validators.calculation import validate_calculation
from validators.semantic import validate_semantic

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_RULES = os.path.join(REPO_ROOT, "data", "validator_rules.json")


def validate_all(facts, contexts, db, rules_path: str = DEFAULT_RULES) -> ValidationReport:
    """Run every validator and return a combined report."""
    rules = load_rules(rules_path, db)
    fs = FactSet.build(facts, contexts, db)
    report = ValidationReport()
    report.extend(validate_structural(fs, db, rules))
    report.extend(validate_calculation(fs, db, rules))
    report.extend(validate_semantic(fs, db))
    return report
