"""Strategy simulator: plays different openings on the real maps and start positions and compares them.

    python opening_sim.py ..\\replays --replays a.rpl b.rpl [--minutes 20] [--jobs 6] [-o eroeffnung_simulation.html]

Every strategy is a build order. The headless game (opening-sim, see README, path in RTTR_OPENING_SIM) loads map,
seed and settings from a replay that starts at game time 0, lets one player build the list at a human pace and
leaves all other players idle. Each strategy runs on every start position of the chosen replays; the results
are compared with the reference strategy (the typical opening of the best third, see eroeffnung_studie.html).
"""
from __future__ import annotations

import argparse
import html
import json
import os
import re
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor

from rttr_replay import BUILDING_TYPES, GOODS, load_replay

EXE = os.environ.get("RTTR_OPENING_SIM") or r"C:\RTTR\s25client-replay\build\opening-sim.exe"
DLL_PATH = r"C:\msys64\ucrt64\bin"
GF_MIN = 1200

# Shared continuation: every strategy goes on with this list after its own opening, so the games run long
# enough and only the opening differs.
TAIL = [("Barracks", 1), ("Woodcutter", 1), ("Forester", 1), ("Fishery", 1), ("Hunter", 1), ("Barracks", 1),
        ("Quarry", 1), ("Farm", 1), ("Well", 1), ("Mill", 1), ("Bakery", 1), ("Barracks", 1), ("CoalMine", 1),
        ("IronMine", 1), ("Woodcutter", 1), ("Forester", 1), ("Barracks", 1), ("Fishery", 1), ("Farm", 1),
        ("PigFarm", 1), ("Slaughterhouse", 1), ("Barracks", 1), ("Woodcutter", 1), ("Barracks", 1),
        ("GoldMine", 1), ("Mint", 1), ("Armory", 1), ("Brewery", 1), ("Barracks", 1), ("Barracks", 1)] * 2

REF = [("Sawmill", 3), ("Woodcutter", 6), ("Forester", 2), ("Barracks", 1), ("Woodcutter", 2), ("Forester", 1),
       ("Quarry", 1), ("Barracks", 2), ("Ironsmelter", 1), ("Metalworks", 1), ("Quarry", 1), ("Fishery", 1),
       ("Hunter", 1), ("Barracks", 2), ("Forester", 2), ("Woodcutter", 2), ("Sawmill", 2), ("CoalMine", 1),
       ("IronMine", 1), ("Barracks", 2)]


def variant(**changes):
    """Reference with some entries replaced: changes maps an index in REF to a new (type, count) or None."""
    out = list(REF)
    for i, v in sorted(changes.get("replace", {}).items(), reverse=True):
        if v is None:
            out.pop(i)
        else:
            out[i] = v
    return changes.get("prefix", []) + out + changes.get("suffix", [])


def swap_type(steps, old, new):
    return [(new if b == old else b, n) for b, n in steps]


def without(steps, types):
    return [(b, n) for b, n in steps if b not in types]


