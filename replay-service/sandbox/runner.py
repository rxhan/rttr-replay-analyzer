"""Analyses one job from the spool directory, then exits (Docker restarts the container with a clean state).

Protocol (all inside SPOOL_DIR, written by worker/worker.py unless noted):
    in/job.json            {"token": str, "files": [name, ...], "kind": "replay" | "map"}   appears atomically by rename
    in/<index>/<name>      the uploaded replays
    started                token of the job being worked on        (written here)
    progress.json          {"token", "step", "pct"}                (written here)
    out/result.json        {"token", "ok", "error", "reports"}     (written here, out/ appears by rename)
    out/<n>.html           reports
The worker removes in/ and out/ afterwards.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import traceback

SPOOL = os.environ.get("SPOOL_DIR", "/spool")
ENGINES = os.environ.get("ENGINES_DIR", "/engines")
ANALYZER = os.environ.get("ANALYZER_DIR", "/opt/analyzer")
MAPS = os.environ.get("MAPS_DIR", "/opt/maps")
SIM_TIMEOUT = int(os.environ.get("SIM_TIMEOUT", 60 * 60))
JOB_TIMEOUT = int(os.environ.get("JOB_TIMEOUT", 120 * 60))
MAX_GAME_HOURS = 48  # per replay
GF_PER_HOUR = 72000
MB = 1024 * 1024
POSIX = os.name == "posix"

IN, OUT = os.path.join(SPOOL, "in"), os.path.join(SPOOL, "out")
PROGRESS, STARTED = os.path.join(SPOOL, "progress.json"), os.path.join(SPOOL, "started")


class UserError(Exception):
    """Message is shown to the person who uploaded the replay."""


def write_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, path)


def publish(token, ok, reports=(), error=None, src=None):
    """Make out/ visible in one step."""
    tmp = src or OUT + ".tmp"
    os.makedirs(tmp, exist_ok=True)
    write_json(os.path.join(tmp, "result.json"), {"token": token, "ok": ok, "error": error, "reports": list(reports)})
    os.rename(tmp, OUT)


# ---------------------------------------------------------------- job process

class Progress:
    """One overall percentage: simulation is nearly all of the time, weighted by game length."""

    def __init__(self, token):
        self.token, self.last = token, 0.0

    def set(self, step, pct, force=False):
        if force or time.monotonic() - self.last >= 1:
            self.last = time.monotonic()
            write_json(PROGRESS, {"token": self.token, "step": step, "pct": int(pct)})


def limits():
    import resource
    resource.setrlimit(resource.RLIMIT_AS, (1024 * MB, 1024 * MB))
    resource.setrlimit(resource.RLIMIT_FSIZE, (256 * MB, 256 * MB))
    resource.setrlimit(resource.RLIMIT_CPU, (SIM_TIMEOUT, SIM_TIMEOUT + 5))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


def simulate(rp, name, tmp, on_progress):
    engine = os.path.join(ENGINES, rp.revision)
    exe = os.path.join(engine, "bin", "replay-stats" + ("" if POSIX else ".exe"))
    if not re.fullmatch(r"[0-9a-f]{8}", rp.revision) or not os.path.isfile(exe):
        raise UserError(f"{name}: Die RTTR-Version {rp.revision[:8]!r} wird noch nicht unterstützt.")
    out = os.path.join(tmp, "sim.json")
    env = {"PATH": os.environ.get("PATH", ""), "HOME": tmp, "TMPDIR": tmp, "LC_ALL": "C.UTF-8",
           "LD_LIBRARY_PATH": os.path.join(engine, "lib")}
    if not POSIX:  # local tests
        env.update({k: os.environ[k] for k in ("SYSTEMROOT", "TEMP", "TMP", "USERPROFILE") if k in os.environ})
    proc = subprocess.Popen([exe, os.path.abspath(rp.path), out], cwd=tmp, env=env, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, preexec_fn=limits if POSIX else None)
    timed_out = threading.Event()
    timer = threading.Timer(SIM_TIMEOUT, lambda: (timed_out.set(), proc.kill()))
    timer.start()
    tail = []
    try:
        while line := proc.stdout.readline(4096):
            text = line.decode("utf-8", "replace").rstrip()
            tail = (tail + [text])[-15:]
            if m := re.match(r"GF (\d+) / (\d+)", text):
                on_progress(int(m[1]))
        rc = proc.wait()
    finally:
        timer.cancel()
        if proc.poll() is None:
            proc.kill()
    if timed_out.is_set():
        raise UserError(f"{name}: Die Nachsimulation hat zu lange gedauert.")
    if rc not in (0, 2) or not os.path.isfile(out):  # 2 = finished, but out of sync
        print(f"simulation failed (rc {rc}):", *tail, sep="\n  ")
        raise UserError(f"{name}: Das Replay konnte nicht nachsimuliert werden.")
    with open(out, encoding="utf-8") as f:
        data = json.load(f)
    os.remove(out)
    return data


def analyse_job(job, out_dir):
    sys.path.insert(0, ANALYZER)
    import analyze
    from rttr_replay import load_replay

    progress = Progress(job["token"])
    progress.set("Replays lesen", 0, True)
    replays = []
    for i, name in enumerate(job["files"]):
        try:
            rp = load_replay(os.path.join(IN, str(i), name))
        except Exception as e:  # noqa: BLE001 - any parser error means a broken or foreign file
            print(f"parse error in file {i}: {type(e).__name__}: {e}")
            raise UserError(f"{name}: Die Datei ist beschädigt oder kein lesbares RTTR-Replay.") from e
        if not rp.start_gf <= rp.last_gf <= rp.start_gf + MAX_GAME_HOURS * GF_PER_HOUR:
            raise UserError(f"{name}: Die Spieldauer ist ungültig oder länger als {MAX_GAME_HOURS} Stunden.")
        if not rp.used_players():
            raise UserError(f"{name}: Das Replay enthält keine Spieler.")
        replays.append(rp)

    games = analyze.group_games(replays)
    total = sum(r.last_gf - r.start_gf for r in replays) or 1
    done_gf, reports = 0, []
    for n, parts in enumerate(games):
        info = {"parts": [os.path.basename(r.path) for r in parts], "map": parts[0].map_name}
        try:
            sims = {}
            for r in parts:
                name = os.path.basename(r.path)
                step = f"Simuliere {name}"
                progress.set(step, 95 * done_gf / total, True)
                with tempfile.TemporaryDirectory() as tmp:
                    sims[r.path] = simulate(
                        r, name, tmp, lambda gf, r=r: progress.set(step, 95 * (done_gf + gf - r.start_gf) / total))
                done_gf += r.last_gf - r.start_gf
            progress.set("Report erstellen", 95 * done_gf / total, True)
            data = analyze.analyse(parts, sims)
            with open(os.path.join(out_dir, f"{n}.html"), "w", encoding="utf-8") as f:
                f.write(analyze.render_html(data, os.path.join(ANALYZER, "report_template.html")))
            info.update(file=f"{n}.html", duration_min=round(data["duration_min"]), saved=data["saved"],
                        players=[p["name"] for p in data["players"]], warnings=data["warnings"],
                        async_parts=[os.path.basename(r.path) for r in parts if sims[r.path].get("async_count")])
        except UserError as e:
            info["error"] = str(e)
        except Exception:  # noqa: BLE001 - one broken game must not lose the others
            traceback.print_exc()
            info["error"] = "Interner Fehler bei der Auswertung."
        reports.append(info)
    return reports


MAP_STEPS = {"Karte lesen": 5, "Bauplätze berechnen": 15, "Laufwege berechnen": 45, "Übersichtsbild zeichnen": 70}


def analyse_map(job, out_dir):
    """Map analysis of one .swd/.wld file or of the map inside a replay. Needs no engine."""
    sys.path[:0] = [ANALYZER, MAPS]
    import map_report
    import rttr_map

    if POSIX:
        limits()  # the map is parsed in this process
    progress = Progress(job["token"])
    name = job["files"][0]
    with open(os.path.join(IN, "0", name), "rb") as f:
        data = f.read()
    try:
        page, info = map_report.build(data, name, lambda step: progress.set(step, MAP_STEPS.get(step, 0), True))
    except rttr_map.MapError as e:
        raise UserError(f"{name}: {e}") from e
    except MemoryError as e:
        raise UserError(f"{name}: Die Karte ist zu groß.") from e
    except Exception as e:  # noqa: BLE001 - any parser error means a broken or foreign file
        traceback.print_exc()
        raise UserError(f"{name}: Die Datei ist beschädigt oder keine lesbare Karte.") from e
    progress.set("Report speichern", 95, True)
    with open(os.path.join(out_dir, "0.html"), "w", encoding="utf-8") as f:
        f.write(page)
    return [{"kind": "map", "parts": [name], "file": "0.html", **info}]


def child():
    with open(os.path.join(IN, "job.json"), encoding="utf-8") as f:
        job = json.load(f)
    work = OUT + ".tmp"
    shutil.rmtree(work, ignore_errors=True)
    os.makedirs(work)
    try:
        reports = (analyse_map if job.get("kind") == "map" else analyse_job)(job, work)
        ok = any("file" in r for r in reports)
        publish(job["token"], ok, reports, None if ok else "; ".join(r["error"] for r in reports), work)
    except UserError as e:
        publish(job["token"], False, error=str(e), src=work)


# ---------------------------------------------------------------- supervisor

def current_token():
    try:
        with open(os.path.join(IN, "job.json"), encoding="utf-8") as f:
            return json.load(f)["token"]
    except (OSError, ValueError, KeyError, TypeError):
        return None


def protect_self():
    """The analysis runs under the same user: keep it from reading or changing this process (ptrace, /proc/1/mem)."""
    import ctypes
    if ctypes.CDLL(None, use_errno=True).prctl(4, 0, 0, 0, 0):  # PR_SET_DUMPABLE
        sys.exit("prctl failed")


def run_once():
    with open(os.path.join(IN, "job.json"), encoding="utf-8") as f:
        token = json.load(f)["token"]
    try:
        with open(STARTED, encoding="utf-8") as f:
            crashed = f.read() == token
    except OSError:
        crashed = False
    if crashed:  # the container died while working on it (e.g. out of memory): do not try forever
        publish(token, False, error="Die Auswertung ist abgebrochen. Möglicherweise ist die Partie zu groß.")
        return
    with open(STARTED, "w", encoding="utf-8") as f:
        f.write(token)
    proc = subprocess.Popen([sys.executable, os.path.abspath(__file__), "--child"], start_new_session=POSIX)
    error = "Interner Fehler bei der Auswertung."
    deadline = time.monotonic() + JOB_TIMEOUT
    # End as soon as the worker can see a result or has taken the job away. A process that a manipulated replay
    # has taken over must not be alive when the next job arrives.
    while proc.poll() is None and not os.path.lexists(OUT) and current_token() == token:
        if time.monotonic() > deadline:
            error = "Die Auswertung hat zu lange gedauert."
            break
        time.sleep(0.2)
    if os.getpid() == 1:  # only inside the container, where this means all processes of this container
        try:
            os.kill(-1, signal.SIGKILL)
        except ProcessLookupError:
            pass  # nothing left
    elif proc.poll() is None:  # local development
        try:
            proc.wait(2)
        except subprocess.TimeoutExpired:
            proc.kill()
    proc.wait()
    if not os.path.lexists(OUT) and current_token() == token:
        shutil.rmtree(OUT + ".tmp", ignore_errors=True)
        publish(token, False, error=error)


def main():
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    start = time.monotonic()
    if os.getpid() == 1:
        protect_self()
    while True:
        if os.path.isfile(os.path.join(IN, "job.json")) and not os.path.lexists(OUT):
            run_once()
            if "--loop" not in sys.argv:
                # Docker delays the restart more and more for containers that lived less than 10 seconds
                time.sleep(max(0.0, 10.5 - (time.monotonic() - start)))
                return
        time.sleep(0.5)


if __name__ == "__main__":
    child() if "--child" in sys.argv else main()
