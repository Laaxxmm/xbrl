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
    by = {(f.element, f.context_id): f.value for f in facts}
    assert by[("ShareCapital", "EquityShares1Member_I_CY")] == "51000000"
    assert by[("ShareCapital", "EquityShares1Member_I_PY")] == "51000000"   # the note's other column
    cy = "EquityShares1Member_I_CY"
    assert by[("NumberOfSharesAuthorised", cy)] == "11000000"
    assert by[("ValueOfSharesAuthorised", cy)] == "110000000"
    assert by[("NumberOfSharesIssued", cy)] == "5100000"
    assert by[("ParValuePerShare", "EquityShares1Member_D_CY")] == "10"
    # the contexts these facts use occur in the golden filing
    golden_sigs = set(_context_signatures(etree.parse(GOLDEN).getroot()).values())
    for c in contexts:
        assert c.signature() in golden_sigs


def test_extract_reserves_reconciles_to_golden():
    [n] = extract_reserves(XLSX)
    assert "surplus" in n.component_label.lower()
    assert n.opening == Decimal("29154221")
    assert n.profit == Decimal("11860588.589663114")
    assert n.closing == Decimal("41014809.58966312")
    assert n.py == {"opening": Decimal("16404398"), "profit": Decimal("12749823"),
                    "closing": Decimal("29154221")}
    assert n.source.sheet == "Note BS-Liab" and n.source.cell == "G115"
    assert abs(n.rollforward_gap()) < 1                 # the note adds up


def test_reserves_note_drives_schedule_facts_matching_golden(db):
    [n] = extract_reserves(XLSX)
    member = reserve_component_member(n.component_label, db)
    assert member == "SurplusMember"
    profile = {"cin": CIN, "reserves_components": [n.as_schedule_entry(member)]}
    rp = reporting_period_from_fy(FY)
    contexts, facts = explicit_schedule_facts(profile, db, rp)
    by = {(f.element, f.context_id): f.value for f in facts}
    # monetary facts rounded to the filing's '000 -> equal the golden exactly
    assert by[("Reserves", "SurplusMember_I_CY")] == "41015000"
    assert by[("ProfitLossForPeriod", "SurplusMember_D_CY")] == "11861000"
    assert by[("AdditionsToReserves", "SurplusMember_D_CY")] == "11861000"
    assert by[("ChangesInReserves", "SurplusMember_D_CY")] == "11861000"
    # last year's movement and the balance a year before that, as filed
    assert by[("Reserves", "SurplusMember_I_PY")] == "29154000"
    assert by[("AdditionsToReserves", "SurplusMember_D_PY")] == "12750000"
    assert by[("Reserves", "SurplusMember_I_PPY")] == "16404000"
    golden_sigs = set(_context_signatures(etree.parse(GOLDEN).getroot()).values())
    for c in contexts:
        assert c.signature() in golden_sigs, c.id


