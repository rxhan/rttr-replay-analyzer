"""Pages for the operator: queue, workers, RTTR versions. Only for the own network, never for the internet.

Everything about jobs comes from the public site (API: web/admin_api.py) with ADMIN_TOKEN, the RTTR builds are those of
this machine. The password is set on the command line, so nobody can take over a fresh installation in the browser:

    docker compose exec admin python admin.py password
"""
from __future__ import annotations

import functools
import getpass
import hashlib
import ipaddress
import os
import re
import secrets
import shutil
import sys
import threading
import time
from datetime import timedelta

from flask import Flask, abort, jsonify, redirect, render_template, request, session
from werkzeug.exceptions import HTTPException
from werkzeug.security import check_password_hash, generate_password_hash

import worker

DATA = os.environ.get("ADMIN_DATA", "/admin")
LOGS = os.environ.get("BUILD_LOGS", "/cache/logs")
PASSWORD, KEY = os.path.join(DATA, "password"), os.path.join(DATA, "key")
MIN_LENGTH = 10
MAX_FAILS, LOCK_SECONDS = 5, 60
REV = re.compile(r"[0-9a-f]{8}")


def write_private(path, text):
    tmp = path + ".tmp"
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


def read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


app = Flask(__name__)
app.config.update(SESSION_COOKIE_NAME="rttr_admin", SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Strict",
                  PERMANENT_SESSION_LIFETIME=timedelta(hours=12), MAX_CONTENT_LENGTH=64 * 1024)
if not read(KEY):
    write_private(KEY, secrets.token_hex(32))
app.secret_key = read(KEY)
fails, lock = [], threading.Lock()


@app.before_request
def only_own_network():
    if not ipaddress.ip_address(request.remote_addr or "0.0.0.0").is_private:
        abort(403, "Nur aus dem eigenen Netz erreichbar.")
    # A foreign page open in the same browser must not act here
    if request.method != "GET" and request.headers.get("Sec-Fetch-Site", "same-origin") != "same-origin":
        abort(403, "Anfrage von einer fremden Seite.")
    if request.method != "GET" and request.headers.get("Origin", request.host_url).rstrip("/") != request.host_url.rstrip("/"):
        abort(403, "Anfrage von einer fremden Seite.")


