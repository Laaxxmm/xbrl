"""
Wizard routes — the six-step CS filing flow (PRD 1.4).

State: client/filing/audit in the app DB; confirmed mappings in the per-client
mapping memory; the auto-processed review rows cached as review.json in the
filing folder. Step 4 (review & confirm) is the product surface.

A3: All data operations are scoped to current_user.firm_id when a user is
authenticated; when anonymous (tests / unauthenticated), firm_id is None
and queries pass through without filtering (backwards compatible).
"""

import os
import re
import json
import math
import shutil
from datetime import datetime, timezone

from flask import (Blueprint, current_app, render_template, request, session,
                   redirect, url_for, send_file, abort, Response, flash,
                   jsonify)
from flask_login import current_user, login_required

from app import db as appdb
from app import services
from app import __version__
from app import limiter
from matcher.memory import ClientMemory

bp = Blueprint("wizard", __name__)


# ---- helpers -----------------------------------------------------------
def _firm_id():
    """Return the current user's firm_id, or None if anonymous."""
    if current_user and current_user.is_authenticated:
        return current_user.firm_id
    return None


def _firm_clients_root():
    """Return a firm-scoped CLIENTS_ROOT subdirectory when authenticated."""
    fid = _firm_id()
    base = current_app.config["CLIENTS_ROOT"]
    if fid:
        return os.path.join(base, fid)
    return base


def _con():
    return appdb.connect(current_app.config["APP_DB"])


def _memory(cin):
    return ClientMemory(cin, clients_root=_firm_clients_root(),
                        db=current_app.taxonomy)


def _filing_dir(cin, fy):
    d = os.path.join(_firm_clients_root(), cin, "filings", fy)
    os.makedirs(os.path.join(d, "uploads"), exist_ok=True)
    return d


def _require_filing():
    cin, fy = session.get("cin"), session.get("fy")
    if not cin or not fy:
        return None, None
    return cin, fy


# ---- Input validation helpers (A6) ------------------------------------
CIN_RE = re.compile(r'^[A-Z]{1}[0-9]{5}[A-Z]{2}[0-9]{4}[A-Z]{3}[0-9]{6}$')
FY_RE = re.compile(r'^\d{4}-\d{2}$')
ALLOWED_EXTENSIONS = {"xlsx", "xls", "pdf", "docx", "xml"}
MAX_XLSX_SIZE = 50 * 1024 * 1024   # 50 MB
MAX_XML_SIZE = 64 * 1024 * 1024     # 64 MB
MAX_DOCX_SIZE = 20 * 1024 * 1024     # 20 MB
MAX_PDF_SIZE = 20 * 1024 * 1024      # 20 MB


def validate_cin(cin: str) -> str | None:
    """Return error message if CIN is invalid, else None."""
    if not CIN_RE.match(cin):
        return ("CIN must be exactly 21 characters in the format "
                "LNNNNNLLLNNNNLLLLNNNNNN (e.g. U51909KA2021PTC153732).")
    return None


def validate_fy(fy: str) -> str | None:
    """Return error message if FY is invalid, else None.
    Accepts Indian FY format like 2024-25 (where suffix = start+1)."""
    if not FY_RE.match(fy):
        return "Financial year must be in the format YYYY-NN (e.g. 2024-25)."
    parts = fy.split("-")
    start_year = int(parts[0])
    suffix = int(parts[1])
    if suffix != (start_year % 100) + 1:
        return ("Invalid financial year: the suffix must be the last two "
                "digits of the next calendar year (e.g. 2024-25).")
    return None


def _allowed_file(filename: str) -> bool:
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXTENSIONS


def _sanitize_filename(filename: str) -> str:
    """Sanitize an uploaded filename to prevent path traversal.
    Strips directory components, replaces unsafe chars, and ensures
    only the original extension remains."""
    # Take only the basename (no directory path)
    name = os.path.basename(filename)
    # Split extension
    if "." in name:
        base, ext = name.rsplit(".", 1)
    else:
        base, ext = name, ""
    # Remove any non-alphanumeric, non-dash, non-underscore, non-dot chars
    base = re.sub(r'[^A-Za-z0-9_\-. ]', '_', base)
    # Collapse multiple underscores/dots
    base = re.sub(r'_+', '_', base)
    base = base.strip('_. ')
    if not base:
        base = 'upload'
    if ext:
        return f"{base}.{ext.lower()}"
    return base


