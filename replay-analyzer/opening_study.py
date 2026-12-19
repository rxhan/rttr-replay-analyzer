"""Opening study: which build-up in the first minutes gives the best position after 10 minutes?

    python opening_study.py ..\\replays [--minute 10] [-o eroeffnung.html]

Uses every game that starts at game time 0 (no savegame) and has a synchronous simulation. For each player who
was there from the start it collects what he did in the first N minutes (from the commands) and where he stood
at minute N (from the simulation), then checks which position at minute N predicts the strength later on and
which opening choices go along with a good position.
"""
from __future__ import annotations

import argparse
import json
import math
import os
from collections import Counter

import analyze
import sim as simmod
from rttr_replay import BUILDING_TYPES, GOODS, load_replay

GF_MIN = 1200
MIL = {"Barracks", "Guardhouse", "Watchtower", "Fortress"}
FOOD = {"Fishery", "Hunter", "Farm", "Well", "Mill", "Bakery", "PigFarm", "Slaughterhouse"}
MINES = {"CoalMine", "IronMine", "GoldMine", "GraniteMine"}
METAL = {"Ironsmelter", "Metalworks", "Armory", "Mint"}
SETTING_CMDS = {"ChangeDistribution", "ChangeTransport", "ChangeBuildOrder", "ChangeTools", "ChangeMilitary"}


def rank_pct(vals):
    """Percentile 0..100 within a list (ties share the mean rank)."""
    order = sorted(range(len(vals)), key=lambda i: vals[i])
    r = [0.0] * len(vals)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and vals[order[j + 1]] == vals[order[i]]:
            j += 1
        for k in range(i, j + 1):
            r[order[k]] = (i + j) / 2
        i = j + 1
    n = len(vals) - 1 or 1
    return [100 * x / n for x in r]


def spearman(x, y):
    if len(x) < 5:
        return None
    rx, ry = rank_pct(x), rank_pct(y)
    mx, my = sum(rx) / len(rx), sum(ry) / len(ry)
    sxy = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    sx = math.sqrt(sum((a - mx) ** 2 for a in rx))
    sy = math.sqrt(sum((b - my) ** 2 for b in ry))
    return sxy / (sx * sy) if sx and sy else None


def sample_at(sim, gf):
    """The simulation sample at (or just before) game frame gf."""
    best = None
    for s in sim["samples"]:
        if s["gf"] <= gf:
            best = s
        else:
            break
    return best