FOOD_EARLY = [("Fishery", 1), ("Hunter", 1), ("Farm", 1), ("Well", 1), ("Mill", 1), ("Bakery", 1)]
STRATEGIES = [
    # (key, name, description, steps, apm)
    ("ref", "Referenz: Holz zuerst", "Typische Bauliste des besten Drittels: 3 Sägewerke, 8 Holzfäller, 3 Förster, dann Baracken, Steinbrüche, Werkzeuge, Nahrung", REF, 9),
    ("saw1", "1 Sägewerk am Anfang", "Wie Referenz, aber nur 1 Sägewerk zu Beginn (die anderen 2 kommen später)",
     [("Sawmill", 1)] + REF[1:16] + [("Sawmill", 2)] + REF[16:], 9),
    ("saw2", "2 Sägewerke am Anfang", "Wie Referenz, aber 2 statt 3 Sägewerke zu Beginn",
     [("Sawmill", 2)] + REF[1:16] + [("Sawmill", 1)] + REF[16:], 9),
    ("saw5", "5 Sägewerke am Anfang", "Wie Referenz, aber 5 Sägewerke zu Beginn und keine weiteren später",
     [("Sawmill", 5)] + REF[1:16] + REF[17:], 9),
    ("wc_few", "Wenig Holzfäller (4)", "Nur 4 statt 8 Holzfäller in der Eröffnung",
     [("Sawmill", 3), ("Woodcutter", 4), ("Forester", 2)] + REF[3:4] + REF[5:14] + [("Forester", 2)] + REF[16:], 9),
    ("wc_many", "Viele Holzfäller (12)", "12 statt 8 Holzfäller in der Eröffnung",
     [("Sawmill", 3), ("Woodcutter", 10), ("Forester", 2)] + REF[3:4] + [("Woodcutter", 2)] + REF[5:], 9),
    ("fo_late", "Förster spät", "Förster erst nach Baracken, Steinbrüchen und Werkzeugen",
     without(REF, {"Forester"})[:12] + [("Forester", 5)] + without(REF, {"Forester"})[12:], 9),
    ("mil_first", "Militär zuerst", "Erst 3 Baracken, dann die Holzkette",
     [("Barracks", 3)] + [s if s != ("Barracks", 2) else ("Barracks", 1) for s in REF], 9),
    ("guard", "Wachstuben statt Baracken", "Alle Baracken der Eröffnung als Wachstuben", swap_type(REF, "Barracks", "Guardhouse"), 9),
    ("tower", "Wachtürme statt Baracken", "Alle Baracken der Eröffnung als Wachtürme", swap_type(REF, "Barracks", "Watchtower"), 9),
    ("quarry_first", "Steinbruch zuerst", "2 Steinbrüche ganz am Anfang, vor den Sägewerken",
     [("Quarry", 2)] + without(REF, {"Quarry"}), 9),
    ("food_early", "Nahrung früh", "Komplette Nahrungskette (Fischer, Jäger, Bauernhof, Brunnen, Mühle, Bäckerei) direkt nach der Holzkette",
     REF[:3] + FOOD_EARLY + REF[3:11] + REF[13:], 9),
    ("tools_late", "Werkzeuge spät", "Eisenschmelze und Schlosserei erst ganz am Ende der Eröffnung",
     without(REF, {"Ironsmelter", "Metalworks"}) + [("Ironsmelter", 1), ("Metalworks", 1)], 9),
    ("slow", "Referenz, langsam (6 APM)", "Gleiche Bauliste, aber nur 6 Aktionen pro Minute", REF, 6),
    ("fast", "Referenz, schnell (14 APM)", "Gleiche Bauliste, aber 14 Aktionen pro Minute", REF, 14),
    ("max4", "Referenz, max. 4 Baustellen", "Gleiche Bauliste, neue Baustelle erst, wenn weniger als 4 offen sind", REF, {"apm": 9, "maxsites": 4}),
    ("max7", "Referenz, max. 7 Baustellen", "Gleiche Bauliste, neue Baustelle erst, wenn weniger als 7 offen sind", REF, {"apm": 9, "maxsites": 7}),
    ("max10", "Referenz, max. 10 Baustellen", "Gleiche Bauliste, neue Baustelle erst, wenn weniger als 10 offen sind", REF, {"apm": 9, "maxsites": 10}),
    ("fast_max7", "Schnell (14 APM), max. 7 Baustellen", "14 Aktionen pro Minute, aber höchstens 7 offene Baustellen", REF, {"apm": 14, "maxsites": 7}),
]

SCORE_KEYS = ("bld", "wares", "boards")
METRICS = [  # (key, label, higher is better)
    ("score", "Ausgangslage (zur Referenz)", True),
    ("bld", "Fertige Gebäude", True),
    ("wares", "Waren produziert", True),
    ("boards", "Bretter produziert", True),
    ("stones", "Steine im Lager", True),
    ("land", "Land (Felder)", True),
    ("sites", "Offene Baustellen", False),
]


def params(apm):
    return apm if isinstance(apm, dict) else {"apm": apm}


def pace_label(apm):
    p = params(apm)
    return f"{p['apm']}" + (f", max. {p['maxsites']} Baustellen" if p.get("maxsites") else "")


def write_strategy(path, steps, apm):
    with open(path, "w", encoding="utf-8") as f:
        for k, v in params(apm).items():
            f.write(f"{k} {v}\n")
        for b, n in list(steps) + TAIL:
            f.write(f"step {BUILDING_TYPES.index(b)} {n}  # {b}\n")


def positions(folder, names):
    out = []
    for n in names:
        r = load_replay(os.path.join(folder, n))
        if r.map_type != "OldMap":
            continue
        for p in r.used_players():
            out.append((n, r.map_name, p.slot, p.name))
    return out


