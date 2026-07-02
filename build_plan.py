from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side, NamedStyle
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.formatting.rule import CellIsRule
from openpyxl.utils import get_column_letter

FONT = "Arial"
NAVY = "1F3864"; BLUE = "2E5496"; STEEL = "8EAADB"; LIGHT = "D9E1F2"; BAND = "F2F5FB"
GREEN = "C6EFCE"; GREENF = "006100"; AMBER = "FFEB9C"; AMBERF = "9C6500"
GREY = "E7E6E6"; GREYF = "595959"; RED = "FFC7CE"; REDF = "9C0006"
WSC = {"WS1":"BDD7EE","WS2":"C6E0B4","WS3":"FFE699","WS4":"F4B6C2","WS5":"D9D2E9","WS6":"FCE4D6"}

thin = Side(style="thin", color="BFBFBF")
BORDER = Border(left=thin, right=thin, top=thin, bottom=thin)

def cell(ws, r, c, v=None, bold=False, size=10, color="000000", fill=None,
         align="left", wrap=False, border=True, italic=False, vcenter=True):
    cl = ws.cell(row=r, column=c, value=v)
    cl.font = Font(name=FONT, bold=bold, size=size, color=color, italic=italic)
    cl.alignment = Alignment(horizontal=align, vertical="center" if vcenter else "top", wrap_text=wrap)
    if fill: cl.fill = PatternFill("solid", fgColor=fill)
    if border: cl.border = BORDER
    return cl

def title_block(ws, text, sub, ncols):
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=ncols)
    cell(ws, 1, 1, text, bold=True, size=15, color="FFFFFF", fill=NAVY, align="left", border=False)
    ws.row_dimensions[1].height = 30
    ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=ncols)
    cell(ws, 2, 1, sub, bold=False, size=10, color="FFFFFF", fill=BLUE, align="left", border=False, italic=True)
    ws.row_dimensions[2].height = 18

def header_row(ws, r, headers, widths=None, fill=STEEL, fcolor="1F3864"):
    for i, h in enumerate(headers, 1):
        cell(ws, r, i, h, bold=True, size=10, color=fcolor, fill=fill, align="center", wrap=True)
    if widths:
        for i, w in enumerate(widths, 1):
            ws.column_dimensions[get_column_letter(i)].width = w
    ws.row_dimensions[r].height = 30

def status_dv(ws, col_letter, r1, r2):
    dv = DataValidation(type="list", formula1='"Not Started,In Progress,Done,Blocked,At Risk"', allow_blank=True)
    ws.add_data_validation(dv); dv.add(f"{col_letter}{r1}:{col_letter}{r2}")
    rng = f"{col_letter}{r1}:{col_letter}{r2}"
    ws.conditional_formatting.add(rng, CellIsRule(operator="equal", formula=['"Done"'], fill=PatternFill("solid", fgColor=GREEN), font=Font(name=FONT, color=GREENF, bold=True)))
    ws.conditional_formatting.add(rng, CellIsRule(operator="equal", formula=['"In Progress"'], fill=PatternFill("solid", fgColor=AMBER), font=Font(name=FONT, color=AMBERF, bold=True)))
    ws.conditional_formatting.add(rng, CellIsRule(operator="equal", formula=['"Not Started"'], fill=PatternFill("solid", fgColor=GREY), font=Font(name=FONT, color=GREYF)))
    ws.conditional_formatting.add(rng, CellIsRule(operator="equal", formula=['"Blocked"'], fill=PatternFill("solid", fgColor=RED), font=Font(name=FONT, color=REDF, bold=True)))
    ws.conditional_formatting.add(rng, CellIsRule(operator="equal", formula=['"At Risk"'], fill=PatternFill("solid", fgColor=RED), font=Font(name=FONT, color=REDF)))

def band(ws, r, ncols):
    for c in range(1, ncols+1):
        ws.cell(row=r, column=c).fill = PatternFill("solid", fgColor=BAND)

wb = Workbook()

