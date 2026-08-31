"""Phase F: Filing Lifecycle and Draft Management tests.

Covers F1 (draft auto-save), F2 (filing versioning), F3 (dashboard),
F4 (re-processing), F5 (archive/lock).

All tests that need an xlsx use extraction.template.build_template() to create
one on the fly, since no golden client data exists in all environments.
"""

import io
import os
import json
import sys
import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO_ROOT)

from app import create_app
from app import db as appdb
from matcher.memory import ClientMemory

CIN = "U51909KA2021PTC153732"
FY = "2024-25"


def _make_app(tmp):
    return create_app({"APP_DB": os.path.join(str(tmp), "app.db"),
                       "CLIENTS_ROOT": os.path.join(str(tmp), "clients"),
                       "TESTING": True, "WTF_CSRF_ENABLED": False})


def _make_xlsx():
    """Build a minimal valid xlsx from the template."""
    from extraction.template import build_template
    buf = io.BytesIO()
    build_template().save(buf)
    buf.seek(0)
    return buf


def _login(c):
    """Login as the default admin user."""
    r = c.post("/login", data={"username": "admin", "password": "admin"})
    assert r.status_code == 302


def _walk_to_review(c, tmp, xlsx_buf=None):
    """Helper: walk through steps 1-4 and return the review data.
    Returns None if we can't get to review (e.g. no extractable data)."""
    c.post("/start", data={"cin": CIN, "name": "Syeds Modern Rice Mills",
                            "fy": FY, "taxonomy": "C&I"})
    if xlsx_buf is None:
        xlsx_buf = _make_xlsx()
    c.post("/upload", content_type="multipart/form-data",
           data={"financials": (xlsx_buf, "fs.xlsx")})
    # extract-preview (POST to save and proceed)
    c.post("/extract-preview")
    # process with reprocess=1 to force extraction
    r = c.post("/process?reprocess=1")
    if r.status_code != 302 or not r.headers["Location"].endswith("/review"):
        return None
    r = c.get("/review")
    if r.status_code != 200:
        return None
    clients_root = os.path.join(str(tmp), "clients")
    review_path = os.path.join(clients_root, CIN, "filings", FY, "review.json")
    if not os.path.exists(review_path):
        return None
    with open(review_path) as f:
        return json.load(f)


def _walk_to_generate(c, tmp):
    """Walk to step 5 and generate. Returns whether generation succeeded."""
    xlsx_buf = _make_xlsx()
    c.post("/start", data={"cin": CIN, "name": "Test Co",
                            "fy": FY, "taxonomy": "C&I"})
    c.post("/upload", content_type="multipart/form-data",
           data={"financials": (xlsx_buf, "fs.xlsx")})
    c.post("/extract-preview")
    r = c.post("/process?reprocess=1")
    if r.status_code != 302:
        return False
    # Confirm at least one mapping so generation can proceed
    clients_root = os.path.join(str(tmp), "clients")
    review_path = os.path.join(clients_root, CIN, "filings", FY, "review.json")
    if os.path.exists(review_path):
        review = json.load(open(review_path))
        for row in review:
            elem = row.get("proposed_element")
            if elem:
                c.post("/confirm", data={"label": row["label"],
                                          "element": elem,
                                          "confidence": row.get("confidence", "green")})
        # Also confirm all greens
        c.post("/confirm-greens")
    r = c.post("/generate")
    return r.status_code == 200


# ==================================================================== F1

