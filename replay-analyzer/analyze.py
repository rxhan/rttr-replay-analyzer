"""Analyse RTTR replays: per-player metrics, play-style profile and coaching hints.

    python analyze.py <replay.rpl> [-o report.html] [--json metrics.json]
    python analyze.py <teil1.rpl> <teil2.rpl> ...     # parts of one game (continued from savegames), merged
    python analyze.py <ordner>                         # all *.rpl in the folder as one game

Works purely on the recorded commands (no simulation). Everything that depends on the game state
(stock, soldiers, land, losses) is out of reach here - see README.md.
"""
from __future__ import annotations

import argparse
import json
import math
import os
from collections import Counter, defaultdict

import career
import insights
import sim as simmod
from rttr_replay import GF_MS, MILITARY_SETTINGS, load_replay

GF_PER_MIN = 60000 // GF_MS  # 1200
BUCKET_MIN = 5

CATEGORIES = {
    "Militaer": ["Barracks", "Guardhouse", "Watchtower", "Fortress", "Catapult", "LookoutTower"],
    "Baustoffe": ["Woodcutter", "Forester", "Quarry", "Sawmill"],
    "Nahrung": ["Fishery", "Hunter", "Farm", "Mill", "Bakery", "PigFarm", "Slaughterhouse", "Well", "Brewery",
                "DonkeyBreeder", "Vineyard", "Winery", "Temple"],
    "Bergbau & Metall": ["GraniteMine", "CoalMine", "IronMine", "GoldMine", "Ironsmelter", "Charburner",
                         "Metalworks", "Armory", "Mint", "Skinner", "Tannery", "LeatherWorks"],
    "Lager & See": ["Storehouse", "HarborBuilding", "Shipyard", "Headquarters"],
}
CAT_OF = {b: c for c, bs in CATEGORIES.items() for b in bs}
MILITARY_BLD = set(CATEGORIES["Militaer"]) - {"LookoutTower"}

GER_BLD = {
    "Barracks": "Baracke", "Guardhouse": "Wachstube", "Watchtower": "Wachturm", "Fortress": "Festung",
    "Catapult": "Katapult", "LookoutTower": "Spähturm", "Woodcutter": "Holzfäller", "Forester": "Förster",
    "Quarry": "Steinbruch", "Sawmill": "Sägewerk", "Fishery": "Fischerei", "Hunter": "Jäger", "Farm": "Bauernhof",
    "Mill": "Mühle", "Bakery": "Bäckerei", "PigFarm": "Schweinezucht", "Slaughterhouse": "Schlachterei",
    "Well": "Brunnen", "Brewery": "Brauerei", "DonkeyBreeder": "Eselzucht", "Vineyard": "Weingut",
    "Winery": "Winzerei", "Temple": "Tempel", "GraniteMine": "Granitmine", "CoalMine": "Kohlemine",
    "IronMine": "Eisenmine", "GoldMine": "Goldmine", "Ironsmelter": "Eisenschmelze", "Charburner": "Köhlerei",
    "Metalworks": "Schlosserei", "Armory": "Schmiede", "Mint": "Münzprägerei", "Skinner": "Abdeckerei",
    "Tannery": "Gerberei", "LeatherWorks": "Lederwerkstatt", "Storehouse": "Lagerhaus",
    "HarborBuilding": "Hafen", "Shipyard": "Werft", "Headquarters": "Hauptquartier",
}

# Command types grouped by what they say about the player
ACTION_GROUPS = {
    "Bauen": {"SetBuildingsite"},
    "Abriss": {"DestroyBuilding", "DestroyFlag", "DestroyRoad"},
    "Strassen": {"BuildRoad", "SetFlag", "UpgradeRoad"},
    "Angriff": {"Attack", "SeaAttack"},
    "Truppen": {"SetTroopLimit", "ChangeReserve", "ChangeMilitary", "SetCoinsAllowed", "SetArmorAllowed"},
    "Wirtschaft": {"ChangeDistribution", "ChangeBuildOrder", "ChangeTransport", "ChangeTools",
                   "SetProductionEnabled", "SetInventorySetting", "SetAllInventorySettings",
                   "SetTempleProductionMode", "Trade"},
    "Spezialisten": {"CallSpecialist", "CallScout"},
    "See": {"SetShipyardMode", "StartStopExpedition", "ExpeditionCommand", "StartStopExplorationExpedition"},
    "Diplomatie": {"SuggestPact", "AcceptPact", "CancelPact", "Surrender", "NotifyAlliesOfLocation"},
}
GROUP_OF = {t: g for g, ts in ACTION_GROUPS.items() for t in ts}
MICRO_GROUPS = ("Truppen", "Wirtschaft")


