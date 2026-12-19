"""Run / load the headless replay simulation (replay-stats.exe) and turn its output into report data.

replay-stats must be built from exactly the RTTR revision that recorded the replay (see README.md).
Its JSON output is cached next to the replay as <replay>.sim.json.
"""
from __future__ import annotations

import base64
import json
import os
import subprocess

GF_PER_MIN = 1200

DEFAULT_EXE = r"C:\RTTR\s25client-replay\build\replay-stats.exe"

MERCH = ["Holz", "Bretter", "Steine", "Nahrung", "Wasser", "Bier", "Kohle", "Eisenerz", "Gold", "Eisen",
         "Muenzen", "Werkzeuge", "Waffen", "Boote"]
MERCH_LABEL = ["Holz", "Bretter", "Steine", "Nahrung", "Wasser", "Bier", "Kohle", "Eisenerz", "Gold", "Eisen",
               "Münzen", "Werkzeuge", "Waffen", "Boote"]
STAT = ["Country", "Buildings", "Inhabitants", "Merchandise", "Military", "Gold", "Productivity", "Vanquished",
        "Tournament"]
GOOD_IDX = {"Boards": 23, "Stones": 24, "Wood": 22, "Fish": 19, "Bread": 20, "Meat": 32, "Coins": 28,
            "Gold": 29, "Iron": 17, "Coal": 31, "IronOre": 30, "Beer": 0, "Sword": 16}
RANKS = [("Private", 21), ("PrivateFirstClass", 22), ("Sergeant", 23), ("Officer", 24), ("General", 25)]

# metric key -> (label, kind, group). flow = produced per minute, state = value at that time
METRICS = [(f"p_{m}", lbl, "flow", "Produktion") for m, lbl in zip(MERCH, MERCH_LABEL)] + [
    ("land", "Land", "state", "Zustand"),
    ("buildings", "Gebäude", "state", "Zustand"),
    ("inhabitants", "Einwohner", "state", "Zustand"),
    ("productivity", "Produktivität %", "state", "Zustand"),
    ("stock", "Waren im Lager", "state", "Zustand"),
    ("military", "Militärstärke", "state", "Militär"),
    ("soldiers", "Soldaten", "state", "Militär"),
    ("generals", "Generäle", "state", "Militär"),
    ("vanquished", "Besiegte Gegner", "state", "Militär"),
]

# Stored goods: key, label, inventory indices (rttr_replay.GOODS)
STOCK = [
    ("Holz", "Holz", [22]), ("Bretter", "Bretter", [23]), ("Steine", "Steine", [24]),
    ("Nahrung", "Nahrung", [19, 20, 32]), ("Getreide", "Getreide", [27]), ("Mehl", "Mehl", [18]),
    ("Wasser", "Wasser", [11]), ("Bier", "Bier", [0]), ("Kohle", "Kohle", [31]),
    ("Eisenerz", "Eisenerz", [30]), ("Gold", "Gold", [29]), ("Eisen", "Eisen", [17]),
    ("Muenzen", "Münzen", [28]), ("Werkzeuge", "Werkzeuge", [1, 2, 3, 4, 5, 6, 7, 8, 9, 12, 13, 14]),
    ("Waffen", "Schwerter + Schilde", [16, 21, 25, 26, 34]), ("Boote", "Boote", [15]),
]
METRICS += [(f"s_{k}", f"{lbl} im Lager", "state", "Lager") for k, lbl, _ in STOCK]
# Logistics (wares on the road network). Distance buckets in fields (air-line distance start -> goal)
DIST_BUCKETS = ["1–5", "6–10", "11–20", "21–35", "über 35"]
GF_PER_SEC = 20
# key, label, kind (state = mean over time, flow = sum, avg = weighted mean), group
LOGI_METRICS = [
    ("trip_s", "Ø Lieferzeit (s)", "avg", "Lieferungen"),
    ("wait_s", "Ø Wartezeit an Flaggen (s)", "avg", "Lieferungen"),
    ("wh_s", "Ø Wartezeit im Lager (s)", "avg", "Lieferungen"),
    ("s_per_field", "Sekunden pro Feld", "avg", "Lieferungen"),
    ("wait_pct", "Warteanteil an Flaggen %", "avg", "Lieferungen"),
    ("trips", "Lieferungen", "flow", "Lieferungen"),
    ("jam_events", "Staus (neu entstanden)", "flow", "Staus"),
    ("jam_min", "Stau-Flaggenminuten", "flow", "Staus"),
    ("jam_now", "Gestaute Flaggen (≥6 Waren)", "state", "Staus"),
    ("full_now", "Volle Flaggen (8 Waren)", "state", "Staus"),
    ("at_flag", "Waren an Flaggen", "state", "Bestand im Netz"),
    ("carried", "Waren getragen", "state", "Bestand im Netz"),
    ("in_wh", "Waren in Auslagerung", "state", "Bestand im Netz"),
]