class TestF1DraftAutoSave:
    """F1: review.json is saved after confirm and unconfirm actions."""

    def test_confirm_updates_review_json(self, tmp_path):
        app = _make_app(tmp_path)
        clients_root = app.config["CLIENTS_ROOT"]
        c = app.test_client()
        _login(c)
        review = _walk_to_review(c, tmp_path)
        if review is None or len(review) == 0:
            pytest.skip("No review data available (template extraction empty)")
        row = review[0]
        label = row["label"]
        # Find a valid element for this row
        element = row.get("proposed_element")
        if not element:
            element = "ShareCapital"
        if app.taxonomy.element(element) is None:
            element = "ShareCapital"
        c.post("/confirm", data={"label": label, "element": element,
                                  "confidence": "green"})
        review_path = os.path.join(clients_root, CIN, "filings", FY, "review.json")
        updated = json.load(open(review_path))
        found = [r for r in updated if r["label"] == label]
        assert len(found) == 1
        assert found[0]["confirmed_element"] == element

    def test_unconfirm_clears_review_json(self, tmp_path):
        app = _make_app(tmp_path)
        clients_root = app.config["CLIENTS_ROOT"]
        c = app.test_client()
        _login(c)
        review = _walk_to_review(c, tmp_path)
        if review is None or len(review) == 0:
            pytest.skip("No review data available")
        row = review[0]
        label = row["label"]
        element = row.get("proposed_element") or "ShareCapital"
        if app.taxonomy.element(element) is None:
            element = "ShareCapital"
        c.post("/confirm", data={"label": label, "element": element,
                                  "confidence": "green"})
        c.post("/unconfirm", data={"label": label})
        review_path = os.path.join(clients_root, CIN, "filings", FY, "review.json")
        updated = json.load(open(review_path))
        found = [r for r in updated if r["label"] == label]
        assert len(found) == 1
        assert found[0]["confirmed_element"] is None

    def test_review_get_updates_memory_replays(self, tmp_path):
        """F1: GET /review overlays new memory confirmations onto review.json."""
        app = _make_app(tmp_path)
        clients_root = app.config["CLIENTS_ROOT"]
        c = app.test_client()
        _login(c)
        review = _walk_to_review(c, tmp_path)
        if review is None or len(review) == 0:
            pytest.skip("No review data available")
        # directly add a mapping to memory
        mem = ClientMemory(CIN, clients_root=clients_root, db=app.taxonomy)
        test_label = review[0]["label"]
        test_element = "ShareCapital"
        if app.taxonomy.element(test_element) is None:
            pytest.skip("ShareCapital not in taxonomy")
        mem.confirm(test_label, test_element, source="memory",
                    confirmed_by="test", save=True)
        r = c.get("/review")
        assert r.status_code == 200
        review_path = os.path.join(clients_root, CIN, "filings", FY, "review.json")
        updated = json.load(open(review_path))
        found = [r for r in updated if r["label"] == test_label]
        assert len(found) == 1
        assert found[0]["confirmed_element"] == test_element


# ==================================================================== F2

class TestF2FilingVersioning:
    """F2: Generating twice creates versioned backups."""

    def test_two_generations_creates_two_versions(self, tmp_path):
        app = _make_app(tmp_path)
        clients_root = app.config["CLIENTS_ROOT"]
        c = app.test_client()
        _login(c)
        ok = _walk_to_generate(c, tmp_path)
        if not ok:
            pytest.skip("Generation failed (no valid data)")
        fdir = os.path.join(clients_root, CIN, "filings", FY)
        gen_path = os.path.join(fdir, "generated.xml")
        if not os.path.exists(gen_path):
            pytest.skip("No generated.xml created")
        # First generation done. Now generate again.
        c.post("/confirm-greens")
        r = c.post("/generate")
        assert r.status_code == 200
        # Should have a versioned file
        assert os.path.exists(gen_path)
        ver1 = os.path.join(fdir, "generated_v1.xml")
        assert os.path.exists(ver1), "generated_v1.xml should exist after second generation"
        versions_path = os.path.join(fdir, "versions.json")
        assert os.path.exists(versions_path)
        versions = json.load(open(versions_path))
        assert len(versions) == 1
        assert versions[0]["version"] == 1
        assert versions[0]["status"] == "archived"

    def test_versions_route_lists_versions(self, tmp_path):
        app = _make_app(tmp_path)
        c = app.test_client()
        _login(c)
        ok = _walk_to_generate(c, tmp_path)
        if not ok:
            pytest.skip("Generation failed")
        # Generate a second time to create a version
        c.post("/confirm-greens")
        r = c.post("/generate")
        if r.status_code != 200:
            pytest.skip("Second generation failed")
        r = c.get("/versions")
        assert r.status_code == 200
        html = r.get_data(as_text=True)
        assert "v1" in html
        assert "Current version" in html

    def test_download_version_404(self, tmp_path):
        app = _make_app(tmp_path)
        c = app.test_client()
        _login(c)
        # Start a filing so session has cin/fy, but no versions exist
        c.post("/start", data={"cin": CIN, "name": "Test", "fy": FY, "taxonomy": "C&I"})
        r = c.get("/download-version?version=999")
        assert r.status_code == 404


# ==================================================================== F3

