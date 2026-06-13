# XBRL Generator Web UI - Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Build a Flask web app with a 5-step wizard that wraps the existing xbrl_generator to let users upload financials, configure company details, validate, and download XBRL XML.

**Architecture:** Flask backend with Jinja2+HTMX frontend, SQLAlchemy ORM with SQLite (dev)/PostgreSQL (prod), Tailwind CSS via CDN. The existing `xbrl_generator/` package is imported directly — no rewrites.

**Tech Stack:** Flask, Flask-SQLAlchemy, Flask-Migrate, Flask-Login, Flask-WTF, HTMX, Tailwind CSS CDN, SQLite/PostgreSQL.

**Design Doc:** `docs/plans/2026-03-19-web-ui-design.md`

---

## Task 1: Project Scaffolding & Dependencies

**Files:**
- Create: `web/__init__.py`
- Create: `web/app.py`
- Create: `web/config.py`
- Create: `web/extensions.py`
- Create: `run.py`
- Create: `.env`
- Create: `.gitignore`
- Modify: `requirements.txt`

**Step 1: Update requirements.txt**

Add web dependencies to the existing `requirements.txt`:

```
# Existing
lxml>=4.9.0
openpyxl>=3.1.0
pandas>=2.0.0
python-docx>=0.8.11
pyyaml>=6.0
pydantic>=2.0.0
python-dateutil>=2.8.0
click>=8.1.0
rich>=13.0.0
jsonschema>=4.17.0

# Web UI
flask>=3.0.0
flask-sqlalchemy>=3.1.0
flask-migrate>=4.0.0
flask-login>=0.6.3
flask-wtf>=1.2.0
python-dotenv>=1.0.0
gunicorn>=21.2.0
email-validator>=2.1.0
```

**Step 2: Create .env**

```
SECRET_KEY=dev-secret-key-change-in-production
DATABASE_URL=sqlite:///xbrl_app.db
UPLOAD_FOLDER=web/uploads
FLASK_ENV=development
FLASK_DEBUG=1
```

**Step 3: Create .gitignore**

```
__pycache__/
*.pyc
.env
*.db
web/uploads/
instance/
migrations/
.DS_Store
```

**Step 4: Create web/config.py**

```python
import os
from pathlib import Path

basedir = Path(__file__).resolve().parent.parent


class Config:
    SECRET_KEY = os.environ.get("SECRET_KEY", "dev-secret-key")
    SQLALCHEMY_DATABASE_URI = os.environ.get("DATABASE_URL", f"sqlite:///{basedir / 'xbrl_app.db'}")
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    UPLOAD_FOLDER = Path(os.environ.get("UPLOAD_FOLDER", basedir / "web" / "uploads"))
    MAX_CONTENT_LENGTH = 16 * 1024 * 1024  # 16MB max upload


class DevelopmentConfig(Config):
    DEBUG = True


class ProductionConfig(Config):
    DEBUG = False


config_by_name = {
    "development": DevelopmentConfig,
    "production": ProductionConfig,
}
```

**Step 5: Create web/extensions.py**

```python
from flask_sqlalchemy import SQLAlchemy
from flask_migrate import Migrate
from flask_login import LoginManager
from flask_wtf.csrf import CSRFProtect

db = SQLAlchemy()
migrate = Migrate()
login_manager = LoginManager()
csrf = CSRFProtect()

login_manager.login_view = "auth.login"
login_manager.login_message_category = "info"
```

**Step 6: Create web/__init__.py**

```python
```

**Step 7: Create web/app.py**

```python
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
```

**Step 8: Create run.py**

```python
from dotenv import load_dotenv
load_dotenv()

from web.app import create_app

app = create_app()

if __name__ == "__main__":
    app.run(debug=True, port=5000)
```

**Step 9: Create upload directories**

```bash
mkdir -p web/uploads/{excel,docx,output,config}
```

**Step 10: Install dependencies and verify app starts**

```bash
pip install -r requirements.txt
python run.py
```

Expected: Flask dev server starts on http://127.0.0.1:5000 (will 404 — no routes yet).

**Step 11: Commit**

```bash
git add requirements.txt .env .gitignore web/ run.py
git commit -m "feat: scaffold Flask web app with config, extensions, app factory"
```

---

## Task 2: Database Models

**Files:**
- Create: `web/models/__init__.py`
- Create: `web/models/user.py`
- Create: `web/models/company.py`
- Create: `web/models/filing.py`

**Step 1: Create web/models/user.py**

```python
import uuid
from datetime import datetime, timezone
from flask_login import UserMixin
from werkzeug.security import generate_password_hash, check_password_hash
from ..extensions import db, login_manager


class User(UserMixin, db.Model):
    __tablename__ = "users"

    id = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    email = db.Column(db.String(255), unique=True, nullable=False, index=True)
    password_hash = db.Column(db.String(255), nullable=False)
    name = db.Column(db.String(255), nullable=False)
    firm_name = db.Column(db.String(255), default="")
    phone = db.Column(db.String(20), default="")
    plan = db.Column(db.String(20), default="free")
    stripe_customer_id = db.Column(db.String(255), nullable=True)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))
    updated_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc),
                           onupdate=lambda: datetime.now(timezone.utc))

    companies = db.relationship("Company", backref="owner", lazy="dynamic",
                                cascade="all, delete-orphan")

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)


@login_manager.user_loader
def load_user(user_id):
    return User.query.get(user_id)
```

**Step 2: Create web/models/company.py**

```python
import uuid
from datetime import datetime, timezone
from ..extensions import db


class Company(db.Model):
    __tablename__ = "companies"

    id = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = db.Column(db.String(36), db.ForeignKey("users.id"), nullable=False, index=True)
    cin = db.Column(db.String(21), nullable=False)
    name = db.Column(db.String(255), nullable=False)
    config_json = db.Column(db.Text, nullable=False, default="{}")
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))
    updated_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc),
                           onupdate=lambda: datetime.now(timezone.utc))

    filings = db.relationship("Filing", backref="company", lazy="dynamic",
                              cascade="all, delete-orphan")

    __table_args__ = (
        db.UniqueConstraint("user_id", "cin", name="uq_user_cin"),
    )
```

**Step 3: Create web/models/filing.py**

```python
import uuid
from datetime import datetime, timezone
from ..extensions import db


class Filing(db.Model):
    __tablename__ = "filings"

    id = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    company_id = db.Column(db.String(36), db.ForeignKey("companies.id"), nullable=False, index=True)
    financial_year = db.Column(db.String(10), nullable=False)
    status = db.Column(db.String(20), default="draft")  # draft/validating/generated/failed
    excel_path = db.Column(db.String(500), nullable=True)
    docx_directors_path = db.Column(db.String(500), nullable=True)
    docx_auditors_path = db.Column(db.String(500), nullable=True)
    docx_policies_path = db.Column(db.String(500), nullable=True)
    output_xml_path = db.Column(db.String(500), nullable=True)
    validation_result = db.Column(db.Text, nullable=True)  # JSON string
    context_count = db.Column(db.Integer, default=0)
    fact_count = db.Column(db.Integer, default=0)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))
    updated_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc),
                           onupdate=lambda: datetime.now(timezone.utc))
```

**Step 4: Create web/models/__init__.py**

```python
from .user import User
from .company import Company
from .filing import Filing

__all__ = ["User", "Company", "Filing"]
```

**Step 5: Verify models load**

```bash
python -c "from web.app import create_app; app = create_app(); print('Models loaded, DB created')"
```

Expected: prints "Models loaded, DB created" and creates `xbrl_app.db`.

**Step 6: Commit**

```bash
git add web/models/
git commit -m "feat: add User, Company, Filing database models"
```

---

## Task 3: Base Template & Static Assets

**Files:**
- Create: `web/templates/base.html`
- Create: `web/static/css/style.css`
- Create: `web/static/js/wizard.js`

**Step 1: Create web/templates/base.html**

```html
<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>{% block title %}XBRL Generator{% endblock %}</title>
    <script src="https://cdn.tailwindcss.com"></script>
    <script src="https://unpkg.com/htmx.org@2.0.4"></script>
    <link rel="stylesheet" href="{{ url_for('static', filename='css/style.css') }}">
</head>
<body class="bg-gray-50 min-h-screen">
    <!-- Navigation -->
    <nav class="bg-white shadow-sm border-b border-gray-200">
        <div class="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8">
            <div class="flex justify-between h-16">
                <div class="flex items-center">
                    <a href="{{ url_for('dashboard.index') }}" class="text-xl font-bold text-indigo-600">
                        XBRL Generator
                    </a>
                </div>
                <div class="flex items-center space-x-4">
                    {% if current_user.is_authenticated %}
                        <a href="{{ url_for('dashboard.index') }}" class="text-gray-600 hover:text-gray-900">Dashboard</a>
                        <a href="{{ url_for('dashboard.companies') }}" class="text-gray-600 hover:text-gray-900">Companies</a>
                        <span class="text-gray-400">|</span>
                        <span class="text-sm text-gray-500">{{ current_user.name }}</span>
                        <a href="{{ url_for('auth.logout') }}" class="text-sm text-red-600 hover:text-red-800">Logout</a>
                    {% else %}
                        <a href="{{ url_for('auth.login') }}" class="text-gray-600 hover:text-gray-900">Login</a>
                        <a href="{{ url_for('auth.register') }}"
                           class="bg-indigo-600 text-white px-4 py-2 rounded-md text-sm hover:bg-indigo-700">
                            Register
                        </a>
                    {% endif %}
                </div>
            </div>
        </div>
    </nav>

    <!-- Flash messages -->
    <div class="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 mt-4">
        {% with messages = get_flashed_messages(with_categories=true) %}
            {% for category, message in messages %}
                <div class="mb-2 p-3 rounded-md text-sm
                    {% if category == 'error' %}bg-red-50 text-red-700 border border-red-200
                    {% elif category == 'success' %}bg-green-50 text-green-700 border border-green-200
                    {% else %}bg-blue-50 text-blue-700 border border-blue-200{% endif %}">
                    {{ message }}
                </div>
            {% endfor %}
        {% endwith %}
    </div>

    <!-- Main Content -->
    <main class="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 py-8">
        {% block content %}{% endblock %}
    </main>

    <script src="{{ url_for('static', filename='js/wizard.js') }}"></script>
    {% block extra_js %}{% endblock %}
</body>
</html>
```

**Step 2: Create web/static/css/style.css**

