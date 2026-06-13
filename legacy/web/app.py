import os
from flask import Flask
from .config import config_by_name
from .extensions import db, migrate, login_manager, csrf


def create_app(config_name=None):
    if config_name is None:
        config_name = os.environ.get("FLASK_ENV", "development")

    app = Flask(__name__, static_folder="static", template_folder="templates")
    app.config.from_object(config_by_name[config_name])

    # Ensure upload directories exist
    upload_folder = app.config["UPLOAD_FOLDER"]
    for sub in ["excel", "docx", "output", "config"]:
        (upload_folder / sub).mkdir(parents=True, exist_ok=True)

    # Init extensions
    db.init_app(app)
    migrate.init_app(app, db)
    login_manager.init_app(app)
    csrf.init_app(app)

    # Register blueprints
    from .routes.auth import auth_bp
    from .routes.dashboard import dashboard_bp
    from .routes.wizard import wizard_bp

    app.register_blueprint(auth_bp)
    app.register_blueprint(dashboard_bp)
    app.register_blueprint(wizard_bp)

    # Create tables for dev (use migrations in prod)
    with app.app_context():
        from . import models  # noqa: F401
        db.create_all()

    return app
