"""Vergleicht die Startpositionen einer Karte (Laufwege, Rohstoffe, Bauland, Haefen).
Aufruf: python compare_starts.py <map.swd | replay.rpl> [rttr gamedata/world dir]
Naeherung: Laufweg = Anzahl Schritte ueber begehbares Terrain, ohne Baeume/Steine und ohne Steigung.
Fisch zaehlt nur auf Wasserpunkten, die RTTR auch nutzt.
"""
import sys

import rttr_map


def load(path, luadir=None):
    data = rttr_map.map_from_replay(path)[0] if path.lower().endswith(".rpl") else open(path, "rb").read()
    return rttr_map.Map(data, luadir=luadir)


def main(path, luadir=None):
    m = load(path, luadir)
    r = rttr_map.compare_starts(m)
    print("Karte", r["width"], "x", r["height"], "| begehbar", r["walkable"], "Punkte =", r["walkable_pct"],
          "% | Erz gesamt", r["ore"])
    print("Hoehen", f"{r['altitude'][0]} - {r['altitude'][1]}", "| Baeume", r["trees"], "| Steine", r["stones"], "| Fischpunkte", r["fish"],
          "| Tiere", r["animals"])
    for land in r["lands"]:
        print(f'Land: {land["points"]} Punkte, HQs {land["players"]}, Erz {land["ore"]}, Mittel/Gross {land["sites"]}, '
              f'Haefen {land["harbors"]}')
    print("Hafenplaetze:", r["harbors"])
    for s in r["starts"]:
        print(f'\nP{s["player"]} {s["hq"]}')
        print("  Gegner (Schritte, Spieler):", [(e["steps"], e["player"]) for e in s["enemies"]])
        print("  naechster Erzpunkt:", s["nearest_ore"], "| naechster Minen-Bauplatz auf Erz:", s["nearest_mine"],
              "| Fischufer:", s["nearest_fish"])
        for z in s["radius"]:
            print(f'  bis {z["steps"]}: Land {z["land"]}, Mittel/Gross {z["sites"]}, Baeume {z["trees"]}, '
                  f'Stein {z["stone"]}, Wild {z["game"]}, Erz {z["ore"]}')
        c = s["closest"]
        print(f'  naeher als alle anderen: Land {c["land"]}, Mittel/Gross {c["sites"]}, Erz {c["ore"]}')
        print(f'  Startgebiet: Mittel/Gross {s["start_sites"]}, davon ohne Planieren {s["start_sites_flat"]}')


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    main(*sys.argv[1:3])