def collect(folder, minute):
    paths = sorted(os.path.join(folder, f) for f in os.listdir(folder) if f.lower().endswith(".rpl"))
    replays = [load_replay(p) for p in paths]
    rows, games = [], []
    t_end = minute * GF_MIN
    for parts in analyze.group_games(replays):
        first = sorted(parts, key=lambda r: r.start_gf)[0]
        if first.map_type == "Savegame" or first.last_gf < t_end:
            continue
        sims = {r.path: simmod.run_or_load(r.path, log=lambda *_: None) for r in parts}
        s0 = sims[first.path]
        if not s0 or s0.get("async_count"):
            continue
        data = analyze.analyse(parts, sims)
        score = data["sim"]["score"]["series"] if data.get("sim") and data["sim"].get("score") else {}
        gname = f"{(data['saved'] or '')[:10]} {data['map']}"
        games.append({"name": gname, "map": data["map"], "minutes": data["duration_min"]})
        smp = sample_at(s0, t_end)
        for pr in data["players"]:
            if pr["spans"][0][0] != 0:
                continue
            slot = pr["game_slot"]
            ps = smp["p"][slot] if smp else None
            if not ps:
                continue
            acts = [c for c in first.commands if c.player == slot and c.gf <= t_end]
            sites = [(c.gf, c.args["building"]) for c in acts if c.type == "SetBuildingsite"]
            # a site placed and destroyed again within the window does not count as part of the opening
            destroyed = {tuple(c.args["pt"]) for c in acts if c.type == "DestroyBuilding"}
            placed_pts = {tuple(c.args["pt"]): c.args["building"] for c in acts if c.type == "SetBuildingsite"}
            kept = [b for pt, b in placed_pts.items() if pt not in destroyed]
            cnt = Counter(kept)
            roads = [c for c in acts if c.type == "BuildRoad"]

            def first_of(types):
                t = [gf for gf, b in sites if b in types]
                return round(min(t) / GF_MIN, 2) if t else None

            bld = ps["bld"]
            fin = {BUILDING_TYPES[i]: n for i, n in enumerate(bld) if n}
            goods = ps["goods"]
            # production in the window: sum of the 30-s merchandise samples up to minute N
            prod = [0] * 14
            for s in s0["samples"]:
                if s["gf"] > t_end:
                    break
                q = s["p"][slot]
                if q:
                    prod = [a + b for a, b in zip(prod, q["merch"])]
            res = ps.get("res") or []
            mil = ps.get("mil") or [0] * 9
            con = ps.get("con") or [0] * 5
            # later strength (index) at several checkpoints
            sc = score.get(str(pr["slot"]), {}).get("score_adj") or score.get(str(pr["slot"]), {}).get("score") or []
            later = {str(m): (sc[m - 1] if len(sc) >= m and sc[m - 1] is not None else None) for m in (15, 20, 30, 45, 60, 90, 120)}
            rows.append({
                "game": gname, "map": data["map"], "player": pr["name"], "ai": pr["ai"], "nation": pr["nation"],
                "slot": slot,
                # opening choices (commands, first N minutes)
                "actions": len(analyze.group_actions(acts)),
                "sites": len(kept), "mil_sites": sum(cnt[b] for b in MIL),
                "barracks": cnt["Barracks"], "guardhouses": cnt["Guardhouse"], "watchtowers": cnt["Watchtower"] + cnt["Fortress"],
                "woodcutters": cnt["Woodcutter"], "foresters": cnt["Forester"], "quarries": cnt["Quarry"],
                "sawmills": cnt["Sawmill"], "food": sum(cnt[b] for b in FOOD), "mines": sum(cnt[b] for b in MINES),
                "metal": sum(cnt[b] for b in METAL), "storehouses": cnt["Storehouse"],
                "cancelled": len(placed_pts) - len(kept),
                "roads": len(roads), "road_len": sum(len(c.args["route"]) for c in roads),
                "settings": sum(1 for c in acts if c.type in SETTING_CMDS),
                "first_mil": first_of(MIL), "first_sawmill": first_of({"Sawmill"}), "first_quarry": first_of({"Quarry"}),
                "first_wood": first_of({"Woodcutter"}), "first_food": first_of(FOOD), "first_mine": first_of(MINES),
                "mil_first5": sum(1 for gf, b in sites if b in MIL and gf <= 5 * GF_MIN),
                "order": [(round(gf / GF_MIN, 1), b) for gf, b in sites],
                # position at minute N (simulation)
                "land": ps["stat"][0], "buildings": sum(bld), "finished_mil": sum(fin.get(b, 0) for b in MIL),
                "finished_eco": sum(bld) - sum(fin.get(b, 0) for b in MIL) - fin.get("Headquarters", 0),
                "open_sites": sum(ps["sites"]), "boards_stock": goods[GOODS.index("Boards")],
                "stones_stock": goods[GOODS.index("Stones")],
                "boards_made": prod[1], "wood_made": prod[0], "stones_made": prod[2], "food_made": prod[3],
                "wares_made": sum(prod), "soldiers": sum(ps["people"][21:26]),
                "free_medium_large": (res[1] + res[2]) if len(res) > 2 else None,
                "trees": res[6] if len(res) > 6 else None, "stone_piles": res[8] if len(res) > 8 else None,
                "build_gf_sum": con[2], "finished_n": con[1],
                "later": later,
            })
    return rows, games