def test_reserves_note_layouts_beyond_syeds(tmp_path, db):
    """Skynet: a block per component (opening / profit / 'Transferred to:'
    / closing), notes under the balance sheet; the accepted filing files
    'Other reserves' as a signed other addition. HPL: a list of components
    with balances only — the year's change is closing - opening."""
    import openpyxl
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = "Notes"
    rows = {1: ("", "Particulars", "", "31.03.2025", "31.03.2024"),
            2: ("Reserves and Surplus :", "", "", None, None),
            3: ("Revaluation Reserve", "", "", None, None),
            4: ("", "Revaluation Reserve as per last Balance Sheet", "", None, None),
            5: ("General Reserve :", "", "", None, None),
            6: ("", "General Reserve as per last Balance Sheet", "", 500, 400),
            7: ("", "Add: Transferred from Profit & Loss Account", "", 100, 100),
            8: ("", "Closing balance", "", 600, 500),
            9: ("Profit & Loss Account :", "", "", None, None),
            10: ("", "Opening balance", "", -270687281, -837009210),
            11: ("", "Add : Profit / (Loss) for the year", "", 68763251, 566321929),
            12: ("", "Less :  Interim dividend", "", 1000, None),
            13: ("", "Transferred to :", "", None, None),
            14: ("", "- General reserve", "", 100, 100),
            15: ("", "- Other reserves ", "", -54012084, None),
            16: ("", "Closing balance", "", -147911945, -270687281),
            18: ("", "Particulars", "", "As at", "As at")}
    for r, vals in rows.items():
        for c, v in enumerate(vals, 2):
            if v not in ("", None):
                ws.cell(r, c, v)
    p = tmp_path / "rsv.xlsx"; wb.save(p)
    general, surplus = extract_reserves(str(p))
    assert general.component_label == "General Reserve"
    assert general.cy == {"opening": 500, "other": 100, "closing": 600}
    assert reserve_component_member(surplus.component_label, db) == "SurplusMember"
    e = surplus.as_schedule_entry("SurplusMember")
    assert e["other_additions"] == -54012084 and e["dividend"] == 1000
    assert e["transfer_general_reserve"] == 100 and e["appropriations_dividend"] == 1100
    assert e["additions"] == 68763251 - 54012084
    assert e["changes"] == 68763251 - 54012084 - 1100
    assert e["ppy"] == {"reserves_closing": -837009210}
    assert surplus.rollforward_gap() not in (None, 0)     # Skynet's note doesn't add up
    assert general.rollforward_gap() == 0
    # HPL: balances only, three year columns
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = "Notes 1-9"
    ws["A1"] = "Reserves and Surplus"
    ws["C2"] = "Figures as at the end of 31/03/2024"; ws["D2"] = "Figures as at the end of 31/03/2023"
    ws["E2"] = "Figures as at the end of 31/03/2021"
    for r, (lab, cy, py) in enumerate((("Capital Reserves", 0, 0),
                                       ("Surplus", 116251984, 116477672)), 3):
        ws.cell(r, 1, lab); ws.cell(r, 3, cy); ws.cell(r, 4, py); ws.cell(r, 5, 1)
    ws["B6"] = "Total"; ws["C6"] = 116251984; ws["D6"] = 116477672
    p = tmp_path / "hpl.xlsx"; wb.save(p)
    [s] = extract_reserves(str(p))
    e = s.as_schedule_entry("SurplusMember")
    assert e["reserves_closing"] == 116251984 and e["changes"] == -225688
    assert "profit" not in e and e["py"] == {"reserves_closing": 116477672}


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
    from engine.profile import ppe_class_member, asset_schedule_facts
    rows = extract_ppe_schedule(XLSX)
    by_label = {r.label: r for r in rows}
    fur = next(r for r in rows if "furniture" in r.label.lower())
    assert fur.gross_closing == Decimal("106280")
    # a workbook class is bound to the lowest member it names (as filed)
    assert ppe_class_member("Plant & Machinery", db) == "FactoryEquipmentsMember"
    assert ppe_class_member("Vehicle", db) == "MotorVehiclesMember"

    classes = [{"member": ppe_class_member(r.label, db),
                "gross": r.gross_closing, "accumulated": r.accumulated_closing}
               for r in rows if ppe_class_member(r.label, db)]
    rp = reporting_period_from_fy(FY)
    contexts, facts = asset_schedule_facts(classes, db, rp, CIN)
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
    from engine.profile import ppe_class_member, asset_schedule_facts
    rows = extract_ppe_schedule(XLSX)
    fur = next(r for r in rows if "furniture" in r.label.lower())
    assert fur.gross_opening == Decimal("106280")           # movement columns read
    assert fur.depreciation == Decimal("23617.711999999996")
    classes = [{"member": ppe_class_member(r.label, db),
                "gross": r.gross_closing, "accumulated": r.accumulated_closing,
                "gross_opening": r.gross_opening, "additions": r.additions,
                "disposals": r.disposals,
                "accumulated_opening": r.accumulated_opening,
                "depreciation": r.depreciation}
               for r in rows if ppe_class_member(r.label, db)]
    rp = reporting_period_from_fy(FY)
    contexts, facts = asset_schedule_facts(classes, db, rp, CIN)
    by = {(f.context_id, f.element): f.value for f in facts}
    # Vehicle was acquired this year: gross addition 10,553,000
    assert by[("MotorVehiclesMember_Owned_Gross_D_CY",
               "AdditionsOtherThanThroughBusinessCombinationsTangibleAssets")] == "10553000"
    # Plant depreciation charge for the year: 10,889,000
    assert by[("FactoryEquipmentsMember_Owned_Acc_D_CY", "DepreciationTangibleAssets")] == "10889000"
    # Computer was fully disposed: gross disposal 1,000
    assert by[("ComputerEquipmentsMember_Owned_Gross_D_CY", "DisposalsTangibleAssets")] == "1000"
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