def _validate_upload_file(field_name: str) -> str | None:
    """Validate an uploaded file. Returns error message or None."""
    f = request.files.get(field_name)
    if f is None or not f.filename:
        return None  # optional field not provided
    if not _allowed_file(f.filename):
        return f"{field_name}: Only .xlsx, .xls, .pdf, .docx, .xml files are allowed."
    ext = f.filename.rsplit(".", 1)[1].lower()
    size_limits = {"xlsx": MAX_XLSX_SIZE, "xls": MAX_XLSX_SIZE,
                   "xml": MAX_XML_SIZE, "docx": MAX_DOCX_SIZE, "pdf": MAX_PDF_SIZE}
    max_size = size_limits.get(ext, MAX_XML_SIZE)
    # Flask enforces MAX_CONTENT_LENGTH globally; check per-type for tighter limits
    f.seek(0, 2)
    size = f.tell()
    f.seek(0)
    if size > max_size:
        return (f"{field_name}: File too large for {ext} "
                f"(max {max_size // (1024*1024)} MB).")
    return None


# ---- Step 1: start -----------------------------------------------------
@bp.route("/", methods=["GET"])
@login_required
def index():
    return render_template("step1_start.html", step=1)


@bp.route("/start", methods=["POST"])
@login_required
def start():
    cin = (request.form.get("cin") or "").strip().upper()
    name = (request.form.get("name") or "").strip()
    fy = (request.form.get("fy") or "").strip()
    taxonomy = request.form.get("taxonomy", "C&I")
    errors = []
    cin_err = validate_cin(cin)
    if cin_err:
        errors.append(cin_err)
    if not name:
        errors.append("Company name is required.")
    fy_err = validate_fy(fy)
    if fy_err:
        errors.append(fy_err)
    if errors:
        return render_template("step1_start.html", step=1, errors=errors,
                               form=request.form)
    fid = _firm_id()
    con = _con()
    appdb.upsert_client(con, cin, name, taxonomy, firm_id=fid)
    appdb.start_filing(con, cin, fy, firm_id=fid)
    con.close()
    session.update(cin=cin, fy=fy, name=name)
    return redirect(url_for("wizard.upload"))


# ---- Step 2: upload ----------------------------------------------------
@bp.route("/template")
@login_required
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
@login_required
def upload():
    cin, fy = _require_filing()
    if not cin:
        return redirect(url_for("wizard.index"))
    if _check_filed(cin, fy):
        abort(403, "Filing is archived and cannot be modified")
    if request.method == "POST":
        # A6: validate file types before saving
        for field in ("financials", "directors_report", "auditors_report",
                      "last_year_xml"):
            err = _validate_upload_file(field)
            if err:
                return render_template("step2_upload.html", step=2,
                                       errors=[err])
        fdir = _filing_dir(cin, fy)
        # F4: backup review.json if a new financials file is being uploaded
        new_financials = request.files.get("financials")
        if new_financials and new_financials.filename:
            review_path = os.path.join(fdir, "review.json")
            bak_path = os.path.join(fdir, "review.json.bak")
            if os.path.exists(review_path):
                shutil.copy2(review_path, bak_path)
        updir = os.path.join(fdir, "uploads")
        saved = {}
        for field in ("financials", "directors_report", "auditors_report",
                      "last_year_xml"):
            f = request.files.get(field)
            if f and f.filename:
                safe_name = _sanitize_filename(f.filename)
                path = os.path.join(updir, f"{field}_{safe_name}")
                f.save(path)
                saved[field] = path
        if "financials" not in saved and not _financials_path(cin, fy):
            return render_template("step2_upload.html", step=2,
                                   errors=["Audited financials (Excel) are required."])
        # F4: set status back to 'started' so process can re-run
        con = _con()
        appdb.set_filing_status(con, cin, fy, "started", firm_id=_firm_id())
        con.close()
        return redirect(url_for("wizard.extract_preview"))
    return render_template("step2_upload.html", step=2)


def _financials_path(cin, fy):
    updir = os.path.join(_filing_dir(cin, fy), "uploads")
    for f in sorted(os.listdir(updir)) if os.path.isdir(updir) else []:
        if f.startswith("financials_") and f.lower().endswith((".xlsx", ".xls")):
            return os.path.join(updir, f)
    return None


def _last_year_xml(cin, fy):
    updir = os.path.join(_filing_dir(cin, fy), "uploads")
    for f in sorted(os.listdir(updir)) if os.path.isdir(updir) else []:
        if f.startswith("last_year_xml_") and f.lower().endswith(".xml"):
            return os.path.join(updir, f)
    return None


