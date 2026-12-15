"""Note schedules as the accepted filings carry them (Stream N2): the class
movement totals, the net level, the classes above a workbook class and the
company totals (the hierarchy of the note's own role), the previous-year
column, the intangible section, and share-capital detail — and what must be
withheld when the workbook does not bear a figure out. Synthetic workbooks
only."""

import json
from decimal import Decimal

import openpyxl
import pytest

from app.services import (confirm_classification, generate_from_confirmed,
                          note_schedule_summary, reporting_period_from_fy)
from engine.profile import (DEFAULT_FIELDS, _ppe_cfg, asset_schedule_facts, classified_facts,
                            domain_parents, explicit_schedule_facts, load_explicit_schedules)
from extraction.notes import (extract_intangible_schedule, extract_ppe_schedule,
                              extract_share_capital, note_totals)
from matcher.memory import ClientMemory
from tests.test_notes import _grid

CIN = "U51909KA2021PTC153732"
FY = "2024-25"
ADD = "AdditionsOtherThanThroughBusinessCombinationsTangibleAssets"
ROLE = "http://www.icai.org/xbrl/taxonomy/role/in-gaap/"
CFG = {"BS": {"sheet": "Balance Sheet", "scale": 1},
       "PL": {"sheet": None, "scale": 1}, "CFS": {"sheet": None, "scale": 1}}


def _by(facts):
    return {(f.context_id, f.element): f.value for f in facts}


def _warned(out, code):
    return [f.message for f in out["report"].warnings if f.code == code]


# ------------------------------------------------------------ the hierarchy
def test_the_hierarchy_is_the_notes_own_role_never_another_notes(db):
    p, odd = domain_parents(db, "ClassesOfTangibleAssetsAxis", [ROLE + "NotesTangibleAssets"])
    assert p["MotorVehiclesMember"] == "VehiclesMember" and not odd
    assert p["VehiclesMember"] is None            # directly under the company total
    assert p["FactoryEquipmentsMember"] == "PlantAndEquipmentMember"
    assert domain_parents(db, "ClassesOfShareCapitalAxis",
                          [ROLE + "NotesShareCapital"])[0]["EquityShares1Member"] == "EquitySharesMember"
    # the reviewer's case: an inter-corporate deposit is a DEPOSIT in the
    # borrowings note; another note draws it under loans and advances
    axis = "ClassificationOfBorrowingsAxis"
    own = [ROLE + "NotesBorrowings"]
    p, odd = domain_parents(db, axis, own)
    assert p["IntercorporateDepositsMember"] == "DepositsMember" and not odd
    # two roles that disagree: no single parent -> said, never picked
    both = own + [ROLE + "NotesSubclassificationAndNotesOnLiabilitiesAndAssets3"]
    assert "IntercorporateDepositsMember" in domain_parents(db, axis, both)[1]
    # fail closed: no role, an unknown role, a role that does not carry the axis
    for roles in (None, [], [ROLE + "NoSuchRoleInvented"], [ROLE + "NotesTangibleAssets"]):
        with pytest.raises(LookupError):
            domain_parents(db, axis, roles)


def _icd(roles):
    G = "in-gaap:"
    return [{"element": "Borrowings", "value": 500000,
             "rollup_axis": G + "ClassificationOfBorrowingsAxis", "rollup_roles": roles,
             "members": {G + "ClassificationBasedOnTimePeriodAxis": G + "LongTermMember",
                         G + "ClassificationOfBorrowingsAxis": G + "IntercorporateDepositsMember",
                         G + "SubclassificationOfBorrowingsAxis": G + "UnsecuredBorrowingsMember"}}]


def test_a_classified_deposit_rolls_up_under_deposits_or_not_at_all(db):
    rp = reporting_period_from_fy(FY)
    said = []
    by = _by(classified_facts(_icd([ROLE + "NotesBorrowings"]), db, rp, CIN, issues=said)[1])
    lt, uns = "LongTermMember", "UnsecuredBorrowingsMember"
    assert by[(f"{lt}_DepositsMember_{uns}_I_CY", "Borrowings")] == "500000"
    assert (f"{lt}_OtherLoansAndAdvancesMember_{uns}_I_CY", "Borrowings") not in by
    assert by[(f"{lt}_{uns}_I_CY", "Borrowings")] == "500000" and not said
    # a hierarchy that gives it two parents: filed on its own and in the total only
    both = [ROLE + "NotesBorrowings", ROLE + "NotesSubclassificationAndNotesOnLiabilitiesAndAssets3"]
    by = _by(classified_facts(_icd(both), db, rp, CIN, issues=said)[1])
    assert set(by) == {(f"{lt}_IntercorporateDepositsMember_{uns}_I_CY", "Borrowings"),
                       (f"{lt}_{uns}_I_CY", "Borrowings")}
    assert [code for code, _ in said] == ["NOTE_CLASS_AMBIGUOUS"]


# ------------------------------------------------------------ asset schedule
ROWS = [
    {"member": "FurnitureAndFixturesMember", "label": "Furniture", "gross_opening": 1000400,
     "additions": 200400, "disposals": 0, "gross": 1200800, "accumulated_opening": 400400,
     "depreciation": 100400, "accumulated": 500800},
    {"member": "MotorVehiclesMember", "label": "Vehicle", "gross_opening": 500000, "additions": 0,
     "disposals": 100000, "gross": 400000, "accumulated_opening": 100000, "depreciation": 50000,
     "accumulated": 150000},
    {"member": "FactoryEquipmentsMember", "label": "Plant", "gross_opening": 300000, "additions": 0,
     "disposals": 0, "gross": 300000, "accumulated_opening": 0, "depreciation": 30000,
     "accumulated": 30000},
]


