"""HTML report of a map: resource overview and comparison of the start positions. Used by the web service.
Aufruf: python map_report.py <map.swd | replay.rpl> <out.html>
"""
from __future__ import annotations

import base64
import html
import io
import os
import sys

import rttr_map

LANDSCAPE = {"greenland": "Grünland", "wasteland": "Ödland", "winterworld": "Winterwelt"}
ORES = ("Kohle", "Eisen", "Gold", "Granit")


def load(data: bytes, name: str):
    """(Map, replay or None) from the bytes of a .swd/.wld or .rpl file. Raises rttr_map.MapError."""
    replay = None
    if name.lower().endswith(".rpl"):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "replay.rpl")
            with open(path, "wb") as f:
                f.write(data)
            try:
                data, replay = rttr_map.map_from_replay(path)
            except rttr_map.MapError:
                raise
            except Exception as e:  # noqa: BLE001 - any parser error means a broken file
                raise rttr_map.MapError("Die Datei ist beschädigt oder kein lesbares RTTR-Replay.") from e
    return rttr_map.Map(data), replay


def player_names(replay, m):
    """{HQ index: player name}. With random start positions (a game setting) a player belongs to the HQ next to their
    first building commands; players without such commands stay unnamed."""
    if replay is None:
        return {}
    used = [p for p in replay.players if p.used and p.name]
    if replay.random_start is False:
        return {p.slot: p.name for p in used if p.slot in m.hqs}

    def dist(a, b):  # rough, but enough to tell the HQs apart; the map wraps around
        dx = min(abs(a[0] - b[0]), m.W - abs(a[0] - b[0]))
        dy = min(abs(a[1] - b[1]), m.H - abs(a[1] - b[1]))
        return max(dx, dy)
    first = {}
    for c in replay.commands:
        pt = c.args.get("pt")
        if pt and c.type in ("SetBuildingsite", "SetFlag", "BuildRoad") and len(first.setdefault(c.player, [])) < 5:
            first[c.player].append(tuple(pt))
    votes = {}
    for p in used:
        v = [min(m.hqs, key=lambda k: dist(m.hqs[k], q)) for q in first.get(p.slot, [])
             if min(dist(h, q) for h in m.hqs.values()) <= 20]
        if v:
            votes[p.name] = max(set(v), key=v.count)
    taken = list(votes.values())
    return {hq: name for name, hq in votes.items() if taken.count(hq) == 1}


def build(data: bytes, name: str, progress=None):
    """(html, info) for the web service."""
    if progress: progress("Karte lesen")
    m, replay = load(data, name)
    names = player_names(replay, m)
    r = rttr_map.compare_starts(m, progress=progress)
    if progress: progress("Übersichtsbild zeichnen")
    img = rttr_map.render_resources(m, m.name or name, labels=names)
    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=True)
    page = render(r, base64.b64encode(buf.getvalue()).decode(), name, names, replay)
    info = {"map": m.name or name, "size": f"{m.W} x {m.H}", "players": [names.get(k, f"Spieler {k + 1}")
                                                                         for k in sorted(m.hqs)]}
    return page, info


def fmt(v, unit=""):
    if v is None:
        return "–"
    if isinstance(v, int):
        return f"{v:,}".replace(",", ".") + unit
    return str(v)


def table(head, rows, best=None):
    """best: {column index: max or min} marks the best value of a column"""
    marks = {}
    for c, how in (best or {}).items():
        vals = [row[c] for row in rows if isinstance(row[c], int)]
        if len(vals) > 1 and len(set(vals)) > 1:
            marks[c] = how(vals)
    out = ["<div class='table'><table><thead><tr>", *(f"<th>{html.escape(h)}</th>" for h in head), "</tr></thead><tbody>"]
    for row in rows:
        out.append("<tr>")
        for c, v in enumerate(row):
            cls = " class='best'" if c in marks and v == marks[c] else ""
            out.append(f"<td{cls}>{html.escape(fmt(v))}</td>")
        out.append("</tr>")
    out.append("</tbody></table></div>")
    return "".join(out)