def _report_docx(cin, fy):
    """Map report source -> uploaded .docx path (directors/auditor reports)."""
    updir = os.path.join(_filing_dir(cin, fy), "uploads")
    out = {}
    for f in sorted(os.listdir(updir)) if os.path.isdir(updir) else []:
        for src in ("directors_report", "auditors_report"):
            if f.startswith(src + "_") and f.lower().endswith(".docx"):
                out[src] = os.path.join(updir, f)
    return out


# ---- Step 3: extraction preview (B7) -----------------------------------
@bp.route("/extract-preview", methods=["GET", "POST"])
@login_required
def extract_preview():
    cin, fy = _require_filing()
    if not cin:
        return redirect(url_for("wizard.index"))
    xlsx = _financials_path(cin, fy)
    if not xlsx:
        return redirect(url_for("wizard.upload"))
    if request.method == "POST":
        # save CS value overrides to JSON alongside the xlsx
        overrides = {}
        for key, val in request.form.items():
            if key.startswith("ov_"):
                overrides[key[3:]] = val
        override_path = xlsx + ".overrides.json"
        if overrides:
            with open(override_path, "w", encoding="utf-8") as fh:
                json.dump(overrides, fh)
        elif os.path.exists(override_path):
            os.remove(override_path)
        return redirect(url_for("wizard.process"))
    report = services.extract_for_preview(xlsx)
    rows = services.apply_overrides(report["report_rows"], report["overrides"])
    # build sheet->section map from sections_found (section_code -> sheet_name)
    sections_found = report["sections_found"]
    sheet_to_section = {sname: scode for scode, sname in sections_found.items()}
    # group report_rows by section code
    by_section = {}
    for r in rows:
        scode = sheet_to_section.get(r["sheet"], "OTHER")
        by_section.setdefault(scode, []).append(r)
    ordered = sorted(by_section.items(),
                     key=lambda kv: services.SECTION_ORDER.get(kv[0], 99))
    titled = [(services.SECTION_TITLE.get(s, s), s, rs) for s, rs in ordered]
    attention_count = sum(1 for r in rows
                          if r["confidence_level"] in ("amber", "red"))
    sheets_count = len(report.get("sheets_analysed", []))
    return render_template("step3b_extract_preview.html", step=3,
                           sections=titled, total_items=len(rows),
                           sheets_count=sheets_count,
                           attention_count=attention_count,
                           scale_hint=report.get("scale_hint"))


# ---- Step 3b: extraction fix (B7 HTMX) --------------------------------
@bp.route("/extract-fix", methods=["POST"])
@login_required
def extract_fix():
    """HTMX endpoint: accept a corrected value for a specific line item (B7).
    Stores it in the overrides JSON so the process step applies it."""
    cin, fy = _require_filing()
    if not cin:
        abort(403)
    xlsx = _financials_path(cin, fy)
    if not xlsx:
        abort(400, "no financials uploaded")
    key = request.form.get("key", "")
    val = request.form.get("value", "")
    if not key:
        abort(400, "key is required")
    # Load existing overrides
    override_path = xlsx + ".overrides.json"
    overrides = {}
    if os.path.exists(override_path):
        with open(override_path, encoding="utf-8") as fh:
            overrides = json.load(fh)
    overrides[key] = val
    with open(override_path, "w", encoding="utf-8") as fh:
        json.dump(overrides, fh)
    # Return updated cell content for HTMX swap
    return val if val else "—"


# ---- Step 4: auto-process ---------------------------------------------
@bp.route("/process", methods=["GET", "POST"])
@limiter.limit("5/minute")
@login_required
def process():
    cin, fy = _require_filing()
    if not cin:
        return redirect(url_for("wizard.index"))
    xlsx = _financials_path(cin, fy)
    if request.method == "POST":
        if not xlsx:
            return redirect(url_for("wizard.upload"))
        # F4: reprocess=1 forces re-extraction even if review.json exists
        review_path = os.path.join(_filing_dir(cin, fy), "review.json")
        if not request.args.get("reprocess") and os.path.exists(review_path):
            # existing review.json: resume at step 4
            return redirect(url_for("wizard.review"))
        # B7: load overrides saved during extract preview
        override_path = xlsx + ".overrides.json"
        corrections = {}
        if os.path.exists(override_path):
            with open(override_path, encoding="utf-8") as fh:
                corrections = json.load(fh)
        rows = services.process_filing(xlsx, current_app.taxonomy, _memory(cin),
                                       corrections=corrections)
        services.save_review_state(_filing_dir(cin, fy),
                                    services.rows_to_dicts(rows))
        con = _con()
        appdb.set_filing_status(con, cin, fy, "processed", firm_id=_firm_id())
        con.close()
        return redirect(url_for("wizard.review"))
    return render_template("step3_process.html", step=4, has_file=bool(xlsx))