def _grid(ws, rows):
    for r, vals in rows.items():
        for c, v in enumerate(vals, 1):
            if v not in ("", None):
                ws.cell(r, c, v)


def test_ppe_schedule_layouts_beyond_syeds(tmp_path, db):
    """Skynet: 'Description' header, COST / DEPRECIATION bands over 'As on
    1st April 2024' columns, Roman-numbered classes, intangibles below.
    HPL: 'As at 31 March 2023' / 'Depreciation till 31/03/2023' headers,
    rate and net columns, numbered classes, a class with no taxonomy member."""
    import openpyxl
    from extraction.notes import extract_ppe_schedule
    from engine.profile import ppe_class_member
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = "PPE"
    _grid(ws, {
        3: ("Sch No. : F - Property, Plant and Equipment",),
        5: ("", "COST", "", "", "", "", "", "DEPRECIATION", "", "", "", "NET BLOCK"),
        6: ("Description", "As on 1st", "Additions", "Deductions", "Acquired", "Revaluations",
            "As on 31st", "As on 1st", "for the year", "Adjustments", "Upto 31st", "As at 31st", "As at 31st"),
        7: ("", "April", "during the", "during the", "through", "(Impairments)", "March,",
            "April", "", "during the", "March,", "March,", "March,"),
        8: ("", 2024, "year", "year", "business", "", 2025, 2024, "", "year", 2025, 2025, 2024),
        12: ("I. TANGIBLE ASSETS",),
        14: ("I) Computer", 18633089, 5645353, 0, 0, 0, 24278442, 16526804, 2332576, 0, 18859380, 5419062, 2106285),
        16: ("II) Electrical Equipment", 3836622, 1540753, 0, 0, 0, 5377375, 3156629, 415237, 0, 3571867, 1805508, 679992),
        26: ("II. INTANGIBLE ASSETS",),
        30: ("I) Computer Software", 2160406, 0, 0, 0, 0, 2160406, 2052386, 0, 0, 2052386, 108020, 108020)})
    p = tmp_path / "sk.xlsx"; wb.save(p)
    comp, elec = extract_ppe_schedule(str(p))
    assert (comp.label, comp.gross_opening, comp.additions, comp.gross_closing) == \
        ("Computer", 18633089, 5645353, 24278442)
    assert (comp.accumulated_opening, comp.depreciation, comp.accumulated_closing) == \
        (16526804, 2332576, 18859380)
    assert comp.source.cell == "G14"
    assert ppe_class_member(elec.label, db) == "OtherTangibleAssetsOthersMember"   # as filed
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = "10. F A"
    _grid(ws, {
        2: ("", "Fixed Assets"),
        3: ("", "Particulars", "As at 31 March 2023", "Adjustments", "", "Gross Value at the year end 31/03/2024",
            "Depreciation", "", "", "", "", "", "Net Value as on 31/03/2023", "Net Value as on 31/03/2024"),
        4: ("", "", "", "Additions", "Deletions", "", "Rate (%)", "Depreciation till  31/03/2023",
            "Depreciation for the Year 2023-24", "Depreciation on sale", "Adjusted with retained Earnings",
            "Depreciation up to 31/03/2024"),
        7: ("", "1.Sanitary & Plumbing", 9742523, 0, 0, 9742523, None, 9742522.63, 0, 0, 0, 9742522.63, 0.37, 0.37),
        8: ("", "2.Plant & Machinery", 45745641, 0, 0, 45745641, None, 44520685.46, 298381.81, 0, 0,
            44819067.27, 1224955.54, 926573.73),
        14: ("", "Total", 55488164, 0, 0, 55488164, None, 54263208.09, 298381.81, 0, 0, 54561589.9),
        22: ("", "Particulars", "Date Put", "W D V As", "Additions")})
    p = tmp_path / "hpl.xlsx"; wb.save(p)
    san, pm = extract_ppe_schedule(str(p))
    assert (pm.label, pm.gross_opening, pm.gross_closing) == ("Plant & Machinery", 45745641, 45745641)
    assert (pm.accumulated_opening, pm.depreciation, pm.accumulated_closing) == \
        (Decimal("44520685.46"), Decimal("298381.81"), Decimal("44819067.27"))
    assert pm.additions == 0 and pm.disposals == 0
    assert ppe_class_member(san.label, db) is None
    mem = ClientMemory(CIN, clients_root=str(tmp_path), db=db)
    out = generate_from_confirmed(str(p), FY, CIN, mem, db)
    assert any(f.code == "NOTE_CLASS_UNMAPPED" and "Sanitary" in f.message
               for f in out["report"].warnings)


