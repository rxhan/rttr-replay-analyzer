"""Player career across several games: the same (human) player name in several reports is combined into one
profile with constant strengths and weaknesses and hints that keep coming back."""
from __future__ import annotations

import html
import json
import os
import re

# (key, label, getter(pr) -> value or None, higher_is_better, format)
METRICS = [
    ("score", "Ø Stärke-Index (ohne Handel)", lambda p: p.get("score_avg_adj", p.get("score_avg")), True, "{:.0f}"),
    ("apm", "APM", lambda p: p["apm"], True, "{:.1f}"),
    ("build_h", "Baustellen / h", lambda p: p["buildings"] / max(0.1, p["active_min"] / 60), True, "{:.0f}"),
    ("attack_h", "Angriffe / h", lambda p: p["attack_count"] / max(0.1, p["active_min"] / 60), None, "{:.1f}"),
    ("conquer", "Eroberungen je Angriffsserie", lambda p: p.get("attack_success"), True, "{:.2f}"),
    ("prod", "Ø Produktivität %", lambda p: (p.get("sim_totals") or {}).get("productivity"), True, "{:.0f}"),
    ("wait_wares", "Betriebe warten auf Waren %", lambda p: (p.get("idle_totals") or {}).get("idle_wares"), False, "{:.0f}"),
    ("noworker", "Betriebe ohne Arbeiter %", lambda p: (p.get("idle_totals") or {}).get("idle_noworker"), False, "{:.1f}"),
    ("wait_pct", "Warteanteil an Flaggen %", lambda p: (p.get("logi_totals") or {}).get("wait_pct"), False, "{:.0f}"),
    ("build_min", "Ø Bauzeit (min)", lambda p: (p.get("struct_totals") or {}).get("build_min"), False, "{:.1f}"),
    ("rank", "Ø Soldatenrang", lambda p: (p.get("struct_totals") or {}).get("avg_rank"), True, "{:.1f}"),
    ("border", "Soldaten an der Grenze %", lambda p: (p.get("struct_totals") or {}).get("border_troops"), True, "{:.0f}"),
    ("wh_dist", "Weg Betrieb → Lager", lambda p: (p.get("struct_totals") or {}).get("wh_dist"), False, "{:.1f}"),
    ("react", "Reaktion auf Angriffe (s)", lambda p: (p.get("reaction") or {}).get("median_s"), False, "{:.0f}"),
    ("regions", "Kartenregionen / 5 min", lambda p: (p.get("attention") or {}).get("regions_per_5min"), None, "{:.1f}"),
    ("settings", "genutzte Einstellungen", lambda p: sum(1 for s in p["settings"] if s["n"]), True, "{:.0f}"),
]


def _pct_rank(v, vals, higher_better):
    """0..100: share of the other players this value beats."""
    others = [x for x in vals if x is not None]
    if v is None or len(others) < 3:
        return None
    if higher_better:
        beat = sum(1 for x in others if x < v) + 0.5 * (sum(1 for x in others if x == v) - 1)
    else:
        beat = sum(1 for x in others if x > v) + 0.5 * (sum(1 for x in others if x == v) - 1)
    return round(100 * beat / (len(others) - 1))


MIN_GAME_MIN = 30  # shorter games (aborted starts, tests) are left out of the career


