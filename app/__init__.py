import os
import logging
import secrets as _secrets
from datetime import timedelta

from flask_limiter import Limiter
from flask_limiter.util import get_remote_address

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TAXONOMY_DB = os.path.join(REPO_ROOT, "data", "taxonomy.db")
log = logging.getLogger(__name__)

__version__ = "1.0.0"

# G7: Module-level limiter so blueprints can use it at import time
limiter = Limiter(
    key_func=get_remote_address,
    storage_uri="memory://",
    default_limits=["200 per minute"],
)


def create_app(config=None):
    from flask import Flask, jsonify
    from flask_login import LoginManager
    from flask_bcrypt import Bcrypt
    from taxonomy_index.query import TaxonomyDB
    from app import db as appdb

    # load secrets (ANTHROPIC_API_KEY, FLASK_SECRET_KEY) from .env at the repo
    # root if present — without overriding anything already in the environment
    try:
        from dotenv import load_dotenv
        load_dotenv(os.path.join(REPO_ROOT, ".env"))
    except ImportError:
        pass

    app = Flask(__name__)

    # --- SECRET_KEY handling (A5) ---
    secret_key = os.environ.get("FLASK_SECRET_KEY", "dev-only-not-for-prod")
    is_dev = os.environ.get("FLASK_ENV", "").lower() == "development" or config is not None and config.get("TESTING")
    if secret_key == "dev-only-not-for-prod":
        if is_dev:
            log.warning("SECRET_KEY is the dev default. Set FLASK_SECRET_KEY in .env "
                         "before deploying to production.")
        else:
            log.warning("SECRET_KEY is the dev default in a non-development environment. "
                         "Generating a random key and writing to .env.")
            secret_key = _secrets.token_hex(32)
            os.environ["FLASK_SECRET_KEY"] = secret_key
            env_path = os.path.join(REPO_ROOT, ".env")
            try:
                with open(env_path, "a") as f:
                    f.write(f"\nFLASK_SECRET_KEY={secret_key}\n")
            except OSError:
                pass

    app.config.update(
        SECRET_KEY=secret_key,
        APP_DB=os.path.join(REPO_ROOT, "data", "app.db"),
        TAXONOMY_DB=TAXONOMY_DB,
        CLIENTS_ROOT=os.path.join(REPO_ROOT, "data", "clients"),
        MAX_CONTENT_LENGTH=64 * 1024 * 1024,        # 64 MB uploads
        # A2: session cookie hardening + 8-hour lifetime
        SESSION_COOKIE_NAME="xbrl_session",
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SECURE=False,       # set True behind HTTPS proxy in production
        SESSION_COOKIE_SAMESITE="Lax",
        PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
    )
    if config:
        app.config.update(config)

    # A1: Flask-Login + Bcrypt
    login_manager = LoginManager()
    login_manager.login_view = "auth.login"
    login_manager.init_app(app)
    bcrypt = Bcrypt(app)
    app.bcrypt = bcrypt

    @login_manager.user_loader
    def load_user(user_id):
        from app.auth import User
        con = appdb.connect(app.config["APP_DB"])
        user_dict = appdb.get_user_by_id(con, int(user_id))
        con.close()
        if user_dict is None:
            return None
        return User(user_dict)

    # A6: friendly error pages
    @app.errorhandler(413)
    def request_entity_too_large(e):
        return ("File too large. Maximum upload size is 64 MB. "
                "Please reduce the file size and try again."), 413

    # G7: Init rate limiter with app
    limiter.init_app(app)
    app.limiter = limiter

    # G7: Custom 429 JSON error response
    @app.errorhandler(429)
    def rate_limit_exceeded(e):
        return jsonify({
            "error": "Rate limit exceeded",
            "message": str(e.description),
        }), 429

    # G3: Structured logging
    from app.logging_config import setup_logging
    setup_logging(app)

    # A1: default admin user creation if no users exist
    con = appdb.connect(app.config["APP_DB"])
    appdb.init_db(con)
    user_count = con.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    if user_count == 0:
        import bcrypt
        admin_pw = bcrypt.hashpw(b"admin", bcrypt.gensalt()).decode("utf-8")
        try:
            appdb.create_user(con, "admin", "admin@local", admin_pw, "Default Firm")
            log.info("Created default admin user (username: admin, password: admin). "
                     "Change this password immediately after first login.")
        except Exception as exc:
            log.error("Failed to create default admin user: %s", exc)
    con.close()

    # one read-only taxonomy connection shared across worker threads
    app.taxonomy = TaxonomyDB(app.config["TAXONOMY_DB"], check_same_thread=False)

    from app.routes import bp as wizard_bp
    app.register_blueprint(wizard_bp)

    from app.auth_routes import bp as auth_bp
    app.register_blueprint(auth_bp)

    return app
