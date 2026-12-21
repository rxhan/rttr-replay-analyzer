"""Job database and file layout shared by web app, APIs, janitor and workers.py."""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import sqlite3
import time
from contextlib import closing

DATA = os.environ.get("DATA_DIR", "/data")
KEEP_DAYS = int(os.environ.get("KEEP_DAYS", 30))
LEASE = int(os.environ.get("LEASE_SECONDS", 120))  # a worker that is silent for so long loses its job
MAX_ATTEMPTS = 3
# The replays of failed jobs are kept for a while, so that the operator can run them again
KEEP_FAILED_DAYS = int(os.environ.get("KEEP_FAILED_DAYS", 3))
KEEP_FAILED_MB = int(os.environ.get("KEEP_FAILED_MB", 500))  # all together, the oldest go first

# queued -> running -> done | failed; waiting_engine -> queued once the RTTR version has been built
ACTIVE = ("queued", "waiting_engine", "running")

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    id TEXT UNIQUE NOT NULL,
    delete_hash TEXT NOT NULL,
    status TEXT NOT NULL,
    created REAL NOT NULL, started REAL, finished REAL,
    ip_hash TEXT,
    files TEXT NOT NULL,        -- JSON [name, ...]
    revisions TEXT NOT NULL,    -- JSON [rev8, ...]
    step TEXT, pct INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    reports TEXT NOT NULL DEFAULT '[]',
    worker INTEGER, lease TEXT, lease_until REAL,   -- who works on it, see worker_api.py
    attempts INTEGER NOT NULL DEFAULT 0,
    priority INTEGER NOT NULL DEFAULT 0,   -- set by the operator, higher goes first
    kind TEXT NOT NULL DEFAULT 'replay'    -- replay: analyse games, map: analyse the map of one file
);
CREATE INDEX IF NOT EXISTS jobs_status ON jobs(status, seq);
CREATE INDEX IF NOT EXISTS jobs_ip ON jobs(ip_hash, created);
CREATE INDEX IF NOT EXISTS jobs_started ON jobs(started);
CREATE TABLE IF NOT EXISTS secrets (day TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS workers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT UNIQUE NOT NULL,
    token_hash TEXT UNIQUE NOT NULL,
    created REAL NOT NULL, last_seen REAL,
    engines TEXT NOT NULL DEFAULT '{}',   -- JSON {rev8: date}, RTTR versions it can simulate
    failed TEXT NOT NULL DEFAULT '{}'     -- JSON {rev8: reason}, versions it cannot build
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def connect():
    db = sqlite3.connect(os.path.join(DATA, "jobs.sqlite"), timeout=15, isolation_level=None)
    db.row_factory = sqlite3.Row
    return closing(db)


def init():
    os.makedirs(os.path.join(DATA, "uploads"), exist_ok=True)
    os.makedirs(os.path.join(DATA, "reports"), exist_ok=True)
    os.makedirs(os.path.join(DATA, "tmp"), exist_ok=True)  # TMPDIR of the web app
    with connect() as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript(SCHEMA)
        db.execute("BEGIN IMMEDIATE")  # older databases
        have = {r["name"] for r in db.execute("PRAGMA table_info(jobs)")}
        for col in ("worker INTEGER", "lease TEXT", "lease_until REAL", "attempts INTEGER NOT NULL DEFAULT 0",
                    "priority INTEGER NOT NULL DEFAULT 0",
                    "kind TEXT NOT NULL DEFAULT 'replay'"):
            if col.split()[0] not in have:
                db.execute(f"ALTER TABLE jobs ADD COLUMN {col}")
        db.execute("COMMIT")


def upload_dir(job_id):
    return os.path.join(DATA, "uploads", job_id)


def report_dir(job_id):
    return os.path.join(DATA, "reports", job_id)


def get(db, job_id):
    return db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()


def queue(db):
    """Waiting jobs in the order of processing. A visitor's n-th job within an hour queues behind everybody's
    (n-1)-th, so nobody can block the others with many uploads."""
    rows = db.execute("SELECT * FROM jobs WHERE status IN ('queued', 'running') OR started>? ORDER BY seq",
                      (now() - 3600,)).fetchall()
    used, order = {}, []
    for job in rows:
        if job["status"] != "queued" and job["ip_hash"]:
            used[job["ip_hash"]] = used.get(job["ip_hash"], 0) + 1
    for job in rows:
        if job["status"] == "queued":
            who = job["ip_hash"] or job["id"]
            order.append((-job["priority"], used.get(who, 0), job["seq"], job))
            used[who] = used.get(who, 0) + 1
    return [o[3] for o in sorted(order, key=lambda o: o[:3])]


def update(db, job_id, **fields):
    cols = ", ".join(f"{k}=?" for k in fields)
    db.execute(f"UPDATE jobs SET {cols} WHERE id=?", (*fields.values(), job_id))


def remove_files(job_id):
    shutil.rmtree(upload_dir(job_id), ignore_errors=True)
    shutil.rmtree(report_dir(job_id), ignore_errors=True)


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def add_worker(db, name):
    """Returns the token. Only its hash is stored."""
    token = "rttr_" + secrets.token_urlsafe(32)
    db.execute("INSERT INTO workers (name, token_hash, created) VALUES (?,?,?)", (name, digest(token), now()))
    return token


def remove_worker(db, name):
    row = db.execute("SELECT id FROM workers WHERE name=?", (name,)).fetchone()
    if row is None:
        return False
    db.execute("DELETE FROM workers WHERE id=?", (row["id"],))
    db.execute("UPDATE jobs SET lease=NULL, lease_until=0 WHERE status='running' AND worker=?", (row["id"],))
    return True


def setting(db, key):
    row = db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else ""


def set_setting(db, key, value):
    db.execute("INSERT OR REPLACE INTO settings VALUES (?, ?)", (key, value))


def online(db):
    """Is there a worker that takes jobs?"""
    return setting(db, "paused") != "1" and bool(db.execute("SELECT 1 FROM workers WHERE last_seen>? LIMIT 1", (now() - LEASE,)).fetchone())


def engines(db):
    """({revision: date}, {revision: reason}) over all workers: what can be simulated, what could not be built."""
    ready, failed = {}, {}
    for w in db.execute("SELECT engines, failed FROM workers"):
        ready.update(json.loads(w["engines"]))
        failed.update(json.loads(w["failed"]))
    return ready, {r: why for r, why in failed.items() if r not in ready}


def engine_state(known, rev):
    """'ready', 'missing' or the reason why there will never be an engine for this revision."""
    ready, failed = known
    if not re.fullmatch(r"[0-9a-f]{8}", rev):
        return "Das Replay stammt aus einer RTTR-Version ohne gültige Kennung."
    return "ready" if rev in ready else failed.get(rev, "missing")


def finish(db, job_id, status, error=None, reports=()):
    update(db, job_id, status=status, finished=now(), error=error, pct=100, step=None, lease_until=None,
           reports=json.dumps(list(reports), ensure_ascii=False))
    if status == "done":  # the replays are not needed any more; for failed jobs see janitor.py
        shutil.rmtree(upload_dir(job_id), ignore_errors=True)
    print(f"job {job_id[:6]}: {status}{' - ' + error if error else ''}", flush=True)


def check_engines(db):
    """Release jobs whose RTTR version has been built in the meantime."""
    known = engines(db)
    for job in db.execute("SELECT id, revisions FROM jobs WHERE status='waiting_engine'").fetchall():
        states = [engine_state(known, r) for r in json.loads(job["revisions"])]
        bad = [s for s in states if s not in ("ready", "missing")]
        if bad:
            finish(db, job["id"], "failed", bad[0])
        elif "missing" not in states:
            db.execute("UPDATE jobs SET status='queued' WHERE id=? AND status='waiting_engine'", (job["id"],))


def expire_leases(db):
    """Jobs of workers that went silent go back to the queue. The lease stays valid until someone else takes the
    job: a worker that was only cut off for a while can still deliver."""
    for job in db.execute("SELECT id, attempts FROM jobs WHERE status='running' AND COALESCE(lease_until, 0)<?",
                          (now(),)).fetchall():
        if job["attempts"] >= MAX_ATTEMPTS:
            finish(db, job["id"], "failed", "Die Auswertung ist mehrfach abgebrochen.")
        else:
            db.execute("UPDATE jobs SET status='queued', step=NULL, pct=0 WHERE id=? AND status='running' "
                       "AND COALESCE(lease_until, 0)<?", (job["id"], now()))
            print(f"job {job['id'][:6]}: worker silent, queued again", flush=True)


def now():
    return time.time()