# =========================================================== 1. COVER
ws = wb.active; ws.title = "1. Cover"; ws.sheet_view.showGridLines = False
for i,w in enumerate([3,34,26,26,16],1): ws.column_dimensions[get_column_letter(i)].width = w
ws.merge_cells("B2:E2"); cell(ws,2,2,"XBRL CS Tool — MCA AOC-4 (C&I Taxonomy 2016)", bold=True, size=18, color=NAVY, border=False)
ws.merge_cells("B3:E3"); cell(ws,3,2,"Q3 FY2026 Delivery Plan  •  July – September 2026  •  For Board Approval", size=12, color=BLUE, border=False, italic=True)
ws.row_dimensions[2].height=26
rows = [
 ("Prepared for","Board of Directors — approval of Q3 work plan"),
 ("Quarter window","01 Jul 2026  →  30 Sep 2026"),
 ("Working duration","13 working weeks (W1–W13)"),
 ("Objective","Take the working prototype to a production-ready tool that files real AOC-4 XBRL (standalone, C&I) for multiple clients, validated by MCA's own tool, with a CS sign-off workflow."),
 ("End-of-quarter outcome","5 real clients filed end-to-end in a supervised pilot; MCA-clean generation; data-entry UI (no hand-edited files); security & DPDP baseline; full documentation."),
 ("Engineering build effort","~95 build-days (Claude-assisted; workstreams run concurrently within the 13 weeks)"),
 ("CS (domain expert) effort","~130 hours over the quarter (≈10 hrs/week) — see sheet 8"),
 ("Scope IN","Standalone AOC-4, C&I Taxonomy 2016; validation parity; data-entry UI; security baseline; pilot filing"),
 ("Scope OUT (future quarters)","Ind-AS taxonomy; Consolidated FS (CFS); Cost audit (CRA-4); multi-tenant SaaS scale"),
]
r=5
for k,v in rows:
    cell(ws,r,2,k,bold=True,size=10,fill=LIGHT)
    ws.merge_cells(start_row=r,start_column=3,end_row=r,end_column=5)
    cell(ws,r,3,v,size=10,wrap=True); ws.row_dimensions[r].height=30 if len(v)<70 else 44
    r+=1
r+=1
cell(ws,r,2,"STATUS LEGEND",bold=True,size=10,color=NAVY,border=False); r+=1
for st,fl,fc in [("Not Started",GREY,GREYF),("In Progress",AMBER,AMBERF),("Done",GREEN,GREENF),("Blocked / At Risk",RED,REDF)]:
    cell(ws,r,2,st,bold=True,fill=fl,color=fc,align="center"); r+=1
r+=1
cell(ws,r,2,"APPROVAL",bold=True,size=11,color="FFFFFF",fill=NAVY,align="center")
ws.merge_cells(start_row=r,start_column=2,end_row=r,end_column=5); r+=1
for role in ["Prepared by (Project)","Reviewed by (Company Secretary)","Approved by (Board)"]:
    cell(ws,r,2,role,bold=True,fill=LIGHT)
    cell(ws,r,3,"Name & Signature",italic=True,color=GREYF)
    cell(ws,r,4,"")
    cell(ws,r,5,"Date",italic=True,color=GREYF,align="center"); r+=1

# =========================================================== 2. EXEC SUMMARY
ws = wb.create_sheet("2. Exec Summary"); ws.sheet_view.showGridLines=False
title_block(ws,"Executive Summary & Approach","Why now, what the board is approving, and how success is measured",6)
for i,w in enumerate([3,40,40,40,40,40],1): ws.column_dimensions[get_column_letter(i)].width=w if i>1 else 3
r=4
def para(ws,r,head,body):
    cell(ws,r,2,head,bold=True,size=11,color=NAVY,border=False)
    ws.merge_cells(start_row=r+1,start_column=2,end_row=r+1,end_column=6)
    cell(ws,r+1,2,body,size=10,wrap=True,border=False); ws.row_dimensions[r+1].height=48
    return r+3
r=para(ws,r,"Where we are today","The matcher → engine → extraction → validators → wizard pipeline is built and green (276 automated tests). For the golden client every statement, note schedule and disclosure reconciles to the MCA-accepted filing on context and value. What is NOT yet proven: MCA-tool validation parity, generality across many clients, a real data-entry UI, and production security.")
r=para(ws,r,"What this quarter delivers","A tool the firm can actually file with: generation that passes MCA's validator for real clients, a guided data-entry UI (replacing hand-edited config), a CS maker-checker sign-off workflow, a security & DPDP baseline, and a supervised pilot of 5 real filings — with full documentation.")
r=para(ws,r,"Why board approval is needed now","(1) The tool will hold sensitive client PII (PANs, DINs, financials) — security & DPDP controls must be funded and reviewed. (2) The CS must commit ~10 hrs/week for validation and sign-off. (3) Pilot filings carry the firm's name — they need governance sign-off.")
r=para(ws,r,"Definition of done (Q3)","✔ 5 clients generate XBRL that passes the MCA tool clean  ✔ CS signs off each via maker-checker  ✔ no hand-edited files  ✔ auth + encryption + audit + backups live  ✔ DPDP privacy notice & retention approved  ✔ user guide + CS checklist + admin guide published.")
r=para(ws,r,"What only the CS / firm can own (not automatable)","Domain judgment (which disclosures/classifications apply), running the MCA tool on Windows, reviewing each filing for correctness, and the legal sign-off + DSC + MCA-portal upload (a regulated attestation).")