def test_shareholders_over_five_percent_are_read_from_the_note(tmp_path):
    """HPL writes holdings as 81.95 (percent) with family holders under 5%;
    Skynet as fractions with an unlabelled total and a holder at exactly 5%
    (not 'more than'). Both: this year's columns only."""
    import openpyxl
    from extraction.notes import extract_shareholders
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = "Notes 1-9"
    _grid(ws, {
        19: ("Class Of shres/Name of Shareholders", "", "As at 31 March 2024", "", "", "As at 31 March 2023"),
        20: ("", "", "No of Shares Held ", "% Share Holding", "", "No of Shares Held ", "% Share Holding"),
        21: ("Equity Shares with voting rights",),
        23: ("", "Ramesh S Jannu", 8899005, 81.95404148130166, "", 8899005, 81.95),
        24: ("", "Rekha R Jannu", 604175, 5.564058342698474, "", 604175, 5.56),
        25: ("", "Pooja R Jannu", 14800, 0.1362983630106135, "", 14800, 0.14),
        31: ("", "Total", 10858531, 100, "", 10858531, 100)})
    p = tmp_path / "hpl.xlsx"; wb.save(p)
    got = [(h.name, h.shares, h.percentage) for h in extract_shareholders(str(p))]
    assert got == [("Ramesh S Jannu", 8899005, Decimal("0.8195")),
                   ("Rekha R Jannu", 604175, Decimal("0.0556"))]
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = "Notes"
    _grid(ws, {
        92: ("3", "Shareholding Pattern"),
        93: ("", "", "Name of the Share holders", "As at 31st March, 2025", "", "As at 31st March, 2024"),
        94: ("", "", "", "No. of Shares held", "% Holding ", "No. of Shares held", "% Holding "),
        95: ("", "", "Mr.Yang Zhijun", 9500000, 0.95, 9500000, 0.95),
        96: ("", "", "Ms.Qian Yan", 500000, 0.05, 500000, 0.05),
        97: ("", "", "", 10000000, 1, 10000000, 1)})
    p = tmp_path / "sk.xlsx"; wb.save(p)
    [h] = extract_shareholders(str(p))
    assert (h.name, h.shares, h.percentage, h.source.cell) == \
        ("Mr.Yang Zhijun", 9500000, Decimal("0.95"), "E95")


