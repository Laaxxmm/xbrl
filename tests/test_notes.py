"""Phase 7 — share-capital note extraction and its flow into generation.

Proves the first note schedule is read from the workbook (not profile.json)
and reconciles to the golden filing's share-capital-class facts.
"""

import os
from decimal import Decimal

import pytest
from lxml import etree

from extraction.notes import (extract_share_capital, extract_reserves,
                              extract_inventories)
from engine.profile import (share_class_member, reserve_component_member,
                            inventory_class_member, explicit_schedule_facts)
from engine.contexts import generate_base_contexts
from engine.facts import standard_units
from engine.instance import InstanceBuilder
from app.services import generate_from_confirmed, reporting_period_from_fy
from matcher.memory import ClientMemory
from tests.regression.diff_instances import _context_signatures

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CIN = "U51909KA2021PTC153732"
FY = "2024-25"
XLSX = os.path.join(REPO_ROOT, "data", "clients", CIN, "filings", FY,
                    "source", "Syeds Modern rice mill Final FS FY 24-25 V7.xlsx")
GOLDEN = os.path.join(REPO_ROOT, "data", "golden",
                      "Syeds Modern Rice Mills Financials310325.xml")
INGAAP = "http://www.icai.org/xbrl/taxonomy/2016-03-31/in-gaap"


def test_extract_share_capital_reconciles_to_golden():
    n = extract_share_capital(XLSX)
    assert n is not None
    assert n.par_value == Decimal(10)
    assert n.authorised_value == Decimal(110000000)
    assert n.issued_value == Decimal(51000000)
    assert n.authorised_shares == Decimal(11000000)     # = 110000000 / 10
    assert n.issued_shares == Decimal(5100000)          # = 51000000 / 10
    # figure is re-locatable in the workbook (Guardrail 6)
    assert n.source.sheet == "Note BS-Liab" and n.source.cell == "G66"
    assert n.source.document.endswith(".xlsx")


def test_share_class_member_mapping(db):
    assert share_class_member("Equity shares", db) == "EquityShares1Member"
    assert share_class_member("Nonexistent class", db) is None


def test_note_drives_schedule_facts_matching_golden(db):
    n = extract_share_capital(XLSX)
    member = share_class_member(n.class_label, db)
    profile = {"cin": CIN, "share_capital_classes": [n.as_schedule_entry(member)]}
    rp = reporting_period_from_fy(FY)
    contexts, facts = explicit_schedule_facts(profile, db, rp)
    by_el = {f.element: f for f in facts}
    assert by_el["ShareCapital"].value == "51000000"
    assert by_el["ShareCapital"].context_id == "EquityShares1Member_I_CY"
    assert by_el["NumberOfSharesAuthorised"].value == "11000000"
    assert by_el["ValueOfSharesAuthorised"].value == "110000000"
    assert by_el["NumberOfSharesIssued"].value == "5100000"
    assert by_el["ParValuePerShare"].value == "10"
    # the contexts these facts use occur in the golden filing
    golden_sigs = set(_context_signatures(etree.parse(GOLDEN).getroot()).values())
    for c in contexts:
        assert c.signature() in golden_sigs


def test_extract_reserves_reconciles_to_golden():
    n = extract_reserves(XLSX)
    assert n is not None
    assert "surplus" in n.component_label.lower()
    assert n.opening == Decimal("29154221")
    assert n.profit == Decimal("11860588.589663114")
    assert n.closing == Decimal("41014809.58966312")
    assert n.source.sheet == "Note BS-Liab" and n.source.cell == "G115"


def test_reserves_note_drives_schedule_facts_matching_golden(db):
    n = extract_reserves(XLSX)
    member = reserve_component_member(n.component_label, db)
    assert member == "SurplusMember"
    profile = {"cin": CIN, "reserves_components": [n.as_schedule_entry(member)]}
    rp = reporting_period_from_fy(FY)
    contexts, facts = explicit_schedule_facts(profile, db, rp)
    by_el = {f.element: f for f in facts}
    # monetary facts rounded to the filing's '000 -> equal the golden exactly
    assert by_el["Reserves"].value == "41015000"
    assert by_el["Reserves"].context_id == "SurplusMember_I_CY"
    assert by_el["ProfitLossForPeriod"].value == "11861000"
    assert by_el["ProfitLossForPeriod"].context_id == "SurplusMember_D_CY"
    assert by_el["AdditionsToReserves"].value == "11861000"
    assert by_el["ChangesInReserves"].value == "11861000"
    golden_sigs = set(_context_signatures(etree.parse(GOLDEN).getroot()).values())
    for c in contexts:
        assert c.signature() in golden_sigs, c.id


