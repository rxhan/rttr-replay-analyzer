"""Hands queued jobs to the sandboxes and collects their results.

Every sandbox has its own spool directory (protocol: sandbox/runner.py). Whatever comes back from there is treated as
untrusted: no links are followed, sizes are limited and the result is reduced to the known fields.
"""
from __future__ import annotations

import gzip
import json
import os
import secrets
import shutil
import signal
import stat
import sys
import time
import traceback

import store

REQUESTS = os.environ.get("REQUESTS_DIR", "/requests")  # RTTR versions to build, read by engine/watch.sh
SPOOLS = os.environ.get("SPOOL_DIRS", "/spool/1").split(",")
JOB_LIMIT = int(os.environ.get("JOB_LIMIT", 125 * 60))  # a little more than JOB_TIMEOUT in the sandbox
SETTLE = float(os.environ.get("SETTLE_SECONDS", 3))  # pause of a sandbox between two jobs
MB = 1024 * 1024
MAX_REPORT, MAX_RESULT = 64 * MB, MB
NOFOLLOW = getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)


def read_file(folder, name, limit):
    """Read a regular file directly inside folder, following no symbolic link. None if missing or not acceptable."""
    dir_fd = fd = None
    try:
        if os.open in os.supports_dir_fd:
            dir_fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | NOFOLLOW)
            fd = os.open(name, os.O_RDONLY | NOFOLLOW, dir_fd=dir_fd)
        else:
            fd = os.open(os.path.join(folder, name), os.O_RDONLY | NOFOLLOW)
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > limit:
            return None
        with os.fdopen(fd, "rb") as f:
            fd = None
            data = f.read(limit + 1)
        return data if len(data) <= limit else None
    except OSError:
        return None
    finally:
        for d in (fd, dir_fd):
            if d is not None:
                os.close(d)


