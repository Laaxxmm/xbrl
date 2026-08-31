"""Authentication routes: login, logout, register."""

from flask import (Blueprint, current_app, render_template, request,
                   redirect, url_for, flash)
from flask_login import login_user, logout_user

from app import db as appdb
from app.auth import User
from app import limiter

bp = Blueprint("auth", __name__, url_prefix="")


@bp.route("/login", methods=["GET", "POST"])
@limiter.limit("10/minute")
def login():
    if request.method == "POST":
        username = (request.form.get("username") or "").strip()
        password = request.form.get("password") or ""
        if not username or not password:
            flash("Username and password are required.", "error")
            return render_template("login.html")
        con = appdb.connect(current_app.config["APP_DB"])
        user_dict = appdb.authenticate_user(con, username, password)
        con.close()
        if user_dict is None:
            flash("Invalid username or password.", "error")
            return render_template("login.html")
        user = User(user_dict)
        login_user(user, remember=True, duration=current_app.config.get('PERMANENT_SESSION_LIFETIME'))
        return redirect(url_for("wizard.dashboard"))
    return render_template("login.html")


@bp.route("/logout", methods=["POST"])
def logout():
    logout_user()
    return redirect(url_for("auth.login"))


@bp.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        username = (request.form.get("username") or "").strip()
        email = (request.form.get("email") or "").strip()
        password = request.form.get("password") or ""
        confirm = request.form.get("confirm_password") or ""
        firm_name = (request.form.get("firm_name") or "").strip()
        errors = []
        if not username or len(username) < 3:
            errors.append("Username must be at least 3 characters.")
        if not email or "@" not in email:
            errors.append("A valid email is required.")
        if not password or len(password) < 8:
            errors.append("Password must be at least 8 characters.")
        if password != confirm:
            errors.append("Passwords do not match.")
        if not firm_name:
            errors.append("Firm name is required.")
        if errors:
            for e in errors:
                flash(e, "error")
            return render_template("login.html", register=True, form=request.form)
        import bcrypt
        pw_hash = bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")
        con = appdb.connect(current_app.config["APP_DB"])
        try:
            user_dict = appdb.create_user(con, username, email, pw_hash, firm_name)
        except Exception as exc:
            con.close()
            if "UNIQUE constraint" in str(exc):
                flash("Username or email already exists.", "error")
            else:
                flash("Registration failed. Please try again.", "error")
            return render_template("login.html", register=True, form=request.form)
        con.close()
        user = User(user_dict)
        login_user(user, remember=True, duration=current_app.config.get('PERMANENT_SESSION_LIFETIME'))
        flash("Account created successfully.", "success")
        return redirect(url_for("wizard.dashboard"))
    return render_template("login.html", register=True)