def test_a_class_files_its_movement_total_and_the_net_level(db):
    rp = reporting_period_from_fy(FY)
    ctxs, facts = asset_schedule_facts(ROWS, db, rp, CIN)
    by = _by(facts)
    fur = "FurnitureAndFixturesMember_Owned"
    # each figure rounded first; the closing balance is opening + the year's
    # movements in those rounded parts (1,000 + 200), not 1,200,800 rounded
    assert by[(f"{fur}_Gross_I_PY", "TangibleAssets")] == "1000000"
    assert by[(f"{fur}_Gross_I_CY", "TangibleAssets")] == "1200000"
    assert by[(f"{fur}_Acc_I_CY", "TangibleAssets")] == "500000"
    assert by[(f"{fur}_I_CY", "TangibleAssets")] == "700000"          # gross - accumulated
    assert by[(f"{fur}_Gross_D_CY", ADD)] == "200000"
    assert by[(f"{fur}_Gross_D_CY", "ChangesInTangibleAssets")] == "200000"
    assert by[(f"{fur}_Acc_D_CY", "DepreciationTangibleAssets")] == "100000"
    assert by[(f"{fur}_Acc_D_CY", "ChangesInTangibleAssets")] == "100000"
    # at the net level: additions as at gross, the charge negative, both in the total
    assert by[(f"{fur}_D_CY", ADD)] == "200000"
    assert by[(f"{fur}_D_CY", "DepreciationTangibleAssets")] == "-100000"
    assert by[(f"{fur}_D_CY", "ChangesInTangibleAssets")] == "100000"
    veh = "MotorVehiclesMember_Owned"
    assert by[(f"{veh}_Gross_D_CY", "DisposalsTangibleAssets")] == "100000"
    assert by[(f"{veh}_Gross_D_CY", "DisposalsTangibleAssetsOthers")] == "100000"
    assert by[(f"{veh}_Gross_D_CY", "ChangesInTangibleAssets")] == "-100000"
    assert by[(f"{veh}_D_CY", "ChangesInTangibleAssets")] == "-150000"
    # a nil movement of a class that ties is filed as 0 (MCA V5.1 requires the
    # whole movement grid), as are the movement types the schedule has no
    # column for; no rollup was asked for
    assert by[(f"{veh}_Gross_D_CY", ADD)] == "0"
    assert by[(f"{veh}_Gross_D_CY", "RevaluationIncreaseDecreaseTangibleAssets")] == "0"
    assert by[(f"{veh}_Acc_D_CY", "ImpairmentLossRecognisedInProfitOrLossTangibleAssets")] == "0"
    assert (f"{veh}_Gross_D_CY", "DepreciationTangibleAssets") not in by   # not a gross movement
    assert not any(c.startswith(("VehiclesMember", "PlantAndEquipmentMember", "TangibleAssets_"))
                   or c in ("D_CY", "I_CY") for c, _ in by)
    # one context per class x carrying amount x period, every member from the DB
    assert len({c.id for c in ctxs}) == len(ctxs)
    assert all(db.element(d.member.split(":")[-1]) for c in ctxs for d in c.dims)


def test_a_complete_schedule_also_files_the_classes_above_and_the_company_totals(db):
    rp = reporting_period_from_fy(FY)
    by = _by(asset_schedule_facts(ROWS, db, rp, CIN, rollup=True)[1])
    # the class above a filed class, from the note's own hierarchy
    for leaf, parent in (("MotorVehiclesMember", "VehiclesMember"),
                         ("FactoryEquipmentsMember", "PlantAndEquipmentMember")):
        mine = {(c[len(leaf):], e): v for (c, e), v in by.items() if c.startswith(leaf)}
        up = {(c[len(parent):], e): v for (c, e), v in by.items() if c.startswith(parent)}
        assert mine and up == mine
    # company totals: sums of the rounded classes, no class dimension
    assert by[("TangibleAssets_Gross_I_CY", "TangibleAssets")] == "1900000"
    assert by[("TangibleAssets_Gross_I_PY", "TangibleAssets")] == "1800000"
    assert by[("TangibleAssets_Acc_I_CY", "TangibleAssets")] == "680000"
    assert by[("TangibleAssets_Gross_D_CY", "ChangesInTangibleAssets")] == "100000"
    assert by[("TangibleAssets_Acc_D_CY", "ChangesInTangibleAssets")] == "180000"
    # net movements of the company land in the plain period context and add up
    assert by[("D_CY", ADD)] == "200000"
    assert by[("D_CY", "DisposalsTangibleAssets")] == "100000"
    assert by[("D_CY", "DepreciationTangibleAssets")] == "-180000"
    assert by[("D_CY", "ChangesInTangibleAssets")] == "-80000"
    assert Decimal(by[("D_CY", "ChangesInTangibleAssets")]) == \
        Decimal(by[("D_CY", ADD)]) + Decimal(by[("D_CY", "DepreciationTangibleAssets")]) \
        - Decimal(by[("D_CY", "DisposalsTangibleAssets")])
    # the net company balance is the balance sheet's own line: never filed here
    assert ("I_CY", "TangibleAssets") not in by and ("I_PY", "TangibleAssets") not in by


def test_two_classes_under_one_parent_add_up(db):
    rp = reporting_period_from_fy(FY)
    rows = [dict(ROWS[2]), dict(ROWS[2], member="OtherPlantAndEquipmentMember", gross=200000,
                                gross_opening=200000, depreciation=20000, accumulated=20000)]
    by = _by(asset_schedule_facts(rows, db, rp, CIN, rollup=True)[1])
    assert by[("PlantAndEquipmentMember_Owned_Gross_I_CY", "TangibleAssets")] == "500000"
    assert by[("PlantAndEquipmentMember_Owned_Acc_D_CY", "DepreciationTangibleAssets")] == "50000"


def test_the_net_disposal_is_net_of_the_depreciation_written_back(db):
    """review6/probe1: cost 10L, disposal 2L at cost, 1.5L of depreciation
    written back on it. Net disposal is 50,000 — never the gross 2,00,000."""
    rp = reporting_period_from_fy(FY)
    row = dict(member="FactoryEquipmentsMember", label="Plant", gross_opening=1000000, additions=0,
               disposals=200000, gross=800000, accumulated_opening=400000, depreciation=100000,
               accumulated=350000)
    said = []
    by = _by(asset_schedule_facts([dict(row, accumulated_disposals=150000)], db, rp, CIN,
                                  rollup=True, issues=said)[1])
    for ctx in ("FactoryEquipmentsMember_Owned_D_CY", "PlantAndEquipmentMember_Owned_D_CY", "D_CY"):
        assert by[(ctx, "DisposalsTangibleAssets")] == "50000"
        assert by[(ctx, "DisposalsTangibleAssetsOthers")] == "50000"
        assert by[(ctx, "DepreciationTangibleAssets")] == "-100000"
        assert by[(ctx, "ChangesInTangibleAssets")] == "-150000"      # 650,000 -> 450,000 net
    leaf = "FactoryEquipmentsMember_Owned"
    assert by[(f"{leaf}_Gross_D_CY", "DisposalsTangibleAssets")] == "200000"
    assert by[(f"{leaf}_Acc_I_CY", "TangibleAssets")] == "350000"
    assert by[(f"{leaf}_I_CY", "TangibleAssets")] == "450000"
    # the accepted filings show no element for the write-back: none is
    # invented, and an accumulated total that would not add up is not filed
    assert by[(f"{leaf}_Acc_D_CY", "DepreciationTangibleAssets")] == "100000"
    assert (f"{leaf}_Acc_D_CY", "ChangesInTangibleAssets") not in by
    assert (f"{leaf}_Acc_D_CY", "DisposalsTangibleAssets") not in by
    assert not said
    # the write-back is not in the schedule's columns (the probe as sent): the
    # accumulated side does not roll forward, so NOTHING is filed at net
    # movement for the class, the class above or the company — and it is said
    by = _by(asset_schedule_facts([row], db, rp, CIN, rollup=True, issues=said)[1])
    assert not [k for k in by if k[0] in ("D_CY", f"{leaf}_D_CY", "PlantAndEquipmentMember_Owned_D_CY")]
    assert by[(f"{leaf}_Gross_D_CY", "DisposalsTangibleAssets")] == "200000"   # the gross side holds
    assert by[(f"{leaf}_I_CY", "TangibleAssets")] == "450000"                  # balances as written
    assert [c for c, _ in said] == ["NOTE_ROLLFORWARD"]
    assert "'Plant'" in said[0][1] and "depreciation" in said[0][1] and "cost" not in said[0][1]


