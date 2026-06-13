"""Tests for engine.profile — company-master facts from profile.json — and
its effect on forward generation (closing the company-identity mandatory gap)."""

import json
import os

import pytest

from engine.profile import company_facts, load_profile_fields
from engine.contexts import generate_base_contexts
from engine.facts import standard_units
from engine.instance import InstanceBuilder
from app.services import generate_from_confirmed, reporting_period_from_fy
from matcher.memory import ClientMemory

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CIN = "U51909KA2021PTC153732"
FY = "2024-25"
CLIENTS = os.path.join(REPO_ROOT, "data", "clients")
PROFILE = os.path.join(CLIENTS, CIN, "profile.json")
XLSX = os.path.join(CLIENTS, CIN, "filings", FY, "source",
                    "Syeds Modern rice mill Final FS FY 24-25 V7.xlsx")

# the six company-identity elements that are mandatory (data/validator_rules.json)
IDENTITY_MANDATORY = {
    "CorporateIdentityNumber", "NameOfCompany",
    "AddressOfRegisteredOfficeOfCompany", "WhetherCompanyIsListedCompany",
    "DateOfStartOfReportingPeriod", "DateOfEndOfReportingPeriod"}


@pytest.fixture(scope="module")
def profile():
    with open(PROFILE) as f:
        p = json.load(f)
    p["reporting_start_date"] = "2024-04-01"
    p["reporting_end_date"] = "2025-03-31"
    return p


def test_company_facts_built_and_real(profile, db):
    facts = company_facts(profile, db)
    by_el = {f.element: f for f in facts}
    assert IDENTITY_MANDATORY <= set(by_el)
    for f in facts:
        assert db.element(f.element) is not None          # all real
    assert by_el["CorporateIdentityNumber"].value == CIN
    assert by_el["WhetherCompanyIsListedCompany"].value == "false"   # bool -> str
    # non-numeric identity facts carry no unit
    assert by_el["NameOfCompany"].unit_id is None


def test_company_facts_emit_cleanly(profile, db):
    """All company-identity concepts are duration; they must emit under D_CY
    without tripping the engine's period-type guard."""
    rp = reporting_period_from_fy(FY)
    contexts = generate_base_contexts(rp, CIN)
    facts = company_facts(profile, db)
    xml = InstanceBuilder(db).to_bytes(CIN, contexts, standard_units(), facts)
    assert b"CorporateIdentityNumber" in xml


def test_profile_fields_fail_closed(db, tmp_path):
    bad = tmp_path / "pf.json"
    bad.write_text(json.dumps({"company_identity": [
        {"field": "x", "element": "NotARealElement"}]}))
    with pytest.raises(LookupError):
        load_profile_fields(str(bad), db)


def test_forward_generation_closes_identity_mandatory_gap(db):
    """With the profile wired in but no financial mappings confirmed, forward
    generation must satisfy the company-identity mandatory checks while still
    (correctly) flagging the unmapped financial totals."""
    mem = ClientMemory(CIN, clients_root=CLIENTS, db=db)   # reads real profile.json
    out = generate_from_confirmed(XLSX, FY, CIN, mem, db)
    missing = {f.element for f in out["report"].errors
               if f.code == "MANDATORY_MISSING"}
    # company-identity now present -> not missing
    assert not (IDENTITY_MANDATORY & missing), IDENTITY_MANDATORY & missing
    # financial totals still missing (nothing confirmed) -> fail closed
    assert "ShareCapital" in missing and "Assets" in missing
    assert out["unmapped"] > 0
