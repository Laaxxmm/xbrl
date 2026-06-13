"""
Company-master facts from the client profile.

Most of an AOC-4 filing is company/disclosure data that does NOT come from the
financial statements: CIN, name, registered office, listing status, reporting
dates, etc. These are entered once per client (profile.json) and carried
forward. This module turns those profile values into facts in the current-year
duration context.

The profile-field -> taxonomy-element binding lives in data/profile_fields.json
(DB-validated, fail closed) so no element names are hardcoded here (rule 2).
"""

import os
import json

from engine.facts import Fact, derive_unit

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_FIELDS = os.path.join(REPO_ROOT, "data", "profile_fields.json")


def load_profile_fields(path: str, db) -> list:
    """Load the field->element binding, failing closed if any element is
    absent from taxonomy.db."""
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    fields = data.get("company_identity", [])
    bad = sorted(m["element"] for m in fields if db.element(m["element"]) is None)
    if bad:
        raise LookupError(
            f"profile_fields.json names elements absent from taxonomy.db: {bad}")
    return fields


def company_facts(profile: dict, db, fields_path: str = DEFAULT_FIELDS,
                  context_id: str = "D_CY") -> list:
    """Build company-master facts from a profile dict. Each profile field
    present and non-empty becomes a fact under the current-year duration
    context (all company-identity concepts are duration)."""
    facts = []
    for m in load_profile_fields(fields_path, db):
        if m["field"] not in profile:
            continue
        val = profile[m["field"]]
        if val is None or val == "":
            continue
        e = db.element(m["element"])
        unit_id, decimals = derive_unit(e["data_type"])
        if isinstance(val, bool):
            val = "true" if val else "false"
        facts.append(Fact(element=m["element"], context_id=context_id,
                          value=str(val), unit_id=unit_id, decimals=decimals))
    return facts
