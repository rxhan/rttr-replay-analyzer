"""Job database and file layout shared by the web app and the dispatcher."""
from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import time
from contextlib import closing

DATA = os.environ.get("DATA_DIR", "/data")
ENGINES = os.environ.get("ENGINES_DIR", "/engines")
KEEP_DAYS = int(os.environ.get("KEEP_DAYS", 30))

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
    reports TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS jobs_status ON jobs(status, seq);
CREATE INDEX IF NOT EXISTS jobs_ip ON jobs(ip_hash, created);
CREATE INDEX IF NOT EXISTS jobs_started ON jobs(started);
CREATE TABLE IF NOT EXISTS secrets (day TEXT PRIMARY KEY, value TEXT NOT NULL);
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
            order.append((used.get(who, 0), job["seq"], job))
            used[who] = used.get(who, 0) + 1
    return [job for _, _, job in sorted(order, key=lambda o: o[:2])]


def update(db, job_id, **fields):
    cols = ", ".join(f"{k}=?" for k in fields)
    db.execute(f"UPDATE jobs SET {cols} WHERE id=?", (*fields.values(), job_id))


def remove_files(job_id):
    shutil.rmtree(upload_dir(job_id), ignore_errors=True)
    shutil.rmtree(report_dir(job_id), ignore_errors=True)


def engine_state(rev):
    """'ready', 'missing' or the reason why there will never be an engine for this revision."""
    if not re.fullmatch(r"[0-9a-f]{8}", rev):
        return "Das Replay stammt aus einer RTTR-Version ohne gültige Kennung."
    if os.path.isfile(os.path.join(ENGINES, rev, "engine.json")):
        return "ready"
    try:
        with open(os.path.join(ENGINES, rev + ".failed"), encoding="utf-8") as f:
            return f.read(500).strip() or "Diese RTTR-Version kann nicht unterstützt werden."
    except OSError:
        return "missing"


def engines():
    """Installed engines, newest RTTR version first."""
    found = []
    try:
        names = os.listdir(ENGINES)
    except OSError:
        return []
    for rev in names:
        if re.fullmatch(r"[0-9a-f]{8}", rev):
            try:
                with open(os.path.join(ENGINES, rev, "engine.json"), encoding="utf-8") as f:
                    found.append({"revision": rev, "date": str(json.load(f).get("commit_date", ""))[:10]})
            except (OSError, ValueError):
                pass
    return sorted(found, key=lambda e: e["date"], reverse=True)


def now():
    return time.time()