# Resource potential inside the own territory (index in the tool's "res" array, label, group)
RES_METRICS = [
    ("bq_small", 0, "Bauplätze klein", "Bauplätze"), ("bq_medium", 1, "Bauplätze mittel", "Bauplätze"),
    ("bq_large", 2, "Bauplätze groß", "Bauplätze"), ("bq_harbor", 3, "Hafenplätze", "Bauplätze"),
    ("bq_mine", 4, "Bergwerksplätze", "Bauplätze"),
    ("trees", 6, "Bäume (ausgewachsen)", "Natur"), ("trees_young", 7, "Bäume (wachsend)", "Natur"),
    ("stone_piles", 8, "Steinhaufen", "Natur"), ("stones", 9, "Steine in Haufen", "Natur"),
    ("fish", 10, "Fisch", "Natur"), ("game", 11, "Wild", "Natur"),
    ("coal", 12, "Kohle", "Bodenschätze"), ("iron", 13, "Eisenerz", "Bodenschätze"),
    ("gold", 14, "Gold", "Bodenschätze"), ("granite", 15, "Granit (Berg)", "Bodenschätze"),
    ("water", 16, "Wasser", "Bodenschätze"),
    ("land", 19, "Eigenes Gebiet", "Gebiet"), ("visible", 17, "Sichtbar", "Gebiet"), ("explored", 18, "Erkundet", "Gebiet"),
    ("border", 20, "Grenzlänge (Felder)", "Gebiet"), ("contact", 21, "Grenze zu Gegnern", "Gebiet"),
]

# Why buildings stand still: share of building-polls (every 5 s) per category
IDLE_CATS = [("idle_work", "arbeitet"), ("idle_wares", "wartet auf Waren"), ("idle_stopped", "Produktion gestoppt"),
             ("idle_res", "Rohstoff erschöpft"), ("idle_flag", "Flagge voll"), ("idle_noworker", "kein Arbeiter")]
# Inputs a waiting building needs (for the bottleneck text)
INPUTS = {"Sawmill": "Holz", "Ironsmelter": "Kohle/Eisenerz", "Mint": "Gold/Kohle", "Armory": "Eisen/Kohle",
          "Metalworks": "Eisen/Bretter", "CoalMine": "Nahrung", "IronMine": "Nahrung", "GoldMine": "Nahrung",
          "GraniteMine": "Nahrung", "Mill": "Getreide", "Bakery": "Mehl/Wasser", "Slaughterhouse": "Schweine",
          "PigFarm": "Getreide/Wasser", "Brewery": "Getreide/Wasser", "Charburner": "Holz/Getreide",
          "DonkeyBreeder": "Getreide/Wasser", "Winery": "Trauben", "Temple": "Wein/Nahrung", "Tannery": "Felle",
          "LeatherWorks": "Leder", "Shipyard": "Bretter"}

# Military, construction, road network, warehouses and border (key, label, kind, group)
STRUCT_METRICS = [
    ("mil_bld", "Militärgebäude", "state", "Militär"), ("troops", "Soldaten in Gebäuden", "state", "Militär"),
    ("border_troops", "Anteil Soldaten an der Grenze %", "avg", "Militär"),
    ("avg_rank", "Ø Rang (0–4)", "avg", "Militär"),
    ("gained", "Gebäude erobert", "flow", "Militär"), ("lost_cap", "Gebäude verloren (erobert)", "flow", "Militär"),
    ("lost_other", "Gebäude verloren (zerstört/abgerissen)", "flow", "Militär"),
    ("sites_open", "Offene Baustellen", "state", "Bauen"), ("finished", "Fertiggestellt", "flow", "Bauen"),
    ("build_min", "Ø Bauzeit (min)", "avg", "Bauen"), ("cancelled", "Baustellen abgebrochen", "flow", "Bauen"),
    ("usual_lost", "Betriebe verloren/abgerissen", "flow", "Bauen"),
    ("road_len", "Straßenlänge", "state", "Wegenetz"), ("roads", "Straßenstücke", "state", "Wegenetz"),
    ("flag_density", "Flaggen je 10 Straßenfelder", "avg", "Wegenetz"), ("donkey_pct", "Eselstraßen %", "avg", "Wegenetz"),
    ("road_per_bld", "Straße je Betrieb", "avg", "Wegenetz"),
    ("warehouses", "Lagerhäuser", "state", "Lager"), ("wh_dist", "Ø Weg Betrieb → Lager", "avg", "Lager"),
    ("wh_maxdist", "Weitester Betrieb → Lager", "state", "Lager"),
    ("land_per_mil", "Land je Militärgebäude", "avg", "Grenze"),
    ("compact", "Kompaktheit % (100 = rund)", "avg", "Grenze"), ("contact_pct", "Anteil Grenze zu Gegnern %", "avg", "Grenze"),
]

# Building types whose productivity is not meaningful for the efficiency view
EFF_SKIP = {"Catapult", "LookoutTower", "Temple"}


def sim_path(replay_path):
    return os.path.splitext(replay_path)[0] + ".sim.json"


def find_exe(explicit=None):
    for c in (explicit, os.environ.get("RTTR_REPLAY_STATS"), DEFAULT_EXE):
        if c and os.path.isfile(c):
            return c
    return None


