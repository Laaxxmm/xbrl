"""Tests for app.carry_forward — last year's accepted filing read back into a
profile-shaped draft — and for how the Company-details and Disclosures
screens show it. The rule the screens are held to: a value from last year's
filing reaches profile.json ONLY through an explicit act on that value (the
CS types or copies it in and saves, or ticks it on the Questions page) —
never because some other Save happened.

The filing is SYNTHETIC: a profile invented from the bindings in
data/profile_fields.json + the taxonomy (one valid value per input the wizard
asks for), turned into an instance by the engine's own profile generators.
No client data and no element name is written here."""

import json
import os

import pytest

from app import create_app, services
from app.carry_forward import (carry_forward, carry_class, as_profile,
                               UnreadableFiling, STANDING, THIS_YEAR)
from engine.contexts import generate_base_contexts
from engine.facts import standard_units
from engine.instance import InstanceBuilder
from engine.profile import (DEFAULT_FIELDS, company_facts, disclosure_facts,
                            note_textblock_facts, dimensional_facts,
                            caro_disclosure_facts, shareholder_facts)
from matcher.memory import ClientMemory

CIN = "U00000KA2020PTC000000"
FY, LAST_FY = "2024-25", "2023-24"

with open(DEFAULT_FIELDS, encoding="utf-8") as _f:
    CFG = json.load(_f)


def _value(f, i=0):
    """A valid answer for one wizard input, different per row `i`."""
    if f["kind"] == "select":
        return f["options"][i % len(f["options"])]
    if f["kind"] == "bool":
        return i % 2 == 0
    if f["kind"] == "date":
        return f"2023-0{6 + i}-15"
    if f["kind"] == "number":
        return 1000 * (i + 1)
    if f["patterns"]:
        return services._pattern_hint(f["patterns"][0]).replace("9", str(i + 1))
    if f["length"]:
        return str(i + 1) * f["length"]
    return f"{f['label']} {i + 1}"


@pytest.fixture(scope="module")
def profile(db):
    """Everything the two screens ask for, answered."""
    identity, entities = services._company_config(db)
    page = services.disclosure_page(db, {})
    p = {f["field"]: _value(f) for f in identity if not f["fixed"]}
    for ent in entities + page["sections"]:
        p[ent["source"]] = [{f["field"]: _value(f, i) for f in ent["fields"]}
                            for i in range(2)]
    # every box the screen shows, including the CSR card and the two report
    # text blocks — grouped on the page, one store underneath
    p["disclosures"] = {f["element"]: _value(f)
                        for f in page["general"] + page["csr"] + page["reports"]}
    p["note_textblocks"] = {f["element"]: f"<p>{f['label']}</p>" for f in page["notes"]}
    p["caro"] = {c["element"]: {"member": c["options"][n % len(c["options"])][0],
                                "text": f"{c['label']} — as the auditor put it"}
                 for n, c in enumerate(page["caro"])}
    return p


def _filing(tmp_path, db, profile, fy=LAST_FY, cin=CIN, keep=lambda fact: True,
            extra=(), extra_contexts=(), name="last_year.xml"):
    """The instance the engine's profile generators file for `profile`."""
    rp = services.reporting_period_from_fy(fy)
    p = {**profile, "cin": cin,
         "reporting_start_date": rp.cy_start.isoformat(),
         "reporting_end_date": rp.cy_end.isoformat(),
         "share_capital_classes": [{"member": CFG["share_class_members"][0]["member"]}]}
    contexts = generate_base_contexts(rp, cin)
    facts = company_facts(p, db) + disclosure_facts(p, db) + note_textblock_facts(p, db)
    for generate in (dimensional_facts, caro_disclosure_facts, shareholder_facts):
        ctxs, fs = generate(p, db, rp)
        contexts += ctxs
        facts += fs
    xml = InstanceBuilder(db).to_bytes(cin, contexts + list(extra_contexts), standard_units(),
                                       [f for f in facts if keep(f)] + list(extra))
    path = tmp_path / name
    path.write_bytes(xml)
    return str(path)


# ---- the reader ------------------------------------------------------------
def test_reads_back_every_field_the_wizard_asks_for(tmp_path, db, profile):
    """Reverse of the generators: the draft (standing + last year's values)
    is the profile that was filed, and regenerates the filing byte for byte."""
    xml = _filing(tmp_path, db, profile)
    draft = carry_forward(xml, db)
    assert draft["period_end"] == "2024-03-31" and draft["cin"] == CIN
    back = as_profile(draft)
    assert {k: back.get(k) for k in profile} == profile
    again = _filing(tmp_path, db, back, name="again.xml")
    assert open(again, "rb").read() == open(xml, "rb").read()