# ---- Step 5: review & confirm (the product) ---------------------------
def _load_rows(cin, fy):
    path = os.path.join(_filing_dir(cin, fy), "review.json")
    if not os.path.exists(path):
        return None
    with open(path) as fh:
        return json.load(fh)


@bp.route("/review", methods=["GET"])
@login_required
def review():
    cin, fy = _require_filing()
    if not cin:
        return redirect(url_for("wizard.index"))
    # F1: load rows and update with any new memory replays
    rows = _load_and_update_rows(cin, fy)
    if rows is None:
        return redirect(url_for("wizard.process"))
    # C3: run sanity checks
    rows = services.sanity_checks(rows)
    # C3: also compute the new value_sanity_checks
    sanity_check_results = services.value_sanity_checks(rows)
    sanity_by_label = {}
    for sc in sanity_check_results:
        sanity_by_label.setdefault(sc["label"], []).append(sc)
    # C1: risk-prioritized ordering (cross-section)
    rows = services.sort_review_rows(rows)
    # Group by section for display, preserving the risk-priority order
    sections = {}
    for r in rows:
        sections.setdefault(r["section"], []).append(r)
    ordered = sorted(sections.items(),
                     key=lambda kv: services.SECTION_ORDER.get(kv[0], 99))
    titled = [(services.SECTION_TITLE.get(s, s), s, rs) for s, rs in ordered]
    n_confirmed = sum(1 for r in rows if r["confirmed_element"])
    n_reused = sum(1 for r in rows if r.get("from_memory"))
    n_green = sum(1 for r in rows if r["confidence"] == "green")
    n_attention = sum(1 for r in rows if r["confidence"] in ("red", "amber"))
    has_api = bool(os.environ.get("ANTHROPIC_API_KEY"))
    xlsx = _financials_path(cin, fy)
    scale_hint = services.detect_scale_hint(xlsx) if xlsx else None
    # C8: pre-generation summary counts
    xlsx_name = os.path.basename(xlsx) if xlsx else ""
    # Count mandatory elements covered by confirmed mappings
    rules_path = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "data", "validator_rules.json")
    _mandatory_set = set()
    if os.path.exists(rules_path):
        with open(rules_path, encoding="utf-8") as rf:
            _rules = json.load(rf)
        _mandatory_set = {e.lower() for e in _rules.get("mandatory_always", [])}
    confirmed_elements = {r["confirmed_element"] for r in rows
                          if r["confirmed_element"]}
    mandatory_covered = sum(1 for e in confirmed_elements
                            if e.lower() in _mandatory_set)
    return render_template(
        "step4_review.html", step=5, sections=titled,
        total=len(rows), confirmed=n_confirmed, reused=n_reused,
        n_green=n_green, n_attention=n_attention,
        has_api=has_api, scale_hint=scale_hint,
        xlsx_name=xlsx_name,
        # C3: sanity check results by label
        sanity_by_label=sanity_by_label,
        # C8 summary
        facts_estimated=n_confirmed * 2,  # CY + PY per confirmed
        mandatory_covered=mandatory_covered,
        attention_remaining=sum(1 for r in rows
                               if not r["confirmed_element"]
                               and r["confidence"] != "green"))


@bp.route("/notes", methods=["GET"])
@login_required
def notes():
    """Read-only view of the note schedules captured from the Note BS / Note PL
    sheets — what the generator will emit, with each class's member mapping."""
    cin, fy = _require_filing()
    if not cin:
        return redirect(url_for("wizard.index"))
    xlsx = _financials_path(cin, fy)
    if not xlsx:
        return redirect(url_for("wizard.upload"))
    sections = services.note_schedule_summary(xlsx, current_app.taxonomy)
    return render_template("step_notes.html", step=5, sections=sections)


@bp.route("/search", methods=["GET"])
@limiter.limit("30/minute")
@login_required
def search():
    """Constrained element search for a row whose proposal is wrong. Returns a
    small results partial; the CS picks one and the existing confirm path
    (re-validated against the DB) records it."""
    cin, fy = _require_filing()
    if not cin:
        abort(403)
    q = request.args.get("q", "")
    results = services.search_elements(current_app.taxonomy, q, limit=8)
    return render_template("partials/search_results.html", results=results,
                           label=request.args.get("label", ""),
                           rid=request.args.get("rid", ""),
                           confidence=request.args.get("confidence", "amber"))