def run_or_load(replay_path, exe=None, force=False, log=print):
    """Return the parsed simulation output for one replay (cached), or None if not possible."""
    out = sim_path(replay_path)
    if not force and os.path.isfile(out) and os.path.getmtime(out) >= os.path.getmtime(replay_path):
        with open(out, encoding="utf-8") as f:
            return json.load(f)
    exe = find_exe(exe)
    if not exe:
        log("  replay-stats.exe nicht gefunden - ohne Simulation (Produktion/Geografie fehlen)")
        return None
    log(f"  Simuliere {os.path.basename(replay_path)} ...")
    env = dict(os.environ)
    if os.name == "nt":
        env["PATH"] = r"C:\msys64\ucrt64\bin;" + env.get("PATH", "")
    tmp = out + ".tmp"
    res = subprocess.run([exe, os.path.abspath(replay_path), os.path.abspath(tmp)], cwd=os.path.dirname(exe),
                         env=env, capture_output=True, text=True, errors="replace")
    if res.returncode not in (0, 2) or not os.path.isfile(tmp):
        log(f"  Simulation fehlgeschlagen ({res.returncode}): {(res.stderr or res.stdout).strip()[-400:]}")
        return None
    os.replace(tmp, out)
    with open(out, encoding="utf-8") as f:
        data = json.load(f)
    if data.get("async_count"):
        log(f"  WARNUNG: Simulation asynchron ab GF {data['first_async_gf']} - Werte danach unzuverlaessig")
    return data


def _rle(raw: bytes):
    out, prev, n = [], None, 0
    for b in raw:
        if b == prev:
            n += 1
        else:
            if prev is not None:
                out += [prev, n]
            prev, n = b, 1
    if prev is not None:
        out += [prev, n]
    return out


def _sample_values(ps):
    st, merch, goods, people = ps["stat"], ps["merch"], ps["goods"], ps["people"]
    v = {f"p_{m}": merch[i] for i, m in enumerate(MERCH)}
    v.update({
        "land": st[0], "buildings": st[1], "inhabitants": st[2], "stock": st[3], "military": st[4],
        "productivity": st[6], "vanquished": st[7],
        "soldiers": sum(people[i] for _, i in RANKS), "generals": people[25],
    })
    # Versions without the wine or leather addon have fewer goods
    v.update({f"s_{k}": sum(goods[i] for i in idx if i < len(goods)) for k, _, idx in STOCK})
    v["ranks"] = [people[i] for _, i in RANKS]
    return v


