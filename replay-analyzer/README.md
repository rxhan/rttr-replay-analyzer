# RTTR Replay-Analyzer

Liest RTTR-Replays (`*.rpl`, Format 7 und 8.x, also ab v0.9.5) ohne Simulation und erzeugt pro Spieler Statistiken, ein Stilprofil und Hinweise als HTML-Report.

```powershell
python analyze.py ..\replays\2026-12-13_21-40-53.rpl                 # -> ..\replays\2026-12-13_21-40-53.html
python analyze.py game.rpl -o report.html --json metrics.json        # zusätzlich alle Metriken als JSON
python analyze.py teil1.rpl teil2.rpl                                # Teile einer Partie zusammenfassen -> teil1_gesamt.html
python analyze.py ..\replays                                          # alle *.rpl eines Ordners, je Partie ein Report + Spielerkarriere
python rttr_replay.py game.rpl                                       # nur Parser: Kopfdaten + Befehlsstatistik
```

## Mehrere Replays einer Partie

Wird ein Spiel gespeichert und später fortgesetzt, entsteht ein neues Replay, das aus dem Spielstand startet. Mit mehreren Dateien werden die Teile zu einer Partie zusammengefügt:

- Die Reihenfolge ergibt sich aus dem Start-GF, die Reihenfolge der Argumente ist egal.
- Befehle eines Teils, die nach dem Speicherpunkt des nächsten Teils liegen, werden verworfen. Sie gehören nicht zum weitergeführten Spiel.
- Ein Spieler ist eine Kombination aus Slot und Name. Übernimmt eine KI oder ein anderer Mensch einen Slot, erscheint das als eigener Spieler in derselben Farbe. APM, Stilwerte und Pausen beziehen sich nur auf die Zeit, in der er gespielt hat.
- Gehören die Dateien zu verschiedenen Partien (andere Karte oder Spielerzahl, kein Spielstand-Start), bricht der Analyzer ab. Lücken zwischen den Teilen erscheinen als Warnung.

Nur Python 3.10+ Standardbibliothek.

## Dateien

- `rttr_replay.py`: Parser für Header, Spieler, Chat und alle Befehlstypen (GC-Version 0 bis 2). Liefert `Replay.commands` mit `gf`, `player`, `type`, `args`.
- `analyze.py`: Metriken, Stilwerte, Tags und Hinweis-Regeln.
- `sim.py`: startet bzw. lädt die Nachsimulation und bereitet ihre Zeitreihen auf.
- `insights.py`: Erklärungen darüber: Stärke-Index, Wendepunkte, Frühindikatoren, Produktions-Trichter, Warenketten, Eröffnung, Einstellungen, Aufmerksamkeit, Reaktion auf Angriffe.
- `career.py`: Spielerkarriere über mehrere Partien (`spieler_karriere.html`).
- `opening_study.py`: Eröffnungsstudie über alle Partien (`eroeffnung_studie.html`), eigener Aufruf.
- `opening_sim.py`: spielt Baulisten im Simulator durch (`eroeffnung_simulation.html`), braucht `opening-sim.exe`.
- `report_template.html`: eigenständiger Report ohne externe Abhängigkeiten, hell/dunkel.

## Was gemessen wird

