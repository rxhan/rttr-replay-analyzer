"""Housekeeping: jobs of silent workers go back to the queue, everything expired is deleted."""
from __future__ import annotations

import os
import shutil
import signal
import sys
import time
import traceback

import store


def cleanup(db):
    now = store.now()
    for job in db.execute("SELECT id FROM jobs WHERE created<? AND status!='running'",
                          (now - store.KEEP_DAYS * 86400,)).fetchall():
        db.execute("DELETE FROM jobs WHERE id=?", (job["id"],))
        store.remove_files(job["id"])
    db.execute("UPDATE jobs SET ip_hash=NULL WHERE created<? "
               "AND status NOT IN ('queued', 'running', 'waiting_engine')", (now - 2 * 3600,))
    db.execute("DELETE FROM secrets WHERE day<?", (time.strftime("%Y-%m-%d", time.gmtime()),))
    # Files without a job (interrupted transfers); an hour of grace for those in progress
    known = {r["id"] for r in db.execute("SELECT id FROM jobs")}
    for kind in ("uploads", "reports", "tmp"):
        base = os.path.join(store.DATA, kind)
        for name in os.listdir(base):
            path = os.path.join(base, name)
            try:
                if name not in known and os.path.getmtime(path) < now - 3600:
                    if os.path.isdir(path):
                        shutil.rmtree(path)
                    else:
                        os.remove(path)
            except OSError:
                pass  # deleted by someone else in the meantime


def drop_failed_replays(db):
    left = store.KEEP_FAILED_MB * 1024 * 1024
    for job in db.execute("SELECT id, finished FROM jobs WHERE status='failed' ORDER BY finished DESC").fetchall():
        base = store.upload_dir(job["id"])
        if not os.path.isdir(base):
            continue
        left -= sum(os.path.getsize(os.path.join(d, f)) for d, _, names in os.walk(base) for f in names)
        if left < 0 or (job["finished"] or 0) < store.now() - store.KEEP_FAILED_DAYS * 86400:
            shutil.rmtree(base, ignore_errors=True)


def main():
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    store.init()
    next_cleanup = 0.0
    while True:
        try:
            with store.connect() as db:
                store.expire_leases(db)
                drop_failed_replays(db)
                if time.monotonic() >= next_cleanup:
                    next_cleanup = time.monotonic() + 900
                    cleanup(db)
        except Exception:  # noqa: BLE001 - try again next time
            traceback.print_exc()
        time.sleep(15)


if __name__ == "__main__":
    main()