def test_a_schedule_that_does_not_roll_forward_files_no_movement_total(db):
    """A revaluation the reader does not take: the closing is the figure as
    written, and neither the class nor anything above it carries a total
    movement or a net-level movement. No opening column: no opening filed."""
    rp = reporting_period_from_fy(FY)
    odd = dict(ROWS[0], gross=1500800)                       # +300,000 unexplained
    said = []
    by = _by(asset_schedule_facts([odd, ROWS[1]], db, rp, CIN, rollup=True, issues=said)[1])
    fur = "FurnitureAndFixturesMember_Owned"
    assert by[(f"{fur}_Gross_I_CY", "TangibleAssets")] == "1501000"
    assert (f"{fur}_Gross_D_CY", "ChangesInTangibleAssets") not in by
    assert by[(f"{fur}_Gross_D_CY", ADD)] == "200000"                           # as the column says
    assert by[(f"{fur}_Acc_D_CY", "ChangesInTangibleAssets")] == "100000"      # that side holds
    assert not [k for k in by if k[0] in (f"{fur}_D_CY", "D_CY")]              # nothing at net
    assert by[("MotorVehiclesMember_Owned_D_CY", "ChangesInTangibleAssets")] == "-150000"
    assert ("TangibleAssets_Gross_D_CY", "ChangesInTangibleAssets") not in by
    assert by[("TangibleAssets_Gross_D_CY", ADD)] == "200000"
    assert len(said) == 1 and "'Furniture'" in said[0][1] and "cost" in said[0][1]
    bare = {"member": "LandMember", "label": "Land", "gross": 900000, "accumulated": 0}
    said = []
    by = _by(asset_schedule_facts([bare, ROWS[1]], db, rp, CIN, rollup=True, issues=said)[1])
    assert by[("LandMember_Owned_Gross_I_CY", "TangibleAssets")] == "900000"
    assert not any(c.startswith("LandMember") and c.endswith("I_PY") for c, _ in by)
    assert ("TangibleAssets_Gross_I_PY", "TangibleAssets") not in by            # would be short
    assert by[("TangibleAssets_Gross_I_CY", "TangibleAssets")] == "1300000"
    assert not said                                           # no movement there to withhold


# ------------------------------------------------------------ workbook -> filing
def _workbook(tmp_path, extra_rows=None, bs_lines=None, intangible=True, acc_col="Adjustments",
              vehicle=(500000, 0, 100000, 0, 0, 400000, 100000, 50000, 0, 150000)):
    wb = openpyxl.Workbook(); bs = wb.active; bs.title = "Balance Sheet"
    lines = bs_lines or [("Property, plant and equipment", 1220000, 1300000),
                         ("Intangible assets", 40000, 50000)]
    _grid(bs, {1: ("", "", "Particulars", "", "", "31.03.2025", "31.03.2024"),
               **{2 + i: ("", "", lab, "", "", cy, py) for i, (lab, cy, py) in enumerate(lines)},
               2 + len(lines): ("", "", "Total", "", "", sum(l[1] for l in lines), sum(l[2] for l in lines))})
    fa = wb.create_sheet("FA")
    rows = {5: ("", "COST", "", "", "", "", "", "DEPRECIATION"),
            6: ("Description", "As on 1st", "Additions", "Deductions", "Acquired", "Revaluations",
                "As on 31st", "As on 1st", "for the year", acc_col, "Upto 31st"),
            8: ("", 2024, "year", "year", "business", "", 2025, 2024, "", "year", 2025),
            12: ("I. TANGIBLE ASSETS",),
            14: ("I) Furniture", 1000400, 200400, 0, 0, 0, 1200800, 400400, 100400, 0, 500800),
            16: ("II) Vehicle", *vehicle),
            18: ("III) Plant & Machinery", 300000, 0, 0, 0, 0, 300000, 0, 30000, 0, 30000),
            **(extra_rows or {}),
            26: ("II. INTANGIBLE ASSETS",),
            36: ("Total", 0, 0, 0, 0, 0, 0, 0, 0, 0, 0)}
    if intangible:
        rows.update({28: ("A) Goodwill", 0, 0, 0, 0, 0, 0, 0, 0, 0, 0),
                     30: ("I) Computer Software", 90000, 0, 0, 0, 0, 90000, 40000, 10000, 0, 50000)})
    _grid(fa, rows)
    p = tmp_path / "fa.xlsx"; wb.save(p)
    return str(p)


def _generate(x, tmp_path, db, confirm, classify=()):
    import tempfile                      # a fresh client each time: nothing confirmed carries over
    mem = ClientMemory(CIN, clients_root=tempfile.mkdtemp(dir=str(tmp_path)), db=db)
    for lab, el in confirm:
        mem.confirm(lab, el, confirmed_by="cs", section="BS")
    for label, element, members in classify:
        confirm_classification(mem, label, element, members, confirmed_by="cs")
    return generate_from_confirmed(x, FY, CIN, mem, db, overrides=CFG)


BOTH = (("Property, plant and equipment", "TangibleAssets"), ("Intangible assets", "IntangibleAssets"))
WRITE_BACK = "On deductions"          # a depreciation-side column this reader takes


def test_the_intangible_section_is_read_apart_from_the_tangible_classes(tmp_path):
    x = _workbook(tmp_path)
    assert [a.label for a in extract_ppe_schedule(x)] == ["Furniture", "Vehicle", "Plant & Machinery"]
    good, soft = extract_intangible_schedule(x)
    assert (soft.label, soft.gross_closing, soft.accumulated_closing, soft.source.cell) == \
        ("Computer Software", 90000, 50000, "G30")
    assert good.gross_closing == 0
    assert extract_intangible_schedule(_workbook(tmp_path, intangible=False)) == []


def test_a_schedule_that_ties_files_parents_totals_and_its_intangible_section(tmp_path, db):
    out = _generate(_workbook(tmp_path), tmp_path, db, BOTH)
    by = _by(out["facts"])
    assert by[("VehiclesMember_Owned_Gross_I_CY", "TangibleAssets")] == "400000"
    assert by[("PlantAndEquipmentMember_Owned_I_CY", "TangibleAssets")] == "270000"
    assert by[("TangibleAssets_Gross_I_CY", "TangibleAssets")] == "1900000"
    assert by[("D_CY", "ChangesInTangibleAssets")] == "-80000"
    # the intangible section: balances by class and in total, under the bound sub-class
    soft = "ComputerSoftwareMember_InternallyGeneratedIntangible"
    assert by[(f"{soft}_Gross_I_CY", "IntangibleAssets")] == "90000"
    assert by[(f"{soft}_Acc_I_CY", "IntangibleAssets")] == "50000"
    assert by[(f"{soft}_I_CY", "IntangibleAssets")] == "40000"
    assert by[(f"{soft}_I_PY", "IntangibleAssets")] == "50000"
    assert by[("IntangibleAssets_Gross_I_CY", "IntangibleAssets")] == "90000"
    assert not any(c.startswith("GoodwillMember") for c, _ in by)       # a class with no figure
    # the intangible movement grid (MCA V5.1): the year's amortisation from the
    # schedule, every other movement type nil because the class ties
    assert by[(f"{soft}_Acc_D_CY", "AmortizationIntangibleAssets")] == "10000"
    assert by[(f"{soft}_D_CY", "AmortizationIntangibleAssets")] == "-10000"
    assert by[(f"{soft}_D_CY", "ChangesInIntangibleAssets")] == "-10000"
    assert by[(f"{soft}_Gross_D_CY", "RevaluationIncreaseDecreaseIntangibleAssets")] == "0"
    assert (f"{soft}_Gross_D_CY", "AmortizationIntangibleAssets") not in by
    # nothing the validators object to in what was added
    assert not [f for f in out["report"].errors
                if f.element in ("ChangesInTangibleAssets", "DisposalsTangibleAssets")]
    assert {f.code for f in out["report"].warnings if f.code.startswith("NOTE_")} == \
        {"NOTE_SUBCLASS_ASSUMED"}


