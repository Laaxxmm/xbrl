"""
The Questions page — every doubt the tool still has about the filing, on one
page, each answered with a dropdown, a yes or a tick that saves on its own.

Nothing here decides anything: every answer goes through the Review / Generate
handler that already owns it (app.routes confirm, exclude, confirm_derived,
decide) or the same service call (bulk_confirm_section, accept_carried), so
every safeguard on those paths applies to an answer given here, and every
write carries the CS's name and an audit row. The list itself is app.questions.
"""

from flask import (Blueprint, current_app, make_response, redirect,
                   render_template, request, url_for, abort)
from werkzeug.exceptions import HTTPException

from app import db as appdb
from app import questions, services
from app import routes as wizard

bp = Blueprint("questions", __name__)


def _filing():
    cin, fy = wizard._require_filing()
    if not cin:
        abort(403)
    return cin, fy


def _rows(cin, fy, mem):
    return questions.overlay(wizard._load_rows(cin, fy) or [], mem)


def _open(cin, fy, rows, mem, generated):
    return questions.open_questions(
        cin, fy, rows=rows, memory=mem, db=current_app.taxonomy,
        xlsx=wizard._financials_path(cin, fy), overrides=wizard._sheet_config(cin, fy),
        last_year_xml=wizard._last_year_xml(cin, fy),
        profile=services.load_profile(mem), generated=generated,
        reading=wizard._reading_questions(cin, fy),
        documents=wizard._documents(cin, fy))


def _saved(text, undo=None, refresh=True):
    """The one line an answered question becomes. refresh: totals and
    decisions may have changed — the page re-reads them."""
    resp = make_response(render_template("partials/question_saved.html",
                                         text=text, undo=undo))
    if refresh:
        resp.headers["HX-Trigger"] = "q-refresh"
    return resp


def _refused(exc):
    """A yes the handler refused: its reason, added under the question."""
    resp = make_response(render_template("partials/confirm_badge.html",
                                         error=exc.description))
    resp.headers["HX-Reswap"] = "beforeend"
    return resp


def _not_saved(html, rid):
    """Show the Review handler's own reply (the reason it refused, or its
    "already used — add this line to it?" prompt) under the question."""
    resp = make_response(html)
    resp.headers["HX-Retarget"] = "#" + rid
    resp.headers["HX-Reswap"] = "innerHTML"
    return resp


def _line_saved(cin, fy, row, mem):
    """Saved line for a statement row, or None while it is still open."""
    db, label, section = current_app.taxonomy, row["label"], row["section"]
    element = mem.element_for(label, section)
    if element:
        text = f"“{label}” will be filed as {services._std_label(db, element)}"
    elif mem.is_excluded(label, section):
        text = f"“{label}” will not be filed"
    else:
        return None
    # its statement's totals can be calculated once no line is left open
    closed = section not in questions.open_statements(_rows(cin, fy, mem))
    return _saved(text, undo={"section": section, "lines": [(label, element or questions.NOT_FILED)]},
                  refresh=closed)


# ---- the page ----------------------------------------------------------
@bp.route("/questions", methods=["GET"])
def page():
    cin, fy = wizard._require_filing()
    if not cin:
        return redirect(url_for("wizard.index"))
    rows = wizard._load_rows(cin, fy)
    if rows is None:                             # nothing processed yet
        return redirect(url_for("wizard.process"))
    mem = wizard._memory(cin)
    qs = _open(cin, fy, rows, mem, generated=False)
    return render_template("step_questions.html", step=4,
                           groups=questions.grouped(qs),
                           summary=questions.summary(qs),
                           quiet=questions.lines_needing_nothing(rows),
                           held=bool(request.args.get("held"))
                           and any(q["kind"] == "reading" and q["blocking"] for q in qs))


@bp.route("/questions/checks", methods=["GET"])
def checks():
    """Totals and generate-time decisions: they need the workbook read and
    the filing built (seconds), so the page fetches them after it shows."""
    cin, fy = _filing()
    mem = wizard._memory(cin)
    xlsx = wizard._financials_path(cin, fy)
    rows = wizard._load_rows(cin, fy) or []
    try:
        generated = questions.run_checks(
            cin, fy, memory=mem, db=current_app.taxonomy, xlsx=xlsx,
            overrides=wizard._sheet_config(cin, fy),
            last_year_xml=wizard._last_year_xml(cin, fy),
            report_docx=wizard._report_docx(cin, fy),
            note_lines=wizard._note_lines(cin, fy)) if xlsx else False
        qs = _open(cin, fy, rows, mem, generated)
    except Exception:
        current_app.logger.exception("questions: checks failed for %s %s", cin, fy)
        return render_template("partials/question_checks.html", failed=True)
    errors = len(generated["report"].errors) if generated else 0
    return render_template(
        "partials/question_checks.html",
        groups=questions.grouped([q for q in qs if q["kind"] in questions.CHECKS]),
        left=len(qs), errors=errors)


