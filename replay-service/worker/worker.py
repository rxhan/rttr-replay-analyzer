"""Fetches jobs from the web site, hands them to the local sandboxes and brings back the reports.

Needs no open port: every connection goes out to SERVER_URL (API: web/worker_api.py). Both neighbours are treated as
untrusted. From the server come names and replays, which only the sandboxes open, and RTTR revisions, which the builder
checks against the official repository. Each sandbox has its own spool directory (protocol: sandbox/runner.py), where no
links are followed and sizes are limited.
"""
from __future__ import annotations

import gzip
import http.client
import json
import os
import re
import secrets
import shutil
import signal
import stat
import sys
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request

SPOOLS = os.environ.get("SPOOL_DIRS", "/spool/1").split(",")
ENGINES = os.environ.get("ENGINES_DIR", "/engines")
REQUESTS = os.environ.get("REQUESTS_DIR", "/requests")  # RTTR versions to build, read by engine/watch.sh
JOB_LIMIT = int(os.environ.get("JOB_LIMIT", 125 * 60))  # a little more than JOB_TIMEOUT in the sandbox
SETTLE = float(os.environ.get("SETTLE_SECONDS", 3))  # pause of a sandbox between two jobs
POLL = float(os.environ.get("POLL_SECONDS", 5))
HEARTBEAT = float(os.environ.get("HEARTBEAT_SECONDS", 15))
MB = 1024 * 1024
MAX_REPORT, MAX_RESULT, MAX_JOB, MAX_FILES = 64 * MB, MB, 1024 * MB // 2, 50
NOFOLLOW = getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)


def log(*args):
    print(*args, flush=True)


# ---------------------------------------------------------------- server

class Gone(Exception):
    """The job was deleted or belongs to someone else now."""


class Unreachable(Exception):
    """Try again later."""


class Rejected(Unreachable):
    """The server does not accept this request, trying again would not help."""
    detail = ""


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):  # would send the token to another address
        return None


class Server:
    def __init__(self, url, token, allow_http=False, area="worker"):
        u = urllib.parse.urlsplit(url)
        if u.scheme not in ("http", "https") or not u.hostname:
            sys.exit("SERVER_URL ist keine gültige Adresse.")
        # Without a dot: container on the same machine
        if u.scheme == "http" and "." in u.hostname and u.hostname != "127.0.0.1" and not allow_http:
            sys.exit("SERVER_URL muss mit https:// beginnen, sonst ist das Token unterwegs lesbar.")
        self.url, self.token, self.area = url.rstrip("/"), token, area
        self.held = set()  # jobs of all slots
        self.opener = urllib.request.build_opener(NoRedirect)

    def call(self, method, path, data=None, lease=None, sink=None, limit=MB):
        """JSON in, JSON out. bytes are sent as they are; with sink the answer is written to that file."""
        headers = {"Authorization": f"Bearer {self.token}", "User-Agent": "rttr-replay-worker"}
        if lease:
            headers["X-Lease"] = lease
        if isinstance(data, bytes):
            headers["Content-Type"] = "application/gzip"
        elif data is not None:
            data, headers["Content-Type"] = json.dumps(data).encode(), "application/json"
        req = urllib.request.Request(f"{self.url}/api/{self.area}/{path}", data, headers, method=method)
        try:
            with self.opener.open(req, timeout=60) as resp:
                if sink is None:
                    raw = resp.read(limit + 1)
                    out = json.loads(raw) if raw and len(raw) <= limit else {}
                    return out if isinstance(out, dict) else {}
                size = 0
                while chunk := resp.read(65536):
                    size += len(chunk)
                    if size > limit:
                        raise ValueError("more data than announced")
                    sink.write(chunk)
                if size != limit:
                    raise Unreachable("transfer incomplete")
        except urllib.error.HTTPError as e:
            if e.code == 410:
                raise Gone from None
            hint = ", Token ungültig oder entfernt" if e.code == 401 else ""
            permanent = 400 <= e.code < 500 and e.code not in (401, 408, 429)
            error = (Rejected if permanent else Unreachable)(f"HTTP {e.code}{hint}")
            if permanent:
                try:
                    error.detail = str(json.loads(e.read(4096))["error"])[:300]
                except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError):
                    pass
            raise error from None
        except (OSError, http.client.HTTPException, ValueError) as e:
            if isinstance(e, ValueError) and sink is not None:
                raise
            raise Unreachable(f"{type(e).__name__}: {e}") from None