def test_year_specific_values_are_kept_apart(tmp_path, db, profile):
    """Dates, amounts, percentages and balances go to last_year_values; names,
    numbers that identify (DIN, PAN, registration) and wording stay on top."""
    draft = carry_forward(_filing(tmp_path, db, profile), db)
    then = draft["last_year_values"]
    # from the taxonomy: a date / a number / an instant is this year's
    assert "number_of_employees" in then and "number_of_employees" not in draft
    for el, v in profile["disclosures"].items():
        dated = db.element(el)["data_type"] == "dateItemType"
        assert (el in then["disclosures"]) == dated or \
            any(m.get("carry") for m in CFG["disclosures"] if m["element"] == el)
    director, director_then = draft["directors"][0], then["directors"][0]
    assert {"name", "din", "pan", "designation"} <= set(director)
    assert {"date_signing_board_report", "date_signing_fs", "gross_salary",
            "remuneration", "shares_held"} == set(director_then)
    assert set(then["shareholders"][0]) == {"percentage", "shares"}
    assert set(draft["shareholders"][0]) == {"name", "pan", "country"}
    assert {"date_signing_audit_report", "date_signing_bs"} == set(then["auditors"][0])
    # from the marker, where the taxonomy cannot tell
    assert draft["registration_date"] == profile["registration_date"]
    assert director["date_of_birth"] == profile["directors"][0]["date_of_birth"]
    assert "caro" not in draft and then["caro"] == profile["caro"]
    marked = {m["element"] for m in CFG["note_textblocks"] if m.get("carry") == THIS_YEAR}
    assert marked and set(then["note_textblocks"]) == marked
    assert set(draft["note_textblocks"]) == set(profile["note_textblocks"]) - marked


def test_carry_class_from_taxonomy_then_marker(db):
    by_type = {}
    for m in CFG["disclosures"] + CFG["shareholder_schedule"]["fields"]:
        e = db.element(m["element"])
        by_type.setdefault((e["data_type"], e["period_type"]), m)
    date_el = by_type[("dateItemType", "duration")]["element"]
    text_el = by_type[("stringItemType", "duration")]["element"]
    percent = by_type[("percentItemType", "instant")]["element"]
    assert carry_class(db, [{"element": date_el}]) == THIS_YEAR
    assert carry_class(db, [{"element": percent}]) == THIS_YEAR
    assert carry_class(db, [{"element": text_el}]) == STANDING
    assert carry_class(db, [{"element": date_el, "carry": "standing"}]) == STANDING
    assert carry_class(db, [{"element": text_el, "carry": "this_year"}]) == THIS_YEAR
    with pytest.raises(LookupError):                      # fail closed on a typo
        carry_class(db, [{"element": text_el, "carry": "always"}])


def test_marker_in_the_config_moves_a_field(tmp_path, db, profile):
    cfg = json.loads(json.dumps(CFG))
    cfg["company_identity"] = [{**m, "carry": "this_year"} if m["field"] == "registered_office"
                               else m for m in cfg["company_identity"]]
    path = tmp_path / "fields.json"
    path.write_text(json.dumps(cfg))
    draft = carry_forward(_filing(tmp_path, db, profile), db, fields_path=str(path))
    assert "registered_office" not in draft
    assert draft["last_year_values"]["registered_office"] == profile["registered_office"]


def test_takes_the_latest_period_and_omits_what_it_cannot_trust(tmp_path, db, profile):
    """The comparative year's value is ignored; a value that fails the
    screen's own check (a malformed PAN, a choice the taxonomy doesn't list)
    is left out, and so is a row without its name."""
    from engine.facts import Fact
    name_el = next(m["element"] for m in CFG["company_identity"] if m["field"] == "name")
    bad = {**profile, "pan": "NOT-A-PAN", "nature_of_report": "Made up",
           "auditors": [{**profile["auditors"][0], "pan": "123"},
                        {k: v for k, v in profile["auditors"][1].items()
                         if k != "name_of_audit_firm"}]}
    xml = _filing(tmp_path, db, bad, extra=[Fact(name_el, "D_PY", "The Old Name Ltd")])
    draft = carry_forward(xml, db)
    assert draft["name"] == profile["name"]
    assert "pan" not in draft and "nature_of_report" not in draft
    assert len(draft["auditors"]) == 1 and "pan" not in draft["auditors"][0]
    assert draft["auditors"][0]["frn"] == profile["auditors"][0]["frn"]


