import re
from datetime import date, timedelta
from openpyxl import load_workbook
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.formatting.rule import CellIsRule
from openpyxl.utils import get_column_letter

FONT="Arial"; NAVY="1F3864"; BLUE="2E5496"; STEEL="8EAADB"; LIGHT="D9E1F2"; BAND="F2F5FB"
GREEN="C6EFCE"; GREENF="006100"; AMBER="FFEB9C"; AMBERF="9C6500"; GREY="E7E6E6"; GREYF="595959"; RED="FFC7CE"; REDF="9C0006"
WSC={"WS1":"BDD7EE","WS2":"C6E0B4","WS3":"FFE699","WS4":"F4B6C2","WS5":"D9D2E9","WS6":"FCE4D6"}
thin=Side(style="thin",color="BFBFBF"); BORDER=Border(left=thin,right=thin,top=thin,bottom=thin)

def cl(ws,r,c,v=None,bold=False,size=10,color="000000",fill=None,align="left",wrap=False,italic=False,numfmt=None):
    x=ws.cell(row=r,column=c,value=v)
    x.font=Font(name=FONT,bold=bold,size=size,color=color,italic=italic)
    x.alignment=Alignment(horizontal=align,vertical="center",wrap_text=wrap)
    if fill: x.fill=PatternFill("solid",fgColor=fill)
    if numfmt: x.number_format=numfmt
    x.border=BORDER; return x

def title_block(ws,t,s,n):
    ws.merge_cells(start_row=1,start_column=1,end_row=1,end_column=n)
    c=ws.cell(1,1,t); c.font=Font(name=FONT,bold=True,size=15,color="FFFFFF"); c.fill=PatternFill("solid",fgColor=NAVY); c.alignment=Alignment(vertical="center")
    ws.row_dimensions[1].height=30
    ws.merge_cells(start_row=2,start_column=1,end_row=2,end_column=n)
    c=ws.cell(2,1,s); c.font=Font(name=FONT,size=10,color="FFFFFF",italic=True); c.fill=PatternFill("solid",fgColor=BLUE)
    ws.row_dimensions[2].height=18

def header(ws,r,heads,widths):
    for i,h in enumerate(heads,1): cl(ws,r,i,h,bold=True,size=10,color="1F3864",fill=STEEL,align="center",wrap=True)
    for i,w in enumerate(widths,1): ws.column_dimensions[get_column_letter(i)].width=w
    ws.row_dimensions[r].height=30

def status_dv(ws,col,r1,r2):
    dv=DataValidation(type="list",formula1='"Not Started,In Progress,Done,Blocked,At Risk"',allow_blank=True)
    ws.add_data_validation(dv); dv.add(f"{col}{r1}:{col}{r2}"); rng=f"{col}{r1}:{col}{r2}"
    for val,f,fc,b in [("Done",GREEN,GREENF,True),("In Progress",AMBER,AMBERF,True),("Not Started",GREY,GREYF,False),("Blocked",RED,REDF,True),("At Risk",RED,REDF,False)]:
        ws.conditional_formatting.add(rng,CellIsRule(operator="equal",formula=[f'"{val}"'],fill=PatternFill("solid",fgColor=f),font=Font(name=FONT,color=fc,bold=b)))

# ---- Q3 2026 Monday-based weeks
W1=date(2026,6,29); assert W1.weekday()==0
def wk_start(i): return W1+timedelta(weeks=i-1)
def wk_end(i): return wk_start(i)+timedelta(days=4)
def parse_weeks(s):
    n=[int(x) for x in re.findall(r"\d+", str(s))]
    return (n[0], n[-1]) if n else (1,1)

wb=load_workbook("XBRL_CS_Tool_Q3_2026_Delivery_Plan.xlsx")
fp=wb["4. Feature Plan"]
feats=[]
for r in range(5,40):
    idv=fp.cell(r,1).value
    if not idv: break
    feats.append(dict(id=idv, wsid=fp.cell(r,2).value, task=fp.cell(r,3).value,
                      bdays=fp.cell(r,6).value, dep=fp.cell(r,7).value,
                      weeks=fp.cell(r,8).value, owner=fp.cell(r,9).value))

