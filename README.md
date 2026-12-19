# RTTR Replay-Analyzer

Wertet Replays von [Return to the Roots](https://www.rttr.info/) aus, der Neuauflage von Die Siedler II. Inoffiziell, nicht Teil des RTTR-Projekts.

| Ordner | Inhalt |
|---|---|
| [replay-analyzer](replay-analyzer/README.md) | Liest Replays (`.rpl`), spielt sie ohne Grafik nach und erzeugt HTML-Reports: Wirtschaft, Militär, Logistik, Spielstil, Wendepunkte, dazu Spielerkarriere und Eröffnungsvergleich |
| [replay-service](replay-service/README.md) | Webseite dazu in Docker: Replays hochladen, Warteschlange, Report ansehen oder herunterladen. Baut die passende RTTR-Version bei Bedarf selbst |
| map-analysis | Zeichnet Gelände, Rohstoffe und Bauplätze einer Karte |

## Schnellstart

**Webseite** (Linux mit Docker und Compose v2):

```bash
cd replay-service
docker compose up -d --build     # danach http://127.0.0.1:8080
```

Beim ersten Upload je RTTR-Version wird diese gebaut, das dauert einige Minuten.

**Auf der Kommandozeile** (Python 3.10 oder neuer, keine weiteren Pakete):

```bash
cd replay-analyzer
python analyze.py partie.rpl --no-sim     # nur aus den Befehlen, ohne RTTR-Build
```

Für den vollen Report braucht es das Simulationsprogramm, siehe [Nachsimulation](replay-analyzer/README.md#nachsimulation-produktion-gelände-territorium).

## Datenschutz

Replays und Reports enthalten Spielernamen und den Chat der Partie. Der Ordner `replays/` ist deshalb von Git ausgeschlossen. Gib Reports nur mit Einverständnis der Mitspieler weiter.

## Lizenz

[GPL-2.0-or-later](LICENSE), wie Return to the Roots, dessen Quellcode die Simulationsprogramme nutzen. Spielgrafiken oder andere Originaldaten von Die Siedler II sind nicht enthalten.