def test_inventories_note_reconciles_and_drives_schedule(db):
    n = extract_inventories(XLSX)
    assert n is not None
    assert n.value == Decimal("286246554.77")
    assert n.source.sheet == "Notes BS-Asset"
    member = inventory_class_member(n.component_label, db)
    assert member == "StockInTradeMember"
    profile = {"cin": CIN, "inventories_classes": [n.as_schedule_entry(member)]}
    rp = reporting_period_from_fy(FY)
    contexts, facts = explicit_schedule_facts(profile, db, rp)
    by_el = {f.element: f for f in facts}
    assert by_el["Inventories"].value == "286247000"        # rounded to '000
    assert by_el["Inventories"].context_id == "StockInTradeMember_I_CY"
    golden_sigs = set(_context_signatures(etree.parse(GOLDEN).getroot()).values())
    assert contexts[0].signature() in golden_sigs


def test_ppe_schedule_reconciles_to_golden(db):
    from extraction.notes import extract_ppe_schedule
    from engine.profile import ppe_class_member, ppe_facts
    rows = extract_ppe_schedule(XLSX)
    by_label = {r.label: r for r in rows}
    fur = next(r for r in rows if "furniture" in r.label.lower())
    assert fur.gross_closing == Decimal("106280")
    assert ppe_class_member("Plant & Machinery", db) == "PlantAndEquipmentMember"
    assert ppe_class_member("Vehicle", db) == "MotorVehiclesMember"

    classes = [{"member": ppe_class_member(r.label, db),
                "gross": r.gross_closing, "accumulated": r.accumulated_closing}
               for r in rows if ppe_class_member(r.label, db)]
    rp = reporting_period_from_fy(FY)
    contexts, facts = ppe_facts(classes, db, rp, CIN)
    by_ctx = {f.context_id: f.value for f in facts}
    # Furniture: gross 106000, accumulated 24000, net 82000 (= gross - acc, '000)
    assert by_ctx["FurnitureAndFixturesMember_Owned_Gross_I_CY"] == "106000"
    assert by_ctx["FurnitureAndFixturesMember_Owned_Acc_I_CY"] == "24000"
    assert by_ctx["FurnitureAndFixturesMember_Owned_I_CY"] == "82000"
    # every generated PPE context occurs in the golden filing
    gsigs = set(_context_signatures(etree.parse(GOLDEN).getroot()).values())
    assert all(c.signature() in gsigs for c in contexts)


def test_ppe_movement_reconciles_to_golden(db):
    """Movement detail (opening, additions, disposals, depreciation-for-year)
    per class ties to the golden — context AND value."""
    from extraction.notes import extract_ppe_schedule
    from engine.profile import ppe_class_member, ppe_movement_facts
    rows = extract_ppe_schedule(XLSX)
    fur = next(r for r in rows if "furniture" in r.label.lower())
    assert fur.gross_opening == Decimal("106280")           # movement columns read
    assert fur.depreciation == Decimal("23617.711999999996")
    classes = [{"member": ppe_class_member(r.label, db),
                "gross_opening": r.gross_opening, "additions": r.additions,
                "disposals": r.disposals,
                "accumulated_opening": r.accumulated_opening,
                "depreciation": r.depreciation}
               for r in rows if ppe_class_member(r.label, db)]
    rp = reporting_period_from_fy(FY)
    contexts, facts = ppe_movement_facts(classes, db, rp, CIN)
    by = {f.context_id: (f.element, f.value) for f in facts}
    # Vehicle was acquired this year: gross addition 10,553,000
    assert by["MotorVehiclesMember_Owned_Gross_Add_D_CY"] == (
        "AdditionsOtherThanThroughBusinessCombinationsTangibleAssets", "10553000")
    # Plant depreciation charge for the year: 10,889,000
    assert by["PlantAndEquipmentMember_Owned_Acc_Dep_D_CY"] == (
        "DepreciationTangibleAssets", "10889000")
    # Computer was fully disposed: gross disposal 1,000
    assert by["ComputerEquipmentsMember_Owned_Gross_Disp_D_CY"] == (
        "DisposalsTangibleAssets", "1000")
    # every movement context occurs in the golden
    gsigs = set(_context_signatures(etree.parse(GOLDEN).getroot()).values())
    assert all(c.signature() in gsigs for c in contexts)