def _check_filed(cin, fy):
    """Return True if the filing is archived/filed (F5)."""
    con = _con()
    row = con.execute(
        "SELECT status FROM filings WHERE cin=? AND fy=?",
        (cin, fy)).fetchone()
    con.close()
    return row is not None and row["status"] == "filed"


def _save_review_state(cin, fy, rows):
    """F1: auto-save review.json after confirm/unconfirm (F1)."""
    fdir = _filing_dir(cin, fy)
    services.save_review_state(fdir, rows)


def _load_and_update_rows(cin, fy):
    """F1: Load review.json and overlay any new memory replays, then save back."""
    rows = _load_rows(cin, fy)
    if rows is None:
        return rows
    mem = _memory(cin)
    changed = False
    for r in rows:
        rec = mem.lookup(r["label"])
        prev = r.get("confirmed_element")
        r["confirmed_element"] = rec["element"] if rec else None
        if prev != r["confirmed_element"]:
            changed = True
        # C7: show when confirmed element differs from proposed
        if r["confirmed_element"] and r.get("proposed_element") \
                and r["confirmed_element"] != r["proposed_element"]:
            r["mapping_changed"] = {
                "old": r["proposed_element"],
                "new": r["confirmed_element"]}
        # C7: show last year's element for from_memory rows
        if r.get("from_memory") and r.get("confirmed_element"):
            r["last_year_element"] = r["confirmed_element"]
    if changed:
        _save_review_state(cin, fy, rows)
    return rows


@bp.route("/confirm", methods=["POST"])
@login_required
def confirm():
    cin, fy = _require_filing()
    if not cin:
        abort(403)
    if _check_filed(cin, fy):
        abort(403, "Filing is archived and cannot be modified")
    label = request.form.get("label", "")
    element = request.form.get("element", "")
    if not element or current_app.taxonomy.element(element) is None:
        abort(400, "element must resolve in the taxonomy")
    confidence = request.form.get("confidence")
    con = _con()
    services.confirm_mapping(
        _memory(cin), label, element,
        confirmed_by=session.get("name", "CS"), source="manual",
        confidence=confidence, app_con=con, cin=cin, fy=fy)
    con.close()
    # F1: auto-save review.json with the new confirmation
    rows = _load_rows(cin, fy)
    if rows is not None:
        for r in rows:
            if r["label"] == label:
                r["confirmed_element"] = element
                break
        _save_review_state(cin, fy, rows)
    # HTMX swaps the row's status cell
    return render_template("partials/confirm_badge.html",
                           label=label, element=element)


@bp.route("/confirm-section", methods=["POST"])
@login_required
def confirm_section():
    cin, fy = _require_filing()
    if not cin:
        abort(403)
    section = request.form.get("section", "")
    rows = _load_rows(cin, fy) or []
    con = _con()
    services.bulk_confirm_section(_memory(cin), rows, section,
                                  confirmed_by=session.get("name", "CS"),
                                  app_con=con, cin=cin, fy=fy)
    con.close()
    return redirect(url_for("wizard.review"))


# ---- Step 4b: classify multi-axis note schedules ----------------------
@bp.route("/classify", methods=["GET"])
@login_required
def classify():
    cin, fy = _require_filing()
    if not cin:
        return redirect(url_for("wizard.index"))
    xlsx = _financials_path(cin, fy)
    if not xlsx:
        return redirect(url_for("wizard.upload"))
    notes = services.classify_lines(xlsx, current_app.taxonomy, _memory(cin))
    return render_template("step_classify.html", step=5, notes=notes)


@bp.route("/classify-confirm", methods=["POST"])
@login_required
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
        confirmed_by=session.get("name", "CS"), app_con=con, cin=cin, fy=fy)
    con.close()
    return render_template("partials/confirm_badge.html",
                           label=label, element="classified")