# ---------------------------------------------------------------- files of the sandbox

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
        log(f"cannot remove {path}: {e}")


class Slot:
    """One sandbox with at most one job."""

    def __init__(self, server, path):
        self.server, self.path = server, path
        self.job = self.token = self.error = self.trouble = None
        self.since = self.free_at = self.beat_at = self.next_try = 0.0
        os.makedirs(path, exist_ok=True)
        self.clear()

    def p(self, name):
        return os.path.join(self.path, name)

    def call(self, method, path, data=None, **kw):
        return self.server.call(method, f"jobs/{self.job['id']}/{path}", data, lease=self.job["lease"], **kw)

    def clear(self):
        # The sandbox ends everything as soon as "in" is gone. Give it time, nothing of the old job may see the next one
        self.free_at = time.monotonic() + SETTLE
        self.remove_all()

    def remove_all(self):
        for n in ("in", "in.tmp", "out", "progress.json"):
            remove(self.p(n))

    def drop(self):
        if self.job:
            self.server.held.discard(self.job["id"])
        self.job = self.token = self.error = None
        self.clear()

    def claim(self):
        self.remove_all()
        if any(os.path.lexists(self.p(n)) for n in ("in", "in.tmp", "out")):
            return  # could not be cleared, try again later
        job = self.server.call("POST", "claim", {"held": list(self.server.held)}).get("job")
        if not job:
            return
        if not isinstance(job, dict) or not all(re.fullmatch(r"[\w-]{10,60}", str(job.get(k))) for k in ("id", "lease")):
            raise ValueError("invalid job")
        self.server.held.add(job["id"])
        self.job, self.token, self.error = job, secrets.token_hex(8), None
        self.since = self.beat_at = time.monotonic()
        log(f"job {job['id'][:6]}: started")
        try:
            self.fetch(job.get("files"), "map" if job.get("kind") == "map" else "replay")
        except (ValueError, KeyError, TypeError, OSError):
            traceback.print_exc()
            self.error = "Interner Fehler beim Start der Auswertung."

    def fetch(self, files, kind="replay"):
        if not isinstance(files, list) or not 0 < len(files) <= MAX_FILES:
            raise ValueError("invalid file list")
        names, sizes = [f["name"] for f in files], [f["size"] for f in files]
        if not all(type(s) is int and s >= 0 for s in sizes) or sum(sizes) > MAX_JOB:
            raise ValueError("invalid file sizes")
        for i, (name, size) in enumerate(zip(names, sizes)):
            if not re.fullmatch(r"[\w\-. ()]{1,60}\.(rpl|swd|wld)", name) or name.startswith("."):
                raise ValueError("invalid file name")
            os.makedirs(self.p(f"in.tmp/{i}"))
            with open(self.p(f"in.tmp/{i}/{name}"), "wb") as f:
                self.call("GET", f"files/{i}", sink=f, limit=size)
        with open(self.p("in.tmp/job.json"), "w", encoding="utf-8") as f:
            json.dump({"token": self.token, "files": names, "kind": kind}, f)
        os.rename(self.p("in.tmp"), self.p("in"))

    def deliver(self):
        """Bring the result to the server. Repeated as a whole until it worked."""
        if self.error:
            res = {"error": self.error}
        else:
            res = read_json(self.p("out"), "result.json", MAX_RESULT)
            if res is None or res.get("token") != self.token:
                remove(self.p("out"))  # leftover of an earlier job, or damaged: the time limit decides
                return
        reports = []
        for n, r in enumerate(res["reports"][:MAX_FILES] if isinstance(res.get("reports"), list) else []):
            r = r if isinstance(r, dict) else {}
            page = read_file(self.p("out"), f"{n}.html", MAX_REPORT) if r.get("file") == f"{n}.html" else None
            if page:
                self.call("PUT", f"reports/{n}", gzip.compress(page, 6))
            elif not r.get("error"):
                r = {**r, "error": "Interner Fehler bei der Auswertung."}
            reports.append(r)
        self.call("POST", "result", {"error": res.get("error"), "reports": reports})
        log(f"job {self.job['id'][:6]}: delivered")
        self.drop()

    def tick(self):
        now = time.monotonic()
        if now < self.next_try:
            return
        try:
            if not self.job:
                if now >= self.free_at:
                    self.claim()
                    if not self.job:
                        self.next_try = now + POLL
            elif self.error or os.path.lexists(self.p("out")):
                self.deliver()
            elif not os.path.lexists(self.p("in")):  # the server was unreachable during the download
                remove(self.p("in.tmp"))
                self.fetch(self.job["files"], "map" if self.job.get("kind") == "map" else "replay")
            elif now - self.since > JOB_LIMIT:
                self.error = "Die Auswertung hat zu lange gedauert."
            elif now - self.beat_at >= HEARTBEAT:
                pr = read_json(self.path, "progress.json", 4096) or {}
                fresh = pr.get("token") == self.token
                self.call("POST", "progress", {"step": pr.get("step"), "pct": pr.get("pct")} if fresh else {})
                self.beat_at = now
            else:
                return
            self.trouble = None
        except Gone:
            log(f"job {self.job['id'][:6]}: gone" if self.job else "job gone")
            self.drop()
        except Unreachable as e:
            if str(e) != self.trouble:  # once per kind of problem, not every few seconds
                log(f"server: {e}")
            self.trouble = str(e)
            if self.job and isinstance(e, Rejected):
                self.error = "Interner Fehler bei der Auswertung."
            self.next_try = time.monotonic() + 2 * POLL

    def release(self):
        if self.job:
            try:
                self.call("POST", "release")
                log(f"job {self.job['id'][:6]}: released")
            except (Gone, Unreachable):
                pass  # the lease ends by itself
            self.drop()

    def run(self, stop):
        while not stop.is_set():
            try:
                self.tick()
            except Exception:  # noqa: BLE001 - keep serving
                traceback.print_exc()
                if self.job:
                    self.error = "Interner Fehler bei der Auswertung."
                self.next_try = time.monotonic() + 2 * POLL
            stop.wait(1)
        self.release()


