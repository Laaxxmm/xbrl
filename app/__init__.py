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
    )
    if config:
        app.config.update(config)

    # one read-only taxonomy connection shared across worker threads
    app.taxonomy = TaxonomyDB(app.config["TAXONOMY_DB"], check_same_thread=False)
    con = appdb.connect(app.config["APP_DB"])
    appdb.init_db(con)
    con.close()

    from app.routes import bp
    app.register_blueprint(bp)
    return app