# ---- Step 6: validate & generate --------------------------------------
@bp.route("/generate", methods=["GET", "POST"])
@limiter.limit("3/minute")
@login_required
def generate():
    cin, fy = _require_filing()
    if not cin:
        return redirect(url_for("wizard.index"))
    if _check_filed(cin, fy):
        abort(403, "Filing is archived and cannot be modified")
    if request.method == "POST":
        db = current_app.taxonomy
        last_xml = _last_year_xml(cin, fy)
        if last_xml:
            out = services.generate_from_instance(last_xml, db)
            mode = "round-trip from uploaded instance"
        else:
            out = services.generate_from_confirmed(
                _financials_path(cin, fy), fy, cin, _memory(cin), db,
                report_docx=_report_docx(cin, fy))
            mode = "forward from confirmed mappings"
        fdir = _filing_dir(cin, fy)
        gen_path = os.path.join(fdir, "generated.xml")
        # F2: version the previous generated.xml if it exists
        if os.path.exists(gen_path):
            versions_path = os.path.join(fdir, "versions.json")
            versions = []
            if os.path.exists(versions_path):
                with open(versions_path, encoding="utf-8") as vf:
                    versions = json.load(vf)
            next_ver = max((v["version"] for v in versions), default=0) + 1
            ver_path = os.path.join(fdir, f"generated_v{next_ver}.xml")
            shutil.move(gen_path, ver_path)
            # count facts in the old file
            try:
                with open(ver_path, "rb") as old:
                    old_xml = old.read()
                fact_count = old_xml.count(b"<")  # approximate; use 0 if parsing fails
                versions.append({
                    "version": next_ver,
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "fact_count": fact_count,
                    "status": "archived"
                })
            except Exception:
                versions.append({
                    "version": next_ver,
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "fact_count": 0,
                    "status": "archived"
                })
            with open(versions_path, "w", encoding="utf-8") as vf:
                json.dump(versions, vf, indent=2)
        with open(gen_path, "wb") as fh:
            fh.write(out["xml"])
        con = _con()
        appdb.log_audit(con, cin, fy, "generate", element=mode)
        appdb.set_filing_status(con, cin, fy,
                                "generated" if out["report"].is_clean else "has_errors",
                                firm_id=_firm_id())
        con.close()
        return render_template("step5_generate.html", step=6, generated=True,
                               mode=mode, report=out["report"],
                               fact_count=out["fact_count"])
    return render_template("step5_generate.html", step=6, generated=False)


@bp.route("/download")
@login_required
def download():
    cin, fy = _require_filing()
    if not cin:
        return redirect(url_for("wizard.index"))
    path = os.path.join(_filing_dir(cin, fy), "generated.xml")
    if not os.path.exists(path):
        return redirect(url_for("wizard.generate"))
    return send_file(path, as_attachment=True,
                     download_name=f"{cin}_{fy}.xml", mimetype="application/xml")


# ---- Step 7: final gate (MCA V5.1, manual) ----------------------------
@bp.route("/final")
@login_required
def final():
    cin, fy = _require_filing()
    if not cin:
        return redirect(url_for("wizard.index"))
    return render_template("step6_final.html", step=7)


# ---- C5: undo confirmed mapping (redirect version) --------------------
@bp.route("/unconfirm", methods=["POST"])
@login_required
def unconfirm():
    cin, fy = _require_filing()
    if not cin:
        abort(403)
    if _check_filed(cin, fy):
        abort(403, "Filing is archived and cannot be modified")
    label = request.form.get("label", "")
    if not label:
        abort(400, "label is required")
    mem = _memory(cin)
    mem.remove(label, confirmed_by=session.get("name", "CS"))
    con = _con()
    appdb.log_audit(con, cin, fy, "remove", label=label)
    con.close()
    # F1: auto-save review.json with the un-confirmation
    rows = _load_rows(cin, fy)
    if rows is not None:
        for r in rows:
            if r["label"] == label:
                r["confirmed_element"] = None
                break
        _save_review_state(cin, fy, rows)
    flash(f"Removed confirmation for '{label}'")
    return redirect(url_for("wizard.review"))


# ---- C5 (HTMX): undo confirmed mapping inline --------------------------
@bp.route("/remove-confirmation", methods=["POST"])
@login_required
def remove_confirmation():
    cin, fy = _require_filing()
    if not cin:
        abort(403)
    if _check_filed(cin, fy):
        abort(403, "Filing is archived and cannot be modified")
    label = request.form.get("label", "")
    if not label:
        abort(400, "label is required")
    mem = _memory(cin)
    mem.remove(label, confirmed_by=session.get("name", "CS"))
    con = _con()
    appdb.log_audit(con, cin, fy, "remove", label=label)
    con.close()
    # F1: auto-save review.json with the un-confirmation
    rows = _load_rows(cin, fy)
    if rows is not None:
        for r in rows:
            if r["label"] == label:
                r["confirmed_element"] = None
                break
        _save_review_state(cin, fy, rows)
    # return empty so HTMX clears the badge
    return ""


