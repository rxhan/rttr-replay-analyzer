"""Load test for your own installation: many visitors, each with an own address, behave like the web page.

Runs in a container in the network of the proxy and takes extra addresses there (needs NET_ADMIN), see README.
    load.py <folder with replays> [--visitors 100] [--uploads 30] [--ramp 20] [--url-host proxy] [--port 8080]
All jobs are deleted at the end.
"""
import argparse
import glob
import http.client
import ipaddress
import json
import os
import random
import socket
import subprocess
import threading
import time
from collections import Counter, defaultdict

times, codes, lock = defaultdict(list), Counter(), threading.Lock()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("replays")
    ap.add_argument("--visitors", type=int, default=100)
    ap.add_argument("--uploads", type=int, default=30, help="visitors who upload; the others only look around")
    ap.add_argument("--ramp", type=float, default=20)
    ap.add_argument("--minutes", type=float, default=30, help="give up after this time")
    ap.add_argument("--url-host", default="proxy")
    ap.add_argument("--port", type=int, default=8080)
    a = ap.parse_args()
    server = socket.gethostbyname(a.url_host)
    files = sorted(glob.glob(os.path.join(a.replays, "*.rpl")), key=os.path.getsize)
    net = ipaddress.ip_network(subprocess.run("ip -4 -o addr show eth0 | awk '{print $4}'", shell=True,
                                              capture_output=True, text=True).stdout.strip(), strict=False)
    ips = [str(net.network_address + 256 * 50 + 10 + i) for i in range(a.visitors)]  # x.y.50.10 ...
    for ip in ips:
        subprocess.run(["ip", "addr", "add", f"{ip}/32", "dev", "eth0"], check=True)
    stop = time.time() + a.minutes * 60
    all_done = threading.Event()
    waits = []

    def call(ip, kind, method, path, body=None, headers=None):
        t = time.time()
        try:
            c = http.client.HTTPConnection(server, a.port, timeout=60, source_address=(ip, 0))
            c.request(method, path, body, headers or {})
            r = c.getresponse()
            data, code = r.read(), r.status
            c.close()
        except OSError as e:
            data, code = b"", type(e).__name__
        with lock:
            times[kind].append(time.time() - t)
            codes[kind, code] += 1
        return code, data

    def visitor(i):
        ip, rnd = ips[i], random.Random(i)
        time.sleep(a.ramp * rnd.random())
        for p in ("/", "/static/style.css", "/static/upload.js"):
            call(ip, "Seite", "GET", p)
        if i >= a.uploads:
            while not all_done.is_set() and time.time() < stop:
                call(ip, "Seite", "GET", "/")
                all_done.wait(rnd.uniform(1, 5))
            return
        path = files[i % len(files)]
        with open(path, "rb") as f:
            raw = f.read()
        body = (b'--xx\r\nContent-Disposition: form-data; name="replays"; filename="' + os.path.basename(path).encode() +
                b'"\r\n\r\n' + raw + b"\r\n--xx--\r\n")
        code, data = call(ip, "Upload", "POST", "/api/jobs", body, {"Content-Type": "multipart/form-data; boundary=xx"})
        if code != 201:
            print("Upload abgelehnt", code, data[:100])
            return
        job, t0 = json.loads(data), time.time()
        call(ip, "Seite", "GET", job["url"])
        while time.time() < stop:
            code, data = call(ip, "Status", "GET", "/api/jobs/" + job["id"])
            s = json.loads(data) if code == 200 else {"status": "?", "ahead": 0}
            if s["status"] in ("done", "failed"):
                break
            time.sleep(8 if s["ahead"] > 3 else 2)
        with lock:
            waits.append((time.time() - t0, s["status"]))
        for r in s.get("reports", []):
            if r["url"]:
                call(ip, "Report", "GET", r["url"], headers={"Accept-Encoding": "gzip"})
        call(ip, "Loeschen", "DELETE", "/api/jobs/" + job["id"], headers={"X-Delete-Token": job["delete_token"]})

    threads = [threading.Thread(target=visitor, args=(i,), daemon=True) for i in range(a.visitors)]
    t0 = time.time()
    for t in threads:
        t.start()
    for t in threads[:a.uploads]:
        t.join()
    if not a.uploads:
        time.sleep(a.ramp + 60)
    took = time.time() - t0
    all_done.set()
    print(f"{a.visitors} Besucher, {a.uploads} Uploads, {took:.0f} s, {sum(map(len, times.values())) / took:.1f} Anfragen/s")
    for kind, v in times.items():
        v.sort()
        print(f"  {kind:9} {len(v):6}x  Median {v[len(v) // 2] * 1000:6.0f} ms  95 % {v[int(len(v) * .95)] * 1000:6.0f} ms"
              f"  max {v[-1] * 1000:6.0f} ms  {({c: n for (k, c), n in codes.items() if k == kind})}")
    if waits:
        w = sorted(x for x, _ in waits)
        print(f"  Auftraege {Counter(s for _, s in waits)}, bis fertig: Median {w[len(w) // 2]:.0f} s, max {w[-1]:.0f} s")


if __name__ == "__main__":
    main()