# =========================================================== 3. ROADMAP / GANTT
ws = wb.create_sheet("3. Roadmap (Gantt)"); ws.sheet_view.showGridLines=False
weeks = ["W1\n30-Jun","W2\n07-Jul","W3\n14-Jul","W4\n21-Jul","W5\n28-Jul","W6\n04-Aug","W7\n11-Aug","W8\n18-Aug","W9\n25-Aug","W10\n01-Sep","W11\n08-Sep","W12\n15-Sep","W13\n22-Sep"]
ncols = 2+len(weeks)
title_block(ws,"Q3 Delivery Roadmap (13 weeks)","Workstreams across July–September 2026.  ◆ = milestone / board gate.",ncols)
ws.column_dimensions["A"].width=4; ws.column_dimensions["B"].width=42
for i in range(len(weeks)): ws.column_dimensions[get_column_letter(3+i)].width=8
# month header
cell(ws,4,2,"Workstream",bold=True,color="FFFFFF",fill=NAVY,align="center")
spans=[("JULY",0,5),("AUGUST",5,9),("SEPTEMBER",9,13)]
cell(ws,4,1,"",fill=NAVY,border=True)
for name,a,b in spans:
    ws.merge_cells(start_row=4,start_column=3+a,end_row=4,end_column=3+b-1)
    cell(ws,4,3+a,name,bold=True,color="FFFFFF",fill=BLUE,align="center")
cell(ws,5,2,"",fill=STEEL); cell(ws,5,1,"",fill=STEEL)
for i,wk in enumerate(weeks): cell(ws,5,3+i,wk,bold=True,size=8,color="1F3864",fill=STEEL,align="center",wrap=True)
ws.row_dimensions[5].height=26
gantt = [
 ("WS1","MCA validation & filing correctness",1,6),
 ("WS2","Data-entry UI / UX",3,9),
 ("WS3","Multi-client generality & matcher (LLM)",6,10),
 ("WS4","Security, compliance & productionization",5,12),
 ("WS5","Documentation & training material",2,13),
 ("WS6","Supervised pilot filing & UAT",10,13),
]
r=6
for ws_id,name,a,b in gantt:
    cell(ws,r,1,ws_id,bold=True,size=8,fill=WSC[ws_id],align="center")
    cell(ws,r,2,name,bold=True,size=10)
    for i in range(len(weeks)):
        wk=i+1
        f = WSC[ws_id] if a<=wk<=b else None
        cell(ws,r,3+i,"",fill=f)
    ws.row_dimensions[r].height=20; r+=1
# milestones row
cell(ws,r,1,"◆",bold=True,align="center"); cell(ws,r,2,"Milestones / Board gates",bold=True,color=NAVY)
ms = {2:"M1",6:"M2",9:"M3",10:"M4",12:"M5",13:"M6"}
for i in range(len(weeks)):
    wk=i+1
    cell(ws,r,3+i,("◆ "+ms[wk]) if wk in ms else "",bold=True,size=9,color="C00000",align="center")
ws.row_dimensions[r].height=20
r+=2
cell(ws,r,2,"Milestone key:",bold=True,color=NAVY,border=False); r+=1
for k,v in [("M1 (W2)","Local validation harness live + schemaRef/header fix confirmed on the MCA tool"),
            ("M2 (W6)","First real client generates and passes the MCA tool clean (rule parity v1)"),
            ("M3 (W9)","Data-entry UI live (no hand-edited files) + human-readable preview PDF"),
            ("M4 (W10)","3 diverse clients generate + validate clean"),
            ("M5 (W12)","Security baseline complete: auth, encryption, audit, backups, deploy"),
            ("M6 (W13)","Pilot: 5 clients filed end-to-end with CS sign-off; docs complete; board demo")]:
    cell(ws,r,2,k,bold=True,fill=LIGHT); ws.merge_cells(start_row=r,start_column=3,end_row=r,end_column=ncols)
    cell(ws,r,3,v,wrap=True); r+=1