@app.after_request
def headers(resp):
    resp.headers["Content-Security-Policy"] = ("default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
                                               "img-src data:; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "same-origin"  # no-referrer would turn the Origin of forms into "null"
    if not request.path.startswith("/static/"):
        resp.headers["Cache-Control"] = "no-store"
    return resp


@app.errorhandler(HTTPException)
def http_error(e):
    if request.path.startswith("/api/"):
        return jsonify(error=e.description), e.code
    return render_template("login.html", error=e.description, ready=bool(read(PASSWORD))), e.code


def stamp():
    """Ends all sessions when the password changes."""
    return hashlib.sha256(read(PASSWORD).encode()).hexdigest()[:16]


def private(view):
    @functools.wraps(view)
    def inner(*args, **kw):
        if not read(PASSWORD) or session.get("login") != stamp():
            if request.path.startswith("/api/"):
                abort(401, "Bitte neu anmelden.")
            return redirect("/login")
        return view(*args, **kw)
    return inner


@app.get("/login")
def login_page():
    return render_template("login.html", error=None, ready=bool(read(PASSWORD)))


@app.post("/login")
def login():
    with lock:  # one at a time, so parallel guesses do not get around the limit
        fails[:] = [t for t in fails if t > time.monotonic() - LOCK_SECONDS]
        if len(fails) >= MAX_FAILS:
            abort(429, "Zu viele Versuche. Bitte warte eine Minute.")
        known = read(PASSWORD)
        if not known or not check_password_hash(known, request.form.get("password", "")):
            fails.append(time.monotonic())
            abort(401, "Das Passwort stimmt nicht.")
        fails.clear()
    session.clear()
    session.permanent = True
    session["login"] = stamp()
    return redirect("/", 303)


@app.post("/logout")
def logout():
    session.clear()
    return redirect("/login", 303)


@app.get("/")
@private
def index():
    return render_template("admin.html", site=os.environ.get("SERVER_URL", "").rstrip("/"))


# ---------------------------------------------------------------- public site

def call(method, path, data=None):
    token = os.environ.get("ADMIN_TOKEN", "").strip()
    if not token:
        abort(502, "ADMIN_TOKEN fehlt in .env. Auf dem Server erzeugen: docker compose exec web python workers.py admin")
    try:
        server = worker.Server(os.environ.get("SERVER_URL", ""), token, os.environ.get("ALLOW_HTTP") == "1", area="admin")
        return server.call(method, path, data, limit=8 * worker.MB)
    except SystemExit as e:
        abort(502, str(e))
    except worker.Rejected as e:
        abort(409, e.detail or f"Der Server lehnt das ab ({e}).")
    except (worker.Unreachable, worker.Gone) as e:
        abort(502, f"Der öffentliche Server antwortet nicht: {e}")


# ---------------------------------------------------------------- RTTR versions of this machine

def builds():
    ready, failed = worker.local_engines()
    try:
        logs = sorted(((os.path.getmtime(os.path.join(LOGS, n)), n) for n in os.listdir(LOGS) if n.endswith(".log")),
                      reverse=True)
    except OSError:
        logs = []
    last = {}
    for t, n in logs:
        last.setdefault(n[:8], t)
    try:
        wanted = [n for n in os.listdir(worker.REQUESTS) if REV.fullmatch(n)]
    except OSError:
        wanted = []
    rows = [{"revision": r, "date": d, "state": "ready"} for r, d in ready.items()]
    rows += [{"revision": r, "error": why, "state": "failed"} for r, why in failed.items()]
    rows += [{"revision": r, "state": "building"} for r in wanted if r not in ready and r not in failed]
    for r in rows:
        r["log"] = last.get(r["revision"])
    order = {"building": 0, "failed": 1, "ready": 2}
    rows.sort(key=lambda r: r.get("date", ""), reverse=True)
    return sorted(rows, key=lambda r: order[r["state"]])


@app.get("/api/state")
@private
def state():
    disk = shutil.disk_usage(worker.ENGINES)
    out = {"builds": builds(), "local_disk": {"free": disk.free, "total": disk.total}, "server": None, "error": None}
    try:
        out["server"] = call("GET", "state")
    except HTTPException as e:
        out["error"] = e.description  # the local part is useful all the same
    return jsonify(out)


@app.get("/api/log/<rev>")
@private
def build_log(rev):
    names = [n for n in os.listdir(LOGS) if n.endswith(".log") and n[:8] == rev] if REV.fullmatch(rev) else []
    if not names:
        abort(404, "Dazu gibt es kein Protokoll.")
    newest = max((os.path.join(LOGS, n) for n in names), key=os.path.getmtime)
    with open(newest, "rb") as f:
        f.seek(max(0, os.path.getsize(newest) - 60000))
        return jsonify(text=f.read().decode("utf-8", "replace"))


@app.post("/api/do")
@private
def do():
    data = request.get_json()  # any other content type is refused
    action, target = data.get("action"), str(data.get("target", ""))
    if action in ("cancel", "front", "retry", "delete"):
        if not re.fullmatch(r"[\w-]{10,60}", target):
            abort(400, "Ungültiger Auftrag.")
        return jsonify(call("DELETE", f"jobs/{target}") if action == "delete" else call("POST", f"jobs/{target}/{action}", {}))
    if action == "add_worker":
        return jsonify(call("POST", "workers", {"name": target}))
    if action == "remove_worker":
        if not re.fullmatch(r"[\w.-]{1,40}", target) or not target.strip("."):
            abort(400, "Ungültiger Name.")
        return jsonify(call("DELETE", "workers/" + worker.urllib.parse.quote(target)))
    if action in ("paused", "uploads_closed"):
        return jsonify(call("POST", "settings", {action: data.get("value") is True}))
    if action == "build":
        rev = target.strip().lower()[:8]
        if not REV.fullmatch(rev):
            abort(400, "Eine Revision besteht aus mindestens 8 Zeichen 0-9 und a-f.")
        if rev in worker.local_engines()[0]:
            abort(409, "Diese Version ist schon vorhanden.")
        worker.remove(os.path.join(worker.ENGINES, rev + ".failed"))
        open(os.path.join(worker.REQUESTS, rev), "w").close()
        return jsonify()
    abort(400, "Unbekannte Aktion.")


def set_password():
    first = getpass.getpass(f"Neues Passwort (mindestens {MIN_LENGTH} Zeichen): ")
    if len(first) < MIN_LENGTH:
        return "Zu kurz, nichts geändert."
    if first != getpass.getpass("Noch einmal: "):
        return "Die Eingaben sind verschieden, nichts geändert."
    write_private(PASSWORD, generate_password_hash(first))
    print("Gespeichert. Alle bisherigen Anmeldungen sind beendet.")
    return 0


if __name__ == "__main__":
    sys.exit(set_password() if sys.argv[1:] == ["password"] else __doc__)
