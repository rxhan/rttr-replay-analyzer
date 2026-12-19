"""Simulates and analyses replays with the engine of their version: in sync with the recorded checksums, report ok?

Run in the sandbox image: check_replays.py <folder with *.rpl> <out folder for reports> [--jobs N] [--wait] [--rev REV8]
--wait: wait for engines that are still being built
"""
import argparse
import glob
import os
import sys
import tempfile
import time
import traceback
from concurrent.futures import ProcessPoolExecutor

sys.path[:0] = ["/opt/sandbox", os.environ.get("ANALYZER_DIR", "/opt/analyzer")]
import analyze  # noqa: E402
import runner  # noqa: E402
from rttr_replay import load_replay  # noqa: E402


def check(path, out):
    name, t0 = os.path.basename(path), time.monotonic()
    try:
        rp = load_replay(path)
        with tempfile.TemporaryDirectory() as tmp:
            sim = runner.simulate(rp, name, tmp, lambda gf: None)
        secs = time.monotonic() - t0
        data = analyze.analyse([rp], {path: sim})
        html = analyze.render_html(data, os.path.join(runner.ANALYZER, "report_template.html"))
        with open(os.path.join(out, name[:-4] + ".html"), "w", encoding="utf-8") as f:
            f.write(html)
        if sim["async_count"]:
            return name, secs, f"ASYNCHRON ab GF {sim['first_async_gf']} von {rp.last_gf} ({sim['async_count']}x)"
        return name, secs, "ok"
    except Exception as e:  # noqa: BLE001
        return name, time.monotonic() - t0, f"FEHLER {type(e).__name__}: {e} | {traceback.format_exc(limit=-1)[-200:]!r}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("replays")
    ap.add_argument("out")
    ap.add_argument("--jobs", type=int, default=2)
    ap.add_argument("--wait", action="store_true")
    ap.add_argument("--rev")
    a = ap.parse_args()
    todo = {p: load_replay(p).revision for p in sorted(glob.glob(os.path.join(a.replays, "*.rpl")))}
    todo = {p: r for p, r in todo.items() if a.rev in (None, r)}
    good = total = 0
    running = set()
    with ProcessPoolExecutor(a.jobs) as ex:
        while todo or running:
            ready = [p for p, r in todo.items() if os.path.isfile(f"{runner.ENGINES}/{r}/engine.json") or not a.wait]
            for p in ready:
                del todo[p]
                running.add(ex.submit(check, p, a.out))
            for f in [f for f in running if f.done()]:
                running.discard(f)
                name, secs, msg = f.result()
                total, good = total + 1, good + (msg == "ok")
                print(f"{name:46} {secs:6.1f} s  {msg}", flush=True)
            time.sleep(1)
    print(f"{good} von {total} in Ordnung")
    sys.exit(good != total)


if __name__ == "__main__":
    main()
