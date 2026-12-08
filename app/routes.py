"""
Wizard routes — the six-step CS filing flow (PRD 1.4).

State: client/filing/audit in the app DB; confirmed mappings in the per-client
mapping memory; the auto-processed review rows cached as review.json in the
filing folder. Step 4 (review & confirm) is the product surface.
"""

import os
import json

from flask import (Blueprint, current_app, render_template, request, session,
                   redirect, url_for, send_file, abort, Response)
from werkzeug.utils import secure_filename

from app import db as appdb
from app import reading, report_reading, services, skeleton
from engine.rounding import rounding_level
from matcher.memory import ClientMemory

bp = Blueprint("wizard", __name__)


@bp.app_context_processor
def _client_context():
    """Expose the active client/FY + furthest reachable step to templates
    (app header context + gated step navigation)."""
    return {"cin": session.get("cin"), "fy": session.get("fy"),
            "nature": session.get("cin") and _nature(),
            "filing_token": _filing_token(),
            "name": session.get("name"), "cs_name": session.get("cs_name"),
            "max_step": _max_step(), "layout_state": _layout_state,
            "layout_enabled": _layout_enabled, "report_state": _report_state}


bp.add_app_template_global(services.offer_version, "offer_version")   # for the banner macro


def _filing_token():
    """'cin|fy|nature' of the open filing (None when none is open): every
    page carries it and posts it back (X-Filing header / filing field)."""
    cin, fy = session.get("cin"), session.get("fy")
    return f"{cin}|{fy}|{_nature()}" if cin and fy else None


@bp.before_app_request
def _same_filing():
    """Standalone and consolidated are worked side by side, but the session
    holds one open filing: a post from a tab drawn for another filing must
    not land in this one's memory, folder or audit. Start switches filing;
    a post without the token (no JS) is let through as before."""
    if request.method != "POST" or request.endpoint in ("wizard.start", "wizard.login"):
        return None
    sent = request.headers.get("X-Filing") or request.form.get("filing")
    mine = _filing_token()
    if sent and mine and sent != mine:
        return ("This page is for another filing — reload it.", 409,
                {"Content-Type": "text/plain; charset=utf-8"})
    return None


def _max_step() -> int:
    """Furthest step the current state legitimately allows. Mirrors the
    server-side route gates: each step needs the previous step's artifact
    on disk — the UI never links further than the data supports."""
    cin, fy = session.get("cin"), session.get("fy")
    if not (cin and fy):
        return 1
    if not _financials_path(cin, fy):
        return 2                                   # must upload first
    if not os.path.exists(os.path.join(_filing_dir(cin, fy), "review.json")):
        return 3                                   # must process first
    if not os.path.exists(os.path.join(_filing_dir(cin, fy), "generated.xml")):
        return 5
    return 6 if _signed_off(cin, fy) else 5

# per-filing artifacts computed from the uploaded workbook
_DERIVED_FROM_WORKBOOK = ("sheet_config.json", "review.json", "tieout.json",
                          "generated.xml", "signoff.json", "xls_converted.json",
                          "mca_pending.json") + reading.FILES

# an .xls carries no usable cell number formats after conversion, so the
# "shown in thousands" display scale cannot be inferred — the CS must check it
_XLS_NOTE = "xls_converted.json"

# server-side upload whitelist (the form's accept= is advisory only)
_ALLOWED_UPLOADS = {
    "financials": {".xlsx", ".xls"},
    "directors_report": {".docx"},
    "auditors_report": {".docx"},
    "last_year_xml": {".xml"},
}


# ---- helpers -----------------------------------------------------------
def _con():
    return appdb.connect(current_app.config["APP_DB"])


# A filing is (CIN, fy, nature): the session's cin / fy / nature. Every
# route reaches the open filing's folder, memory and audit rows through the
# three helpers below, and they all read the nature from the session — so
# no page can read one nature's files and write the other's.
def _nature():
    """The open filing's nature of report (sessions from before filings had
    one are standalone)."""
    nature = session.get("nature", appdb.STANDALONE)
    if nature not in appdb.NATURES:
        abort(400)
    return nature


def _memory(cin):
    """The company's memory for THIS filing's statements (its profile is
    shared by both natures; its confirmations are not)."""
    return ClientMemory(cin, clients_root=current_app.config["CLIENTS_ROOT"],
                        db=current_app.taxonomy, nature=_nature())


def _filing_dir(cin, fy):
    d = appdb.filing_dir(current_app.config["CLIENTS_ROOT"], cin, fy, _nature())
    os.makedirs(os.path.join(d, "uploads"), exist_ok=True)
    return d


def _audit(con, cin, fy, action, **kw):
    appdb.log_audit(con, cin, fy, action, nature=_nature(), **kw)


def _file_tag() -> str:
    """A downloaded file's name tells the two filings of a year apart."""
    return "" if _nature() == appdb.STANDALONE else "-" + _nature()


def _xls_conversion_note(cin, fy):
    """The original .xls filename, when this filing's workbook was converted
    from the legacy format (whose display formats are lost)."""
    path = os.path.join(_filing_dir(cin, fy), _XLS_NOTE)
    if not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh).get("source")
    except (OSError, ValueError):
        return "the uploaded .xls"


def _require_filing():
    cin, fy = session.get("cin"), session.get("fy")
    if not cin or not fy:
        return None, None
    return cin, fy


# ---- the layout read (app/reading.py): a second, AI-located reading ----
# One model call per workbook (figures masked), a minute or two: started on
# upload in a background thread, kept in the filing folder, never waited for.
# Without it — no key, still running, failed, another workbook — every helper
# below answers "nothing" and each page does exactly what it did before.
def _layout_enabled() -> bool:
    return bool(os.environ.get("ANTHROPIC_API_KEY")
                or current_app.config.get("LAYOUT_DECIDE_FN"))


def _start_layout(cin, fy, by_hand=False) -> bool:
    """Begin the layout pass for the uploaded workbook (no-op without a key).
    Tests run it in the request, through read_layout's decide_fn seam.
    by_hand: the CS asked (reading.start limits how often)."""
    xlsx = _financials_path(cin, fy)
    if not (xlsx and _layout_enabled()):
        return False
    cfg = current_app.config
    run = cfg.get("LAYOUT_RUN") or ((lambda job: job()) if cfg.get("TESTING") else None)
    try:
        return reading.start(_filing_dir(cin, fy), xlsx, run=run,
                             decide_fn=cfg.get("LAYOUT_DECIDE_FN"), by_hand=by_hand)
    except Exception:                      # an extra: never fail an upload over it
        current_app.logger.exception("layout pass could not start for %s", xlsx)
        return False


def _layout_state() -> dict:
    """For the one-line status on Sheets and Process: the pass's state for
    this filing's workbook, and whether it can be (re)started."""
    cin, fy = session.get("cin"), session.get("fy")
    xlsx = _financials_path(cin, fy) if cin and fy else None
    none = {"state": "none", "restarts": 0, "retry_in": 0}
    if not xlsx:
        return {**none, "can_start": False}
    try:
        st = reading.status(_filing_dir(cin, fy), xlsx)
    except OSError:
        st = none
    return {**st, "can_start": _layout_enabled(),
            "spent": st["restarts"] >= reading.RESTART_MAX}


def _layout_choice(cin, fy):
    """What the layout read says about each statement's sheet and unit
    (reading.sheet_choices), or None without a layout for this workbook."""
    xlsx = _financials_path(cin, fy)
    try:
        layout = reading.load_layout(_filing_dir(cin, fy), xlsx)
        return reading.sheet_choices(layout, xlsx) if layout else None
    except Exception:
        current_app.logger.exception("layout choice failed for %s", xlsx)
        return None


def _reading_questions(cin, fy) -> list:
    """Open questions from the proof of the layout read ([] without one)."""
    from app import questions
    d, xlsx = _filing_dir(cin, fy), _financials_path(cin, fy)
    found = reading.findings(d, xlsx, _sheet_config(cin, fy)) if xlsx else None
    return questions.reading_questions(found, reading.acknowledged(d)) if found else []


def _note_lines(cin, fy) -> dict:
    """{note title: [NoteLine]} from the layout read, for the notes that
    passed its gate (reading.note_lines); {} without one."""
    return reading.note_lines(_filing_dir(cin, fy), _financials_path(cin, fy),
                              _sheet_config(cin, fy))


# ---- this year's reports (app/report_reading.py) ------------------------
# The directors' report, the auditor's report and the sign-off under the
# balance sheet, read once per set of documents off the request thread: by
# pattern always, with one AI call (identifiers masked) saying which is whose
# when a key is set. What it finds is only ever OFFERED (services.last_year_offer).
def _reports_ai() -> bool:
    return bool(os.environ.get("ANTHROPIC_API_KEY")
                or current_app.config.get("REPORT_DECIDE_FN"))