def render(r, png64, filename, names, replay):
    e = html.escape
    who = lambda s: f"P{s['player']}" + (f" {names[s['player'] - 1]}" if s["player"] - 1 in names else "")  # noqa: E731
    starts = r["starts"]
    facts = [("Größe", f"{r['width']} x {r['height']} Punkte"), ("Landschaft", LANDSCAPE.get(r["landscape"], r["landscape"])),
             ("Startpositionen", r["players"]), ("Begehbar", f"{r['walkable_pct']} %"),
             ("Höhen", f"{r['altitude'][0]} bis {r['altitude'][1]}"), ("Bäume", fmt(r["trees"])), ("Steine", fmt(r["stones"])),
             ("Fischpunkte", fmt(r["fish"])), ("Hafenplätze", fmt(r["harbors"]))]
    if r["author"]:
        facts.insert(0, ("Autor", r["author"]))
    ore_rows = [[k, r["ore_points"].get(k, 0), r["ore"].get(k, 0)] for k in ORES]
    animals = ", ".join(f"{k} {v}" for k, v in r["animals"].items()) or "keine"

    reach = table(["Spieler", "HQ", "Nächste Gegner (Schritte)", *(f"{k}" for k in ORES), "Fischufer",
                   "Bauplätze im Startgebiet", "davon eben"],
                  [[who(s), f"{s['hq'][0]}, {s['hq'][1]}", ", ".join(f"P{x['player']}: {x['steps']}" for x in s["enemies"]) or "–",
                    *(s["nearest_mine"][k] if s["nearest_mine"][k] is not None else s["nearest_ore"][k] for k in ORES),
                    s["nearest_fish"], s["start_sites"], s["start_sites_flat"]] for s in starts],
                  {3: min, 4: min, 5: min, 6: min, 7: min, 8: max, 9: max})
    around = ""
    for n, z in enumerate(starts[0]["radius"] if starts else []):
        around += f"<h3>Bis {z['steps']} Schritte vom HQ</h3>" + table(
            ["Spieler", "Land", "Bauplätze", "Bäume", "Stein", "Wild", *ORES],
            [[who(s), s["radius"][n]["land"], s["radius"][n]["sites"], s["radius"][n]["trees"], s["radius"][n]["stone"],
              s["radius"][n]["game"], *(s["radius"][n]["ore"].get(k, 0) for k in ORES)] for s in starts],
            {c: max for c in range(1, 10)})
    closest = table(["Spieler", "Land", "Bauplätze", *ORES],
                    [[who(s), s["closest"]["land"], s["closest"]["sites"], *(s["closest"]["ore"].get(k, 0) for k in ORES)]
                     for s in starts], {c: max for c in range(1, 7)})
    lands = table(["Landmasse", "Punkte", "Startpositionen", "Bauplätze", "Hafenplätze", *ORES],
                  [[n + 1, x["points"], ", ".join(f"P{p}" for p in x["players"]) or "–", x["sites"], x["harbors"],
                    *(x["ore"].get(k, 0) for k in ORES)] for n, x in enumerate(r["lands"])])
    source = f"Aus dem Replay <code>{e(filename)}</code>" if replay else f"Kartendatei <code>{e(filename)}</code>"
    if replay and replay.save_time:
        source += f", Partie vom {replay.save_time:%d.%m.%Y}"
    if replay and replay.random_start is not False:
        source += (". Die Startplätze wurden zufällig verteilt, die Namen sind nach den ersten Bauaufträgen zugeordnet"
                   + (" (nicht bei allen möglich)" if len(names) < len(replay.used_players()) else ""))
    title = r["name"] or filename
    stem = os.path.splitext(filename)[0]
    return f"""<!DOCTYPE html>
<html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{e(title)} – Kartenanalyse</title><style>{CSS}</style></head><body><main>
<h1>{e(title)}</h1>
<p class="dim">Kartenanalyse · {source}</p>
<dl class="facts">{"".join(f"<div><dt>{e(k)}</dt><dd>{e(str(v))}</dd></div>" for k, v in facts)}</dl>

<h2>Übersicht</h2>
<p>Bodenschätze, Fisch und Wild, dazu Startgebiete, Hauptquartiere und Hafenplätze.</p>
<a class="map" href="data:image/png;base64,{png64}" download="{e(stem)}_ressourcen.png"><img src="data:image/png;base64,{png64}"
 alt="Karte {e(title)} mit Bodenschätzen, Fisch, Wild, Startgebieten und Hafenplätzen"></a>
<p class="dim">Ein Klick auf das Bild lädt es in voller Größe herunter. Tiere: {e(animals)}.</p>
{table(["Rohstoff", "Punkte", "Menge"], ore_rows)}

<h2>Startpositionen</h2>
<p>Alle Entfernungen sind Schritte über begehbares Gelände vom Hauptquartier aus, ohne Bäume, Steine und Steigungen.
Bei den Rohstoffen zählt der nächste Bauplatz für ein Bergwerk, ohne einen solchen der nächste Erzpunkt.
Die beste Zahl einer Spalte ist hervorgehoben.</p>
<h3>Erreichbarkeit</h3>
{reach}
<p class="dim">Bauplätze im Startgebiet: mittlere und große Bauplätze innerhalb des Anfangsgebiets (Radius 9).
Eben heißt: bebaubar ohne Planierer.</p>
{around}
<h3>Gebiet, das näher an diesem HQ liegt als an allen anderen</h3>
{closest}

<h2>Landmassen</h2>
<p>Zusammenhängendes begehbares Land ab 30 Punkten. Getrennte Landmassen erreicht man nur mit Schiffen.</p>
{lands}
<p class="dim">Erzeugt mit dem Map-Analyzer der RTTR Replay-Analyse. Die Werte sind Näherungen aus den Kartendaten;
im Spiel ändern Bäume, Steine und Gebäude die Wege.</p>
</main></body></html>
"""


