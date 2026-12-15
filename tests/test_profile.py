"""Tests for engine.profile — company-master facts from profile.json — and
its effect on forward generation (closing the company-identity mandatory gap)."""

import json
import os

import pytest
from lxml import etree

from engine.profile import (company_facts, dimensional_facts, textblock_facts,
                            explicit_schedule_facts, load_profile_fields)
from engine.contexts import generate_base_contexts
from engine.facts import standard_units
from engine.instance import InstanceBuilder
from app.services import generate_from_confirmed, reporting_period_from_fy
from matcher.memory import ClientMemory
from tests.regression.diff_instances import _context_signatures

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


GOLDEN = os.path.join(REPO_ROOT, "data", "golden",
                      "Syeds Modern Rice Mills Financials310325.xml")


@pytest.fixture(scope="module")
def full_profile():
    with open(PROFILE) as f:
        return json.load(f)


def test_dimensional_facts_for_directors_and_auditor(full_profile, db):
    rp = reporting_period_from_fy(FY)
    contexts, facts = dimensional_facts(full_profile, db, rp)
    by_el = {}
    for f in facts:
        by_el.setdefault(f.element, []).append(f.value)
    # 2 directors x 3 director axes -> FirstNameOfDirector appears twice (board+fs)
    assert "SYED HIDAYATH ULLA" in by_el.get("FirstNameOfDirector", [])
    assert "YASMEEN TAJ" in by_el.get("NameOfKeyManagerialPersonnelOrDirector", [])
    # auditor (single) under AuditorsAxis
    assert "SAMUEL & RAJ" in by_el.get("NameOfAuditFirm", [])
    assert "022859S" in by_el.get("FirmsRegistrationNumberOfAuditFirm", [])


def test_dimensional_context_signatures_occur_in_golden(full_profile, db):
    """Every typed director/auditor context the profile generates must match a
    context actually used in the golden filing."""
    rp = reporting_period_from_fy(FY)
    contexts, _ = dimensional_facts(full_profile, db, rp)
    golden_sigs = set(_context_signatures(etree.parse(GOLDEN).getroot()).values())
    assert contexts
    # the golden filing has as many rows per axis as it was filed with; the
    # client's own list may have grown since, so only the SHAPE is compared
    # (axis, domain and period), not how far the row numbering runs
    def shape(sig):
        period, dims = sig
        return period, frozenset(d[:-1] if d[0] == "typed" else d for d in dims)
    golden_shapes = {shape(s) for s in golden_sigs}
    for ctx in contexts:
        assert shape(ctx.signature()) in golden_shapes, ctx.id


def test_dimensional_facts_emit_cleanly(full_profile, db):
    rp = reporting_period_from_fy(FY)
    base = generate_base_contexts(rp, CIN)
    dctx, dfacts = dimensional_facts(full_profile, db, rp)
    xml = InstanceBuilder(db).to_bytes(CIN, base + dctx, standard_units(),
                                       company_facts({**full_profile,
                                           "reporting_start_date": "2024-04-01",
                                           "reporting_end_date": "2025-03-31"}, db)
                                       + dfacts)
    assert b"AuditorsDomain" in xml and b"NameOfAuditFirm" in xml
    assert b"DirectorsSigningBoardReportDomain" in xml


SRC = os.path.join(CLIENTS, CIN, "filings", FY, "source")
REPORT_DOCX = {
    "directors_report": os.path.join(SRC, "Syeds Modern Director Report.docx"),
    "auditors_report": os.path.join(SRC, "Syed modern AUDIT REPORT - 2025.docx"),
}


def test_textblock_facts_from_reports(db):
    facts = textblock_facts(REPORT_DOCX, db)
    by_el = {f.element: f for f in facts}
    assert "DisclosureInBoardOfDirectorsReportExplanatoryTextBlock" in by_el
    assert "DisclosureInAuditorsReportExplanatoryTextBlock" in by_el
    bod = by_el["DisclosureInBoardOfDirectorsReportExplanatoryTextBlock"]
    # non-numeric HTML, in the tags MCA's checker accepts, and the report is
    # taken from where it actually starts (no AGM notice or cover pages)
    assert bod.unit_id is None and bod.value.startswith("<span>")
    assert "<br />" in bod.value and len(bod.value) > 200


def test_textblock_facts_emit_under_d_cy(db):
    rp = reporting_period_from_fy(FY)
    base = generate_base_contexts(rp, CIN)
    facts = textblock_facts(REPORT_DOCX, db)
    xml = InstanceBuilder(db).to_bytes(CIN, base, standard_units(), facts)
    assert b"DisclosureInBoardOfDirectorsReportExplanatoryTextBlock" in xml