def test_a_person_on_several_axes_is_one_row(tmp_path, db, profile):
    """Directors sit on three axes (signs the board report, signs the
    accounts, KMP) and real filings list different people on each: rows are
    joined by DIN, a person on one axis only still gets a row."""
    groups = [g for g in CFG["dimensional_groups"] if g["source"] == "directors"]
    first_axis, last_axis = groups[0]["axis"], groups[-1]["axis"]
    three = profile["directors"] + [{f: (v.replace("1", "3") if isinstance(v, str) else v)
                                     for f, v in profile["directors"][0].items()}]
    # director 1 is not KMP; director 3 did not sign the board report
    keep = lambda f: not ((last_axis in f.context_id and f.context_id.split("_")[-3] == "1")
                          or (first_axis in f.context_id and f.context_id.split("_")[-3] == "3"))
    draft = carry_forward(_filing(tmp_path, db, {**profile, "directors": three}, keep=keep), db)
    assert [d["din"] for d in draft["directors"]] == [d["din"] for d in three]
    assert "pan" not in draft["directors"][0] and draft["directors"][2]["pan"] == three[2]["pan"]
    then = draft["last_year_values"]["directors"]
    assert "date_signing_board_report" in then[0] and "date_signing_board_report" not in then[2]


def test_a_file_that_is_not_xbrl_is_reported_not_guessed(tmp_path, db):
    path = tmp_path / "junk.xml"
    path.write_text("<html><body>not a filing</body></html>")
    with pytest.raises(UnreadableFiling):
        carry_forward(str(path), db)


def test_a_fact_cut_by_another_dimension_is_not_a_row(tmp_path, db, profile):
    """A row is read only from contexts whose one dimension is the row's
    axis: the same element under that axis AND some other is another fact."""
    from engine.contexts import Context, ExplicitDim
    from engine.facts import Fact
    rp = services.reporting_period_from_fy(LAST_FY)
    typed = dimensional_facts({**profile, "cin": CIN}, db, rp)[0][0]
    group = next(g for g in CFG["dimensional_groups"]
                 if g["axis"] == typed.dims[0].axis.split(":")[-1])
    other_axis = db.element(CFG["caro_disclosures"]["axis"])["qname"]
    other = db.element(services._caro_options(db, CFG["caro_disclosures"]["axis"])[0][0])["qname"]
    ghost = Context(id="ghost", entity_cin=CIN, period=typed.period, dims=(
        type(typed.dims[0])(typed.dims[0].axis, typed.dims[0].domain, "9"),
        ExplicitDim(other_axis, other)))
    xml = _filing(tmp_path, db, profile, extra_contexts=[ghost],
                  extra=[Fact(group["fields"][0]["element"], "ghost", "A Ghost Row")])
    assert as_profile(carry_forward(xml, db))[group["source"]] == profile[group["source"]]


def test_rows_keep_the_filings_order_past_nine(tmp_path, db, profile):
    """Row 10 comes after row 9, not after row 1 — for typed rows and for
    the indexed explicit members of the shareholder schedule alike."""
    def eleven(rows):
        return [{**rows[0], next(iter(rows[0])): f"Row number {n:02d}"} for n in range(1, 12)]
    many = {**profile, "related_parties": eleven(profile["related_parties"]),
            "shareholders": eleven(profile["shareholders"])}
    back = as_profile(carry_forward(_filing(tmp_path, db, many), db))
    assert back["related_parties"] == many["related_parties"]
    assert back["shareholders"] == many["shareholders"]


def test_one_element_bound_to_two_fields_fails_closed(tmp_path, db, profile):
    cfg = json.loads(json.dumps(CFG))
    fields = cfg["dimensional_groups"][0]["fields"]
    fields.append({"field": "another_name", "element": fields[0]["element"]})
    path = tmp_path / "fields.json"
    path.write_text(json.dumps(cfg))
    with pytest.raises(LookupError, match="two fields"):
        carry_forward(_filing(tmp_path, db, profile), db, fields_path=str(path))


# ---- pending / accept / dismiss (the questions page's API) ------------------
@pytest.fixture
def client(tmp_path, db, profile):
    mem = ClientMemory(CIN, clients_root=str(tmp_path / "clients"), db=db)
    return mem, _filing(tmp_path, db, profile)