CSS = """
:root { color-scheme: light dark; --bg: #f6f6f4; --panel: #fff; --line: #deded9; --text: #191919; --dim: #62625e;
  --accent: #1f66c0; --best: #e3eefb; }
@media (prefers-color-scheme: dark) { :root { --bg: #111; --panel: #1a1a1a; --line: #333; --text: #efefef; --dim: #a0a09b;
  --accent: #6aabf1; --best: #1d3047; } }
* { box-sizing: border-box; }
body { margin: 0; background: var(--bg); color: var(--text); font: 16px/1.55 system-ui, -apple-system, "Segoe UI", sans-serif; }
main { max-width: 1200px; margin: 0 auto; padding: 8px 20px 48px; }
h1 { font-size: 30px; line-height: 1.2; margin: 28px 0 4px; }
h2 { font-size: 22px; margin: 40px 0 8px; }
h3 { font-size: 17px; margin: 26px 0 6px; }
.dim { color: var(--dim); font-size: 14px; }
code { font-size: 14px; }
.facts { display: flex; flex-wrap: wrap; gap: 10px; margin: 18px 0 0; }
.facts div { background: var(--panel); border: 1px solid var(--line); border-radius: 10px; padding: 8px 14px; }
.facts dt { color: var(--dim); font-size: 13px; }
.facts dd { margin: 0; font-weight: 600; }
.map { display: block; border-radius: 10px; overflow: hidden; border: 1px solid var(--line); }
.map img { display: block; width: 100%; height: auto; }
.table { overflow-x: auto; background: var(--panel); border: 1px solid var(--line); border-radius: 10px; margin: 10px 0; }
table { width: 100%; border-collapse: collapse; font-variant-numeric: tabular-nums; }
th { text-align: left; font-size: 13px; color: var(--dim); font-weight: 600; white-space: nowrap; }
th, td { padding: 7px 12px; }
td { border-top: 1px solid var(--line); }
td:not(:first-child) { white-space: nowrap; }
td.best { background: var(--best); font-weight: 600; }
"""


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    with open(sys.argv[1], "rb") as f:
        page, info = build(f.read(), os.path.basename(sys.argv[1]), progress=print)
    with open(sys.argv[2], "w", encoding="utf-8") as f:
        f.write(page)
    print(info)