def test_the_sub_class_the_workbook_never_states_is_said_every_time(tmp_path, db):
    x = _workbook(tmp_path)
    label = next(l["label"] for l in db.labels("InternallyGeneratedIntangibleAssetsMember")
                 if l["role"] == "label" and l["lang"] == "en").replace(" [Member]", "")
    assert label and "[" not in label
    (msg,) = _warned(_generate(x, tmp_path, db, BOTH), "NOTE_SUBCLASS_ASSUMED")
    assert label in msg and "the workbook does not say" in msg and "purchased" in msg
    # ...and where the CS looks at the notes
    mem = ClientMemory(CIN, clients_root=str(tmp_path), db=db)
    sec = next(s for s in note_schedule_summary(x, db, CFG, mem) if "Intangible" in s["title"])
    assert label in sec["sub_class"] and label in sec["unit"]["text"]
    assert [r["label"] for r in sec["rows"]] == ["Computer Software"]
    # not filed (it does not tie to an unconfirmed line) -> nothing to say
    assert not _warned(_generate(x, tmp_path, db, BOTH[:1]), "NOTE_SUBCLASS_ASSUMED")


def test_without_proof_of_completeness_only_the_rows_are_filed(tmp_path, db):
    # the tangible line is not confirmed: rows as before, nothing above them;
    # the intangible section is not filed at all without its tie
    by = _by(_generate(_workbook(tmp_path), tmp_path, db, ())["facts"])
    assert by[("MotorVehiclesMember_Owned_Gross_I_CY", "TangibleAssets")] == "400000"
    assert by[("MotorVehiclesMember_Owned_D_CY", "ChangesInTangibleAssets")] == "-150000"
    assert not any(c.startswith(("VehiclesMember", "TangibleAssets_", "ComputerSoftwareMember",
                                 "IntangibleAssets_")) for c, _ in by)
    assert ("D_CY", "ChangesInTangibleAssets") not in by


def test_an_unmapped_class_keeps_parents_and_totals_out_and_says_so(tmp_path, db):
    extra = {20: ("IV) Sanitary & Plumbing", 5000, 0, 0, 0, 0, 5000, 5000, 0, 0, 5000)}
    out = _generate(_workbook(tmp_path, extra), tmp_path, db, BOTH)       # nets to nil: still ties
    by = _by(out["facts"])
    assert by[("MotorVehiclesMember_Owned_Gross_I_CY", "TangibleAssets")] == "400000"
    assert not any(c.startswith(("VehiclesMember", "PlantAndEquipmentMember", "TangibleAssets_"))
                   for c, _ in by)
    assert ("D_CY", "ChangesInTangibleAssets") not in by
    (msg,) = _warned(out, "NOTE_CLASS_UNMAPPED")
    assert "Sanitary" in msg and "left out too" in msg
    assert by[("IntangibleAssets_Gross_I_CY", "IntangibleAssets")] == "90000"   # its own section is whole


def test_the_workbooks_write_back_column_is_read_and_filed_net(tmp_path, db):
    veh = (500000, 0, 100000, 0, 0, 400000, 100000, 50000, 30000, 120000)   # 30,000 written back
    lines = [("Property, plant and equipment", 1250000, 1300000), ("Intangible assets", 40000, 50000)]
    x = _workbook(tmp_path, bs_lines=lines, acc_col=WRITE_BACK, vehicle=veh)
    v = next(a for a in extract_ppe_schedule(x) if a.label == "Vehicle")
    assert (v.disposals, v.accumulated_disposals, v.accumulated_closing) == (100000, 30000, 120000)
    out = _generate(x, tmp_path, db, BOTH)
    by = _by(out["facts"])
    for ctx in ("MotorVehiclesMember_Owned_D_CY", "VehiclesMember_Owned_D_CY", "D_CY"):
        assert by[(ctx, "DisposalsTangibleAssets")] == "70000"            # 100,000 - 30,000
    assert by[("MotorVehiclesMember_Owned_Gross_D_CY", "DisposalsTangibleAssets")] == "100000"
    assert by[("D_CY", "ChangesInTangibleAssets")] == "-50000"             # 1,300,000 -> 1,250,000
    assert not _warned(out, "NOTE_ROLLFORWARD")
    # the same figures with the write-back in a column the reader does not
    # take ("Adjustments"): nothing at net movement for it or above, and said
    out = _generate(_workbook(tmp_path, bs_lines=lines, vehicle=veh), tmp_path, db, BOTH)
    by = _by(out["facts"])
    assert not [k for k in by if k[0] in ("MotorVehiclesMember_Owned_D_CY", "VehiclesMember_Owned_D_CY")]
    assert not [k for k in by if k[0] == "D_CY" and k[1].endswith("TangibleAssets")]
    assert by[("FurnitureAndFixturesMember_Owned_D_CY", "ChangesInTangibleAssets")] == "100000"
    (msg,) = _warned(out, "NOTE_ROLLFORWARD")
    assert "'Vehicle'" in msg


CLOSED = ("-", 0, 80000, 0, 0, "-", 50000, 0, 50000, "-")     # disposed in full: no closing balance


def test_a_class_closed_out_in_the_year_stays_in_the_schedule(tmp_path, db):
    lines = [("Property, plant and equipment", 1220000, 1330000), ("Intangible assets", 40000, 50000)]
    row = (80000, 0, 80000, 0, 0, "-", 50000, 0, 50000, "-")
    x = _workbook(tmp_path, {20: ("IV) Computer", *row)}, bs_lines=lines, acc_col=WRITE_BACK)
    comp = next(a for a in extract_ppe_schedule(x) if a.label == "Computer")
    assert (comp.gross_opening, comp.disposals, comp.gross_closing, comp.accumulated_closing) == \
        (80000, 80000, 0, 0)
    by = _by(_generate(x, tmp_path, db, BOTH)["facts"])
    leaf = "ComputerEquipmentsMember_Owned"
    assert by[(f"{leaf}_Gross_I_PY", "TangibleAssets")] == "80000"
    assert by[(f"{leaf}_Gross_I_CY", "TangibleAssets")] == "0"
    assert by[(f"{leaf}_Gross_D_CY", "DisposalsTangibleAssets")] == "80000"
    assert by[(f"{leaf}_D_CY", "DisposalsTangibleAssets")] == "30000"
    # the company's opening balances and disposals include it
    assert by[("TangibleAssets_Gross_I_PY", "TangibleAssets")] == "1880000"
    assert by[("TangibleAssets_Acc_I_PY", "TangibleAssets")] == "550000"
    assert by[("TangibleAssets_Gross_D_CY", "DisposalsTangibleAssets")] == "180000"
    assert by[("D_CY", "DisposalsTangibleAssets")] == "130000"
    # the same row under a caption with no class: it has figures, so nothing
    # above the rows is filed and the warning says so
    x = _workbook(tmp_path, {20: ("IV) Sanitary & Plumbing", *row)}, bs_lines=lines, acc_col=WRITE_BACK)
    out = _generate(x, tmp_path, db, BOTH)
    by = _by(out["facts"])
    assert not any(c.startswith(("VehiclesMember", "TangibleAssets_")) for c, _ in by)
    assert ("D_CY", "DisposalsTangibleAssets") not in by
    assert "left out too" in _warned(out, "NOTE_CLASS_UNMAPPED")[0]