def _report_paths(cin, fy) -> dict:
    return {**_report_docx(cin, fy), "financials": _financials_path(cin, fy)}


def _fy_end(cin, fy):
    return services.reporting_period_from_fy(
        fy, services.load_profile(_memory(cin)).get("financial_year_end")).cy_end


def _bs_sheet(cin, fy):
    """The sheet the CS files the balance sheet from, once chosen."""
    return ((_sheet_config(cin, fy) or {}).get("BS") or {}).get("sheet")


def _report_key(cin, fy):
    return report_reading.key_for(_report_paths(cin, fy), _fy_end(cin, fy), _reports_ai())


def _start_reports(cin, fy, by_hand=False) -> bool:
    """Begin reading this filing's reports (tests run it in the request)."""
    cfg, paths, chosen = current_app.config, _report_paths(cin, fy), _bs_sheet(cin, fy)

    def sheet():                           # runs inside the pass: no app context
        if chosen or not paths.get("financials"):
            return chosen
        from extraction.excel import extract_statements
        try:
            return extract_statements(paths["financials"], None).meta["sections"].get("BS")
        except Exception:
            return None
    run = cfg.get("REPORT_RUN") or ((lambda job: job()) if cfg.get("TESTING") else None)
    try:
        fy_end = _fy_end(cin, fy)
        return report_reading.start(
            _filing_dir(cin, fy), paths, report_reading.spec_for(current_app.taxonomy, fy_end),
            fy_end, sheet_fn=sheet, run=run, decide_fn=cfg.get("REPORT_DECIDE_FN"),
            ai=_reports_ai(), by_hand=by_hand)
    except Exception:                      # an extra: never fail an upload over it
        current_app.logger.exception("report reading could not start for %s %s", cin, fy)
        return False


def _documents(cin, fy):
    """What this year's reports offer (report_reading.offer), or None."""
    try:
        return report_reading.offer(_filing_dir(cin, fy), _report_key(cin, fy),
                                    _bs_sheet(cin, fy))
    except Exception:
        current_app.logger.exception("report reading unusable for %s %s", cin, fy)
        return None


def _report_state() -> dict:
    """For the one-line status on Upload: the reading's state for the
    documents on file, and whether the AI is part of it."""
    cin, fy = session.get("cin"), session.get("fy")
    none = {"state": "none", "restarts": 0, "retry_in": 0}
    try:
        st = report_reading.status(_filing_dir(cin, fy), _report_key(cin, fy)) \
            if cin and fy else none
    except Exception:
        st = none
    return {**st, "ai": _reports_ai(), "spent": st["restarts"] >= report_reading.RESTART_MAX,
            "any": bool(cin and fy and any(_report_paths(cin, fy).values()))}


@bp.route("/reports/status", methods=["GET"])
def report_status():
    if not _require_filing()[0]:
        abort(403)
    return render_template("partials/report_status.html")


@bp.route("/reports/restart", methods=["POST"])
def report_restart():
    """Read the reports again after a failed or interrupted pass (limited
    like the layout's: each try with the AI on is a model call)."""
    cin, fy = _require_filing()
    if not cin:
        abort(403)
    _start_reports(cin, fy, by_hand=True)
    return render_template("partials/report_status.html")


@bp.route("/layout/status", methods=["GET"])
def layout_status():
    """The status line, polled while the pass runs."""
    if not _require_filing()[0]:
        abort(403)
    return render_template("partials/layout_status.html", polled=True,
                           page=request.args.get("page", ""))


@bp.route("/layout/restart", methods=["POST"])
def layout_restart():
    """Read the layout again after a failed or interrupted pass (or one
    never made: a key added later). Each try is a model call, so it does
    nothing while a pass is running or done, within a minute of a failure,
    or after three tries for this workbook (the status line says which)."""
    cin, fy = _require_filing()
    if not cin:
        abort(403)
    _start_layout(cin, fy, by_hand=True)
    return render_template("partials/layout_status.html", polled=True,
                           page=request.form.get("page", ""))


# ---- Step 1: start -----------------------------------------------------
@bp.route("/login", methods=["GET", "POST"])
def login():
    """Optional shared-password gate (XBRL_ACCESS_PASSWORD). The tool is a
    single-user localhost app; this exists so it can be exposed on a firm
    network without becoming open to everyone."""
    import hmac
    password = current_app.config.get("ACCESS_PASSWORD")
    if not password:
        return redirect(url_for("wizard.index"))
    error = None
    nxt = request.values.get("next", "")
    if request.method == "POST":
        if hmac.compare_digest(request.form.get("password", ""), password):
            session["authed"] = True
            if not nxt.startswith("/") or nxt.startswith("//"):
                nxt = url_for("wizard.index")
            return redirect(nxt)
        error = "That password doesn't match."
    return render_template("login.html", error=error, next=nxt)


@bp.route("/", methods=["GET"])
def index():
    con = _con()
    clients = appdb.list_clients(con)
    con.close()
    return render_template("step1_start.html", step=1, clients=clients)


@bp.route("/start", methods=["POST"])
def start():
    import re
    cin = (request.form.get("cin") or "").strip().upper()
    name = (request.form.get("name") or "").strip()
    cs_name = " ".join((request.form.get("cs_name") or "").split())[:80]
    fy = (request.form.get("fy") or "").strip()
    if fy == "custom":                     # "Add another year…" free entry
        fy = (request.form.get("fy_custom") or "").strip()
    taxonomy = request.form.get("taxonomy", "C&I")
    nature = request.form.get("nature") or appdb.STANDALONE
    errors = []
    if nature not in appdb.NATURES:
        errors.append("Choose whether these are the standalone or the consolidated "
                      "financial statements.")
    if not re.fullmatch(r"[A-Z0-9]{21}", cin):
        errors.append("CIN must be exactly 21 letters/digits (e.g. U51909KA2021PTC153732).")
    if not name:
        errors.append("Company name is required.")
    if len(cs_name) < 3:
        errors.append("Your name (the CS doing this filing) is required — it "
                      "is recorded against every confirmation.")
    # strict: fy drives the reporting-period dates AND the filing folder path —
    # accept only YYYY-YY with consecutive years (fail closed on typos)
    m = re.fullmatch(r"(\d{4})-(\d{2})", fy)
    if not m or int(m.group(2)) != (int(m.group(1)) + 1) % 100:
        errors.append("Financial year must look like 2024-25 (April–March, "
                      "consecutive years).")
    if errors:
        return render_template("step1_start.html", step=1, errors=errors,
                               form=request.form)
    con = _con()
    appdb.upsert_client(con, cin, name, taxonomy)
    appdb.start_filing(con, cin, fy, nature)
    con.close()
    session.update(cin=cin, fy=fy, nature=nature, name=name, cs_name=cs_name)
    return redirect(url_for("wizard.company"))


@bp.route("/company", methods=["GET", "POST"])
def company():
    """Company details the filing needs that no workbook carries (name,
    registered office, listed status, PAN…). Inputs, dropdowns and format
    checks come from the profile_fields.json binding + the taxonomy. Once
    last year's filing is uploaded, what it said is quoted beside each box
    the profile has no answer for — never filled in for the CS."""
    cin, fy = _require_filing()
    if not cin:
        return redirect(url_for("wizard.index"))
    mem, db = _memory(cin), current_app.taxonomy
    client_name = session.get("name", "")
    last = _last_year_xml(cin, fy)
    if request.method == "POST":
        errors = services.save_company(mem, request.form, db, client_name, fy=fy)
        if not errors:
            con = _con()
            _audit(con, cin, fy, "company_details",
                   confirmed_by=_cs())
            con.close()
            if request.form.get("add"):           # "save and add another <row>"
                return redirect(url_for("wizard.company") + "#" + request.form["add"])
            return redirect(url_for("wizard.upload"))
        profile = services.load_profile(mem)
        carried = services.last_year_offer(mem, db, last, fy, profile,
                                           documents=_documents(cin, fy))
        fields, sections = services.company_fields(
            db, profile, client_name, posted=request.form, carried=carried,
            filing=_filing_values())
        return render_template("step1_company.html", step=1, fields=fields,
                               sections=sections, errors=errors, carried=carried,
                               carried_groups=_carried_groups("company"))
    profile = services.load_profile(mem)
    # this year's own level of rounding, not another year's (services.
    # filing_rounding_level)
    profile = {**profile, **services.filing_level_override(mem, fy)}
    carried = services.last_year_offer(mem, db, last, fy, profile,
                                           documents=_documents(cin, fy))
    fields, sections = services.company_fields(db, profile, client_name,
                                               carried=carried, filing=_filing_values())
    return render_template("step1_company.html", step=1, fields=fields,
                           sections=sections, carried=carried,
                           carried_groups=_carried_groups("company"))