```css
/* HTMX loading indicator */
.htmx-indicator {
    display: none;
}
.htmx-request .htmx-indicator {
    display: inline-block;
}
.htmx-request.htmx-indicator {
    display: inline-block;
}

/* File drop zone */
.drop-zone {
    border: 2px dashed #d1d5db;
    border-radius: 0.5rem;
    padding: 2rem;
    text-align: center;
    transition: all 0.2s;
    cursor: pointer;
}
.drop-zone:hover,
.drop-zone.drag-over {
    border-color: #6366f1;
    background-color: #eef2ff;
}

/* Wizard step indicator */
.step-circle {
    width: 2.5rem;
    height: 2.5rem;
    border-radius: 50%;
    display: flex;
    align-items: center;
    justify-content: center;
    font-weight: 600;
    font-size: 0.875rem;
}
.step-circle.active {
    background-color: #4f46e5;
    color: white;
}
.step-circle.completed {
    background-color: #22c55e;
    color: white;
}
.step-circle.pending {
    background-color: #e5e7eb;
    color: #6b7280;
}
```

**Step 3: Create web/static/js/wizard.js**

```javascript
// File drop zone handling
document.addEventListener("DOMContentLoaded", function () {
    document.querySelectorAll(".drop-zone").forEach(function (zone) {
        var input = zone.querySelector('input[type="file"]');

        zone.addEventListener("click", function () {
            if (input) input.click();
        });

        zone.addEventListener("dragover", function (e) {
            e.preventDefault();
            zone.classList.add("drag-over");
        });

        zone.addEventListener("dragleave", function () {
            zone.classList.remove("drag-over");
        });

        zone.addEventListener("drop", function (e) {
            e.preventDefault();
            zone.classList.remove("drag-over");
            if (input && e.dataTransfer.files.length) {
                input.files = e.dataTransfer.files;
                input.dispatchEvent(new Event("change", { bubbles: true }));
            }
        });
    });
});

// Dynamic row add/remove for directors, shareholders, etc.
function addRow(containerId, templateId) {
    var container = document.getElementById(containerId);
    var template = document.getElementById(templateId);
    if (container && template) {
        var clone = template.content.cloneNode(true);
        var index = container.children.length;
        // Update field names with index
        clone.querySelectorAll("[name]").forEach(function (el) {
            el.name = el.name.replace("__INDEX__", index);
        });
        container.appendChild(clone);
    }
}

function removeRow(button) {
    button.closest(".dynamic-row").remove();
}
```

**Step 4: Commit**

```bash
git add web/templates/ web/static/
git commit -m "feat: add base template with Tailwind/HTMX and static assets"
```

---

## Task 4: Auth Routes (Register, Login, Logout)

**Files:**
- Create: `web/routes/__init__.py`
- Create: `web/routes/auth.py`
- Create: `web/templates/auth/login.html`
- Create: `web/templates/auth/register.html`

**Step 1: Create web/routes/__init__.py**

```python
```

**Step 2: Create web/routes/auth.py**

```python
from flask import Blueprint, render_template, redirect, url_for, flash, request
from flask_login import login_user, logout_user, login_required, current_user
from ..extensions import db
from ..models.user import User

auth_bp = Blueprint("auth", __name__, url_prefix="/auth")


@auth_bp.route("/register", methods=["GET", "POST"])
def register():
    if current_user.is_authenticated:
        return redirect(url_for("dashboard.index"))

    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        name = request.form.get("name", "").strip()
        firm_name = request.form.get("firm_name", "").strip()
        password = request.form.get("password", "")
        confirm = request.form.get("confirm_password", "")

        errors = []
        if not email or "@" not in email:
            errors.append("Valid email is required.")
        if not name:
            errors.append("Name is required.")
        if len(password) < 8:
            errors.append("Password must be at least 8 characters.")
        if password != confirm:
            errors.append("Passwords do not match.")
        if User.query.filter_by(email=email).first():
            errors.append("Email already registered.")

        if errors:
            for e in errors:
                flash(e, "error")
            return render_template("auth/register.html", email=email, name=name, firm_name=firm_name)

        user = User(email=email, name=name, firm_name=firm_name)
        user.set_password(password)
        db.session.add(user)
        db.session.commit()

        login_user(user)
        flash("Account created successfully!", "success")
        return redirect(url_for("dashboard.index"))

    return render_template("auth/register.html")


@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("dashboard.index"))

    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        user = User.query.filter_by(email=email).first()
        if user and user.check_password(password):
            login_user(user, remember=request.form.get("remember"))
            next_page = request.args.get("next")
            return redirect(next_page or url_for("dashboard.index"))

        flash("Invalid email or password.", "error")
        return render_template("auth/login.html", email=email)

    return render_template("auth/login.html")


@auth_bp.route("/logout")
@login_required
def logout():
    logout_user()
    flash("Logged out.", "info")
    return redirect(url_for("auth.login"))
```

**Step 3: Create web/templates/auth/register.html**

```html
{% extends "base.html" %}
{% block title %}Register - XBRL Generator{% endblock %}
{% block content %}
<div class="max-w-md mx-auto">
    <h1 class="text-2xl font-bold text-gray-900 mb-6">Create Account</h1>
    <form method="POST" class="space-y-4 bg-white p-6 rounded-lg shadow-sm border border-gray-200">
        <input type="hidden" name="csrf_token" value="{{ csrf_token() }}">
        <div>
            <label class="block text-sm font-medium text-gray-700 mb-1">Full Name</label>
            <input type="text" name="name" value="{{ name|default('') }}" required
                   class="w-full px-3 py-2 border border-gray-300 rounded-md focus:ring-indigo-500 focus:border-indigo-500">
        </div>
        <div>
            <label class="block text-sm font-medium text-gray-700 mb-1">Email</label>
            <input type="email" name="email" value="{{ email|default('') }}" required
                   class="w-full px-3 py-2 border border-gray-300 rounded-md focus:ring-indigo-500 focus:border-indigo-500">
        </div>
        <div>
            <label class="block text-sm font-medium text-gray-700 mb-1">Firm / Company Name</label>
            <input type="text" name="firm_name" value="{{ firm_name|default('') }}"
                   class="w-full px-3 py-2 border border-gray-300 rounded-md focus:ring-indigo-500 focus:border-indigo-500">
        </div>
        <div>
            <label class="block text-sm font-medium text-gray-700 mb-1">Password</label>
            <input type="password" name="password" required minlength="8"
                   class="w-full px-3 py-2 border border-gray-300 rounded-md focus:ring-indigo-500 focus:border-indigo-500">
        </div>
        <div>
            <label class="block text-sm font-medium text-gray-700 mb-1">Confirm Password</label>
            <input type="password" name="confirm_password" required
                   class="w-full px-3 py-2 border border-gray-300 rounded-md focus:ring-indigo-500 focus:border-indigo-500">
        </div>
        <button type="submit"
                class="w-full bg-indigo-600 text-white py-2 px-4 rounded-md hover:bg-indigo-700 font-medium">
            Create Account
        </button>
        <p class="text-sm text-center text-gray-600">
            Already have an account? <a href="{{ url_for('auth.login') }}" class="text-indigo-600 hover:text-indigo-800">Login</a>
        </p>
    </form>
</div>
{% endblock %}
```

**Step 4: Create web/templates/auth/login.html**

```html
{% extends "base.html" %}
{% block title %}Login - XBRL Generator{% endblock %}
{% block content %}
<div class="max-w-md mx-auto">
    <h1 class="text-2xl font-bold text-gray-900 mb-6">Login</h1>
    <form method="POST" class="space-y-4 bg-white p-6 rounded-lg shadow-sm border border-gray-200">
        <input type="hidden" name="csrf_token" value="{{ csrf_token() }}">
        <div>
            <label class="block text-sm font-medium text-gray-700 mb-1">Email</label>
            <input type="email" name="email" value="{{ email|default('') }}" required
                   class="w-full px-3 py-2 border border-gray-300 rounded-md focus:ring-indigo-500 focus:border-indigo-500">
        </div>
        <div>
            <label class="block text-sm font-medium text-gray-700 mb-1">Password</label>
            <input type="password" name="password" required
                   class="w-full px-3 py-2 border border-gray-300 rounded-md focus:ring-indigo-500 focus:border-indigo-500">
        </div>
        <div class="flex items-center">
            <input type="checkbox" name="remember" id="remember" class="rounded border-gray-300 text-indigo-600">
            <label for="remember" class="ml-2 text-sm text-gray-600">Remember me</label>
        </div>
        <button type="submit"
                class="w-full bg-indigo-600 text-white py-2 px-4 rounded-md hover:bg-indigo-700 font-medium">
            Login
        </button>
        <p class="text-sm text-center text-gray-600">
            Don't have an account? <a href="{{ url_for('auth.register') }}" class="text-indigo-600 hover:text-indigo-800">Register</a>
        </p>
    </form>
</div>
{% endblock %}
```

**Step 5: Test auth flow**

```bash
python run.py
```

Visit http://127.0.0.1:5000/auth/register — register, then login/logout.

**Step 6: Commit**

```bash
git add web/routes/ web/templates/auth/
git commit -m "feat: add auth routes with register, login, logout"
```

---

## Task 5: Dashboard Routes

**Files:**
- Create: `web/routes/dashboard.py`
- Create: `web/templates/dashboard/index.html`
- Create: `web/templates/dashboard/companies.html`

**Step 1: Create web/routes/dashboard.py**

```python
from flask import Blueprint, render_template, redirect, url_for, flash, request
from flask_login import login_required, current_user
from ..extensions import db
from ..models.company import Company
from ..models.filing import Filing

dashboard_bp = Blueprint("dashboard", __name__)


@dashboard_bp.route("/")
@login_required
def index():
    companies = current_user.companies.order_by(Company.updated_at.desc()).all()
    recent_filings = (
        Filing.query
        .join(Company)
        .filter(Company.user_id == current_user.id)
        .order_by(Filing.updated_at.desc())
        .limit(10)
        .all()
    )
    return render_template("dashboard/index.html", companies=companies, filings=recent_filings)


@dashboard_bp.route("/companies")
@login_required
def companies():
    companies = current_user.companies.order_by(Company.updated_at.desc()).all()
    return render_template("dashboard/companies.html", companies=companies)


@dashboard_bp.route("/companies/<company_id>/delete", methods=["POST"])
@login_required
def delete_company(company_id):
    company = Company.query.filter_by(id=company_id, user_id=current_user.id).first_or_404()
    db.session.delete(company)
    db.session.commit()
    flash(f"Company '{company.name}' deleted.", "success")
    return redirect(url_for("dashboard.companies"))
```