def build(games):
    """games: list of analyse() results. Returns the career data per human player name."""
    people = {}
    for gi, d in enumerate(games):
        if d["duration_min"] < MIN_GAME_MIN:
            continue
        prs = d["players"]
        scored = sorted((p for p in prs if p.get("score_avg_adj") is not None), key=lambda p: -p["score_avg_adj"])
        for p in prs:
            if p["ai"]:
                continue
            c = people.setdefault(p["name"], {"name": p["name"], "games": [], "hints": {}})
            vals = {}
            for key, _, get, hb, _ in METRICS:
                v = get(p)
                pct = _pct_rank(v, [get(o) for o in prs], hb) if hb is not None else None
                vals[key] = [None if v is None else round(v, 2), pct]
            place = next((i + 1 for i, o in enumerate(scored) if o is p), None)
            c["games"].append({"game": gi, "map": d["map"], "file": d["file"], "saved": d["saved"],
                               "minutes": p["active_min"], "players": len(prs), "place": place, "vals": vals,
                               "style": p["style"], "tags": [t["tag"] for t in p["tags"]]})
            for h in p["hints"]:
                # one-off events (a swing, a series of attacks) are not a pattern
                if h["key"].startswith(("Stärkster", "Längste", "Letzte", "Hat ", "Schnelle Eröffnung")) \
                        or "Werkzeuge gezielt" in h["key"]:
                    continue
                if h["level"] == "info" and not h["key"].startswith("Abstand"):
                    continue
                e = c["hints"].setdefault(h["key"], {"level": h["level"], "games": set(), "text": h["text"]})
                e["games"].add(gi)
                e["text"] = h["text"]
    out = []
    for c in people.values():
        n = len(c["games"])
        avg = {}
        for key, label, _, hb, fmt in METRICS:
            vs = [g["vals"][key][0] for g in c["games"] if g["vals"][key][0] is not None]
            ps = [g["vals"][key][1] for g in c["games"] if g["vals"][key][1] is not None]
            avg[key] = [sum(vs) / len(vs) if vs else None, round(sum(ps) / len(ps)) if ps else None, len(ps)]
        ranked = [(avg[k][1], k) for k, *_ in METRICS if avg[k][1] is not None]
        strengths = [k for p, k in sorted(ranked, reverse=True) if p >= 70][:4]
        weaknesses = [k for p, k in sorted(ranked) if p <= 30][:4]
        style = {ax: round(sum(g["style"].get(ax, 0) for g in c["games"]) / n) for ax in c["games"][0]["style"]}
        recurring = sorted(([len(e["games"]), e["level"], e["text"]] for e in c["hints"].values() if len(e["games"]) >= 2),
                           key=lambda x: (-x[0], x[1] != "warn"))
        out.append({"name": c["name"], "n": n, "minutes": round(sum(g["minutes"] for g in c["games"])),
                    "games": c["games"], "avg": avg, "strengths": strengths, "weaknesses": weaknesses, "style": style,
                    "recurring": recurring})
    out.sort(key=lambda c: (-c["n"], -c["minutes"]))
    return out


