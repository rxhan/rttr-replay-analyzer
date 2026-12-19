"""Explanations on top of the raw metrics: why is a player stronger (strength index, turning points, early
indicators, conversion funnel, chain balance, idle reasons) and how does he play (opening, settings, attention,
reaction to attacks). Works on the analyse() result and the simulation block built by sim.build().
"""
from __future__ import annotations

import math
import re
from collections import Counter

import sim as simmod

GF_PER_MIN = 1200

# ---------------------------------------------------------------------------------------------------------------
# Opening / milestones
MILESTONES = [
    ("Woodcutter", "Holzfäller"), ("Forester", "Förster"), ("Quarry", "Steinbruch"), ("Sawmill", "Sägewerk"),
    ("Fishery|Hunter", "Fischer/Jäger"), ("Farm", "Bauernhof"), ("Well", "Brunnen"), ("Mill", "Mühle"),
    ("Bakery", "Bäckerei"), ("CoalMine|IronMine|GoldMine|GraniteMine", "Bergwerk"), ("Ironsmelter", "Eisenschmelze"),
    ("Metalworks", "Schlosserei"), ("Armory", "Waffenschmiede"), ("Mint", "Münzprägerei"), ("Storehouse", "Lagerhaus"),
]

# Settings commands worth knowing about (command type(s), label)
SETTINGS = [
    (("ChangeDistribution",), "Warenverteilung"), (("ChangeTransport",), "Transport-Reihenfolge"),
    (("ChangeBuildOrder",), "Bau-Reihenfolge"), (("ChangeTools",), "Werkzeuge"), (("ChangeMilitary",), "Militär"),
    (("SetCoinsAllowed",), "Münzen an/aus"), (("SetArmorAllowed",), "Rüstung an/aus"),
    (("SetProductionEnabled",), "Produktion an/aus"), (("SetInventorySetting", "SetAllInventorySettings"), "Lager"),
    (("SetTroopLimit",), "Truppenlimit"), (("ChangeReserve",), "Reserve"), (("UpgradeRoad",), "Eselstraßen"),
    (("CallSpecialist", "CallScout"), "Geologe/Späher"),
]

MIL_BLD = {"Barracks", "Guardhouse", "Watchtower", "Fortress"}
REACT_TYPES = {"Attack", "SeaAttack", "SetTroopLimit", "ChangeReserve", "SetCoinsAllowed", "ChangeMilitary",
               "SetArmorAllowed"}