def test_parents_and_totals_need_the_previous_year_to_tie_as_well(tmp_path, db):
    """A row the schedule does not show at all (closed out, left off): the
    closing still ties; only the statement's previous-year line gives it away."""
    lines = [("Property, plant and equipment", 1220000, 1330000), ("Intangible assets", 40000, 50000)]
    by = _by(_generate(_workbook(tmp_path, bs_lines=lines), tmp_path, db, BOTH)["facts"])
    assert by[("MotorVehiclesMember_Owned_Gross_I_PY", "TangibleAssets")] == "500000"   # rows: filed
    assert not any(c.startswith(("VehiclesMember", "PlantAndEquipmentMember", "TangibleAssets_"))
                   for c, _ in by)
    assert ("D_CY", "ChangesInTangibleAssets") not in by


def test_one_fixed_assets_line_proves_the_schedule_when_it_is_the_whole_of_it(tmp_path, db):
    one = [("Property, plant and equipment and intangible assets", 1220000, 1300000)]
    conf = ((one[0][0], "FixedAssets"),)
    x = _workbook(tmp_path, bs_lines=one, intangible=False)
    by = _by(_generate(x, tmp_path, db, conf)["facts"])
    assert by[("TangibleAssets_Gross_I_CY", "TangibleAssets")] == "1900000"
    assert by[("VehiclesMember_Owned_Gross_I_CY", "TangibleAssets")] == "400000"
    # something else is in that line (this year, or only last year): not shown complete
    for cy, py in ((1260000, 1350000), (1220000, 1350000)):
        one = [("Property, plant and equipment and intangible assets", cy, py)]
        x = _workbook(tmp_path, bs_lines=one, intangible=False)
        by = _by(_generate(x, tmp_path, db, ((one[0][0], "FixedAssets"),))["facts"])
        assert by[("MotorVehiclesMember_Owned_Gross_I_CY", "TangibleAssets")] == "400000"
        assert not any(c.startswith(("VehiclesMember", "TangibleAssets_")) for c, _ in by)


# ------------------------------------------------------------ share capital
PAR_LINE = "equity shares of face value of Rs. 10 each"


def _share_note(tmp_path, closing_count=100000, calls=20000, par_line=PAR_LINE, py_count=80000,
                preference=None, issued=(1000000, 800000), reconciliation=True, bs=None):
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = "Notes"
    rows = {
        3: ("", "", "Share capital"),
        4: ("", "", "Particulars", "", "", "", "As at", "As at"),
        5: ("", "", "", "", "", "", "31 March 2025", "31 March 2024"),
        7: ("", "", "Authorised shares"),
        8: ("", "", f"2,00,000 {par_line}", "", "", "", 2000000, 2000000),
        10: ("", "", "Issued, subscribed and fully paid up shares"),
        11: ("", "", f"1,00,000 {par_line}", "", "", "", *issued),
        12: ("", "", "Calls unpaid", "", "", "", calls, 0)}
    if preference:
        rows[9] = ("", "", "50,000 preference shares of Rs. 100 each", "", "", "", *preference)
    if reconciliation:
        rows.update({
            14: ("", "(a)", "Reconciliation of the shares outstanding at the beginning and at the end of the year"),
            16: ("", "", "Particulars", "", "As at", "As at", "As at", "As at"),
            17: ("", "", "", "", "31 March 2025", "31 March 2025", "31 March 2024", "31 March 2024"),
            18: ("", "", "Equity shares", "", "Number", "Amount", "Number", "Amount"),
            19: ("", "", "Opening balance at the beginning of the year", "", 80000, 800000, 80000, 800000),
            20: ("", "", "Issued during the year", "", 20000, 200000, 0, 0),
            21: ("", "", "Outstanding at the end of the year", "", closing_count, 1000000, py_count, 800000)})
    _grid(ws, rows)
    if bs:                           # a balance sheet for the note to tie to
        sheet = wb.create_sheet("Balance Sheet", 0)
        _grid(sheet, {1: ("", "", "Particulars", "", "", "31.03.2025", "31.03.2024"),
                      2: ("", "", "Share capital", "", "", *bs),
                      3: ("", "", "Total", "", "", *bs)})
    p = tmp_path / "sc.xlsx"; wb.save(p)
    return str(p)


def _keys(d):
    return {k for k, v in d.items() if v is not None and k != "no_rollup"}


def test_share_capital_note_gives_both_years_calls_unpaid_and_the_stated_count(tmp_path):
    n = extract_share_capital(_share_note(tmp_path))
    assert (n.issued_value, n.calls_unpaid, n.shares_outstanding) == (1000000, 20000, 100000)
    assert n.py == {"issued_value": 800000, "authorised_value": 2000000, "calls_unpaid": 0,
                    "shares_outstanding": 80000}
    assert n.par_stated and not n.partly_paid and not n.problems()
    assert note_totals("share_capital_classes", n) == (980000, 800000)     # both years, to tie
    e = n.as_schedule_entry("m")
    assert e["share_capital"] == 980000 == n.share_capital_value     # issued less calls unpaid
    assert (e["value_shares_issued"], e["value_shares_called"], e["value_shares_paid_up"]) == \
        (1000000, 1000000, 980000)
    assert (e["shares_issued"], e["shares_subscribed"], e["shares_paid_up"]) == (100000,) * 3
    assert e["calls_unpaid"] == 20000 and e["shares_outstanding"] == 100000
    assert e["py"]["share_capital"] == 800000 and e["py"]["shares_outstanding"] == 80000
    assert e["py"]["shares_issued"] == 80000 and e["py"]["par_value_per_share"] == 10
    assert "calls_unpaid" not in e["py"]                             # nil: not filed
    assert e["no_rollup"] == [] == e["py"]["no_rollup"]              # one class: all of it adds up
    # a note with none of this files exactly what it did
    plain = extract_share_capital(_share_note(tmp_path, calls=None))
    assert plain.calls_unpaid is None and plain.as_schedule_entry("m")["share_capital"] == 1000000


