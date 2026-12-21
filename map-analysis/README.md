# Map-Analyse

Liest Karten von Die Siedler II / RTTR (`.swd`, `.wld`) oder die Karte, die in einem Replay steckt, und wertet sie aus: Bodenschätze, Fisch, Wild, Bauplätze, Startpositionen, Landmassen, Hafenplätze. Braucht Python 3.10 und Pillow, aber keinen RTTR-Build.

| Datei | Inhalt |
|---|---|
| `rttr_map.py` | Karte lesen, Bauplätze wie in RTTR berechnen, Startpositionen vergleichen, Übersichtsbild zeichnen |
| `map_report.py` | HTML-Report mit Bild und Tabellen, so wie ihn die Webseite ausliefert |
| `compare_starts.py` | Vergleich der Startpositionen als Text |
| `render_resources.py` | Übersichtsbild mit Bodenschätzen, Fisch, Wild und Hafenplätzen |
| `terrains.json` | Eigenschaften der Terrains (Farbe, Art, Bebaubarkeit) aus den `world/*.lua` von RTTR |
| `flat_house.py`, `render_map.py` | Untersuchung zu Goldarchipel: ebene Bauplätze, Detailbild um Spieler 7 |

```bash
python map_report.py Goldarchipel4.swd bericht.html
python map_report.py partie.rpl bericht.html          # Spielernamen aus dem Replay
python compare_starts.py Goldarchipel4.swd
python render_resources.py Goldarchipel4.swd - ausgabe/ 139,35
```

Fortgesetzte Partien enthalten statt der Karte einen Spielstand; dann das Replay vom Anfang der Partie oder die Kartendatei nehmen.

Sind die Startplätze im Spiel zufällig verteilt (Einstellung „Zufällige Startpositionen“), ordnet `map_report.py` die Spielernamen über die ersten Bauaufträge den Hauptquartieren zu. Geprüft an 15 Partien gegen die Nachsimulation, ohne falsche Zuordnung; Spieler ohne Bauauftrag bleiben unbenannt.

Ändern sich in RTTR die Terrains, `terrains.json` neu erzeugen:

```bash
python -c "import json, rttr_map; json.dump(rttr_map.terrains_from_lua('<s25client>/data/RTTR/gamedata/world'), open('terrains.json', 'w'))"
```

Näherungen: Laufwege zählen Schritte über begehbares Gelände, ohne Bäume, Steine und Steigungen. Das Startgebiet ist ein Radius von 9 um das Hauptquartier. Fisch zählt nur auf Wasserpunkten, die RTTR auch befischt.