def _filing_values() -> dict:
    """What the Company page shows fixed from the open filing."""
    return {services.NATURE_FIELD: services.nature_option(current_app.taxonomy, _nature())}


def _carried_groups(page: str) -> list:
    """Which carried-forward groups a page shows: the Company page its own
    fields and row sections, the Disclosures page everything else."""
    cfg = services._fields_cfg()
    company = ["company"] + [e["source"] for e in cfg.get("company_entities", [])]
    if page == "company":
        return company
    return ["disclosures", "notes", "caro"] + [e["source"] for e in
                                               cfg.get("disclosure_entities", [])]


@bp.route("/use-last-year", methods=["POST"])
def use_last_year():
    """One explicit click: save everything that was read for this page —
    last year's standing details and what this year's reports say (the CS
    then checks and corrects them there). Never among them: last year's
    dates, amounts and answers about the year; an auditor's remark the AI
    chose; a person this year's reports do not name, or name without a DIN
    or other identifier. The button's address
    carries the version of what the page listed (`offer`); without it, or
    with another, nothing is saved."""
    cin, fy = _require_filing()
    if not cin:
        abort(403)
    page = request.args.get("page")       # the page's own form fields are ignored
    if page not in ("company", "disclosures"):
        abort(400)
    mem, db = _memory(cin), current_app.taxonomy
    last = _last_year_xml(cin, fy)
    groups = set(_carried_groups(page))
    docs = _documents(cin, fy)
    bulk = [i for i in services.carry_forward_pending(mem, db, last, fy=fy, documents=docs)
            if i["group"] in groups and not i["individual"]]
    # the button was drawn for exactly the details the page listed: when they
    # are no longer those (the reports finished reading, a file was replaced)
    # nothing is saved and the page shows what there is now
    if bulk and request.args.get("offer") != services.offer_version(bulk):
        return redirect(url_for(f"wizard.{page}", stale=1))
    n = sum(services.accept_carried(mem, db, last, [i["key"]], confirmed_by=_cs(), fy=fy,
                                    documents=docs) for i in bulk)
    if n:
        con = _con()
        _audit(con, cin, fy, "accept_carried", label=f"{page}: {n} details",
               source="manual", confirmed_by=_cs())
        con.close()
    return redirect(url_for(f"wizard.{page}", filled=n))