- **Aktivität:** Aktionen (Befehle eines Klicks zusammengefasst), APM, Verlauf je 5 min, Pausen ≥ 5 min, letzte Aktion, Aufgabe.
- **Bauen:** Baustellen nach Typ und Kategorie, Abrisse (eigene neue oder aus dem Spielstand, Militär oder Wirtschaft), Straßen, Flaggen, Bootsstraßen.
- **Angriffe:** Anzahl, Soldaten, Kleinangriffe, Angriffsserien (< 90 s Abstand), Zermürbung (dasselbe Ziel in mehreren Serien), mit Verbündeten koordinierte Angriffe. Der Ziel-Besitzer wird aus im Replay gesetzten Baustellen geschätzt.
- **Einstellungen:** Truppenlimits, Reserve, Münzen, Militäreinstellungen, Werkzeugbestellungen, Lager, Produktion, Spezialisten.
- **Eröffnung:** Minute, in der das erste Gebäude wichtiger Arten gesetzt (und mit Simulation fertig) wurde, sowie die Baureihenfolge der ersten 20 Minuten. Nur für Spieler, die von Spielbeginn an dabei waren.
- **Genutzte Einstellungen:** wie oft und ab wann Warenverteilung, Transport- und Bau-Reihenfolge, Werkzeuge, Militär, Münzen, Rüstung, Produktion, Lager, Truppenlimit, Reserve, Eselstraßen und Spezialisten verstellt wurden. Tag „Feinjustierer“.
- **Aufmerksamkeit:** verschiedene Kartenregionen (16×16 Felder) pro 5 min, Ø Sprungweite zwischen zwei Befehlen, Anteil weiter Sprünge, Reaktionszeit auf gegnerische Angriffswellen (erste militärische Gegenmaßnahme) und Wellen ohne Reaktion.
- **Stilwerte** (0–100, relativ zum stärksten menschlichen Spieler der Partie): Aktivität, Aggression, Expansion, Wirtschaft, Mikro. Daraus ergeben sich Tags wie Aggressor, Expander, Wirtschaftler, Mikro-Manager, Verteidiger, Seefahrer, Teamplayer und Passiv.

## Nachsimulation (Produktion, Gelände, Territorium)

Produktion, Lager, Land und Territorium stehen nicht im Replay. `replay-stats.exe` spielt das Replay deshalb ohne Grafik nach und schreibt alle 30 s die Spielerstatistik (Produktion in 14 Warengruppen, Land, Gebäude, Einwohner, Militär, Produktivität, Lager, Soldaten nach Rang), alle 5 min das Territorium sowie einmal die Geländedaten. Das Ergebnis wird als `<replay>.sim.json` neben dem Replay zwischengespeichert.

- **Quelle:** `../replay-service/engine/replay-stats`. Unter Linux baut `replay-service` das Programm selbst für jede Revision.
- **Revision:** Die Simulation ist nur synchron, wenn das Tool aus genau der Revision gebaut wurde, mit der das Replay aufgezeichnet wurde (`python rttr_replay.py x.rpl` zeigt sie). Das Tool vergleicht die im Replay gespeicherten Prüfsummen und meldet Abweichungen. Der Report zeigt sie als Warnung.
- **Bauen unter Windows:** RTTR in der Revision des Replays auschecken (Beispiel `ef9709b6`) und einrichten wie in dessen Anleitung beschrieben (hier MSYS2 UCRT64, Lua 5.3). Vom Wurzelordner dieses Repositorys aus, RTTR liegt im Beispiel unter `C:\RTTR\s25client-replay`:

```powershell
git -C C:\RTTR\s25client-replay apply "$PWD\replay-service\engine\patches\default\s25client.patch"
Copy-Item -Recurse replay-service\engine\replay-stats, replay-analyzer\opening-sim C:\RTTR\s25client-replay\extras
Add-Content C:\RTTR\s25client-replay\extras\CMakeLists.txt "`nadd_subdirectory(replay-stats)`nadd_subdirectory(opening-sim)"
```

  Danach CMake neu konfigurieren und bauen:

```powershell
$env:PATH = "C:\msys64\ucrt64\bin;" + $env:PATH
cmake --build C:\RTTR\s25client-replay\build --target replay-stats opening-sim
```

- **Mehrere Partien:** Bei einem Ordner werden die Replays automatisch in Partien geteilt: Ein Replay, das aus einem Spielstand startet, setzt die vorherige Partie auf derselben Karte fort, jedes andere beginnt eine neue. Jede Partie bekommt ihren eigenen Report.
- **Steuerung:** `analyze.py` findet das Tool über `--replay-stats`, die Umgebungsvariable `RTTR_REPLAY_STATS` oder den Standardpfad. `--no-sim` schaltet die Simulation ab, `--resim` ignoriert den Zwischenspeicher.

