import os
import re
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path

import click
from flask import (
    Flask,
    abort,
    flash,
    g,
    redirect,
    render_template,
    request,
    session,
    jsonify,
)
from werkzeug.security import generate_password_hash, check_password_hash
from storage import Local, Dynamo, record, Conflict

GROUPS = "A+ A- B+ B- AB+ AB- O+ O-".split()
IST = timezone(timedelta(hours=5, minutes=30))


def now():
    return datetime.now(IST).strftime("%Y-%m-%dT%H:%M")


def uid():
    return secrets.token_hex(12)


def require(test, message="Please check the details and try again."):
    if not test:
        raise ValueError(message)


def field(key, limit=80):
    s = request.form.get(key, "").strip()
    require(0 < len(s) <= limit and s.isprintable(), "Check the " + key + " field.")
    return s


def choice(key, options):
    s = field(key)
    require(s in options)
    return s


def future():
    s = field("time")
    try:
        parsed = datetime.strptime(s, "%Y-%m-%dT%H:%M")
    except ValueError:
        raise ValueError("Enter a valid date and time.") from None
    require(
        parsed.strftime("%Y-%m-%dT%H:%M") == s and s > now(),
        "Choose a future time in IST.",
    )
    return s


def account(email, password, name, role, group=""):
    require(
        re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email) and len(email) <= 160,
        "Enter a valid email address.",
    )
    require(12 <= len(password) <= 128, "Use 12 to 128 characters for your password.")
    return record(
        "user",
        email,
        name=name,
        role=role,
        group=group,
        password=generate_password_hash(password),
        active=True,
        alerts=False,
    )