**Step 2: Create web/templates/dashboard/index.html**

```html
{% extends "base.html" %}
{% block title %}Dashboard - XBRL Generator{% endblock %}
{% block content %}
<div class="flex justify-between items-center mb-6">
    <h1 class="text-2xl font-bold text-gray-900">Dashboard</h1>
    <a href="{{ url_for('wizard.step1') }}"
       class="bg-indigo-600 text-white px-4 py-2 rounded-md hover:bg-indigo-700 font-medium">
        + New Filing
    </a>
</div>

<!-- Stats -->
<div class="grid grid-cols-1 md:grid-cols-3 gap-4 mb-8">
    <div class="bg-white p-4 rounded-lg shadow-sm border border-gray-200">
        <div class="text-sm text-gray-500">Companies</div>
        <div class="text-2xl font-bold text-gray-900">{{ companies|length }}</div>
    </div>
    <div class="bg-white p-4 rounded-lg shadow-sm border border-gray-200">
        <div class="text-sm text-gray-500">Total Filings</div>
        <div class="text-2xl font-bold text-gray-900">{{ filings|length }}</div>
    </div>
    <div class="bg-white p-4 rounded-lg shadow-sm border border-gray-200">
        <div class="text-sm text-gray-500">Generated</div>
        <div class="text-2xl font-bold text-green-600">
            {{ filings|selectattr('status', 'equalto', 'generated')|list|length }}
        </div>
    </div>
</div>

<!-- Recent Filings -->
<h2 class="text-lg font-semibold text-gray-900 mb-3">Recent Filings</h2>
{% if filings %}
<div class="bg-white rounded-lg shadow-sm border border-gray-200 overflow-hidden">
    <table class="min-w-full divide-y divide-gray-200">
        <thead class="bg-gray-50">
            <tr>
                <th class="px-4 py-3 text-left text-xs font-medium text-gray-500 uppercase">Company</th>
                <th class="px-4 py-3 text-left text-xs font-medium text-gray-500 uppercase">FY</th>
                <th class="px-4 py-3 text-left text-xs font-medium text-gray-500 uppercase">Status</th>
                <th class="px-4 py-3 text-left text-xs font-medium text-gray-500 uppercase">Facts</th>
                <th class="px-4 py-3 text-left text-xs font-medium text-gray-500 uppercase">Date</th>
                <th class="px-4 py-3 text-left text-xs font-medium text-gray-500 uppercase">Actions</th>
            </tr>
        </thead>
        <tbody class="divide-y divide-gray-200">
            {% for filing in filings %}
            <tr>
                <td class="px-4 py-3 text-sm text-gray-900">{{ filing.company.name }}</td>
                <td class="px-4 py-3 text-sm text-gray-600">{{ filing.financial_year }}</td>
                <td class="px-4 py-3">
                    <span class="inline-flex px-2 py-1 text-xs font-medium rounded-full
                        {% if filing.status == 'generated' %}bg-green-100 text-green-700
                        {% elif filing.status == 'failed' %}bg-red-100 text-red-700
                        {% elif filing.status == 'draft' %}bg-yellow-100 text-yellow-700
                        {% else %}bg-gray-100 text-gray-700{% endif %}">
                        {{ filing.status }}
                    </span>
                </td>
                <td class="px-4 py-3 text-sm text-gray-600">{{ filing.fact_count or '-' }}</td>
                <td class="px-4 py-3 text-sm text-gray-500">{{ filing.updated_at.strftime('%d %b %Y') }}</td>
                <td class="px-4 py-3 text-sm">
                    {% if filing.status == 'generated' and filing.output_xml_path %}
                        <a href="{{ url_for('wizard.download', filing_id=filing.id) }}"
                           class="text-indigo-600 hover:text-indigo-800">Download</a>
                    {% elif filing.status == 'draft' %}
                        <a href="{{ url_for('wizard.step1', filing_id=filing.id) }}"
                           class="text-indigo-600 hover:text-indigo-800">Continue</a>
                    {% endif %}
                </td>
            </tr>
            {% endfor %}
        </tbody>
    </table>
</div>
{% else %}
<div class="bg-white p-8 rounded-lg shadow-sm border border-gray-200 text-center">
    <p class="text-gray-500 mb-4">No filings yet.</p>
    <a href="{{ url_for('wizard.step1') }}" class="text-indigo-600 hover:text-indigo-800 font-medium">
        Create your first filing
    </a>
</div>
{% endif %}
{% endblock %}
```

**Step 3: Create web/templates/dashboard/companies.html**

```html
{% extends "base.html" %}
{% block title %}Companies - XBRL Generator{% endblock %}
{% block content %}
<div class="flex justify-between items-center mb-6">
    <h1 class="text-2xl font-bold text-gray-900">Companies</h1>
    <a href="{{ url_for('wizard.step1') }}"
       class="bg-indigo-600 text-white px-4 py-2 rounded-md hover:bg-indigo-700 font-medium">
        + Add Company
    </a>
</div>

{% if companies %}
<div class="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
    {% for company in companies %}
    <div class="bg-white p-4 rounded-lg shadow-sm border border-gray-200">
        <h3 class="font-semibold text-gray-900 mb-1">{{ company.name }}</h3>
        <p class="text-sm text-gray-500 mb-2">CIN: {{ company.cin }}</p>
        <p class="text-sm text-gray-500 mb-3">{{ company.filings.count() }} filing(s)</p>
        <div class="flex space-x-3">
            <a href="{{ url_for('wizard.step1', company_id=company.id) }}"
               class="text-sm text-indigo-600 hover:text-indigo-800">New Filing</a>
            <form method="POST" action="{{ url_for('dashboard.delete_company', company_id=company.id) }}"
                  onsubmit="return confirm('Delete this company and all its filings?')">
                <input type="hidden" name="csrf_token" value="{{ csrf_token() }}">
                <button type="submit" class="text-sm text-red-600 hover:text-red-800">Delete</button>
            </form>
        </div>
    </div>
    {% endfor %}
</div>
{% else %}
<div class="bg-white p-8 rounded-lg shadow-sm border border-gray-200 text-center">
    <p class="text-gray-500">No companies yet. Create one by starting a new filing.</p>
</div>
{% endif %}
{% endblock %}
```

**Step 4: Test dashboard**

```bash
python run.py
```

Login and visit http://127.0.0.1:5000/ — should see empty dashboard with "New Filing" button.

**Step 5: Commit**

```bash
git add web/routes/dashboard.py web/templates/dashboard/
git commit -m "feat: add dashboard with companies list and recent filings"
```

---

## Task 6: Filing Service (wraps xbrl_generator)

**Files:**
- Create: `web/services/__init__.py`
- Create: `web/services/filing_service.py`
- Create: `web/services/upload_service.py`

**Step 1: Create web/services/__init__.py**

```python
```

**Step 2: Create web/services/upload_service.py**

```python
import uuid
from pathlib import Path
from werkzeug.utils import secure_filename
from flask import current_app

ALLOWED_EXCEL = {".xlsx", ".xls"}
ALLOWED_DOCX = {".docx", ".doc"}


def save_upload(file, subfolder):
    """Save uploaded file to uploads/<subfolder>/ with unique name. Returns relative path."""
    upload_folder = current_app.config["UPLOAD_FOLDER"]
    filename = secure_filename(file.filename)
    ext = Path(filename).suffix.lower()
    unique_name = f"{uuid.uuid4().hex[:12]}_{filename}"
    dest = upload_folder / subfolder / unique_name
    file.save(str(dest))
    return str(dest)


def validate_excel(file):
    """Check file is a valid Excel file."""
    if not file or not file.filename:
        return "No file selected."
    ext = Path(file.filename).suffix.lower()
    if ext not in ALLOWED_EXCEL:
        return f"Invalid file type '{ext}'. Upload .xlsx or .xls."
    return None


def validate_docx(file):
    """Check file is a valid Word document."""
    if not file or not file.filename:
        return None  # DOCX is optional
    ext = Path(file.filename).suffix.lower()
    if ext not in ALLOWED_DOCX:
        return f"Invalid file type '{ext}'. Upload .docx or .doc."
    return None


def get_excel_sheet_info(filepath):
    """Get sheet names and row counts from Excel file."""
    from xbrl_generator.parsers.excel_parser import ExcelParser
    try:
        parser = ExcelParser(filepath)
        sheets = parser.get_available_sheets()
        info = {}
        for sheet in sheets:
            try:
                rows = parser.parse_standard_sheet(sheet)
                info[sheet] = len(rows)
            except Exception:
                info[sheet] = 0
        parser.close()
        return info
    except Exception as e:
        return {"error": str(e)}
```

**Step 3: Create web/services/filing_service.py**

```python
import json
import sys
from pathlib import Path

# Add project root to path so xbrl_generator is importable
project_root = Path(__file__).resolve().parent.parent.parent
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))

from xbrl_generator import XBRLGenerator, ConfigParser, GenerationResult
from xbrl_generator.validators.business_rules import BusinessRulesValidator, ValidationError, Severity


def validate_config_json(config_json_str):
    """Validate company config JSON string. Returns list of error strings."""
    errors = []
    try:
        data = json.loads(config_json_str)
    except json.JSONDecodeError as e:
        return [f"Invalid JSON: {e}"]

    required = ["cin", "name", "reporting_period"]
    for field in required:
        if field not in data:
            errors.append(f"Missing required field: {field}")

    if "cin" in data:
        cin = data["cin"]
        if len(cin) != 21:
            errors.append(f"CIN must be 21 characters (got {len(cin)}).")

    if "reporting_period" in data:
        rp = data["reporting_period"]
        for f in ["cy_start", "cy_end", "py_start", "py_end"]:
            if f not in rp:
                errors.append(f"Missing reporting_period.{f}")

    return errors


def validate_filing(config_json_str, excel_path):
    """Run validation without generating. Returns dict with errors/warnings/info."""
    data = json.loads(config_json_str)
    generator = XBRLGenerator(data)
    generator.load_financial_data(excel_path)
    generator.generate_contexts()
    generator.generate_company_facts()

    all_facts = generator.fact_generator.get_all_facts()
    validator = BusinessRulesValidator(all_facts)
    validator.validate_all()

    return {
        "is_valid": validator.is_valid(),
        "errors": [_format_error(e) for e in validator.get_errors()],
        "warnings": [_format_error(e) for e in validator.get_warnings()],
        "info": [_format_error(e) for e in validator.get_info()],
        "fact_count": len(all_facts),
        "context_count": len(generator.contexts),
        "summary": validator.get_summary(),
    }


def generate_xbrl(config_json_str, excel_path, output_path):
    """Generate XBRL XML. Returns GenerationResult."""
    data = json.loads(config_json_str)
    generator = XBRLGenerator(data)
    generator.load_financial_data(excel_path)
    result = generator.generate(output_path, validate_first=False)
    return result


def _format_error(error):
    """Convert ValidationError to dict."""
    return {
        "code": error.code,
        "message": error.message,
        "severity": error.severity.value,
        "element": error.element,
        "context": error.context,
    }
```

