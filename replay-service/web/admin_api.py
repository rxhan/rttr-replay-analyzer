"""API for the operator. The pages for it run elsewhere (worker/admin.py), so there is no login on the public site.

    GET    /api/admin/state                  queue, finished jobs, workers, settings, disk
    POST   /api/admin/jobs/<id>/cancel       ends a job, the replays are kept for a while (store.KEEP_FAILED_DAYS)
    POST   /api/admin/jobs/<id>/front        next in the queue
    POST   /api/admin/jobs/<id>/retry        runs a failed job again
    DELETE /api/admin/jobs/<id>              removes a job with replays and reports
    POST   /api/admin/workers                {"name"} -> {"token"}, shown only once
    DELETE /api/admin/workers/<name>
    POST   /api/admin/settings               {"paused": bool, "uploads_closed": bool}

Needs "Authorization: Bearer <token>" from: workers.py admin
"""
from __future__ import annotations

import hmac
import json
import os
import re
import shutil
import sqlite3

from flask import Blueprint, abort, jsonify, request

import store

api = Blueprint("admin", __name__, url_prefix="/api/admin")
SETTINGS = ("paused", "uploads_closed")


@api.before_request
def authenticate():
    kind, _, token = request.headers.get("Authorization", "").partition(" ")
    with store.connect() as db:
        known = store.setting(db, "admin_hash")
    if kind != "Bearer" or not known or not hmac.compare_digest(store.digest(token), known):
        abort(401)


def body():
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


@api.get("/state")
def state():
    with store.connect() as db:
        workers = [dict(w) for w in db.execute("SELECT * FROM workers ORDER BY name")]
        names = {w["id"]: w["name"] for w in workers}
        waiting = store.queue(db)
        active = db.execute("SELECT * FROM jobs WHERE status='running' ORDER BY started").fetchall() + waiting \
            + db.execute("SELECT * FROM jobs WHERE status='waiting_engine' ORDER BY seq").fetchall()
        finished = db.execute("SELECT * FROM jobs WHERE status IN ('done', 'failed') "
                              "ORDER BY finished DESC LIMIT 50").fetchall()
        settings = {k: store.setting(db, k) == "1" for k in SETTINGS}

    def info(j):
        return {**{k: j[k] for k in ("id", "kind", "status", "created", "started", "finished", "step", "pct", "error", "attempts")},
                "files": json.loads(j["files"]), "revisions": json.loads(j["revisions"]),
                "worker": names.get(j["worker"]), "reports": len(json.loads(j["reports"])),
                "retry": j["status"] == "failed" and os.path.isdir(store.upload_dir(j["id"]))}

    disk = shutil.disk_usage(store.DATA)
    return jsonify(
        now=store.now(), settings=settings, jobs=[info(j) for j in active], finished=[info(j) for j in finished],
        disk={"free": disk.free, "total": disk.total}, keep_failed_days=store.KEEP_FAILED_DAYS,
        workers=[{"name": w["name"], "last_seen": w["last_seen"], "created": w["created"],
                  "online": (w["last_seen"] or 0) > store.now() - store.LEASE,
                  "engines": json.loads(w["engines"]), "failed": json.loads(w["failed"])} for w in workers])


def load(db, job_id, *status):
    job = store.get(db, job_id)
    if job is None:
        abort(404, "Den Auftrag gibt es nicht mehr.")
    if job["status"] not in status:
        abort(409, "Der Auftrag hat inzwischen einen anderen Status.")
    return job


@api.post("/jobs/<job_id>/cancel")
def cancel(job_id):
    with store.connect() as db:
        load(db, job_id, *store.ACTIVE)
        store.finish(db, job_id, "failed", "Vom Betreiber abgebrochen.")
    return jsonify()


@api.post("/jobs/<job_id>/front")
def front(job_id):
    with store.connect() as db:
        load(db, job_id, "queued", "waiting_engine")
        db.execute("UPDATE jobs SET priority=(SELECT MAX(priority) FROM jobs)+1 WHERE id=?", (job_id,))
    return jsonify()


@api.post("/jobs/<job_id>/retry")
def retry(job_id):
    with store.connect() as db:
        job, known = load(db, job_id, "failed"), store.engines(db)
        if not os.path.isdir(store.upload_dir(job_id)):
            abort(409, "Die Replays dieses Auftrags sind schon gelöscht.")
        states = [store.engine_state(known, r) for r in json.loads(job["revisions"])]
        bad = [s for s in states if s not in ("ready", "missing")]
        if bad:
            abort(409, f"Erst muss die RTTR-Version gebaut werden: {bad[0]}")
        store.update(db, job_id, status="waiting_engine" if "missing" in states else "queued", error=None, pct=0,
                     step=None, started=None, finished=None, reports="[]", attempts=0, lease=None, lease_until=None)
    return jsonify()


@api.delete("/jobs/<job_id>")
def delete(job_id):
    with store.connect() as db:
        load(db, job_id, *store.ACTIVE, "done", "failed")
        db.execute("DELETE FROM jobs WHERE id=?", (job_id,))
    store.remove_files(job_id)
    return jsonify()


@api.post("/workers")
def add_worker():
    name = body().get("name")
    if not isinstance(name, str) or not re.fullmatch(r"[\w.-]{1,40}", name):
        abort(400, "Der Name darf nur Buchstaben, Ziffern, Punkt, Binde- und Unterstrich enthalten.")
    with store.connect() as db:
        try:
            return jsonify(token=store.add_worker(db, name))
        except sqlite3.IntegrityError:
            abort(409, f"{name} gibt es schon.")


@api.delete("/workers/<name>")
def remove_worker(name):
    with store.connect() as db:
        if not store.remove_worker(db, name):
            abort(404, f"{name} gibt es nicht.")
    return jsonify()


@api.post("/settings")
def settings():
    data = body()
    with store.connect() as db:
        for k in SETTINGS:
            if type(data.get(k)) is bool:
                store.set_setting(db, k, "1" if data[k] else "")
    return jsonify()