def render(people, games, template_path):
    tpl = open(template_path, encoding="utf-8").read()
    style = re.search(r"<style>.*?</style>", tpl, re.S).group(0)
    labels = {k: l for k, l, *_ in METRICS}
    fmts = {k: f for k, *_, f in METRICS}
    e = html.escape

    def fv(k, v):
        return "–" if v is None else fmts[k].format(v).replace(".", ",")

    def lvl(p):
        return 0 if p is None else min(6, 1 + int(5.999 * p / 100))

    rows = []
    for c in people:
        cells = []
        for k, *_ in METRICS:
            v, p, n = c["avg"][k]
            l = lvl(p)
            tip = f"Ø {fv(k, v)} · besser als {p} % der Mitspieler ({n} Partien)" if p is not None else f"Ø {fv(k, v)} · Stilwert ohne Wertung"
            cells.append(f'<td style="text-align:center;background:{"transparent" if p is None else f"var(--seq-{l})"};'
                         f'color:{"#fff" if l >= 4 else "var(--text-primary)"}" title="{tip}">{fv(k, v)}</td>')
        rows.append(f'<tr><td>{e(c["name"])}</td><td>{c["n"]}</td><td>{c["minutes"] // 60}:{c["minutes"] % 60:02d} h</td>{"".join(cells)}</tr>')
    cards = []
    for c in people:
        if c["n"] < 1:
            continue
        g_rows = "".join(
            f'<tr><td>{e((g["saved"] or "")[:10])} · {e(g["map"])}</td><td>{g["minutes"]:.0f} min</td>'
            f'<td>{g["place"] or "–"} / {g["players"]}</td><td>{fv("score", g["vals"]["score"][0])}</td>'
            f'<td class="tags">{" ".join(f"<span class=tag>{e(t)}</span>" for t in g["tags"])}</td></tr>' for g in c["games"])
        axl = {"Aktivitaet": "Aktivität"}
        bars = "".join(f'<span>{e(axl.get(ax, ax))}</span><div class="track"><div class="fill" style="width:{v}%;background:var(--s1)"></div></div>'
                       f'<span class="num">{v}</span>' for ax, v in c["style"].items())
        st = ", ".join(f"{labels[k]} ({c['avg'][k][1]} %)" for k in c["strengths"]) or "–"
        wk = ", ".join(f"{labels[k]} ({c['avg'][k][1]} %)" for k in c["weaknesses"]) or "–"
        rec = "".join(f'<li class="{lv}">{e(t)} <span class="lvl">({n} Partien)</span></li>' for n, lv, t in c["recurring"][:8])
        cards.append(f'''<div class="card pc"><h3>{e(c["name"])}</h3><div class="meta">{c["n"]} Partie(n), {c["minutes"] // 60}:{c["minutes"] % 60:02d} h gespielt</div>
          <div class="bars">{bars}</div>
          <div class="minor"><b>Stärken</b> (besser als … % der Mitspieler, gemittelt): {e(st)}</div>
          <div class="minor" style="margin-top:4px"><b>Schwächen</b>: {e(wk)}</div>
          {f'<div style="margin-top:8px"><b style="font-size:13px">Wiederkehrende Hinweise</b><ul class="hints">{rec}</ul></div>' if rec else ''}
          <details><summary>Partien</summary><table style="margin-top:6px"><thead><tr><th>Partie</th><th>gespielt</th><th>Platz</th><th>Stärke</th><th>Stil</th></tr></thead><tbody>{g_rows}</tbody></table></details></div>''')
    head = "".join(f'<th style="text-align:center;writing-mode:vertical-rl;transform:rotate(180deg);text-align:left;height:170px;padding:4px 2px">{e(l)}</th>'
                   for _, l, *_ in METRICS)
    glist = " · ".join(f"{e((d['saved'] or '')[:10])} {e(d['map'])} ({d['duration_min']:.0f} min, {len(d['players'])} Spieler)" for d in games)
    return f'''<!DOCTYPE html><html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>RTTR Spielerkarriere</title>{style}</head><body><div class="viz-root"><div class="wrap">
<h1>Spielerkarriere über {len(games)} Partien</h1><p class="sub">{glist}</p>
<h2>Spieler im Vergleich</h2><p class="sub">Durchschnitt über alle Partien eines Spielers (nur menschliche Spieler). Die Farbe zeigt, wie viel Prozent der jeweiligen Mitspieler (inklusive KI) der Spieler im Mittel übertrifft: dunkel = meist besser als die anderen, hell = meist schlechter.
Bei Zeiten und Warteanteilen gilt niedriger als besser. Spalten ohne Farbe (Angriffe, Regionen) beschreiben den Stil und sind weder gut noch schlecht.</p>
<div class="card scroll"><table><thead><tr><th>Spieler</th><th>Partien</th><th>gespielt</th>{head}</tr></thead><tbody>{"".join(rows)}</tbody></table></div>
<h2>Profile</h2><p class="sub">Stilwerte gemittelt über die Partien. Stärken und Schwächen sind Werte, in denen der Spieler über seine Partien hinweg meist vorn (≥ 70 %) bzw. hinten (≤ 30 %) liegt. Wiederkehrende Hinweise traten in mindestens zwei Partien auf.</p>
<div class="players">{"".join(cards)}</div>
<h2>Grenzen</h2><div class="card minor">Spieler werden über den Namen zusammengeführt. Partien unter 30 Minuten (abgebrochene Starts, Tests) zählen nicht mit. Mit nur wenigen Partien sind Stärken und Schwächen vorläufig. Gegner und Karten unterscheiden sich von Partie zu Partie.</div>
</div></div><script>const r=document.documentElement;</script></body></html>'''


def write(games, out_path, template_path):
    games = [d for d in games if d["duration_min"] >= MIN_GAME_MIN]
    people = build(games)
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(render(people, games, template_path))
    return people