**Step 4: Commit**

```bash
git add web/services/
git commit -m "feat: add filing and upload services wrapping xbrl_generator"
```

---

## Task 7: Wizard Routes & Templates (Steps 1-5)

**Files:**
- Create: `web/routes/wizard.py`
- Create: `web/templates/wizard/step_indicator.html`
- Create: `web/templates/wizard/step1_company.html`
- Create: `web/templates/wizard/step2_financials.html`
- Create: `web/templates/wizard/step3_reports.html`
- Create: `web/templates/wizard/step4_validate.html`
- Create: `web/templates/wizard/step5_generate.html`
- Create: `web/templates/wizard/partials/sheet_info.html`
- Create: `web/templates/wizard/partials/validation_results.html`
- Create: `web/templates/wizard/partials/director_row.html`
- Create: `web/templates/wizard/partials/shareholder_row.html`

This is the largest task. I'll break it into sub-steps.

**Step 1: Create web/routes/wizard.py**

```python
import json
from pathlib import Path
from flask import (
    Blueprint, render_template, redirect, url_for, flash,
    request, current_app, send_file, session
)
from flask_login import login_required, current_user
from ..extensions import db
from ..models.company import Company
from ..models.filing import Filing
from ..services import upload_service, filing_service

wizard_bp = Blueprint("wizard", __name__, url_prefix="/filing")


# ─── Step 1: Company Details ───────────────────────────────────────
@wizard_bp.route("/step1", methods=["GET", "POST"])
@wizard_bp.route("/step1/<filing_id>", methods=["GET", "POST"])
@login_required
def step1(filing_id=None):
    filing = None
    company = None
    config_data = {}

    # Load existing filing or company if provided
    if filing_id:
        filing = Filing.query.filter_by(id=filing_id).first()
        if filing:
            company = filing.company
            config_data = json.loads(company.config_json)
    elif request.args.get("company_id"):
        company = Company.query.filter_by(
            id=request.args["company_id"], user_id=current_user.id
        ).first()
        if company:
            config_data = json.loads(company.config_json)

    if request.method == "POST":
        config_data = _build_config_from_form(request.form)

        # Validate
        errors = filing_service.validate_config_json(json.dumps(config_data))
        if errors:
            for e in errors:
                flash(e, "error")
            return render_template("wizard/step1_company.html",
                                   config=config_data, filing=filing, step=1)

        # Save/update company
        cin = config_data.get("cin", "")
        name = config_data.get("name", "")
        config_json_str = json.dumps(config_data, default=str)

        if company:
            company.cin = cin
            company.name = name
            company.config_json = config_json_str
        else:
            company = Company(
                user_id=current_user.id,
                cin=cin,
                name=name,
                config_json=config_json_str,
            )
            db.session.add(company)

        db.session.flush()

        # Create or get filing
        if not filing:
            fy = _get_financial_year(config_data)
            filing = Filing(company_id=company.id, financial_year=fy, status="draft")
            db.session.add(filing)

        db.session.commit()
        session["filing_id"] = filing.id
        return redirect(url_for("wizard.step2", filing_id=filing.id))

    return render_template("wizard/step1_company.html",
                           config=config_data, filing=filing, step=1)


# ─── Step 2: Financial Data Upload ────────────────────────────────
@wizard_bp.route("/step2/<filing_id>", methods=["GET", "POST"])
@login_required
def step2(filing_id):
    filing = _get_filing_or_404(filing_id)
    sheet_info = None

    if request.method == "POST":
        file = request.files.get("excel_file")
        error = upload_service.validate_excel(file)
        if error:
            flash(error, "error")
            return render_template("wizard/step2_financials.html",
                                   filing=filing, sheet_info=sheet_info, step=2)

        filepath = upload_service.save_upload(file, "excel")
        filing.excel_path = filepath
        db.session.commit()

        sheet_info = upload_service.get_excel_sheet_info(filepath)
        if "error" in sheet_info:
            flash(f"Error reading Excel: {sheet_info['error']}", "error")
            sheet_info = None

    elif filing.excel_path and Path(filing.excel_path).exists():
        sheet_info = upload_service.get_excel_sheet_info(filing.excel_path)

    return render_template("wizard/step2_financials.html",
                           filing=filing, sheet_info=sheet_info, step=2)


@wizard_bp.route("/step2/<filing_id>/upload", methods=["POST"])
@login_required
def upload_excel(filing_id):
    """HTMX endpoint for Excel upload."""
    filing = _get_filing_or_404(filing_id)
    file = request.files.get("excel_file")
    error = upload_service.validate_excel(file)
    if error:
        return f'<div class="text-red-600 text-sm">{error}</div>'

    filepath = upload_service.save_upload(file, "excel")
    filing.excel_path = filepath
    db.session.commit()

    sheet_info = upload_service.get_excel_sheet_info(filepath)
    return render_template("wizard/partials/sheet_info.html", sheet_info=sheet_info)


# ─── Step 3: Reports Upload (Optional) ────────────────────────────
@wizard_bp.route("/step3/<filing_id>", methods=["GET", "POST"])
@login_required
def step3(filing_id):
    filing = _get_filing_or_404(filing_id)

    if request.method == "POST":
        for field, subfolder, attr in [
            ("docx_directors", "docx", "docx_directors_path"),
            ("docx_auditors", "docx", "docx_auditors_path"),
            ("docx_policies", "docx", "docx_policies_path"),
        ]:
            file = request.files.get(field)
            if file and file.filename:
                error = upload_service.validate_docx(file)
                if error:
                    flash(error, "error")
                    continue
                filepath = upload_service.save_upload(file, subfolder)
                setattr(filing, attr, filepath)

        db.session.commit()
        return redirect(url_for("wizard.step4", filing_id=filing.id))

    return render_template("wizard/step3_reports.html", filing=filing, step=3)


# ─── Step 4: Validate ─────────────────────────────────────────────
@wizard_bp.route("/step4/<filing_id>", methods=["GET"])
@login_required
def step4(filing_id):
    filing = _get_filing_or_404(filing_id)
    validation = None

    if filing.excel_path:
        try:
            config_json = filing.company.config_json
            validation = filing_service.validate_filing(config_json, filing.excel_path)
            filing.validation_result = json.dumps(validation)
            filing.context_count = validation.get("context_count", 0)
            filing.fact_count = validation.get("fact_count", 0)
            filing.status = "validating"
            db.session.commit()
        except Exception as e:
            flash(f"Validation error: {e}", "error")
            validation = {"errors": [{"message": str(e), "code": "EXCEPTION", "severity": "error"}],
                          "warnings": [], "info": [], "is_valid": False,
                          "fact_count": 0, "context_count": 0}
    else:
        flash("No financial data uploaded. Go back to Step 2.", "error")

    return render_template("wizard/step4_validate.html",
                           filing=filing, validation=validation, step=4)


@wizard_bp.route("/step4/<filing_id>/validate", methods=["POST"])
@login_required
def run_validation(filing_id):
    """HTMX endpoint for re-running validation."""
    filing = _get_filing_or_404(filing_id)
    try:
        config_json = filing.company.config_json
        validation = filing_service.validate_filing(config_json, filing.excel_path)
        filing.validation_result = json.dumps(validation)
        filing.context_count = validation.get("context_count", 0)
        filing.fact_count = validation.get("fact_count", 0)
        db.session.commit()
    except Exception as e:
        validation = {"errors": [{"message": str(e), "code": "EXCEPTION", "severity": "error"}],
                      "warnings": [], "info": [], "is_valid": False,
                      "fact_count": 0, "context_count": 0}
    return render_template("wizard/partials/validation_results.html", validation=validation)


# ─── Step 5: Generate ─────────────────────────────────────────────
@wizard_bp.route("/step5/<filing_id>", methods=["GET", "POST"])
@login_required
def step5(filing_id):
    filing = _get_filing_or_404(filing_id)

    if request.method == "POST":
        try:
            output_dir = current_app.config["UPLOAD_FOLDER"] / "output"
            output_path = output_dir / f"{filing.id}.xml"

            result = filing_service.generate_xbrl(
                filing.company.config_json,
                filing.excel_path,
                str(output_path),
            )

            filing.output_xml_path = str(output_path)
            filing.context_count = result.context_count
            filing.fact_count = result.fact_count
            filing.status = "generated"
            db.session.commit()

            flash("XBRL generated successfully!", "success")
        except Exception as e:
            filing.status = "failed"
            db.session.commit()
            flash(f"Generation failed: {e}", "error")

    return render_template("wizard/step5_generate.html", filing=filing, step=5)


# ─── Download ──────────────────────────────────────────────────────
@wizard_bp.route("/download/<filing_id>")
@login_required
def download(filing_id):
    filing = _get_filing_or_404(filing_id)
    if not filing.output_xml_path or not Path(filing.output_xml_path).exists():
        flash("No generated file found.", "error")
        return redirect(url_for("dashboard.index"))

    filename = f"{filing.company.cin}_{filing.financial_year}.xml"
    return send_file(filing.output_xml_path, as_attachment=True, download_name=filename)


# ─── Download Template ─────────────────────────────────────────────
@wizard_bp.route("/template/excel")
@login_required
def download_template():
    template_path = Path(__file__).resolve().parent.parent.parent / "xbrl_generator" / "templates" / "financial_data_template.xlsx"
    if template_path.exists():
        return send_file(str(template_path), as_attachment=True, download_name="financial_data_template.xlsx")
    flash("Template file not found.", "error")
    return redirect(url_for("dashboard.index"))


# ─── Helpers ───────────────────────────────────────────────────────
def _get_filing_or_404(filing_id):
    filing = Filing.query.filter_by(id=filing_id).first_or_404()
    if filing.company.user_id != current_user.id:
        from flask import abort
        abort(403)
    return filing


def _get_financial_year(config_data):
    rp = config_data.get("reporting_period", {})
    cy_end = rp.get("cy_end", "")
    if cy_end:
        parts = cy_end.split("-")
        if len(parts) == 3:
            year = int(parts[0])
            return f"{year - 1}-{str(year)[2:]}"
    return "Unknown"


def _build_config_from_form(form):
    """Build company config dict from form data."""
    config = {
        "cin": form.get("cin", "").strip().upper(),
        "name": form.get("name", "").strip(),
        "registered_address": {
            "line1": form.get("address_line1", "").strip(),
            "line2": form.get("address_line2", "").strip(),
            "city": form.get("address_city", "").strip(),
            "state": form.get("address_state", "").strip(),
            "pincode": form.get("address_pincode", "").strip(),
            "country": form.get("address_country", "India").strip(),
        },
        "incorporation_date": form.get("incorporation_date", ""),
        "company_type": form.get("company_type", "Private"),
        "category": form.get("category", "Company limited by Shares"),
        "sub_category": form.get("sub_category", "Non-govt company"),
        "class_of_company": form.get("class_of_company", "Private"),
        "roc": form.get("roc", "").strip(),
        "email": form.get("email", "").strip(),
        "phone": form.get("phone", "").strip(),
        "website": form.get("website", "").strip(),
        "reporting_period": {
            "cy_start": form.get("cy_start", ""),
            "cy_end": form.get("cy_end", ""),
            "py_start": form.get("py_start", ""),
            "py_end": form.get("py_end", ""),
            "ppy_end": form.get("ppy_end", ""),
        },
        "is_listed": form.get("is_listed") == "on",
        "is_sme": form.get("is_sme") == "on",
        "has_subsidiary": form.get("has_subsidiary") == "on",
    }

    # Share capital
    config["share_capital"] = {
        "equity_shares": {
            "share_type": "Equity",
            "face_value": _to_float(form.get("eq_face_value", "10")),
            "authorized_shares": _to_int(form.get("eq_authorized_shares", "0")),
            "authorized_amount": _to_float(form.get("eq_authorized_amount", "0")),
            "issued_shares_cy": _to_int(form.get("eq_issued_shares_cy", "0")),
            "issued_shares_py": _to_int(form.get("eq_issued_shares_py", "0")),
            "subscribed_shares_cy": _to_int(form.get("eq_subscribed_shares_cy", "0")),
            "subscribed_shares_py": _to_int(form.get("eq_subscribed_shares_py", "0")),
            "paid_up_shares_cy": _to_int(form.get("eq_paid_up_shares_cy", "0")),
            "paid_up_shares_py": _to_int(form.get("eq_paid_up_shares_py", "0")),
        }
    }

    # Directors (dynamic rows)
    config["directors"] = _collect_dynamic_rows(form, "director", [
        "din", "name", "designation", "date_of_appointment", "category",
    ], booleans=["is_signing_director", "is_signing_board_report"])

    # Shareholders
    config["shareholders"] = _collect_dynamic_rows(form, "shareholder", [
        "name", "category",
    ], numbers={"shares_held_cy": int, "shares_held_py": int,
                "percentage_cy": float, "percentage_py": float})

    # Auditor
    config["auditor"] = {
        "firm_name": form.get("auditor_firm_name", "").strip(),
        "firm_registration_number": form.get("auditor_frn", "").strip(),
        "auditor_name": form.get("auditor_name", "").strip(),
        "membership_number": form.get("auditor_membership", "").strip(),
        "address": form.get("auditor_address", "").strip(),
        "audit_report_date": form.get("audit_report_date", ""),
        "audit_qualification": form.get("audit_qualification", "Unqualified"),
    }

    return config


def _collect_dynamic_rows(form, prefix, text_fields, booleans=None, numbers=None):
    """Collect dynamic form rows like director_0_name, director_1_name, etc."""
    rows = []
    i = 0
    while True:
        key = f"{prefix}_{i}_name" if "name" in text_fields else f"{prefix}_{i}_{text_fields[0]}"
        if key not in form:
            break
        row = {}
        for field in text_fields:
            row[field] = form.get(f"{prefix}_{i}_{field}", "").strip()
        if booleans:
            for field in booleans:
                row[field] = form.get(f"{prefix}_{i}_{field}") == "on"
        if numbers:
            for field, typ in numbers.items():
                val = form.get(f"{prefix}_{i}_{field}", "0")
                try:
                    row[field] = typ(val) if val else 0
                except (ValueError, TypeError):
                    row[field] = 0
        rows.append(row)
        i += 1
    return rows


def _to_int(val):
    try:
        return int(val) if val else 0
    except (ValueError, TypeError):
        return 0


def _to_float(val):
    try:
        return float(val) if val else 0.0
    except (ValueError, TypeError):
        return 0.0
```

