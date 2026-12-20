"""Manages who may use the APIs.

    docker compose exec web python workers.py add <name>      new token, shown only once
    docker compose exec web python workers.py list
    docker compose exec web python workers.py remove <name>   token is invalid at once, its jobs go back to the queue
    docker compose exec web python workers.py admin           new token for the admin pages, replaces the old one
"""
import json
import re
import secrets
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
            if not store.remove_worker(db, args[1]):
                return f"{args[1]} gibt es nicht."
        elif args == ["admin"]:
            token = "rttr_admin_" + secrets.token_urlsafe(32)
            store.set_setting(db, "admin_hash", store.digest(token))
            print("ADMIN_TOKEN=" + token)
        elif args == ["list"]:
            for w in db.execute("SELECT * FROM workers ORDER BY name"):
                seen = time.strftime("%d.%m.%Y %H:%M:%S UTC", time.gmtime(w["last_seen"])) if w["last_seen"] else "nie"
                print(f"{w['name']:20} zuletzt gesehen: {seen:24} RTTR-Versionen: {len(json.loads(w['engines']))}")
        else:
            return __doc__
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