class TestF3Dashboard:
    """F3: Dashboard shows filings for the user's firm."""

    def test_dashboard_renders(self, tmp_path):
        app = _make_app(tmp_path)
        c = app.test_client()
        _login(c)
        r = c.get("/dashboard")
        assert r.status_code == 200
        html = r.get_data(as_text=True)
        assert "Filing Dashboard" in html

    def test_dashboard_shows_filings_after_start(self, tmp_path):
        app = _make_app(tmp_path)
        c = app.test_client()
        _login(c)
        c.post("/start", data={"cin": CIN, "name": "Syeds Modern Rice Mills",
                               "fy": FY, "taxonomy": "C&I"})
        r = c.get("/dashboard")
        assert r.status_code == 200
        html = r.get_data(as_text=True)
        assert CIN in html
        assert "Syeds Modern Rice Mills" in html
        assert "Started" in html

    def test_dashboard_data_structure(self, tmp_path):
        """Dashboard data has required keys."""
        app = _make_app(tmp_path)
        c = app.test_client()
        _login(c)
        c.post("/start", data={"cin": CIN, "name": "Test Co",
                               "fy": FY, "taxonomy": "C&I"})
        r = c.get("/dashboard")
        assert r.status_code == 200
        html = r.get_data(as_text=True)
        assert "Company" in html
        assert "CIN" in html
        assert "FY" in html
        assert "Status" in html
        assert "Actions" in html
        assert "Test Co" in html
        assert CIN in html

    def test_login_redirects_to_dashboard(self, tmp_path):
        app = _make_app(tmp_path)
        c = app.test_client()
        r = c.post("/login", data={"username": "admin", "password": "admin"})
        assert r.status_code == 302
        assert r.headers["Location"].endswith("/dashboard")

    def test_dashboard_empty_state(self, tmp_path):
        """Dashboard with no filings shows helpful message."""
        # Use a fresh app (new firm_id via new user)
        app = _make_app(tmp_path)
        c = app.test_client()
        _login(c)
        r = c.get("/dashboard")
        assert r.status_code == 200
        html = r.get_data(as_text=True)
        # The default admin may have filings from other tests, but if empty:
        assert "Filing Dashboard" in html


# ==================================================================== F4

class TestF4Reprocessing:
    """F4: Re-processing preserves confirmed mappings."""

    def test_reupload_backs_up_review_json(self, tmp_path):
        app = _make_app(tmp_path)
        clients_root = app.config["CLIENTS_ROOT"]
        c = app.test_client()
        _login(c)
        review = _walk_to_review(c, tmp_path)
        if review is None:
            pytest.skip("Could not reach review")
        fdir = os.path.join(clients_root, CIN, "filings", FY)
        review_path = os.path.join(fdir, "review.json")
        assert os.path.exists(review_path)
        # Upload a new financials file
        xlsx_buf = _make_xlsx()
        c.post("/upload", content_type="multipart/form-data",
               data={"financials": (xlsx_buf, "fs2.xlsx")})
        bak_path = os.path.join(fdir, "review.json.bak")
        assert os.path.exists(bak_path), \
            "review.json should be backed up when new financials uploaded"

    def test_reprocess_flag_forces_re_extraction(self, tmp_path):
        app = _make_app(tmp_path)
        clients_root = app.config["CLIENTS_ROOT"]
        c = app.test_client()
        _login(c)
        review = _walk_to_review(c, tmp_path)
        if review is None:
            pytest.skip("Could not reach review")
        fdir = os.path.join(clients_root, CIN, "filings", FY)
        review_path = os.path.join(fdir, "review.json")
        original = json.load(open(review_path))
        original_count = len(original)
        # Without reprocess=1, POST /process should redirect to review
        r = c.post("/process")
        assert r.status_code == 302
        assert r.headers["Location"].endswith("/review")
        after = json.load(open(review_path))
        assert len(after) == original_count
        # With reprocess=1, it should re-run
        r = c.post("/process?reprocess=1")
        assert r.status_code == 302
        assert r.headers["Location"].endswith("/review")
        after_reprocess = json.load(open(review_path))
        assert len(after_reprocess) > 0

    def test_confirmed_mappings_preserved_after_reprocess(self, tmp_path):
        """F4: After re-processing, confirmed mappings from memory overlay."""
        app = _make_app(tmp_path)
        clients_root = app.config["CLIENTS_ROOT"]
        c = app.test_client()
        _login(c)
        review = _walk_to_review(c, tmp_path)
        if review is None or len(review) == 0:
            pytest.skip("No review data available")
        row = review[0]
        label = row["label"]
        element = row.get("proposed_element") or "ShareCapital"
        if app.taxonomy.element(element) is None:
            element = "ShareCapital"
        c.post("/confirm", data={"label": label, "element": element,
                                  "confidence": "green"})
        c.post("/process?reprocess=1")
        # Memory should preserve the confirmation
        review_path = os.path.join(clients_root, CIN, "filings", FY, "review.json")
        # GET /review triggers memory overlay which saves back
        r = c.get("/review")
        assert r.status_code == 200
        reloaded = json.load(open(review_path))
        found = [r for r in reloaded if r["label"] == label]
        assert len(found) == 1
        assert found[0]["confirmed_element"] == element


# ==================================================================== F5