**Step 2: Create web/templates/wizard/step_indicator.html**

```html
<!-- Step indicator partial - include in each wizard step -->
{% set steps = [
    ("Company Details", 1),
    ("Financial Data", 2),
    ("Reports", 3),
    ("Validate", 4),
    ("Generate", 5),
] %}
<div class="mb-8">
    <div class="flex items-center justify-between max-w-2xl mx-auto">
        {% for label, num in steps %}
        <div class="flex flex-col items-center">
            <div class="step-circle {% if num < step %}completed{% elif num == step %}active{% else %}pending{% endif %}">
                {% if num < step %}&#10003;{% else %}{{ num }}{% endif %}
            </div>
            <span class="text-xs mt-1 {% if num == step %}text-indigo-600 font-medium{% else %}text-gray-500{% endif %}">
                {{ label }}
            </span>
        </div>
        {% if not loop.last %}
        <div class="flex-1 h-0.5 mx-2 {% if num < step %}bg-green-400{% else %}bg-gray-200{% endif %}"></div>
        {% endif %}
        {% endfor %}
    </div>
</div>
```

**Step 3: Create web/templates/wizard/step1_company.html**

```html
{% extends "base.html" %}
{% block title %}Step 1: Company Details{% endblock %}
{% block content %}
{% include "wizard/step_indicator.html" %}

<form method="POST" class="max-w-4xl mx-auto">
    <input type="hidden" name="csrf_token" value="{{ csrf_token() }}">

    <h2 class="text-xl font-bold text-gray-900 mb-4">Company Details</h2>

    <!-- Basic Info -->
    <div class="bg-white p-6 rounded-lg shadow-sm border border-gray-200 mb-6">
        <h3 class="font-semibold text-gray-700 mb-4">Basic Information</h3>
        <div class="grid grid-cols-1 md:grid-cols-2 gap-4">
            <div>
                <label class="block text-sm font-medium text-gray-700 mb-1">CIN *</label>
                <input type="text" name="cin" value="{{ config.get('cin', '') }}" required maxlength="21"
                       placeholder="U51909KA2021PTC153732"
                       class="w-full px-3 py-2 border border-gray-300 rounded-md focus:ring-indigo-500 focus:border-indigo-500">
            </div>
            <div>
                <label class="block text-sm font-medium text-gray-700 mb-1">Company Name *</label>
                <input type="text" name="name" value="{{ config.get('name', '') }}" required
                       class="w-full px-3 py-2 border border-gray-300 rounded-md focus:ring-indigo-500 focus:border-indigo-500">
            </div>
            <div>
                <label class="block text-sm font-medium text-gray-700 mb-1">Date of Incorporation *</label>
                <input type="date" name="incorporation_date" value="{{ config.get('incorporation_date', '') }}" required
                       class="w-full px-3 py-2 border border-gray-300 rounded-md focus:ring-indigo-500 focus:border-indigo-500">
            </div>
            <div>
                <label class="block text-sm font-medium text-gray-700 mb-1">ROC *</label>
                <input type="text" name="roc" value="{{ config.get('roc', '') }}" required placeholder="ROC-BENGALURU"
                       class="w-full px-3 py-2 border border-gray-300 rounded-md focus:ring-indigo-500 focus:border-indigo-500">
            </div>
            <div>
                <label class="block text-sm font-medium text-gray-700 mb-1">Company Type</label>
                <select name="company_type" class="w-full px-3 py-2 border border-gray-300 rounded-md">
                    <option {% if config.get('company_type') == 'Private' %}selected{% endif %}>Private</option>
                    <option {% if config.get('company_type') == 'Public' %}selected{% endif %}>Public</option>
                </select>
            </div>
            <div>
                <label class="block text-sm font-medium text-gray-700 mb-1">Email</label>
                <input type="email" name="email" value="{{ config.get('email', '') }}"
                       class="w-full px-3 py-2 border border-gray-300 rounded-md focus:ring-indigo-500 focus:border-indigo-500">
            </div>
        </div>
    </div>

    <!-- Address -->
    <div class="bg-white p-6 rounded-lg shadow-sm border border-gray-200 mb-6">
        <h3 class="font-semibold text-gray-700 mb-4">Registered Address</h3>
        {% set addr = config.get('registered_address', {}) %}
        <div class="grid grid-cols-1 md:grid-cols-2 gap-4">
            <div class="md:col-span-2">
                <label class="block text-sm font-medium text-gray-700 mb-1">Address Line 1 *</label>
                <input type="text" name="address_line1" value="{{ addr.get('line1', '') }}" required
                       class="w-full px-3 py-2 border border-gray-300 rounded-md focus:ring-indigo-500 focus:border-indigo-500">
            </div>
            <div>
                <label class="block text-sm font-medium text-gray-700 mb-1">City *</label>
                <input type="text" name="address_city" value="{{ addr.get('city', '') }}" required
                       class="w-full px-3 py-2 border border-gray-300 rounded-md focus:ring-indigo-500 focus:border-indigo-500">
            </div>
            <div>
                <label class="block text-sm font-medium text-gray-700 mb-1">State *</label>
                <input type="text" name="address_state" value="{{ addr.get('state', '') }}" required
                       class="w-full px-3 py-2 border border-gray-300 rounded-md focus:ring-indigo-500 focus:border-indigo-500">
            </div>
            <div>
                <label class="block text-sm font-medium text-gray-700 mb-1">Pincode *</label>
                <input type="text" name="address_pincode" value="{{ addr.get('pincode', '') }}" required maxlength="6"
                       class="w-full px-3 py-2 border border-gray-300 rounded-md focus:ring-indigo-500 focus:border-indigo-500">
            </div>
        </div>
    </div>

    <!-- Reporting Period -->
    <div class="bg-white p-6 rounded-lg shadow-sm border border-gray-200 mb-6">
        <h3 class="font-semibold text-gray-700 mb-4">Reporting Period</h3>
        {% set rp = config.get('reporting_period', {}) %}
        <div class="grid grid-cols-1 md:grid-cols-2 gap-4">
            <div>
                <label class="block text-sm font-medium text-gray-700 mb-1">Current Year Start *</label>
                <input type="date" name="cy_start" value="{{ rp.get('cy_start', '') }}" required
                       class="w-full px-3 py-2 border border-gray-300 rounded-md focus:ring-indigo-500 focus:border-indigo-500">
            </div>
            <div>
                <label class="block text-sm font-medium text-gray-700 mb-1">Current Year End *</label>
                <input type="date" name="cy_end" value="{{ rp.get('cy_end', '') }}" required
                       class="w-full px-3 py-2 border border-gray-300 rounded-md focus:ring-indigo-500 focus:border-indigo-500">
            </div>
            <div>
                <label class="block text-sm font-medium text-gray-700 mb-1">Previous Year Start *</label>
                <input type="date" name="py_start" value="{{ rp.get('py_start', '') }}" required
                       class="w-full px-3 py-2 border border-gray-300 rounded-md focus:ring-indigo-500 focus:border-indigo-500">
            </div>
            <div>
                <label class="block text-sm font-medium text-gray-700 mb-1">Previous Year End *</label>
                <input type="date" name="py_end" value="{{ rp.get('py_end', '') }}" required
                       class="w-full px-3 py-2 border border-gray-300 rounded-md focus:ring-indigo-500 focus:border-indigo-500">
            </div>
        </div>
    </div>

    <!-- Share Capital -->
    <div class="bg-white p-6 rounded-lg shadow-sm border border-gray-200 mb-6">
        <h3 class="font-semibold text-gray-700 mb-4">Equity Share Capital</h3>
        {% set eq = config.get('share_capital', {}).get('equity_shares', {}) %}
        <div class="grid grid-cols-1 md:grid-cols-3 gap-4">
            <div>
                <label class="block text-sm font-medium text-gray-700 mb-1">Face Value (INR)</label>
                <input type="number" name="eq_face_value" value="{{ eq.get('face_value', 10) }}" step="0.01"
                       class="w-full px-3 py-2 border border-gray-300 rounded-md">
            </div>
            <div>
                <label class="block text-sm font-medium text-gray-700 mb-1">Authorized Shares</label>
                <input type="number" name="eq_authorized_shares" value="{{ eq.get('authorized_shares', 0) }}"
                       class="w-full px-3 py-2 border border-gray-300 rounded-md">
            </div>
            <div>
                <label class="block text-sm font-medium text-gray-700 mb-1">Authorized Amount (INR)</label>
                <input type="number" name="eq_authorized_amount" value="{{ eq.get('authorized_amount', 0) }}"
                       class="w-full px-3 py-2 border border-gray-300 rounded-md">
            </div>
            <div>
                <label class="block text-sm font-medium text-gray-700 mb-1">Issued Shares (CY)</label>
                <input type="number" name="eq_issued_shares_cy" value="{{ eq.get('issued_shares_cy', 0) }}"
                       class="w-full px-3 py-2 border border-gray-300 rounded-md">
            </div>
            <div>
                <label class="block text-sm font-medium text-gray-700 mb-1">Issued Shares (PY)</label>
                <input type="number" name="eq_issued_shares_py" value="{{ eq.get('issued_shares_py', 0) }}"
                       class="w-full px-3 py-2 border border-gray-300 rounded-md">
            </div>
            <div>
                <label class="block text-sm font-medium text-gray-700 mb-1">Paid-up Shares (CY)</label>
                <input type="number" name="eq_paid_up_shares_cy" value="{{ eq.get('paid_up_shares_cy', 0) }}"
                       class="w-full px-3 py-2 border border-gray-300 rounded-md">
            </div>
        </div>
    </div>

    <!-- Directors -->
    <div class="bg-white p-6 rounded-lg shadow-sm border border-gray-200 mb-6">
        <div class="flex justify-between items-center mb-4">
            <h3 class="font-semibold text-gray-700">Directors</h3>
            <button type="button" onclick="addRow('directors-container', 'director-template')"
                    class="text-sm bg-indigo-50 text-indigo-600 px-3 py-1 rounded hover:bg-indigo-100">
                + Add Director
            </button>
        </div>
        <div id="directors-container">
            {% for dir in config.get('directors', []) %}
            <div class="dynamic-row border border-gray-200 rounded p-4 mb-3">
                <div class="grid grid-cols-1 md:grid-cols-3 gap-3">
                    <div>
                        <label class="block text-xs text-gray-500 mb-1">DIN</label>
                        <input type="text" name="director_{{ loop.index0 }}_din" value="{{ dir.get('din', '') }}"
                               class="w-full px-2 py-1.5 border border-gray-300 rounded text-sm">
                    </div>
                    <div>
                        <label class="block text-xs text-gray-500 mb-1">Name</label>
                        <input type="text" name="director_{{ loop.index0 }}_name" value="{{ dir.get('name', '') }}"
                               class="w-full px-2 py-1.5 border border-gray-300 rounded text-sm">
                    </div>
                    <div>
                        <label class="block text-xs text-gray-500 mb-1">Designation</label>
                        <input type="text" name="director_{{ loop.index0 }}_designation" value="{{ dir.get('designation', 'Director') }}"
                               class="w-full px-2 py-1.5 border border-gray-300 rounded text-sm">
                    </div>
                    <div>
                        <label class="block text-xs text-gray-500 mb-1">Date of Appointment</label>
                        <input type="date" name="director_{{ loop.index0 }}_date_of_appointment" value="{{ dir.get('date_of_appointment', '') }}"
                               class="w-full px-2 py-1.5 border border-gray-300 rounded text-sm">
                    </div>
                    <div>
                        <label class="block text-xs text-gray-500 mb-1">Category</label>
                        <select name="director_{{ loop.index0 }}_category" class="w-full px-2 py-1.5 border border-gray-300 rounded text-sm">
                            <option {% if dir.get('category') == 'Executive' %}selected{% endif %}>Executive</option>
                            <option {% if dir.get('category', 'Non-Executive') == 'Non-Executive' %}selected{% endif %}>Non-Executive</option>
                            <option {% if dir.get('category') == 'Independent' %}selected{% endif %}>Independent</option>
                        </select>
                    </div>
                    <div class="flex items-end space-x-4">
                        <label class="flex items-center text-sm">
                            <input type="checkbox" name="director_{{ loop.index0 }}_is_signing_director"
                                   {% if dir.get('is_signing_director') %}checked{% endif %}
                                   class="rounded border-gray-300 text-indigo-600 mr-1"> Signing Director
                        </label>
                        <button type="button" onclick="removeRow(this)" class="text-red-500 text-sm hover:text-red-700">Remove</button>
                    </div>
                </div>
            </div>
            {% endfor %}
        </div>
    </div>

    <!-- Auditor -->
    <div class="bg-white p-6 rounded-lg shadow-sm border border-gray-200 mb-6">
        <h3 class="font-semibold text-gray-700 mb-4">Auditor</h3>
        {% set aud = config.get('auditor', {}) %}
        <div class="grid grid-cols-1 md:grid-cols-2 gap-4">
            <div>
                <label class="block text-sm font-medium text-gray-700 mb-1">Firm Name</label>
                <input type="text" name="auditor_firm_name" value="{{ aud.get('firm_name', '') }}"
                       class="w-full px-3 py-2 border border-gray-300 rounded-md">
            </div>
            <div>
                <label class="block text-sm font-medium text-gray-700 mb-1">Firm Registration No.</label>
                <input type="text" name="auditor_frn" value="{{ aud.get('firm_registration_number', '') }}"
                       class="w-full px-3 py-2 border border-gray-300 rounded-md">
            </div>
            <div>
                <label class="block text-sm font-medium text-gray-700 mb-1">Auditor Name</label>
                <input type="text" name="auditor_name" value="{{ aud.get('auditor_name', '') }}"
                       class="w-full px-3 py-2 border border-gray-300 rounded-md">
            </div>
            <div>
                <label class="block text-sm font-medium text-gray-700 mb-1">Membership No.</label>
                <input type="text" name="auditor_membership" value="{{ aud.get('membership_number', '') }}"
                       class="w-full px-3 py-2 border border-gray-300 rounded-md">
            </div>
            <div>
                <label class="block text-sm font-medium text-gray-700 mb-1">Audit Report Date</label>
                <input type="date" name="audit_report_date" value="{{ aud.get('audit_report_date', '') }}"
                       class="w-full px-3 py-2 border border-gray-300 rounded-md">
            </div>
        </div>
    </div>

    <!-- Shareholders -->
    <div class="bg-white p-6 rounded-lg shadow-sm border border-gray-200 mb-6">
        <div class="flex justify-between items-center mb-4">
            <h3 class="font-semibold text-gray-700">Shareholders</h3>
            <button type="button" onclick="addRow('shareholders-container', 'shareholder-template')"
                    class="text-sm bg-indigo-50 text-indigo-600 px-3 py-1 rounded hover:bg-indigo-100">
                + Add Shareholder
            </button>
        </div>
        <div id="shareholders-container">
            {% for sh in config.get('shareholders', []) %}
            <div class="dynamic-row border border-gray-200 rounded p-4 mb-3">
                <div class="grid grid-cols-1 md:grid-cols-3 gap-3">
                    <div>
                        <label class="block text-xs text-gray-500 mb-1">Name</label>
                        <input type="text" name="shareholder_{{ loop.index0 }}_name" value="{{ sh.get('name', '') }}"
                               class="w-full px-2 py-1.5 border border-gray-300 rounded text-sm">
                    </div>
                    <div>
                        <label class="block text-xs text-gray-500 mb-1">Category</label>
                        <select name="shareholder_{{ loop.index0 }}_category" class="w-full px-2 py-1.5 border border-gray-300 rounded text-sm">
                            <option {% if sh.get('category') == 'Promoter' %}selected{% endif %}>Promoter</option>
                            <option {% if sh.get('category') == 'Public' %}selected{% endif %}>Public</option>
                            <option {% if sh.get('category') == 'FII' %}selected{% endif %}>FII</option>
                        </select>
                    </div>
                    <div>
                        <label class="block text-xs text-gray-500 mb-1">Shares Held (CY)</label>
                        <input type="number" name="shareholder_{{ loop.index0 }}_shares_held_cy" value="{{ sh.get('shares_held_cy', 0) }}"
                               class="w-full px-2 py-1.5 border border-gray-300 rounded text-sm">
                    </div>
                    <div>
                        <label class="block text-xs text-gray-500 mb-1">% Holding (CY)</label>
                        <input type="number" name="shareholder_{{ loop.index0 }}_percentage_cy" value="{{ sh.get('percentage_cy', 0) }}" step="0.01"
                               class="w-full px-2 py-1.5 border border-gray-300 rounded text-sm">
                    </div>
                    <div>
                        <label class="block text-xs text-gray-500 mb-1">Shares Held (PY)</label>
                        <input type="number" name="shareholder_{{ loop.index0 }}_shares_held_py" value="{{ sh.get('shares_held_py', 0) }}"
                               class="w-full px-2 py-1.5 border border-gray-300 rounded text-sm">
                    </div>
                    <div class="flex items-end">
                        <button type="button" onclick="removeRow(this)" class="text-red-500 text-sm hover:text-red-700">Remove</button>
                    </div>
                </div>
            </div>
            {% endfor %}
        </div>
    </div>

    <div class="flex justify-end">
        <button type="submit" class="bg-indigo-600 text-white px-6 py-2 rounded-md hover:bg-indigo-700 font-medium">
            Save & Next
        </button>
    </div>
</form>

<!-- Templates for dynamic rows -->
<template id="director-template">
    <div class="dynamic-row border border-gray-200 rounded p-4 mb-3">
        <div class="grid grid-cols-1 md:grid-cols-3 gap-3">
            <div>
                <label class="block text-xs text-gray-500 mb-1">DIN</label>
                <input type="text" name="director___INDEX___din" class="w-full px-2 py-1.5 border border-gray-300 rounded text-sm">
            </div>
            <div>
                <label class="block text-xs text-gray-500 mb-1">Name</label>
                <input type="text" name="director___INDEX___name" class="w-full px-2 py-1.5 border border-gray-300 rounded text-sm">
            </div>
            <div>
                <label class="block text-xs text-gray-500 mb-1">Designation</label>
                <input type="text" name="director___INDEX___designation" value="Director" class="w-full px-2 py-1.5 border border-gray-300 rounded text-sm">
            </div>
            <div>
                <label class="block text-xs text-gray-500 mb-1">Date of Appointment</label>
                <input type="date" name="director___INDEX___date_of_appointment" class="w-full px-2 py-1.5 border border-gray-300 rounded text-sm">
            </div>
            <div>
                <label class="block text-xs text-gray-500 mb-1">Category</label>
                <select name="director___INDEX___category" class="w-full px-2 py-1.5 border border-gray-300 rounded text-sm">
                    <option>Executive</option>
                    <option selected>Non-Executive</option>
                    <option>Independent</option>
                </select>
            </div>
            <div class="flex items-end space-x-4">
                <label class="flex items-center text-sm">
                    <input type="checkbox" name="director___INDEX___is_signing_director" class="rounded border-gray-300 text-indigo-600 mr-1"> Signing
                </label>
                <button type="button" onclick="removeRow(this)" class="text-red-500 text-sm hover:text-red-700">Remove</button>
            </div>
        </div>
    </div>
</template>

<template id="shareholder-template">
    <div class="dynamic-row border border-gray-200 rounded p-4 mb-3">
        <div class="grid grid-cols-1 md:grid-cols-3 gap-3">
            <div>
                <label class="block text-xs text-gray-500 mb-1">Name</label>
                <input type="text" name="shareholder___INDEX___name" class="w-full px-2 py-1.5 border border-gray-300 rounded text-sm">
            </div>
            <div>
                <label class="block text-xs text-gray-500 mb-1">Category</label>
                <select name="shareholder___INDEX___category" class="w-full px-2 py-1.5 border border-gray-300 rounded text-sm">
                    <option>Promoter</option><option>Public</option><option>FII</option>
                </select>
            </div>
            <div>
                <label class="block text-xs text-gray-500 mb-1">Shares (CY)</label>
                <input type="number" name="shareholder___INDEX___shares_held_cy" value="0" class="w-full px-2 py-1.5 border border-gray-300 rounded text-sm">
            </div>
            <div>
                <label class="block text-xs text-gray-500 mb-1">% (CY)</label>
                <input type="number" name="shareholder___INDEX___percentage_cy" value="0" step="0.01" class="w-full px-2 py-1.5 border border-gray-300 rounded text-sm">
            </div>
            <div>
                <label class="block text-xs text-gray-500 mb-1">Shares (PY)</label>
                <input type="number" name="shareholder___INDEX___shares_held_py" value="0" class="w-full px-2 py-1.5 border border-gray-300 rounded text-sm">
            </div>
            <div class="flex items-end">
                <button type="button" onclick="removeRow(this)" class="text-red-500 text-sm hover:text-red-700">Remove</button>
            </div>
        </div>
    </div>
</template>
{% endblock %}
```