Der Report bekommt damit:
- eine Matrix aus Spielern und Werten, deren Zellen sich per Klick als Kurven überlagern lassen (pro 5 min oder kumuliert, optional normiert),
- eine Zeit-Matrix je Wert,
- Lagerbestände von 16 Warengruppen (u. a. Kohle, Gold, Eisenerz, Werkzeuge, Waffen),
- die Effizienz je Gebäudeart: Produktivität in %, wie im Gebäudefenster des Spiels, gewichtet nach Anzahl besetzter Gebäude. Als Matrix, überlagerbare Kurven und Zeit-Matrix, dazu Hinweise auf schwache und besonders effiziente Betriebe im Vergleich mit den anderen Spielern im selben Zeitraum,
- das Rohstoffpotenzial im eigenen Gebiet je Minute: freie Bauplätze (klein, mittel, groß, Hafen, Bergwerk), ausgewachsene und wachsende Bäume, Steinhaufen, Fisch, jagdbares Wild, Kohle, Eisenerz, Gold, Granit und Wasser in den echten Mengen (auch ohne Geologen) sowie eigenes, sichtbares und erkundetes Gebiet. Hinweise melden, wenn Bäume, Steine oder Bodenschätze zur Neige gehen, und unterscheiden dabei Abbau und Gebietsverlust,
- einen Logistik-Bereich: Jede Ware wird sekündlich verfolgt (Lieferzeit, Wartezeit an Flaggen und im Lager, Sekunden pro Feld Luftlinie), aufgeteilt nach Entfernung (1–5, 6–10, 11–20, 21–35, über 35 Felder). Staus (Flagge mit mindestens 6 wartenden Waren, bis sie wieder auf 3 sinkt) werden gezählt und als Stau-Flaggenminuten gemessen,
- eine Karte mit Gelände, Höhenschattierung, Bäumen und Steinen sowie dem Territorium und den gestauten Flaggen im Zeitverlauf, mit Abspielfunktion,
- exakte Angriffsziele statt der Schätzung,
- Hinweise zu Landverlust, Produktivität, Bretter-Engpass und Münzen,
- **Wer liegt vorn und warum:** ein Stärke-Index je Minute (Anteil an Land, Militärstärke und Produktion der letzten 10 min, 100 = Durchschnitt), Führungswechsel, je Spieler der stärkste Aufschwung und Einbruch mit den Werten, deren Platz sich in den 15 min davor am meisten verändert hat, sowie Frühindikatoren der Partie (Rangkorrelation eines Werts mit dem späteren Anstieg des Index),
- **Handel unter Verbündeten:** wer wem welche Waren oder Soldaten geschickt hat, mit der tatsächlich losgeschickten Menge (Lagerdifferenz des Absenders beim Handelsbefehl) und dem Militärwert (Soldaten × (Rang + 1)). Der Stärke-Index wird zusätzlich „ohne Handel“ berechnet: Gelieferte Soldaten zählen beim Absender statt beim Empfänger (Obergrenze, da angenommen wird, dass sie bis zum Ende überleben). Die Spielerkarriere nutzt den bereinigten Index, die Hinweise nennen beide Werte, und Wendepunkte führen Lieferungen im betreffenden Zeitraum auf,
- **Produktions-Trichter:** Waren/min = Land × Betriebe je Feld × Anteil besetzt × Anteil arbeitend × Ertrag je Betrieb, alle 30 min. Der Faktor mit dem größten Rückstand zum Produktionsstärksten ist markiert,
- **Stillstandsgründe:** alle 5 s wird jeder Betrieb eingeordnet (arbeitet, wartet auf Waren, Produktion gestoppt, Rohstoff erschöpft, Flagge voll, kein Arbeiter), dazu Warenketten im Vergleich zu den anderen (Kohle, Erz, Nahrung für Bergwerke, Eisen, Gold, Holz) und die Betriebe, die am längsten warten (Nadelöhr),
- **Nutzung des Potenzials:** abgebaute Bodenschätze im Verhältnis zum erreichbaren Vorkommen, genutzte Bauplätze,
- **Militär, Bauen, Wegenetz, Grenze:** Soldaten an der Grenze, Ø Rang, eroberte und verlorene Gebäude, Eroberungen je Angriffsserie, offene Baustellen und Ø Bauzeit, abgebrochene Baustellen, Straßenlänge, Flaggen je 10 Straßenfelder, Eselstraßen, Lagerhäuser und Weg zum nächsten Lager, Land je Militärgebäude, Kompaktheit des Gebiets, Grenze zu Gegnern.