def test_balances_only_reserves_note_takes_the_profit_only_when_the_pl_ties(tmp_path, db):
    """Audit #5 N2: HPL's reserves note lists balances only. When exactly one
    component's change for the year equals the confirmed P&L profit, the
    change is the year's profit and is filed so; otherwise nothing is
    inferred."""
    import openpyxl

    def run(profit):
        wb = openpyxl.Workbook(); pl = wb.active; pl.title = "Profit and Loss"
        _grid(pl, {1: ("Particulars", "31 March 2025", "31 March 2024"),
                   2: ("Revenue from operations", 5000000, 4000000),
                   3: ("Profit for the period", profit, 4547115)})
        ws = wb.create_sheet("Notes 1-9")
        _grid(ws, {1: ("Reserves and Surplus",),
                   2: ("", "", "Figures as at 31/03/2025", "Figures as at 31/03/2024",
                       "Figures as at 31/03/2022"),
                   3: ("Capital Reserves", "", 0, 0, 1),
                   4: ("Surplus", "", 116251984, 116477672, 1),
                   5: ("", "Total", 116251984, 116477672)})
        p = tmp_path / f"hpl{profit}.xlsx"; wb.save(p)
        mem = ClientMemory(CIN, clients_root=str(tmp_path / str(profit)), db=db)
        mem.confirm("Profit for the period", "ProfitLossForPeriod", confirmed_by="cs", section="PL")
        out = generate_from_confirmed(str(p), FY, CIN, mem, db)
        return {(f.element, f.context_id): f.value for f in out["facts"]
                if f.context_id.startswith("SurplusMember")}
    by = run(-225688)
    assert by[("ProfitLossForPeriod", "SurplusMember_D_CY")] == "-226000"
    assert by[("AdditionsToReserves", "SurplusMember_D_CY")] == "-226000"
    assert by[("TransferToGeneralReserve", "SurplusMember_D_CY")] == "0"
    by = run(-100000)                                  # doesn't tie: no inference
    assert ("ProfitLossForPeriod", "SurplusMember_D_CY") not in by
    assert by[("ChangesInReserves", "SurplusMember_D_CY")] == "-226000"


def test_prefilled_shareholders_take_identity_from_last_years_filing(tmp_path):
    """Audit #5 N4: a holder found in last year's accepted filing (same first
    and last name, or same share count) takes its name, PAN and country from
    there; this year's shares and % stay the workbook's. Two holders with
    the same holding and no name match are never guessed."""
    import openpyxl
    from app.services import workbook_prefill
    p = workbook_prefill(XLSX, None, GOLDEN)["shareholders"]
    assert p["matched"] == 2
    first = p["rows"][0]
    assert first["name"] == "Syed Hidayath Ulla" and first["pan"] and first["country"]
    assert first["shares"] == 2550000 and first["percentage"] == Decimal("0.5")
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = "Notes"
    _grid(ws, {1: ("Name of shareholders", "As at 31 March 2025", ""),
               2: ("", "No. of shares", "% holding"),
               3: ("A Kumar", 2550, 0.5), 4: ("B Rao", 2550, 0.5)})
    x = tmp_path / "same.xlsx"; wb.save(x)
    p = workbook_prefill(str(x), None, GOLDEN)["shareholders"]   # golden: 2550 each
    assert p["matched"] == 0 and [r["name"] for r in p["rows"]] == ["A Kumar", "B Rao"]