**Step 4: Create web/templates/wizard/step2_financials.html**

```html
{% extends "base.html" %}
{% block title %}Step 2: Financial Data{% endblock %}
{% block content %}
{% include "wizard/step_indicator.html" %}

<div class="max-w-3xl mx-auto">
    <h2 class="text-xl font-bold text-gray-900 mb-4">Upload Financial Data</h2>

    <div class="bg-white p-6 rounded-lg shadow-sm border border-gray-200 mb-6">
        <div class="flex justify-between items-center mb-4">
            <p class="text-sm text-gray-600">Upload your financial data Excel file (.xlsx)</p>
            <a href="{{ url_for('wizard.download_template') }}"
               class="text-sm text-indigo-600 hover:text-indigo-800">Download Template</a>
        </div>

        <form hx-post="{{ url_for('wizard.upload_excel', filing_id=filing.id) }}"
              hx-target="#sheet-info"
              hx-encoding="multipart/form-data"
              hx-indicator="#upload-spinner">
            <input type="hidden" name="csrf_token" value="{{ csrf_token() }}">
            <div class="drop-zone" id="excel-drop">
                <input type="file" name="excel_file" accept=".xlsx,.xls" class="hidden"
                       onchange="this.closest('form').dispatchEvent(new Event('submit', {cancelable: true}))">
                <div class="text-gray-500">
                    <p class="text-lg mb-1">Drop Excel file here or click to browse</p>
                    <p class="text-sm">Accepts .xlsx and .xls files (max 16MB)</p>
                </div>
                <span id="upload-spinner" class="htmx-indicator text-indigo-600 mt-2">Uploading...</span>
            </div>
        </form>

        {% if filing.excel_path %}
        <div class="mt-3 text-sm text-green-600">
            Current file: {{ filing.excel_path.split('/')[-1] }}
        </div>
        {% endif %}
    </div>

    <!-- Sheet detection results -->
    <div id="sheet-info">
        {% if sheet_info %}
        {% include "wizard/partials/sheet_info.html" %}
        {% endif %}
    </div>

    <!-- Navigation -->
    <div class="flex justify-between mt-6">
        <a href="{{ url_for('wizard.step1', filing_id=filing.id) }}"
           class="text-gray-600 hover:text-gray-900 px-4 py-2">Back</a>
        <a href="{{ url_for('wizard.step3', filing_id=filing.id) }}"
           class="bg-indigo-600 text-white px-6 py-2 rounded-md hover:bg-indigo-700 font-medium
                  {% if not filing.excel_path %}opacity-50 pointer-events-none{% endif %}">
            Next
        </a>
    </div>
</div>
{% endblock %}
```

