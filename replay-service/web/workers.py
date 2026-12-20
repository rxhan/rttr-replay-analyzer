"""Manages the workers that may fetch jobs.

    docker compose exec web python workers.py add <name>      new token, shown only once
    docker compose exec web python workers.py list
    docker compose exec web python workers.py remove <name>   token is invalid at once, its jobs go back to the queue
"""
import json
import re
import sqlite3
import sys
import time

import store


def main(args):
    store.init()
    with store.connect() as db:
        if len(args) == 2 and args[0] == "add" and re.fullmatch(r"[\w.-]{1,40}", args[1]):
            try:
                print("WORKER_TOKEN=" + store.add_worker(db, args[1]))
            except sqlite3.IntegrityError:
                return f"{args[1]} gibt es schon."
        elif len(args) == 2 and args[0] == "remove":
            row = db.execute("SELECT id FROM workers WHERE name=?", (args[1],)).fetchone()
            if row is None:
                return f"{args[1]} gibt es nicht."
            db.execute("DELETE FROM workers WHERE id=?", (row["id"],))
            db.execute("UPDATE jobs SET lease=NULL, lease_until=0 WHERE status='running' AND worker=?", (row["id"],))
        elif args == ["list"]:
            for w in db.execute("SELECT * FROM workers ORDER BY name"):
                seen = time.strftime("%d.%m.%Y %H:%M:%S UTC", time.gmtime(w["last_seen"])) if w["last_seen"] else "nie"
                print(f"{w['name']:20} zuletzt gesehen: {seen:24} RTTR-Versionen: {len(json.loads(w['engines']))}")
        else:
            return __doc__
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