# =========================================================== generic table sheet
def table_sheet(name, title, sub, headers, widths, rows, status_col_idx, total_label=None, total_col=None):
    ws = wb.create_sheet(name); ws.sheet_view.showGridLines=False
    title_block(ws,title,sub,len(headers))
    header_row(ws,4,headers,widths)
    ws.freeze_panes = "A5"
    r=5
    for row in rows:
        for ci,val in enumerate(row,1):
            al = "center" if ci in (status_col_idx,) or (isinstance(val,(int,float))) else "left"
            cell(ws,r,ci,val,size=9,wrap=(ci<=3 or ci==4),align=al)
        if (r%2)==1: band(ws,r,len(headers))
        ws.row_dimensions[r].height=26
        r+=1
    last=r-1
    sc=get_column_letter(status_col_idx)
    status_dv(ws,sc,5,last)
    if total_label and total_col:
        cell(ws,r,1,total_label,bold=True,fill=NAVY,color="FFFFFF")
        for c in range(2,len(headers)+1):
            cell(ws,r,c,"",fill=NAVY)
        tc=get_column_letter(total_col)
        cell(ws,r,total_col,f"=SUM({tc}5:{tc}{last})",bold=True,fill=NAVY,color="FFFFFF",align="center")
    return ws,last

# ---- 4. FEATURE PLAN
feat_headers=["ID","Workstream","Feature / capability","Description","Priority","Build days","Depends on","Weeks","Owner","Status","% done"]
feat_w=[6,10,26,40,9,8,9,8,12,13,7]
feat=[
("F1.1","WS1","Local taxonomy validation (Arelle + XML catalog)","Validate instance against the FULL real taxonomy offline, mapping the mca.gov.in URL to local taxonomy/ — same checks MCA runs.","Must",4,"-","W1–W2","Claude","Not Started",0),
("F1.2","WS1","Confirm schemaRef/header fix on MCA tool","Verify removal of xsi:schemaLocation + xbrli header clears the schema-read error on the official tool.","Must",1,"-","W1","Claude+CS","Not Started",0),
("F1.3","WS1","Calculation-linkbase rollup validation","Validate every calc rollup defined by the taxonomy's calculation linkbase, not just hand-coded ones.","Must",3,"F1.1","W2–W3","Claude","Not Started",0),
("F1.4","WS1","Dimensional / definition-linkbase validity","Check axis-member combinations are valid per the definition linkbase.","Must",3,"F1.1","W3–W4","Claude","Not Started",0),
("F1.5","WS1","Encode MCA business rules from tool errors","Turn each MCA validator error (mandatory, cross-field, sign/period) into a permanent rule — iterative loop.","Must",8,"F1.2","W2–W6","Claude+CS","Not Started",0),
("F1.6","WS1","Mandatory nil-able fact coverage","Complete the nil-able disclosure set MCA expects even when zero.","Should",2,"F1.5","W4","Claude","Not Started",0),
("F1.7","WS1","PPE zero-movement + PY comparatives (if required)","Emit the always-zero movement elements + prior-year comparatives only if MCA mandates them.","Could",2,"F1.5","W5","Claude","Not Started",0),
("F2.1","WS2","Company profile form","Identity, rounding, dates, employees — replaces hand-edited profile.json.","Must",2,"-","W3","Claude","Not Started",0),
("F2.2","WS2","Directors / auditor / KMP entry","Structured entry of signing directors, auditor, KMP with validation.","Must",2,"F2.1","W4","Claude","Not Started",0),
("F2.3","WS2","Related-party & shareholder entry","Dynamic list forms (PAN/DIN/%, relationship) feeding the dimensional schedules.","Must",3,"F2.1","W4–W5","Claude","Not Started",0),
("F2.4","WS2","CARO & disclosures entry","Plain-English yes/no + narrative per clause (CS judgment captured, not defaulted).","Must",3,"F2.1","W5–W6","Claude","Not Started",0),
("F2.5","WS2","Note textblocks editor","Rich-text entry for accounting-policy / EPS / tax note narratives.","Should",2,"F2.1","W6","Claude","Not Started",0),
("F2.6","WS2","CIN → MCA master-data prefill","Auto-fill company identity from the CIN to cut manual entry & errors.","Should",3,"F2.1","W6–W7","Claude","Not Started",0),
("F2.7","WS2","Human-readable preview PDF","WeasyPrint render of the filing for CS review before generation.","Must",3,"-","W7–W8","Claude","Not Started",0),
("F2.8","WS2","Returning-client year-2 flow polish","Smooth reuse of last year's confirmed mappings + carry-forward review.","Should",2,"F2.1","W8","Claude","Not Started",0),
("F2.9","WS2","Validation-results screen (plain English)","Map MCA/internal errors to plain-English fixes with click-to-row links.","Must",3,"F1.5","W6–W9","Claude","Not Started",0),
("F3.1","WS3","Enable LLM matcher + prompt hardening","Turn on the API-key matcher with index-only, fail-closed guardrails for good auto-mapping.","Must",2,"-","W6","Claude","Not Started",0),
("F3.2","WS3","Synonym expansion + matcher tuning","Broaden synonyms and tune across clients so primaries auto-map green.","Must",4,"F3.1","W7–W8","Claude+CS","Not Started",0),
("F3.3","WS3","Input-scale auto-detect & apply","Detect '000/lakhs/crores and normalise to absolute rupees safely.","Should",2,"-","W8","Claude","Not Started",0),
("F3.4","WS3","Excel-layout robustness","Handle merged cells, multi-column, and varied workbook layouts.","Should",3,"-","W9","Claude","Not Started",0),
("F3.5","WS3","Test + reconcile on 3–5 diverse clients","Shake out golden-only assumptions; fix per-client gaps.","Must",5,"F3.2","W8–W10","Claude+CS","Not Started",0),
("F4.1","WS4","Authentication + session security","Staff login, secure sessions, password policy.","Must",3,"-","W5–W6","Claude","Not Started",0),
("F4.2","WS4","Role-based access + per-client authorization","Restrict who can see/file which client.","Must",3,"F4.1","W6–W7","Claude","Not Started",0),
("F4.3","WS4","Maker-checker sign-off workflow","Preparer → CS review → partner sign, with state + audit.","Must",3,"F4.2","W7–W8","Claude+CS","Not Started",0),
("F4.4","WS4","Encryption at rest for client data","Encrypt stored financials/PII.","Must",2,"-","W8","Claude","Not Started",0),
("F4.5","WS4","Secrets management","Remove plaintext .env; server-side secrets store for the API key.","Must",1,"-","W8","Claude","Not Started",0),
("F4.6","WS4","Secure upload validation","Type/size checks, sanitisation, limits.","Should",2,"-","W9","Claude","Not Started",0),
("F4.7","WS4","Immutable audit log + viewer","Tamper-evident action log + UI to review it.","Should",2,"F4.2","W9–W10","Claude","Not Started",0),
("F4.8","WS4","Backups + disaster recovery","Automated backups + a tested restore.","Must",2,"-","W10","Claude","Not Started",0),
("F4.9","WS4","Deployment (WSGI + HTTPS) + hardening","Production server, TLS, headers, no debug.","Must",3,"F4.1","W11–W12","Claude","Not Started",0),
("F4.10","WS4","DPDP Act 2023 compliance controls","Consent, retention, access, breach process + privacy notice.","Must",3,"F4.2","W10–W12","Claude+CS","Not Started",0),
("F6.1","WS6","Pilot prep + client onboarding","Select & onboard 5 pilot clients; gather source files.","Must",2,"M3","W10","CS","Not Started",0),
("F6.2","WS6","File 5 real clients end-to-end","Generate → MCA-validate → CS sign-off → ready to upload.","Must",6,"F6.1","W11–W13","Claude+CS","Not Started",0),
("F6.3","WS6","Long-tail fixes from pilot","Fix issues surfaced by real filings.","Must",4,"F6.2","W12–W13","Claude","Not Started",0),
("F6.4","WS6","Board demo + handover","Live demo + handover of the working tool.","Must",1,"F6.2","W13","Claude+CS","Not Started",0),
]
table_sheet("4. Feature Plan","Feature & Capability Plan","Everything to be built this quarter, by workstream. Status is a dropdown; the row colours itself.",feat_headers,feat_w,feat,10,"TOTAL BUILD-DAYS",6)