# ---- C6: bulk-confirm all greens -------------------------------------
@bp.route("/confirm-greens", methods=["POST"])
@login_required
def confirm_greens():
    cin, fy = _require_filing()
    if not cin:
        abort(403)
    rows = _load_rows(cin, fy) or []
    mem = _memory(cin)
    con = _con()
    n = 0
    for r in rows:
        if r.get("confidence") != "green":
            continue
        element = r.get("proposed_element")
        if not element or mem.db.element(element) is None:
            continue
        if r.get("confirmed_element"):
            continue  # already confirmed
        services.confirm_mapping(
            mem, r["label"], element,
            confirmed_by=session.get("name", "CS"), source="matcher",
            confidence=r.get("confidence"),
            app_con=con, cin=cin, fy=fy)
        n += 1
    con.close()
    if n:
        flash(f"{n} items auto-confirmed")
    return redirect(url_for("wizard.review"))


# ---- C8: pre-generation validation check --------------------------------
@bp.route("/pre-gen-check", methods=["GET"])
@login_required
def pre_gen_check():
    """Return a JSON readiness checklist before generation."""
    cin, fy = _require_filing()
    if not cin:
        abort(403)
    rows = _load_rows(cin, fy) or []
    mem = _memory(cin)
    db = current_app.taxonomy

    # counts
    total = len(rows)
    confirmed = sum(1 for r in rows if r.get("confirmed_element"))
    unconfirmed = total - confirmed
    red_unconfirmed = sum(1 for r in rows
                          if r.get("confidence") == "red"
                          and not r.get("confirmed_element"))

    # mandatory elements from validator_rules.json
    rules_path = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "data", "validator_rules.json")
    mandatory_missing = []
    mandatory_names = set()
    if os.path.exists(rules_path):
        with open(rules_path, encoding="utf-8") as rf:
            rules = json.load(rf)
        mandatory_names = {e.lower() for e in rules.get("mandatory_always", [])}
    confirmed_set = {r["confirmed_element"] for r in rows
                     if r["confirmed_element"]}
    # mandatory elements not covered by any confirmed primary mapping
    for m in mandatory_names:
        # check if any confirmed element matches (case-insensitive)
        found = any(c.lower() == m for c in confirmed_set)
        if not found:
            mandatory_missing.append(m)

    # calc rollup checks using confirmed CY values
    calc_issues = []
    for r in rows:
        element = r.get("confirmed_element") or r.get("proposed_element")
        if not element:
            continue
        children = db.calc_children(element)
        if not children:
            continue
        # sum up children's confirmed CY values
        child_sum = 0
        child_count = 0
        for ch in children:
            child_el = ch["child"]
            # find the row with this confirmed element
            for r2 in rows:
                if r2.get("confirmed_element") == child_el \
                        or r2.get("proposed_element") == child_el:
                    cy = r2.get("cy_value")
                    if cy:
                        try:
                            child_sum += float(cy) * int(ch["weight"])
                            child_count += 1
                        except (ValueError, TypeError):
                            pass
        if child_count > 0:
            parent_cy = None
            for r2 in rows:
                if r2.get("confirmed_element") == element \
                        or r2.get("proposed_element") == element:
                    cy = r2.get("cy_value")
                    if cy:
                        try:
                            parent_cy = float(cy)
                        except (ValueError, TypeError):
                            pass
            if parent_cy is not None and abs(parent_cy - child_sum) > 1000:
                calc_issues.append(
                    f"{element}: parent={parent_cy:,.0f}, sum of children={child_sum:,.0f}")

    ready = red_unconfirmed == 0 and len(mandatory_missing) == 0
    return {"ready": ready, "total": total, "confirmed": confirmed,
            "unconfirmed": unconfirmed, "red_unconfirmed": red_unconfirmed,
            "mandatory_missing": mandatory_missing,
            "calc_issues": calc_issues}


# ---- F2: version history ----------------------------------------------
@bp.route("/versions", methods=["GET"])
@login_required
def versions():
    """List all versions of the generated XML for the current filing."""
    cin, fy = _require_filing()
    if not cin:
        return redirect(url_for("wizard.index"))
    fdir = _filing_dir(cin, fy)
    versions_path = os.path.join(fdir, "versions.json")
    versions = []
    if os.path.exists(versions_path):
        with open(versions_path, encoding="utf-8") as vf:
            versions = json.load(vf)
    # Reverse so newest is first
    versions = list(reversed(versions))
    # Check if current generated.xml exists
    current_exists = os.path.exists(os.path.join(fdir, "generated.xml"))
    return render_template("versions.html", versions=versions,
                           current_exists=current_exists, cin=cin, fy=fy)


