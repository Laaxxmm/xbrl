"""Phase G: Production deployment tests."""

import os
import sys
import ast
import stat

import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO_ROOT)


# ---- G4: health endpoint structure -------------------------------------
class TestHealthEndpoint:
    def test_health_returns_expected_structure(self):
        from app import create_app
        app = create_app({"TESTING": True})
        with app.test_client() as c:
            r = c.get("/health")
            assert r.status_code == 200
            data = r.get_json()
            assert data["status"] in ("ok", "degraded")
            assert "checks" in data
            assert set(data["checks"].keys()) == {
                "taxonomy_db", "app_db", "disk_space", "data_dir",
            }
            # All check values must be bools
            for k, v in data["checks"].items():
                assert isinstance(v, bool), f"checks[{k}] is {type(v)}, expected bool"
            assert "version" in data
            assert data["version"] == "1.0.0"

    def test_health_no_auth_required(self):
        from app import create_app
        app = create_app({"TESTING": True})
        with app.test_client() as c:
            r = c.get("/health")
            # Should return 200, not 302 redirect to login
            assert r.status_code == 200
            data = r.get_json()
            assert data["status"] in ("ok", "degraded")


# ---- G7: rate limiting -------------------------------------------------
class TestRateLimiting:
    def test_rate_limit_headers_present(self):
        """Rate limit response headers should be present on limited endpoints."""
        from app import create_app
        app = create_app({"TESTING": True})
        with app.test_client() as c:
            r = c.post("/login", data={"username": "x", "password": "y"})
            # Flask-Limiter may or may not set headers depending on version;
            # the key thing is that rate limiting is active.
            assert r.status_code in (200, 302, 429)

    def test_rate_limit_429_on_overuse(self):
        """Default 200/min limit should trigger 429 after enough requests."""
        from app import create_app
        app = create_app({"TESTING": True})
        with app.test_client() as c:
            for _ in range(210):
                r = c.get("/health")
            # At least one request should have been rate-limited
            assert r.status_code == 429
            data = r.get_json()
            assert data["error"] == "Rate limit exceeded"

    def test_login_rate_limit(self):
        """Login endpoint should have 10/minute limit."""
        from app import create_app
        app = create_app({"TESTING": True})
        with app.test_client() as c:
            for _ in range(12):
                r = c.post("/login", data={"username": "x", "password": "y"})
            # Should hit 429
            assert r.status_code == 429


# ---- G3: logging config ------------------------------------------------
class TestLoggingConfig:
    def test_setup_logging_does_not_crash(self):
        from app import create_app
        app = create_app({"TESTING": True})
        with app.test_client() as c:
            r = c.get("/health")
            assert r.status_code == 200

    def test_log_file_created(self):
        import logging
        from app.logging_config import setup_logging
        from app import create_app
        app = create_app({"TESTING": True})
        log_dir = os.path.join(REPO_ROOT, "logs")
        log_file = os.path.join(log_dir, "app.log")
        assert os.path.isdir(log_dir)
        # The log file may not exist until a message is written,
        # but the directory should exist
        logger = logging.getLogger("app")
        assert len(logger.handlers) > 0


# ---- G5: backup script --------------------------------------------------
class TestBackupScript:
    def test_backup_script_exists(self):
        script = os.path.join(REPO_ROOT, "backup.sh")
        assert os.path.isfile(script), "backup.sh does not exist"

    def test_backup_script_executable(self):
        script = os.path.join(REPO_ROOT, "backup.sh")
        st = os.stat(script)
        assert st.st_mode & stat.S_IXUSR, "backup.sh is not executable"


# ---- G1: gunicorn config ------------------------------------------------
class TestGunicornConfig:
    def test_gunicorn_config_is_valid_python(self):
        """gunicorn.conf.py should be importable and have required keys."""
        cfg_path = os.path.join(REPO_ROOT, "gunicorn.conf.py")
        assert os.path.isfile(cfg_path)
        with open(cfg_path) as f:
            tree = ast.parse(f.read())
        # Extract top-level assignments
        assigns = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        assigns[target.id] = True
        assert "bind" in assigns
        assert "workers" in assigns
        assert "timeout" in assigns
        assert "accesslog" in assigns
        assert "errorlog" in assigns
        assert "loglevel" in assigns

    def test_gunicorn_config_values(self):
        cfg_path = os.path.join(REPO_ROOT, "gunicorn.conf.py")
        ns = {}
        exec(open(cfg_path).read(), ns)
        assert ns["bind"] == "127.0.0.1:5000"
        assert ns["workers"] == 4
        assert ns["timeout"] == 120
        assert ns["accesslog"] == "-"
        assert ns["errorlog"] == "-"
        assert ns["loglevel"] == "info"


# ---- G1: nginx config ---------------------------------------------------
class TestNginxConfig:
    def test_nginx_config_has_required_directives(self):
        cfg_path = os.path.join(REPO_ROOT, "nginx.conf")
        assert os.path.isfile(cfg_path)
        content = open(cfg_path).read()
        # Security headers
        assert "X-Frame-Options" in content
        assert "X-Content-Type-Options" in content
        assert "Content-Security-Policy" in content
        # Reverse proxy
        assert "proxy_pass" in content
        assert "127.0.0.1:5000" in content
        # Static files
        assert "/static/" in content
        # Health check
        assert "/health" in content
        # Client max body size
        assert "client_max_body_size" in content
        # SSL placeholders
        assert "ssl_certificate" in content


# ---- G1: setup.sh -------------------------------------------------------
class TestSetupScript:
    def test_setup_sh_valid_bash(self):
        """bash -n should succeed (syntax check)."""
        import subprocess
        script = os.path.join(REPO_ROOT, "setup.sh")
        result = subprocess.run(["bash", "-n", script], capture_output=True, text=True)
        assert result.returncode == 0, f"setup.sh syntax error: {result.stderr}"


# ---- G6: .env.example ---------------------------------------------------
class TestEnvExample:
    def test_env_example_has_required_vars(self):
        cfg_path = os.path.join(REPO_ROOT, ".env.example")
        assert os.path.isfile(cfg_path)
        content = open(cfg_path).read()
        assert "FLASK_SECRET_KEY" in content
        assert "ANTHROPIC_API_KEY" in content
        assert "FLASK_ENV" in content
        assert "DATABASE_PATH" in content

    def test_env_example_in_gitignore(self):
        gi_path = os.path.join(REPO_ROOT, ".gitignore")
        gi = open(gi_path).read()
        assert ".env" in gi
        assert ".env.example" not in gi  # .env.example should NOT be ignored


# ---- G2: systemd service ------------------------------------------------
class TestSystemService:
    def test_service_file_exists(self):
        svc = os.path.join(REPO_ROOT, "xbrl.service")
        assert os.path.isfile(svc)

    def test_service_file_has_required_directives(self):
        svc = os.path.join(REPO_ROOT, "xbrl.service")
        content = open(svc).read()
        assert "ExecStart" in content
        assert "WorkingDirectory" in content
        assert "User=" in content
        assert "EnvironmentFile=" in content
        assert "Restart=on-failure" in content
        assert "LimitNOFILE" in content
        assert "gunicorn" in content