def run_one(args):
    replay, slot, strat_file, minutes, out = args
    env = dict(os.environ, PATH=DLL_PATH + os.pathsep + os.environ.get("PATH", ""))
    res = subprocess.run([EXE, replay, str(slot), strat_file, str(minutes), out], capture_output=True, text=True,
                         env=env, cwd=os.path.dirname(EXE))
    if res.returncode != 0:
        raise RuntimeError(f"{replay} slot {slot}: {res.stderr.strip() or res.stdout.strip()}")
    with open(out, encoding="utf-8") as f:
        return json.load(f)


def summarize(sim, minute):
    s = next((x for x in sim["samples"] if x["gf"] >= minute * GF_MIN), sim["samples"][-1])
    bld = s["bld"]
    hq = BUILDING_TYPES.index("Headquarters")
    return {"bld": sum(bld) - bld[hq], "wares": sum(s["produced"]), "boards": s["produced"][1],
            "stones": s["goods"][GOODS.index("Stones")], "land": s["land"], "sites": sum(s["sites"])}


def run_all(folder, replays, minutes, jobs, tmp):
    folder = os.path.abspath(folder)
    tmp = os.path.abspath(tmp)
    pos = positions(folder, replays)
    tasks, keys = [], []
    for key, _, _, steps, apm in STRATEGIES:
        sf = os.path.join(tmp, f"{key}.txt")
        write_strategy(sf, steps, apm)
        for rp, _, slot, _ in pos:
            tasks.append((os.path.join(folder, rp), slot, sf, minutes, os.path.join(tmp, f"{key}_{rp}_{slot}.json")))
            keys.append((key, rp, slot))
    with ThreadPoolExecutor(max_workers=jobs) as ex:
        sims = list(ex.map(run_one, tasks))
    return pos, dict(zip(keys, sims))


def evaluate(pos, sims, checkpoints):
    res = {}
    for key, *_ in STRATEGIES:
        res[key] = {}
        for m in checkpoints:
            per_pos = []
            for rp, _, slot, _ in pos:
                v = summarize(sims[(key, rp, slot)], m)
                ref = summarize(sims[("ref", rp, slot)], m)
                # Ausgangslage: mean ratio to the reference over the predictors of later strength. Stones in stock
                # are left out here: a strategy that builds less uses fewer stones and would look better.
                ratios = [(v[k] + 1) / (ref[k] + 1) for k in SCORE_KEYS]
                v["score"] = 100 * sum(ratios) / len(ratios)
                ref["score"] = 100.0
                per_pos.append((v, ref))
            agg = {}
            for k, _, hib in METRICS:
                vals = [v[k] for v, _ in per_pos]
                refs = [r[k] for _, r in per_pos]
                better = sum(1 for a, b in zip(vals, refs) if (a > b if hib else a < b))
                worse = sum(1 for a, b in zip(vals, refs) if (a < b if hib else a > b))
                agg[k] = {"mean": sum(vals) / len(vals), "ref": sum(refs) / len(refs), "better": better, "worse": worse,
                          "n": len(vals)}
            res[key][m] = agg
    return res


