# XBRL Generator Web UI - Design Document

**Date:** 2026-03-19
**Status:** Approved
**Goal:** Build a Flask web app with multi-step wizard UI for XBRL generation, designed to evolve into a paid SaaS product.

---

## Architecture

Flask backend wrapping the existing `xbrl_generator` Python package. Jinja2 templates with HTMX for interactivity. Tailwind CSS via CDN for styling. PostgreSQL for multi-tenant data. Local file storage (swappable to S3).

```
Browser (HTMX) → Flask App → xbrl_generator (existing)
                    ↕
              PostgreSQL + File Store
```

Key constraint: the existing `xbrl_generator/` package stays untouched. The web app wraps it via a service layer.

---

## Database Schema

### Users
- id (UUID, PK)
- email (unique)
- password_hash
- name
- firm_name
- phone
- plan (free / basic / pro)
- stripe_customer_id (nullable)
- created_at, updated_at

### Companies
- id (UUID, PK)
- user_id (FK → Users)
- cin (unique per user)
- name
- config_json (full CompanyConfig as JSON)
- created_at, updated_at

### Filings
- id (UUID, PK)
- company_id (FK → Companies)
- financial_year (e.g. "2024-25")
- status (draft / validating / generated / failed)
- excel_path
- docx_directors_path (optional)
- docx_auditors_path (optional)
- output_xml_path
- validation_result (JSON)
- context_count, fact_count
- created_at, updated_at

---

## Wizard Flow (5 Steps)

### Step 1: Company Details
Form with CIN, name, address, incorporation date, ROC, reporting period dates. Dynamic add/remove for directors, shareholders, auditor. CIN validation on blur via HTMX. Saves to Companies table as config_json.

### Step 2: Financial Data Upload
Drag-drop Excel upload. Server detects sheets and returns preview (sheet names + row counts). Download template button. Stores file and creates Filing record with status=draft.

### Step 3: Reports (Optional)
Drag-drop uploads for Director's Report, Auditor's Report, Accounting Policies (DOCX files). Stored for future use when DOCX parser is implemented.

### Step 4: Review & Validate
Triggers server-side validation via xbrl_generator's BusinessRulesValidator. Displays errors/warnings/info with color coding. Shows balance sheet equation check, mandatory element checklist, fact/context counts.

### Step 5: Generate & Download
Calls xbrl_generator.generate() and stores output XML. Shows generation summary (facts, contexts, file size). Download XML button. Links to filing history.

### HTMX Interactions
- CIN validation: `hx-get` on blur
- File uploads: `hx-post` with `hx-indicator` for progress
- Dynamic rows (directors etc): `hx-post`/`hx-delete` to add/remove
- Validation: `hx-post` swaps in results partial
- Generate: `hx-post` with loading spinner, swaps in download section

---

## Project Structure

```
XBRL-Final-Execution/
├── xbrl_generator/              # Existing (untouched)
├── web/
│   ├── app.py                   # Flask app factory
│   ├── config.py                # Settings (dev/prod/test)
│   ├── extensions.py            # SQLAlchemy, Login, Migrate
│   ├── models/
│   │   ├── user.py
│   │   ├── company.py
│   │   └── filing.py
│   ├── routes/
│   │   ├── auth.py              # Login, register, logout
│   │   ├── dashboard.py         # Company list, filing history
│   │   └── wizard.py            # 5-step wizard
│   ├── services/
│   │   ├── filing_service.py    # Wraps xbrl_generator
│   │   ├── upload_service.py    # File handling
│   │   └── payment_service.py   # Stripe stub
│   ├── templates/
│   │   ├── base.html
│   │   ├── auth/
│   │   ├── dashboard/
│   │   └── wizard/
│   ├── static/
│   │   ├── css/style.css
│   │   └── js/wizard.js
│   └── uploads/                 # Gitignored file storage
├── migrations/
├── requirements.txt
├── .env
└── run.py
```

---

## Tech Stack

- **Backend:** Flask, Flask-SQLAlchemy, Flask-Migrate, Flask-Login, Flask-WTF
- **Frontend:** Jinja2 + HTMX + Tailwind CSS (CDN)
- **Database:** SQLite (dev) / PostgreSQL (prod)
- **Auth:** Flask-Login with email/password
- **Payments:** Stripe (Phase 3)
- **Deploy:** Gunicorn + Railway/Render

---

## Dependencies (new)

```
flask
flask-sqlalchemy
flask-migrate
flask-login
flask-wtf
psycopg2-binary
python-dotenv
gunicorn
```

---

## Phasing

### Phase 1 - MVP (Current)
- Auth (register, login, logout)
- Dashboard (companies + filings list)
- Full 5-step wizard
- Company config form with dynamic rows
- Excel upload with sheet detection
- DOCX upload (stored only)
- Validation results display
- XBRL generation + download
- Filing history with re-download
- SQLite for dev

### Phase 2 - Production Ready
- PostgreSQL migration
- Deploy to Railway/Render
- Email verification, password reset
- S3 file storage
- Error logging (Sentry)
- Rate limiting

### Phase 3 - SaaS
- Stripe subscriptions (free: 2 filings/month, paid: unlimited)
- Team accounts (CA firm with users)
- Bulk filing
- Filing comparison (year-over-year diff)
- PDF validation report
- Admin dashboard

### Explicitly deferred
- DOCX parsing logic
- XSD schema validation
- Element mapping expansion
- Mobile responsiveness
- Real-time collaboration
