"""
Compare with a filed XML — the screen that answers "is our XML as accurate as
the one a filing vendor produced?". The CS uploads the reference instance for
the same company and year; we compare it fact by fact with this filing's
generated.xml (app/compare.py) and show what agrees, differs and is missing.

The reference is only ever READ for comparison: it is never a source for
generation, and nothing from it is copied into our filing.
"""

import json
import os

from flask import (Blueprint, Response, current_app, redirect, render_template,
                   request, url_for)
from werkzeug.utils import secure_filename

from app.compare import BUCKETS, FILTERS, compare_instances, view_sections
from app.routes import _file_tag, _filing_dir, _nature, _require_filing

bp = Blueprint("compare", __name__)

FIELD = "reference_xml"                    # form field and uploads/ slot prefix
# The largest accepted filing on record is under 1 MB; an instance XML far
# beyond this is not one (the app-wide request cap is 64 MB).
MAX_REFERENCE_BYTES = 20 * 1024 * 1024


def _generated(cin, fy):
    path = os.path.join(_filing_dir(cin, fy), "generated.xml")
    return path if os.path.exists(path) else None


def _reference(cin, fy):
    """The reference XML on file for this filing (one per filing), if any."""
    updir = os.path.join(_filing_dir(cin, fy), "uploads")
    for f in sorted(os.listdir(updir)):
        if f.startswith(FIELD + "_") and f.lower().endswith(".xml"):
            return os.path.join(updir, f)
    return None


def _accept_upload(f, cin, fy, generated):
    """Validate an uploaded reference and store it. Returns (result, error):
    the file is kept only if it is an XML instance for this company and year,
    so a wrong file never replaces a good one."""
    if os.path.splitext(f.filename)[1].lower() != ".xml":
        return None, (f"'{f.filename}' is not an accepted file type (.xml). "
                      "Upload the XBRL instance document itself.")
    data = f.stream.read(MAX_REFERENCE_BYTES + 1)
    if len(data) > MAX_REFERENCE_BYTES:
        return None, (f"'{f.filename}' is larger than "
                      f"{MAX_REFERENCE_BYTES // (1024 * 1024)} MB — too large "
                      "to be a filing's instance XML.")
    result = compare_instances(generated, data, current_app.taxonomy, nature=_nature())
    if not result["ok"]:
        return None, result["error"]
    updir = os.path.join(_filing_dir(cin, fy), "uploads")
    name = secure_filename(os.path.basename(f.filename)) or "reference.xml"
    path = os.path.join(updir, f"{FIELD}_{name}")
    with open(path, "wb") as fh:
        fh.write(data)
    for old in os.listdir(updir):          # one current file per slot
        if old.startswith(FIELD + "_") and os.path.join(updir, old) != path:
            os.remove(os.path.join(updir, old))
    return result, None


def _result(cin, fy):
    """(result, error) for the files on disk; (None, None) when either the
    generated XML or the reference is not there yet."""
    generated, reference = _generated(cin, fy), _reference(cin, fy)
    if not (generated and reference):
        return None, None
    result = compare_instances(generated, reference, current_app.taxonomy, nature=_nature())
    return (result, None) if result["ok"] else (None, result["error"])


@bp.route("/compare", methods=["GET", "POST"])
def compare():
    cin, fy = _require_filing()
    if not cin:
        return redirect(url_for("wizard.index"))
    generated = _generated(cin, fy)
    result = error = None
    f = request.files.get(FIELD) if request.method == "POST" else None
    if generated and f and f.filename:
        result, error = _accept_upload(f, cin, fy, generated)
    elif generated and request.method == "POST" and not _reference(cin, fy):
        error = "Choose the reference XML to compare with first."
    if result is None and error is None:
        result, error = _result(cin, fy)
    show = request.args.get("show", "all")
    if show not in FILTERS:
        show = "all"
    reference = _reference(cin, fy)
    return render_template(
        "step_compare.html", step=5, generated=bool(generated), error=error,
        result=result, show=show, buckets=BUCKETS,
        sections=view_sections(result, show) if result else [],
        reference_name=(os.path.basename(reference)[len(FIELD) + 1:]
                        if reference else None))


@bp.route("/compare/download")
def compare_download():
    """The full comparison (every fact, every bucket) as JSON."""
    cin, fy = _require_filing()
    if not cin:
        return redirect(url_for("wizard.index"))
    result, _ = _result(cin, fy)
    if result is None:
        return redirect(url_for("compare.compare"))
    return Response(
        json.dumps(result, indent=1, ensure_ascii=False),
        mimetype="application/json",
        headers={"Content-Disposition":
                 f'attachment; filename="compare_{cin}_{fy}{_file_tag()}.json"'})