# =================== DETAILED SCHEDULE
ws=wb.create_sheet("Detailed Schedule"); ws.sheet_view.showGridLines=False
heads=["ID","WS","Task","Owner","Start","End","Working days","Build-days (effort)","CS involved","Depends on","Status","% done"]
widths=[7,6,38,12,13,13,11,11,10,9,13,7]
title_block(ws,"Detailed Schedule — dated task plan (Q3 FY2026)","Every build task with start/end dates, window duration and effort. Weeks are Monday-commencing.  Status is a dropdown.",len(heads))
header(ws,4,heads,widths); ws.freeze_panes="A5"
r=5
for f in feats:
    a,b=parse_weeks(f["weeks"])
    s,e=wk_start(a),wk_end(b)
    dur=(b-a+1)*5
    cs="Yes" if "CS" in str(f["owner"]) else "No"
    cl(ws,r,1,f["id"],size=9); cl(ws,r,2,f["wsid"],size=9,align="center",fill=WSC.get(f["wsid"]))
    cl(ws,r,3,f["task"],size=9,wrap=True); cl(ws,r,4,f["owner"],size=9,align="center")
    cl(ws,r,5,s,size=9,align="center",numfmt="dd-mmm-yyyy"); cl(ws,r,6,e,size=9,align="center",numfmt="dd-mmm-yyyy")
    cl(ws,r,7,dur,size=9,align="center"); cl(ws,r,8,f["bdays"],size=9,align="center")
    cl(ws,r,9,cs,size=9,align="center",bold=(cs=="Yes"),color=(AMBERF if cs=="Yes" else GREYF))
    cl(ws,r,10,f["dep"],size=9,align="center"); cl(ws,r,11,"Not Started",size=9,align="center"); cl(ws,r,12,"0%",size=9,align="center")
    if r%2:
        for c in range(1,13):
            if ws.cell(r,c).fill.fgColor.rgb in (None,"00000000"): ws.cell(r,c).fill=PatternFill("solid",fgColor=BAND)
    ws.row_dimensions[r].height=26; r+=1
last=r-1
cl(ws,r,1,"TOTAL",bold=True,fill=NAVY,color="FFFFFF")
for c in range(2,13): cl(ws,r,c,"",fill=NAVY)
cl(ws,r,8,sum(f["bdays"] for f in feats),bold=True,fill=NAVY,color="FFFFFF",align="center")
cl(ws,r,7,f"{(last-4)} tasks",bold=True,fill=NAVY,color="FFFFFF",align="center")
status_dv(ws,"K",5,last)
ws.auto_filter.ref=f"A4:L{last}"