def _lakhs_workbook(tmp_path, ppe_sheet_unit=100000, inventories_total=None):
    """Skynet FY 2023-24: statements AND notes written in lakhs on the
    balance-sheet sheet, the fixed-assets schedule on its own sheet."""
    import openpyxl
    wb = openpyxl.Workbook(); bs = wb.active; bs.title = "Balance Sheet"
    _grid(bs, {1: ("", "", "Particulars", "", "", "31.03.2024", "31.03.2023"),
               2: ("", "", "Share capital", "", "", 1000, 1000),
               3: ("", "", "Reserves and surplus", "", "", -2706.8728, -8370.0921),
               4: ("", "", "Property, plant and equipment", "", "", 31.5058, 31.5058),
               5: ("", "", "Inventories", "", "", 3240.6236, 1837.9864),
               6: ("", "", "Trade receivables", "", "", 21032.83, 19525.64),
               7: ("", "", "Total", "", "", 21798.09, 11284.89),
               8: ("", "", "Particulars", "", "", "31.03.2024", "31.03.2023"),
               9: ("", "Share Capital",),
               10: ("", "Authorised :",), 11: ("10000000", "", "(2023 : 10,000,000) Equity shares", "", "", 1000, 1000),
               12: ("", "Issued, Subscribed & Paid-Up :",), 13: ("10000000", "", "(2023 : 10,000,000) Equity shares", "", "", 1000, 1000),
               15: ("", "Shareholding Pattern",),
               16: ("", "", "Name of the Share holders", "As at 31st March, 2024", "", "As at 31st March, 2023"),
               17: ("", "", "", "No. of Shares held", "% Holding ", "No. of Shares held", "% Holding "),
               18: ("", "", "Mr.Yang Zhijun", 95, 0.95, 95, 0.95),
               19: ("", "", "Ms.Qian Yan", 5, 0.05, 5, 0.05),
               20: ("", "", "", 100, 1, 100, 1),
               22: ("", "Reserves and Surplus :",),
               23: ("", "Profit & Loss Account :",),
               24: ("", "", "Opening balance", "", "", -8370.0921, -11000),
               25: ("", "", "Add : Profit / (Loss) for the year", "", "", 5663.2193, 2629.9079),
               26: ("", "", "Closing balance", "", "", -2706.8728, -8370.0921),
               27: ("", "", "Particulars", "", "", "As at", "As at"),
               28: ("", "Inventories",),
               29: ("", "", "Stock In Trade", "", "", 3240.6236, 1837.9864),
               30: ("", "", "", "", "", inventories_total if inventories_total is not None else 3240.6236, 1837.9864)})
    fa = wb.create_sheet("FASSETS"); u = ppe_sheet_unit
    _grid(fa, {5: ("", "COST", "", "", "", "", "", "DEPRECIATION"),
               6: ("Description", "As on 1st", "Additions", "Deductions", "Acquired", "Revaluations",
                   "As on 31st", "As on 1st", "for the year", "Adjustments", "Upto 31st"),
               8: ("", 2023, "year", "year", "business", "", 2024, 2023, "", "year", 2024),
               12: ("I. TANGIBLE ASSETS",),
               14: ("I) Furniture", 10728268 / u, 0, 0, 0, 0, 10728268 / u, 8905701 / u, 0, 0, 8905701 / u),
               16: ("II) Vehicle", 2421757 / u, 0, 0, 0, 0, 2421757 / u, 1093744 / u, 0, 0, 1093744 / u),
               26: ("II. INTANGIBLE ASSETS",)})
    p = tmp_path / "lakhs.xlsx"; wb.save(p)
    return str(p)


LAKHS_CFG = {"BS": {"sheet": "Balance Sheet", "scale": 100000},
             "PL": {"sheet": None, "scale": 100000}, "CFS": {"sheet": None, "scale": 100000}}


def _confirm_bs(mem):
    for lab, el in (("Share capital", "ShareCapital"), ("Reserves and surplus", "ReservesAndSurplus"),
                    ("Property, plant and equipment", "TangibleAssets"), ("Inventories", "Inventories"),
                    ("Trade receivables", "TradeReceivables")):
        mem.confirm(lab, el, confirmed_by="cs", section="BS")


def test_note_year_columns_never_read_a_figure_as_a_year(tmp_path):
    """Skynet's inventories note took last year's column because 19525.64
    (trade receivables, beside it) read as the year 1952."""
    from extraction.notes import extract_inventories
    x = _lakhs_workbook(tmp_path)
    n = extract_inventories(x, {"Balance Sheet"})
    assert n.value == Decimal("3240.6236") and n.source.cell == "F29"
    assert n.total == Decimal("3240.6236")