# ---- 5. UI/UX
ui_headers=["ID","Screen / flow","Purpose (user value)","Deliverable","Weeks","Owner","Status"]
ui_w=[6,28,40,22,8,12,13]
ui=[
("U1","Wizard IA / flow refresh","Clear 6-step path a CS can follow without training","Updated flow + nav","W3","Claude","Not Started"),
("U2","Company & identity forms","Capture company master data with inline validation","Forms + validation","W3–W4","Claude","Not Started"),
("U3","Parties & shareholders (dynamic lists)","Add/remove related parties, >5% holders with PAN/%","Repeatable list UI","W4–W5","Claude","Not Started"),
("U4","CARO & disclosures (plain-English)","CS answers applicability/narratives without XBRL jargon","Guided Q&A form","W5–W6","Claude","Not Started"),
("U5","Notes-captured & review polish","Show every extracted figure + its source cell for trust","Review screen v2","W6–W7","Claude","Not Started"),
("U6","Validation-results screen","Errors as plain-English with click-to-fix","Results panel","W6–W9","Claude","Not Started"),
("U7","Human-readable preview","See the filing as a statement before generating","PDF/HTML preview","W7–W8","Claude","Not Started"),
("U8","Login + client dashboard","Staff sign-in; pick a client/filing; see status","Dashboard + auth UI","W6–W8","Claude","Not Started"),
("U9","Maker-checker / sign-off screens","Preparer submits, CS reviews & signs","Sign-off UI","W7–W8","Claude","Not Started"),
("U10","Accessibility & responsive pass","Usable, legible, keyboard-navigable","A11y review + fixes","W12","Claude","Not Started"),
]
table_sheet("5. UI-UX Plan","UI / UX Development Plan","Screens and flows to design and build, with the user value each delivers.",ui_headers,ui_w,ui,7)