def test_pending_lists_standing_values_and_whole_rows(client, db, profile):
    mem, xml = client
    pending = services.carry_forward_pending(mem, db, xml, fy=FY)
    assert all(set(i) == {"key", "group", "label", "value", "row",
                          "source", "flag", "individual", "version"} for i in pending)
    assert {(i["source"], i["flag"], i["individual"]) for i in pending} == \
        {("last year's filing", None, False)}
    by_key = {i["key"]: i for i in pending}
    assert by_key["company::registered_office"]["value"] == profile["registered_office"]
    assert by_key["company::listed"]["value"] == "Yes"
    assert "company::number_of_employees" not in by_key            # this year's
    assert not any(i["group"] == "caro" for i in pending)          # this year's (marker)
    # a yes/no about the year (does a rule apply, is there a subsidiary) is not a tick
    asked = {m["element"] for m in CFG["disclosures"] if m.get("carry") == THIS_YEAR}
    assert len(asked) >= 30 and not {f"disclosures::{el}" for el in asked} & set(by_key)
    groups = {i["group"] for i in pending}
    assert {"company", "directors", "auditors", "related_parties", "products",
            "shareholders", "disclosures", "notes"} == groups
    director = by_key["directors::2"]
    assert director["row"] == profile["directors"][1]["name"]
    assert profile["directors"][1]["din"] in director["value"]
    assert profile["directors"][1]["date_signing_fs"] not in director["value"]
    assert all(len(i["value"]) <= 201 for i in pending)
    assert services.carry_forward_pending(mem, db, None, fy=FY) == []


def test_accept_saves_only_what_was_asked_and_rows_as_a_unit(client, db, profile):
    mem, xml = client
    with pytest.raises(ValueError):
        services.accept_carried(mem, db, xml, ["company::pan"], confirmed_by="", fy=FY)
    assert not os.path.exists(os.path.join(mem.dir, "profile.json"))
    policy = next(i["key"] for i in services.carry_forward_pending(mem, db, xml, fy=FY)
                  if i["group"] == "notes")
    n = services.accept_carried(mem, db, xml, ["company::pan", "directors::2", policy,
                                               "company::number_of_employees", "no::such"],
                                confirmed_by="Asha Rao", fy=FY)
    assert n == 3
    saved = services.load_profile(mem)
    assert saved["pan"] == profile["pan"] and "number_of_employees" not in saved
    assert saved["directors"] == [{k: v for k, v in profile["directors"][1].items()
                                   if k in ("name", "designation", "din", "date_of_birth",
                                            "pan", "qualification")}]
    assert saved["note_textblocks"] == {policy.split("::")[1]:
                                        profile["note_textblocks"][policy.split("::")[1]]}
    assert "carry_forward_settled" not in saved            # held by the profile: nothing to record
    left = {i["key"] for i in services.carry_forward_pending(mem, db, xml, fy=FY)}
    assert not {"company::pan", "directors::2", policy} & left and "directors::1" in left
    assert services.accept_carried(mem, db, xml, ["company::pan"],
                                   confirmed_by="Asha Rao", fy=FY) == 0


def test_not_this_year_stops_the_offer_and_saves_nothing(client, db, profile):
    """A director who resigned, a related party dropped: dismissable, or it
    would stay pending forever. Only the keys are recorded."""
    mem, xml = client
    with pytest.raises(ValueError):
        services.dismiss_carried(mem, db, xml, ["directors::2"], confirmed_by="", fy=FY)
    n = services.dismiss_carried(mem, db, xml, ["directors::2", "related_parties::1",
                                                "company::pan", "no::such"],
                                 confirmed_by="Asha Rao", fy=FY)
    assert n == 3
    assert services.load_profile(mem) == {
        "cin": CIN, "carry_forward_settled": {
            "2024-03-31": ["company::pan", "directors::2", "related_parties::1"]}}
    left = {i["key"] for i in services.carry_forward_pending(mem, db, xml, fy=FY)}
    assert not {"directors::2", "related_parties::1", "company::pan"} & left
    assert {"directors::1", "related_parties::2"} <= left
    # dismissed is not accepted later by a stale tick, and dismissing twice is a no-op
    assert services.accept_carried(mem, db, xml, ["directors::2"],
                                   confirmed_by="Asha Rao", fy=FY) == 0
    assert services.dismiss_carried(mem, db, xml, ["directors::2"],
                                    confirmed_by="Asha Rao", fy=FY) == 0
    assert "directors" not in services.load_profile(mem)


def test_another_companys_or_unreadable_filing_offers_nothing(tmp_path, db, profile):
    mem = ClientMemory(CIN, clients_root=str(tmp_path / "clients"), db=db)
    other = _filing(tmp_path, db, profile, cin="U99999KA2020PTC999999")
    assert services.carry_forward_pending(mem, db, other, fy=FY) == []
    assert "U99999KA2020PTC999999" in services.last_year_offer(mem, db, other, FY)["note"]
    junk = tmp_path / "junk.xml"
    junk.write_text("not xml at all")
    offer = services.last_year_offer(mem, db, str(junk), FY)
    assert offer["items"] == [] and "could not be read" in offer["note"]
    assert services.accept_carried(mem, db, str(junk), ["company::pan"],
                                   confirmed_by="Asha Rao", fy=FY) == 0