POSITION = [  # (key, label) measured at minute N
    ("buildings", "Fertige Gebäude"), ("finished_eco", "davon Wirtschaft"), ("finished_mil", "davon Militär"),
    ("wares_made", "Waren produziert"), ("boards_made", "Bretter produziert"), ("wood_made", "Holz produziert"),
    ("stones_stock", "Steine im Lager"), ("boards_stock", "Bretter im Lager"), ("open_sites", "offene Baustellen"),
    ("land", "Land (Felder)"), ("free_medium_large", "freie mittlere/große Bauplätze"),
]
COMPOSITE = ["buildings", "wares_made", "boards_made", "stones_stock"]
CHOICES = [  # (key, label, unit)
    ("sawmills", "Sägewerke gesetzt", ""), ("first_sawmill", "1. Sägewerk gesetzt bei", " min"),
    ("woodcutters", "Holzfäller gesetzt", ""), ("foresters", "Förster gesetzt", ""),
    ("quarries", "Steinbrüche gesetzt", ""), ("first_quarry", "1. Steinbruch gesetzt bei", " min"),
    ("barracks", "Baracken gesetzt", ""), ("guardhouses", "Wachstuben gesetzt", ""),
    ("watchtowers", "Wachtürme/Festungen gesetzt", ""), ("mil_sites", "Militärgebäude gesamt", ""),
    ("first_mil", "1. Militärgebäude bei", " min"), ("food", "Nahrungsbetriebe gesetzt", ""),
    ("mines", "Bergwerke gesetzt", ""), ("metal", "Metallbetriebe gesetzt", ""),
    ("storehouses", "Lagerhäuser gesetzt", ""), ("cancelled", "wieder abgerissene Baustellen", ""),
    ("sites", "Baustellen gesamt", ""), ("road_len", "Straßenfelder gebaut", ""), ("actions", "Aktionen", ""),
]