def fmt_min(gf):
    m = gf / GF_PER_MIN
    return f"{int(m // 60)}:{int(m % 60):02d} h" if m >= 60 else f"{m:.0f} min"


def dist(a, b):
    return math.hypot(a[0] - b[0], a[1] - b[1])


def group_actions(commands):
    """One player action may produce several commands (e.g. 5x SetTroopLimit, one per rank)."""
    actions = []
    seen = {}
    for c in commands:
        key = (c.player, c.gf, c.type, c.args.get("pt"))
        if c.type in ("SetTroopLimit", "SetInventorySetting") and key in seen:
            seen[key]["n"] += 1
            continue
        a = {"gf": c.gf, "player": c.player, "type": c.type, "args": c.args, "n": 1}
        seen[key] = a
        actions.append(a)
    return actions


class Ident:
    """A player as seen across all parts: same slot and same name (a slot taken over by an AI is a new identity)."""

    def __init__(self, iid, p):
        self.slot, self.id = p.slot, iid
        self.name, self.nation, self.team, self.is_ai = p.name, p.nation, p.team, p.is_ai
        self.ai_desc = f"{p.ai_type} / {p.ai_level}" if p.is_ai else ""
        self.spans = []  # [(start_gf, end_gf)] in which this identity controlled the slot

    def active_at(self, gf):
        return any(a <= gf <= b for a, b in self.spans)


def merge_replays(replays):
    """Combine replays of one game (e.g. original + continuations from savegames) into one command stream."""
    rps = sorted(replays, key=lambda r: r.start_gf)
    base = rps[0]
    warnings = []
    for prev, nxt in zip(rps, rps[1:]):
        if nxt.map_name != base.map_name or len(nxt.used_players()) != len(base.used_players()):
            raise ValueError(f"{os.path.basename(nxt.path)} gehoert nicht zur selben Partie "
                             f"(Karte {nxt.map_name!r} / {len(nxt.used_players())} Spieler)")
        if nxt.map_type != "Savegame":
            raise ValueError(f"{os.path.basename(nxt.path)} startet nicht aus einem Spielstand - "
                             f"kann nicht an {os.path.basename(prev.path)} anschliessen")
        if nxt.start_gf > prev.last_gf + 1200:  # up to a minute is normal between saving and leaving
            warnings.append(f"Luecke: {os.path.basename(prev.path)} endet bei {fmt_min(prev.last_gf)}, "
                            f"{os.path.basename(nxt.path)} beginnt erst bei {fmt_min(nxt.start_gf)}")
        if nxt.start_gf < prev.start_gf + (prev.last_gf - prev.start_gf) // 2:
            warnings.append(f"{os.path.basename(nxt.path)} setzt frueh in {os.path.basename(prev.path)} ein "
                            f"(Spielstand bei {fmt_min(nxt.start_gf)}) - spaetere Befehle aus dem ersten Teil werden verworfen")

    idents, key2id = [], {}
    commands, chats, segments = [], [], []
    for i, rp in enumerate(rps):
        seg_end = min(rp.last_gf, rps[i + 1].start_gf) if i + 1 < len(rps) else rp.last_gf
        slot2id = {}
        for p in rp.used_players():
            key = (p.slot, p.name, p.is_ai)
            if key not in key2id:
                key2id[key] = len(idents)
                idents.append(Ident(len(idents), p))
            ident = idents[key2id[key]]
            if ident.spans and ident.spans[-1][1] >= rp.start_gf:  # continues seamlessly
                ident.spans[-1] = (ident.spans[-1][0], seg_end)
            else:
                ident.spans.append((rp.start_gf, seg_end))
            slot2id[p.slot] = ident.id
        # Commands after the next part's savegame point never became part of the continued game
        dropped = 0
        for c in rp.commands:
            if c.gf > seg_end or c.player not in slot2id:
                dropped += 1
                continue
            commands.append(type(c)(c.gf, slot2id[c.player], c.type, c.args))
        for c in rp.chats:
            if c.gf <= seg_end:
                chats.append(type(c)(c.gf, slot2id.get(c.player, c.player), c.dest, c.msg))
        segments.append({"file": os.path.basename(rp.path), "start_gf": rp.start_gf, "end_gf": seg_end,
                         "last_gf": rp.last_gf, "map_type": rp.map_type, "dropped": dropped,
                         "saved": rp.save_time.isoformat() if rp.save_time else None,
                         "players": {p.slot: p.name for p in rp.used_players()},
                         "parse_errors": len(rp.parse_errors)})
    # Slot ownership changes worth mentioning
    for slot in sorted({i.slot for i in idents}):
        owners = [i for i in idents if i.slot == slot]
        if len(owners) > 1:
            warnings.append(f"Slot {slot}: " + " -> ".join(
                f"{o.name}{' (KI)' if o.is_ai and 'KI' not in o.name else ''} ab {fmt_min(o.spans[0][0])}" for o in owners))
    return {"base": base, "replays": rps, "idents": idents, "commands": commands, "chats": chats,
            "segments": segments, "start": rps[0].start_gf, "end": segments[-1]["end_gf"], "warnings": warnings}