def test_textblock_binding_fails_closed(db, tmp_path):
    from engine.profile import load_textblock_bindings
    bad = tmp_path / "pf.json"
    bad.write_text(json.dumps({"textblocks": [
        {"source": "x", "element": "NotARealTextBlock"}]}))
    with pytest.raises(LookupError):
        load_textblock_bindings(str(bad), db)


def test_share_capital_schedule_facts(full_profile, db):
    rp = reporting_period_from_fy(FY)
    contexts, facts = explicit_schedule_facts(full_profile, db, rp)
    by_el = {f.element: f for f in facts}
    # ShareCapital by class (instant) + ParValuePerShare (duration) both land
    assert by_el["ShareCapital"].value == "51000000"
    assert by_el["ShareCapital"].context_id == "EquityShares1Member_I_CY"
    assert by_el["ParValuePerShare"].context_id == "EquityShares1Member_D_CY"
    assert by_el["NumberOfSharesIssued"].unit_id == "Shares"
    # two member contexts (instant + duration), both carrying the explicit dim
    assert {c.id for c in contexts} == {"EquityShares1Member_I_CY",
                                        "EquityShares1Member_D_CY"}


def test_share_capital_schedule_signatures_in_golden(full_profile, db):
    rp = reporting_period_from_fy(FY)
    contexts, _ = explicit_schedule_facts(full_profile, db, rp)
    golden_sigs = set(_context_signatures(etree.parse(GOLDEN).getroot()).values())
    for ctx in contexts:
        assert ctx.signature() in golden_sigs, ctx.id


def test_share_capital_schedule_emits_cleanly(full_profile, db):
    rp = reporting_period_from_fy(FY)
    base = generate_base_contexts(rp, CIN)
    sctx, sfacts = explicit_schedule_facts(full_profile, db, rp)
    xml = InstanceBuilder(db).to_bytes(CIN, base + sctx, standard_units(), sfacts)
    assert b"ClassesOfShareCapitalAxis" in xml and b"EquityShares1Member" in xml


def test_forward_generation_closes_identity_mandatory_gap(db, tmp_path):
    """With the profile wired in but no financial mappings confirmed, forward
    generation must satisfy the company-identity mandatory checks while still
    (correctly) flagging the unmapped financial totals."""
    # the real profile.json, but none of the client's live confirmations:
    # the premise is "nothing confirmed", whatever the CS has done since
    os.makedirs(tmp_path / CIN)
    with open(PROFILE, encoding="utf-8") as src, \
            open(tmp_path / CIN / "profile.json", "w", encoding="utf-8") as dst:
        dst.write(src.read())
    mem = ClientMemory(CIN, clients_root=str(tmp_path), db=db)
    out = generate_from_confirmed(XLSX, FY, CIN, mem, db)
    missing = {f.element for f in out["report"].errors
               if f.code == "MANDATORY_MISSING"}
    # company-identity now present -> not missing
    assert not (IDENTITY_MANDATORY & missing), IDENTITY_MANDATORY & missing
    # financial totals not supplied by the profile/schedules are still missing
    # (nothing confirmed) -> fail closed.
    assert {"Assets", "EquityAndLiabilities"} <= missing
    # ShareCapital is no longer among them: the share-capital note is filed
    # only when its classes tie to the statement, and MCA files that table at
    # every level — so the classes add up to the company's own figure
    assert "ShareCapital" not in missing
    assert any(f.element == "ShareCapital" and not f.context_id.startswith("Equity")
               for f in out["facts"])
    assert out["unmapped"] > 0


def test_ppe_config_is_db_validated_and_fail_closed(db, tmp_path):
    """Guardrail 2: PPE axes/members/elements come from profile_fields.json
    and every name must resolve in taxonomy.db — a bogus binding raises."""
    import json
    from engine.profile import _ppe_cfg, DEFAULT_FIELDS
    cfg = _ppe_cfg(db)                                  # real config resolves
    assert cfg["CLASS"].endswith("ClassesOfTangibleAssetsAxis")
    assert ":" in cfg["CLASS"]                          # prefixed via the DB
    data = json.load(open(DEFAULT_FIELDS))
    data["ppe_schedule"]["class_axis"] = "NoSuchAxisInvented"
    bad = tmp_path / "fields.json"
    bad.write_text(json.dumps(data))
    with pytest.raises(LookupError):
        _ppe_cfg(db, str(bad))


def test_forward_decimals_match_golden_convention(db):
    """Forward-generated facts carry the golden's decimals: monetary -1,
    shares/per-share/percent 2 (wrong decimals trip calc-consistency)."""
    from engine.facts import derive_unit
    assert derive_unit("monetaryItemType") == ("INR", "-1")
    assert derive_unit("sharesItemType") == ("Shares", "2")
    assert derive_unit("perShareItemType") == ("INRPerShare", "2")
    assert derive_unit("percentItemType") == ("Pure", "2")