# ---- Step 2: upload ----------------------------------------------------
@bp.route("/template")
def template():
    """Download the clean Excel template (the reliable fast path)."""
    import io
    from extraction.template import build_template
    buf = io.BytesIO()
    build_template().save(buf)
    buf.seek(0)
    return send_file(
        buf, as_attachment=True, download_name="xbrl-financials-template.xlsx",
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@bp.route("/upload", methods=["GET", "POST"])
def upload():
    cin, fy = _require_filing()
    if not cin:
        return redirect(url_for("wizard.index"))
    if request.method == "POST":
        updir = os.path.join(_filing_dir(cin, fy), "uploads")
        saved, errors = {}, []
        for field, allowed in _ALLOWED_UPLOADS.items():
            f = request.files.get(field)
            if not (f and f.filename):
                continue
            ext = os.path.splitext(f.filename)[1].lower()
            if ext not in allowed:
                errors.append(f"{field.replace('_', ' ').capitalize()}: "
                              f"'{f.filename}' is not an accepted file type "
                              f"({', '.join(sorted(allowed))}).")
                continue
            fname = secure_filename(os.path.basename(f.filename)) or f"file{ext}"
            path = os.path.join(updir, f"{field}_{fname}")
            if field == "last_year_xml":     # checked before it replaces the one on file
                part = path + ".part"
                f.save(part)
                refused = services.nature_mismatch(part, _nature(), "That last-year XML")
                if refused:              # the other statements' filing: never kept
                    os.remove(part)
                    errors.append(refused)
                    continue
                os.replace(part, path)
            else:
                f.save(path)
            if ext == ".xls":                    # legacy format: normalise once
                from extraction.xls_convert import convert_xls_to_xlsx
                xlsx_path = path[:-4] + ".xlsx"
                try:
                    convert_xls_to_xlsx(path, xlsx_path)
                except Exception as exc:
                    os.remove(path)
                    current_app.logger.exception("xls conversion failed: %s", path)
                    errors.append(f"'{f.filename}' looks like an old-format "
                                  f".xls we couldn't read ({type(exc).__name__})."
                                  " Open it in Excel and save as .xlsx, then "
                                  "re-upload.")
                    continue
                os.remove(path)                  # keep only the converted copy
                path = xlsx_path
            saved[field] = path
            if field == "financials":
                note_path = os.path.join(_filing_dir(cin, fy), _XLS_NOTE)
                if os.path.exists(note_path):
                    os.remove(note_path)
                if ext == ".xls":            # display formats are gone
                    with open(note_path, "w", encoding="utf-8") as fh:
                        json.dump({"source": f.filename}, fh)
            # one current file per slot: older uploads for this slot would
            # otherwise shadow the new one (paths are picked by sorted name)
            for old in os.listdir(updir):
                if old.startswith(field + "_") and os.path.join(updir, old) != path:
                    os.remove(os.path.join(updir, old))
            if field == "financials":
                # new workbook: sheet/scale picks, review rows, tie-out and any
                # generated XML all describe the OLD workbook — drop them
                for derived in _DERIVED_FROM_WORKBOOK:
                    p = os.path.join(_filing_dir(cin, fy), derived)
                    if os.path.exists(p):
                        os.remove(p)
                _start_layout(cin, fy)       # background; nothing waits for it
        if set(saved) & set(report_reading.SLOTS):
            # a replaced document: what was read from the old one is gone
            old = os.path.join(_filing_dir(cin, fy), report_reading.FILE)
            if os.path.exists(old):
                os.remove(old)
            _start_reports(cin, fy)          # background; nothing waits for it
        if errors:
            return render_template("step2_upload.html", step=2, errors=errors,
                                   uploaded=_uploaded(cin, fy))
        if "financials" not in saved and not _financials_path(cin, fy):
            return render_template("step2_upload.html", step=2,
                                   errors=["Audited financials (Excel) are required."],
                                   uploaded=_uploaded(cin, fy))
        if _needs_sheet_picker(_financials_path(cin, fy), fy, _layout_choice(cin, fy)):
            return redirect(url_for("wizard.sheets"))
        return redirect(url_for("wizard.process"))
    return render_template("step2_upload.html", step=2, uploaded=_uploaded(cin, fy))


def _uploaded(cin, fy):
    """Which of this filing's documents are already on disk (Step 2 status)."""
    reps = _report_docx(cin, fy)
    return {"financials": bool(_financials_path(cin, fy)),
            "directors_report": "directors_report" in reps,
            "auditors_report": "auditors_report" in reps,
            "last_year_xml": bool(_last_year_xml(cin, fy)),
            "last_year_refused": _last_year_refusal(cin, fy)}


def _financials_path(cin, fy):
    updir = os.path.join(_filing_dir(cin, fy), "uploads")
    files = sorted(os.listdir(updir)) if os.path.isdir(updir) else []
    # .xlsx first: a legacy .xls left from before upload-time conversion must
    # never shadow its converted copy (openpyxl cannot read .xls)
    for want in (".xlsx", ".xls"):
        for f in files:
            if f.startswith("financials_") and f.lower().endswith(want):
                return os.path.join(updir, f)
    return None


def _last_year_upload(cin, fy):
    updir = os.path.join(_filing_dir(cin, fy), "uploads")
    for f in sorted(os.listdir(updir)) if os.path.isdir(updir) else []:
        if f.startswith("last_year_xml_") and f.lower().endswith(".xml"):
            return os.path.join(updir, f)
    return None


def _reference_xml(cin, fy):
    """The same-company/year reference instance on file (the Compare upload),
    used only for the scale check and comparison — never as a source."""
    updir = os.path.join(_filing_dir(cin, fy), "uploads")
    for f in sorted(os.listdir(updir)) if os.path.isdir(updir) else []:
        if f.startswith("reference_xml_") and f.lower().endswith(".xml"):
            return os.path.join(updir, f)
    return None


def _adoption(cin, fy):
    """The audit row if this filing's current XML is an adopted accepted
    reference (and no workbook generation has replaced it since)."""
    con = appdb.connect(current_app.config["APP_DB"])
    try:
        rows = appdb.audit_for(con, cin, fy, nature=_nature())
    finally:
        con.close()
    for r in reversed(rows):
        if r["action"] in ("adopt_reference", "generate"):
            return r if r["action"] == "adopt_reference" else None
    return None


def _last_year_refusal(cin, fy):
    """Why the last-year XML on file is not used (it is the company's filing
    of the other nature), or None."""
    path = _last_year_upload(cin, fy)
    return path and services.nature_mismatch(path, _nature(), "The last-year XML on file")


def _last_year_xml(cin, fy):
    """Last year's filing for THIS filing — the one way every page reaches
    it (proposals, carry-forward, skeleton, prior-year checks): None when
    there is none or it is the filing of the other nature."""
    path = _last_year_upload(cin, fy)
    return None if not path or _last_year_refusal(cin, fy) else path


def _report_docx(cin, fy):
    """Map report source -> uploaded .docx path (directors/auditor reports)."""
    updir = os.path.join(_filing_dir(cin, fy), "uploads")
    out = {}
    for f in sorted(os.listdir(updir)) if os.path.isdir(updir) else []:
        for src in ("directors_report", "auditors_report"):
            if f.startswith(src + "_") and f.lower().endswith(".docx"):
                out[src] = os.path.join(updir, f)
    return out


# ---- Step 3a: which sheet is which statement, and at what scale -------
# XBRL is filed in absolute rupees. A workbook that keeps the same statement
# twice at different scales ("Balance Sheet In Lakh" + "Balance Sheet") can't be
# read by first-match, so the CS picks the sheet and confirms its scale. The
# detected scale is only ever a default in this form — never auto-applied.
_SCALE_CHOICES = [(1, "Rupees (as-is)"), (1000, "'000 (Thousands)"),
                  (100000, "Lakhs")]
_SECTIONS = ("BS", "PL", "CFS")


def _sheet_config(cin, fy):
    path = os.path.join(_filing_dir(cin, fy), "sheet_config.json")
    if not os.path.exists(path):
        return None
    with open(path) as fh:
        return json.load(fh)


def _layout_default(pick, cands, fy_end):
    """The layout read's sheet for one statement as the form's default
    {"sheet", "scale"} — or None when it has none, or its sheet is dated for
    another year (by the rule reader's headings, else the layout's own): a
    statement of another year is never pre-selected."""
    if not pick:
        return None
    cand = next((c for c in cands if c["sheet"] == pick["sheet"]), None)
    years = (cand or {}).get("years") or ([pick["year"]] if pick.get("year") else [])
    if years and fy_end not in years:
        return None
    offered = {s for s, _ in _SCALE_CHOICES}
    if _scale_conflict(pick, cand):          # two suggestions, two answers:
        return {"sheet": pick["sheet"], "scale": None}      # the CS picks
    return {"sheet": pick["sheet"],
            "scale": pick["scale"] if pick.get("scale") in offered
            else ((cand or {}).get("suggested") or 1)}


def _scale_conflict(pick, cand):
    """(layout's scale, rule reader's scale) when BOTH suggest a scale for
    the layout's sheet and the two differ — then neither is a default. None
    when they agree or only one has an opinion."""
    lay, rule = (pick or {}).get("scale"), (cand or {}).get("suggested")
    return (lay, rule) if lay is not None and rule is not None and lay != rule else None


def _scale_name(factor) -> str:
    return dict(_SCALE_CHOICES).get(factor, f"×{factor:,}")


def _layout_differences(choice, cands, fy_end) -> list:
    """Where the layout read does not confirm the as-is reading, one sentence
    each: it takes another sheet for a statement (or finds one the rule
    reader has none for), its figures are in a scaled unit, or its headings
    name another year."""
    out = []
    for sec in _SECTIONS:
        pick = (choice or {}).get(sec)
        if not pick:
            continue
        title = services.SECTION_TITLE[sec]
        rule = cands[sec][0]["sheet"] if cands[sec] else None
        if pick["sheet"] != rule:
            out.append(f"{title}: reading the workbook's layout finds it on “{pick['sheet']}”; "
                       + (f"read as-is it is taken from “{rule}”." if rule
                          else "read as-is no sheet is taken for it."))
        if pick.get("scale") not in (1, None):
            out.append(f"{title}: “{pick['sheet']}” states its figures in {pick['unit']}"
                       + (f" ({pick['unit_cell']})" if pick.get("unit_cell") else "")
                       + ", so they may need converting to rupees.")
        if pick.get("year") and pick["year"] != fy_end:
            out.append(f"{title}: “{pick['sheet']}” is headed {pick['year']}, not this "
                       "filing's year.")
    return out


def _layout_disagrees(choice, cands, fy_end) -> bool:
    return bool(_layout_differences(choice, cands, fy_end))


def _sheet_reading(choice, cands, fy_end) -> dict:
    """Per statement, what the Sheets step says about the layout read: its
    sheet (pre-selected or why not), the unit and the cell stating it, and
    one sentence for each other candidate sheet it did not take."""
    out, offered = {}, {s for s, _ in _SCALE_CHOICES}
    for sec in _SECTIONS:
        pick = (choice or {}).get(sec)
        if not pick:
            continue
        default = _layout_default(pick, cands[sec], fy_end)
        cand = next((c for c in cands[sec] if c["sheet"] == pick["sheet"]), None)
        factor = reading.UNITS.get(pick["unit"])
        others = []
        for c in cands[sec]:
            if c["sheet"] == pick["sheet"]:
                continue
            why = choice["copies"].get(c["sheet"]) or (
                f"it is dated {'/'.join(map(str, c['years']))}"
                if c["years"] and fy_end not in c["years"] else
                f"“{pick['sheet']}” was read as this year's statement")
            others.append((c["sheet"], why))
        out[sec] = {
            "sheet": pick["sheet"], "preselect": default is not None,
            "scale": (default or {}).get("scale"),
            "dated": ((cand or {}).get("years") or [pick.get("year")])[0] if default is None else None,
            "unit": None if pick["unit"] == "unknown" else pick["unit"],
            "unit_cell": pick.get("unit_cell"),
            "stored_full": bool(factor and factor != 1 and pick.get("scale") == 1),
            "not_offered": pick.get("scale") is not None and pick["scale"] not in offered,
            "conflict": [_scale_name(v) for v in _scale_conflict(pick, cand) or ()],
            "others": others}
    return out


def _needs_sheet_picker(xlsx, fy, choice=None) -> bool:
    """Ask the CS only when reading the workbook as-is could be wrong: a
    statement with more than one candidate sheet, a sheet whose CELLS hold
    a scaled unit (thousands/lakhs that must be multiplied — a header alone
    proves nothing: '#,##0,' shows thousands while storing rupees), or a
    sheet dated for another year. Otherwise straight to processing.
    choice: the layout read's sheets (_layout_choice), when there is one —
    it can only add a reason to ask (_layout_disagrees), never remove one."""
    if not xlsx:
        return False
    try:
        cands = services.section_sheet_candidates(xlsx)
    except Exception:                      # unreadable: /process reports it plainly
        current_app.logger.exception("sheet candidates failed for %s", xlsx)
        return False
    fy_end = int(fy[:4]) + 1
    every = [c for v in cands.values() for c in v]
    return (not cands["BS"] or not cands["PL"]        # can't tell: let the CS pick
            or any(len(v) > 1 for v in cands.values())
            or any(c["suggested"] != 1 for c in every)
            or any(c["years"] and fy_end not in c["years"] for c in every)
            or _layout_disagrees(choice, cands, fy_end))


def _sheet_choice_missing(cin, fy) -> bool:
    """Gate for /process and /generate: the sheet step must be completed
    whenever it would ask, and a saved choice must not name a sheet dated
    for another year — a direct POST never reads the workbook as-is then
    (re-run #4 R4-1: last year's sheets were filed as this year's)."""
    xlsx = _financials_path(cin, fy)
    if not xlsx:
        return False
    config = _sheet_config(cin, fy)
    if config is None:
        return _needs_sheet_picker(xlsx, fy, _layout_choice(cin, fy))
    try:
        cands = services.section_sheet_candidates(xlsx)
    except Exception:                      # unreadable: /process reports it plainly
        return False
    fy_end = int(fy[:4]) + 1
    return any(c["years"] and fy_end not in c["years"]
               for sec, pick in config.items() for c in cands.get(sec, [])
               if c["sheet"] == (pick or {}).get("sheet"))


@bp.route("/sheets", methods=["GET", "POST"])
def sheets():
    cin, fy = _require_filing()
    if not cin:
        return redirect(url_for("wizard.index"))
    xlsx = _financials_path(cin, fy)
    if not xlsx:
        return redirect(url_for("wizard.upload"))
    cands = services.section_sheet_candidates(xlsx)
    from extraction.grid import open_book
    all_sheets = open_book(xlsx).sheetnames
    xls_note = _xls_conversion_note(cin, fy)
    fy_end = int(fy[:4]) + 1                  # "2024-25" -> 2025
    choice = _layout_choice(cin, fy)
    read = _sheet_reading(choice, cands, fy_end)
    if request.method == "POST":
        config, errors = {}, []
        for sec in _SECTIONS:
            sheet = request.form.get("sheet_" + sec) or None
            if sheet not in all_sheets:        # only sheets that exist, ever
                sheet = None
            years = next((c["years"] for c in cands[sec] if c["sheet"] == sheet), [])
            if sheet and years and int(fy[:4]) + 1 not in years:
                errors.append(f"“{sheet}” is dated {'/'.join(map(str, years))}, not this "
                              f"filing's year (FY {fy}) — its figures would be filed as "
                              f"this year's. Upload this year's workbook.")
            if sheet is None and sec != "CFS":
                errors.append(f"Choose which sheet is the "
                              f"{services.SECTION_TITLE[sec]}.")
            try:
                scale = int(request.form.get("scale_" + sec) or "")
            except ValueError:               # not posted, or left on "— Choose —"
                scale = None
            rd = read.get(sec) or {}
            if scale not in {s for s, _ in _SCALE_CHOICES}:
                scale = None
            if scale is None and sheet and rd.get("sheet") == sheet and rd.get("conflict"):
                # nothing was pre-selected: the scale has to be the CS's own choice
                errors.append(
                    f"Choose what the figures on “{sheet}” ({services.SECTION_TITLE[sec]}) "
                    f"are in: the sheet states {rd['unit'] or 'no unit'}"
                    + (f" ({rd['unit_cell']})" if rd.get("unit_cell") else "")
                    + f", which suggests {rd['conflict'][0]}, but its cells suggest "
                      f"{rd['conflict'][1]}. The two disagree, so no scale was pre-selected.")
            elif scale is None:
                scale = 1
            config[sec] = {"sheet": sheet, "scale": scale}
        if errors:
            return render_template("step_sheets.html", step=3, errors=errors,
                                   candidates=cands, scales=_SCALE_CHOICES,
                                   titles=services.SECTION_TITLE,
                                   sections=_SECTIONS, config=config,
                                   fy_end=fy_end, all_sheets=all_sheets,
                                   xls_note=xls_note, reading=read)
        with open(os.path.join(_filing_dir(cin, fy), "sheet_config.json"), "w") as fh:
            json.dump(config, fh)
        return redirect(url_for("wizard.process"))
    saved = _sheet_config(cin, fy) or {}
    config = {}
    # sent here by the layout read alone (the rules would have read as-is)?
    # Then say why — it may have finished after the workbook was processed.
    why = [] if saved or _needs_sheet_picker(xlsx, fy) else \
        _layout_differences(choice, cands, fy_end)
    for sec in _SECTIONS:
        # default: the sheet for THIS filing's year (an undated sheet only if
        # none is dated), at the scale its cells are in — never a statement
        # for another year: no default then, the CS must choose
        this_year = [c for c in cands[sec] if fy_end in c["years"]]
        undated = [c for c in cands[sec] if not c["years"]]
        best = (this_year or undated or [None])[0]
        # with a layout read: its sheet, at the scale its cells are in —
        # under the same rule (never a sheet dated for another year)
        config[sec] = (saved.get(sec)
                       or _layout_default((choice or {}).get(sec), cands[sec], fy_end)
                       or {"sheet": best["sheet"] if best else None,
                           "scale": (best or {}).get("suggested") or 1})
    return render_template("step_sheets.html", step=3, candidates=cands,
                           scales=_SCALE_CHOICES, titles=services.SECTION_TITLE,
                           sections=_SECTIONS, config=config, fy_end=fy_end,
                           all_sheets=all_sheets, xls_note=xls_note, reading=read,
                           layout_why=why,
                           processed=os.path.exists(os.path.join(_filing_dir(cin, fy),
                                                                 "review.json")))


# ---- Step 3: auto-process ---------------------------------------------
@bp.route("/process", methods=["GET", "POST"])
def process():
    cin, fy = _require_filing()
    if not cin:
        return redirect(url_for("wizard.index"))
    xlsx = _financials_path(cin, fy)
    if _sheet_choice_missing(cin, fy):
        return redirect(url_for("wizard.sheets"))
    overrides = _sheet_config(cin, fy)
    if request.method == "POST":
        if not xlsx:
            return redirect(url_for("wizard.upload"))
        notes_read = {}                  # notes matched to no statement line / unreadable
        try:
            rows = services.process_filing(xlsx, current_app.taxonomy,
                                           _memory(cin), overrides=overrides,
                                           fy=fy, last_year_xml=_last_year_xml(cin, fy),
                                           note_lines=_note_lines(cin, fy),
                                           note_report=notes_read)
        except Exception as exc:                     # malformed/unreadable workbook
            current_app.logger.exception("process_filing failed for %s", xlsx)
            return render_template(
                "step3_process.html", step=3, has_file=True,
                error=("We couldn't read this workbook "
                       f"({type(exc).__name__}: {exc}). Check it opens in Excel "
                       "and has BS / PL sheets with a Particulars column — or "
                       "use our template for a guaranteed read."))
        if not rows:
            return render_template(
                "step3_process.html", step=3, has_file=True,
                error=("No statement line items were found. The workbook needs "
                       "Balance Sheet / P&L sheets with a Particulars column "
                       "and figure columns — or use our template."))
        with open(os.path.join(_filing_dir(cin, fy), "review.json"), "w") as fh:
            json.dump(services.rows_to_dicts(rows), fh)
        with open(os.path.join(_filing_dir(cin, fy), "review_notes.json"), "w") as fh:
            json.dump(notes_read, fh)
        # extraction tie-out gate: prove every CY/PY figure was captured
        from extraction.tieout import tieout_report
        try:
            tieout = tieout_report(xlsx, overrides)
        except Exception:
            current_app.logger.exception("tieout failed for %s", xlsx)
            tieout = None
        with open(os.path.join(_filing_dir(cin, fy), "tieout.json"), "w") as fh:
            json.dump(tieout, fh)
        # with a layout read: its proof (arithmetic and cross-reading, no
        # model) is stored beside the tie-out and asked on Questions
        reading.findings(_filing_dir(cin, fy), xlsx, overrides)
        con = _con()
        appdb.set_filing_status(con, cin, fy, "processed", _nature())
        con.close()
        return redirect(url_for("wizard.review"))
    return render_template("step3_process.html", step=3, has_file=bool(xlsx))


@bp.route("/reading.xlsx")
def reading_workbook():
    """"This is how we read your financials": the statements and notes as
    read, in the tool's own template layout, each figure beside its source
    cell — from the layout read when there is one, else from the standard
    readers (same writer, same types). Figures are as written in the workbook."""
    import io
    import tempfile
    from extraction import layout as L
    cin, fy = _require_filing()
    if not cin:
        return redirect(url_for("wizard.index"))
    xlsx = _financials_path(cin, fy)
    if not xlsx:
        return redirect(url_for("wizard.upload"))
    def by_rules():
        as_written = {s: {**o, "scale": 1} for s, o in (_sheet_config(cin, fy) or {}).items()
                      if o} or None
        statements = services.extract_statements(xlsx, as_written)
        db = current_app.taxonomy
        titles = {n["note_title"] for n in services.load_classification_notes(db)
                  + services.load_footnote_notes(db)}
        return statements, L.rule_notes(
            xlsx, statements.meta.get("sections", {}).values(), sorted(titles))

    def build(statements, notes):
        with tempfile.TemporaryDirectory() as tmp:
            with open(L.to_standard_workbook(statements, notes, os.path.join(tmp, "read.xlsx")),
                      "rb") as fh:
                return io.BytesIO(fh.read())

    layout = reading.load_layout(_filing_dir(cin, fy), xlsx)
    buf = None
    if layout is not None:
        try:
            buf = build(L.read_statements(xlsx, layout), L.read_notes(xlsx, layout))
        except Exception:                  # a cached layout that no longer reads:
            current_app.logger.exception("layout read-back failed for %s", xlsx)
    if buf is None:                        # the standard readers' output instead
        buf = build(*by_rules())
    return send_file(
        buf, as_attachment=True, download_name=f"how-we-read-{cin}-{fy}{_file_tag()}.xlsx",
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


# ---- Step 4: review & confirm (the product) ---------------------------
def _load_rows(cin, fy):
    path = os.path.join(_filing_dir(cin, fy), "review.json")
    if not os.path.exists(path):
        return None
    with open(path) as fh:
        return json.load(fh)


def _excluded_lines(cin, fy, mem):
    """Every line the CS marked 'not filed', with the reason they gave — shown
    on the Generate screen so a decision taken in Review (or recorded for a
    workbook error) is read back before sign-off, not silently absent."""
    out = []
    for r in _load_rows(cin, fy) or []:
        rec = mem.exclusion(r["label"], r["section"])
        if not rec:
            continue
        out.append({
            "section": services.section_title(r["section"], current_app.taxonomy),
            "label": r["label"],
            "reason": rec.get("reason") or "—",
            "by": (rec.get("provenance") or {}).get("confirmed_by") or "",
        })
    return out


@bp.route("/review", methods=["GET"])
def review():
    cin, fy = _require_filing()
    if not cin:
        return redirect(url_for("wizard.index"))
    rows = _load_rows(cin, fy)
    if rows is None:
        return redirect(url_for("wizard.process"))
    mem = _memory(cin)
    # overlay confirmed mappings; group by section
    sections = {}
    for r in rows:
        rec = mem.lookup(r["label"], r["section"])
        r["confirmed_element"] = rec["element"] if rec else None
        excluded = mem.exclusion(r["label"], r["section"])
        r["excluded"] = excluded is not None
        r["excluded_reason"] = (excluded or {}).get("reason") or ""
        sections.setdefault(r["section"], []).append(r)
    ordered = sorted(sections.items(),
                     key=lambda kv: services.SECTION_ORDER.get(kv[0], 99))
    titled = [(services.section_title(s, current_app.taxonomy), s, rs) for s, rs in ordered]
    # a note's section says which statement line it breaks down, and when
    # that line has since been confirmed as another element (its parts then
    # differ: Process again)
    breakdowns = {s: dict(rs[0]["note"], lines=len(rs), stale=(
        mem.element_for(rs[0]["note"]["of"], rs[0]["note"]["of_section"])
        or rs[0]["note"]["parent"]) != rs[0]["note"]["parent"])
        for s, rs in ordered if rs[0].get("note")}
    notes_read = {}
    npath = os.path.join(_filing_dir(cin, fy), "review_notes.json")
    if os.path.exists(npath):
        with open(npath) as fh:
            notes_read = json.load(fh) or {}
    n_confirmed = sum(1 for r in rows if r["confirmed_element"])
    n_reused = sum(1 for r in rows if r.get("from_memory"))
    has_api = bool(os.environ.get("ANTHROPIC_API_KEY"))
    from matcher.classify import OFFLINE_MODEL
    # key set but the API failed (no credit, revoked key, network): say so
    ai_down = has_api and sum(1 for r in rows if r.get("model") == OFFLINE_MODEL)
    tieout = None
    tpath = os.path.join(_filing_dir(cin, fy), "tieout.json")
    if os.path.exists(tpath):
        with open(tpath) as fh:
            tieout = json.load(fh)
    xlsx = _financials_path(cin, fy)
    scale_hint = services.detect_scale_hint(xlsx) if xlsx else None
    # what the CS confirmed on /sheets, when anything was actually converted
    applied = [(services.SECTION_TITLE.get(s, s), c["scale"])
               for s, c in sorted((_sheet_config(cin, fy) or {}).items(),
                                  key=lambda kv: services.SECTION_ORDER.get(kv[0], 99))
               if c.get("scale", 1) != 1]
    derived = []
    if xlsx and n_confirmed:
        db = current_app.taxonomy
        with rounding_level(services.filing_rounding_level(mem, fy)):
            filed = services.confirmed_line_values(xlsx, db, mem, _sheet_config(cin, fy))
            derived = services.derive_totals(filed, db, services._required_numeric(
                db, _open_statements(rows)))
        for d in derived:
            d["confirmed"] = mem.derived_confirmed(
                d["element"], services.derived_values_key(d["values"]))
            d["changed"] = not d["confirmed"] and mem.derived_confirmed(d["element"])
    absent = {sec for sec, c in (_sheet_config(cin, fy) or {}).items()
              if c.get("sheet") is None}          # the CS marked "not present"
    asked = _reading_questions(cin, fy)
    return render_template("step4_review.html", step=4, sections=titled, absent=absent,
                           breakdowns=breakdowns, section_titles=services.SECTION_TITLE,
                           notes_untied=notes_read.get("untied") or [],
                           notes_error=notes_read.get("error"),
                           reading_open=len(asked),
                           reading_blocking=sum(1 for q in asked if q["blocking"]),
                           total=len(rows), confirmed=n_confirmed,
                           reused=n_reused, has_api=has_api, ai_down=ai_down,
                           scale_hint=scale_hint, applied_scales=applied,
                           tieout=tieout, derived=derived)


def _open_statements(rows) -> set:
    """Statements with a labelled line carrying a figure that is neither
    confirmed nor marked 'not filed' — their totals aren't derived yet."""
    from validators.util import to_decimal
    return {r["section"] for r in rows
            if r["label"].strip() and not r.get("is_unlabelled")
            and any(to_decimal(v) for v in (r.get("cy_value"), r.get("py_value")))
            and not r.get("confirmed_element") and not r.get("excluded")}


@bp.route("/disclosures", methods=["GET", "POST"])
def disclosures():
    """Everything the filing carries beyond the statements and company
    details: general disclosures, CARO clauses, explanatory note texts,
    shareholders >5%, related parties, products. Built from config + the
    taxonomy, saved to the client's profile (audited)."""
    cin, fy = _require_filing()
    if not cin:
        return redirect(url_for("wizard.index"))
    mem, db = _memory(cin), current_app.taxonomy
    last = _last_year_xml(cin, fy)
    if request.method == "POST":
        errors = services.save_disclosures(mem, request.form, db,
                                           required=services.mca_pending(
                                               _filing_dir(cin, fy)))
        if not errors:
            con = _con()
            _audit(con, cin, fy, "disclosures", source="manual",
                   confirmed_by=_cs())
            con.close()
            return redirect(url_for("wizard.disclosures", saved=1))
        profile = services.load_profile(mem)
        carried = services.last_year_offer(mem, db, last, fy, profile,
                                           documents=_documents(cin, fy),
                                           report_docx=_report_docx(cin, fy))
        page = services.disclosure_page(db, profile, posted=request.form, carried=carried,
                                        required=services.mca_pending(_filing_dir(cin, fy)))
        return render_template("step_disclosures.html", step=4, page=page, errors=errors,
                               carried=carried,
                               carried_groups=_carried_groups("disclosures"))
    xlsx = _financials_path(cin, fy)
    prefill = (services.workbook_prefill(xlsx, _sheet_config(cin, fy), last)
               if xlsx else {})
    profile = services.load_profile(mem)
    carried = services.last_year_offer(mem, db, last, fy, profile,
                                       documents=_documents(cin, fy),
                                       report_docx=_report_docx(cin, fy))
    page = services.disclosure_page(db, profile, prefill=prefill, carried=carried,
                                    required=services.mca_pending(_filing_dir(cin, fy)))
    return render_template("step_disclosures.html", step=4, page=page, carried=carried,
                           carried_groups=_carried_groups("disclosures"),
                           saved=request.args.get("saved"))


@bp.route("/confirm-derived", methods=["POST"])
def confirm_derived():
    """The CS confirms a required total the workbook doesn't print is filed
    as the sum of its confirmed parts (shown on Review). Audited."""
    cin, fy = _require_filing()
    if not cin:
        abort(403)
    element = request.form.get("element", "")
    db, mem, xlsx = current_app.taxonomy, _memory(cin), _financials_path(cin, fy)
    rows = _load_rows(cin, fy) or []
    for r in rows:
        r["confirmed_element"] = mem.element_for(r["label"], r["section"])
        r["excluded"] = mem.is_excluded(r["label"], r["section"])
    with rounding_level(services.filing_rounding_level(mem, fy)):
        filed = services.confirmed_line_values(xlsx, db, mem, _sheet_config(cin, fy))
        found = {d["element"]: d for d in services.derive_totals(
            filed, db, services._required_numeric(db, _open_statements(rows)))}
    if element not in found:
        abort(400, "not a derivable required total")
    mem.confirm_derived(element, confirmed_by=_cs(),
                        values=services.derived_values_key(found[element]["values"]))
    con = _con()
    _audit(con, cin, fy, "confirm_derived", element=element,
           source="manual", confirmed_by=_cs())
    con.close()
    return redirect(url_for("wizard.review") + "#derived")


@bp.route("/notes", methods=["GET"])
def notes():
    """Read-only view of the note schedules captured from the Note BS / Note PL
    sheets — what the generator will emit, with each class's member mapping."""
    cin, fy = _require_filing()
    if not cin:
        return redirect(url_for("wizard.index"))
    xlsx = _financials_path(cin, fy)
    if not xlsx:
        return redirect(url_for("wizard.upload"))
    sections = services.note_schedule_summary(xlsx, current_app.taxonomy,
                                              _sheet_config(cin, fy), _memory(cin))
    return render_template("step_notes.html", step=4, sections=sections)


@bp.route("/search", methods=["GET"])
def search():
    """Constrained element search for a row whose proposal is wrong. Returns a
    small results partial; the CS picks one and the existing confirm path
    (re-validated against the DB) records it."""
    cin, fy = _require_filing()
    if not cin:
        abort(403)
    q = request.args.get("q", "")
    rid = request.args.get("rid", "")            # "st-<section>-<n>"
    section = rid.split("-")[1] if rid.startswith("st-") else None
    label = request.args.get("label", "")
    side = next((r.get("side") for r in (_load_rows(cin, fy) or [])
                 if r["label"] == label and (not section or r["section"] == section)),
                None)
    results = services.search_elements(current_app.taxonomy, q, limit=8,
                                       section=section, side=side)
    return render_template("partials/search_results.html", results=results,
                           label=label, section=section,
                           rid=request.args.get("rid", ""),
                           confidence=request.args.get("confidence", "amber"))


def _row_for(cin, fy, label, section=None):
    """The one review row a confirm/exclude acts on: (statement, label) —
    the same caption can sit on two statements. Unknown or ambiguous -> 400."""
    rows = [r for r in (_load_rows(cin, fy) or []) if r["label"] == label
            and (not section or r["section"] == section)]
    if len(rows) != 1:
        abort(400, "unknown or ambiguous line — reload Review")
    return rows[0]


def _cs():
    """Who is confirming — the CS named at Start, never the client company."""
    return session.get("cs_name") or "CS (unnamed)"


@bp.route("/confirm", methods=["POST"])
def confirm():
    cin, fy = _require_filing()
    if not cin:
        abort(403)
    label = request.form.get("label", "")
    element = request.form.get("element", "")
    if not element or current_app.taxonomy.element(element) is None:
        abort(400, "element must resolve in the taxonomy")
    row = _row_for(cin, fy, label, request.form.get("section"))
    misfit = services.element_fits_row(current_app.taxonomy, element, row["section"],
                                       row.get("side"))
    if misfit:                                   # 200 so HTMX shows the reason
        return render_template("partials/confirm_badge.html",
                               label=label, element=element, error=misfit)
    mem = _memory(cin)
    combine = request.form.get("combine") == "1"
    others = [r for r in (_load_rows(cin, fy) or [])
              if r["section"] == row["section"] and r["label"] != label
              and mem.element_for(r["label"], r["section"]) == element]
    if others and not combine:                   # ask: add to it, or re-pick
        from decimal import Decimal
        sums = []                                # "A + B = C" per year, as shown
        for key, year in (("cy_value", "This year"), ("py_value", "Last year")):
            # one part per line, in the same order every year: a blank cell
            # shows as 0, or "A = A" reads as if the other line were dropped
            vals = [Decimal(r.get(key) or 0) for r in others + [row]]
            if any(vals):
                sums.append({"year": year, "parts": " + ".join(f"{v:,.0f}" for v in vals),
                             "total": f"{sum(vals):,.0f}",
                             "mixed": any(v > 0 for v in vals) and any(v < 0 for v in vals)})
        return render_template("partials/confirm_badge.html", label=label,
                               element=element, section=row["section"],
                               already=others[0]["label"], sums=sums)
    con = _con()
    services.confirm_mapping(
        mem, label, element,
        confirmed_by=_cs(), source="manual",
        confidence=row.get("confidence"),        # the computed one, never posted
        app_con=con, cin=cin, fy=fy, section=row["section"], combine=combine)
    con.close()
    # HTMX swaps the row's status cell
    return render_template("partials/confirm_badge.html",
                           label=label, element=element)


@bp.route("/exclude", methods=["POST"])
def exclude():
    """The CS's deliberate 'this line is not filed' (a working total, a
    duplicate) — audited, and the only way past the unconfirmed-lines block
    other than confirming the line."""
    cin, fy = _require_filing()
    if not cin:
        abort(403)
    label = request.form.get("label", "")
    row = _row_for(cin, fy, label, request.form.get("section"))
    reason = (request.form.get("reason") or "").strip()[:200]
    who = _cs()
    _memory(cin).exclude(label, confirmed_by=who, reason=reason,
                         section=row["section"])
    con = _con()
    _audit(con, cin, fy, "exclude", label=label, source="manual",
           confirmed_by=who)
    con.close()
    return render_template("partials/confirm_badge.html", label=label,
                           excluded=True, reason=reason)


@bp.route("/confirm-section", methods=["POST"])
def confirm_section():
    cin, fy = _require_filing()
    if not cin:
        abort(403)
    section = request.form.get("section", "")
    mem = _memory(cin)
    # only greens still open: a row the CS already re-picked or marked "Not
    # filed" must not be overwritten with the tool's proposal
    rows = [r for r in _load_rows(cin, fy) or []
            if mem.lookup(r["label"], r["section"]) is None
            and not mem.is_excluded(r["label"], r["section"])]
    con = _con()
    services.bulk_confirm_section(mem, rows, section,
                                  confirmed_by=_cs(),
                                  app_con=con, cin=cin, fy=fy)
    con.close()
    return redirect(url_for("wizard.review"))


# ---- Step 4b: classify multi-axis note schedules ----------------------
@bp.route("/classify", methods=["GET"])
def classify():
    cin, fy = _require_filing()
    if not cin:
        return redirect(url_for("wizard.index"))
    xlsx = _financials_path(cin, fy)
    if not xlsx:
        return redirect(url_for("wizard.upload"))
    notes = services.classify_lines(xlsx, current_app.taxonomy, _memory(cin),
                                    note_lines=_note_lines(cin, fy))
    return render_template("step_classify.html", step=4, notes=notes)


@bp.route("/classify-confirm", methods=["POST"])
def classify_confirm():
    cin, fy = _require_filing()
    if not cin:
        abort(403)
    label = request.form.get("label", "")
    element = request.form.get("element", "")
    # one member per axis, posted as member__<axis qname>
    members = {k[len("member__"):]: v for k, v in request.form.items()
               if k.startswith("member__") and v}
    db = current_app.taxonomy
    if db.element(element) is None or any(
            db.element(m.split(":")[-1]) is None for m in members.values()):
        abort(400, "element/members must resolve in the taxonomy")
    con = _con()
    services.confirm_classification(
        _memory(cin), label, element, members,
        confirmed_by=_cs(), app_con=con, cin=cin, fy=fy)
    con.close()
    return render_template("partials/confirm_badge.html",
                           label=label, element="classified")


# ---- Step 5: validate & generate --------------------------------------
@bp.route("/generate", methods=["GET", "POST"])
def generate():
    cin, fy = _require_filing()
    if not cin:
        return redirect(url_for("wizard.index"))
    if not _financials_path(cin, fy):          # gate: nothing uploaded yet
        return redirect(url_for("wizard.upload"))
    if _sheet_choice_missing(cin, fy):         # gate: sheet step not settled
        return redirect(url_for("wizard.sheets"))
    if request.method == "POST":
        return _run_generate(cin, fy, force=request.args.get("regenerate") == "1")
    return render_template("step5_generate.html", step=5, generated=False)


def _run_generate(cin, fy, force=False):
    """Build, validate and show the filing — the POST /generate body, also
    reached after a decision taken on the Generate screen (/decide)."""
    db = current_app.taxonomy
    adopted = _adoption(cin, fy)
    if adopted and not force:
        # the adopted accepted reference is the filing; a workbook generation
        # would replace it with the less complete generated set. Only an
        # explicit ?regenerate=1 may do that.
        xml_path = os.path.join(_filing_dir(cin, fy), "generated.xml")
        if os.path.exists(xml_path):
            from engine.load import parse_instance
            from validators import validate_all
            with open(xml_path, "rb") as fh:
                raw = fh.read()
            _, contexts, _, facts, _ = parse_instance(xml_path)
            report = validate_all(facts, contexts, db)
            return render_template(
                "step5_generate.html", step=5, generated=True,
                mode="adopted accepted reference",
                report=report, fact_count=len(facts), unmapped=0,
                digest=_sha256(raw), signed=_signed_off(cin, fy),
                coverage=[], decisions=[], absorbed=[], excluded_lines=[],
                adopted_reference=adopted,
                friendly=services.FRIENDLY_ERRORS)
    mem = _memory(cin)
    # Always this year's workbook + the CS's confirmed mappings. An
    # uploaded prior-year instance is NEVER a generation source: re-emitting
    # it would file last year's figures as this year's.
    out = services.generate_from_confirmed(
        _financials_path(cin, fy), fy, cin, mem, db,
        report_docx=_report_docx(cin, fy),
        overrides=_sheet_config(cin, fy),
        last_year_xml=_last_year_xml(cin, fy),
        note_lines=_note_lines(cin, fy),
        reference_xml=_reference_xml(cin, fy))
    # the two readings of the workbook disagree on a figure that is filed:
    # nothing is produced until the CS has seen it (Questions page)
    from validators.model import Severity
    for q in _reading_questions(cin, fy):
        if q["blocking"]:
            out["report"].add("READING_NOT_SEEN", Severity.ERROR,
                              q["question"] + " " + q["filed"])
    mode = "forward from confirmed mappings"
    clean = out["report"].is_clean
    xml_path = os.path.join(_filing_dir(cin, fy), "generated.xml")
    if clean:
        with open(xml_path, "wb") as fh:
            fh.write(out["xml"])
    elif os.path.exists(xml_path):
        os.remove(xml_path)          # fail closed: no stale downloadable XML
    digest = _sha256(out["xml"]) if clean else None
    con = _con()
    _audit(con, cin, fy, "generate", element=mode,
           prompt_hash=digest,        # fingerprint of the XML built
           confirmed_by=_cs())
    appdb.set_filing_status(con, cin, fy, "generated" if clean else "has_errors", _nature())
    con.close()
    return render_template("step5_generate.html", step=5, generated=True,
                           mode=mode, report=out["report"],
                           fact_count=out["fact_count"],
                           unmapped=out.get("unmapped", 0),
                           digest=digest, signed=_signed_off(cin, fy),
                           coverage=out.get("coverage", []),
                           decisions=out.get("decisions", []),
                           absorbed=out.get("absorbed", []),
                           excluded_lines=_excluded_lines(cin, fy, mem),
                           adopted_reference=None,
                           friendly=services.FRIENDLY_ERRORS)


@bp.route("/decide", methods=["POST"])
def decide():
    """A decision offered on the Generate screen, taken in one click and
    regenerated: confirm a required total the workbook doesn't print
    (kind=derived), or file a line mapped to a total as its part and mark
    the 0 duplicate not filed (kind=remap). Every step is the same audited
    confirm / exclude the Review screen performs. The two decisions about
    last year's filing (app/skeleton.py: carry prior-year figures, file
    zeros) record the CS's yes or no for exactly the list shown."""
    cin, fy = _require_filing()
    if not cin:
        abort(403)
    db, mem, xlsx = current_app.taxonomy, _memory(cin), _financials_path(cin, fy)
    kind, who = request.form.get("kind"), _cs()
    con = _con()
    if kind == "derived":
        element = request.form.get("element", "")
        rows = _load_rows(cin, fy) or []
        for r in rows:
            r["confirmed_element"] = mem.element_for(r["label"], r["section"])
            r["excluded"] = mem.is_excluded(r["label"], r["section"])
        with rounding_level(services.filing_rounding_level(mem, fy)):
            filed = services.confirmed_line_values(xlsx, db, mem, _sheet_config(cin, fy))
            found = {d["element"]: d for d in services.derive_totals(
                filed, db, services._required_numeric(db, _open_statements(rows)))}
        if element not in found:
            con.close()
            abort(400, "not a derivable required total")
        mem.confirm_derived(element, confirmed_by=who,
                            values=services.derived_values_key(found[element]["values"]))
        _audit(con, cin, fy, "confirm_derived", element=element,
               source="manual", confirmed_by=who)
    elif kind == "remap":
        label, section = request.form.get("label", ""), request.form.get("section", "")
        element = request.form.get("element", "")
        row = _row_for(cin, fy, label, section)
        if db.element(element) is None or services.element_fits_row(
                db, element, row["section"], row.get("side")):
            con.close()
            abort(400, "element can't carry this line")
        services.confirm_mapping(mem, label, element, confirmed_by=who,
                                 source="manual", app_con=con,
                                 cin=cin, fy=fy, section=row["section"])
        for zero in request.form.getlist("exclude"):
            zrow = _row_for(cin, fy, zero, section)
            mem.exclude(zero, confirmed_by=who, reason="0 duplicate of the part",
                        section=zrow["section"])
            _audit(con, cin, fy, "exclude", label=zero,
                   source="manual", confirmed_by=who)
    elif kind in skeleton.KINDS:
        answer = request.form.get("answer", "")       # an explicit yes or no only
        try:
            services.answer_skeleton(mem, fy, kind, request.form.get("key", ""),
                                     answer, confirmed_by=who,
                                     count=request.form.get("count", type=int))
        except ValueError as exc:
            con.close()
            abort(400, str(exc))
        _audit(con, cin, fy, f"skeleton_{kind}", element=answer,
               prompt_hash=request.form.get("key"),   # the list answered
               source="manual", confirmed_by=who)
    else:
        con.close()
        abort(400, "unknown decision")
    con.close()
    return _run_generate(cin, fy)


def _sha256(data: bytes) -> str:
    import hashlib
    return hashlib.sha256(data).hexdigest()


def _reading_blocks(cin, fy) -> int:
    """Unacknowledged BLOCKING questions about how the workbook was read. The
    layout read can finish after an XML was generated: while one is open,
    that XML is neither signed off nor downloaded (_held_back)."""
    return sum(1 for q in _reading_questions(cin, fy) if q["blocking"])


def _held_back(cin, fy):
    """The redirect to Questions (with the reason) while a blocking reading
    question is open, else None — the shared guard of sign-off, download
    and the final step."""
    if _reading_blocks(cin, fy):
        return redirect(url_for("questions.page", held=1))
    return None


def _signed_off(cin, fy):
    """The named CS sign-off recorded for EXACTLY the XML on disk (a
    regenerated, different file needs a new sign-off), or None. None too
    while a blocking question about the reading is open (_reading_blocks)."""
    d = _filing_dir(cin, fy)
    xml, so = os.path.join(d, "generated.xml"), os.path.join(d, "signoff.json")
    if not (os.path.exists(xml) and os.path.exists(so)):
        return None
    if _reading_blocks(cin, fy):
        return None
    with open(so) as fh:
        rec = json.load(fh)
    with open(xml, "rb") as fh:
        return rec if rec.get("sha256") == _sha256(fh.read()) else None


@bp.route("/signoff", methods=["POST"])
def signoff():
    """Second-pair-of-eyes gate: a named CS attests to the exact XML before
    it can be downloaded or taken to the MCA tool. Audited with its hash."""
    cin, fy = _require_filing()
    if not cin:
        abort(403)
    xml = os.path.join(_filing_dir(cin, fy), "generated.xml")
    if not os.path.exists(xml):
        return redirect(url_for("wizard.generate"))
    held = _held_back(cin, fy)
    if held is not None:
        return held
    reviewer = " ".join((request.form.get("reviewer") or "").split())[:80]
    if len(reviewer) < 3 or request.form.get("attest") != "yes":
        return render_template("step5_generate.html", step=5, generated=False,
                               signoff_error="Enter your name and tick the "
                               "declaration to sign off.", pending_signoff=True)
    with open(xml, "rb") as fh:
        digest = _sha256(fh.read())
    from datetime import datetime, timezone
    rec = {"reviewer": reviewer, "sha256": digest,
           "timestamp": datetime.now(timezone.utc).isoformat()}
    with open(os.path.join(_filing_dir(cin, fy), "signoff.json"), "w") as fh:
        json.dump(rec, fh)
    con = _con()
    _audit(con, cin, fy, "signoff", confirmed_by=reviewer,
           prompt_hash=digest)
    con.close()
    return redirect(url_for("wizard.final"))


@bp.route("/preview")
def preview():
    """Human-readable view of what the filing carries — the confirmed element
    for every statement line, ready to print/save as a PDF (PRD step 5)."""
    cin, fy = _require_filing()
    if not cin:
        return redirect(url_for("wizard.index"))
    rows = _load_rows(cin, fy)
    if rows is None:
        return redirect(url_for("wizard.process"))
    mem = _memory(cin)
    for r in rows:                       # show the confirmed choice, not the proposal
        r["proposed_element"] = (mem.element_for(r["label"], r["section"])
                                 or r.get("proposed_element"))
    html = services.preview_html(rows)
    return Response(html, mimetype="text/html")


@bp.route("/download")
def download():
    cin, fy = _require_filing()
    if not cin:
        return redirect(url_for("wizard.index"))
    path = os.path.join(_filing_dir(cin, fy), "generated.xml")
    if os.path.exists(path) and _held_back(cin, fy) is not None:
        return _held_back(cin, fy)                    # a question came up since
    if not os.path.exists(path) or not _signed_off(cin, fy):
        return redirect(url_for("wizard.generate"))   # clean AND signed off
    return send_file(path, as_attachment=True,
                     download_name=f"{cin}_{fy}{_file_tag()}.xml", mimetype="application/xml")


# ---- Step 6: final gate (MCA V5.1, manual) ----------------------------
@bp.route("/final")
def final():
    cin, fy = _require_filing()
    if not cin:
        return redirect(url_for("wizard.index"))
    if os.path.exists(os.path.join(_filing_dir(cin, fy), "generated.xml")) \
            and _held_back(cin, fy) is not None:
        return _held_back(cin, fy)
    if not _signed_off(cin, fy):
        return redirect(url_for("wizard.generate"))   # gate: generated + signed
    return render_template("step6_final.html", step=6, signoff=_signed_off(cin, fy))