def test_a_count_the_note_does_not_bear_out_is_not_filed_and_is_said(tmp_path):
    n = extract_share_capital(_share_note(tmp_path, closing_count=99999))
    odd = n.as_schedule_entry("m")
    assert "shares_outstanding" not in _keys(odd) and odd["py"]["shares_outstanding"] == 80000
    (said,) = n.problems()
    assert "99,999" in said and "not that year's share capital" in said


def test_last_years_counts_need_last_years_par_borne_out(tmp_path):
    """A split in the year: last year 40,000 shares of Rs 20, this year
    1,00,000 of Rs 10. Last year's value ÷ this year's par is not its count."""
    n = extract_share_capital(_share_note(tmp_path, py_count=40000))
    e = n.as_schedule_entry("m")
    assert e["shares_issued"] == 100000                              # this year: borne out
    assert _keys(e["py"]) == {"share_capital", "value_shares_authorised", "value_shares_issued",
                              "value_shares_subscribed_fully_paid", "value_shares_subscribed",
                              "value_shares_paid_up", "value_shares_called"}
    assert any("previous year's share counts and par value are not filed" in p for p in n.problems())
    # no reconciliation at all: the same — a caption cannot show last year's par
    n = extract_share_capital(_share_note(tmp_path, reconciliation=False))
    assert not {k for k in _keys(n.as_schedule_entry("m")["py"]) if k.startswith(("shares_", "par_"))}


def test_no_par_in_the_note_files_only_the_counts_it_always_did(tmp_path):
    n = extract_share_capital(_share_note(tmp_path, par_line="equity shares", reconciliation=False))
    assert n.par_value == 10 and not n.par_stated                   # the old default, unchanged
    e = n.as_schedule_entry("m")
    assert (e["shares_authorised"], e["shares_issued"], e["shares_subscribed_fully_paid"],
            e["par_value_per_share"]) == (200000, 100000, 100000, 10)
    assert not {"shares_subscribed", "shares_paid_up", "shares_outstanding"} & _keys(e)
    assert e["value_shares_paid_up"] == 980000                       # a value needs no par
    assert {"shares_authorised", "shares_issued", "shares_subscribed_fully_paid"} <= set(e["no_rollup"])
    assert any("par value is not stated in the note" in p for p in n.problems())
    # the reconciliation bears Rs 10 out (1,00,000 x 10 = the capital): known after all
    n = extract_share_capital(_share_note(tmp_path, par_line="equity shares"))
    assert n.as_schedule_entry("m")["shares_paid_up"] == 100000 and not n.problems()
    # stated another way ("of Rs. 10 each") counts as stated
    assert extract_share_capital(_share_note(tmp_path, par_line="equity shares of Rs. 10/- each",
                                             reconciliation=False)).par_stated


def test_a_partly_paid_line_is_not_filed_as_fully_paid(tmp_path):
    line = PAR_LINE + ", Rs. 5 paid up"
    n = extract_share_capital(_share_note(tmp_path, par_line=line, issued=(500000, 400000),
                                          calls=None, reconciliation=False))
    assert n.partly_paid
    e = n.as_schedule_entry("m")
    assert not {k for k in _keys(e) if "fully_paid" in k or "paid_up" in k or "called" in k
                or k in ("shares_subscribed", "value_shares_subscribed")}
    assert any("partly paid up" in p for p in n.problems())
    # "of Rs. 10 each fully paid up" is not partly paid
    assert not extract_share_capital(_share_note(tmp_path, par_line=PAR_LINE + " fully paid up")).partly_paid


def test_share_capital_rolls_up_only_when_the_note_is_shown_complete(tmp_path, db):
    rp = reporting_period_from_fy(FY)
    entry = extract_share_capital(_share_note(tmp_path)).as_schedule_entry("EquityShares1Member")
    by = {(f.context_id, f.element): f.value
          for f in explicit_schedule_facts({"cin": CIN, "share_capital_classes": [entry]}, db, rp)[1]}
    leaf = "EquityShares1Member"
    assert by[(f"{leaf}_I_CY", "ShareCapital")] == "980000"
    assert by[(f"{leaf}_I_PY", "ShareCapital")] == "800000"
    assert by[(f"{leaf}_I_CY", "CallsUnpaid")] == "20000"
    assert by[(f"{leaf}_I_CY", "NumberOfSharesOutstanding")] == "100000"
    assert by[(f"{leaf}_I_PY", "NumberOfSharesOutstanding")] == "80000"
    assert by[(f"{leaf}_I_CY", "ValueOfSharesPaidUp")] == "980000"
    assert by[(f"{leaf}_D_PY", "ParValuePerShare")] == "10"
    assert not any(c.startswith("EquitySharesMember") or c in ("I_CY", "I_PY") for c, _ in by)

    ctxs, facts = explicit_schedule_facts(
        {"cin": CIN, "share_capital_classes": [dict(entry, rollup=True)]}, db, rp)
    up = {(f.context_id, f.element): f.value for f in facts}
    for (c, el), v in by.items():
        if el == "ParValuePerShare":                # a par value is not a sum
            assert (c.replace(leaf, "EquitySharesMember"), el) not in up
            continue
        assert up[(c.replace(leaf, "EquitySharesMember"), el)] == v
        base = c.replace(leaf + "_", "")
        if el == "ShareCapital":                    # the balance sheet's own line
            assert (base, el) not in up
        else:
            assert up[(base, el)] == v
    parent = next(c for c in ctxs if c.id == "EquitySharesMember_I_CY")
    assert [d.member.split(":")[-1] for d in parent.dims] == ["EquitySharesMember"]


def test_another_classs_authorised_capital_keeps_the_authorised_totals_out(tmp_path, db):
    """Preference shares authorised but not issued: the one class read is not
    the company's authorised capital, nor provably the equity class's."""
    rp = reporting_period_from_fy(FY)
    n = extract_share_capital(_share_note(tmp_path, preference=(5000000, 5000000)))
    assert n.section_totals["authorised"] == {"cy": 7000000, "py": 7000000}
    assert n.section_totals["issued"] == {"cy": 1000000, "py": 800000}
    entry = dict(n.as_schedule_entry("EquityShares1Member"), rollup=True)
    assert entry["no_rollup"] == ["shares_authorised", "value_shares_authorised"]
    by = {(f.context_id, f.element): f.value
          for f in explicit_schedule_facts({"cin": CIN, "share_capital_classes": [entry]}, db, rp)[1]}
    assert by[("EquityShares1Member_I_CY", "ValueOfSharesAuthorised")] == "2000000"   # the class itself
    for ctx in ("EquitySharesMember_I_CY", "I_CY", "EquitySharesMember_I_PY", "I_PY"):
        assert (ctx, "ValueOfSharesAuthorised") not in by
        assert (ctx, "NumberOfSharesAuthorised") not in by
    assert by[("I_CY", "ValueOfSharesIssued")] == "1000000"          # the issued side is whole
    assert by[("EquitySharesMember_I_PY", "NumberOfSharesIssued")] == "80000"
    assert any("other authorised capital beside this class's" in p for p in n.problems())
    # a note read some other way (no record of its lines) vouches for nothing above the class
    n.section_totals = {}
    facts = explicit_schedule_facts({"cin": CIN, "share_capital_classes": [
        dict(n.as_schedule_entry("EquityShares1Member"), rollup=True)]}, db, rp)[1]
    assert facts and all(f.context_id.startswith("EquityShares1Member_") for f in facts)