@pytest.mark.parametrize("filed_fy, ending", [("2021-22", "31 Mar 2022"),    # older
                                              ("2024-25", "31 Mar 2025"),    # this year's own
                                              ("2025-26", "31 Mar 2026")])   # later
def test_only_the_previous_years_filing_is_offered(tmp_path, db, profile, filed_fy, ending):
    """Review HIGH: a filing for any other year was still offered. Its
    directors, auditor and answers are not this year's starting point."""
    mem = ClientMemory(CIN, clients_root=str(tmp_path / "clients"), db=db)
    xml = _filing(tmp_path, db, profile, fy=filed_fy)
    offer = services.last_year_offer(mem, db, xml, FY)
    assert offer["draft"] == {} and offer["items"] == []
    assert f"is for the year ending {ending}, not the previous year (31 Mar 2024)" in offer["note"]
    assert services.carry_forward_pending(mem, db, xml, fy=FY) == []
    assert services.accept_carried(mem, db, xml, ["company::pan", "directors::1"],
                                   confirmed_by="Asha Rao", fy=FY) == 0
    assert services.dismiss_carried(mem, db, xml, ["company::pan"],
                                    confirmed_by="Asha Rao", fy=FY) == 0
    assert not os.path.exists(os.path.join(mem.dir, "profile.json"))


# ---- the screens -----------------------------------------------------------
def _wizard(tmp_path):
    app = create_app({"APP_DB": os.path.join(str(tmp_path), "app.db"),
                      "CLIENTS_ROOT": os.path.join(str(tmp_path), "clients"),
                      "TESTING": True, "WTF_CSRF_ENABLED": False})
    c = app.test_client()
    c.post("/start", data={"cs_name": "Asha Rao", "cin": CIN, "name": "Typed Name Ltd",
                           "fy": FY, "taxonomy": "C&I"})
    return app, c


def _upload_last_year(app, xml):
    updir = os.path.join(app.config["CLIENTS_ROOT"], CIN, "filings", FY, "uploads")
    os.makedirs(updir, exist_ok=True)
    for old in os.listdir(updir):
        os.remove(os.path.join(updir, old))
    dst = os.path.join(updir, "last_year_xml_ly.xml")
    with open(xml, "rb") as src, open(dst, "wb") as out:
        out.write(src.read())
    return dst


def _page(c, url):
    """The page as the CS reads it (entities unescaped, line breaks folded)."""
    import html
    return " ".join(html.unescape(c.get(url).get_data(as_text=True)).split())


def _tree(c, url):
    from lxml import html as lxml_html
    return lxml_html.fromstring(c.get(url).get_data(as_text=True))


def _form(c, url):
    """What a browser would post back from the page as it loads — every named
    input, select and textarea with its current value, no button clicked."""
    form = {}
    for el in _tree(c, url).xpath("//form//*[@name]"):
        if el.tag == "select":
            form[el.get("name")] = "".join(el.xpath("./option[@selected]/@value"))
        elif el.tag == "textarea":
            form[el.get("name")] = el.text or ""
        elif el.get("type") != "checkbox" and el.tag == "input":
            form[el.get("name")] = el.get("value") or ""
    return form


def _quoted(c, url):
    """{input name: (the "Last year: …" line beside it, what its "Use last
    year's" button would copy in — None when there is no button)}."""
    out = {}
    for fld in _tree(c, url).xpath("//div[@class='fld']"):
        hint = [h for h in fld.xpath("./div[@class='hint']")
                if h.text_content().strip().startswith("Last year:")]
        if hint:
            button = hint[0].xpath("./button/@data-last-year")
            name = fld.xpath(".//*[@name]/@name")[0]
            out[name] = (" ".join(hint[0].text.split()), button[0] if button else None)
    return out


def _listed(c, url, section):
    """The read-only "last year's filing also lists" rows of a section:
    [what the Add button would copy into the blank row]."""
    return [json.loads(x) for x in
            _tree(c, url).xpath(f"//div[@id='{section}']//button/@data-row")]


def _use_all(c, page):
    """Press the page's one button as a browser does: post to the address the
    page drew it with (it carries the version of the offer shown)."""
    return c.post(_tree(c, f"/{page}").xpath("//button/@formaction")[0])


def _ticks(c):
    """{key: the version of the detail the Questions page shows} — what a
    tick or "Not this year" posts back with the key."""
    return {f.xpath("./input[@name='key']/@value")[0]: f.xpath("./input[@name='version']/@value")[0]
            for f in _tree(c, "/questions").xpath("//div[@data-q='carried']/form[1]")}


def _saved_profile(app):
    path = os.path.join(app.config["CLIENTS_ROOT"], CIN, "profile.json")
    return json.load(open(path)) if os.path.exists(path) else None