# ---- 6. SECURITY
sec_headers=["ID","Security / compliance activity","Category","DPDP relevance","Weeks","Owner","Status"]
sec_w=[6,34,16,28,8,12,13]
sec=[
("S1","Threat model + security requirements","Governance","Defines what PII is protected & how","W5","Claude+CS","Not Started"),
("S2","Authentication + session hardening","Access","Limits who can reach client data","W5–W6","Claude","Not Started"),
("S3","Role-based access + per-client authorization","Access","Need-to-know access to PII","W6–W7","Claude","Not Started"),
("S4","Encryption at rest + key management","Data protection","Core DPDP safeguard for stored data","W8","Claude","Not Started"),
("S5","Secrets management (no plaintext .env)","Data protection","Protects API keys & credentials","W8","Claude","Not Started"),
("S6","Secure upload + input validation","App security","Prevents malicious/oversized uploads","W9","Claude","Not Started"),
("S7","Immutable audit log","Accountability","Who-did-what evidence for DPDP/audit","W9–W10","Claude","Not Started"),
("S8","Dependency / vulnerability scan (SCA)","App security","Known-CVE hygiene","W10","Claude","Not Started"),
("S9","Backups + tested DR restore","Resilience","Availability + recovery obligation","W10–W11","Claude","Not Started"),
("S10","Security review / pen-test (pre go-live)","Assurance","Independent check before real data","W12","Claude+CS","Not Started"),
("S11","DPDP controls + privacy notice + retention","Compliance","Consent, retention, data-subject rights","W10–W12","Claude+CS","Not Started"),
("S12","Incident-response runbook","Governance","Breach notification readiness","W12","Claude+CS","Not Started"),
]
table_sheet("6. Security & Compliance","Security & Compliance Activities","Start in W5; the tool holds client PII (PANs, DINs, financials) so these are funded, not optional.",sec_headers,sec_w,sec,7)

# ---- 7. DOCUMENTATION
doc_headers=["ID","Document / README","Audience","What it contains","Owner","Weeks","Status"]
doc_w=[6,30,16,40,12,8,13]
doc=[
("D1","README (repository)","Developers","Setup, architecture, how to run, test, build the taxonomy DB","Claude","W2","Not Started"),
("D2","User Guide (wizard manual)","CS / staff","Step-by-step with screenshots: upload → map → classify → validate → generate → file","Claude+CS","W9–W12","Not Started"),
("D3","CS Review & Sign-off Checklist","CS","Exactly what to verify before approving a filing (see sheet 8)","Claude+CS","W6","Not Started"),
("D4","Admin / Deployment Guide","IT / admin","Install, configure, deploy, backup, restore, secrets","Claude","W11","Not Started"),
("D5","Security & Data-Handling Policy","Firm / DPDP","Data flows, encryption, access, retention, breach process, privacy notice","Claude+CS","W11","Not Started"),
("D6","Taxonomy & Mapping Reference","CS / power users","How line items map to MCA elements; member/axis cheat-sheet","Claude","W8","Not Started"),
("D7","MCA Error Cookbook / Troubleshooting","CS / staff","Common MCA tool errors → cause → fix (living document)","Claude","W6–W13","Not Started"),
("D8","New-Client Onboarding SOP","CS / staff","How to set up and file a brand-new client","Claude+CS","W10","Not Started"),
("D9","Release Notes / Changelog","All","What shipped each release","Claude","W13","Not Started"),
("D10","Validation & Test Report","Board / audit","Evidence: tests green, MCA-clean pilot filings, reconciliations","Claude","W13","Not Started"),
]
table_sheet("7. Documentation","Documentation & READMEs","Files to author this quarter so the tool is operable and auditable without the builders.",doc_headers,doc_w,doc,7)