**Step 5: Create web/templates/wizard/partials/sheet_info.html**

```html
<div class="bg-white p-4 rounded-lg shadow-sm border border-gray-200">
    <h3 class="font-semibold text-gray-700 mb-3">Detected Sheets</h3>
    {% if sheet_info.get('error') %}
        <div class="text-red-600 text-sm">{{ sheet_info.error }}</div>
    {% else %}
        <div class="space-y-2">
            {% for sheet, count in sheet_info.items() %}
            <div class="flex items-center justify-between py-1">
                <span class="text-sm">
                    {% if count > 0 %}
                        <span class="text-green-600 mr-1">&#10003;</span>
                    {% else %}
                        <span class="text-gray-400 mr-1">&#10007;</span>
                    {% endif %}
                    {{ sheet|replace('_', ' ')|title }}
                </span>
                <span class="text-xs text-gray-500">{{ count }} row(s)</span>
            </div>
            {% endfor %}
        </div>
    {% endif %}
</div>
```

**Step 6: Create web/templates/wizard/step3_reports.html**

```html
{% extends "base.html" %}
{% block title %}Step 3: Reports{% endblock %}
{% block content %}
{% include "wizard/step_indicator.html" %}

<div class="max-w-3xl mx-auto">
    <h2 class="text-xl font-bold text-gray-900 mb-2">Upload Reports (Optional)</h2>
    <p class="text-sm text-gray-500 mb-6">Upload Word documents for text block disclosures.</p>

    <form method="POST" enctype="multipart/form-data">
        <input type="hidden" name="csrf_token" value="{{ csrf_token() }}">

        {% for label, field, current in [
            ("Director's Report", "docx_directors", filing.docx_directors_path),
            ("Auditor's Report", "docx_auditors", filing.docx_auditors_path),
            ("Accounting Policies", "docx_policies", filing.docx_policies_path),
        ] %}
        <div class="bg-white p-6 rounded-lg shadow-sm border border-gray-200 mb-4">
            <h3 class="font-semibold text-gray-700 mb-3">{{ label }}</h3>
            <div class="drop-zone">
                <input type="file" name="{{ field }}" accept=".docx,.doc" class="hidden">
                <p class="text-gray-500">Drop .docx here or click to browse</p>
            </div>
            {% if current %}
            <div class="mt-2 text-sm text-green-600">Uploaded: {{ current.split('/')[-1] }}</div>
            {% endif %}
        </div>
        {% endfor %}

        <div class="flex justify-between mt-6">
            <a href="{{ url_for('wizard.step2', filing_id=filing.id) }}"
               class="text-gray-600 hover:text-gray-900 px-4 py-2">Back</a>
            <button type="submit"
                    class="bg-indigo-600 text-white px-6 py-2 rounded-md hover:bg-indigo-700 font-medium">
                Next
            </button>
        </div>
    </form>
</div>
{% endblock %}
```