def _pending(app, db):
    mem = ClientMemory(CIN, clients_root=app.config["CLIENTS_ROOT"], db=db)
    xml = os.path.join(app.config["CLIENTS_ROOT"], CIN, "filings", FY, "uploads",
                       "last_year_xml_ly.xml")
    return {i["key"] for i in services.carry_forward_pending(mem, db, xml, fy=FY)}


def test_company_screen_quotes_last_year_and_fills_nothing_in(tmp_path, db, profile):
    app, c = _wizard(tmp_path)
    # before the upload step: one line saying what would help, nothing else
    blank = _form(c, "/company")
    html = _page(c, "/company")
    assert "Upload last year's XBRL" in html and "Last year" not in html

    _upload_last_year(app, _filing(tmp_path, db, profile))
    html = _page(c, "/company")
    # NOTHING from the filing sits in an input: the form posts back exactly
    # what it did before the upload
    assert _form(c, "/company") == blank
    # it is quoted beside the empty boxes instead, with a button to copy it in…
    quoted = _quoted(c, "/company")
    assert quoted["pan"] == (f"Last year: {profile['pan']}", profile["pan"])
    assert quoted["listed"] == ("Last year: Yes", "true")
    assert quoted["name"] == (f"Last year: {profile['name']}", profile["name"])
    assert quoted["registration_date"][1] == profile["registration_date"]   # standing date
    # …except a year-specific date or amount, which is only quoted
    assert quoted["number_of_employees"] == ("Last year: 1000", None)
    # last year's directors and auditors are a read-only list, not form rows
    assert [r["din"] for r in _listed(c, "/company", "directors")] == \
        [d["din"] for d in profile["directors"]]
    assert all("date_signing_fs" not in r and "gross_salary" not in r
               for r in _listed(c, "/company", "directors"))
    assert len(_listed(c, "/company", "auditors")) == 2
    # and the top of the page says how many details await a tick, and where
    here = _pending_on(app, db, "company")
    assert f"Last year's filing has {len(here)} details for this page you haven't confirmed" in html
    assert f"Use what was read for all {len(here)}" in html
    assert 'href="/questions#carried"' in html
    assert _saved_profile(app) is None                    # shown is not saved


def _pending_on(app, db, page):
    from app.routes import _carried_groups
    mem = ClientMemory(CIN, clients_root=app.config["CLIENTS_ROOT"], db=db)
    xml = os.path.join(app.config["CLIENTS_ROOT"], CIN, "filings", FY, "uploads",
                       "last_year_xml_ly.xml")
    with app.test_request_context():
        groups = set(_carried_groups(page))
    return {i["key"] for i in services.carry_forward_pending(mem, db, xml, fy=FY)
            if i["group"] in groups}


def test_one_click_uses_last_year_for_the_whole_page(tmp_path, db, profile):
    """Owner's request (11 Nov): one 'Use last year's' for the page instead
    of a button per box. It is an explicit action: it saves this page's
    standing details only — never a date or amount, never the other page's —
    and a box that already says what last year said is not quoted again."""
    app, c = _wizard(tmp_path)
    _upload_last_year(app, _filing(tmp_path, db, profile))
    here, other = _pending_on(app, db, "company"), _pending_on(app, db, "disclosures")
    assert here and other
    r = _use_all(c, "company")
    assert r.status_code == 302 and r.headers["Location"].endswith(f"/company?filled={len(here)}")
    saved = _saved_profile(app)
    assert saved["pan"] == profile["pan"]
    assert [d["din"] for d in saved["directors"]] == [d["din"] for d in profile["directors"]]
    assert all("date_signing_fs" not in d for d in saved["directors"])      # this year's: never
    assert "number_of_employees" not in saved
    assert not _pending_on(app, db, "company")
    assert _pending_on(app, db, "disclosures") == other                     # the other page untouched
    html = _page(c, f"/company?filled={len(here)}")
    assert f"{len(here)} details filled in from last year's filing and saved" in html
    quoted = _quoted(c, "/company")
    assert "pan" not in quoted                       # same as last year: not repeated
    assert quoted["number_of_employees"] == ("Last year: 1000", None)       # still only quoted
    # nothing to do a second time, and an unknown page is refused
    assert c.post("/use-last-year?page=company").headers["Location"].endswith("filled=0")
    assert c.post("/use-last-year?page=elsewhere").status_code == 400