# =================== WEEKLY PLAN
weekly=[
 (1,"Phase 0 — close the validation loop","Local Arelle+catalog validator running; schemaRef/header fix re-confirmed on the MCA tool; start gathering 5 clients' data","WS1, WS5",6,""),
 (2,"Validation depth + rule loop starts","Calc-linkbase validation; first MCA rule batch encoded; README drafted","WS1, WS5",6,"◆ M1 (Fri 10-Jul)"),
 (3,"Dimensional validation + UI begins","Definition/dimensional validity; company & identity forms; MCA rules continue","WS1, WS2",8,""),
 (4,"Notes coverage + party forms","Nil-able coverage; director/party/shareholder forms; first client deep-review","WS1, WS2",10,""),
 (5,"Disclosures UI + security starts","CARO/disclosures forms; threat model; authentication begins","WS2, WS4",10,""),
 (6,"First client MCA-clean; matcher on","Rule parity v1; LLM matcher enabled; RBAC; preview-PDF + mapping reference begin","WS1, WS2, WS3, WS4",12,"◆ M2 (Fri 14-Aug)"),
 (7,"Tuning + maker-checker","Synonym tuning; CIN master-data prefill; maker-checker workflow; preview PDF","WS2, WS3, WS4",12,""),
 (8,"Multi-client + data protection","Test on diverse clients; encryption at rest; secrets manager; year-2 flow","WS3, WS4",12,""),
 (9,"Data-entry UI live","UI end-to-end (no hand-edited files); validation-results screen; Excel robustness; user guide draft","WS2, WS3, WS5",12,"◆ M3 (Fri 29-Aug)"),
 (10,"3 clients validated; pilot prep","3 diverse clients MCA-clean; audit log; backups; DPDP review; onboard 5 pilot clients","WS3, WS4, WS6",12,"◆ M4 (Fri 05-Sep)"),
 (11,"Pilot filing + deployment","File pilot clients (generate→validate→review); WSGI+HTTPS deploy; DR restore test","WS4, WS6",12,""),
 (12,"Security baseline + hardening","Security review/pen-test; DPDP notice & retention approved; docs; pilot continues","WS4, WS5, WS6",12,"◆ M5 (Fri 19-Sep)"),
 (13,"Sign-off, docs, board demo","5 clients signed-off & ready to file; all docs published; board demo & handover","WS5, WS6",12,"◆ M6 (Tue 30-Sep)"),
]
ws=wb.create_sheet("Weekly Plan"); ws.sheet_view.showGridLines=False
heads=["Week","Commencing (Mon)","Ending (Fri)","Phase focus / theme","Key deliverables due this week","Active workstreams","CS hrs","Milestone / gate","Status"]
widths=[6,16,14,30,46,16,7,20,13]
title_block(ws,"Week-by-Week Plan (W1–W13)  •  29-Jun → 30-Sep 2026","Calendar view: focus, deliverables, CS hours and gates for each of the 13 working weeks.",len(heads))
header(ws,4,heads,widths); ws.freeze_panes="A5"
r=5
for wk,focus,deliv,streams,cshrs,ms in weekly:
    cl(ws,r,1,f"W{wk}",bold=True,align="center",fill=LIGHT)
    cl(ws,r,2,wk_start(wk),align="center",numfmt="dd-mmm-yyyy")
    cl(ws,r,3,wk_end(wk),align="center",numfmt="dd-mmm-yyyy")
    cl(ws,r,4,focus,bold=True,size=9,wrap=True,color=NAVY)
    cl(ws,r,5,deliv,size=9,wrap=True)
    cl(ws,r,6,streams,size=9,align="center")
    cl(ws,r,7,cshrs,align="center",bold=True)
    cl(ws,r,8,ms,size=9,align="center",bold=True,color="C00000")
    cl(ws,r,9,"Not Started",size=9,align="center")
    ws.row_dimensions[r].height=42; r+=1
last=r-1
cl(ws,r,1,"TOTAL",bold=True,fill=NAVY,color="FFFFFF");
for c in range(2,10): cl(ws,r,c,"",fill=NAVY)
cl(ws,r,6,"CS hours →",bold=True,fill=NAVY,color="FFFFFF",align="right")
cl(ws,r,7,sum(w[4] for w in weekly),bold=True,fill=NAVY,color="FFFFFF",align="center")
cl(ws,r,4,"13 working weeks",bold=True,fill=NAVY,color="FFFFFF")
status_dv(ws,"I",5,last)

# position the two new sheets right after the Gantt
order=wb.sheetnames
def move_after(name,after):
    ws=wb[name]; wb._sheets.remove(ws)
    idx=wb.sheetnames.index(after)+1
    wb._sheets.insert(idx,ws)
move_after("Detailed Schedule","3. Roadmap (Gantt)")
move_after("Weekly Plan","Detailed Schedule")

wb.save("XBRL_CS_Tool_Q3_2026_Delivery_Plan.xlsx")
print("added Detailed Schedule + Weekly Plan; CS hrs/week sum =", sum(w[4] for w in weekly))
print("sheets:", wb.sheetnames)
EOF_GUARD = None