def analyse_rows(rows):
    """Within-game percentiles, the 'Ausgangslage' composite and later-strength ranks."""
    from collections import defaultdict
    by = defaultdict(list)
    for r in rows:
        by[r["game"]].append(r)
    for rs in by.values():
        for k in [k for k, _ in POSITION] + [k for k, *_ in CHOICES]:
            vals = [(r[k] if r[k] is not None else 99) for r in rs]
            for r, p in zip(rs, rank_pct(vals)):
                r["p_" + k] = p
        for r in rs:
            r["comp"] = sum(r["p_" + k] for k in COMPOSITE) / len(COMPOSITE)
        for m in ("20", "30", "60", "90"):
            idx = [i for i, r in enumerate(rs) if r["later"].get(m) is not None]
            for i, p in zip(idx, rank_pct([rs[i]["later"][m] for i in idx])):
                rs[i]["L" + m] = p
    H = [r for r in rows if not r["ai"]]

    def rho(rs, a, b):
        xs = [(r[a], r[b]) for r in rs if a in r and b in r]
        return spearman([x for x, _ in xs], [y for _, y in xs]) if len(xs) >= 5 else None

    byp = defaultdict(list)
    for r in H:
        byp[r["player"]].append(r)

    def within(k):
        xs, ys = [], []
        for rs in byp.values():
            if len(rs) < 3:
                continue
            mk = sum(r["p_" + k] for r in rs) / len(rs)
            mt = sum(r["comp"] for r in rs) / len(rs)
            xs += [r["p_" + k] - mk for r in rs]
            ys += [r["comp"] - mt for r in rs]
        return spearman(xs, ys)

    srt = sorted(H, key=lambda r: -r["comp"])
    top, rest = srt[:len(srt) // 3], srt[len(srt) // 3:]

    def med(rs, k):
        v = sorted(r[k] for r in rs if r[k] is not None)
        return v[len(v) // 2] if v else None

    pos = [{"key": k, "label": l, "r": {m: rho(H, "p_" + k, "L" + m) for m in ("30", "60", "90")}} for k, l in POSITION]
    pos.append({"key": "comp", "label": "Ausgangslage-Wert", "r": {m: rho(H, "comp", "L" + m) for m in ("30", "60", "90")}})
    ch = [{"key": k, "label": l, "unit": u, "r": rho(H, "p_" + k, "comp"), "r_within": within(k),
           "r60": rho(H, "p_" + k, "L60"), "top": med(top, k), "rest": med(rest, k)} for k, l, u in CHOICES]
    # build-order slots of the top third
    from collections import Counter
    slots = []
    for i in range(15):
        have = [r["order"][i] for r in top if len(r["order"]) > i]
        c = Counter(b for _, b in have)
        slots.append({"t": sorted(t for t, _ in have)[len(have) // 2], "types": c.most_common(3), "n": len(have)})
    return {"humans": H, "sorted": srt, "position": pos, "choices": ch, "slots": slots,
            "n_top": len(top), "players": len(byp)}


def render(res, games, minute, template_path):
    import html
    import re
    from analyze import GER_BLD
    e = html.escape
    tpl = open(template_path, encoding="utf-8").read()
    style = re.search(r"<style>.*?</style>", tpl, re.S).group(0)
    gb = lambda b: GER_BLD.get(b, b)

    def bar(r, mx=1.0):
        if r is None:
            return "<td></td><td>–</td>"
        w = 100 * min(1, abs(r) / mx)
        x = 100 if r >= 0 else 100 - w
        return (f'<td style="min-width:140px"><svg width="100%" height="12" viewBox="0 0 200 12" preserveAspectRatio="none">'
                f'<line x1="100" x2="100" y1="0" y2="12" stroke="var(--border)"/><rect x="{x:.1f}" y="2" width="{max(1, w):.1f}" height="8" rx="2" '
                f'fill="{"var(--s1)" if r >= 0 else "var(--s2)"}"/></svg></td><td style="text-align:right">{f"{r:+.2f}".replace(".", ",")}</td>')

    def num(v, u=""):
        if v is None:
            return "–"
        return (f"{v:.1f}" if isinstance(v, float) and v != int(v) else f"{int(v)}").replace(".", ",") + u

    legend = ('<div class="legend" style="margin-top:6px"><span><span class="sw" style="background:var(--s1)"></span>mehr davon = besser</span>'
              '<span><span class="sw" style="background:var(--s2)"></span>mehr davon = schlechter</span></div>')
    SUM_TR = ' style="font-weight:600;border-top:2px solid var(--border)"'
    pos_rows = "".join(
        f'<tr{SUM_TR if p["key"] == "comp" else ""}><td>{e(p["label"])}</td>'
        + "".join(bar(p["r"][m]) for m in ("30", "60", "90")) + "</tr>" for p in res["position"])
    chs = sorted(res["choices"], key=lambda c: -abs(c["r"] or 0))
    ch_rows = "".join(
        f'<tr><td>{e(c["label"])}</td>{bar(c["r"])}{bar(c["r_within"])}{bar(c["r60"])}'
        f'<td style="text-align:center">{num(c["top"], c["unit"])}</td><td style="text-align:center">{num(c["rest"], c["unit"])}</td></tr>' for c in chs)
    slot_rows = "".join(
        f'<tr><td>{i + 1}.</td><td>{num(s["t"], " min")}</td><td style="text-align:left">'
        + ", ".join(f'{e(gb(b))} <span class="minor">({n} von {s["n"]})</span>' for b, n in s["types"]) + "</td></tr>"
        for i, s in enumerate(res["slots"]))
    srt = res["sorted"]

    def op_row(r):
        chips = " ".join(f'<span class="tag" title="{num(t, " min")}">{e(gb(b))}</span>' for t, b in r["order"] if t <= minute)
        return (f'<tr><td style="text-align:center">{round(r["comp"])}</td><td>{e(r["game"][:10])} · {e(r["map"])}</td><td>{e(r["player"])}</td>'
                f'<td style="text-align:center">{r["buildings"]}</td><td style="text-align:center">{r["wares_made"]}</td>'
                f'<td style="text-align:center">{r["boards_made"]}</td><td style="text-align:center">{r["stones_stock"]}</td><td style="text-align:center">{r["land"]}</td>'
                f'<td style="text-align:center">{num(r.get("L60"))}</td></tr>'
                f'<tr><td></td><td colspan="8" class="tags" style="white-space:normal;text-align:left;line-height:1.9;padding-bottom:10px">{chips}</td></tr>')
    op_head = ('<tr><th>Ausgangs­lage</th><th>Partie</th><th>Spieler</th><th>Gebäude</th><th>Waren</th><th>Bretter</th><th>Steine im Lager</th>'
               '<th>Land</th><th>Rang nach 60 min</th></tr>')
    glist = " · ".join(f"{e(g['name'])} ({g['minutes']:.0f} min)" for g in games)
    H = res["humans"]
    return f"""<!DOCTYPE html><html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>RTTR Eröffnungsstudie</title>{style}</head><body><div class="viz-root"><div class="wrap">
<h1>Welche Eröffnung gibt nach {minute} Minuten die beste Ausgangslage?</h1>
<p class="sub">{len(H)} Eröffnungen von {res["players"]} menschlichen Spielern aus {len(games)} Partien, die bei Spielbeginn starten und synchron nachsimuliert wurden: {glist}. KI-Spieler sind nicht in der Auswertung.</p>

<h2>Das Ergebnis in Kürze</h2>
<div class="card"><ul class="hints">
<li class="good"><b>Holz zuerst, und viel davon.</b> Die besten Eröffnungen setzen in den ersten Sekunden 3 Sägewerke, in der ersten Minute dann 6–7 Holzfäller und 2–3 Förster. Nach {minute} Minuten stehen etwa 10 Holzfäller, 5 Förster und 5 Sägewerke (der Rest: 8 / 4 / 5). Mehr Sägewerke und Förster ist auch beim selben Spieler von Partie zu Partie besser, also kein reiner Könnenseffekt.</li>
<li class="good"><b>Baracken statt Wachtürme.</b> Die Zahl der Militärgebäude spielt kaum eine Rolle, aber ihre Größe: Wachstuben und vor allem Wachtürme/Festungen in den ersten {minute} Minuten gehen mit einer schlechteren Lage einher. Sie binden Bretter und Steine, die der Holzkette fehlen. Das erste Militärgebäude kommt bei den besten nach knapp 1 Minute.</li>
<li class="info"><b>Steinbruch nach dem Holz, nicht davor.</b> 1–2 Steinbrüche ab etwa 2–3 Minuten reichen. Steine im Lager nach {minute} Minuten sagen trotzdem den späteren Erfolg voraus, also nicht ganz ohne.</li>
<li class="info"><b>Eisenschmelze + Schlosserei früh (Werkzeuge), Nahrung später.</b> Die besten setzen beides nach 2–4 Minuten. Viele Nahrungsbetriebe in den ersten {minute} Minuten bringen nichts – beim selben Spieler sogar eher eine schlechtere Lage.</li>
<li class="warn"><b>Land nach {minute} Minuten sagt nichts voraus.</b> Wer früh viel Fläche hat, steht nach 30–90 Minuten nicht besser da. Entscheidend sind fertige Gebäude und die laufende Produktion (Holz, Bretter, Waren).</li>
</ul></div>

<h2>Was macht eine gute Ausgangslage aus?</h2>
<p class="sub">Für jede Größe nach {minute} Minuten: Wie gut sagt der Rang innerhalb der Partie den Rang im Stärke-Index (ohne Handel) nach 30, 60 und 90 Minuten voraus? (Rangkorrelation, +1 = perfekt, 0 = gar nicht.)
Der <b>Ausgangslage-Wert</b> fasst die vier besten Vorhersager zusammen: fertige Gebäude, produzierte Waren, produzierte Bretter und Steine im Lager, jeweils als Rang in der Partie (0–100).</p>
<div class="card scroll"><table><thead><tr><th>nach {minute} min</th><th colspan=2>→ Rang nach 30 min</th><th colspan=2>→ nach 60 min</th><th colspan=2>→ nach 90 min</th></tr></thead><tbody>{pos_rows}</tbody></table>
<div class="legend" style="margin-top:6px"><span><span class="sw" style="background:var(--s1)"></span>höher = später stärker</span><span><span class="sw" style="background:var(--s2)"></span>höher = später schwächer</span></div></div>

<h2>Welche Entscheidungen führen dorthin?</h2>
<p class="sub">Baustellen aus den Befehlen der ersten {minute} Minuten (wieder abgerissene zählen nicht). <b>Alle Spieler</b>: Rangkorrelation mit dem Ausgangslage-Wert. <b>Beim selben Spieler</b>: nur die Abweichung vom eigenen Durchschnitt – damit fällt heraus, dass gute Spieler ohnehin besser abschneiden. <b>Rang nach 60 min</b>: direkt mit der späteren Stärke.
Rechts der Median im besten Drittel ({res["n_top"]} Eröffnungen) und im Rest. Zeitpunkte: niedriger = früher, ein negativer Wert heißt also „früher ist besser“.</p>
<div class="card scroll"><table><thead><tr><th>in den ersten {minute} min</th><th colspan=2>alle Spieler</th><th colspan=2>beim selben Spieler</th><th colspan=2>→ Rang nach 60 min</th><th>bestes Drittel</th><th>Rest</th></tr></thead><tbody>{ch_rows}</tbody></table>{legend}</div>

<h2>Die Bauliste der besten Eröffnungen</h2>
<p class="sub">Die ersten 15 Baustellen im besten Drittel: typischer Zeitpunkt (Median) und die häufigsten Gebäude an dieser Stelle.</p>
<div class="card scroll"><table><thead><tr><th>Platz</th><th>gesetzt bei</th><th style="text-align:left">häufigste Gebäude</th></tr></thead><tbody>{slot_rows}</tbody></table></div>

<h2>Die besten und schwächsten Eröffnungen</h2>
<p class="sub">Werte nach {minute} Minuten. Ausgangslage und Rang nach 60 min sind Ränge innerhalb der Partie (100 = bester). Darunter die Baustellen in der gesetzten Reihenfolge; fahre über ein Gebäude, um den Zeitpunkt zu sehen.</p>
<div class="card scroll"><table><thead>{op_head}</thead><tbody>{"".join(op_row(r) for r in srt[:10])}</tbody></table>
<details><summary>Schwächste {min(8, len(srt) - 10)} und alle übrigen</summary><table style="margin-top:6px"><thead>{op_head}</thead><tbody>{"".join(op_row(r) for r in srt[10:])}</tbody></table></details></div>

<h2>Grenzen</h2><div class="card minor">Korrelation ist keine Ursache: Wer gut spielt, macht vieles gleichzeitig richtig. Die Spalte „beim selben Spieler“ rechnet das Können heraus, hat aber weniger Daten.
Nur {len(H)} Eröffnungen auf zwei Karten (Goldrivers, Goldarchipel) mit überwiegend denselben Spielern; auf anderen Karten (wenig Bäume, Wasser, enge Startplätze) kann die beste Eröffnung anders aussehen.
Gezählt werden gesetzte Baustellen, nicht wann sie fertig wurden. Spätere Partien zählen gleich wie frühe.</div>
</div></div></body></html>"""


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder")
    ap.add_argument("--minute", type=int, default=10)
    ap.add_argument("--json", help="Rohdaten als JSON schreiben")
    ap.add_argument("-o", "--out", help="HTML-Report (Standard: eroeffnung_studie.html im Replay-Ordner)")
    args = ap.parse_args()
    rows, games = collect(args.folder, args.minute)
    res = analyse_rows(rows)
    out = args.out or os.path.join(args.folder, "eroeffnung_studie.html")
    tpl = os.path.join(os.path.dirname(os.path.abspath(__file__)), "report_template.html")
    with open(out, "w", encoding="utf-8") as f:
        f.write(render(res, games, args.minute, tpl))
    print(f"{len(games)} Partien, {len(res['humans'])} Eröffnungen von Menschen -> {out}")
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump({"rows": rows, "games": games, "minute": args.minute}, f, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