def analyse(replays, sims=None):
    """replays: one or more parts of a game. sims: optional {replay path: replay-stats output}."""
    if not isinstance(replays, (list, tuple)):
        replays = [replays]
    game = merge_replays(replays)
    rp = game["base"]
    start, end = game["start"], game["end"]
    dur_min = (end - start) / GF_PER_MIN
    players = game["idents"]
    ident_by_id = {p.id: p for p in players}
    team_of = {p.id: p.team for p in players}

    def ident_of_slot(slot, gf):
        cands = [p for p in players if p.slot == slot]
        return next((p.id for p in cands if p.active_at(gf)), cands[-1].id if cands else None)

    actions = group_actions(game["commands"])

    # Simulation data (production, territory, geography, exact attack targets)
    sim = None
    if sims:
        sim = simmod.build(game, [sims.get(r.path) for r in game["replays"]], ident_of_slot)
    exact_targets = {}
    if sim:
        for at in sim["attacks"]:
            exact_targets[(at["gf"], at["slot"], tuple(at["pt"]))] = at["owner_slot"]
    by_player = defaultdict(list)
    for a in actions:
        by_player[a["player"]].append(a)

    # Building sites placed during the replay -> owner lookup for attack targets
    sites = defaultdict(list)  # pt -> [(gf, player, building)]
    for a in actions:
        if a["type"] == "SetBuildingsite":
            sites[a["args"]["pt"]].append((a["gf"], a["player"], a["args"]["building"]))
    military_sites = [(pt, gf, pl, b) for pt, lst in sites.items() for gf, pl, b in lst if b in MILITARY_BLD]
    all_pts = [pt for pt in sites] + [a["args"]["pt"] for a in actions if "pt" in a["args"]]
    map_w = max((p[0] for p in all_pts), default=0) + 1
    map_h = max((p[1] for p in all_pts), default=0) + 1

    def target_owner(attacker, pt, gf):
        """Best guess who owns the attacked building, from building sites seen in the replays.
        Ownership follows the slot: a site set by a player who left belongs to whoever took over the slot."""
        a_slot = ident_by_id[attacker].slot
        for sgf, pl, b in sites.get(pt, []):
            if ident_by_id[pl].slot != a_slot and sgf <= gf:
                return ident_of_slot(ident_by_id[pl].slot, gf), "exakt"
        best, bd = None, 9.0
        for spt, sgf, pl, b in military_sites:
            if ident_by_id[pl].slot == a_slot or team_of.get(pl) == team_of.get(attacker) and team_of.get(pl):
                continue
            d = dist(spt, pt)
            if d < bd:
                best, bd = pl, d
        if best is None:
            return None, None
        return ident_of_slot(ident_by_id[best].slot, gf), "naehe"

    n_buckets = max(1, math.ceil(dur_min / BUCKET_MIN))
    result_players = []
    all_attacks = []
    for p in players:
        acts = by_player.get(p.id, [])
        p_min = sum(b - a for a, b in p.spans) / GF_PER_MIN
        active_buckets = [any(a < start + (i + 1) * BUCKET_MIN * GF_PER_MIN and b > start + i * BUCKET_MIN * GF_PER_MIN
                              for a, b in p.spans) for i in range(n_buckets)]
        cnt = Counter(a["type"] for a in acts)
        groups = Counter(GROUP_OF.get(a["type"], "Sonstiges") for a in acts)
        timeline = [0] * n_buckets
        for a in acts:
            b = min(n_buckets - 1, int((a["gf"] - start) / GF_PER_MIN // BUCKET_MIN))
            timeline[b] += 1
        first = acts[0]["gf"] if acts else None
        last = acts[-1]["gf"] if acts else None

        # Idle gaps inside the spans this player controlled (span start/end count as marks)
        gaps = []
        for s0, s1 in p.spans:
            marks = [s0] + [a["gf"] for a in acts if s0 <= a["gf"] <= s1] + [s1]
            gaps += [(marks[i + 1] - marks[i], marks[i]) for i in range(len(marks) - 1)]
        gaps.sort(reverse=True)
        idle = [{"from": g0, "len_min": round(g / GF_PER_MIN, 1)} for g, g0 in gaps if g >= 5 * GF_PER_MIN]

        # Buildings
        built = [a for a in acts if a["type"] == "SetBuildingsite"]
        bld_types = Counter(a["args"]["building"] for a in built)
        cats = Counter(CAT_OF.get(a["args"]["building"], "Sonstiges") for a in built)
        own_sites = {a["args"]["pt"]: a["gf"] for a in built}
        destroyed = [a for a in acts if a["type"] == "DestroyBuilding"]
        destroyed_new = [a for a in destroyed if a["args"]["pt"] in own_sites and own_sites[a["args"]["pt"]] <= a["gf"]]
        quick_cancel = [a for a in destroyed_new if a["gf"] - own_sites[a["args"]["pt"]] < 3 * GF_PER_MIN]
        site_bld = {a["args"]["pt"]: a["args"]["building"] for a in built}
        destroyed_mil = sum(1 for a in destroyed_new if site_bld[a["args"]["pt"]] in MILITARY_BLD)
        first_bld = {}
        for a in built:
            first_bld.setdefault(a["args"]["building"], a["gf"])

        # Roads
        roads = [a for a in acts if a["type"] == "BuildRoad"]
        road_len = sum(len(a["args"]["route"]) for a in roads)
        boat_roads = sum(1 for a in roads if a["args"]["boat"])

        # Attacks
        attacks = []
        for a in acts:
            if a["type"] in ("Attack", "SeaAttack"):
                key = (a["gf"], p.slot, tuple(a["args"]["pt"]))
                if key in exact_targets:
                    o = exact_targets[key]
                    owner, how = (ident_of_slot(o, a["gf"]) if o is not None else None), "simuliert"
                else:
                    owner, how = target_owner(p.id, a["args"]["pt"], a["gf"])
                at = {"gf": a["gf"], "pt": a["args"]["pt"], "soldiers": a["args"]["soldiers"],
                      "strong": a["args"]["strong"], "sea": a["type"] == "SeaAttack", "target": owner,
                      "target_how": how, "player": p.id}
                attacks.append(at)
                all_attacks.append(at)
        soldiers = [x["soldiers"] for x in attacks]
        targets = Counter(x["target"] for x in attacks if x["target"] is not None)
        # one wave = attacks with at most 90 s between them; repeated clicks on one target inside a wave
        # just send more soldiers, so persistence is measured in separate waves per target
        # attack waves: attacks within 90 s of each other
        waves = []
        for x in attacks:
            if waves and x["gf"] - waves[-1][-1]["gf"] <= 90 * 1000 // GF_MS:
                waves[-1].append(x)
            else:
                waves.append([x])
        wave_targets = Counter()
        for w in waves:
            for pt in {x["pt"] for x in w}:
                wave_targets[pt] += 1
        biggest = max(waves, key=lambda w: sum(x["soldiers"] for x in w), default=[])

        # Settings / micro
        coins = [a for a in acts if a["type"] == "SetCoinsAllowed"]
        mil_changes = [a["args"]["data"] for a in acts if a["type"] == "ChangeMilitary"]
        tools = [a for a in acts if a["type"] == "ChangeTools"]
        tools_ordered = Counter()
        for a in tools:
            for i, o in enumerate(a["args"]["orders"]):
                if o > 0:
                    tools_ordered[i] += o
        specialists = Counter(a["args"]["job"] for a in acts if a["type"] == "CallSpecialist")
        chats = [c for c in game["chats"] if c.player == p.id]

        result_players.append({
            "slot": p.id, "game_slot": p.slot, "color": p.slot, "name": p.name, "nation": p.nation,
            "team": p.team, "ai": p.is_ai, "ai_desc": p.ai_desc,
            "spans": p.spans, "active_min": round(p_min, 1), "end_of_control": p.spans[-1][1],
            "commands": sum(a["n"] for a in acts), "actions": len(acts),
            "apm": round(len(acts) / p_min, 2) if p_min else 0,
            "first_gf": first, "last_gf": last,
            "timeline": timeline, "active_buckets": active_buckets, "groups": dict(groups), "types": dict(cnt),
            "idle": idle[:5], "idle_total_min": round(sum(i["len_min"] for i in idle), 1),
            "buildings": len(built), "bld_types": dict(bld_types.most_common()), "bld_cats": dict(cats),
            "first_bld": first_bld, "sites": [(a["args"]["pt"], a["args"]["building"], a["gf"]) for a in built],
            "destroyed": len(destroyed), "destroyed_new": len(destroyed_new), "quick_cancel": len(quick_cancel),
            "roads": len(roads), "road_len": road_len, "boat_roads": boat_roads,
            "road_destroy": cnt["DestroyRoad"] + cnt["DestroyFlag"], "road_upgrades": cnt["UpgradeRoad"],
            "attacks": attacks, "attack_count": len(attacks),
            "soldiers_sent": sum(soldiers), "avg_soldiers": round(sum(soldiers) / len(soldiers), 1) if soldiers else 0,
            "small_attacks": sum(1 for s in soldiers if s <= 2),
            "weak_attacks": sum(1 for x in attacks if not x["strong"]),
            "targets": {str(k): v for k, v in targets.items()},
            "top_target_pt": wave_targets.most_common(1)[0] if wave_targets else None,
            "waves": len(waves), "max_wave": len(biggest),
            "max_wave_soldiers": sum(x["soldiers"] for x in biggest),
            "max_wave_targets": len({x["pt"] for x in biggest}),
            "max_wave_gf": biggest[0]["gf"] if biggest else None,
            "max_wave_min": round((biggest[-1]["gf"] - biggest[0]["gf"]) / GF_PER_MIN, 1) if biggest else 0,
            "first_attack_gf": attacks[0]["gf"] if attacks else None,
            "destroyed_mil": destroyed_mil, "destroyed_unknown": len(destroyed) - len(destroyed_new),
            "coins_on": sum(1 for a in coins if a["args"]["enabled"]),
            "coins_off": sum(1 for a in coins if not a["args"]["enabled"]),
            "military_settings": mil_changes[-1] if mil_changes else None,
            "military_changes": len(mil_changes),
            "tool_changes": len(tools), "tools_ordered": sum(tools_ordered.values()),
            "specialists": dict(specialists),
            "troop_limit_actions": cnt["SetTroopLimit"], "reserve_actions": cnt["ChangeReserve"],
            "inventory_actions": cnt["SetInventorySetting"] + cnt["SetAllInventorySettings"],
            "production_toggles": cnt["SetProductionEnabled"],
            "sea_actions": groups["See"], "trades": cnt["Trade"],
            "surrender": next((a["gf"] for a in acts if a["type"] == "Surrender"), None),
            "chats": [{"gf": c.gf, "dest": c.dest, "msg": c.msg} for c in chats],
        })

    # Coordinated attacks: same target area by allies within 3 minutes
    for pr in result_players:
        coord = 0
        for x in pr["attacks"]:
            for y in all_attacks:
                if y["player"] != pr["slot"] and team_of.get(y["player"]) == pr["team"] and pr["team"] \
                        and abs(y["gf"] - x["gf"]) <= 3 * GF_PER_MIN and dist(x["pt"], y["pt"]) <= 8:
                    coord += 1
                    break
        pr["coordinated_attacks"] = coord

    # Attacks received (by inferred target)
    for pr in result_players:
        pr["attacks_received"] = sum(1 for x in all_attacks if x["target"] == pr["slot"])

    if sim:
        for pr in result_players:
            pr["sim_totals"] = simmod.totals(sim, pr["slot"])
            pr["eff_totals"] = simmod.eff_totals(sim, pr["slot"])
            pr["logi_totals"] = simmod.logi_totals(sim, pr["slot"])
            pr["res_totals"] = simmod.res_totals(sim, pr["slot"])
            pr["jam_hotspots"] = simmod.jam_hotspots(sim, pr["slot"], 5)
    style_profile(result_players, sim)
    for pr in result_players:
        pr["hints"] = hints(pr, dur_min, start, end, result_players)
        if sim:
            pr["hints"] += simmod.sim_hints(pr, sim, result_players, fmt_min, start, GER_BLD)
    segs = game["segments"]
    data = {
        "file": segs[0]["file"] if len(segs) == 1 else f"{len(segs)} Replays", "files": [s["file"] for s in segs],
        "segments": segs, "warnings": game["warnings"],
        "map": rp.map_name, "map_type": segs[0]["map_type"], "version": rp.version,
        "revision": rp.revision, "saved": segs[0]["saved"],
        "start_gf": start, "end_gf": end, "duration_min": round(dur_min, 1), "bucket_min": BUCKET_MIN,
        "map_w": map_w, "map_h": map_h, "players": result_players, "categories": list(CATEGORIES) + ["Sonstiges"],
        "groups": list(ACTION_GROUPS), "ger_bld": GER_BLD,
        "chats": [{"gf": c.gf, "player": c.player, "dest": c.dest, "msg": c.msg} for c in game["chats"]],
        "parse_errors": sum(s["parse_errors"] for s in segs),
        "sim": sim,
    }
    insights.compute(data, by_player, all_attacks, fmt_min)
    return data


def style_profile(prs, sim=None):
    """Scores 0..100 relative to the other players in this game, per hour each player was in control."""
    raw = {}
    for pr in prs:
        hours = pr["active_min"] / 60 or 1
        mil = sum(pr["bld_cats"].get(c, 0) for c in ["Militaer"])
        econ = pr["buildings"] - mil
        raw[pr["slot"]] = {
            "Aktivitaet": pr["apm"],
            "Aggression": (pr["attack_count"] + pr["soldiers_sent"] / 4) / hours,
            "Expansion": mil / hours,
            "Wirtschaft": econ / hours,
            "Mikro": sum(pr["groups"].get(g, 0) for g in MICRO_GROUPS) / hours,
            "Produktion": (sum(v or 0 for k, v in pr.get("sim_totals", {}).items() if k.startswith("p_")) / hours)
            if sim else 0,
        }
    axes = ["Aktivitaet", "Aggression", "Expansion", "Wirtschaft", "Mikro"] + (["Produktion"] if sim else [])
    # Reference = strongest human (AIs issue far more commands and would squash everyone else); AIs capped at 100
    ref = [pr for pr in prs if not pr["ai"]] or prs
    for ax in axes:
        mx = max(raw[pr["slot"]][ax] for pr in ref) or 1
        for pr in prs:
            pr.setdefault("style", {})[ax] = min(100, round(100 * raw[pr["slot"]][ax] / mx))
    sea = sorted(pr["sea_actions"] for pr in ref)
    sea_median = sea[len(sea) // 2]
    for pr in prs:
        s = pr["style"]
        tags = []
        if s["Aktivitaet"] < 35:
            tags.append(("Passiv", "wenig Eingaben im Vergleich zu den anderen"))
        if s["Aggression"] >= 70:
            tags.append(("Aggressor", "greift oft und mit vielen Soldaten an"))
        if s["Expansion"] >= 85:
            tags.append(("Expander", "setzt die meisten Militärgebäude"))
        if s["Wirtschaft"] >= 85 and s["Aggression"] < 40:
            tags.append(("Wirtschaftler", "baut viel Wirtschaft, greift wenig an"))
        if s["Mikro"] >= 70:
            tags.append(("Mikro-Manager", "verstellt oft Truppen-/Wirtschaftseinstellungen"))
        if pr["attack_count"] <= 3 and pr["troop_limit_actions"] + pr["reserve_actions"] >= 20:
            tags.append(("Verteidiger", "kümmert sich um Besatzungen, greift kaum an"))
        if pr["sea_actions"] >= max(10, 2.5 * sea_median):
            tags.append(("Seefahrer", "deutlich mehr Expeditionen/Schiffsbefehle als die anderen"))
        if pr["coordinated_attacks"] >= max(5, pr["attack_count"] * 0.3):
            tags.append(("Teamplayer", "greift oft zusammen mit Verbündeten an"))
        if not tags:
            tags.append(("Allrounder", "kein Bereich sticht heraus"))
        pr["tags"] = [{"tag": t, "why": w} for t, w in tags]


def hints(pr, dur_min, start, end, prs):
    h = []

    def add(level, text):
        h.append({"level": level, "text": text})

    # Activity
    ctrl_end = pr["end_of_control"]
    if ctrl_end < end:
        add("info", f"Hat den Slot nur bis {fmt_min(ctrl_end)} gespielt, danach hat ein anderer Spieler/KI uebernommen.")
    if pr["last_gf"] is not None and ctrl_end - pr["last_gf"] > 10 * GF_PER_MIN:
        add("info", f"Letzte Aktion bei {fmt_min(pr['last_gf'])}, danach {fmt_min(ctrl_end - pr['last_gf'])} nichts mehr "
                    f"(ausgeschieden, aufgegeben oder Verbindung verloren?).")
    if pr["surrender"] is not None:
        add("info", f"Hat bei {fmt_min(pr['surrender'])} aufgegeben.")
    long_idle = [i for i in pr["idle"] if i["len_min"] >= 10 and i["from"] + i["len_min"] * GF_PER_MIN < ctrl_end - GF_PER_MIN]
    if long_idle:
        i = long_idle[0]
        add("warn", f"Längste Pause: {i['len_min']:.0f} min ohne Eingabe ab {fmt_min(i['from'])}. "
                    f"In solchen Phasen laufen Engpässe unbemerkt weiter.")

    # Attacks
    n = pr["attack_count"]
    if n >= 5 and pr["avg_soldiers"] <= 2.5:
        add("warn", f"{pr['small_attacks']} von {n} Angriffen mit nur 1-2 Soldaten (Schnitt {pr['avg_soldiers']}). "
                    f"Kleine Angriffe verpuffen gegen besetzte Gebäude; lieber bündeln.")
    if n >= 5 and pr["max_wave"] >= 5:
        add("good", f"Längste Angriffsserie (Abstand < 90 s) ab {fmt_min(pr['max_wave_gf'])}: {pr['max_wave']} Angriffsbefehle "
                    f"mit {pr['max_wave_soldiers']} Soldaten auf {pr['max_wave_targets']} Ziel(e) in "
                    f"{pr['max_wave_min']:.0f} min ({pr['waves']} Serien insgesamt).")
    if pr["top_target_pt"] and pr["top_target_pt"][1] >= 5:
        pt, c = pr["top_target_pt"]
        add("info", f"Zermürbung: Ziel {pt} in {c} getrennten Angriffsserien angegriffen. Fällt es nicht, "
                    f"fehlen Rang oder Anzahl - Ausbildung prüfen oder Ziel wechseln.")
    if n and pr["weak_attacks"] > n * 0.5:
        add("info", f"{pr['weak_attacks']} von {n} Angriffen mit 'schwachen Soldaten zuerst'.")
    if n == 0 and pr["attacks_received"] >= 10:
        add("warn", f"Wurde ca. {pr['attacks_received']}-mal angegriffen, hat selbst nie angegriffen. "
                    f"Gegenangriffe binden gegnerische Truppen.")
    if pr["coordinated_attacks"] >= 5:
        add("good", f"{pr['coordinated_attacks']} Angriffe zeitgleich mit Verbündeten auf dasselbe Gebiet.")

    # Building
    b = pr["buildings"]
    if b >= 10 and pr["destroyed_new"] / b > 0.3:
        econ = pr["destroyed_new"] - pr["destroyed_mil"]
        txt = (f"{pr['destroyed_new']} von {b} im Replay gesetzten Gebäuden wieder abgerissen "
               f"({pr['destroyed_mil']} Militär, {econ} Wirtschaft; {pr['quick_cancel']} innerhalb von 3 min).")
        if pr["destroyed_mil"] > econ:
            add("info", txt + " Vor allem Militär: typisch für Abriss im Hinterland, um Soldaten freizumachen.")
        else:
            add("warn", txt + " Viel Wirtschaft wieder abgerissen - Standortwahl oder Planung prüfen.")
    mil = pr["bld_cats"].get("Militaer", 0)
    if b >= 15 and mil / b > 0.6:
        add("info", f"{mil} von {b} Baustellen sind Militär - Fokus auf Land/Front, Wirtschaft kaum ausgebaut.")
    if b >= 15 and mil / b < 0.1 and n >= 10:
        add("info", "Kaum neue Militärgebäude, aber viele Angriffe: Front wird über Eroberungen verschoben.")
    if pr["bld_types"].get("Catapult"):
        add("info", f"{pr['bld_types']['Catapult']} Katapult(e) gebaut.")
    geos = pr["specialists"].get("Geologist", 0)
    if geos >= 10:
        add("info", f"{geos} Geologen gerufen - sucht aktiv nach Rohstoffen.")
    if pr["roads"] >= 20 and pr["road_destroy"] / pr["roads"] > 0.4:
        add("warn", f"{pr['road_destroy']} Straßen/Flaggen abgerissen bei {pr['roads']} gebauten - "
                    f"viel Umbau im Straßennetz.")

    # Military settings
    if pr["coins_on"] == 0 and pr["coins_off"] > 0:
        add("info", f"Münzen nur abgeschaltet ({pr['coins_off']}x), nie eingeschaltet.")
    elif pr["coins_on"] + pr["coins_off"] >= 10:
        add("info", f"Münzzufuhr {pr['coins_on'] + pr['coins_off']}x umgeschaltet - steuert Ausbildung gezielt.")
    if pr["military_settings"]:
        ms = pr["military_settings"]
        if ms[3] <= 1:
            add("warn", "Angreiferanzahl in den Militäreinstellungen sehr niedrig - Angriffe stellen wenig Soldaten bereit.")
        if ms[7] <= 2:
            add("warn", "Grenzbesatzung niedrig eingestellt - Grenze ist anfällig.")
    if pr["tools_ordered"] >= 10:
        add("good", f"{pr['tools_ordered']} Werkzeuge gezielt bestellt.")
    if pr["ai"] and pr["troop_limit_actions"] > 1000:
        add("info", f"KI setzt sehr häufig Truppenlimits ({pr['troop_limit_actions']} Aktionen) - "
                    f"verzerrt APM und Mikro-Wert.")
    if pr["chats"]:
        add("info", f"{len(pr['chats'])} Chatnachrichten.")
    return h


def render_html(data, template_path):
    tpl = open(template_path, encoding="utf-8").read()
    payload = json.dumps(data, ensure_ascii=False, default=list).replace("<", "\\u003c")  # nothing in it can end the script
    return tpl.replace("/*__DATA__*/null", payload)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("replays", nargs="+", help="Replay-Datei(en) oder Ordner; Teile einer Partie werden zusammengefasst, "
                    "mehrere Partien ergeben je einen Report")
    ap.add_argument("-o", "--out", help="HTML report path (default: next to the (first) replay)")
    ap.add_argument("--json", help="also write the metrics as JSON")
    ap.add_argument("--no-sim", action="store_true", help="keine Simulation (nur Befehlsauswertung)")
    ap.add_argument("--resim", action="store_true", help="Simulation neu rechnen statt Cache zu verwenden")
    ap.add_argument("--career", help="Spielerkarriere über alle Partien in diese HTML-Datei schreiben "
                    "(Standard bei mehreren Partien: spieler_karriere.html im Replay-Ordner)")
    ap.add_argument("--replay-stats", help="Pfad zu replay-stats.exe (sonst RTTR_REPLAY_STATS oder Standardpfad)")
    args = ap.parse_args()
    paths = []
    for p in args.replays:
        if os.path.isdir(p):
            paths += sorted(os.path.join(p, f) for f in os.listdir(p) if f.lower().endswith(".rpl"))
        else:
            paths.append(p)
    if not paths:
        ap.error("keine .rpl-Dateien gefunden")
    replays = [load_replay(p) for p in paths]
    games = group_games(replays)
    if args.out and len(games) > 1:
        ap.error(f"-o geht nur bei einer Partie, gefunden: {len(games)}")
    if len(games) > 1:
        print(f"{len(replays)} Replays, {len(games)} Partien:")
    results = [report_game(ap, args, parts) for parts in games]
    if len(results) > 1 or args.career:
        out = args.career or os.path.join(os.path.dirname(os.path.abspath(paths[0])), "spieler_karriere.html")
        here = os.path.dirname(os.path.abspath(__file__))
        people = career.write(results, out, os.path.join(here, "report_template.html"))
        print(f"Spielerkarriere ({len(people)} Spieler) -> {out}")


def group_games(replays):
    """Split replays into games: in recording order, a replay that starts from a savegame continues the
    previous game on the same map; any other replay starts a new game."""
    games = []
    for r in sorted(replays, key=lambda r: (r.save_time.timestamp() if r.save_time else 0, r.start_gf)):
        prev = games[-1][-1] if games else None
        if prev and r.map_type == "Savegame" and r.map_name == prev.map_name and r.start_gf >= prev.start_gf \
                and len(r.players) == len(prev.players):
            games[-1].append(r)
        else:
            games.append([r])
    return games


def report_game(ap, args, replays):
    try:
        sims = None
        if not args.no_sim:
            sims = {r.path: simmod.run_or_load(r.path, args.replay_stats, args.resim) for r in replays}
        data = analyse(replays, sims)
    except ValueError as e:
        ap.error(str(e))
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1, default=list)
    first = sorted(replays, key=lambda r: r.start_gf)[0].path
    out = args.out or os.path.splitext(first)[0] + ("_gesamt" if len(replays) > 1 else "") + ".html"
    here = os.path.dirname(os.path.abspath(__file__))
    with open(out, "w", encoding="utf-8") as f:
        f.write(render_html(data, os.path.join(here, "report_template.html")))
    print(f"{data['map']}: {data['duration_min']} min aus {len(data['segments'])} Replay(s), "
          f"{len(data['players'])} Spieler -> {out}")
    for sg in data["segments"]:
        print(f"  Teil {sg['file']}: {fmt_min(sg['start_gf'])} - {fmt_min(sg['end_gf'])}"
              + (f" ({sg['dropped']} Befehle nach dem Speicherpunkt verworfen)" if sg["dropped"] else ""))
    for w in data["warnings"]:
        print("  Hinweis:", w)
    for pr in data["players"]:
        tags = ", ".join(t["tag"] for t in pr["tags"])
        print(f"  {pr['name']:26} APM {pr['apm']:5.2f}  Bau {pr['buildings']:4}  Angriffe {pr['attack_count']:4}  [{tags}]")
    return data

if __name__ == "__main__":
    main()