# ---- answers -----------------------------------------------------------
@bp.route("/questions/mapping", methods=["POST"])
def answer_mapping():
    """A statement line: posts what Review's row posts (label, section,
    element) and runs Review's own confirm / exclude handler."""
    cin, fy = _filing()
    label = request.form.get("label", "")
    row = wizard._row_for(cin, fy, label, request.form.get("section"))
    mem = wizard._memory(cin)
    rid = next(r["rid"] for r in _rows(cin, fy, mem)
               if r["label"] == label and r["section"] == row["section"])
    try:
        if request.form.get("element") == questions.NOT_FILED:
            html = wizard.exclude()
        else:
            html = wizard.confirm()
    except HTTPException as exc:
        html = render_template("partials/confirm_badge.html", label=label,
                               error=exc.description)
    return _line_saved(cin, fy, row, wizard._memory(cin)) or _not_saved(html, rid)


@bp.route("/questions/saved", methods=["GET"])
def saved():
    """After Review's own handler answered inside a question (a searched
    element, "add this line to it"): the saved line, or 204 while it's open."""
    cin, fy = _filing()
    row = wizard._row_for(cin, fy, request.args.get("label", ""),
                          request.args.get("section"))
    return _line_saved(cin, fy, row, wizard._memory(cin)) or ("", 204)


@bp.route("/questions/agreed", methods=["POST"])
def answer_agreed():
    """Confirm every green line of a statement — only the green ones still
    open, so an earlier decision on a line is never overwritten."""
    cin, fy = _filing()
    section = request.form.get("section", "")
    mem = wizard._memory(cin)
    greens = questions.green_pending(_rows(cin, fy, mem), section)
    con = wizard._con()
    n = services.bulk_confirm_section(mem, greens, section, confirmed_by=wizard._cs(),
                                      app_con=con, cin=cin, fy=fy)
    con.close()
    done = [(r["label"], mem.element_for(r["label"], section)) for r in greens
            if mem.element_for(r["label"], section)]
    title = services.section_title(section, current_app.taxonomy)
    return _saved(f"{n} line{'s' if n != 1 else ''} confirmed in the {title}",
                  undo={"section": section, "lines": done} if done else None)


@bp.route("/questions/undo", methods=["POST"])
def undo():
    """Take back a line's confirmation or "not filed" given on this page;
    the question comes back. Audited like the answer was. The post carries
    what this page did for each line (`did`: the element it confirmed, or
    NOT_FILED) and a line is taken back only while the memory still holds
    exactly that — a decision made or changed anywhere else is left alone."""
    cin, fy = _filing()
    section, labels = request.form.get("section"), request.form.getlist("label")
    did = request.form.getlist("did")
    mem, who = wizard._memory(cin), wizard._cs()
    con = wizard._con()
    undone, changed = [], []
    for label, what in zip(labels, did):
        row = wizard._row_for(cin, fy, label, section)
        still = mem.is_excluded(label, row["section"]) if what == questions.NOT_FILED \
            else what and mem.element_for(label, row["section"]) == what
        if still and mem.remove(label, confirmed_by=who, section=row["section"]):
            undone.append(label)
            appdb.log_audit(con, cin, fy, "remove", label=label, source="manual",
                            confirmed_by=who)
        else:
            changed.append(label)
    con.close()
    changed += labels[len(did):]                 # nothing said about what was done
    labels = undone
    rows = _rows(cin, fy, mem)
    # a line confirmed with the other green ones returns as their one line
    green = any(r["label"] in labels and r["section"] == section
                and r.get("confidence") == "green" for r in rows)
    back = [q for q in questions.mapping_questions(rows, current_app.taxonomy)
            if q["section"] == section
            and (q.get("label") in labels or (green and q["kind"] == "agreed"))]
    resp = make_response(render_template("partials/question_list.html", qs=back,
                                         changed=changed))
    resp.headers["HX-Trigger"] = "q-refresh"
    return resp