def _median(xs):
    xs = sorted(x for x in xs if x is not None)
    return xs[len(xs) // 2] if xs else None


def _first_minute(gf, start):
    return round((gf - start) / GF_PER_MIN, 1)


def opening(pr, acts, sim, start, game_start_fresh):
    """Milestones: minute the first building of a kind was placed (replay) and finished (simulation).
    Only meaningful for players who were there from the very start of the game."""
    if not game_start_fresh or pr["spans"][0][0] != start:
        return None
    placed = {}
    for a in acts:
        if a["type"] == "SetBuildingsite":
            placed.setdefault(a["args"]["building"], a["gf"])
    first = (sim or {}).get("bld_first", {}).get(str(pr["slot"]), {}) if sim else {}
    rows = []
    for types, label in MILESTONES:
        ts = types.split("|")
        p = [placed[t] for t in ts if t in placed]
        f = [first[t] for t in ts if t in first]
        rows.append({"label": label, "placed": _first_minute(min(p), start) if p else None,
                     "done": (min(f) + 1) if f else None})
    att = next((a["gf"] for a in acts if a["type"] in ("Attack", "SeaAttack")), None)
    rows.append({"label": "1. Angriff", "placed": _first_minute(att, start) if att else None, "done": None})
    order = [(round((a["gf"] - start) / GF_PER_MIN, 1), a["args"]["building"]) for a in acts
             if a["type"] == "SetBuildingsite" and a["gf"] - start <= 20 * GF_PER_MIN]
    return {"milestones": rows, "order20": order}


def settings_usage(acts):
    out = []
    for types, label in SETTINGS:
        xs = [a["gf"] for a in acts if a["type"] in types]
        out.append({"label": label, "n": len(xs), "first": xs[0] if xs else None})
    return out


def attention(pr, acts, start):
    """Spread of attention: distinct 16x16 map regions per 5 minutes and the mean jump between consecutive
    actions on the map."""
    pts = [(a["gf"], a["args"]["pt"]) for a in acts if isinstance(a["args"].get("pt"), (list, tuple))]
    if len(pts) < 10:
        return None
    buckets = Counter()
    cells = {}
    for gf, (x, y) in pts:
        b = int((gf - start) // (5 * GF_PER_MIN))
        cells.setdefault(b, set()).add((x // 16, y // 16))
    for b, c in cells.items():
        buckets[b] = len(c)
    jumps = [math.hypot(p1[0] - p0[0], p1[1] - p0[1]) for (_, p0), (_, p1) in zip(pts, pts[1:])]
    return {"regions_per_5min": round(sum(buckets.values()) / max(1, len(buckets)), 1),
            "jump": round(sum(jumps) / len(jumps), 1),
            "far_jumps_pct": round(100 * sum(1 for j in jumps if j > 30) / len(jumps))}


def reactions(prs, acts_by_player, all_attacks):
    """Time from an enemy attack wave on a player to his first military reaction (attack, troop/reserve/coin
    settings) or a new military building within 15 fields of the attacked one. No reaction within 10 min = missed."""
    out = {}
    for pr in prs:
        pid = pr["slot"]
        inc = sorted((a for a in all_attacks if a["target"] == pid), key=lambda a: a["gf"])
        waves, last = [], {}
        for a in inc:
            k = a["player"]
            if k in last and a["gf"] - last[k] <= 90 * 20:
                last[k] = a["gf"]
                continue
            last[k] = a["gf"]
            waves.append(a)
        mine = acts_by_player.get(pid, [])
        times, missed = [], 0
        for w in waves:
            if not any(s0 <= w["gf"] <= s1 for s0, s1 in pr["spans"]):
                continue
            t = None
            for a in mine:
                if a["gf"] < w["gf"]:
                    continue
                if a["gf"] - w["gf"] > 10 * GF_PER_MIN:
                    break
                pt = a["args"].get("pt")
                near = isinstance(pt, (list, tuple)) and math.hypot(pt[0] - w["pt"][0], pt[1] - w["pt"][1]) <= 15
                if a["type"] in REACT_TYPES or (near and a["type"] == "SetBuildingsite" and a["args"]["building"] in MIL_BLD):
                    t = (a["gf"] - w["gf"]) / 20
                    break
            if t is None:
                missed += 1
            else:
                times.append(t)
        n = len(times) + missed
        out[pid] = {"waves": n, "median_s": round(_median(times)) if times else None,
                    "fast_pct": round(100 * sum(1 for t in times if t <= 120) / n) if n else None,
                    "missed": missed} if n else None
    return out


# ---------------------------------------------------------------------------------------------------------------
# Strength index and turning points
def _prod_rate(series, m, window=10):
    """Wares produced per minute over the last `window` minutes (all production flows)."""
    tot, n = 0, 0
    for i in range(max(0, m - window + 1), m + 1):
        vals = [series[k][i] for k in series if k.startswith("p_") and series[k][i] is not None]
        if vals:
            tot += sum(vals)
            n += 1
    return tot / n if n else None


def trade_adjust(sim, prs):
    """Military value per minute that a player owes to deliveries from allies (positive = received, negative =
    sent). Upper bound: assumes delivered soldiers stay alive until the end."""
    n_min = sim["n_min"]
    adj = {p["slot"]: [0] * n_min for p in prs}
    for t in sim.get("trades", []):
        if not t["mil"]:
            continue
        m0 = max(0, min(n_min - 1, (t["gf"] - sim_start(sim)) // GF_PER_MIN))
        for who, sign in ((t["to"], 1), (t["from"], -1)):
            if who in adj:
                for m in range(m0, n_min):
                    adj[who][m] += sign * t["mil"]
    return adj


def sim_start(sim):
    return sim.get("start_gf", 0)


def strength(sim, prs, mil_adjust=None):
    """Per minute: share of land, military strength and production (last 10 min) among the players in control,
    averaged and scaled so that 100 = average player. Returns {iid: [score or None]} and component shares.
    mil_adjust: optional {iid: [military value to subtract per minute]} (deliveries between allies)."""
    n_min = sim["n_min"]
    ids = [p["slot"] for p in prs]
    S = {i: sim["series"][str(i)] for i in ids}
    score = {i: [None] * n_min for i in ids}
    comp = {i: {"land": [None] * n_min, "mil": [None] * n_min, "prod": [None] * n_min} for i in ids}
    for m in range(n_min):
        act = [i for i in ids if S[i]["land"][m] is not None]
        if len(act) < 2:
            continue
        land = {i: S[i]["land"][m] or 0 for i in act}
        mil = {i: max(0, (S[i]["military"][m] or 0) - (mil_adjust[i][m] if mil_adjust else 0)) for i in act}
        prod = {i: _prod_rate(S[i], m) or 0 for i in act}
        tl, tm, tp = sum(land.values()) or 1, sum(mil.values()) or 1, sum(prod.values()) or 1
        k = len(act)
        for i in act:
            sl, sm, sp = 100 * k * land[i] / tl, 100 * k * mil[i] / tm, 100 * k * prod[i] / tp
            comp[i]["land"][m], comp[i]["mil"][m], comp[i]["prod"][m] = round(sl), round(sm), round(sp)
            score[i][m] = round((sl + sm + sp) / 3)
    return score, comp


# Candidate early indicators: (label, function(sim, iid, minute) -> value or None)
def _indicator_defs(sim):
    S, LG, RS, ST, ID = sim["series"], sim.get("logi"), sim.get("res"), sim.get("struct"), sim.get("idle")

    def avg_col(col, m, w=10):
        v = [col[i] for i in range(max(0, m - w + 1), m + 1) if col[i] is not None]
        return sum(v) / len(v) if v else None

    defs = []
    for k, lbl in (("p_Bretter", "Bretter/min"), ("p_Steine", "Steine/min"), ("p_Nahrung", "Nahrung/min"),
                   ("p_Kohle", "Kohle/min"), ("p_Eisen", "Eisen/min"), ("p_Waffen", "Waffen/min"),
                   ("p_Muenzen", "Münzen/min"), ("productivity", "Produktivität %"), ("buildings", "Gebäude"),
                   ("inhabitants", "Einwohner"), ("soldiers", "Soldaten"), ("s_Bretter", "Bretter im Lager")):
        defs.append((lbl, lambda i, m, k=k: avg_col(S[str(i)][k], m), True))
    if LG:
        for k, lbl in (("wait_pct", "Warteanteil an Flaggen %"), ("jam_min", "Stau-Flaggenminuten")):
            defs.append((lbl, lambda i, m, k=k: avg_col(LG["series"][str(i)][k], m), False))
    if RS:
        def spots(i, m):
            r = RS["series"][str(i)]
            a, b = avg_col(r.get("bq_medium") or [None] * (m + 1), m), avg_col(r.get("bq_large") or [None] * (m + 1), m)
            return None if a is None and b is None else (a or 0) + (b or 0)
        defs.append(("freie mittlere/große Bauplätze", spots, True))
    if ST:
        for k, lbl, good in (("sites_open", "offene Baustellen", True), ("build_min", "Ø Bauzeit", False),
                             ("border_troops", "Soldaten an der Grenze %", True), ("avg_rank", "Ø Soldatenrang", True),
                             ("wh_dist", "Weg Betrieb → Lager", False), ("flag_density", "Flaggen je Straßenfeld", True)):
            defs.append((lbl, lambda i, m, k=k: avg_col(ST["series"][str(i)][k], m), good))
    if ID:
        for k, lbl in (("idle_wares", "Betriebe warten auf Waren %"), ("idle_noworker", "Betriebe ohne Arbeiter %")):
            defs.append((lbl, lambda i, m, k=k: avg_col(ID["series"][str(i)][k], m), False))
    return defs


def _ranks(vals):
    order = sorted(range(len(vals)), key=lambda j: vals[j])
    r = [0.0] * len(vals)
    for pos, j in enumerate(order):
        r[j] = pos
    return r


def _spearman(x, y):
    if len(x) < 4:
        return None
    rx, ry = _ranks(x), _ranks(y)
    mx, my = sum(rx) / len(rx), sum(ry) / len(ry)
    sxy = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    sx = math.sqrt(sum((a - mx) ** 2 for a in rx))
    sy = math.sqrt(sum((b - my) ** 2 for b in ry))
    return sxy / (sx * sy) if sx and sy else None


def lead_indicators(sim, prs, score, horizon=30, step=5):
    """Which values at minute t go along with a rising strength index until t + horizon (rank correlation across
    the players, averaged over the game)? A hint at what drove success in THIS game, not a proof."""
    ids = [p["slot"] for p in prs]
    out = []
    for label, fn, _good in _indicator_defs(sim):
        cs = []
        for m in range(10, sim["n_min"] - horizon, step):
            pts = [(fn(i, m), score[i][m + horizon] - score[i][m]) for i in ids
                   if score[i][m] is not None and score[i][m + horizon] is not None]
            pts = [(x, y) for x, y in pts if x is not None]
            c = _spearman([p[0] for p in pts], [p[1] for p in pts])
            if c is not None:
                cs.append(c)
        if len(cs) >= 4:
            avg = sum(cs) / len(cs)
            out.append({"label": label, "r": round(avg, 2), "same_sign_pct": round(100 * sum(1 for c in cs if c * avg > 0) / len(cs)),
                        "n": len(cs)})
    out.sort(key=lambda r: -abs(r["r"]))
    return out


def turning_points(sim, prs, score, start, fmt_min):
    """Leader changes and, per player, the strongest 20-minute rise and fall of the strength index with the values
    whose place among the players (1 = best) changed most in the 15 minutes before."""
    n_min = sim["n_min"]
    ids = [p["slot"] for p in prs]
    leaders = []
    cur = None
    for m in range(n_min):
        act = [(score[i][m], i) for i in ids if score[i][m] is not None]
        if len(act) < 2:
            continue
        lead = max(act)[1]
        if lead != cur:
            leaders.append({"minute": m + 1, "leader": lead})
            cur = lead
    # collapse short flickers (< 5 min)
    clean = []
    for i, L in enumerate(leaders):
        nxt = leaders[i + 1]["minute"] if i + 1 < len(leaders) else n_min + 1
        if nxt - L["minute"] >= 5 or i + 1 == len(leaders):
            if not clean or clean[-1]["leader"] != L["leader"]:
                clean.append(L)
    defs = _indicator_defs(sim)
    swings = {}
    for i in ids:
        col = score[i]
        best_up, best_dn = None, None
        for m in range(0, n_min - 20):
            if col[m] is None or col[m + 20] is None:
                continue
            d = col[m + 20] - col[m]
            if best_up is None or d > best_up[0]:
                best_up = (d, m)
            if best_dn is None or d < best_dn[0]:
                best_dn = (d, m)
        res = []
        for kind, sw in (("up", best_up), ("down", best_dn)):
            if not sw or abs(sw[0]) < 15:
                continue
            m0 = sw[1]
            before = max(0, m0 - 15)
            drivers = []
            for label, fn, good in defs:
                def rank_at(mm):
                    # place 1 = best (highest value, or lowest for values where less is better)
                    vals = [(fn(j, mm), j) for j in ids if score[j][mm] is not None]
                    vals = [(v, j) for v, j in vals if v is not None]
                    if len(vals) < 3 or i not in [j for _, j in vals]:
                        return None
                    srt = sorted(vals, reverse=good)
                    return [j for _, j in srt].index(i) + 1, len(vals)
                r0, r1 = rank_at(before), rank_at(m0)
                if r0 and r1:
                    drivers.append((r0[0] - r1[0], label, r0[0], r1[0], r1[1]))
            drivers.sort(reverse=(kind == "up"))
            top = [d for d in drivers[:3] if (d[0] > 0 if kind == "up" else d[0] < 0)]
            tr = [t for t in sim.get("trades", []) if i in (t["from"], t["to"]) and t["mil"]
                  and before <= (t["gf"] - sim_start(sim)) / GF_PER_MIN <= m0 + 21]
            nm = {p["slot"]: p["name"] for p in prs}
            tr_txt = [f"{fmt_min(t['gf'])} {'erhielt' if t['to'] == i else 'schickte'} {t['count']} "
                      f"{GER_WHAT.get(t['what'], t['what'])} {'von' if t['to'] == i else 'an'} "
                      f"{nm.get(t['from'] if t['to'] == i else t['to'], 'unbekannt')}" for t in tr]
            res.append({"kind": kind, "from_min": m0 + 1, "to_min": m0 + 21, "delta": sw[0], "trades": tr_txt,
                        "drivers": [{"label": l, "rank_before": a, "rank_after": b, "of": n} for _, l, a, b, n in top]})
        swings[i] = res
    return {"leaders": clean, "swings": swings}


# ---------------------------------------------------------------------------------------------------------------
# Funnel: Waren/min = Land x Betriebe je Feld x besetzt x aktiv x Ertrag je aktivem Betrieb
FUNNEL = [("land", "Land (Felder)"), ("density", "Betriebe je 100 Felder"), ("manned", "besetzt %"),
          ("active", "arbeitet %"), ("yield", "Ertrag je Betrieb/h"), ("output", "Waren pro Minute")]


def funnel_at(sim, iid, m, window=10):
    S = sim["series"][str(iid)]
    ID = sim.get("idle")
    if S["land"][m] is None or not ID:
        return None
    rng = range(max(0, m - window + 1), m + 1)
    polls = [sum(sim["idle"]["weights"][str(iid)]["idle_work"][i] or 0 for i in rng)]
    if not polls[0]:
        return None
    def share(k):
        ser, w = ID["series"][str(iid)][k], ID["weights"][str(iid)][k]
        tw = sum(w[i] or 0 for i in rng)
        return sum((ser[i] or 0) * (w[i] or 0) for i in rng) / tw if tw else None
    noworker = share("idle_noworker") or 0
    work = share("idle_work") or 0
    nb = [c for c in (sim["bld_cnt"][str(iid)][i] for i in rng) if c is not None]
    nb_total = (sum(nb) / len(nb)) / max(0.01, 1 - noworker / 100) if nb else 0   # pnum = manned buildings only
    land = S["land"][m]
    out = _prod_rate(S, m, window) or 0
    manned = 100 - noworker
    active = 100 * work / manned if manned else 0
    working_bld = nb_total * manned / 100 * active / 100
    return {"land": land, "density": round(100 * nb_total / land, 2) if land else 0, "manned": round(manned, 1),
            "active": round(active, 1), "yield": round(60 * out / working_bld, 1) if working_bld else 0,
            "output": round(out, 1)}


def funnel(sim, prs, start):
    """Checkpoints every 30 minutes and at the end; for each: values per player and the factor in which each
    player loses most against the best player at that time (log-ratio decomposition of the output)."""
    n_min = sim["n_min"]
    cps = list(range(29, n_min, 30))
    if n_min - 1 not in cps:
        cps.append(n_min - 1)
    out = []
    for m in cps:
        rows = {p["slot"]: funnel_at(sim, p["slot"], m) for p in prs}
        rows = {k: v for k, v in rows.items() if v and v["output"] > 0}
        if len(rows) < 2:
            continue
        best = max(rows, key=lambda k: rows[k]["output"])
        for k, r in rows.items():
            if k == best:
                r["gap"] = None
                continue
            b = rows[best]
            loss = {f: math.log(max(1e-6, b[f]) / max(1e-6, r[f])) for f in ("land", "density", "manned", "active", "yield")}
            worst = max(loss, key=loss.get)
            r["gap"] = worst if loss[worst] > 0.1 else None
            r["loss"] = {f: round(v, 2) for f, v in loss.items()}
        out.append({"minute": m + 1, "best": best, "rows": {str(k): v for k, v in rows.items()}})
    return out


# ---------------------------------------------------------------------------------------------------------------
# Chains and use of the potential
def chains(sim, iid):
    t = simmod.totals(sim, iid)
    g = lambda k: t.get(k) or 0
    coal_need = g("p_Eisen") + g("p_Muenzen") + g("p_Waffen") + g("p_Werkzeuge")
    minerals = g("p_Kohle") + g("p_Eisenerz") + g("p_Gold")
    rows = []

    def ratio(label, have, need, what):
        if need < 20 and have < 20:
            return
        r = have / need if need else None
        rows.append({"label": label, "have": round(have), "need": round(need), "ratio": round(r, 2) if r else None,
                     "state": None, "what": what})
    ratio("Kohle für Schmelze, Münzen, Schmieden", g("p_Kohle"), coal_need, "Kohle gefördert ÷ Kohle verbraucht")
    ratio("Eisenerz → Eisen", g("p_Eisenerz"), g("p_Eisen"), "Eisenerz ÷ Eisen")
    ratio("Nahrung für Bergwerke", g("p_Nahrung"), minerals, "Nahrung ÷ Bergwerksertrag")
    ratio("Eisen → Werkzeuge + Waffen", g("p_Eisen"), g("p_Werkzeuge") + g("p_Waffen"), "Eisen ÷ (Werkzeuge + Waffen)")
    ratio("Gold → Münzen", g("p_Gold"), g("p_Muenzen"), "Gold ÷ Münzen")
    ratio("Holz → Bretter", g("p_Holz"), g("p_Bretter"), "Holz ÷ Bretter")
    # Bottleneck: building types with the most building-hours waiting for wares
    types = (sim.get("idle") or {}).get("types", {}).get(str(iid), {})
    polls_per_hour = 36 * 60  # one poll each 100 GF = 5 s
    types = {k: v for k, v in types.items() if k not in simmod.EFF_SKIP}
    wait = sorted(((v[1] / polls_per_hour, k) for k, v in types.items() if v[1]), reverse=True)
    bottleneck = [{"type": k, "hours": round(h, 1), "needs": simmod.INPUTS.get(k, "Rohstoff"),
                   "share": round(100 * types[k][1] / max(1, sum(types[k])))} for h, k in wait[:4] if h >= 0.5]
    outres = sorted(((v[3] / polls_per_hour, k) for k, v in types.items() if v[3]), reverse=True)
    exhausted = [{"type": k, "hours": round(h, 1)} for h, k in outres[:3] if h >= 0.5]
    noworker = sorted(((v[5] / polls_per_hour, k) for k, v in types.items() if v[5]), reverse=True)
    unmanned = [{"type": k, "hours": round(h, 1)} for h, k in noworker[:3] if h >= 0.5]
    return {"ratios": rows, "bottleneck": bottleneck, "exhausted": exhausted, "unmanned": unmanned}


def potential_use(sim, iid, pr):
    rt = pr.get("res_totals") or {}
    t = simmod.totals(sim, iid)
    out = {}
    for k, pk, label in (("coal", "p_Kohle", "Kohle"), ("iron", "p_Eisenerz", "Eisenerz"), ("gold", "p_Gold", "Gold")):
        mined = t.get(pk) or 0
        if k in rt and (mined or rt[k][0]):
            # share of everything that was reachable: mined / (mined + still in the ground at the end)
            out[k] = {"label": label, "mined": mined, "left": rt[k][0], "pct": round(100 * mined / max(1, mined + rt[k][0]), 1)}
    # building spots in use at the end: econ buildings vs free spots
    nb = [c for c in (sim["bld_cnt"].get(str(iid)) or []) if c is not None]
    free = sum((rt.get(k) or [0])[0] for k in ("bq_small", "bq_medium", "bq_large"))
    if nb:
        out["spots"] = {"label": "Bauplätze genutzt", "used": nb[-1], "free": free,
                        "pct": round(100 * nb[-1] / max(1, nb[-1] + free), 1)}
    return out


# ---------------------------------------------------------------------------------------------------------------
def hint_key(text):
    """Stable key of a hint text for grouping across games (numbers and names removed)."""
    return re.sub(r"[\d.,−+%()/:–-]+", "#", text.split(" - ")[0])[:48]


def compute(data, actions_by_player, all_attacks, fmt_min):
    """Adds the insight blocks to the analyse() result in place."""
    prs, sim, start = data["players"], data.get("sim"), data["start_gf"]
    fresh = data["segments"][0]["map_type"] != "Savegame"
    react = reactions(prs, actions_by_player, all_attacks)
    for pr in prs:
        acts = actions_by_player.get(pr["slot"], [])
        pr["opening"] = opening(pr, acts, sim, start, fresh)
        pr["settings"] = settings_usage(acts)
        pr["attention"] = attention(pr, acts, start)
        pr["reaction"] = react.get(pr["slot"])
        if not pr["ai"] and sum(1 for x in pr["settings"] if x["n"]) >= 9:
            pr["tags"].append({"tag": "Feinjustierer", "why": "nutzt fast alle Einstellungen des Spiels"})
    ins = {"settings_labels": [l for _, l in SETTINGS], "milestones": [l for _, l in MILESTONES] + ["1. Angriff"],
           "ger_what": GER_WHAT}
    if sim:
        sim["start_gf"] = start
        score, comp = strength(sim, prs)
        metrics = [{"key": "score", "label": "Stärke-Index", "kind": "state", "group": "Stärke"},
                   {"key": "land", "label": "Anteil Land", "kind": "state", "group": "Stärke"},
                   {"key": "mil", "label": "Anteil Militär", "kind": "state", "group": "Stärke"},
                   {"key": "prod", "label": "Anteil Produktion", "kind": "state", "group": "Stärke"}]
        series = {str(i): {"score": score[i], **comp[i]} for i in score}
        has_mil_trades = any(t["mil"] for t in sim.get("trades", []))
        if has_mil_trades:
            adj = trade_adjust(sim, prs)
            score_adj, comp_adj = strength(sim, prs, adj)
            metrics += [{"key": "score_adj", "label": "Stärke-Index ohne Handel", "kind": "state", "group": "Bereinigt um Handel"},
                        {"key": "mil_adj", "label": "Anteil Militär ohne Handel", "kind": "state", "group": "Bereinigt um Handel"}]
            for i in score:
                series[str(i)]["score_adj"] = score_adj[i]
                series[str(i)]["mil_adj"] = comp_adj[i]["mil"]
        sim["score"] = {"metrics": metrics, "series": series}
        for pr in prs:
            col = [v for v in score[pr["slot"]] if v is not None]
            pr["score_avg"] = round(sum(col) / len(col)) if col else None
            pr["score_end"] = col[-1] if col else None
            pr["score_avg_adj"], pr["score_end_adj"] = pr["score_avg"], pr["score_end"]
            if has_mil_trades:
                ca = [v for v in score_adj[pr["slot"]] if v is not None]
                pr["score_avg_adj"] = round(sum(ca) / len(ca)) if ca else None
                pr["score_end_adj"] = ca[-1] if ca else None
            pr["trade"] = trade_summary(sim, pr["slot"])
            pr["struct_totals"] = simmod.series_totals(sim.get("struct"), pr["slot"])
            pr["idle_totals"] = simmod.series_totals(sim.get("idle"), pr["slot"])
            pr["chains"] = chains(sim, pr["slot"]) if sim.get("idle") else None
            pr["potential"] = potential_use(sim, pr["slot"], pr)
            a = pr["struct_totals"] or {}
            waves = pr.get("waves") or 0
            pr["attack_success"] = round((a.get("gained") or 0) / waves, 2) if waves >= 3 else None
        # chain ratios relative to the other players (the raw ratios depend on how the statistic counts)
        for pr in prs:
            for r in (pr.get("chains") or {}).get("ratios", []):
                ref = _median([x["ratio"] for p in prs if p is not pr for x in (p.get("chains") or {}).get("ratios", [])
                               if x["label"] == r["label"]])
                r["median"] = ref
                if r["ratio"] is not None and ref:
                    q = r["ratio"] / ref
                    r["state"] = "knapp" if q < 0.85 else "reichlich" if q > 1.2 else "wie andere"
        ins["lead"] = lead_indicators(sim, prs, score)
        ins["turning"] = turning_points(sim, prs, score, start, fmt_min)
        ins["funnel"] = funnel(sim, prs, start)
        ins["funnel_labels"] = FUNNEL
    data["insights"] = ins
    for pr in prs:
        pr["hints"] += insight_hints(pr, data, fmt_min)
        for h in pr["hints"]:
            h.setdefault("key", hint_key(h["text"]))


def trade_summary(sim, iid):
    """Deliveries from and to allies, aggregated per partner and ware."""
    sent, recv = {}, {}
    for t in sim.get("trades", []):
        for who, other, bucket in ((t["from"], t["to"], sent), (t["to"], t["from"], recv)):
            if who != iid:
                continue
            e = bucket.setdefault((other, t["what"]), {"partner": other, "what": t["what"], "job": t["job"], "count": 0,
                                                       "mil": 0, "soldiers": 0, "n": 0, "first": t["gf"]})
            e["count"] += t["count"]
            e["mil"] += t["mil"]
            e["soldiers"] += t["soldiers"]
            e["n"] += 1
    if not sent and not recv:
        return None
    return {"sent": list(sent.values()), "received": list(recv.values()),
            "mil_sent": sum(e["mil"] for e in sent.values()), "mil_received": sum(e["mil"] for e in recv.values()),
            "soldiers_received": sum(e["soldiers"] for e in recv.values()),
            "soldiers_sent": sum(e["soldiers"] for e in sent.values())}


GER_WHAT = {"Private": "Gefreite", "PrivateFirstClass": "Obergefreite", "Sergeant": "Feldwebel", "Officer": "Offiziere",
            "General": "Generäle", "Coal": "Kohle", "Beer": "Bier", "IronOre": "Eisenerz", "Iron": "Eisen", "Gold": "Gold",
            "Coins": "Münzen", "Boards": "Bretter", "Stones": "Steine", "Wood": "Holz", "Fish": "Fisch", "Bread": "Brot",
            "Meat": "Fleisch", "Sword": "Schwerter", "ShieldRomans": "Schilde", "Grain": "Getreide", "Flour": "Mehl",
            "Water": "Wasser", "Ham": "Schinken"}


def insight_hints(pr, data, fmt_min):
    h = []
    prs, ins, sim = data["players"], data["insights"], data.get("sim")
    ger = data["ger_bld"]

    def add(level, text):
        h.append({"level": level, "text": text})

    # Opening vs the others
    if pr.get("opening"):
        others = [p["opening"] for p in prs if p is not pr and p.get("opening")]
        for label in ("Sägewerk", "Bergwerk", "Eisenschmelze", "Münzprägerei"):
            mine = next((r for r in pr["opening"]["milestones"] if r["label"] == label), None)
            if not mine:
                continue
            key = "done" if mine["done"] is not None else "placed"
            ref = _median([next(r[key] for r in o["milestones"] if r["label"] == label) for o in others])
            v = mine[key]
            if v is not None and ref is not None and v >= ref + max(10, 0.5 * ref):
                add("warn", f"Eröffnung: {label} erst bei {v:.0f} min {'fertig' if key == 'done' else 'gesetzt'} "
                            f"(andere im Mittel {ref:.0f} min).")
            elif v is not None and ref is not None and v <= ref - max(5, 0.3 * ref):
                add("good", f"Schnelle Eröffnung: {label} schon bei {v:.0f} min {'fertig' if key == 'done' else 'gesetzt'} "
                            f"(andere im Mittel {ref:.0f} min).")
    # Settings never touched
    if not pr["ai"] and pr["active_min"] >= 60:
        used = {s["label"]: s["n"] for s in pr["settings"]}
        never = [l for l in ("Warenverteilung", "Transport-Reihenfolge", "Werkzeuge", "Militär") if not used.get(l)]
        others_use = [p for p in prs if p is not pr and not p["ai"] and any(s["n"] for s in p["settings"][:5])]
        if len(never) >= 3:
            add("info", "Nie verstellt: " + ", ".join(never) + (" (andere Menschen haben das genutzt)" if others_use else "")
                + " - die Standardwerte passen selten zu jeder Lage, z. B. Nahrung gezielt in Bergwerke lenken.")
    # Attention and reaction
    r = pr.get("reaction")
    if r and r["waves"] >= 5:
        rr = [p["reaction"]["median_s"] for p in prs if p is not pr and p.get("reaction") and p["reaction"]["median_s"]]
        med = _median(rr)
        if r["median_s"] is not None and med and r["median_s"] >= max(90, 1.8 * med):
            add("warn", f"Langsame Reaktion auf Angriffe: im Median {r['median_s']} s bis zur ersten Gegenmaßnahme "
                        f"(andere {med} s), {r['missed']} von {r['waves']} Angriffswellen ohne Reaktion in 10 min.")
        elif r["median_s"] is not None and med and r["median_s"] <= 0.6 * med:
            add("good", f"Reagiert schnell auf Angriffe: im Median nach {r['median_s']} s (andere {med} s).")
    if not sim:
        return h
    # Trades with allies
    tr = pr.get("trade")
    pname = {p["slot"]: p["name"] for p in prs}
    if tr:
        def lst(es):
            return ", ".join(f"{e['count']} {GER_WHAT.get(e['what'], e['what'])} {'an' if es is tr['sent'] else 'von'} "
                             f"{pname.get(e['partner'], 'unbekannt')}" for e in sorted(es, key=lambda e: -e["count"]))
        diff = abs((pr["score_avg_adj"] or 0) - (pr["score_avg"] or 0)) + abs((pr["score_end_adj"] or 0) - (pr["score_end"] or 0))
        if tr["sent"]:
            mil_end = next((v for v in reversed(sim["series"][str(pr["slot"])]["military"]) if v is not None), 0)
            pct = round(100 * tr["mil_sent"] / max(1, tr["mil_sent"] + mil_end))
            share = f" - das entspricht {pct} % der eigenen Militärstärke" if pct >= 1 else ""
            credit = (f" Der Stärke-Index ohne Handel rechnet ihm das an: Ø {pr['score_avg_adj']} statt {pr['score_avg']}, "
                      f"am Ende {pr['score_end_adj']} statt {pr['score_end']}.") if diff >= 2 else ""
            add("info", f"Hat an Verbündete geliefert: {lst(tr['sent'])}{share}.{credit}")
        if tr["received"]:
            big = diff >= 5
            add("warn" if big else "info",
                f"Hat von Verbündeten erhalten: {lst(tr['received'])}."
                + (f" Ohne diese Lieferungen: Stärke-Index Ø {pr['score_avg_adj']} statt {pr['score_avg']}, "
                   f"am Ende {pr['score_end_adj']} statt {pr['score_end']} - Militärwerte (Soldaten, Rang) sind dadurch geschönt."
                   if big else ""))
    st = pr.get("struct_totals") or {}
    others_st = [p.get("struct_totals") or {} for p in prs if p is not pr]
    med = lambda k: _median([o.get(k) for o in others_st])
    # Idle reasons
    it = pr.get("idle_totals") or {}
    oi = [p.get("idle_totals") or {} for p in prs if p is not pr]
    for k, txt, lim in (("idle_wares", "warten auf Waren", 8), ("idle_noworker", "haben keinen Arbeiter", 5),
                        ("idle_res", "haben keinen Rohstoff mehr", 5), ("idle_flag", "stehen wegen voller Flagge", 4)):
        v, m = it.get(k), _median([o.get(k) for o in oi])
        if v is not None and m is not None and v >= m + lim:
            extra = ""
            ch = pr.get("chains") or {}
            if k == "idle_wares" and ch.get("bottleneck"):
                extra = " Am meisten: " + "; ".join(f"{ger.get(b['type'], b['type'])} ({b['hours']} Gebäude-h, braucht {b['needs']})"
                                                     for b in ch["bottleneck"][:2]) + "."
            if k == "idle_noworker" and ch.get("unmanned"):
                extra = " Vor allem: " + ", ".join(f"{ger.get(b['type'], b['type'])} ({b['hours']} Gebäude-h)" for b in ch["unmanned"]) \
                        + " - Werkzeuge bestellen oder Einwohner/Lagerhäuser prüfen."
            if k == "idle_res" and ch.get("exhausted"):
                extra = " Betroffen: " + ", ".join(f"{ger.get(b['type'], b['type'])} ({b['hours']} Gebäude-h)" for b in ch["exhausted"]) \
                        + " - erschöpfte Betriebe abreißen, Arbeiter werden frei."
            add("warn", f"{v:.0f} % der Zeit {txt} (andere {m:.0f} %).{extra}")
    # Chain balance
    ch = pr.get("chains") or {}
    for r in ch.get("ratios", []):
        if r["state"] == "knapp" and r.get("median"):
            add("warn", f"Warenkette {r['label']}: {r['what']} = {r['ratio']:.2f}, bei den anderen {r['median']:.2f} "
                        f"- hier fehlt im Vergleich Nachschub.")
    # Funnel: where does the gap arise most often?
    gaps = Counter()
    for cp in ins.get("funnel", []):
        row = cp["rows"].get(str(pr["slot"]))
        if row and row.get("gap"):
            gaps[row["gap"]] += 1
    if gaps:
        g, n = gaps.most_common(1)[0]
        lbl = dict(FUNNEL)[g]
        why = {"land": "zu wenig Land", "density": "zu wenige Betriebe auf dem Land", "manned": "Betriebe ohne Arbeiter",
               "active": "besetzte Betriebe stehen still", "yield": "arbeitende Betriebe liefern wenig (lange Wege, Nebenprodukte)"}[g]
        add("info", f"Abstand zum Produktionsstärksten entsteht vor allem bei „{lbl}“ ({why}), in {n} von "
                    f"{sum(1 for cp in ins['funnel'] if str(pr['slot']) in cp['rows'] and cp['best'] != pr['slot'])} Zeitpunkten.")
    # Turning points
    for sw in ins.get("turning", {}).get("swings", {}).get(pr["slot"], []):
        if not sw["drivers"]:
            continue
        drv = "; ".join(f"{d['label']} Platz {d['rank_before']} → {d['rank_after']}" for d in sw["drivers"])
        if sw.get("trades"):
            drv += ". Handel in dieser Zeit: " + "; ".join(sw["trades"])
        if sw["kind"] == "up":
            add("good", f"Stärkster Aufschwung {sw['from_min']}–{sw['to_min']} min (Stärke-Index +{sw['delta']}). "
                        f"In den 15 min davor verbessert: {drv}.")
        else:
            add("warn", f"Stärkster Einbruch {sw['from_min']}–{sw['to_min']} min (Stärke-Index {sw['delta']}). "
                        f"In den 15 min davor verschlechtert: {drv}.")
    # Construction
    bm, mb = st.get("build_min"), med("build_min")
    if bm and mb and bm >= max(4, 1.4 * mb):
        add("warn", f"Baustellen brauchen im Schnitt {bm:.1f} min (andere {mb:.1f} min) - Bretter/Steine oder Bauarbeiter fehlen, "
                    f"oder zu viele Baustellen gleichzeitig (Ø {st.get('sites_open') or 0:.0f} offen).")
    if (st.get("cancelled") or 0) >= 10 and (st.get("finished") or 0) and st["cancelled"] / st["finished"] > 0.25:
        add("info", f"{st['cancelled']:.0f} Baustellen abgebrochen bei {st['finished']:.0f} fertigen - Material und Wege gingen verloren.")
    # Network and warehouses
    d, md = st.get("flag_density"), med("flag_density")
    if d and md and d <= md - 0.5:
        add("info", f"Wenige Flaggen auf den Straßen: {d:.1f} je 10 Felder (andere {md:.1f}) - jede Flagge teilt eine Straße "
                    f"und bringt einen weiteren Träger, das erhöht den Durchsatz.")
    dp = st.get("donkey_pct")
    if dp is not None and dp < 2 and (med("donkey_pct") or 0) >= 8 and pr["active_min"] >= 60:
        add("info", f"Kaum Eselstraßen ({dp:.0f} %, andere {med('donkey_pct'):.0f} %) - Esel verdoppeln die Kapazität stark befahrener Wege.")
    w, mw = st.get("wh_dist"), med("wh_dist")
    if w and mw and w >= max(8, 1.35 * mw):
        add("warn", f"Betriebe liegen im Schnitt {w:.1f} Felder vom nächsten Lager (andere {mw:.1f}) - mehr Lagerhäuser bauen "
                    f"(Ø {st.get('warehouses') or 0:.0f} Lager).")
    # Border and military
    c, mc = st.get("compact"), med("compact")
    if c and mc and c <= 0.75 * mc:
        add("info", f"Ausgefranstes Gebiet: Kompaktheit {c:.0f} % (andere {mc:.0f} %) - lange Grenze bindet viele Soldaten.")
    bt, mbt = st.get("border_troops"), med("border_troops")
    if bt is not None and mbt and bt <= mbt - 15 and (st.get("troops") or 0) >= 20:
        add("warn", f"Nur {bt:.0f} % der Soldaten stehen in Grenzgebäuden (andere {mbt:.0f} %) - Hinterland abreißen oder "
                    f"Besatzung Inland senken.")
    ar, mar = st.get("avg_rank"), med("avg_rank")
    if ar is not None and mar is not None and (st.get("troops") or 0) >= 20:
        if ar <= mar - 0.5:
            add("warn", f"Niedriger Ø Soldatenrang {ar:.1f} (andere {mar:.1f}) - mehr Münzen für Ausbildung.")
        elif ar >= mar + 0.5:
            got = (tr or {}).get("soldiers_received") or 0
            got = got if got >= 0.1 * (st.get("troops") or 0) else 0
            add("good" if not got else "info", f"Gut ausgebildete Armee: Ø Rang {ar:.1f} (andere {mar:.1f})."
                + (f" Darin enthalten: {got} von Verbündeten erhaltene Soldaten." if got else ""))
    if pr.get("attack_success") is not None:
        rate = [p["attack_success"] for p in prs if p is not pr and p.get("attack_success") is not None]
        mr = _median(rate)
        if mr is not None and pr["waves"] >= 5:
            txt = (f"{st.get('gained') or 0:.0f} Gebäude erobert bei {pr['waves']} Angriffsserien "
                   f"({pr['attack_success']:.1f} je Serie, andere {mr:.1f})")
            if pr["attack_success"] >= 1.5 * mr and pr["attack_success"] >= 0.5:
                add("good", f"Erfolgreiche Angriffe: {txt}.")
            elif pr["attack_success"] <= 0.5 * mr:
                add("warn", f"Wenig Ertrag aus Angriffen: {txt} - Angriffe bündeln, höhere Ränge schicken.")
    # Potential use
    pu = pr.get("potential") or {}
    if "spots" in pu and pu["spots"]["free"] >= 80 and pu["spots"]["pct"] < 35:
        add("info", f"Viel ungenutzter Platz: am Ende {pu['spots']['free']} freie Bauplätze bei {pu['spots']['used']} Betrieben.")
    return h
