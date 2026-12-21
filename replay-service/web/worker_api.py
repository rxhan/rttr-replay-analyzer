"""API for workers: they fetch jobs from here and bring back the reports. All connections come from the worker.

    POST /api/worker/sync                   {"engines": {rev: date}, "failed": {rev: reason}} -> {"needed": [rev, ...]}
    POST /api/worker/claim                  {"held": [id, ...]} -> {"job": null | {"id", "lease", "files": [{"name", "size"}, ...]}}
    GET  /api/worker/jobs/<id>/files/<n>    replay
    POST /api/worker/jobs/<id>/progress     {"step", "pct"}     keeps the lease
    PUT  /api/worker/jobs/<id>/reports/<n>  report, HTML packed with gzip
    POST /api/worker/jobs/<id>/result       {"error", "reports": [...]}     ends the job, may be repeated
    POST /api/worker/jobs/<id>/release      give the job back (worker is being stopped)

Every request carries "Authorization: Bearer <token>" (workers.py), those for a job also "X-Lease". 410 means that the
job is gone: deleted by the visitor or given to another worker. A worker is trusted to do its work, not more: whatever
it sends is reduced to the known fields.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import shutil

from flask import Blueprint, abort, g, jsonify, request, send_file

import store

MAX_REPORTS = 50
api = Blueprint("worker", __name__, url_prefix="/api/worker")


@api.before_request
def authenticate():
    kind, _, token = request.headers.get("Authorization", "").partition(" ")
    with store.connect() as db:
        worker = db.execute("SELECT * FROM workers WHERE token_hash=?", (store.digest(token),)).fetchone()
        if kind != "Bearer" or worker is None:
            abort(401)
        if (worker["last_seen"] or 0) < store.now() - 10:
            db.execute("UPDATE workers SET last_seen=? WHERE id=?", (store.now(), worker["id"]))
    g.worker = worker


def body():
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def text(v, n=300):
    return v[:n] if isinstance(v, str) else ""


def texts(v, count, n=300):
    return [text(x, n) for x in v[:count] if isinstance(x, str)] if isinstance(v, list) else []


def revisions(v, n):
    if not isinstance(v, dict):
        return {}
    return {r: text(t, n) for r, t in list(v.items())[:1000] if re.fullmatch(r"[0-9a-f]{8}", r)}


def leased(db, job_id, finished=False):
    """The job, if this worker holds it. With finished also one that it has completed already (repeated request)."""
    job, lease = store.get(db, job_id), request.headers.get("X-Lease", "")
    allowed = ("running", "queued") + (("done", "failed") if finished else ())
    if job is None or not lease or job["lease"] != lease or job["worker"] != g.worker["id"] \
            or job["status"] not in allowed:
        abort(410)
    if job["status"] in ("running", "queued"):  # queued: was cut off, nobody else has taken it
        kept = db.execute("UPDATE jobs SET status='running', lease_until=? WHERE id=? AND lease=? "
                          "AND status IN ('running', 'queued')", (store.now() + store.LEASE, job_id, lease)).rowcount
        if not kept:
            abort(410)
    return job


@api.post("/sync")
def sync():
    data = body()
    ready, failed = revisions(data.get("engines"), 10), revisions(data.get("failed"), 500)
    failed = {r: why or "Diese RTTR-Version kann nicht unterstützt werden." for r, why in failed.items()}
    packed = json.dumps(ready, sort_keys=True), json.dumps(failed, sort_keys=True)
    with store.connect() as db:
        if packed != (g.worker["engines"], g.worker["failed"]):
            db.execute("UPDATE workers SET engines=?, failed=? WHERE id=?", (*packed, g.worker["id"]))
        store.check_engines(db)
        wanted = {r for j in db.execute("SELECT revisions FROM jobs WHERE status IN ('queued', 'waiting_engine')")
                  for r in json.loads(j["revisions"])}
    return jsonify(needed=sorted(wanted - ready.keys() - failed.keys()))


@api.post("/claim")
def claim():
    # After an interruption the worker's own running jobs may be waiting here: they are not for its other sandboxes
    held = set(texts(body().get("held"), 100))
    with store.connect() as db:
        if store.setting(db, "paused") == "1":
            return jsonify(job=None)
        store.expire_leases(db)
        able = set(json.loads(g.worker["engines"]))
        db.execute("BEGIN IMMEDIATE")
        try:
            job = next((j for j in store.queue(db)
                        if j["id"] not in held and able.issuperset(json.loads(j["revisions"]))), None)
            if job is not None:
                lease = secrets.token_urlsafe(16)
                store.update(db, job["id"], status="running", started=store.now(), step="Wird gestartet", pct=0,
                             worker=g.worker["id"], lease=lease, lease_until=store.now() + store.LEASE,
                             attempts=job["attempts"] + 1)
        finally:
            db.execute("COMMIT")
        if job is None:
            return jsonify(job=None)
        shutil.rmtree(store.report_dir(job["id"]), ignore_errors=True)  # of an attempt that was cut off
        try:
            files = [{"name": n, "size": os.path.getsize(os.path.join(store.upload_dir(job["id"]), str(i), n))}
                     for i, n in enumerate(json.loads(job["files"]))]
        except OSError:
            store.finish(db, job["id"], "failed", "Interner Fehler beim Start der Auswertung.")
            return jsonify(job=None)
    return jsonify(job={"id": job["id"], "lease": lease, "files": files, "kind": job["kind"]})


@api.get("/jobs/<job_id>/files/<int:n>")
def job_file(job_id, n):
    with store.connect() as db:
        names = json.loads(leased(db, job_id)["files"])
    path = os.path.join(store.upload_dir(job_id), str(n), names[n]) if n < len(names) else ""
    if not os.path.isfile(path):
        abort(410)
    return send_file(path, mimetype="application/octet-stream")


@api.post("/jobs/<job_id>/progress")
def progress(job_id):
    data = body()
    with store.connect() as db:
        leased(db, job_id)
        if type(data.get("pct")) is int:
            store.update(db, job_id, step=text(data.get("step"), 120), pct=max(0, min(99, data["pct"])))
    return jsonify()


@api.put("/jobs/<job_id>/reports/<int:n>")
def put_report(job_id, n):
    if n >= MAX_REPORTS:
        abort(400, "Zu viele Reports.")
    with store.connect() as db:
        leased(db, job_id)
    tmp = os.path.join(store.DATA, "tmp", secrets.token_hex(8))
    try:
        with open(tmp, "wb") as f:
            shutil.copyfileobj(request.stream, f, 65536)
        with open(tmp, "rb") as f:
            if f.read(2) != b"\x1f\x8b":
                abort(400, "Kein gzip.")
        with store.connect() as db:
            leased(db, job_id)  # still?
        os.makedirs(store.report_dir(job_id), exist_ok=True)
        os.replace(tmp, os.path.join(store.report_dir(job_id), f"{n}.html.gz"))
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    return "", 204


@api.post("/jobs/<job_id>/result")
def result(job_id):
    data, reports = body(), []
    with store.connect() as db:
        if leased(db, job_id, finished=True)["status"] in ("done", "failed"):
            return jsonify()  # the answer to the first request got lost
        for n, r in enumerate(data["reports"][:MAX_REPORTS] if isinstance(data.get("reports"), list) else []):
            r = r if isinstance(r, dict) else {}
            info = {"map": text(r.get("map"), 100), "parts": texts(r.get("parts"), 50, 100) or ["replay.rpl"]}
            if not r.get("error") and os.path.isfile(os.path.join(store.report_dir(job_id), f"{n}.html.gz")) \
                    and r.get("kind") == "map":
                info.update(file=f"{n}.html", kind="map", size=text(r.get("size"), 20), players=texts(r.get("players"), 8, 60))
            elif not r.get("error") and os.path.isfile(os.path.join(store.report_dir(job_id), f"{n}.html.gz")):
                minutes = r.get("duration_min")
                info.update(file=f"{n}.html", duration_min=minutes if type(minutes) is int else 0,
                            saved=text(r.get("saved"), 40), players=texts(r.get("players"), 32, 60),
                            warnings=texts(r.get("warnings"), 20), async_parts=texts(r.get("async_parts"), 50, 100))
            else:
                info["error"] = text(r.get("error")) or "Interner Fehler bei der Auswertung."
            reports.append(info)
        if any("file" in r for r in reports):
            store.finish(db, job_id, "done", reports=reports)
        else:
            store.finish(db, job_id, "failed", text(data.get("error"), 1000) or "Interner Fehler bei der Auswertung.",
                         reports)
    return jsonify()


@api.post("/jobs/<job_id>/release")
def release(job_id):
    with store.connect() as db:
        job = leased(db, job_id)
        store.update(db, job_id, status="queued", step=None, pct=0, lease=None, lease_until=None,
                     attempts=max(0, job["attempts"] - 1))
    return jsonify()