### Eröffnungsstudie

```
python opening_study.py ..\replays [--minute 10]
```

Wertet alle Partien aus, die bei Spielbeginn starten und synchron nachsimuliert sind (nur menschliche Spieler). Die Ausgangslage nach N Minuten ist der Mittelwert der Ränge in der Partie bei fertigen Gebäuden, produzierten Waren, produzierten Brettern und Steinen im Lager. Diese vier sagen den späteren Stärke-Index am besten voraus. Danach wird jede Eröffnungsentscheidung aus den Befehlen (Anzahl und Zeitpunkt je Gebäudeart, Straßen, Abrisse) damit verglichen: über alle Spieler und beim selben Spieler (Abweichung vom eigenen Mittel, rechnet das Können heraus). Dazu kommen die typische Bauliste des besten Drittels und die besten und schwächsten Eröffnungen.

### Eröffnungs-Simulation

```
python opening_sim.py ..\replays --replays a.rpl b.rpl [--minutes 20] [--jobs 6]
```

`opening-sim` (Quelle im Ordner `opening-sim`, Bau wie `replay-stats`, Pfad in `RTTR_OPENING_SIM`) lädt Karte, Zufallszahlen und Einstellungen aus einem Replay, das bei Spielbeginn startet. Es führt keinen der aufgezeichneten Befehle aus, die anderen Spieler bleiben untätig. Ein Spieler baut eine Bauliste im Tempo eines Menschen (APM, optional mit Höchstzahl offener Baustellen). Den Bauplatz wählt er nach Regeln (Bäume, Steine, Pflanzfläche, Fische, Tiere, Rohstoffe, neues Land, Nähe zu Lager und Straßennetz), angeschlossen wird auf dem kürzesten freien Weg mit einer Flagge alle 2 Felder. Alle 30 s wird gemessen. Die Strategien stehen in `STRATEGIES` in `opening_sim.py`, jede läuft auf jedem Startplatz der gewählten Replays. Gemessen wird gegen die Referenz am selben Startplatz. Ein Lauf über 20 min dauert etwa 1,5 s.

### Spielerkarriere

Bei mehreren Partien (oder mit `--career datei.html`) entsteht `spieler_karriere.html`: Menschliche Spieler werden über den Namen zusammengeführt. Für 16 Werte steht der Durchschnitt und die Farbe zeigt, wie viel Prozent der jeweiligen Mitspieler der Spieler im Mittel übertrifft. Dazu Stärken (≥ 70 %), Schwächen (≤ 30 %), gemittelte Stilwerte und Hinweise, die in mindestens zwei Partien auftraten.

### Änderungen am RTTR-Quellcode

`replay-stats` braucht vier kleine Eingriffe (`s25client.patch`), die die Spiellogik nicht verändern: `GameClient::AddGC` ohne laufendes Spiel abfangen, sowie die lesenden Getter `GamePlayer::GetWareList()`, `GamePlayer::GetRoads()` und `nobUsual::IsOutOfResources()`.

## Grenzen

Ein Replay enthält nur Befehle. Erfolg von Angriffen, Lager, Soldatenränge, Land und fertige Gebäude lassen sich nur durch Nachsimulieren bestimmen. Startet ein Replay aus einem Spielstand, ist alles vor dem Start unsichtbar. Der Spielstand ist zwar eingebettet, wird aber nicht dekodiert.