**Step 7: Create web/templates/wizard/step4_validate.html**

```html
{% extends "base.html" %}
{% block title %}Step 4: Validate{% endblock %}
{% block content %}
{% include "wizard/step_indicator.html" %}

<div class="max-w-3xl mx-auto">
    <div class="flex justify-between items-center mb-4">
        <h2 class="text-xl font-bold text-gray-900">Validation Results</h2>
        <button hx-post="{{ url_for('wizard.run_validation', filing_id=filing.id) }}"
                hx-target="#validation-results"
                hx-indicator="#validate-spinner"
                class="text-sm bg-indigo-50 text-indigo-600 px-3 py-1 rounded hover:bg-indigo-100">
            Re-validate
            <span id="validate-spinner" class="htmx-indicator">...</span>
        </button>
    </div>

    <div id="validation-results">
        {% if validation %}
        {% include "wizard/partials/validation_results.html" %}
        {% else %}
        <div class="bg-yellow-50 p-4 rounded-lg border border-yellow-200 text-yellow-700">
            No validation results. Make sure financial data is uploaded.
        </div>
        {% endif %}
    </div>

    <div class="flex justify-between mt-6">
        <a href="{{ url_for('wizard.step3', filing_id=filing.id) }}"
           class="text-gray-600 hover:text-gray-900 px-4 py-2">Back</a>
        <a href="{{ url_for('wizard.step5', filing_id=filing.id) }}"
           class="bg-indigo-600 text-white px-6 py-2 rounded-md hover:bg-indigo-700 font-medium">
            Generate XBRL
        </a>
    </div>
</div>
{% endblock %}
```

**Step 8: Create web/templates/wizard/partials/validation_results.html**

```html
<!-- Stats -->
<div class="grid grid-cols-2 md:grid-cols-4 gap-3 mb-6">
    <div class="bg-white p-3 rounded-lg border border-gray-200 text-center">
        <div class="text-xs text-gray-500">Facts</div>
        <div class="text-lg font-bold">{{ validation.fact_count }}</div>
    </div>
    <div class="bg-white p-3 rounded-lg border border-gray-200 text-center">
        <div class="text-xs text-gray-500">Contexts</div>
        <div class="text-lg font-bold">{{ validation.context_count }}</div>
    </div>
    <div class="bg-white p-3 rounded-lg border border-gray-200 text-center">
        <div class="text-xs text-gray-500">Errors</div>
        <div class="text-lg font-bold text-red-600">{{ validation.errors|length }}</div>
    </div>
    <div class="bg-white p-3 rounded-lg border border-gray-200 text-center">
        <div class="text-xs text-gray-500">Warnings</div>
        <div class="text-lg font-bold text-yellow-600">{{ validation.warnings|length }}</div>
    </div>
</div>

<!-- Overall status -->
{% if validation.is_valid %}
<div class="bg-green-50 p-4 rounded-lg border border-green-200 mb-4">
    <span class="text-green-700 font-medium">Validation passed - ready to generate.</span>
</div>
{% else %}
<div class="bg-red-50 p-4 rounded-lg border border-red-200 mb-4">
    <span class="text-red-700 font-medium">Validation has errors. You can still generate, but review issues below.</span>
</div>
{% endif %}

<!-- Errors -->
{% if validation.errors %}
<div class="bg-white rounded-lg border border-red-200 mb-4">
    <div class="px-4 py-2 bg-red-50 border-b border-red-200 font-medium text-red-700 text-sm">
        Errors ({{ validation.errors|length }})
    </div>
    <div class="divide-y divide-gray-100">
        {% for err in validation.errors %}
        <div class="px-4 py-2 text-sm">
            <span class="font-mono text-xs text-red-500 mr-2">{{ err.code }}</span>
            {{ err.message }}
            {% if err.element %}<span class="text-xs text-gray-400 ml-1">({{ err.element }})</span>{% endif %}
        </div>
        {% endfor %}
    </div>
</div>
{% endif %}

<!-- Warnings -->
{% if validation.warnings %}
<div class="bg-white rounded-lg border border-yellow-200 mb-4">
    <div class="px-4 py-2 bg-yellow-50 border-b border-yellow-200 font-medium text-yellow-700 text-sm">
        Warnings ({{ validation.warnings|length }})
    </div>
    <div class="divide-y divide-gray-100">
        {% for warn in validation.warnings %}
        <div class="px-4 py-2 text-sm">
            <span class="font-mono text-xs text-yellow-500 mr-2">{{ warn.code }}</span>
            {{ warn.message }}
        </div>
        {% endfor %}
    </div>
</div>
{% endif %}

<!-- Info -->
{% if validation.info %}
<div class="bg-white rounded-lg border border-blue-200">
    <div class="px-4 py-2 bg-blue-50 border-b border-blue-200 font-medium text-blue-700 text-sm">
        Info ({{ validation.info|length }})
    </div>
    <div class="divide-y divide-gray-100">
        {% for info in validation.info %}
        <div class="px-4 py-2 text-sm text-gray-600">{{ info.message }}</div>
        {% endfor %}
    </div>
</div>
{% endif %}
```

**Step 9: Create web/templates/wizard/step5_generate.html**

```html
{% extends "base.html" %}
{% block title %}Step 5: Generate XBRL{% endblock %}
{% block content %}
{% include "wizard/step_indicator.html" %}

<div class="max-w-3xl mx-auto">
    {% if filing.status == 'generated' and filing.output_xml_path %}
    <!-- Success state -->
    <div class="bg-white p-8 rounded-lg shadow-sm border border-gray-200 text-center">
        <div class="text-green-500 text-5xl mb-4">&#10003;</div>
        <h2 class="text-xl font-bold text-gray-900 mb-2">XBRL Generated Successfully</h2>
        <p class="text-gray-500 mb-6">{{ filing.company.name }} - FY {{ filing.financial_year }}</p>

        <div class="grid grid-cols-3 gap-4 max-w-sm mx-auto mb-6">
            <div>
                <div class="text-2xl font-bold text-gray-900">{{ filing.fact_count }}</div>
                <div class="text-xs text-gray-500">Facts</div>
            </div>
            <div>
                <div class="text-2xl font-bold text-gray-900">{{ filing.context_count }}</div>
                <div class="text-xs text-gray-500">Contexts</div>
            </div>
            <div>
                <div class="text-2xl font-bold text-gray-900">{{ filing.status }}</div>
                <div class="text-xs text-gray-500">Status</div>
            </div>
        </div>

        <div class="space-x-3">
            <a href="{{ url_for('wizard.download', filing_id=filing.id) }}"
               class="inline-block bg-indigo-600 text-white px-6 py-2 rounded-md hover:bg-indigo-700 font-medium">
                Download XML
            </a>
            <a href="{{ url_for('dashboard.index') }}"
               class="inline-block bg-gray-100 text-gray-700 px-6 py-2 rounded-md hover:bg-gray-200">
                Dashboard
            </a>
        </div>
    </div>

    {% else %}
    <!-- Generate state -->
    <div class="bg-white p-8 rounded-lg shadow-sm border border-gray-200 text-center">
        <h2 class="text-xl font-bold text-gray-900 mb-2">Ready to Generate</h2>
        <p class="text-gray-500 mb-6">{{ filing.company.name }} - FY {{ filing.financial_year }}</p>

        <form method="POST">
            <input type="hidden" name="csrf_token" value="{{ csrf_token() }}">
            <button type="submit"
                    class="bg-indigo-600 text-white px-8 py-3 rounded-md hover:bg-indigo-700 font-medium text-lg">
                Generate XBRL
            </button>
        </form>
    </div>
    {% endif %}

    <div class="flex justify-between mt-6">
        <a href="{{ url_for('wizard.step4', filing_id=filing.id) }}"
           class="text-gray-600 hover:text-gray-900 px-4 py-2">Back to Validation</a>
    </div>
</div>
{% endblock %}
```

**Step 10: Verify the full wizard flow**

```bash
python run.py
```

1. Register/login
2. Click "New Filing"
3. Fill Step 1 with sample data → Save & Next
4. Upload Excel template → Next
5. Skip Step 3 → Next
6. View validation results → Generate
7. Download XML

**Step 11: Commit**

```bash
git add web/routes/wizard.py web/templates/wizard/
git commit -m "feat: add 5-step wizard with company form, upload, validate, generate"
```

---

## Task 8: End-to-End Smoke Test

**Step 1: Start the app**

```bash
python run.py
```

**Step 2: Test the full flow manually**

1. Visit http://127.0.0.1:5000/auth/register — create account
2. Visit http://127.0.0.1:5000/ — see empty dashboard
3. Click "New Filing" — fill Step 1 with data from `xbrl_generator/templates/sample_company_config.json`
4. Step 2 — upload `xbrl_generator/templates/financial_data_template.xlsx`
5. Step 3 — skip (click Next)
6. Step 4 — view validation results
7. Step 5 — click Generate, then Download
8. Open downloaded XML in browser — verify it has `<xbrli:xbrl>` root element
9. Visit dashboard — verify filing shows as "generated"

**Step 3: Fix any issues found during smoke test**

Debug and fix issues encountered.

**Step 4: Commit**

```bash
git add -A
git commit -m "fix: smoke test fixes for full wizard flow"
```

---

## Summary of Tasks

| Task | Description | Key Files |
|------|-------------|-----------|
| 1 | Project scaffolding & deps | `web/app.py`, `web/config.py`, `run.py` |
| 2 | Database models | `web/models/user.py`, `company.py`, `filing.py` |
| 3 | Base template & static | `web/templates/base.html`, CSS, JS |
| 4 | Auth routes | `web/routes/auth.py`, login/register templates |
| 5 | Dashboard routes | `web/routes/dashboard.py`, dashboard templates |
| 6 | Filing service | `web/services/filing_service.py`, `upload_service.py` |
| 7 | Wizard (Steps 1-5) | `web/routes/wizard.py`, 5 step templates + partials |
| 8 | End-to-end smoke test | Manual testing of full flow |