@bp.route("/questions/total", methods=["POST"])
def answer_total():
    """Yes to a calculated total: Review's confirm-derived handler."""
    _filing()
    element = request.form.get("element", "")
    try:
        wizard.confirm_derived()
    except HTTPException as exc:
        return _refused(exc)
    return _saved(f"{services._std_label(current_app.taxonomy, element)} "
                  "will be filed as calculated")


@bp.route("/questions/decision", methods=["POST"])
def answer_decision():
    """Yes to a decision the Generate screen offers (or no, to one of its
    offers from last year's filing): its own handler, which takes it and
    rebuilds the filing."""
    _filing()
    try:
        wizard.decide()
    except HTTPException as exc:
        return _refused(exc)
    if request.form.get("answer") == "no":
        return _saved("Left out — nothing was added to the filing")
    return _saved("Done — the filing was rebuilt with your decision")


@bp.route("/questions/reading", methods=["POST"])
def answer_reading():
    """"Seen — the workbook is right" to a finding about how the workbook
    was read: recorded for this filing against the finding's identity (a
    finding that changes is asked again), with the CS's name, and audited."""
    cin, fy = _filing()
    q = next((q for q in wizard._reading_questions(cin, fy)
              if q["id"] == request.form.get("id")), None)
    if q is None:
        abort(400, "not on the list any more — reload the page")
    if q["items"] and request.form.get("listed") != "1":
        abort(400, "open the list of findings first — each one is acknowledged")
    from app import reading
    by_id = {f["id"]: f for f in reading.findings(
        wizard._filing_dir(cin, fy), wizard._financials_path(cin, fy),
        wizard._sheet_config(cin, fy)) or []}
    who = wizard._cs()
    reading.acknowledge(wizard._filing_dir(cin, fy), q["ids"], who, by_id)
    con = wizard._con()
    appdb.log_audit(con, cin, fy, "reading_seen", label=q["question"][:500],
                    element=q["code"], prompt_hash=",".join(q["ids"])[:500],
                    source="manual", confirmed_by=who)
    con.close()
    return _saved(q["button"] + ("; " + q["filed"][0].lower() + q["filed"][1:].rstrip(".")
                                 if q["blocking"] else ""), refresh=False)


@bp.route("/questions/carried", methods=["POST"])
def answer_carried():
    """Tick details carried from last year's filing (one, a row, or a whole
    group). Only keys still on offer are accepted."""
    cin, fy = _filing()
    accept = getattr(services, "accept_carried", None)
    if accept is None:
        abort(404)
    return _carried(cin, fy, accept, "accept_carried",
                    "{n} detail{s} confirmed from what was read")


@bp.route("/questions/carried/dismiss", methods=["POST"])
def dismiss_carried():
    """"Not this year" to details carried from last year's filing (a
    director who resigned, a related party dropped): they stop being
    offered; nothing is saved or cleared. Audited like the tick."""
    cin, fy = _filing()
    dismiss = getattr(services, "dismiss_carried", None)
    if dismiss is None:
        abort(404)
    return _carried(cin, fy, dismiss, "dismiss_carried",
                    "{n} detail{s} from last year's filing or this year's reports left out "
                    "— not this year")


def _carried(cin, fy, act, action, said):
    """Accept or dismiss exactly the posted keys that are still on offer —
    and only as the page showed them: each key comes with the version of the
    detail it was drawn beside. When any of them now says something else (the
    reports finished reading, a file was replaced) nothing is saved: 409."""
    mem, db, who = wizard._memory(cin), current_app.taxonomy, wizard._cs()
    last_year = wizard._last_year_xml(cin, fy)
    docs = wizard._documents(cin, fy)
    offered = {p["key"]: services.offer_version([p])
               for p in questions.carried_pending(mem, db, last_year, fy, docs)}
    keys = [k for k in request.form.getlist("key") if k in offered]
    if not keys:
        abort(400, "nothing on offer — reload the page")
    if not {offered[k] for k in keys} <= set(request.form.getlist("version")):
        resp = make_response(render_template("partials/confirm_badge.html",
                                             error=services.OFFER_CHANGED), 409)
        resp.headers["HX-Reswap"] = "beforeend"      # under the question, like _refused
        return resp
    n = act(mem, db, last_year, keys, confirmed_by=who, fy=fy,
            **({"documents": docs} if docs else {}))
    con = wizard._con()
    appdb.log_audit(con, cin, fy, action, label="; ".join(keys)[:500],
                    source="manual", confirmed_by=who)
    con.close()
    return _saved(said.format(n=n, s="" if n == 1 else "s"),
                  refresh=not questions.carried_pending(mem, db, last_year, fy, docs))