@bp.route("/download-version", methods=["GET"])
@login_required
def download_version():
    """Download a specific version of the generated XML."""
    cin, fy = _require_filing()
    if not cin:
        abort(403)
    ver = request.args.get("version", "")
    if not ver:
        abort(400, "version parameter is required")
    if ver == "current":
        path = os.path.join(_filing_dir(cin, fy), "generated.xml")
    else:
        path = os.path.join(_filing_dir(cin, fy), f"generated_v{ver}.xml")
    if not os.path.exists(path):
        abort(404, "Version not found")
    return send_file(path, as_attachment=True,
                     download_name=f"{cin}_{fy}_v{ver}.xml",
                     mimetype="application/xml")


# ---- F3: filing status dashboard --------------------------------------
@bp.route("/dashboard", methods=["GET"])
@login_required
def dashboard():
    """Landing page after login: list all filings for the user's firm."""
    fid = _firm_id()
    con = _con()
    if fid:
        filings = con.execute(
            "SELECT f.*, c.name as company_name "
            "FROM filings f LEFT JOIN clients c ON f.cin = c.cin "
            "WHERE f.firm_id=? ORDER BY f.created DESC", (fid,)
        ).fetchall()
    else:
        filings = con.execute(
            "SELECT f.*, c.name as company_name "
            "FROM filings f LEFT JOIN clients c ON f.cin = c.cin "
            "ORDER BY f.created DESC"
        ).fetchall()
    con.close()
    rows = [dict(r) for r in filings]
    # Map status to step and display label
    STATUS_MAP = {
        "started": ("Step 2", "Started"),
        "processed": ("Step 4", "Processed"),
        "reviewing": ("Step 4", "Reviewing"),
        "generated": ("Step 5", "Generated"),
        "has_errors": ("Step 5", "Has Errors"),
        "filed": ("Filed", "Filed"),
    }
    for r in rows:
        step, label = STATUS_MAP.get(r["status"], ("?", r["status"]))
        r["step_label"] = step
        r["status_label"] = label
        r["is_filed"] = r["status"] == "filed"
    return render_template("dashboard.html", filings=rows)


# ---- F5: archive / lock filing -----------------------------------------
@bp.route("/archive", methods=["POST"])
@login_required
def archive():
    """Archive a filing: set status to 'filed' and record filing_date."""
    cin, fy = _require_filing()
    if not cin:
        abort(403)
    if _check_filed(cin, fy):
        abort(403, "Filing is already archived")
    con = _con()
    ts = datetime.now(timezone.utc).isoformat()
    fid = _firm_id()
    if fid:
        con.execute(
            "UPDATE filings SET status='filed', filing_date=? "
            "WHERE cin=? AND fy=? AND firm_id=?",
            (ts, cin, fy, fid))
    else:
        con.execute(
            "UPDATE filings SET status='filed', filing_date=? "
            "WHERE cin=? AND fy=?",
            (ts, cin, fy))
    con.commit()
    con.close()
    flash("Filing archived successfully.", "success")
    return redirect(url_for("wizard.dashboard"))


# ---- G4: health check (no auth required) -------------------------------
@bp.route("/health", methods=["GET"])
def health():
    """Production health check — verifies key resources."""
    checks = {}
    all_ok = True

    # Check taxonomy.db is accessible
    try:
        tax_db = current_app.config["TAXONOMY_DB"]
        checks["taxonomy_db"] = os.path.isfile(tax_db) and os.access(tax_db, os.R_OK)
    except Exception:
        checks["taxonomy_db"] = False

    # Check app.db is writable
    try:
        app_db = current_app.config["APP_DB"]
        db_dir = os.path.dirname(app_db)
        checks["app_db"] = (
            os.path.isdir(db_dir) and os.access(db_dir, os.W_OK)
        )
    except Exception:
        checks["app_db"] = False

    # Check disk space > 1 GB free
    try:
        repo_root = current_app.config.get("CLIENTS_ROOT", "/home/z/my-project/xbrl/data")
        # Walk up to data dir's parent if needed
        check_dir = os.path.dirname(repo_root)  # data/
        if not os.path.isdir(check_dir):
            check_dir = repo_root
        stat = os.statvfs(check_dir)
        free_bytes = stat.f_bavail * stat.f_frsize
        checks["disk_space"] = free_bytes > 1 * 1024 * 1024 * 1024
    except Exception:
        checks["disk_space"] = False

    # Check data/ directory is writable
    try:
        data_dir = os.path.dirname(current_app.config["APP_DB"])
        test_file = os.path.join(data_dir, ".health_write_test")
        with open(test_file, "w") as f:
            f.write("ok")
        os.remove(test_file)
        checks["data_dir"] = True
    except Exception:
        checks["data_dir"] = False

    all_ok = all(checks.values())
    status = "ok" if all_ok else "degraded"

    return jsonify({
        "status": status,
        "checks": checks,
        "version": __version__,
    })