def test_saving_the_company_page_saves_only_what_the_cs_put_in(tmp_path, db, profile):
    """The reviewer's probe: this year's profile has one director and a NEW
    auditor; the CS changes the registered office and saves. Last year's
    resigned director, old auditors and PAN must not ride along."""
    app, c = _wizard(tmp_path)
    _upload_last_year(app, _filing(tmp_path, db, profile))
    new_auditor = {k: (v.replace("1", "7") if isinstance(v, str) and "date" not in k else v)
                   for k, v in profile["auditors"][0].items()}
    before = {"name": profile["name"], "registered_office": profile["registered_office"],
              "listed": True, "directors": [profile["directors"][0]],
              "auditors": [new_auditor]}
    path = os.path.join(app.config["CLIENTS_ROOT"], CIN, "profile.json")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    json.dump(before, open(path, "w"))
    pending = _pending(app, db)
    assert {"company::pan", "directors::2", "auditors::1", "auditors::2"} <= pending

    form = _form(c, "/company")
    form["registered_office"] = "Only change"
    assert c.post("/company", data=form).status_code == 302
    saved = _saved_profile(app)
    assert saved["registered_office"] == "Only change"
    assert saved["directors"] == before["directors"]      # the resigned one stays out
    assert saved["auditors"] == before["auditors"]        # the old firm stays out
    assert "pan" not in saved and "industry_type" not in saved
    # a Save settles nothing the CS did not act on: all still on offer (but
    # for the rounding level, which the page's own default now answers)
    assert saved["level_of_rounding"] == "Thousands"
    assert "carry_forward_settled" not in saved
    assert _pending(app, db) == pending - {"company::level_of_rounding"}


def test_what_the_cs_copies_in_and_saves_is_no_longer_pending(tmp_path, db, profile):
    """The explicit acts on the page: "Use last year's" on a field, "Add" on
    a row (both only fill the form), then Save."""
    app, c = _wizard(tmp_path)
    _upload_last_year(app, _filing(tmp_path, db, profile))
    form = _form(c, "/company")
    form.update(registered_office="Typed address", listed="false")
    form["pan"] = _quoted(c, "/company")["pan"][1]                      # Use last year's
    add = _listed(c, "/company", "directors")[1]                        # Add director 2
    blank = max(int(k.split("-")[1]) for k in form if k.startswith("directors-"))
    assert blank == 0
    form.update({f"directors-{blank}-{k}": v for k, v in add.items()})
    assert c.post("/company", data=form).status_code == 302
    saved = _saved_profile(app)
    assert saved["pan"] == profile["pan"]
    assert [d["din"] for d in saved["directors"]] == [profile["directors"][1]["din"]]
    assert "date_signing_fs" not in saved["directors"][0]
    pending = _pending(app, db)
    assert not {"company::pan", "company::registered_office", "directors::2"} & pending
    assert {"directors::1", "auditors::1", "company::industry_type"} <= pending
    # the saved director now shows last year's dates beside his empty date boxes
    quoted = _quoted(c, "/company")
    assert quoted["directors-0-date_signing_fs"] == ("Last year: 15 Jul 2023", None)
    assert "pan" not in quoted and "registered_office" not in quoted
    assert [r["din"] for r in _listed(c, "/company", "directors")] == \
        [profile["directors"][0]["din"]]
    # "Not this year" on the Questions page takes the other director off the list
    mem = ClientMemory(CIN, clients_root=app.config["CLIENTS_ROOT"], db=db)
    xml = os.path.join(app.config["CLIENTS_ROOT"], CIN, "filings", FY, "uploads",
                       "last_year_xml_ly.xml")
    assert services.dismiss_carried(mem, db, xml, ["directors::1"],
                                    confirmed_by="Asha Rao", fy=FY) == 1
    assert _listed(c, "/company", "directors") == []
    assert len(_saved_profile(app)["directors"]) == 1


def test_company_saved_before_the_upload_is_still_shown_what_it_lacks(tmp_path, db, profile):
    """The wizard asks for company details BEFORE the upload step."""
    app, c = _wizard(tmp_path)
    r = c.post("/company", data={"name": "Typed Name Ltd", "registered_office": "Typed address",
                                 "listed": "false"})
    assert r.status_code == 302
    _upload_last_year(app, _filing(tmp_path, db, profile))
    quoted, form = _quoted(c, "/company"), _form(c, "/company")
    assert form["name"] == "Typed Name Ltd" and "name" not in quoted      # saved: left alone
    assert form["pan"] == "" and quoted["pan"][1] == profile["pan"]
    assert len(_listed(c, "/company", "directors")) == 2