# ---------------------------------------------------------------- RTTR versions

def local_engines():
    ready, failed = {}, {}
    for name in os.listdir(ENGINES):
        rev, _, ext = name.partition(".")
        if not re.fullmatch(r"[0-9a-f]{8}", rev):
            continue
        try:
            if not ext:
                with open(os.path.join(ENGINES, rev, "engine.json"), encoding="utf-8") as f:
                    ready[rev] = str(json.load(f).get("commit_date", ""))[:10]
            elif ext == "failed":
                with open(os.path.join(ENGINES, name), encoding="utf-8") as f:
                    failed[rev] = f.read(500).strip()
        except (OSError, ValueError):
            pass
    return ready, {r: why for r, why in failed.items() if r not in ready}


def sync(server):
    ready, failed = local_engines()
    needed = server.call("POST", "sync", {"engines": ready, "failed": failed}).get("needed")
    for rev in needed[:100] if isinstance(needed, list) else []:
        if isinstance(rev, str) and re.fullmatch(r"[0-9a-f]{8}", rev) and rev not in ready and rev not in failed:
            path = os.path.join(REQUESTS, rev)
            if os.path.isdir(REQUESTS) and not os.path.exists(path):
                open(path, "w").close()
                log(f"engine {rev} requested")


def main():
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    url, token = os.environ.get("SERVER_URL", ""), os.environ.get("WORKER_TOKEN", "").strip()
    if not token:
        log("WORKER_TOKEN fehlt. Auf dem Server erzeugen: docker compose exec web python workers.py add <name>")
        stop.wait()
        return
    server = Server(url, token, os.environ.get("ALLOW_HTTP") == "1")
    log(f"server {server.url}, {len(SPOOLS)} sandboxes")
    threads = [threading.Thread(target=Slot(server, p).run, args=(stop,)) for p in SPOOLS]
    connected = None
    while not stop.is_set():
        try:
            sync(server)
            if connected is not True:
                log("connected")
            connected = True
        except (Gone, Unreachable) as e:
            if connected is not False:
                log(f"server: {e}")
            connected = False
        except Exception:  # noqa: BLE001
            traceback.print_exc()
        for t in threads:
            if connected and t.ident is None:  # claim only after the server knows our RTTR versions
                t.start()
        stop.wait(10)
    for t in threads:
        if t.ident is not None:
            t.join(8)


if __name__ == "__main__":
    main()