def test_notes_on_a_lakhs_statement_sheet_file_in_rupees_and_tie(tmp_path, db):
    """Skynet FY 2023-24: every note figure filed as 0 (lakhs rounded to
    lakhs) and shares issued as 100. Notes take the statement's confirmed
    scale and must tie to the statement line they break down."""
    from app.services import note_schedule_summary
    x = _lakhs_workbook(tmp_path)
    mem = ClientMemory(CIN, clients_root=str(tmp_path), db=db)
    _confirm_bs(mem)
    out = generate_from_confirmed(x, FY, CIN, mem, db, overrides=LAKHS_CFG)
    by = {(f.element, f.context_id): f.value for f in out["facts"]}
    assert by[("ShareCapital", "EquityShares1Member_I_CY")] == "100000000"
    assert by[("NumberOfSharesIssued", "EquityShares1Member_I_CY")] == "10000000"
    assert by[("Inventories", "StockInTradeMember_I_CY")] == "324062000"
    assert by[("Reserves", "SurplusMember_I_CY")] == "-270687000"
    assert by[("Reserves", "SurplusMember_I_PY")] == "-837009000"
    # the fixed-assets sheet (lakhs, its own sheet) ties to the PPE line -> scaled
    assert by[("TangibleAssets", "FurnitureAndFixturesMember_Owned_Gross_I_CY")] == "10728000"
    # nothing about units or ties; this note states no par value, and that is said
    notes = [f for f in out["report"].warnings if f.code.startswith("NOTE_")]
    assert {f.code for f in notes} == {"NOTE_NOT_FILED"}
    assert any("par value is not stated" in f.message for f in notes)
    assert ("NumberOfSharesPaidUp", "EquityShares1Member_I_CY") not in by
    units = {s["title"]: s["unit"] for s in note_schedule_summary(x, db, LAKHS_CFG, mem)}
    assert all(u["ok"] for u in units.values()), units
    assert "lakhs (x 100,000)" in units["Share capital"]["text"]
    assert "ties to the ShareCapital line" in units["Share capital"]["text"]


def test_a_note_that_ties_at_no_scale_is_not_filed_and_a_differing_one_is_flagged(tmp_path, db):
    x = _lakhs_workbook(tmp_path, ppe_sheet_unit=7, inventories_total=3300)   # PPE in no known unit
    mem = ClientMemory(CIN, clients_root=str(tmp_path), db=db)
    _confirm_bs(mem)
    out = generate_from_confirmed(x, FY, CIN, mem, db, overrides=LAKHS_CFG)
    codes = {(f.code, f.message.split(":")[0]) for f in out["report"].warnings if f.code.startswith("NOTE_")}
    assert ("NOTE_NOT_TIED", "Fixed assets note") in codes
    assert ("NOTE_DIFFERS", "Inventories note") in codes       # on the statement sheet: filed, flagged
    assert not any(f.context_id.startswith("FurnitureAndFixturesMember") for f in out["facts"])
    assert any(f.context_id == "StockInTradeMember_I_CY" for f in out["facts"])


def test_shareholder_counts_on_a_lakhs_sheet_are_scaled(tmp_path):
    from app.services import workbook_prefill
    x = _lakhs_workbook(tmp_path)
    rows = workbook_prefill(x, LAKHS_CFG)["shareholders"]["rows"]
    assert [(r["name"], r["shares"], r["percentage"]) for r in rows] == \
        [("Mr.Yang Zhijun", 9500000, Decimal("0.95"))]


def test_the_previous_years_opening_instant_is_its_own_date():
    """The two-years-ago instant (I_PPY: a reserve's opening balance for the
    prior year) was dated the same as the prior year's closing, so Reserves
    filed two values for one period (DUPLICATE_CONFLICT on every client)."""
    from datetime import date
    from app.services import reporting_period_from_fy
    rp = reporting_period_from_fy("2024-25")
    assert (rp.ppy_end, rp.py_end, rp.cy_end) == (date(2023, 3, 31), date(2024, 3, 31), date(2025, 3, 31))
    assert rp.ppy_end == rp.py_start - __import__("datetime").timedelta(days=1)
