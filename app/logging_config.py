"""Structured error logging configuration for the XBRL CS Filing Tool.

Provides RotatingFileHandler for app.log and stderr forwarding for
ERROR-and-above, plus a request-logging middleware.
"""

import os
import sys
import time
import logging
from logging.handlers import RotatingFileHandler

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOG_DIR = os.path.join(REPO_ROOT, "logs")
LOG_FILE = os.path.join(LOG_DIR, "app.log")

# Format: 2025-01-15T10:30:45Z [ERROR] app.routes: message here
LOG_FORMAT = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
LOG_DATE_FORMAT = "%Y-%m-%dT%H:%M:%S"


class _StderrFilter(logging.Filter):
    """Only allows ERROR and above through."""
    def filter(self, record: logging.LogRecord) -> bool:
        return record.levelno >= logging.ERROR


def setup_logging(app):
    """Configure application logging with rotating file handler and stderr.

    Args:
        app: The Flask application instance.
    """
    os.makedirs(LOG_DIR, exist_ok=True)

    formatter = logging.Formatter(LOG_FORMAT, datefmt=LOG_DATE_FORMAT)

    # Root application logger
    app_logger = logging.getLogger("app")
    app_logger.setLevel(logging.INFO)

    # Rotating file handler: 10 MB max, keep 5 backups
    file_handler = RotatingFileHandler(
        LOG_FILE,
        maxBytes=10 * 1024 * 1024,  # 10 MB
        backupCount=5,
        encoding="utf-8",
    )
    file_handler.setLevel(logging.INFO)
    file_handler.setFormatter(formatter)
    app_logger.addHandler(file_handler)

    # Stderr handler: ERROR and above only
    stderr_handler = logging.StreamHandler(sys.stderr)
    stderr_handler.setLevel(logging.ERROR)
    stderr_handler.setFormatter(formatter)
    stderr_handler.addFilter(_StderrFilter())
    app_logger.addHandler(stderr_handler)

    # Also configure werkzeug access logs to the same file
    werkzeug = logging.getLogger("werkzeug")
    werkzeug.setLevel(logging.WARNING)
    werkzeug.addHandler(file_handler)

    app_logger.info("Logging configured: file=%s, stderr=ERROR+", LOG_FILE)

    # Register request-logging middleware
    @app.before_request
    def _log_request_start():
        import flask
        flask.g._request_start = time.monotonic()

    @app.after_request
    def _log_request_end(response):
        import flask
        start = flask.g.get("_request_start", time.monotonic())
        duration_ms = round((time.monotonic() - start) * 1000, 1)

        # Get user_id if authenticated
        user_id = None
        try:
            from flask_login import current_user
            if current_user and current_user.is_authenticated:
                user_id = current_user.id
        except Exception:
            pass

        app_logger.info(
            "%s %s %s %sms user=%s",
            flask.request.method,
            flask.request.path,
            response.status_code,
            duration_ms,
            user_id,
        )
        return response

    return app_logger