def test_a_filing_for_some_other_year_is_named_and_not_used(tmp_path, db, profile):
    app, c = _wizard(tmp_path)
    _upload_last_year(app, _filing(tmp_path, db, profile, fy="2021-22"))
    for url in ("/company", "/disclosures"):
        html = _page(c, url)
        assert "is for the year ending 31 Mar 2022, not the previous year (31 Mar 2024)" in html
        assert "Upload the filing for the year ending 31 Mar 2024" in html
        assert "Last year:" not in html and "haven't confirmed" not in html
        assert _quoted(c, url) == {} and profile["pan"] not in html
    assert _listed(c, "/company", "directors") == []


def test_disclosures_screen_quotes_last_year_and_saving_it_saves_nothing_new(tmp_path, db, profile):
    """The reviewer's second probe: load the page, press Save, no edits."""
    app, c = _wizard(tmp_path)
    blank = _form(c, "/disclosures")
    assert "Upload last year's XBRL" in _page(c, "/disclosures")
    _upload_last_year(app, _filing(tmp_path, db, profile))
    html = _page(c, "/disclosures")
    form = _form(c, "/disclosures")
    assert form == blank and not any(form.values())       # every box is empty

    quoted = _quoted(c, "/disclosures")
    standing = next(m["element"] for m in CFG["disclosures"] if not m.get("carry")
                    and db.element(m["element"])["data_type"] == "booleanItemType")
    this_year = next(m["element"] for m in CFG["disclosures"] if m.get("carry") == THIS_YEAR
                     and db.element(m["element"])["data_type"] == "booleanItemType")
    dated = next(m["element"] for m in CFG["disclosures"]
                 if db.element(m["element"])["data_type"] == "dateItemType")
    assert quoted[f"disclosures::{standing}"] == ("Last year: Yes", "true")
    assert quoted[f"disclosures::{this_year}"] == ("Last year: Yes", "true")   # copy, one click
    assert quoted[f"disclosures::{dated}"] == ("Last year: 15 Jun 2023", None)  # quote only
    clause = CFG["caro_disclosures"]["clauses"][0]["element"]
    assert "Use last year's remark for all 18 clauses" in html
    assert profile["caro"][clause]["text"] in html        # quoted, for the CS to copy
    assert [r["NameOfRelatedParty"] for r in _listed(c, "/disclosures", "related_parties")] == \
        [r["NameOfRelatedParty"] for r in profile["related_parties"]]
    assert all(set(r) == {"name", "pan", "country"}
               for r in _listed(c, "/disclosures", "shareholders"))
    assert "you haven't confirmed" in html and 'href="/questions#carried"' in html

    pending = _pending(app, db)
    assert c.post("/disclosures", data=form).status_code == 302
    saved = _saved_profile(app)
    assert saved == {"cin": CIN, "disclosures": {}, "note_textblocks": {}, "caro": {},
                     "shareholders": [], "related_parties": [], "products": [],
                     "csr_projects": [], "csr_net_profits": []}
    assert _pending(app, db) == pending                   # and nothing was settled


def test_ticks_and_not_this_year_on_the_questions_page(tmp_path, db, profile):
    """End to end through the real routes: the page's banner links here; a
    tick saves exactly that detail, "Not this year" only stops the offer."""
    from app import db as appdb
    app, c = _wizard(tmp_path)
    xml = _upload_last_year(app, _filing(tmp_path, db, profile))
    d = os.path.join(app.config["CLIENTS_ROOT"], CIN, "filings", FY)
    with open(os.path.join(d, "review.json"), "w") as fh:     # a processed filing, no lines
        json.dump([], fh)
    html = _page(c, "/questions")
    assert 'id="carried"' in html and html.count("Not this year") == len(_pending(app, db))
    assert "tick it here, or type or copy it in on its own page and save" in html

    v = _ticks(c)
    assert c.post("/questions/carried", data={
        "key": ["company::pan", "directors::1"],
        "version": [v["company::pan"], v["directors::1"]]}).status_code == 200
    assert c.post("/questions/carried/dismiss", data={
        "key": "directors::2", "version": v["directors::2"]}).status_code == 200
    saved = _saved_profile(app)
    assert saved["pan"] == profile["pan"]
    assert [x["din"] for x in saved["directors"]] == [profile["directors"][0]["din"]]
    assert saved["carry_forward_settled"] == {"2024-03-31": ["directors::2"]}
    assert set(saved) == {"cin", "pan", "directors", "carry_forward_settled"}
    assert not {"company::pan", "directors::1", "directors::2"} & _pending(app, db)
    con = appdb.connect(app.config["APP_DB"])
    acts = {(e["action"], e["label"], e["confirmed_by"]) for e in appdb.audit_for(con, CIN, FY)}
    con.close()
    assert ("accept_carried", "company::pan; directors::1", "Asha Rao") in acts
    assert ("dismiss_carried", "directors::2", "Asha Rao") in acts
    assert os.path.exists(xml)