def test_primary_monetary_facts_rounded_to_thousands(db, tmp_path):
    """A confirmed primary (Reserves & surplus, full-rupee 41,014,809.59) is
    emitted at the filing's '000 (41,015,000), consistent with the schedules."""
    from matcher.memory import ClientMemory
    from app.services import generate_from_confirmed
    mem = ClientMemory(CIN, clients_root=str(tmp_path), db=db)
    mem.confirm("(b) Reserves and surplus", "ReservesAndSurplus",
                confirmed_by="laxman", section="BS")
    out = generate_from_confirmed(XLSX, FY, CIN, mem, db)
    root = etree.fromstring(out["xml"])
    INGAAP = "http://www.icai.org/xbrl/taxonomy/2016-03-31/in-gaap"
    vals = [el.text for el in root.iter(f"{{{INGAAP}}}ReservesAndSurplus")]
    assert "41015000" in vals and "41014809.58966312" not in vals


def test_forward_generation_uses_note_without_profile(db, tmp_path):
    """No profile.json and nothing confirmed: the share-capital schedule still
    appears in the generated XML, sourced from the workbook note."""
    mem = ClientMemory(CIN, clients_root=str(tmp_path), db=db)   # no profile.json
    out = generate_from_confirmed(XLSX, FY, CIN, mem, db)
    root = etree.fromstring(out["xml"])
    # find a ShareCapital fact under the equity-share-class dimension = 51000000
    found = False
    for el in root.iter(f"{{{INGAAP}}}ShareCapital"):
        ctx = next(c for c in root.iter("{http://www.xbrl.org/2003/instance}context")
                   if c.get("id") == el.get("contextRef"))
        member = ctx.find(".//{http://xbrl.org/2006/xbrldi}explicitMember")
        if member is not None and member.text.endswith("EquityShares1Member"):
            assert el.text == "51000000"
            found = True
    assert found, "share-capital-by-class fact from the note not in generated XML"


# --------------------------------------- notes beyond the Syeds layout
def test_notes_with_indented_labels_and_notes_under_a_statement(tmp_path):
    """HPL indents note line labels one column in from the title; Skynet
    annexes its notes UNDER the balance sheet with one shared year header
    far above, and its descriptions mention years ('(2023 : 10,000,000)
    Equity shares'). Notes on an older statement copy are never read."""
    import openpyxl
    from extraction.notes import extract_share_capital, extract_inventories
    wb = openpyxl.Workbook(); wb.remove(wb.active)
    old = wb.create_sheet("Balance Sheet In Lakh")          # an older copy, first
    old["B2"] = "Particulars"; old["F2"] = "31.03.2023"; old["G2"] = "31.03.2022"
    old["B5"] = "Share Capital"; old["B6"] = "Issued, Subscribed & Paid-Up :"
    old["F7"] = 999; old["G7"] = 999
    bs = wb.create_sheet("Balance Sheet")
    bs["C1"] = "Particulars"; bs["F1"] = "31.03.2025"; bs["G1"] = "31.03.2024"
    bs["C2"] = "Share capital"; bs["F2"] = 100000000; bs["G2"] = 100000000
    bs["C4"] = "Particulars"; bs["F4"] = "As at"; bs["F5"] = "31.03.2025"; bs["G5"] = "31.03.2024"
    bs["B8"] = "Share Capital "
    bs["B9"] = "Authorised :"; bs["C10"] = "(2023 : 10,000,000) Equity shares"
    bs["F10"] = 100000000; bs["G10"] = 100000000
    bs["B12"] = "Issued, Subscribed & Paid-Up :"; bs["C13"] = "(2023 : 10,000,000) Equity shares"
    bs["F13"] = 100000000; bs["G13"] = 100000000
    for r in range(14, 60):
        bs.cell(r, 3, f"other note line {r}")
    bs["B60"] = "Inventories"; bs["C61"] = "Stock In Trade"; bs["F61"] = 303974723; bs["G61"] = 324062356
    p = tmp_path / "notes.xlsx"; wb.save(p)
    sc = extract_share_capital(str(p), {"Balance Sheet"})
    assert sc.issued_value == 100000000 and sc.source.cell == "F13"
    inv = extract_inventories(str(p), {"Balance Sheet"})
    assert inv.value == 303974723 and inv.component_label == "Stock In Trade"
    assert extract_share_capital(str(p), set()) is None        # statement sheets not chosen


HPL = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   "data", "clients", "U51101KA1973PLC002373", "filings", "2023-24", "uploads")


@pytest.mark.skipif(not os.path.isdir(HPL), reason="client files not present")
def test_real_hpl_share_capital_note_is_read():
    from extraction.notes import extract_share_capital
    x = next(os.path.join(HPL, f) for f in os.listdir(HPL)
             if f.startswith("financials_") and f.endswith(".xlsx"))
    sc = extract_share_capital(x)
    assert sc.authorised_value == 110000000 and sc.issued_value == 108585310