def read_json(folder, name, limit):
    raw = read_file(folder, name, limit)
    try:
        data = json.loads(raw) if raw else None
    except (ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def remove(path):
    try:
        if os.path.islink(path) or os.path.isfile(path):
            os.unlink(path)
        elif os.path.isdir(path):
            shutil.rmtree(path)
    except OSError as e:
        print(f"cannot remove {path}: {e}")


def text(v, n=300):
    return v[:n] if isinstance(v, str) else ""


def texts(v, count, n=300):
    return [text(x, n) for x in v[:count] if isinstance(x, str)] if isinstance(v, list) else []


class Slot:
    def __init__(self, path):
        self.path, self.job, self.token, self.since, self.free_at = path, None, None, 0.0, 0.0
        os.makedirs(path, exist_ok=True)
        self.clear()

    def p(self, name):
        return os.path.join(self.path, name)

    def clear(self):
        # The sandbox ends everything as soon as "in" is gone. Give it time, nothing of the old job may see the next one
        self.free_at = time.monotonic() + SETTLE
        self.remove_all()

    def remove_all(self):
        for n in ("in", "in.tmp", "out", "progress.json"):
            remove(self.p(n))

    def assign(self, db, job):
        self.remove_all()
        if any(os.path.lexists(self.p(n)) for n in ("in", "in.tmp", "out")):
            return  # could not be cleared, try again later
        self.job, self.token, self.since = job["id"], secrets.token_hex(8), time.monotonic()
        try:
            shutil.copytree(store.upload_dir(job["id"]), self.p("in.tmp"))
            with open(self.p("in.tmp/job.json"), "w", encoding="utf-8") as f:
                json.dump({"token": self.token, "files": json.loads(job["files"])}, f)
            os.rename(self.p("in.tmp"), self.p("in"))
        except OSError:
            traceback.print_exc()
            self.finish(db, "failed", error="Interner Fehler beim Start der Auswertung.")
            return
        store.update(db, job["id"], status="running", started=store.now(), step="Wird gestartet", pct=0)

    def finish(self, db, status, error=None, reports=()):
        store.update(db, self.job, status=status, finished=store.now(), error=error, pct=100, step=None,
                     reports=json.dumps(list(reports), ensure_ascii=False))
        # The uploaded replays are not needed any more
        shutil.rmtree(store.upload_dir(self.job), ignore_errors=True)
        print(f"job {self.job[:6]}: {status}{' - ' + error if error else ''}")
        self.job = self.token = None
        self.clear()

    def collect(self, db):
        res = read_json(self.p("out"), "result.json", MAX_RESULT)
        if res is None or res.get("token") != self.token:
            remove(self.p("out"))  # leftover of an earlier job, or damaged: the time limit decides
            return
        reports, target = [], store.report_dir(self.job)
        for r in (res.get("reports") or [])[:50] if isinstance(res.get("reports"), list) else []:
            if not isinstance(r, dict):
                continue
            n = len(reports)
            info = {"map": text(r.get("map"), 100), "parts": texts(r.get("parts"), 50, 100) or ["replay.rpl"]}
            body = read_file(self.p("out"), f"{n}.html", MAX_REPORT) if r.get("file") == f"{n}.html" else None
            if body:
                os.makedirs(target, exist_ok=True)
                with gzip.open(os.path.join(target, f"{n}.html.gz"), "wb", compresslevel=6) as f:
                    f.write(body)
                minutes = r.get("duration_min")
                info.update(file=f"{n}.html", duration_min=minutes if isinstance(minutes, int) else 0,
                            saved=text(r.get("saved"), 40), players=texts(r.get("players"), 32, 60),
                            warnings=texts(r.get("warnings"), 20), async_parts=texts(r.get("async_parts"), 50, 100))
            else:
                info["error"] = text(r.get("error")) or "Interner Fehler bei der Auswertung."
            reports.append(info)
        if any("file" in r for r in reports):
            self.finish(db, "done", reports=reports)
        else:
            self.finish(db, "failed", text(res.get("error"), 1000) or "Interner Fehler bei der Auswertung.", reports)

    def tick(self, db):
        if self.job:
            if store.get(db, self.job) is None:  # deleted by the visitor
                store.remove_files(self.job)
                self.job = self.token = None
                self.clear()
            elif os.path.lexists(self.p("out")):
                self.collect(db)
            elif time.monotonic() - self.since > JOB_LIMIT:
                self.finish(db, "failed", "Die Auswertung hat zu lange gedauert.")
            else:
                pr = read_json(self.path, "progress.json", 4096)
                if pr and pr.get("token") == self.token and isinstance(pr.get("pct"), int):
                    store.update(db, self.job, step=text(pr.get("step"), 120), pct=max(0, min(99, pr["pct"])))
        if not self.job and time.monotonic() >= self.free_at:
            waiting = store.queue(db)
            if waiting:
                self.assign(db, waiting[0])


def check_engines(db):
    """Release jobs whose RTTR version has been built in the meantime."""
    for job in db.execute("SELECT * FROM jobs WHERE status='waiting_engine'").fetchall():
        revisions = json.loads(job["revisions"])
        states = [store.engine_state(r) for r in revisions]
        bad = [s for s in states if s not in ("ready", "missing")]
        if bad:
            store.update(db, job["id"], status="failed", finished=store.now(), error=bad[0])
            shutil.rmtree(store.upload_dir(job["id"]), ignore_errors=True)
        elif "missing" not in states:
            store.update(db, job["id"], status="queued")
        else:
            for rev, state in zip(revisions, states):
                if state == "missing":
                    request_engine(rev)


def request_engine(rev):
    path = os.path.join(REQUESTS, rev)  # engine_state() has checked the name
    if os.path.isdir(REQUESTS) and not os.path.exists(path):
        open(path, "w").close()
        print(f"engine {rev} requested")


def cleanup(db):
    now = store.now()
    for job in db.execute("SELECT id FROM jobs WHERE created<? AND status!='running'",
                          (now - store.KEEP_DAYS * 86400,)).fetchall():
        db.execute("DELETE FROM jobs WHERE id=?", (job["id"],))
        store.remove_files(job["id"])
    db.execute("UPDATE jobs SET ip_hash=NULL WHERE created<? "
               "AND status NOT IN ('queued', 'running', 'waiting_engine')", (now - 2 * 3600,))
    db.execute("DELETE FROM secrets WHERE day<?", (time.strftime("%Y-%m-%d", time.gmtime()),))
    # Files without a job (interrupted uploads); an hour of grace for uploads in progress
    known = {r["id"] for r in db.execute("SELECT id FROM jobs")}
    for kind in ("uploads", "reports"):
        base = os.path.join(store.DATA, kind)
        for name in os.listdir(base):
            path = os.path.join(base, name)
            if name not in known and os.path.getmtime(path) < now - 3600:
                shutil.rmtree(path, ignore_errors=True)


def main():
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    store.init()
    with store.connect() as db:
        db.execute("UPDATE jobs SET status='queued', pct=0, step=NULL WHERE status='running'")  # after a restart
        slots = [Slot(p) for p in SPOOLS]
        next_cleanup = next_engines = 0.0
        while True:
            try:
                if time.monotonic() >= next_engines:
                    next_engines = time.monotonic() + 10
                    check_engines(db)
                if time.monotonic() >= next_cleanup:
                    next_cleanup = time.monotonic() + 900
                    cleanup(db)
                for s in slots:
                    s.tick(db)
            except Exception:  # noqa: BLE001 - keep serving the other jobs
                traceback.print_exc()
            time.sleep(1)


if __name__ == "__main__":
    main()