def test_last_years_share_capital_is_filed_only_when_it_ties_to_the_statement(tmp_path, db):
    conf = (("Share capital", "ShareCapital"),)
    out = _generate(_share_note(tmp_path, bs=(980000, 800000)), tmp_path, db, conf)
    by = _by(out["facts"])
    assert by[("EquityShares1Member_I_PY", "ShareCapital")] == "800000"
    assert by[("I_PY", "NumberOfSharesIssued")] == "80000"
    assert not _warned(out, "NOTE_NOT_FILED")
    # the statement says 700,000 last year: these figures would outrank last
    # year's accepted filing, so none of last year's block is filed
    for bs, conf_ in (((980000, 700000), conf), ((980000, 800000), ())):
        out = _generate(_share_note(tmp_path, bs=bs), tmp_path, db, conf_)
        by = _by(out["facts"])
        assert by[("EquityShares1Member_I_CY", "ShareCapital")] == "980000"
        assert not [k for k in by if k[0].endswith("_PY") and k[0].startswith("Equity")]
        assert ("I_PY", "NumberOfSharesIssued") not in by
        assert any("previous-year" in m for m in _warned(out, "NOTE_NOT_FILED"))
    # the parent and the total need last year to tie too: this year's class
    # rolls up to the class above it and to the company total (MCA files the
    # table at every level), last year's does not roll up at all
    assert by[("EquitySharesMember_I_CY", "ShareCapital")] == "980000"
    assert not any(c.startswith("EquitySharesMember") and c.endswith("_PY")
                   for c, _ in by)


def test_a_total_is_filed_only_when_every_entry_beneath_it_has_the_figure(db):
    rp = reporting_period_from_fy(FY)
    profile = {"cin": CIN, "reserves_components": [
        {"member": "SurplusMember", "reserves_closing": 500400, "changes": 100400, "additions": 100400,
         "py": {"reserves_closing": 400000}, "rollup": True},
        {"member": "GeneralReserveMember", "reserves_closing": 200400,
         "py": {"reserves_closing": 200400}, "rollup": True}]}
    by = {(f.context_id, f.element): f.value for f in explicit_schedule_facts(profile, db, rp)[1]}
    assert by[("I_CY", "Reserves")] == "700000"          # 500 + 200: the rounded parts
    assert by[("I_PY", "Reserves")] == "600000"
    assert ("D_CY", "ChangesInReserves") not in by       # one component shows no movement
    assert ("D_CY", "ProfitLossForPeriod") not in by     # the statement's own line
    assert not any(c.startswith("OtherReservesMember") for c, _ in by)   # no parent classes here
    profile["reserves_components"][1]["rollup"] = False  # a component could not be vouched for
    by = {(f.context_id, f.element) for f in explicit_schedule_facts(profile, db, rp)[1]}
    assert ("I_CY", "Reserves") not in by


# ------------------------------------------------------------ classified notes
G = "in-gaap:"
T, K, S = (G + "ClassificationBasedOnTimePeriodAxis", G + "ClassificationOfBorrowingsAxis",
           G + "SubclassificationOfBorrowingsAxis")


def test_classified_lines_file_the_previous_year_and_roll_up_when_the_note_is_whole(db):
    rp = reporting_period_from_fy(FY)

    def line(kind, sec, cy, py, up=K):
        return {"element": "Borrowings", "value": cy, "py_value": py, "rollup_axis": up,
                "rollup_roles": [ROLE + "NotesBorrowings"],
                "members": {T: G + "LongTermMember", K: G + kind, S: G + sec}}
    lines = [line("LoansRepayableOnDemandFromBanksMember", "SecuredBorrowingsMember", 365400, 0),
             line("LoansRepayableOnDemandFromBanksMember", "SecuredBorrowingsMember", 227400, 0),
             line("LoansTakenForVehiclesMember", "SecuredBorrowingsMember", 9400, None),
             line("LoansAndAdvancesFromDirectorsMember", "UnsecuredBorrowingsMember", 46600, 13600)]
    ctxs, facts = classified_facts(lines, db, rp, CIN)
    by = {(f.context_id, f.element): f.value for f in facts}
    lt, sec, uns = "LongTermMember", "SecuredBorrowingsMember", "UnsecuredBorrowingsMember"
    # two lines in one classification: summed, then rounded
    assert by[(f"{lt}_LoansRepayableOnDemandFromBanksMember_{sec}_I_CY", "Borrowings")] == "593000"
    assert by[(f"{lt}_LoansRepayableOnDemandMember_{sec}_I_CY", "Borrowings")] == "593000"
    # two levels up, and the note's total for that term and security
    assert by[(f"{lt}_LoansTakenForFixedAssetsMember_{sec}_I_CY", "Borrowings")] == "9000"
    assert by[(f"{lt}_OtherLoansAndAdvancesMember_{sec}_I_CY", "Borrowings")] == "9000"
    assert by[(f"{lt}_{sec}_I_CY", "Borrowings")] == "602000"            # 593 + 9
    assert by[(f"{lt}_{uns}_I_CY", "Borrowings")] == "47000"
    # the previous-year column, where the note has one
    assert by[(f"{lt}_LoansAndAdvancesFromRelatedPartiesMember_{uns}_I_PY", "Borrowings")] == "14000"
    assert by[(f"{lt}_{sec}_I_PY", "Borrowings")] == "0"
    assert (f"{lt}_LoansTakenForVehiclesMember_{sec}_I_PY", "Borrowings") not in by
    total = next(c for c in ctxs if c.id == f"{lt}_{sec}_I_CY")
    assert len(total.dims) == 2
    # a note with an unclassified line: the caller asks for no rollup
    by = {f.context_id for f in classified_facts([dict(l, rollup_axis=None) for l in lines], db, rp, CIN)[1]}
    assert f"{lt}_{sec}_I_CY" not in by and f"{lt}_LoansRepayableOnDemandMember_{sec}_I_CY" not in by
    assert f"{lt}_LoansRepayableOnDemandFromBanksMember_{sec}_I_CY" in by


def _borrowings(tmp_path, statement=(500000, 400000)):
    wb = openpyxl.Workbook(); bs = wb.active; bs.title = "Balance Sheet"
    _grid(bs, {1: ("", "", "Particulars", "", "", "31.03.2025", "31.03.2024"),
               2: ("", "", "Long-term borrowings", "", "", *statement),
               3: ("", "", "Total", "", "", *statement)})
    ws = wb.create_sheet("Notes")
    _grid(ws, {1: ("Particulars", "31 March 2025", "31 March 2024"),
               2: ("Long-term borrowings",),
               3: ("Term loan from bank", 300000, 250000),
               4: ("Loan from directors", 200000, 150000),
               5: ("Total", 500000, 400000)})
    p = tmp_path / "b.xlsx"; wb.save(p)
    return str(p)