def create_app(store=None):
    app = Flask(__name__)
    table = os.getenv("BB_TABLE")
    secret = os.getenv("BB_SECRET", "")
    if table and len(secret) < 40:
        raise RuntimeError("Set a strong BB_SECRET for AWS.")
    if not secret:
        folder = Path(app.instance_path)
        folder.mkdir(exist_ok=True, mode=0o700, parents=True)
        file = folder / "key"
        if not file.exists():
            file.write_text(secrets.token_hex(32))
        secret = file.read_text()
    app.config.update(
        SECRET_KEY=secret,
        SESSION_COOKIE_SECURE=bool(table),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        PERMANENT_SESSION_LIFETIME=timedelta(minutes=30),
        MAX_CONTENT_LENGTH=16384,
    )
    app.jinja_env.globals.update(
        groups=GROUPS, centre=os.getenv("BB_CENTRE", "Main donation centre")
    )
    db = store or (
        Dynamo(table, os.getenv("AWS_DEFAULT_REGION", "ap-south-1"))
        if table
        else Local(os.getenv("BB_DB", "bloodbridge.db"))
    )

    @app.cli.command("create-admin")
    @click.option("--email", prompt=True)
    @click.password_option()
    def create_admin(email, password):
        try:
            db.commit(account(email.strip().lower(), password, "Coordinator", "admin"))
        except Conflict:
            raise click.ClickException("Email already registered.")
        except ValueError as e:
            raise click.ClickException(str(e))
        click.echo("Administrator created.")

    @app.before_request
    def protect():
        if request.endpoint in ("static", "health"):
            return
        if request.method == "POST" and (
            not session.get("csrf") or session["csrf"] != request.form.get("csrf")
        ):
            abort(400, "Session expired. Reload the page and try again.")
        session.setdefault("csrf", uid())
        g.user = db.get("user", session["email"]) if "email" in session else None
        if not g.user:
            admins = [u for u in db.list("user") if u["role"] == "admin"]
            if admins:
                g.user = admins[0]
            else:
                g.user = account(
                    "coordinator@bloodbridge.local",
                    "BloodBridge123!",
                    "Coordinator",
                    "admin",
                )
                db.commit(g.user)
            session["email"] = g.user["id"]
        if g.user and not g.user["active"]:
            session.clear()
            return redirect("/")

    @app.after_request
    def headers(r):
        r.headers.update(
            {
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
                "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'",
            }
        )
        return r

    @app.errorhandler(Conflict)
    def conflict(e):
        flash(
            "Record already exists or has changed. Refresh and check before retrying.",
            "error",
        )
        return redirect("/")

    @app.errorhandler(ValueError)
    def invalid(e):
        flash(str(e), "error")
        return redirect("/register" if request.path == "/register" else "/")

    @app.get("/health")
    def health():
        db.get("health", "probe")
        return {"status": "ok"}

    @app.post("/login")
    @app.post("/register")
    def auth():
        if request.path in ("/login", "/register"):
            if request.path == "/login":
                email = field("email", 160).lower()
                password = request.form.get("password", "")
                user = db.get("user", email)
                require(
                    user
                    and user["active"]
                    and check_password_hash(user["password"], password),
                    "Sign-in failed. Check your credentials or contact the centre.",
                )
                session.clear()
                session.permanent = True
                session.update(email=email, csrf=uid())
                return redirect("/")
        email = field("email", 160).lower()
        password = request.form.get("password", "")
        if request.path == "/register":
            role = choice("role", ["donor", "recipient"])
            group = choice("group", GROUPS) if role == "donor" else ""
            user = account(email, password, field("name", 50), role, group)
            db.commit(user)
        else:
            user = db.get("user", email)
            require(
                user
                and user["active"]
                and check_password_hash(user["password"], password),
                "Sign-in failed. Check your credentials or contact the centre.",
            )
        session.clear()
        session.permanent = True
        session.update(email=email, csrf=uid())
        return redirect("/")

    @app.post("/logout")
    def logout():
        session.clear()
        return redirect("/")

    def alerts():
        u = g.user
        if u["role"] == "recipient" or (u["role"] == "donor" and not u["alerts"]):
            return []
        return [
            r["group"]
            for r in db.list("request")
            if r["priority"] == "Urgent"
            and (
                r["status"] in ("Pending", "Verified")
                if u["role"] == "admin"
                else r["status"] == "Verified" and r["group"] == u["group"]
            )
        ]

    @app.get("/alerts")
    def notify():
        return jsonify(alerts())

    @app.get("/")
    def home():
        u = g.user
        if not u:
            return render_template("auth.html", signup=request.path == "/register")
        admin = u["role"] == "admin"
        t = now()
        reqs = (
            [r for r in db.list("request") if admin or r["owner"] == u["id"]]
            if u["role"] != "donor"
            else []
        )
        reqs.sort(
            key=lambda r: (
                r["status"] not in ("Pending", "Verified"),
                r["priority"] != "Urgent",
                r["created"],
            )
        )
        slots = (
            [
                s
                for s in db.list("slot")
                if admin
                or s["owner"] == u["id"]
                or (s["status"] == "Open" and s["id"] > t)
            ]
            if u["role"] != "recipient"
            else []
        )
        units = sorted(db.list("unit"), key=lambda i: i["expiry"]) if admin else []
        stock = {
            b: [
                i
                for i in units
                if i["group"] == b and i["status"] == "Available" and i["expiry"] > t
            ]
            for b in GROUPS
        }
        return render_template(
            "desk.html",
            token=uid(),
            u=u,
            admin=admin,
            reqs=reqs,
            stock=stock,
            units=units,
            slots=sorted(slots, key=lambda s: s["id"]),
            t=t,
            urgent=alerts(),
            donors=(
                [d for d in db.list("user") if d["role"] == "donor"] if admin else []
            ),
            logs=(
                sorted(db.list("audit"), key=lambda i: i["at"], reverse=True)[:50]
                if admin
                else []
            ),
        )

    @app.post("/action")
    def action():
        u = g.user
        actor = u["id"]
        op = field("op")
        allowed = {
            "donor": ["book", "cancel", "alerts"],
            "recipient": ["submit", "withdraw"],
            "admin": [
                "publish",
                "close",
                "complete",
                "cancel",
                "verify",
                "decline",
                "issue",
                "add",
                "discard",
                "toggle",
            ],
        }
        if op not in allowed[u["role"]]:
            abort(403)

        def load(kind):
            row = db.get(kind, field("id", 160))
            require(
                row and str(row["rev"]) == field("rev"),
                "This record changed. Check the latest status.",
            )
            return row

        def save(row, *others):
            log = record(
                "audit",
                uid(),
                at=datetime.now(IST).isoformat(),
                actor=actor,
                action=op,
                target=row["id"],
            )
            db.commit(row, *others, log)

        if op == "submit":
            n = field("units")
            require(re.fullmatch("[a-f0-9]{24}", field("token")))
            require(n in [str(i) for i in range(1, 21)], "Enter 1 to 20 units.")
            save(
                record(
                    "request",
                    field("token"),
                    group=choice("group", GROUPS),
                    units=int(n),
                    hospital=field("hospital"),
                    priority=choice("priority", ["Routine", "Urgent"]),
                    owner=actor,
                    created=now(),
                    status="Pending",
                )
            )
        elif op in ("verify", "decline", "withdraw", "issue"):
            r = load("request")
            require(r["status"] in ("Pending", "Verified"))
            if op == "withdraw" and actor != r["owner"]:
                abort(403)
            if op == "issue":
                require(r["status"] == "Verified" and field("confirmed") == "yes")
                ids = field("codes", 800).upper().split()
                require(
                    len(set(ids)) == len(ids) == r["units"],
                    "Enter exactly the requested number of distinct unit IDs.",
                )
                rows = [db.get("unit", code) for code in ids]
                require(
                    all(
                        i
                        and i["status"] == "Available"
                        and i["expiry"] > now()
                        and i["group"] == r["group"]
                        for i in rows
                    ),
                    "Check each unit ID, group, availability and expiry.",
                )
                for i in rows:
                    i.update(status="Issued", request=r["id"])
                r.update(status="Issued", codes=ids)
                save(r, *rows)
            else:
                require(op != "verify" or r["status"] == "Pending")
                r["status"] = {
                    "verify": "Verified",
                    "decline": "Declined",
                    "withdraw": "Withdrawn",
                }[op]
                save(r)
        elif op == "publish":
            save(record("slot", future(), owner="", status="Open"))
        elif op in ("book", "complete", "cancel", "close"):
            s = load("slot")
            if op == "book":
                require(s["status"] == "Open" and s["id"] > now(), "Slot unavailable.")
                require(not u.get("booking"), "Cancel your current booking first.")
                s.update(owner=actor, status="Booked")
                u["booking"] = s["id"]
                save(s, u)
            elif op == "close":
                require(s["status"] == "Open")
                s["status"] = "Closed"
                save(s)
            else:
                require(s["status"] == "Booked")
                if u["role"] == "donor" and actor != s["owner"]:
                    abort(403)
                donor = db.get("user", s["owner"])
                require(donor["booking"] == s["id"])
                donor["booking"] = ""
                if op == "complete":
                    require(s["id"] <= now(), "This visit has not started yet.")
                    s["status"] = "Completed"
                else:
                    s.update(status="Open" if s["id"] > now() else "Closed", owner="")
                save(s, donor)
        elif op == "add":
            code = field("code", 32).upper()
            require(
                re.fullmatch("[A-Z0-9_-]{3,32}", code),
                "Use 3–32 letters, digits, underscores or hyphens.",
            )
            require(field("confirmed") == "yes")
            save(
                record(
                    "unit",
                    code,
                    group=choice("group", GROUPS),
                    expiry=future(),
                    status="Available",
                )
            )
        elif op == "discard":
            unit = load("unit")
            require(unit["status"] == "Available")
            unit.update(status="Discarded", reason=field("reason"))
            save(unit)
        elif op == "toggle":
            d = load("user")
            require(
                d["role"] == "donor" and not d.get("booking"),
                "Resolve any current booking first.",
            )
            d["active"] = not d["active"]
            save(d)
        else:
            u["alerts"] = not u["alerts"]
            save(u)
        flash("Changes saved.")
        return redirect(
            "/#"
            + {
                "publish": "visits",
                "complete": "visits",
                "cancel": "visits",
                "close": "visits",
                "add": "inventory",
                "discard": "inventory",
                "toggle": "donors",
            }.get(op, "overview")
        )

    return app


if __name__ == "__main__":
    create_app().run()