def build(game, sims, ident_at):
    """game: merge_replays() result, sims: list aligned with game['replays'] (entries may be None).
    ident_at(slot, gf) -> identity id. Returns the 'sim' block for the report (or None)."""
    if not any(sims):
        return None
    start, end = game["start"], game["end"]
    n_min = (end - start + GF_PER_MIN - 1) // GF_PER_MIN
    ids = [p.id for p in game["idents"]]
    keys = [m[0] for m in METRICS]
    series = {i: {k: [None] * n_min for k in keys} for i in ids}
    ranks = {i: [None] * n_min for i in ids}
    from rttr_replay import BUILDING_TYPES, GOODS, JOBS
    eff = {i: {} for i in ids}      # iid -> type -> [pct per minute]
    effn = {i: {} for i in ids}     # iid -> type -> [number of manned buildings per minute]
    lkeys = [k for k, *_ in LOGI_METRICS]
    logi = {i: {k: [None] * n_min for k in lkeys} for i in ids}
    logw = {i: {k: [None] * n_min for k in lkeys} for i in ids}   # weights for 'avg' metrics
    ltrips = {i: [None] * n_min for i in ids}                     # per minute: per bucket [n, total, flag, wh, dist]
    rser = {i: {k: [None] * n_min for k, *_ in RES_METRICS} for i in ids}
    skeys = [k for k, *_ in STRUCT_METRICS]
    sser = {i: {k: [None] * n_min for k in skeys} for i in ids}
    swt = {i: {k: [None] * n_min for k in skeys} for i in ids}
    idle = {i: [[None] * n_min for _ in IDLE_CATS] for i in ids}      # building-polls per category and minute
    idle_type = {i: {} for i in ids}                                  # type -> [polls per category], whole game
    bld_first = {i: {} for i in ids}                                  # type -> first minute with a finished building
    bld_cnt = {i: [None] * n_min for i in ids}                        # finished non-military buildings
    territory, attacks, info, geo, trades = [], [], [], None, []
    for seg, sim in zip(game["segments"], sims):
        if sim is None:
            info.append({"file": seg["file"], "simulated": False})
            continue
        info.append({"file": seg["file"], "simulated": True, "async_count": sim["async_count"],
                     "first_async_gf": sim["first_async_gf"]})
        if geo is None:
            geo = {"w": sim["width"], "h": sim["height"], **sim["geography"]}
        for s in sim["samples"]:
            gf = s["gf"]
            if not (seg["start_gf"] < gf <= seg["end_gf"]):
                continue
            m = min(n_min - 1, (gf - start - 1) // GF_PER_MIN)
            for slot, ps in enumerate(s["p"]):
                if ps is None:
                    continue
                iid = ident_at(slot, gf)
                if iid is None:
                    continue
                vals = _sample_values(ps)
                for k in keys:
                    if k.startswith("p_"):
                        series[iid][k][m] = (series[iid][k][m] or 0) + vals[k]
                    else:
                        series[iid][k][m] = vals[k]
                ranks[iid][m] = vals["ranks"]
                if "res" in ps:
                    for k, idx, *_ in RES_METRICS:
                        rser[iid][k][m] = ps["res"][idx] if idx < len(ps["res"]) else None
                for t, n in enumerate(ps["bld"]):
                    if n and BUILDING_TYPES[t] not in bld_first[iid]:
                        bld_first[iid][BUILDING_TYPES[t]] = m
                if "mil" in ps:
                    _struct_sample(sser[iid], swt[iid], m, ps, vals)
                    bld_cnt[iid][m] = sum(ps.get("pnum", []))
                    for row in ps["idle"]:
                        name = BUILDING_TYPES[row[0]]
                        acc = idle_type[iid].setdefault(name, [0] * len(IDLE_CATS))
                        for c, v in enumerate(row[1:]):
                            acc[c] += v
                            idle[iid][c][m] = (idle[iid][c][m] or 0) + v
                if "cov" in ps and "res" in ps:
                    wh, dist10, maxd, _nb = ps["cov"]
                    S, Wt = sser[iid], swt[iid]
                    S["warehouses"][m], S["wh_maxdist"][m] = wh, maxd
                    S["wh_dist"][m], Wt["wh_dist"][m] = dist10 / 10, 1
                    land, border, contact = ps["res"][19], ps["res"][20], ps["res"][21]
                    if border:
                        S["compact"][m], Wt["compact"][m] = round(100 * 3.5 * land ** 0.5 / border), 1
                        S["contact_pct"][m], Wt["contact_pct"][m] = round(100 * contact / border), 1
                if "lg" in ps:
                    at_flag, carried, in_wh, _other, jam_now, full_now, jam_ev, jam_gf = ps["lg"]
                    L = logi[iid]
                    for k, v in (("at_flag", at_flag), ("carried", carried), ("in_wh", in_wh), ("jam_now", jam_now),
                                 ("full_now", full_now)):
                        L[k][m] = v
                    L["jam_events"][m] = (L["jam_events"][m] or 0) + jam_ev
                    L["jam_min"][m] = (L["jam_min"][m] or 0) + jam_gf / GF_PER_MIN
                    tb = ltrips[iid][m] or [[0] * 5 for _ in DIST_BUCKETS]
                    for b, row in enumerate(ps["trips"]):
                        tb[b] = [a + c for a, c in zip(tb[b], row)]
                    ltrips[iid][m] = tb
                for t, (ps_sum, ps_num) in enumerate(zip(ps.get("psum", []), ps.get("pnum", []))):
                    name = BUILDING_TYPES[t]
                    if name in EFF_SKIP or (not ps_num and name not in eff[iid]):
                        continue
                    eff[iid].setdefault(name, [None] * n_min)
                    effn[iid].setdefault(name, [None] * n_min)
                    eff[iid][name][m] = round(ps_sum / ps_num) if ps_num else None
                    effn[iid][name][m] = ps_num
        for t in sim["territory"]:
            if seg["start_gf"] <= t["gf"] <= seg["end_gf"] and not any(x["gf"] == t["gf"] for x in territory):
                jams = []
                for x, y, slot, gfs, mx in t.get("jams", []):
                    iid = ident_at(slot, t["gf"])
                    if iid is not None:
                        jams.append([x, y, iid, round(gfs / GF_PER_SEC), mx])
                territory.append({"gf": t["gf"], "rle": _rle(base64.b64decode(t["owner"])), "jams": jams})
        for gf, slot, owner, is_job, idx, count in sim.get("trades", []):
            if seg["start_gf"] <= gf <= seg["end_gf"]:
                frm = ident_at(slot, gf)
                to = ident_at(owner - 1, gf) if owner else None
                name = (JOBS[idx] if is_job else GOODS[idx]) if idx < (len(JOBS) if is_job else len(GOODS)) else str(idx)
                rank = next((r for r, (n, _) in enumerate(RANKS) if n == name), None) if is_job else None
                trades.append({"gf": gf, "from": frm, "to": to, "job": bool(is_job), "what": name, "count": count,
                               "mil": count * (rank + 1) if rank is not None else 0,
                               "soldiers": count if rank is not None else 0})
        for gf, slot, x, y, owner, got in sim.get("attacks", []):
            if seg["start_gf"] <= gf <= seg["end_gf"]:
                attacks.append({"gf": gf, "slot": slot, "pt": (x, y), "owner_slot": owner - 1 if owner else None,
                                "got": got})
    # Per-minute averages from the trip sums
    for i in ids:
        L, Wt = logi[i], logw[i]
        for m, tb in enumerate(ltrips[i]):
            if tb is None:
                continue
            n = sum(r[0] for r in tb)
            tot, fl, wh, dist = (sum(r[k] for r in tb) for k in (1, 2, 3, 4))
            L["trips"][m] = n
            if n:
                L["trip_s"][m] = round(tot / n / GF_PER_SEC, 1)
                L["wait_s"][m] = round(fl / n / GF_PER_SEC, 1)
                L["wh_s"][m] = round(wh / n / GF_PER_SEC, 1)
                L["wait_pct"][m] = round(100 * fl / tot, 1) if tot else None
                L["s_per_field"][m] = round(tot / max(1, dist) / GF_PER_SEC, 2)
                for k in ("trip_s", "wait_s", "wh_s", "wait_pct", "s_per_field"):
                    Wt[k][m] = n
    # idle categories -> % of building-polls per minute (weight = polls)
    idle_pct = {i: {} for i in ids}
    idle_w = {i: {} for i in ids}
    for i in ids:
        tot = [sum(idle[i][c][m] or 0 for c in range(len(IDLE_CATS))) for m in range(n_min)]
        for c, (k, _) in enumerate(IDLE_CATS):
            idle_pct[i][k] = [round(100 * idle[i][c][m] / tot[m], 1) if tot[m] else None for m in range(n_min)]
            idle_w[i][k] = [tot[m] or None for m in range(n_min)]
    has_struct = any(v is not None for i in ids for v in sser[i]["mil_bld"])
    territory.sort(key=lambda t: t["gf"])
    types = [t for t in BUILDING_TYPES if any(t in eff[i] for i in ids)]
    has_logi = any(v is not None for i in ids for v in ltrips[i])
    # drop resource metrics that are zero everywhere (e.g. no granite in the mountains of this map)
    res_metrics = [(k, l, g) for k, _, l, g in RES_METRICS if any(v for i in ids for v in rser[i][k] if v)]
    return {"struct": {"metrics": [{"key": k, "label": l, "kind": kd, "group": g} for k, l, kd, g in STRUCT_METRICS],
                       "series": {str(i): sser[i] for i in ids}, "weights": {str(i): swt[i] for i in ids}} if has_struct else None,
            "idle": {"metrics": [{"key": k, "label": l, "kind": "pct", "group": "Zustand der Betriebe"} for k, l in IDLE_CATS],
                     "series": {str(i): idle_pct[i] for i in ids}, "weights": {str(i): idle_w[i] for i in ids},
                     "types": {str(i): idle_type[i] for i in ids}} if has_struct else None,
            "bld_first": {str(i): bld_first[i] for i in ids}, "bld_cnt": {str(i): bld_cnt[i] for i in ids},
            "res": {"metrics": [{"key": k, "label": l, "kind": "state", "group": g} for k, l, g in res_metrics],
                    "series": {str(i): {k: rser[i][k] for k, *_ in res_metrics} for i in ids}} if res_metrics else None,
            "logi": {"metrics": [{"key": k, "label": l, "kind": kd, "group": g} for k, l, kd, g in LOGI_METRICS],
                     "series": {str(i): logi[i] for i in ids}, "weights": {str(i): logw[i] for i in ids},
                     "buckets": DIST_BUCKETS, "trips": {str(i): ltrips[i] for i in ids}} if has_logi else None,
            "eff": {"types": types, "series": {str(i): eff[i] for i in ids}, "count": {str(i): effn[i] for i in ids}},
            "n_min": n_min, "metrics": [{"key": k, "label": l, "kind": kd, "group": g} for k, l, kd, g in METRICS],
            "series": {str(i): v for i, v in series.items()}, "ranks": {str(i): v for i, v in ranks.items()},
            "territory": territory, "geo": geo, "segments": info, "attacks": attacks, "trades": trades}


def _struct_sample(S, Wt, m, ps, vals):
    nB, troops, nearB, nearT, midT, farT, gained, lost_cap, lost_gone = ps["mil"]
    open_, finished, build_gf, cancelled, usual_lost = ps["con"]
    nseg, rlen, air, donkey, boat, flags = ps["net"]
    S["mil_bld"][m], S["troops"][m] = nB, troops
    if troops:
        S["border_troops"][m], Wt["border_troops"][m] = round(100 * nearT / troops, 1), troops
    ranks = vals["ranks"]
    if sum(ranks):
        S["avg_rank"][m], Wt["avg_rank"][m] = round(sum(r * n for r, n in enumerate(ranks)) / sum(ranks), 2), sum(ranks)
    for k, v in (("gained", gained), ("lost_cap", lost_cap), ("lost_other", lost_gone), ("finished", finished),
                 ("cancelled", cancelled), ("usual_lost", usual_lost)):
        S[k][m] = (S[k][m] or 0) + v
    if finished:
        # two samples per minute: merge into a weighted mean
        prev_n = Wt["build_min"][m] or 0
        prev = (S["build_min"][m] or 0) * prev_n
        S["build_min"][m] = round((prev + build_gf / GF_PER_MIN) / (prev_n + finished), 1)
        Wt["build_min"][m] = prev_n + finished
    S["sites_open"][m] = open_
    S["road_len"][m], S["roads"][m] = rlen, nseg
    if rlen:
        S["flag_density"][m], Wt["flag_density"][m] = round(10 * flags / rlen, 2), nseg
    if nseg:
        S["donkey_pct"][m], Wt["donkey_pct"][m] = round(100 * donkey / nseg, 1), nseg
    nbld = sum(ps.get("pnum", []))
    if nbld:
        S["road_per_bld"][m], Wt["road_per_bld"][m] = round(rlen / nbld, 1), 1
    if nB:
        S["land_per_mil"][m], Wt["land_per_mil"][m] = round(vals["land"] / nB), 1


def series_totals(block, iid, window=None):
    """Summary per metric: flow = sum, state = mean over time, avg = weighted mean."""
    if not block:
        return {}
    ser, wts = block["series"][str(iid)], block.get("weights", {}).get(str(iid), {})
    out = {}
    for mt in block["metrics"]:
        k = mt["key"]
        col = ser.get(k) or []
        idx = [i for i, v in enumerate(col) if v is not None and (window is None or i in window)]
        if not idx:
            out[k] = None
            continue
        if mt["kind"] == "flow":
            out[k] = round(sum(col[i] for i in idx), 1)
        elif mt["kind"] == "state":
            out[k] = round(sum(col[i] for i in idx) / len(idx), 1)
        else:
            w = wts.get(k) or [1] * len(col)
            ws = sum(w[i] or 0 for i in idx)
            out[k] = round(sum(col[i] * (w[i] or 0) for i in idx) / ws, 2) if ws else None
    return out


def totals(sim, iid):
    """Per-metric summary for one identity: production = sum, productivity = mean, other states = maximum."""
    out = {}
    s = sim["series"][str(iid)]
    for m in sim["metrics"]:
        vals = [v for v in s[m["key"]] if v is not None]
        if not vals:
            out[m["key"]] = None
        else:
            if m["kind"] == "flow":
                out[m["key"]] = sum(vals)
            elif m["key"] == "productivity":
                out[m["key"]] = round(sum(vals) / len(vals))
            else:
                out[m["key"]] = max(vals)
    return out


def logi_totals(sim, iid, window=None):
    """Logistics summary for one identity: flows summed, states averaged, 'avg' metrics from the trip sums.
    Also per distance bucket: [trips, Ø delivery s, Ø flag wait s, Ø warehouse wait s, s per field]."""
    lg = sim.get("logi")
    if not lg:
        return None
    L, T = lg["series"][str(iid)], lg["trips"][str(iid)]
    mins = [m for m, tb in enumerate(T) if tb is not None and (window is None or m in window)]
    if not mins:
        return None
    out = {}
    for mt in lg["metrics"]:
        k = mt["key"]
        vals = [L[k][m] for m in mins if L[k][m] is not None]
        if mt["kind"] == "flow":
            out[k] = round(sum(vals), 1)
        elif mt["kind"] == "state":
            out[k] = round(sum(vals) / len(vals), 1) if vals else None
    nb = len(lg["buckets"])
    sums = [[sum(T[m][b][k] for m in mins) for k in range(5)] for b in range(nb)]
    n = sum(r[0] for r in sums)
    tot, fl, wh, dist = (sum(r[k] for r in sums) for k in (1, 2, 3, 4))
    out.update({"trip_s": round(tot / n / GF_PER_SEC, 1) if n else None,
                "wait_s": round(fl / n / GF_PER_SEC, 1) if n else None,
                "wh_s": round(wh / n / GF_PER_SEC, 1) if n else None,
                "wait_pct": round(100 * fl / tot, 1) if tot else None,
                "s_per_field": round(tot / max(1, dist) / GF_PER_SEC, 2) if n else None})
    out["buckets"] = [[r[0], round(r[1] / r[0] / GF_PER_SEC, 1), round(r[2] / r[0] / GF_PER_SEC, 1),
                       round(r[3] / r[0] / GF_PER_SEC, 1), round(r[1] / max(1, r[4]) / GF_PER_SEC, 2)]
                      if r[0] else [0, None, None, None, None] for r in sums]
    out["minutes"] = len(mins)
    return out


def res_totals(sim, iid):
    """Resource potential per metric: [value at the end of own control, peak, minute of peak]."""
    rs = sim.get("res")
    if not rs:
        return None
    out = {}
    for m in rs["metrics"]:
        col = [(i, v) for i, v in enumerate(rs["series"][str(iid)][m["key"]]) if v is not None]
        if col:
            pi, pv = max(col, key=lambda x: x[1])
            out[m["key"]] = [col[-1][1], pv, pi]
    return out


def jam_hotspots(sim, iid, top=3):
    """Flags of this identity with the longest jam time over the whole game: [(x, y, seconds, max wares)]."""
    acc = {}
    for t in sim["territory"]:
        for x, y, i, secs, mx in t.get("jams", []):
            if i == iid:
                a = acc.setdefault((x, y), [0, 0])
                a[0] += secs
                a[1] = max(a[1], mx)
    return sorted(((x, y, s, mx) for (x, y), (s, mx) in acc.items()), key=lambda r: -r[2])[:top]


def eff_totals(sim, iid, window=None):
    """Building type -> (count-weighted mean productivity %, mean number of manned buildings).
    window: optional set of minute indices to restrict the average to."""
    out = {}
    ser, cnt = sim["eff"]["series"][str(iid)], sim["eff"]["count"][str(iid)]
    for t, vals in ser.items():
        pairs = [(v, n) for i, (v, n) in enumerate(zip(vals, cnt[t]))
                 if v is not None and n and (window is None or i in window)]
        if pairs:
            w = sum(n for _, n in pairs)
            out[t] = (round(sum(v * n for v, n in pairs) / w), w / len(pairs))
    return out


def sim_hints(pr, sim, prs, fmt_min, start, ger_bld=None):
    """Hints derived from the simulated state."""
    h = []
    s = sim["series"][str(pr["slot"])]

    def add(level, text):
        h.append({"level": level, "text": text})

    def active(key):
        return [(i, v) for i, v in enumerate(s[key]) if v is not None]

    land = active("land")
    if land:
        peak_i, peak = max(land, key=lambda x: x[1])
        last_i, last = land[-1]
        if peak > 0 and last < peak * 0.7 and last_i - peak_i >= 10:
            add("warn", f"Land: Höchststand {peak} bei {fmt_min(start + (peak_i + 1) * GF_PER_MIN)}, "
                        f"am Ende nur noch {last} ({100 - round(100 * last / peak)} % verloren).")
    prod = [v for _, v in active("productivity")]
    if len(prod) >= 10:
        avg = sum(prod) / len(prod)
        others = [sum(x for x in sim["series"][str(o["slot"])]["productivity"] if x is not None) /
                  max(1, len([x for x in sim["series"][str(o["slot"])]["productivity"] if x is not None]))
                  for o in prs if o["slot"] != pr["slot"]]
        med = sorted(others)[len(others) // 2] if others else avg
        if avg < med - 10:
            add("warn", f"Ø Produktivität {avg:.0f} % (Median der anderen {med:.0f} %) - Betriebe warten oft auf "
                        f"Rohstoffe oder Träger.")
        elif avg > med + 10:
            add("good", f"Ø Produktivität {avg:.0f} % - deutlich über dem Median der anderen ({med:.0f} %).")
    tot = totals(sim, pr["slot"])
    # Building types clearly less efficient than the same type at the other players
    mine = eff_totals(sim, pr["slot"])
    own_window = {i for i, v in enumerate(s["land"]) if v is not None}
    others = [eff_totals(sim, o["slot"], own_window) for o in prs if o["slot"] != pr["slot"]]
    weak, strong = [], []
    for t, (pct, n) in mine.items():
        ref = sorted(o[t][0] for o in others if t in o and o[t][1] >= 1)
        if n < 1.5 or len(ref) < 2:
            continue
        med = ref[len(ref) // 2]
        name = (ger_bld or {}).get(t, t)
        if pct <= med - 20:
            weak.append((med - pct, f"{name} {pct} % (andere im selben Zeitraum {med} %, Ø {n:.0f} Gebäude)"))
        elif pct >= med + 15 and pct >= 70:
            strong.append((pct - med, f"{name} {pct} % (andere {med} %)"))
    # Resource potential: depletion inside the own territory
    rt = res_totals(sim, pr["slot"])
    if rt and rt.get("land", [1])[0] == 0:
        rt = None  # eliminated: the land-loss hint says it all, depletion would be meaningless
    if rt:
        land_ser = sim["res"]["series"][str(pr["slot"])].get("land") or []

        def drop(key, min_peak, frac):
            """(peak, end, land loss in % since the peak) if the resource fell below frac * peak."""
            if key not in rt:
                return None
            end_v, peak, pmin = rt[key]
            if peak < min_peak or end_v > frac * peak:
                return None
            land_peak = land_ser[pmin] if pmin < len(land_ser) and land_ser[pmin] else None
            loss = round(100 * (1 - rt["land"][0] / land_peak)) if land_peak and "land" in rt else 0
            return peak, end_v, pmin, loss

        def cause(loss):
            return f" (teils durch Gebietsverlust, Land −{loss} %)" if loss >= 15 else ""
        d = drop("trees", 60, 0.4)
        if d:
            add("warn", f"Ausgewachsene Bäume im Gebiet: {d[0]} → {d[1]}{cause(d[3])} - mehr Förster einplanen.")
        d = drop("stones", 60, 0.3)
        if d:
            add("warn", f"Steine in Haufen im Gebiet: {d[0]} → {d[1]}{cause(d[3])} - Granitmine oder neue Vorkommen.")
        mins = [(label, drop(key, 60, 0.5)) for key, label in (("coal", "Kohle"), ("iron", "Eisenerz"), ("gold", "Gold"))]
        mins = [(label, d) for label, d in mins if d]
        if mins:
            loss = max(d[3] for _, d in mins)
            add("warn", "Bodenschätze im Gebiet gehen zur Neige: "
                + ", ".join(f"{label} {d[0]} → {d[1]}" for label, d in mins) + cause(loss)
                + (" - neue Berge erobern." if loss < 15 else " - verlorene Berge zurückerobern oder neue erschließen."))
        others = [res_totals(sim, o["slot"]) for o in prs if o["slot"] != pr["slot"]]
        def big(t):
            return (t.get("bq_large", [0])[0] or 0) + (t.get("bq_medium", [0])[0] or 0)
        oth = sorted(big(t) for t in others if t)
        if oth and big(rt) < 0.35 * oth[len(oth) // 2] and rt.get("land", [0])[0]:
            add("info", f"Am Ende nur {big(rt)} freie mittlere/große Bauplätze im Gebiet (andere {oth[len(oth) // 2]}) "
                        f"- für neue Betriebe fehlt Platz, Gelände ebnen oder Gebiet erweitern.")

    # Logistics, compared with the others in the same time window
    me = logi_totals(sim, pr["slot"])
    if me and me["minutes"] >= 10:
        oth = [x for x in (logi_totals(sim, o["slot"], own_window) for o in prs if o["slot"] != pr["slot"])
               if x and x["minutes"] >= 10]

        def med(key, per_hour=False):
            v = sorted((x[key] / (x["minutes"] / 60) if per_hour else x[key]) for x in oth if x.get(key) is not None)
            return v[len(v) // 2] if v else None
        hours = me["minutes"] / 60
        jam_h, jam_med = me["jam_min"] / hours, med("jam_min", True)
        if jam_med is not None and jam_h >= max(20, 1.6 * jam_med):
            hot = jam_hotspots(sim, pr["slot"], 2)
            where = "; ".join(f"Flagge ({x}, {y}) {s // 60} min" for x, y, s, _ in hot)
            add("warn", f"Viel Stau: {jam_h:.0f} Stau-Flaggenminuten pro Stunde (andere {jam_med:.0f}), "
                        f"{me['jam_events'] / hours:.0f} neue Staus pro Stunde."
                        + (f" Brennpunkte: {where}." if where else "")
                        + " Abhilfe: Esel, parallele Wege, zusätzliche Flaggen auf langen Wegen.")
        wp, wp_med = me.get("wait_pct"), med("wait_pct")
        if wp is not None and wp_med is not None:
            if wp >= wp_med + 8:
                add("warn", f"Waren verbringen {wp:.0f} % ihrer Lieferzeit wartend an Flaggen (andere {wp_med:.0f} %) - "
                            f"das Wegenetz ist der Engpass, nicht die Produktion.")
            elif wp <= wp_med - 8:
                add("good", f"Flüssige Logistik: nur {wp:.0f} % der Lieferzeit warten Waren an Flaggen "
                            f"(andere {wp_med:.0f} %).")
        b = me["buckets"]
        n_all = sum(r[0] for r in b)
        if n_all:
            far = sum(r[0] for r in b[3:]) / n_all
            far_o = sorted(sum(r[0] for r in x["buckets"][3:]) / max(1, sum(r[0] for r in x["buckets"])) for x in oth)
            far_med = far_o[len(far_o) // 2] if far_o else None
            if far_med is not None and far >= max(0.15, 1.5 * far_med):
                add("info", f"{100 * far:.0f} % der Lieferungen gehen über mehr als 20 Felder (andere "
                            f"{100 * far_med:.0f} %) - Lagerhäuser näher an Produktion und Verbrauch würden Wege sparen.")
        wh, wh_med = me.get("wh_s"), med("wh_s")
        if wh is not None and wh_med is not None and wh >= max(10, 2 * wh_med):
            add("warn", f"Waren warten im Schnitt {wh:.0f} s im Lager auf die Auslagerung (andere {wh_med:.0f} s) - "
                        f"die Lagerflagge ist überlastet, mehrere Wege oder ein zweites Lager helfen.")
    if weak:
        add("warn", "Schwache Betriebe: " + "; ".join(x for _, x in sorted(weak, reverse=True)[:3])
            + " - Rohstoffe, Wege oder Verteilung prüfen.")
    if strong:
        add("good", "Effiziente Betriebe: " + "; ".join(x for _, x in sorted(strong, reverse=True)[:3]) + ".")
    # Boards: few boards compared with the others in the same time window
    win = [i for i, v in enumerate(s["land"]) if v is not None]
    rate = {}
    for o in prs:
        col = sim["series"][str(o["slot"])]["p_Bretter"]
        mins = [i for i in win if col[i] is not None]
        if len(mins) >= 10:
            rate[o["slot"]] = sum(col[i] for i in mins) / len(mins)
    if pr["slot"] in rate and len(rate) > 2:
        med_rate = sorted(rate.values())[len(rate) // 2]
        if med_rate and rate[pr["slot"]] < 0.6 * med_rate:
            add("warn", f"Bretter-Produktion {rate[pr['slot']]:.1f}/min, Median im selben Zeitraum "
                        f"{med_rate:.1f}/min - Baumaterial dürfte der Engpass gewesen sein.")
    # Compare within the time window this player was in control (early game rates differ from late game)
    window = [i for i, v in enumerate(s["land"]) if v is not None]

    def per_hour(o, key):
        col = sim["series"][str(o["slot"])][key]
        mins = [i for i in window if col[i] is not None]
        return sum(col[i] for i in mins) / (len(mins) / 60) if len(mins) >= 10 else None

    for key, label in (("p_Waffen", "Waffen"), ("p_Muenzen", "Münzen")):
        mine = per_hour(pr, key)
        others = sorted(x for x in (per_hour(o, key) for o in prs) if x is not None)
        if mine is None or not others:
            continue
        med = others[len(others) // 2]
        if med and mine >= 1.4 * med:
            add("good", f"{label}: {mine:.0f}/h, deutlich über dem Median im selben Zeitraum ({med:.0f}/h).")
        elif med and mine <= 0.5 * med:
            add("warn", f"{label}: nur {mine:.0f}/h (Median im selben Zeitraum {med:.0f}/h) - "
                        + ("wenig Nachschub für neue Soldaten." if label == "Waffen" else "Ausbildung der Soldaten bleibt zurück."))
    if (tot.get("p_Gold") or 0) >= 20 and (tot.get("p_Muenzen") or 0) < 0.3 * (tot.get("p_Gold") or 0):
        add("warn", f"{tot['p_Gold']} Gold gefördert, aber nur {tot.get('p_Muenzen') or 0} Münzen geprägt.")
    stock = [v for _, v in active("stock")]
    if stock and prod and max(stock) > 1.5 * sorted(
            [totals(sim, o["slot"])["stock"] or 0 for o in prs])[len(prs) // 2] and sum(prod) / len(prod) < 50:
        add("info", "Sehr viele Waren im Lager bei niedriger Produktivität - Waren kommen nicht dort an, "
                    "wo sie gebraucht werden (Verteilung/Transport prüfen).")
    return h