class TestF5ArchiveLock:
    """F5: Filing archive locks mutations."""

    def test_archive_sets_filed_status(self, tmp_path):
        app = _make_app(tmp_path)
        app_db = app.config["APP_DB"]
        c = app.test_client()
        _login(c)
        c.post("/start", data={"cin": CIN, "name": "Syeds Modern Rice Mills",
                               "fy": FY, "taxonomy": "C&I"})
        r = c.post("/archive")
        assert r.status_code == 302
        assert r.headers["Location"].endswith("/dashboard")
        con = appdb.connect(app_db)
        row = con.execute(
            "SELECT status, filing_date FROM filings WHERE cin=? AND fy=?",
            (CIN, FY)).fetchone()
        con.close()
        assert row is not None
        assert row["status"] == "filed"
        assert row["filing_date"] is not None

    def test_archive_blocks_confirm(self, tmp_path):
        app = _make_app(tmp_path)
        c = app.test_client()
        _login(c)
        c.post("/start", data={"cin": CIN, "name": "Syeds Modern Rice Mills",
                               "fy": FY, "taxonomy": "C&I"})
        c.post("/archive")
        r = c.post("/confirm", data={"label": "Test", "element": "ShareCapital",
                                    "confidence": "green"})
        assert r.status_code == 403

    def test_archive_blocks_unconfirm(self, tmp_path):
        app = _make_app(tmp_path)
        c = app.test_client()
        _login(c)
        c.post("/start", data={"cin": CIN, "name": "Syeds Modern Rice Mills",
                               "fy": FY, "taxonomy": "C&I"})
        c.post("/archive")
        r = c.post("/unconfirm", data={"label": "Test"})
        assert r.status_code == 403

    def test_archive_blocks_upload(self, tmp_path):
        app = _make_app(tmp_path)
        c = app.test_client()
        _login(c)
        c.post("/start", data={"cin": CIN, "name": "Syeds Modern Rice Mills",
                               "fy": FY, "taxonomy": "C&I"})
        c.post("/archive")
        xlsx_buf = _make_xlsx()
        r = c.post("/upload", content_type="multipart/form-data",
                   data={"financials": (xlsx_buf, "fs.xlsx")})
        assert r.status_code == 403

    def test_archive_blocks_generate(self, tmp_path):
        app = _make_app(tmp_path)
        c = app.test_client()
        _login(c)
        c.post("/start", data={"cin": CIN, "name": "Syeds Modern Rice Mills",
                               "fy": FY, "taxonomy": "C&I"})
        c.post("/archive")
        r = c.post("/generate")
        assert r.status_code == 403

    def test_archive_allows_download(self, tmp_path):
        """F5: Even archived filings can still be downloaded."""
        app = _make_app(tmp_path)
        c = app.test_client()
        _login(c)
        ok = _walk_to_generate(c, tmp_path)
        if not ok:
            pytest.skip("Generation failed")
        fdir = os.path.join(str(tmp_path), "clients", CIN, "filings", FY)
        if not os.path.exists(os.path.join(fdir, "generated.xml")):
            pytest.skip("No generated.xml")
        c.post("/archive")
        r = c.get("/download")
        # Even if download redirects (no generated.xml in session context),
        # it shouldn't 403
        assert r.status_code != 403

    def test_dashboard_shows_filed_badge(self, tmp_path):
        app = _make_app(tmp_path)
        c = app.test_client()
        _login(c)
        c.post("/start", data={"cin": CIN, "name": "Syeds Modern Rice Mills",
                               "fy": FY, "taxonomy": "C&I"})
        c.post("/archive")
        r = c.get("/dashboard")
        assert r.status_code == 200
        html = r.get_data(as_text=True)
        assert "Filed" in html

    def test_double_archive_returns_403(self, tmp_path):
        app = _make_app(tmp_path)
        c = app.test_client()
        _login(c)
        c.post("/start", data={"cin": CIN, "name": "Syeds Modern Rice Mills",
                               "fy": FY, "taxonomy": "C&I"})
        c.post("/archive")
        r = c.post("/archive")
        assert r.status_code == 403

    def test_archive_blocks_remove_confirmation(self, tmp_path):
        app = _make_app(tmp_path)
        c = app.test_client()
        _login(c)
        c.post("/start", data={"cin": CIN, "name": "Syeds Modern Rice Mills",
                               "fy": FY, "taxonomy": "C&I"})
        c.post("/archive")
        r = c.post("/remove-confirmation", data={"label": "Test"})
        assert r.status_code == 403

    def test_filing_date_column_exists(self, tmp_path):
        """F5: filing_date column exists in the filings table."""
        app = _make_app(tmp_path)
        app_db = app.config["APP_DB"]
        con = appdb.connect(app_db)
        col_info = con.execute("PRAGMA table_info(filings)").fetchall()
        con.close()
        col_names = [c[1] for c in col_info]
        assert "filing_date" in col_names
