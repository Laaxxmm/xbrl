"""
Flask wizard (Phase 6) — six-step CS filing flow over the real pipeline.

create_app() wires a TaxonomyDB (read-only, shared) and the app DB, and
registers the wizard blueprint. Routes are imported lazily so the package
imports cleanly for service-layer tests that don't need a running server.
"""

import os

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TAXONOMY_DB = os.path.join(REPO_ROOT, "data", "taxonomy.db")


def create_app(config=None):
    from flask import Flask
    from taxonomy_index.query import TaxonomyDB
    from app import db as appdb

    # load secrets (ANTHROPIC_API_KEY, FLASK_SECRET_KEY) from .env at the repo
    # root if present — without overriding anything already in the environment
    try:
        from dotenv import load_dotenv
        load_dotenv(os.path.join(REPO_ROOT, ".env"))
    except ImportError:
        pass

    import secrets as _secrets
    app = Flask(__name__)
    app.config.update(
        # fall back to a random per-boot key (sessions reset on restart but
        # are never forgeable) rather than a fixed, guessable string
        SECRET_KEY=os.environ.get("FLASK_SECRET_KEY") or _secrets.token_hex(32),
        APP_DB=os.path.join(REPO_ROOT, "data", "app.db"),
        TAXONOMY_DB=TAXONOMY_DB,
        CLIENTS_ROOT=os.path.join(REPO_ROOT, "data", "clients"),
        MAX_CONTENT_LENGTH=64 * 1024 * 1024,        # 64 MB uploads
        # a local tool: answer only to localhost (a DNS-rebinding page can't
        # drive it), and keep the session cookie off cross-site requests
        TRUSTED_HOSTS=os.environ.get("XBRL_TRUSTED_HOSTS",
                                     "localhost,127.0.0.1").split(","),
        SESSION_COOKIE_SAMESITE="Lax",
        # optional shared password for any non-local deployment; unset means
        # the single-user localhost tool behaves exactly as before
        ACCESS_PASSWORD=os.environ.get("XBRL_ACCESS_PASSWORD", ""),
    )
    if config:
        app.config.update(config)

    from flask import request, abort, session, redirect, url_for
    from urllib.parse import urlsplit

    @app.before_request
    def _require_access():
        """Optional shared-password gate (XBRL_ACCESS_PASSWORD). Unset = the
        local single-user tool, unchanged. Every wizard page is gated; only
        the login form and static assets are reachable without it."""
        password = app.config.get("ACCESS_PASSWORD")
        if not password:
            return None
        if request.routing_exception is not None:
            return None          # an untrusted host or unknown path: Flask answers 400/404
        if request.endpoint in ("wizard.login", "static"):
            return None
        if session.get("authed") is True:
            return None
        return redirect(url_for("wizard.login", next=request.path))

    @app.before_request
    def _same_origin_writes():
        """CSRF guard: a browser always names the page a form was posted
        from; refuse writes posted from any other site."""
        if request.method in ("POST", "PUT", "PATCH", "DELETE"):
            src = request.headers.get("Origin") or request.headers.get("Referer")
            if src and urlsplit(src).netloc != request.host:
                abort(403)

    # client data at rest is owner-only: every file this process creates
    # (uploads, review rows, XML, app.db), and the existing client folder
    os.umask(0o077)
    for path, mode in ((app.config["CLIENTS_ROOT"], 0o700), (app.config["APP_DB"], 0o600)):
        if os.path.exists(path):
            os.chmod(path, mode)

    @app.template_filter("amount")
    def _amount(value):
        """Readable amounts for screen display: 51000000 -> 51,000,000 and
        41014809.58966312 -> 41,014,809.59. Non-numeric text is untouched;
        the underlying figure is never changed."""
        if value in (None, ""):
            return ""
        try:
            from decimal import Decimal, InvalidOperation
            d = Decimal(str(value).replace(",", "").strip())
            if not d.is_finite():
                return value
            if d == d.to_integral_value():
                return f"{d:,.0f}"
            return f"{d:,.2f}"
        except (InvalidOperation, ValueError, TypeError):
            return value

    # one read-only taxonomy connection shared across worker threads
    app.taxonomy = TaxonomyDB(app.config["TAXONOMY_DB"], check_same_thread=False)
    con = appdb.connect(app.config["APP_DB"])
    appdb.init_db(con)
    con.close()

    from app.routes import bp
    app.register_blueprint(bp)
    # screens that live in their own module (compare with a filed XML, the
    # CS's questions page): registered when present
    import importlib
    import importlib.util
    for name in ("routes_compare", "routes_questions"):
        if importlib.util.find_spec(f"app.{name}") is not None:
            app.register_blueprint(importlib.import_module(f"app.{name}").bp)
    return app
