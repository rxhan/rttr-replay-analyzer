"""Run: python -m unittest discover -s tests     (needs Flask, no engine and no Docker)"""
import gzip
import io
import json
import os
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor

TMP = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ.update(DATA_DIR=os.path.join(TMP.name, "data"), ENGINES_DIR=os.path.join(TMP.name, "engines"),
                  SPOOL_DIRS=os.path.join(TMP.name, "spool"),
                  REQUESTS_DIR=os.path.join(TMP.name, "requests"), SETTLE_SECONDS="0", POLL_SECONDS="0",
                  HEARTBEAT_SECONDS="0", ADMIN_DATA=os.path.join(TMP.name, "admin"),
                  BUILD_LOGS=os.path.join(TMP.name, "logs"), JOBS_PER_HOUR="5", MAX_FILES="3", MIN_FREE_MB="0")
sys.path[:0] = [os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", d) for d in ("web", "worker")]
os.makedirs(os.environ["ADMIN_DATA"])
from werkzeug.security import generate_password_hash  # noqa: E402
from werkzeug.serving import WSGIRequestHandler, make_server  # noqa: E402

import admin  # noqa: E402
import app as web  # noqa: E402
import janitor  # noqa: E402
import store  # noqa: E402
import worker  # noqa: E402
import workers  # noqa: E402
from test_map import swd  # noqa: E402

ENGINES, SPOOL = worker.ENGINES, worker.SPOOLS[0]
os.makedirs(worker.REQUESTS)
WSGIRequestHandler.log = lambda *_: None
HTTP = make_server("127.0.0.1", 0, web.app, threaded=True)  # the worker talks to the site over real HTTP
URL = f"http://127.0.0.1:{HTTP.port}"
threading.Thread(target=HTTP.serve_forever, daemon=True).start()


def rpl(rev=b"aaaaaaaa", major=8, tail=b"x"):
    return b"RTTRRP2" + bytes([major, 4]) + rev + tail


def put(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)


class ServiceTest(unittest.TestCase):
    def setUp(self):
        self.c = web.app.test_client()
        put(os.path.join(ENGINES, "aaaaaaaa", "engine.json"), b'{"commit_date": "2026-11-05T00:00:00"}')
        with store.connect() as db:
            db.execute("DELETE FROM jobs")
            db.execute("DELETE FROM workers")
            db.execute("DELETE FROM settings")
            self.server = worker.Server(URL, store.add_worker(db, "a"))
        worker.sync(self.server)
        self.slot = worker.Slot(self.server, SPOOL)

    def upload(self, *files, ip="1.2.3.4", kind=None):
        data = {"replays": [(io.BytesIO(d), n) for n, d in files], **({"kind": kind} if kind else {})}
        return self.c.post("/api/jobs", data=data, environ_base={"REMOTE_ADDR": ip})

    def status(self, job_id):
        return self.c.get("/api/jobs/" + job_id).json

    def tick(self):
        worker.sync(self.server)
        self.slot.tick()

    def age(self, job_id, seconds=999):
        with store.connect() as db:
            db.execute("UPDATE jobs SET lease_until=lease_until-? WHERE id=?", (seconds, job_id))
            store.expire_leases(db)

    def answer(self, reports, token=None, **files):
        """What a sandbox would leave behind."""
        with open(os.path.join(SPOOL, "in", "job.json"), encoding="utf-8") as f:
            token = token or json.load(f)["token"]
        for n, body in files.items():
            put(os.path.join(SPOOL, "out", n[1:] + ".html"), body)
        put(os.path.join(SPOOL, "out", "result.json"),
            json.dumps({"token": token, "ok": True, "error": None, "reports": reports}).encode())

    def test_whole_run(self):
        r = self.upload(("teil 2.rpl", rpl(tail=b"2")), ("teil 1.rpl", rpl(tail=b"1")), ("kopie.rpl", rpl(tail=b"1")))
        self.assertEqual(r.status_code, 201)
        job = r.json["id"]
        self.assertEqual(self.status(job)["files"], ["teil 2.rpl", "teil 1.rpl"])  # duplicate dropped
        self.tick()
        self.assertEqual(self.status(job)["status"], "running")
        self.assertTrue(os.path.isfile(os.path.join(SPOOL, "in", "1", "teil 1.rpl")))
        self.answer([{"file": "0.html", "map": "<b>Karte", "parts": ["teil 1.rpl", "teil 2.rpl"], "duration_min": 90,
                      "players": ["A"], "warnings": [], "async_parts": [], "unknown": "x"},
                     {"map": "B", "parts": ["b.rpl"], "error": "kaputt"}], _0=b"<h1>Report</h1>")
        self.tick()
        s = self.status(job)
        self.assertEqual((s["status"], len(s["reports"])), ("done", 2))
        self.assertNotIn("unknown", s["reports"][0])
        self.assertIsNone(s["reports"][1]["url"])
        self.assertFalse(os.path.exists(store.upload_dir(job)))
        self.assertEqual(os.listdir(SPOOL), [])
        page = self.c.get(s["reports"][0]["url"] + "?download=1")
        self.assertEqual(page.data, b"<h1>Report</h1>")
        raw = self.c.get(s["reports"][0]["url"], headers={"Accept-Encoding": "gzip"})
        self.assertEqual(gzip.decompress(raw.data), page.data)
        self.assertEqual((raw.headers["Content-Encoding"], page.headers.get("Content-Encoding")), ("gzip", None))
        self.assertIn("sandbox", page.headers["Content-Security-Policy"])
        self.assertIn("teil 1_gesamt.html", page.headers["Content-Disposition"])
        self.assertEqual(self.c.delete("/api/jobs/" + job, headers={"X-Delete-Token": "x"}).status_code, 403)
        self.assertEqual(self.c.delete("/api/jobs/" + job, headers={"X-Delete-Token": r.json["delete_token"]}).status_code, 204)
        self.assertEqual(self.c.get(s["reports"][0]["url"]).status_code, 404)

    def test_map_job(self):
        r = self.upload(("Meine Karte.SWD", swd()), kind="map")
        self.assertEqual(r.status_code, 201)
        job = r.json["id"]
        s = self.status(job)
        self.assertEqual((s["status"], s["kind"], s["files"], s["revisions"]), ("queued", "map", ["Meine Karte.swd"], []))
        self.tick()
        self.assertEqual(self.status(job)["status"], "running")
        with open(os.path.join(SPOOL, "in", "job.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f)["kind"], "map")
        self.assertTrue(os.path.isfile(os.path.join(SPOOL, "in", "0", "Meine Karte.swd")))
        self.answer([{"kind": "map", "file": "0.html", "map": "Testinsel", "size": "24 x 20", "players": ["Anna", "Spieler 2"],
                      "parts": ["Meine Karte.swd"], "duration_min": "x"}], _0=b"<h1>Karte</h1>")
        self.tick()
        s = self.status(job)
        self.assertEqual(s["status"], "done")
        rep = s["reports"][0]
        self.assertEqual((rep["kind"], rep["size"], rep["players"], rep.get("duration_min")),
                         ("map", "24 x 20", ["Anna", "Spieler 2"], None))
        page = self.c.get(rep["url"] + "?download=1")
        self.assertIn("Meine Karte_karte.html", page.headers["Content-Disposition"])
        self.assertIn("allow-downloads", page.headers["Content-Security-Policy"])
        # a replay with the map inside needs no engine of its version
        r = self.upload(("spiel.rpl", rpl(rev=b"12345678")), kind="map")
        self.assertEqual((r.status_code, self.status(r.json["id"])["status"]), (201, "queued"))

    def test_map_rejects(self):
        for files, kind in (([("a.swd", swd()), ("b.swd", swd(name=b"B"))], "map"), ([("a.txt", b"hello")], "map"),
                            ([("a.swd", b"RTTRRP2" + bytes(20))], "map"), ([("a.rpl", rpl(major=6))], "map"),
                            ([("a.rpl", swd())], "map"), ([("a.swd", swd())], "other"), ([("a.swd", swd())], None)):
            self.assertEqual(self.upload(*files, kind=kind).status_code, 400, (files[0][0], kind))
        self.assertEqual(web.clean_name("C:\\maps\\Insel.WLD", 0, web.MAP_TYPES), "Insel.wld")
        self.assertEqual(web.clean_name("Insel.txt", 0, web.MAP_TYPES), "Insel.txt.swd")
        self.assertEqual(web.clean_name(".swd", 0, web.MAP_TYPES), "karte-1.swd")

    def test_rejects(self):
        before = os.listdir(os.path.join(store.DATA, "uploads"))
        for files in ([("a.rpl", b"hello")], [("a.rpl", rpl(major=6))], [("a.rpl", rpl(rev=b"../../xx"))],
                      [(f"{i}.rpl", rpl(tail=bytes([i]))) for i in range(4)], []):
            self.assertEqual(self.upload(*files).status_code, 400, files)
        self.assertEqual(os.listdir(os.path.join(store.DATA, "uploads")), before)  # nothing left behind

    def test_names(self):
        for raw, want in (("../../etc/passwd", "passwd.rpl"), ("C:\\x\\Spiel ä.RPL", "Spiel ä.rpl"), ("..rpl", "replay-1.rpl"),
                          ("<img src=x>.rpl", "_img src_x_.rpl"), ("a" * 300 + ".rpl", "a" * 60 + ".rpl")):
            self.assertEqual(web.clean_name(raw, 0), want)

    def test_rate_limit(self):
        for i in range(5):
            self.assertEqual(self.upload((f"{i}.rpl", rpl(tail=bytes([i])))).status_code, 201)
        self.assertEqual(self.upload(("x.rpl", rpl())).status_code, 429)
        self.assertEqual(self.upload(("x.rpl", rpl()), ip="9.9.9.9").status_code, 201)

    def test_rate_limit_with_parallel_uploads(self):
        with ThreadPoolExecutor(12) as ex:
            codes = list(ex.map(lambda i: web.app.test_client().post(
                "/api/jobs", data={"replays": [(io.BytesIO(rpl(tail=bytes([i]))), "a.rpl")]},
                environ_base={"REMOTE_ADDR": "5.5.5.5"}).status_code, range(12)))
        self.assertEqual((codes.count(201), codes.count(429)), (5, 7))
        with store.connect() as db:
            known = {r["id"] for r in db.execute("SELECT id FROM jobs")}
        self.assertEqual(known - set(os.listdir(os.path.join(store.DATA, "uploads"))), set())

    def test_other_sites_cannot_upload(self):
        r = self.c.post("/api/jobs", data={"replays": [(io.BytesIO(rpl()), "a.rpl")]},
                        headers={"Sec-Fetch-Site": "cross-site"})
        self.assertEqual(r.status_code, 403)

    def test_fair_queue(self):
        a = [self.upload(("a.rpl", rpl(tail=bytes([i])))).json["id"] for i in range(3)]
        b = [self.upload(("b.rpl", rpl(tail=bytes([i]))), ip="2.2.2.2").json["id"] for i in range(2)]
        with store.connect() as db:
            self.assertEqual([j["id"] for j in store.queue(db)], [a[0], b[0], a[1], b[1], a[2]])
        self.tick()  # a[0] is running now and still counts for its visitor
        self.assertEqual([self.status(j)["ahead"] for j in (b[0], a[1], b[1], a[2])], [0, 1, 2, 3])

    def test_waits_for_engine(self):
        good = self.upload(("a.rpl", rpl(rev=b"bbbbbbbb", major=7))).json["id"]
        bad = self.upload(("a.rpl", rpl(rev=b"cccccccc"))).json["id"]
        self.tick()
        self.assertEqual(self.status(good)["status"], "waiting_engine")
        self.assertEqual(sorted(os.listdir(worker.REQUESTS)), ["bbbbbbbb", "cccccccc"])
        put(os.path.join(ENGINES, "bbbbbbbb", "engine.json"), b"{}")
        put(os.path.join(ENGINES, "cccccccc.failed"), b"nicht offiziell")
        self.tick()
        self.assertEqual(self.status(good)["status"], "running")
        self.assertEqual((self.status(bad)["status"], self.status(bad)["error"]), ("failed", "nicht offiziell"))
        self.assertEqual(self.upload(("a.rpl", rpl(rev=b"cccccccc"))).status_code, 400)

    def test_stale_and_hostile_results(self):
        job = self.upload(("a.rpl", rpl())).json["id"]
        self.tick()
        self.answer([{"file": "0.html"}], token="old", _0=b"x")
        self.tick()
        self.assertEqual(self.status(job)["status"], "running")  # answer of an earlier job is ignored
        self.answer([{"file": "../../secret"}, 5, {"file": "0.html", "players": {"a": 1}, "duration_min": "9"}])
        self.tick()
        self.assertEqual(self.status(job)["status"], "failed")

    @unittest.skipUnless(os.name == "posix", "needs symbolic links")
    def test_links_are_not_followed(self):
        secret = os.path.join(TMP.name, "secret")
        put(secret, b"secret")
        job = self.upload(("a.rpl", rpl())).json["id"]
        self.tick()
        self.answer([{"file": "0.html"}])
        os.symlink(secret, os.path.join(SPOOL, "out", "0.html"))
        self.tick()
        self.assertEqual(self.status(job)["status"], "failed")
        os.symlink(TMP.name, os.path.join(SPOOL, "out"))
        self.slot.clear()
        self.assertTrue(os.path.exists(secret))

    def test_deleted_while_running(self):
        r = self.upload(("a.rpl", rpl())).json
        self.tick()
        self.c.delete("/api/jobs/" + r["id"], headers={"X-Delete-Token": r["delete_token"]})
        self.tick()
        self.assertIsNone(self.slot.job)

    def test_silent_worker_loses_job(self):
        job = self.upload(("a.rpl", rpl())).json["id"]
        self.tick()
        with store.connect() as db:
            other = worker.Server(URL, store.add_worker(db, "b"))
        other.call("POST", "sync", {"engines": {"aaaaaaaa": "2026-11-05"}})
        self.assertIsNone(other.call("POST", "claim")["job"])
        self.age(job)
        self.assertEqual(self.status(job)["status"], "queued")
        taken = other.call("POST", "claim")["job"]
        self.assertEqual(taken["id"], job)
        self.answer([{"file": "0.html"}], _0=b"late")
        self.tick()  # 410, the result of the first worker is dropped
        self.assertIsNone(self.slot.job)
        self.assertEqual(self.status(job)["status"], "running")
        self.assertFalse(os.path.exists(store.report_dir(job)))
        other.call("POST", f"jobs/{job}/result", {"error": "x"}, lease=taken["lease"])
        other.call("POST", f"jobs/{job}/result", {"error": "y"}, lease=taken["lease"])  # repeated: no harm
        self.assertEqual((self.status(job)["status"], self.status(job)["error"]), ("failed", "x"))

    def test_short_interruption_keeps_the_work(self):
        job = self.upload(("a.rpl", rpl())).json["id"]
        self.tick()
        self.age(job)
        other = worker.Slot(self.server, SPOOL + "2")  # second sandbox of the same worker must not take it
        other.tick()
        self.assertIsNone(other.job)
        self.answer([{"file": "0.html"}], _0=b"still good")
        self.tick()
        self.assertEqual(self.status(job)["status"], "done")

    def test_gives_up_after_three_attempts(self):
        job = self.upload(("a.rpl", rpl())).json["id"]
        for want in ("queued", "queued", "failed"):
            self.slot.drop()
            self.tick()
            self.assertEqual(self.status(job)["status"], "running")
            self.age(job)
            self.assertEqual(self.status(job)["status"], want)

    def test_planned_stop_gives_job_back(self):
        job = self.upload(("a.rpl", rpl())).json["id"]
        for _ in range(5):  # does not count as an attempt
            self.tick()
            self.assertEqual(self.status(job)["status"], "running")
            self.slot.release()
            self.assertEqual(self.status(job)["status"], "queued")

    def test_server_away(self):
        job = self.upload(("a.rpl", rpl())).json["id"]
        self.tick()
        self.answer([{"file": "0.html"}], _0=b"x")
        self.server.url = "http://127.0.0.1:1"
        self.slot.tick()
        self.assertIsNotNone(self.slot.job)  # keeps the result
        self.server.url = URL
        self.slot.tick()
        self.assertEqual(self.status(job)["status"], "done")

    def test_worker_access(self):
        job = self.upload(("a.rpl", rpl())).json["id"]
        for path in ("sync", "claim", f"jobs/{job}/progress", f"jobs/{job}/result", f"jobs/{job}/release"):
            for head in ({}, {"Authorization": "Bearer "}, {"Authorization": "Bearer rttr_wrong"}):
                self.assertEqual(self.c.post("/api/worker/" + path, headers=head, json={}).status_code, 401)
        self.assertEqual(self.c.get(f"/api/worker/jobs/{job}/files/0").status_code, 401)
        with self.assertRaises(worker.Gone):  # valid token, but not the own job
            self.server.call("GET", f"jobs/{job}/files/0", lease="x")
        self.tick()
        self.assertTrue(self.status(job)["online"])
        self.assertEqual(workers.main(["remove", "a"]), 0)
        with self.assertRaisesRegex(worker.Unreachable, "401"):
            self.server.call("POST", "claim")
        self.assertFalse(self.status(job)["online"])
        with store.connect() as db:
            store.expire_leases(db)
        self.assertEqual(self.status(job)["status"], "queued")

    def test_token_only_over_https(self):
        for url in ("http://replays.example.org", "http://1.2.3.4:8455", "ftp://x", ""):
            with self.assertRaises(SystemExit):
                worker.Server(url, "t")
        for url in ("https://replays.example.org", "http://web:8000"):
            worker.Server(url, "t")

    def test_hostile_server(self):
        for files in ([{"name": "../../x.rpl", "size": 1}], [{"name": "a.rpl", "size": 10**12}], "x", [], [{}]):
            self.slot.server = type("S", (), {"held": set(), "call": lambda s, m, p, d=None, **k: {
                "job": {"id": "a" * 22, "lease": "b" * 22, "files": files}} if p == "claim" else {}})()
            self.slot.tick()
            self.assertIsNotNone(self.slot.error)
            self.assertFalse(os.path.exists(os.path.join(SPOOL, "in")))
            self.slot.drop()

    def admin_client(self):
        with store.connect() as db:
            store.set_setting(db, "admin_hash", store.digest("boss"))
        os.environ.update(SERVER_URL=URL, ADMIN_TOKEN="boss")
        admin.write_private(admin.PASSWORD, generate_password_hash("test-password"))
        admin.fails.clear()
        c = admin.app.test_client()
        self.assertEqual(c.post("/login", data={"password": "test-password"}).status_code, 303)
        return c

    def do(self, c, action, target="", **kw):
        return c.post("/api/do", json={"action": action, "target": target, **kw})

    def test_admin_queue(self):
        c = self.admin_client()
        a, b, d = (self.upload((f"{n}.rpl", rpl(tail=n.encode())), ip=f"1.1.1.{i}").json["id"] for i, n in enumerate("abd"))
        self.assertEqual(self.do(c, "front", d).status_code, 200)
        self.assertEqual([j["id"] for j in c.get("/api/state").json["server"]["jobs"]], [d, a, b])
        self.tick()
        self.assertEqual(self.status(d)["status"], "running")
        self.assertEqual(self.do(c, "cancel", d).status_code, 200)
        self.assertEqual(self.status(d)["error"], "Vom Betreiber abgebrochen.")
        self.tick()
        self.assertIsNone(self.slot.job)  # the sandbox is stopped, too
        self.assertEqual(self.do(c, "cancel", d).status_code, 409)
        self.assertTrue(c.get("/api/state").json["server"]["finished"][0]["retry"])
        self.assertEqual(self.do(c, "retry", d).status_code, 200)
        self.tick()
        self.answer([{"file": "0.html"}], _0=b"second try")
        self.tick()
        self.assertEqual((self.status(d)["status"], self.status(d)["error"]), ("done", None))
        self.assertEqual(self.do(c, "retry", d).status_code, 409)
        self.assertEqual(self.do(c, "delete", d).status_code, 200)
        self.assertEqual(self.c.get("/j/" + d).status_code, 404)
        self.assertIn("nicht mehr", self.do(c, "delete", d).json["error"])

    def test_admin_switches(self):
        c = self.admin_client()
        job = self.upload(("a.rpl", rpl())).json["id"]
        self.do(c, "paused", value=True)
        self.tick()
        self.assertEqual((self.status(job)["status"], self.status(job)["online"]), ("queued", False))
        self.do(c, "uploads_closed", value=True)
        self.assertEqual(self.upload(("b.rpl", rpl())).status_code, 503)
        self.assertIn("keine Uploads", self.c.get("/").text)
        self.do(c, "paused", value=False)
        self.do(c, "uploads_closed", value=False)
        self.tick()
        self.assertEqual(self.status(job)["status"], "running")
        self.assertEqual(self.upload(("b.rpl", rpl())).status_code, 201)

    def test_admin_workers_and_builds(self):
        c = self.admin_client()
        token = self.do(c, "add_worker", "neu").json["token"]
        worker.Server(URL, token).call("POST", "sync", {})
        self.assertEqual(self.do(c, "add_worker", "neu").status_code, 409)
        self.assertEqual(self.do(c, "add_worker", "a b").status_code, 409)
        self.assertEqual(self.do(c, "remove_worker", "neu").status_code, 200)
        with self.assertRaises(worker.Unreachable):
            worker.Server(URL, token).call("POST", "sync", {})
        put(os.path.join(ENGINES, "dddddddd.failed"), b"kaputt")
        put(os.path.join(admin.LOGS, "dddddddd-1.log"), b"error: x")
        rows = {b["revision"]: b for b in c.get("/api/state").json["builds"]}
        self.assertEqual((rows["dddddddd"]["state"], rows["aaaaaaaa"]["state"]), ("failed", "ready"))
        self.assertEqual(c.get("/api/log/dddddddd").json["text"], "error: x")
        self.assertEqual(self.do(c, "build", "DDDDDDDD1234").status_code, 200)
        self.assertTrue(os.path.exists(os.path.join(worker.REQUESTS, "dddddddd")))
        self.assertFalse(os.path.exists(os.path.join(ENGINES, "dddddddd.failed")))
        self.assertEqual([self.do(c, "build", r).status_code for r in ("../../etc", "aaaaaaaa", "x")], [400, 409, 400])
        os.remove(os.path.join(worker.REQUESTS, "dddddddd"))

    def test_admin_access(self):
        c = self.admin_client()
        for head in ({}, {"Authorization": "Bearer "}, {"Authorization": "Bearer wrong"},
                     {"Authorization": "Bearer " + self.server.token}):  # a worker is no admin
            self.assertEqual(self.c.get("/api/admin/state", headers=head).status_code, 401)
        new = admin.app.test_client()
        self.assertEqual(new.get("/").status_code, 302)
        self.assertEqual((new.get("/api/state").status_code, self.do(new, "paused", value=True).status_code), (401, 401))
        self.assertEqual(new.get("/login", environ_base={"REMOTE_ADDR": "8.8.8.8"}).status_code, 403)
        for head in ({"Sec-Fetch-Site": "cross-site"}, {"Origin": "http://evil.example"}):
            self.assertEqual(c.post("/api/do", json={"action": "paused", "value": True}, headers=head).status_code, 403)
        self.assertEqual([new.post("/login", data={"password": "x"}).status_code for _ in range(6)], [401] * 5 + [429])
        self.assertEqual(new.post("/login", data={"password": "test-password"}).status_code, 429)
        admin.write_private(admin.PASSWORD, generate_password_hash("another-password"))
        self.assertEqual(c.get("/api/state").status_code, 401)  # old sessions end
        with store.connect() as db:
            db.execute("DELETE FROM settings")  # no token configured: nobody gets in
        self.assertEqual(self.c.get("/api/admin/state", headers={"Authorization": "Bearer "}).status_code, 401)

    def test_failed_replays_are_kept_for_a_while(self):
        ids = [self.upload(("a.rpl", rpl(tail=bytes([i]) * 1000))).json["id"] for i in range(3)]
        with store.connect() as db:
            for i, job in enumerate(ids):
                store.finish(db, job, "failed", "x")
                db.execute("UPDATE jobs SET finished=finished-? WHERE id=?", ((2 - i) * 2 * 86400, job))
            janitor.drop_failed_replays(db)
            self.assertEqual([os.path.isdir(store.upload_dir(j)) for j in ids], [False, True, True])
            limit, store.KEEP_FAILED_MB = store.KEEP_FAILED_MB, 1500 / 1048576
            janitor.drop_failed_replays(db)
            store.KEEP_FAILED_MB = limit
        self.assertEqual([os.path.isdir(store.upload_dir(j)) for j in ids], [False, False, True])

    def test_cleanup(self):
        job = self.upload(("a.rpl", rpl())).json["id"]
        with store.connect() as db:
            db.execute("UPDATE jobs SET created=created-?", (40 * 86400,))
            janitor.cleanup(db)
        self.assertEqual(self.c.get("/j/" + job).status_code, 404)
        self.assertFalse(os.path.exists(store.upload_dir(job)))


if __name__ == "__main__":
    unittest.main()
