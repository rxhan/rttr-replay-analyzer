"""Checks an engine against reference simulations: same replays, same numbers?

python3 compare_engine.py <engine dir> <folder with *.rpl and their *.sim.json> [--jobs N]
In the sandbox image: see README.md, "Abgleich".
"""
import argparse
import glob
import json
import os
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor


def check(engine, rpl):
    with tempfile.TemporaryDirectory() as tmp:
        out, t0 = os.path.join(tmp, "o.json"), time.monotonic()
        res = subprocess.run([os.path.join(engine, "bin", "replay-stats"), rpl, out], capture_output=True, cwd=tmp,
                             env={**os.environ, "HOME": tmp, "LD_LIBRARY_PATH": os.path.join(engine, "lib")})
        secs = time.monotonic() - t0
        if not os.path.isfile(out):
            return f"FEHLER rc {res.returncode}: {res.stderr.decode(errors='replace')[-300:]}", secs
        with open(out, encoding="utf-8") as f:
            new = json.load(f)
    with open(os.path.splitext(rpl)[0] + ".sim.json", encoding="utf-8") as f:
        ref = json.load(f)
    if new["async_count"]:
        return f"FEHLER asynchron ab GF {new['first_async_gf']}", secs
    diff = [k for k in ref if ref[k] != new.get(k)]
    return ("gleich" if not diff else f"ABWEICHUNG in {', '.join(diff)}"), secs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("engine")
    ap.add_argument("replays")
    ap.add_argument("--jobs", type=int, default=2)
    a = ap.parse_args()
    files = [os.path.abspath(p) for p in sorted(glob.glob(os.path.join(a.replays, "*.rpl")))
             if os.path.isfile(os.path.splitext(p)[0] + ".sim.json")]
    with ThreadPoolExecutor(a.jobs) as ex:
        results = []
        for p, (msg, secs) in zip(files, ex.map(lambda p: check(os.path.abspath(a.engine), p), files)):
            print(f"{os.path.basename(p):32} {secs:6.1f} s  {msg}", flush=True)
            results.append(msg == "gleich")
    print(f"{sum(results)} von {len(results)} gleich")
    sys.exit(0 if results and all(results) else 1)


if __name__ == "__main__":
    main()