def test_borrowings_totals_are_filed_only_when_the_lines_add_up_to_the_statement(tmp_path, db):
    lt, uns = G + "LongTermMember", G + "UnsecuredBorrowingsMember"
    classify = (("Term loan from bank", "Borrowings",
                 {T: lt, K: G + "RupeeTermLoansFromBanksMember", S: G + "SecuredBorrowingsMember"}),
                ("Loan from directors", "Borrowings",
                 {T: lt, K: G + "LoansAndAdvancesFromDirectorsMember", S: uns}))
    conf = (("Long-term borrowings", "LongTermBorrowings"),)
    leafs = {"LongTermMember_RupeeTermLoansFromBanksMember_SecuredBorrowingsMember",
             "LongTermMember_LoansAndAdvancesFromDirectorsMember_UnsecuredBorrowingsMember"}
    ups = {"LongTermMember_TermLoansFromBanksMember_SecuredBorrowingsMember",
           "LongTermMember_TermLoansMember_SecuredBorrowingsMember",
           "LongTermMember_LoansAndAdvancesFromRelatedPartiesMember_UnsecuredBorrowingsMember",
           "LongTermMember_SecuredBorrowingsMember", "LongTermMember_UnsecuredBorrowingsMember"}

    def filed(out):
        return {f.context_id.rsplit("_I_", 1)[0] for f in out["facts"] if f.element == "Borrowings"}
    out = _generate(_borrowings(tmp_path), tmp_path, db, conf, classify)
    assert filed(out) == leafs | ups and not _warned(out, "CLASSIFIED_NOT_TIED")
    by = _by(out["facts"])
    assert by[("LongTermMember_SecuredBorrowingsMember_I_PY", "Borrowings")] == "250000"
    # the statement says something else this year, or last year, or is not
    # confirmed: the classified lines only (as before), and the tie warning speaks
    for statement, conf_, warned in (((600000, 400000), conf, True), ((500000, 450000), conf, False),
                                     ((500000, 400000), (), False)):
        out = _generate(_borrowings(tmp_path, statement), tmp_path, db, conf_, classify)
        assert filed(out) == leafs
        assert bool(_warned(out, "CLASSIFIED_NOT_TIED")) == warned
    # one line left unclassified: the same
    assert filed(_generate(_borrowings(tmp_path), tmp_path, db, conf, classify[:1])) == {
        "LongTermMember_RupeeTermLoansFromBanksMember_SecuredBorrowingsMember"}


# ------------------------------------------------------------ the binding fails closed
def _fields(tmp_path, change):
    data = json.load(open(DEFAULT_FIELDS, encoding="utf-8"))
    change(data)
    p = tmp_path / "fields.json"
    p.write_text(json.dumps(data))
    return str(p)


def _schedule(data, name):
    return next(s for s in data["explicit_schedules"] if s["id"] == name)


@pytest.mark.parametrize("change", [
    # a member that is an element, but not a member of its axis in the note's role
    lambda d: d["ppe_schedule"].update(sub_member="InternallyGeneratedIntangibleAssetsMember"),
    lambda d: d["ppe_schedule"].update(gross_member="OwnedAssetsMember"),
    lambda d: d["ppe_schedule"].update(accumulated_member="AccumulatedAmortizationAndImpairmentMember"),
    lambda d: d["ppe_class_members"].append({"label": "software", "member": "ComputerSoftwareMember"}),
    # a role that does not exist, belongs to another note, or is missing
    lambda d: d["ppe_schedule"].update(roles=[ROLE + "NoSuchRoleInvented"]),
    lambda d: d["ppe_schedule"].update(roles=[ROLE + "NotesBorrowings"]),
    lambda d: d["ppe_schedule"].pop("roles"),
], ids=["sub", "gross", "accumulated", "class", "no-role", "other-role", "unbound"])
def test_an_asset_schedule_binding_that_does_not_hold_fails_closed(db, tmp_path, change):
    _ppe_cfg(db)                                          # the committed binding holds
    _ppe_cfg(db, schedule="intangible_schedule")
    with pytest.raises(LookupError):
        _ppe_cfg(db, _fields(tmp_path, change))


@pytest.mark.parametrize("change", [
    lambda d: _schedule(d, "share_capital_classes")["rollup"]["total"].append("no_such_field"),
    lambda d: _schedule(d, "reserves_components")["rollup"].update(parents=["reserves_closng"]),
    lambda d: d["share_class_members"].append({"label": "x", "member": "SurplusMember"}),
    lambda d: d["reserve_component_members"].append({"label": "x", "member": "EquityShares1Member"}),
    lambda d: _schedule(d, "share_capital_classes").update(roles=[ROLE + "NotesReservesAndSurplus"]),
    lambda d: _schedule(d, "reserves_components").pop("roles"),
], ids=["rollup-field", "rollup-typo", "share-member", "reserve-member", "other-role", "unbound"])
def test_an_explicit_schedule_binding_that_does_not_hold_fails_closed(db, tmp_path, change):
    load_explicit_schedules(DEFAULT_FIELDS, db)           # the committed binding holds
    with pytest.raises(LookupError):
        load_explicit_schedules(_fields(tmp_path, change), db)


def test_a_classification_note_whose_roles_do_not_resolve_fails_at_load(db, tmp_path, monkeypatch):
    import engine.profile as profile
    from app.services import load_classification_notes
    assert load_classification_notes(db)                   # the committed binding holds
    bad = _fields(tmp_path, lambda d: d["classification_notes"][0].update(
        roles=[ROLE + "NotesTangibleAssets"]))
    monkeypatch.setattr(profile, "DEFAULT_FIELDS", bad)
    with pytest.raises(LookupError):
        load_classification_notes(db)


def test_an_axis_default_member_is_never_filed_or_offered(db):
    """Audit (Syeds 2024-25, V5.1): all five borrowings were classified under
    ClassificationBasedOnTimePeriodAxis' DOMAIN HEAD, which is the axis's
    default member. XBRL forbids a default member in a context, so MCA
    rejected it and voided the whole borrowings table — thirteen errors. The
    axis is dropped instead (a fact without the axis already means its
    default), and the screen never offers it."""
    from engine.profile import classified_facts, _without_defaults
    from matcher.members import axis_member_options
    from app.services import reporting_period_from_fy
    axis = "ClassificationBasedOnTimePeriodAxis"
    default = db.axis_default(axis)
    assert default, "the axis must have a default member for this test to mean anything"
    axis_q, default_q = db.element(axis)["qname"], db.element(default)["qname"]

    assert _without_defaults(db, {axis_q: default_q}) == {}
    other = next(m for m in db.axis_members(axis) if m != default)
    other_q = db.element(other)["qname"]
    assert _without_defaults(db, {axis_q: other_q}) == {axis_q: other_q}

    rp = reporting_period_from_fy(FY)
    ctxs, facts = classified_facts(
        [{"element": "Borrowings", "value": 100000, "members": {axis_q: default_q}}],
        db, rp, CIN)
    assert [f.value for f in facts] == ["100000"]
    assert all(not c.dims for c in ctxs) or not ctxs      # no axis left to carry

    assert default_q not in {o["member"] for o in axis_member_options(db, axis_q)}
    assert other_q in {o["member"] for o in axis_member_options(db, axis_q)}
