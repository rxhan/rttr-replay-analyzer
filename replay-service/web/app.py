"""Web front end: upload replays, watch the queue, open or download reports."""
from __future__ import annotations

import gzip
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import time

from flask import Flask, Response, abort, jsonify, render_template, request, url_for
from werkzeug.exceptions import HTTPException
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.wsgi import FileWrapper

import admin_api
import store
import worker_api

MB = 1024 * 1024
MAX_FILES = int(os.environ.get("MAX_FILES", 10))
MAX_UPLOAD_MB = int(os.environ.get("MAX_UPLOAD_MB", 64))      # whole upload
JOBS_PER_HOUR = int(os.environ.get("JOBS_PER_HOUR", 10))      # per visitor
MAX_QUEUE = int(os.environ.get("MAX_QUEUE", 200))
MIN_FREE_MB = int(os.environ.get("MIN_FREE_MB", 2048))

# Fixed start of every replay: signature, format major/minor, revision. Everything behind it is parsed in the sandbox only.
SIGNATURE, HEADER_LEN, FORMATS = b"RTTRRP2", 17, (7, 8)
# Map analysis: a Settlers 2 map, or a replay with the map inside (no engine needed)
MAP_SIGNATURE, MAP_TYPES = b"WORLD_V1.0", (".swd", ".wld", ".rpl")

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD_MB * MB + MB
app.config["MAX_FORM_PARTS"] = MAX_FILES + 5
if os.environ.get("TRUST_PROXY") == "1":  # only behind our own reverse proxy
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
store.init()
app.register_blueprint(worker_api.api)
app.register_blueprint(admin_api.api)