def render(res, pos, sims, checkpoints, template_path, minutes):
    e = html.escape
    tpl = open(template_path, encoding="utf-8").read()
    style = re.search(r"<style>.*?</style>", tpl, re.S).group(0)
    from analyze import GER_BLD
    gb = lambda b: GER_BLD.get(b, b)
    names = {k: n for k, n, *_ in STRATEGIES}
    m0 = checkpoints[0]

    def num(v, d=0):
        return f"{v:.{d}f}".replace(".", ",")

    def cell(k, m, a):
        # colour: diverging on the difference to the reference (blue better, orange worse)
        hib = next(h for kk, _, h in METRICS if kk == k)
        diff = (a["mean"] - a["ref"]) / max(1.0, abs(a["ref"])) * (1 if hib else -1)
        x = max(-1.0, min(1.0, diff / 0.25))
        col = "var(--s1)" if x > 0 else "var(--s2)"
        bg = f"color-mix(in srgb, {col} {abs(x) * 55:.0f}%, transparent)"
        rel = f"{100 * (a['mean'] - a['ref']) / a['ref']:+.0f} %" if a["ref"] else ""
        tip = f"Referenz {num(a['ref'], 1)} · besser an {a['better']}, schlechter an {a['worse']} von {a['n']} Startplätzen"
        return f'<td style="text-align:center;background:{bg}" title="{e(tip)}">{num(a["mean"], 0)}<div class="minor">{rel}</div></td>'

    order = sorted(STRATEGIES, key=lambda s: -res[s[0]][m0]["score"]["mean"])
    head = "".join(f'<th style="text-align:center">{e(l)}</th>' for _, l, _ in METRICS)
    tables = []
    for m in checkpoints:
        rows = "".join(f'<tr><td style="white-space:normal;min-width:220px;max-width:280px"><b>{e(n)}</b><div class="minor">{e(d)}</div></td>'
                       + "".join(cell(k, m, res[key][m][k]) for k, _, _ in METRICS) + "</tr>"
                       for key, n, d, _, _ in sorted(STRATEGIES, key=lambda s: -res[s[0]][m]["score"]["mean"]))
        tables.append(f'<h3>nach {m} Minuten</h3><div class="card scroll"><table><thead><tr><th>Strategie</th>{head}</tr></thead><tbody>{rows}</tbody></table></div>')
    # build orders
    lists = "".join(
        f'<tr><td>{e(n)}</td><td style="text-align:center">{e(pace_label(apm))}</td><td class="tags" style="white-space:normal;text-align:left;line-height:1.9">'
        + " ".join(f'<span class="tag">{n_ if n_ > 1 else ""}{"× " if n_ > 1 else ""}{e(gb(b))}</span>' for b, n_ in steps) + "</td></tr>"
        for k, n, d, steps, apm in STRATEGIES)
    tail = " ".join(f'<span class="tag">{e(gb(b))}</span>' for b, _ in TAIL[:len(TAIL) // 2])
    # placement check for the reference: how many steps could not be placed
    # Automatic summary: clearly better / worse than the reference at the first and last checkpoint
    m1 = checkpoints[-1]
    items = []
    for key, n, d, _, _ in sorted(STRATEGIES, key=lambda s: -res[s[0]][m0]["score"]["mean"]):
        if key == "ref":
            continue
        a0, a1 = res[key][m0], res[key][m1]
        s0, s1 = a0["score"]["mean"] - 100, a1["score"]["mean"] - 100
        land = 100 * (a1["land"]["mean"] - a1["land"]["ref"]) / a1["land"]["ref"]
        if max(abs(s0), abs(s1)) < 3 and abs(land) < 5:
            continue
        lv = "good" if min(s0, s1) > -3 and (max(s0, s1) >= 3 or land >= 5) else "warn" if min(s0, s1) <= -3 else "info"
        items.append(f'<li class="{lv}"><b>{e(n)}</b>: Ausgangslage nach {m0} min {s0:+.0f} %, nach {m1} min {s1:+.0f} %; '
                     f'Land nach {m1} min {land:+.0f} % (an {a0["score"]["better"]} von {a0["score"]["n"]} Startplätzen besser nach {m0} min).</li>')
    same = [n for key, n, *_ in STRATEGIES if key != "ref" and max(abs(res[key][m0]["score"]["mean"] - 100), abs(res[key][m1]["score"]["mean"] - 100)) < 3
            and abs(100 * (res[key][m1]["land"]["mean"] - res[key][m1]["land"]["ref"]) / res[key][m1]["land"]["ref"]) < 5]
    if same:
        items.append(f'<li class="info">Kaum Unterschied zur Referenz (unter 3 % Ausgangslage, unter 5 % Land): {e(", ".join(same))}.</li>')
    summary = "".join(items)
    fails = sum(s["failed"] for (k, *_), s in sims.items() if k == "ref")
    plist = " · ".join(f"{e(mp)} Slot {slot + 1} ({e(pn)})" for rp, mp, slot, pn in pos)
    return f"""<!DOCTYPE html><html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>RTTR Eröffnungs-Simulation</title>{style}</head><body><div class="viz-root"><div class="wrap">
<h1>Eröffnungen im Simulator durchgespielt</h1>
<p class="sub">{len(STRATEGIES)} Bauliste(n) × {len(pos)} Startplätze, je {minutes} Minuten Spielzeit im echten Spielcode (ohne Grafik). Karte, Zufallszahlen und Einstellungen stammen aus den Replays; die anderen Spieler bauen nichts. Startplätze: {plist}.</p>
<h2>So funktioniert der Simulator</h2><div class="card minor">
Der Spieler setzt die Gebäude der Liste nacheinander im Tempo eines Menschen (APM: eine Baustelle = 1 Aktion, die Straße = 1, jede Flagge = ½). Den Bauplatz wählt er nach festen Regeln: Holzfäller bei vielen Bäumen und Förstern, Förster bei freier Pflanzfläche und Holzfällern, Steinbrüche bei Steinen, Fischer/Jäger bei Fischen/Tieren, Bergwerke auf dem passenden Rohstoff, Militärgebäude dort, wo sie am meisten neues Land bringen, Verarbeitung möglichst nah am Lager. Große Bauplätze werden für große Gebäude geschont. Jede Baustelle wird auf dem kürzesten freien Weg ans Straßennetz angeschlossen, mit einer Flagge alle 2 Felder.
Nach der eigenen Eröffnung bauen alle Strategien mit derselben Liste weiter: {tail}.<br>
<b>Ausgangslage</b> = Mittel aus fertigen Gebäuden, produzierten Waren und produzierten Brettern, jeweils im Verhältnis zur Referenz am selben Startplatz (100 = wie die Referenz). Diese Werte sagen in den echten Partien den späteren Stärke-Index am besten voraus (siehe Eröffnungsstudie). Steine im Lager zählen hier nicht mit, weil eine Strategie, die weniger baut, weniger Steine verbraucht und dadurch besser aussähe.
Zur Kontrolle: Bei der Referenz konnten {fails} von {sum(s['done'] for (k, *_), s in sims.items() if k == 'ref')} Schritten nicht gebaut werden (kein passender Platz).</div>
<h2>Kurz gesagt</h2><div class="card"><ul class="hints">{summary}</ul></div>
<h2>Ergebnisse</h2>
<p class="sub">Mittelwert über alle Startplätze, darunter die Abweichung zur Referenz. Blau = besser als die Referenz, orange = schlechter (bei offenen Baustellen gilt weniger als besser). Fahre über eine Zelle für die Zahl der Startplätze, an denen die Strategie besser bzw. schlechter war.</p>
{"".join(tables)}
<h2>Die Baulisten</h2><div class="card scroll"><table><thead><tr><th>Strategie</th><th>Tempo (APM)</th><th style="text-align:left">eigene Eröffnung (danach die gemeinsame Liste)</th></tr></thead><tbody>{lists}</tbody></table></div>
<h2>Grenzen</h2><div class="card minor">Die Gegner bauen nichts – Angriffe und Grenzkonflikte fehlen, für die ersten 20 Minuten meist unwichtig. Die Bauplatzwahl folgt festen Regeln; ein guter Spieler wählt geschickter, daher zählen vor allem die Unterschiede zwischen Strategien, nicht die absoluten Werte. Einstellungen (Werkzeuge, Verteilung, Transport) bleiben auf dem Standard. Die Bauliste ist starr: der simulierte Spieler reagiert nicht auf Engpässe, außer bei den Varianten mit Baustellen-Grenze. Jede Strategie läuft pro Startplatz einmal; kleine Unterschiede (unter etwa 3 %) sind daher nicht sicher.</div>
</div></div></body></html>"""


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder")
    ap.add_argument("--replays", nargs="*", required=True,
                    help="Replays, deren Karte und Startplätze genutzt werden")
    ap.add_argument("--minutes", type=int, default=20)
    ap.add_argument("--jobs", type=int, default=6)
    ap.add_argument("-o", "--out")
    args = ap.parse_args()
    checkpoints = [m for m in (10, 15, 20, 30, 45, 60) if m <= args.minutes]
    with tempfile.TemporaryDirectory() as tmp:
        pos, sims = run_all(args.folder, args.replays, args.minutes, args.jobs, tmp)
    res = evaluate(pos, sims, checkpoints)
    out = args.out or os.path.join(args.folder, "eroeffnung_simulation.html")
    tpl = os.path.join(os.path.dirname(os.path.abspath(__file__)), "report_template.html")
    with open(out, "w", encoding="utf-8") as f:
        f.write(render(res, pos, sims, checkpoints, tpl, args.minutes))
    m0 = checkpoints[0]
    for key, name, *_ in sorted(STRATEGIES, key=lambda s: -res[s[0]][m0]["score"]["mean"]):
        r = res[key]
        print(f"{name:32s} " + "  ".join(f"{m}min {r[m]['score']['mean']:5.1f} bld {r[m]['bld']['mean']:4.1f} land {r[m]['land']['mean']:5.0f}" for m in checkpoints))
    print("->", out)


if __name__ == "__main__":
    main()