# ---- 8. CS EFFORT & SIGN-OFF
cs_headers=["ID","CS activity","What the CS checks / approves","Phase","Est. hours","Weeks","Frequency","Status"]
cs_w=[6,28,40,8,9,10,14,13]
cs=[
("CS1","Run MCA validation tool on test filings","That generated XBRL passes MCA's tool clean; capture every error","WS1",36,"W1–W13","Each build iteration","Not Started"),
("CS2","Provide diverse client datasets","Supply 5 clients' financials + reports (and sanitise)","WS3",10,"W1–W6","Once per client","Not Started"),
("CS3","Answer judgment questions","Which disclosures/classifications/CARO remarks apply","WS1/2",12,"W2–W9","Ongoing","Not Started"),
("CS4","Review generated filings for correctness","Line-by-line (first 2 clients), then spot-check; ties to audited accounts","WS6",24,"W4–W13","Per client","Not Started"),
("CS5","Validate note schedules & disclosures","Figures, members, classifications per client are correct","WS1/2",12,"W6–W11","Per client","Not Started"),
("CS6","UAT of the data-entry UI","The forms capture everything correctly & are usable","WS2",8,"W7–W9","Once","Not Started"),
("CS7","Maker-checker definition & approval","Approve the review/sign-off workflow design","WS4",4,"W7","Once","Not Started"),
("CS8","Final sign-off per pilot client","The legal attestation that the filing = the audited accounts","WS6",10,"W11–W13","Per client (5)","Not Started"),
("CS9","DPDP / data-handling review","Approve retention, consent, privacy notice, access model","WS4",4,"W10–W12","Once","Not Started"),
("CS10","Review user documentation","Confirm the guide & checklist are accurate for a CS","WS5",6,"W12–W13","Once","Not Started"),
("CS11","Board demo participation","Co-present the pilot results","WS6",2,"W13","Once","Not Started"),
("CS12","Weekly review & steering","Short weekly sync to unblock & prioritise","All",2*13//13*4,"W1–W13","Weekly (~0.3h)","Not Started"),
]
ws_cs,last_cs = table_sheet("8. CS Effort & Sign-off","CS Effort & Sign-off Responsibilities","The Company Secretary's time and the approvals only the CS can give. ~10 hrs/week. The CS is accountable for correctness and the filing attestation.",cs_headers,cs_w,cs,8,"TOTAL CS HOURS",5)

# ---- 9. MILESTONES
ms_headers=["Milestone","Target (week / date)","Acceptance criteria (board / CS gate)","Gate owner","Status"]
ms_w=[8,18,52,16,13]
ms_rows=[
("M1","W2 / 11-Jul","Local validation harness runs on every generate; schemaRef/header fix confirmed clean on the official MCA tool","CS + Project","Not Started"),
("M2","W6 / 08-Aug","One real client generates and PASSES the MCA tool with zero errors (rule parity v1)","CS","Not Started"),
("M3","W9 / 29-Aug","Data-entry UI live end-to-end (no hand-edited files); human-readable preview PDF produced","CS (UAT)","Not Started"),
("M4","W10 / 05-Sep","3 diverse clients generate + validate MCA-clean","CS","Not Started"),
("M5","W12 / 19-Sep","Security baseline live: auth, RBAC, encryption, secrets, audit, backups, deploy; DPDP notice approved","Board + CS","Not Started"),
("M6","W13 / 30-Sep","5 clients filed end-to-end with CS sign-off; documentation complete; board demo delivered","Board","Not Started"),
]
table_sheet("9. Milestones","Milestones & Acceptance Gates","Each milestone is a go/no-go the board or CS signs before the next phase proceeds.",ms_headers,ms_w,ms_rows,5)

# ---- 10. MASTER TRACKER
tr_headers=["ID","Workstream","Deliverable","Owner","Due week","Priority","Status","% done","Notes / blockers"]
tr_w=[7,9,40,12,9,9,13,7,30]
tracker=[]
for f in feat: tracker.append((f[0],f[1],f[2],f[8],f[7],f[4],"Not Started",0,""))
for u in ui: tracker.append((u[0],"WS2-UI",u[1],u[5],u[4],"-","Not Started",0,""))
for s in sec: tracker.append((s[0],"WS4-Sec",s[1],s[5],s[4],"-","Not Started",0,""))
for d in doc: tracker.append((d[0],"WS5-Doc",d[1],d[4],d[5],"-","Not Started",0,""))
for m in ms_rows: tracker.append((m[0],"Milestone",m[2][:50],m[3],m[1],"Gate","Not Started",0,""))
ws_tr,last_tr = table_sheet("10. Master Tracker","Master Delivery Tracker","Single source of truth — every deliverable. Set Status from the dropdown; rows colour automatically. Filter by workstream / week.",tr_headers,tr_w,tracker,7)
ws_tr.auto_filter.ref = f"A4:I{last_tr}"

# ---- 11. RISK REGISTER
rk_headers=["ID","Risk","Likelihood","Impact","Mitigation","Owner","Status"]
rk_w=[6,34,12,10,40,12,13]
rk=[
("R1","MCA tool runs only on CS's Windows machine → validation loop bottleneck","High","High","Front-load Phase 0; async error capture; batch fixes; CS books fixed slots","CS","Not Started"),
("R2","Hidden MCA business rules surface late → rework","Medium","High","Test 3–5 diverse clients early (W8–W10), not just the golden","Claude+CS","Not Started"),
("R3","One-golden bias — assumptions break on other clients","Medium","High","Multi-client generality workstream; reconcile each new client","Claude+CS","Not Started"),
("R4","Security scope underestimated","Medium","High","Start W5 with a threat model; independent review W12","Claude+CS","Not Started"),
("R5","DPDP compliance gaps with real PII","Medium","High","CS/legal review W10–W12; encryption + retention + notice","CS","Not Started"),
("R6","API cost / key exposure","Low","Medium","Server-side key, rate limits, budget caps, secrets store","Claude","Not Started"),
("R7","Client PII exposure (repos, backups, logs)","Low","High","No client data in code/public repos; encryption; access control","Claude+CS","Not Started"),
("R8","Scope creep (Ind-AS / CFS pulled into Q3)","Medium","Medium","Explicitly OUT of Q3; change-control for additions","Project","Not Started"),
("R9","CS availability below ~10 hrs/week","Medium","High","Protect CS time in the plan; reprioritise pilot scope if needed","Board","Not Started"),
]
table_sheet("11. Risk Register","Risk Register","Top risks for the quarter with mitigations and owners. Review weekly.",rk_headers,rk_w,rk,7)

# ---- 12. EFFORT SUMMARY
ws = wb.create_sheet("12. Effort Summary"); ws.sheet_view.showGridLines=False
title_block(ws,"Effort & Capacity Summary","Roll-up of engineering build-days and CS hours across the quarter.",5)
for i,w in enumerate([3,34,16,16,30],1): ws.column_dimensions[get_column_letter(i)].width=w if i>1 else 3
header_row(ws,4,["","Workstream","Build-days","CS-hours (linked)","Notes"],None)
ws.column_dimensions["A"].width=3
wsum=[
("WS1 — MCA validation & filing correctness","='4. Feature Plan'!F5+'4. Feature Plan'!F6+'4. Feature Plan'!F7+'4. Feature Plan'!F8+'4. Feature Plan'!F9+'4. Feature Plan'!F10+'4. Feature Plan'!F11","Critical path — gates everything"),
("WS2 — Data-entry UI / UX","=SUM('4. Feature Plan'!F12:F20)","Removes hand-edited config"),
("WS3 — Multi-client & matcher","=SUM('4. Feature Plan'!F21:F25)","Generality beyond the golden"),
("WS4 — Security & productionization","=SUM('4. Feature Plan'!F26:F35)","Funded, not optional"),
("WS6 — Pilot & UAT","=SUM('4. Feature Plan'!F36:F39)","Real filings with sign-off"),
]
r=5
for name,formula,note in wsum:
    cell(ws,r,2,name,bold=True,fill=LIGHT)
    cell(ws,r,3,formula,align="center")
    cell(ws,r,4,"",align="center",fill=GREY)
    cell(ws,r,5,note,wrap=True,size=9); r+=1
cell(ws,r,2,"TOTAL ENGINEERING BUILD-DAYS",bold=True,color="FFFFFF",fill=NAVY)
cell(ws,r,3,f"=SUM(C5:C{r-1})",bold=True,color="FFFFFF",fill=NAVY,align="center")
cell(ws,r,4,"='8. CS Effort & Sign-off'!E"+str(last_cs+1),bold=True,color="FFFFFF",fill=NAVY,align="center")
cell(ws,r,5,"Build-days are Claude-assisted & run concurrently within 13 weeks",fill=NAVY,color="FFFFFF",wrap=True,size=9)
tot=r
r+=2
for k,v in [("Working duration","13 weeks (Q3: 01 Jul – 30 Sep 2026)"),
            ("Total CS commitment","≈ 130 hours  (≈ 10 hrs/week)"),
            ("CS availability assumption","~10 hrs/week sustained — see Risk R9"),
            ("Pilot output","5 real clients filed end-to-end"),
            ("Out of scope (Q3)","Ind-AS, Consolidated FS, Cost audit, SaaS scale")]:
    cell(ws,r,2,k,bold=True,fill=LIGHT); ws.merge_cells(start_row=r,start_column=3,end_row=r,end_column=5)
    cell(ws,r,3,v,wrap=True); r+=1

wb.save("XBRL_CS_Tool_Q3_2026_Delivery_Plan.xlsx")
print("saved")