@app.after_request
def security_headers(resp):
    h = resp.headers
    h.setdefault("Content-Security-Policy",
                 "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; "
                 "base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
    h["X-Content-Type-Options"] = "nosniff"
    h["Referrer-Policy"] = "no-referrer"  # the job address is the only key to a report
    if not request.path.startswith("/static/"):
        h.setdefault("Cache-Control", "no-store")
        if request.path != "/":
            h["X-Robots-Tag"] = "noindex, nofollow"
    return resp


@app.errorhandler(HTTPException)
def http_error(e):
    text = {404: "Diese Seite gibt es nicht oder nicht mehr.", 413: f"Der Upload ist größer als {MAX_UPLOAD_MB} MB."}
    msg = e.description if e.code in (400, 403, 409, 429, 503) or e.code == 404 and request.blueprint == "admin" else text.get(e.code, "Die Anfrage ist fehlgeschlagen.")
    if request.path.startswith("/api/"):
        return jsonify(error=msg), e.code
    return render_template("error.html", message=msg), e.code


def visitor(db):
    """Pseudonym of the visitor's address for the rate limit. The key changes daily and is deleted afterwards."""
    day = time.strftime("%Y-%m-%d", time.gmtime())
    db.execute("INSERT OR IGNORE INTO secrets VALUES (?, ?)", (day, secrets.token_hex(32)))
    key = db.execute("SELECT value FROM secrets WHERE day=?", (day,)).fetchone()[0]
    ip = request.remote_addr or ""
    if ":" in ip:  # one IPv6 customer has a whole /64
        import ipaddress
        ip = str(ipaddress.ip_network((ip, 64), strict=False))
    return hmac.new(key.encode(), ip.encode(), hashlib.sha256).hexdigest()


def clean_name(raw, index, types=(".rpl",)):
    """A safe file name with one of the given extensions (the first if the name has none of them)."""
    name = re.split(r"[\\/]", raw or "")[-1]
    dot = name.rfind(".")
    stem, ext = (name[:dot], name[dot:]) if dot >= 0 else (name, "")
    if ext.lower() not in types:
        stem, ext = name, types[0]
    stem = re.sub(r"[^\w\-. ()]+", "_", stem).strip(" .")[:60]
    return (stem or f"{'replay' if ext == '.rpl' else 'karte'}-{index + 1}") + ext.lower()


def check_map_file(path, name):
    """Only the start of the file: the map itself is read in the sandbox."""
    with open(path, "rb") as f:
        head = f.read(HEADER_LEN)
    if name.endswith(".rpl"):
        if not head.startswith(SIGNATURE) or len(head) < HEADER_LEN:
            abort(400, f"{name} ist kein RTTR-Replay.")
        if head[7] not in FORMATS:
            abort(400, f"{name} hat das Replay-Format {head[7]}. Unterstützt werden Replays ab RTTR v0.9.5.")
    elif not head.startswith(MAP_SIGNATURE):
        abort(400, f"{name} ist keine Siedler-2-Karte.")


def read_revision(known, path, name):
    with open(path, "rb") as f:
        head = f.read(HEADER_LEN)
    if len(head) < HEADER_LEN or not head.startswith(SIGNATURE):
        abort(400, f"{name} ist kein RTTR-Replay.")
    if head[7] not in FORMATS:
        abort(400, f"{name} hat das Replay-Format {head[7]}. Unterstützt werden Replays ab RTTR v0.9.5.")
    rev = head[9:17].decode("ascii", "replace")
    state = store.engine_state(known, rev)
    if state not in ("ready", "missing"):
        abort(400, f"{name}: {state}")
    return rev, state


@app.get("/")
def index():
    with store.connect() as db:
        ready, online, closed = store.engines(db)[0], store.online(db), store.setting(db, "uploads_closed") == "1"
    versions = sorted(({"revision": r, "date": d} for r, d in ready.items()), key=lambda e: e["date"], reverse=True)
    return render_template("index.html", max_files=MAX_FILES, max_mb=MAX_UPLOAD_MB, keep_days=store.KEEP_DAYS,
                           engines=versions, online=online, closed=closed, keep_failed_days=store.KEEP_FAILED_DAYS)


def check_limits(db, who):
    if store.setting(db, "uploads_closed") == "1":
        abort(503, "Zurzeit werden keine Uploads angenommen. Bitte versuche es später noch einmal.")
    recent = db.execute("SELECT COUNT(*) FROM jobs WHERE ip_hash=? AND created>?",
                        (who, store.now() - 3600)).fetchone()[0]
    if recent >= JOBS_PER_HOUR:
        abort(429, f"Höchstens {JOBS_PER_HOUR} Uploads pro Stunde. Bitte versuche es später noch einmal.")
    waiting = db.execute("SELECT COUNT(*) FROM jobs WHERE status IN ('queued','waiting_engine')").fetchone()[0]
    if waiting >= MAX_QUEUE or shutil.disk_usage(store.DATA).free < MIN_FREE_MB * MB:
        abort(503, "Die Warteschlange ist gerade voll. Bitte versuche es später noch einmal.")


@app.post("/api/jobs")
def create_job():
    if request.headers.get("Sec-Fetch-Site") == "cross-site":  # other sites must not use their visitors for uploads
        abort(403, "Uploads sind nur über diese Seite möglich.")
    with store.connect() as db:
        who = visitor(db)
        check_limits(db, who)

        kind = request.form.get("kind", "replay")
        if kind not in ("replay", "map"):
            abort(400, "Unbekannte Art der Auswertung.")
        files = [f for f in request.files.getlist("replays") if f.filename]
        if not files:
            abort(400, "Es wurde keine Datei ausgewählt.")
        if len(files) > (1 if kind == "map" else MAX_FILES):
            abort(400, "Für die Kartenanalyse bitte genau eine Datei auswählen." if kind == "map"
                  else f"Höchstens {MAX_FILES} Dateien auf einmal.")

        job_id, delete_token = secrets.token_urlsafe(16), secrets.token_urlsafe(16)
        base, known = store.upload_dir(job_id), store.engines(db)
        names, revisions, states, seen = [], set(), set(), set()
        try:
            for f in files:
                i = len(names)
                name = clean_name(f.filename, i, MAP_TYPES if kind == "map" else (".rpl",))
                os.makedirs(os.path.join(base, str(i)), exist_ok=True)
                path = os.path.join(base, str(i), name)
                f.save(path)
                with open(path, "rb") as fh:
                    digest = hashlib.file_digest(fh, "sha256").digest() if hasattr(hashlib, "file_digest") \
                        else hashlib.sha256(fh.read()).digest()
                if digest in seen:  # same file selected twice
                    shutil.rmtree(os.path.join(base, str(i)))
                    continue
                seen.add(digest)
                names.append(name)
                if kind == "map":
                    check_map_file(path, name)
                    continue
                rev, state = read_revision(known, path, name)
                revisions.add(rev)
                states.add(state)
            status = "waiting_engine" if "missing" in states else "queued"
            db.execute("BEGIN IMMEDIATE")
            check_limits(db, who)  # again, there may have been other uploads at the same time
            db.execute("INSERT INTO jobs (id, delete_hash, status, created, ip_hash, files, revisions, kind) "
                       "VALUES (?,?,?,?,?,?,?,?)",
                       (job_id, store.digest(delete_token), status, store.now(), who,
                        json.dumps(names), json.dumps(sorted(revisions)), kind))
            db.execute("COMMIT")
        except BaseException:
            if db.in_transaction:
                db.execute("ROLLBACK")
            store.remove_files(job_id)
            raise
    return jsonify(id=job_id, url=url_for("job_page", job_id=job_id), delete_token=delete_token), 201


def load_job(db, job_id):
    job = store.get(db, job_id)
    if job is None:
        abort(404)
    return job


@app.get("/j/<job_id>")
def job_page(job_id):
    with store.connect() as db:
        load_job(db, job_id)
    return render_template("job.html", job_id=job_id, keep_days=store.KEEP_DAYS)


@app.get("/api/jobs/<job_id>")
def job_status(job_id):
    with store.connect() as db:
        job, online = load_job(db, job_id), store.online(db)
        ahead = [j["id"] for j in store.queue(db)].index(job_id) if job["status"] == "queued" else 0
    reports = [dict(r, url=url_for("report", job_id=job_id, n=i) if r.get("file") else None)
               for i, r in enumerate(json.loads(job["reports"]))]
    for r in reports:
        r.pop("file", None)
    return jsonify(status=job["status"], kind=job["kind"], online=online, ahead=ahead, files=json.loads(job["files"]),
                   revisions=json.loads(job["revisions"]), step=job["step"], pct=job["pct"], error=job["error"],
                   created=job["created"], expires=job["created"] + store.KEEP_DAYS * 86400, reports=reports)


@app.delete("/api/jobs/<job_id>")
def delete_job(job_id):
    token = request.headers.get("X-Delete-Token", "")
    with store.connect() as db:
        job = load_job(db, job_id)
        if not hmac.compare_digest(store.digest(token), job["delete_hash"]):
            abort(403, "Löschen kann nur, wer die Replays hochgeladen hat.")
        db.execute("DELETE FROM jobs WHERE id=?", (job_id,))
    store.remove_files(job_id)
    return "", 204


@app.get("/j/<job_id>/report/<int:n>")
def report(job_id, n):
    with store.connect() as db:
        job = load_job(db, job_id)
    reports = json.loads(job["reports"])
    path = os.path.join(store.report_dir(job_id), f"{n}.html.gz")
    if n >= len(reports) or not os.path.isfile(path):
        abort(404)
    packed = "gzip" in request.headers.get("Accept-Encoding", "")
    # Not the file_wrapper of the server: it would send the raw file behind the gzip object
    resp = Response(FileWrapper(open(path, "rb") if packed else gzip.open(path, "rb"), 65536), mimetype="text/html", direct_passthrough=True)
    if packed:
        resp.headers["Content-Encoding"] = "gzip"
        resp.content_length = os.path.getsize(path)
    resp.headers["Vary"] = "Accept-Encoding"
    # The report is built from foreign files: own origin, no network, no access to this site
    resp.headers["Content-Security-Policy"] = (
        "sandbox allow-scripts allow-downloads; default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
        "img-src data: blob:; frame-ancestors 'none'")
    if request.args.get("download"):
        stem = os.path.splitext(reports[n]["parts"][0])[0] + ("_karte" if reports[n].get("kind") == "map" else
                                                             "_gesamt" if len(reports[n]["parts"]) > 1 else "")
        resp.headers.set("Content-Disposition", "attachment", filename=stem + ".html")
    return resp


@app.get("/healthz")
def healthz():
    with store.connect() as db:
        db.execute("SELECT 1 FROM jobs LIMIT 1").fetchone()
    return "ok\n", 200, {"Content-Type": "text/plain"}
