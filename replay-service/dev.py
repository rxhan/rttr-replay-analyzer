"""Runs web app, worker, admin pages and two sandboxes locally without Docker (no isolation, only for development).

python dev.py [--port 8090] [--data DIR]      needs Flask; engines are looked up in <data>/engines/<rev8>/
The admin pages are on the next port, password: dev-password

On Windows the engine directory of the existing build is linked automatically (RTTR_BUILD, revision WINDOWS_REV).
"""
import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
WINDOWS_BUILD = os.environ.get("RTTR_BUILD") or r"C:\RTTR\s25client-replay\build"
WINDOWS_REV = "ef9709b6"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", default="8090")
    ap.add_argument("--data", default=os.path.join(tempfile.gettempdir(), "rttr-replay-service"),
                    help="outside of synchronised folders: on Windows it contains a link to the RTTR build")
    args = ap.parse_args()
    data = os.path.abspath(args.data)
    engines, spools = os.path.join(data, "engines"), [os.path.join(data, "spool", n) for n in "12"]
    for d in [engines, *spools]:
        os.makedirs(d, exist_ok=True)
    env = dict(os.environ, DATA_DIR=data, ENGINES_DIR=engines, SPOOL_DIRS=",".join(spools), PYTHONUNBUFFERED="1",
               ANALYZER_DIR=os.path.join(HERE, "..", "replay-analyzer"), MAPS_DIR=os.path.join(HERE, "..", "map-analysis"))
    if os.name == "nt" and os.path.isdir(WINDOWS_BUILD):
        target = os.path.join(engines, WINDOWS_REV)
        os.makedirs(target, exist_ok=True)
        if not os.path.exists(os.path.join(target, "bin")):  # exe and data share one directory on Windows
            subprocess.run(["cmd", "/c", "mklink", "/J", os.path.join(target, "bin"), WINDOWS_BUILD], check=True)
        with open(os.path.join(target, "engine.json"), "w", encoding="utf-8") as f:
            f.write('{"commit_date": "2026-11-05"}')
        env["PATH"] = r"C:\msys64\ucrt64\bin;" + env["PATH"]
    run = lambda *cmd, **extra: subprocess.Popen([sys.executable, *cmd], cwd=os.path.join(HERE, "web"),  # noqa: E731
                                                 env={**env, **extra})
    os.environ["DATA_DIR"] = data
    sys.path.insert(0, os.path.join(HERE, "web"))
    import store
    store.init()
    with store.connect() as db:
        db.execute("DELETE FROM workers WHERE name='dev'")
        token = store.add_worker(db, "dev")
        store.set_setting(db, "admin_hash", store.digest(token))
    from werkzeug.security import generate_password_hash
    requests, admin_data, site = os.path.join(data, "requests"), os.path.join(data, "admin"), f"http://127.0.0.1:{args.port}"
    for d in (requests, admin_data):
        os.makedirs(d, exist_ok=True)
    with open(os.path.join(admin_data, "password"), "w", encoding="utf-8") as f:
        f.write(generate_password_hash("dev-password"))
    shutil.copy(os.path.join(HERE, "web", "static", "style.css"), os.path.join(HERE, "worker", "static"))
    env.update(SERVER_URL=site, REQUESTS_DIR=requests, ADMIN_DATA=admin_data, BUILD_LOGS=os.path.join(data, "logs"))
    procs = [run("-m", "flask", "--app", "app", "run", "--port", args.port), run("janitor.py"),
             run(os.path.join(HERE, "worker", "worker.py"), WORKER_TOKEN=token),
             run("-m", "flask", "--app", "admin", "run", "--port", str(int(args.port) + 1), ADMIN_TOKEN=token,
                 PYTHONPATH=os.path.join(HERE, "worker"))]
    procs += [run(os.path.join(HERE, "sandbox", "runner.py"), "--loop", SPOOL_DIR=s) for s in spools]
    try:
        while all(p.poll() is None for p in procs):
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        for p in procs:
            p.terminate()


if __name__ == "__main__":
    main()
