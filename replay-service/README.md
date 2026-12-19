# RTTR Replay-Service

Webseite, auf der man Replays hochlädt und als Report zurückbekommt. Nutzt den Analyzer aus `../replay-analyzer`.

```
Browser ── proxy ──┬── web ─────┐                      ┌── sandbox1 (kein Netz, eigener Spool)
                   └── upload ──┼─ data (SQLite, Dateien)
                       dispatcher ── spool1, spool2 ───┴── sandbox2
                                requests ──► builder (Netz, aber keine Nutzerdaten)
                                engines (nur lesen) ◄── builder
```

- **proxy** (nginx): einziger Zugang von außen. Nimmt Uploads vollständig an, bevor die Anwendung sie sieht, begrenzt Verbindungen und Anfragen je Besucher (IPv4-Adresse oder IPv6-/64) und holt mit `DOMAIN` selbst HTTPS-Zertifikate.
- **upload**: dasselbe Programm wie web, nur für das Hochladen, damit große Uploads die Seiten nicht ausbremsen.
- **web**: Upload, Status, Reports. Prüft nur die ersten 17 Bytes eines Replays (Signatur, Format, RTTR-Revision).
- **dispatcher**: gibt Aufträge an freie Sandboxen (der n-te Auftrag eines Besuchers innerhalb einer Stunde kommt nach dem (n-1)-ten aller anderen), sammelt Ergebnisse ein, löscht Abgelaufenes.
- **sandbox**: liest und simuliert die Replays. Kein Netz, keine Datenbank, schreibgeschütztes System, begrenzter Speicher. Beendet sich nach jedem Auftrag und startet leer neu.
- **builder**: baut `replay-stats` für jede RTTR-Revision, die zum ersten Mal hochgeladen wird, in das Volume `engines`. Nur Commits aus Branches und Tags des offiziellen Repositorys ab v0.9.5. Bekommt vom dispatcher nur die Revision, nie Replays.

Mehrere Teile einer Partie werden automatisch erkannt und zusammengefügt; verschiedene Partien in einem Upload ergeben je einen Report. Replays werden nach der Auswertung gelöscht, Reports nach 30 Tagen. IP-Adressen werden nur als Pseudonym für das Upload-Limit gespeichert, höchstens etwa zwei Stunden oder bis der Auftrag fertig ist. Das Zugriffsprotokoll des proxy enthält nur gekürzte Adressen und keine Links zu Reports.

## Einrichten (Debian 13)

Docker mit Compose v2 und Buildx wird gebraucht. Beide Ordner, `replay-service` und `replay-analyzer`, müssen nebeneinander liegen.

```bash
cd replay-service
cp .env.example .env                                     # bei Bedarf anpassen
docker compose up -d --build
```

Die Seite läuft dann auf `http://127.0.0.1:8080` (Adresse über `BIND` in `.env`). 

## Öffentlicher Betrieb

1. Eigene VM, getrennt von anderen Projekten und möglichst vom Heimnetz: Der builder führt den Build des RTTR-Repositorys aus und darf ins Netz.
2. Domain auf die VM zeigen lassen (A- und AAAA-Eintrag), Ports 80 und 443 freigeben.
3. In `.env` setzen: `COMPOSE_FILE=compose.yml:compose.https.yml`, `DOMAIN`, `ACME_EMAIL`. Damit werden die Nutzungsbedingungen von Let's Encrypt akzeptiert. Dann `docker compose up -d --build`. Zertifikat und Verlängerung erledigt nginx.
4. Impressum und Datenschutzerklärung ergänzen (fehlen noch).

Regelmäßig: `docker compose build --pull && docker compose up -d` für Sicherheitsupdates der Basis-Images (laufende Auswertungen beginnen danach von vorn). Sichern muss man nur das Volume `data`; `engines` lässt sich neu bauen.

HTTPS ist bisher nur auf gültige Konfiguration geprüft, nicht mit einer echten Domain.

## Lasttest

`tests/load.py` simuliert viele Besucher mit eigenen Adressen. `tests/load.yml` startet dafür eine getrennte Kopie des Dienstes:

```bash
L="docker compose -p rttr-load -f compose.yml -f tests/load.yml"
$L up -d
docker run --rm --network rttr-load_edge --cap-add NET_ADMIN -v "$PWD/tests:/t:ro" -v "$PWD/../replays:/r:ro" \
    python:3.13-slim-trixie sh -c "apt-get update && apt-get install -y iproute2 && python /t/load.py /r --visitors 200 --uploads 24"
$L down -v
```

Stand 19.12.2026 auf 3 Kernen:

| Lage | Antwortzeit der Seiten |
|---|---|
| 400 Besucher, 136 Anfragen/s, beide Sandboxen ausgelastet | Median 3 ms, 95 % 8 ms, max 76 ms |
| 3000 absichtlich langsame Verbindungen von 50 Adressen | max 12 ms |
| 24 gleichzeitige Uploads mit je 60 MB | max 2,1 s |

Der Engpass ist die Simulation: 8 lange Partien brauchen zusammen 5 Minuten. Mehr Durchsatz gibt es durch mehr Kerne und weitere Sandboxen (Dienst `sandbox3` mit eigenem Spool, dazu `SPOOL_DIRS` und Volume beim dispatcher).

## Abgleich

Prüft, ob der Linux-Build dieselben Zahlen liefert wie die vorhandenen `*.sim.json` (unter Windows erzeugt):

```bash
docker compose run --rm --no-deps -v "$PWD/tests:/tests:ro" -v "$PWD/../replays:/replays:ro" \
    sandbox1 python3 /tests/compare_engine.py /engines/ef9709b6 /replays
```

`tests/check_replays.py` simuliert einen Ordner mit Replays beliebiger Versionen und meldet, ob sie zu den aufgezeichneten Prüfsummen passen (Aufruf genauso, Argumente: Replay-Ordner und Ausgabeordner).

## RTTR-Versionen

Ein Upload mit unbekannter Revision wartet (`waiting_engine`), der dispatcher legt die Revision in `requests` ab, der builder baut sie (auf 3 Kernen etwa 8 Minuten), danach startet der Auftrag von selbst. Höchstens `BUILDS_PER_DAY` Builds am Tag, bis zu drei Versuche je Version. Eine Version belegt etwa 35 MB.

```bash
docker compose logs builder                                               # Verlauf
docker compose exec builder sh -c 'tail -n 40 /cache/logs/*.log'          # Build-Protokolle
docker compose exec builder bash /opt/engine/build_engine.sh <revision>   # von Hand
```

Eine Quelle passt für alle Versionen: `replay-stats/compat.h` gleicht Unterschiede der Schnittstelle aus, `camelcase.sed` benennt für Stände nach `ef9709b6` die Methoden um. Die Patches in `patches/default` gelten bis `ef9709b6`, die in `patches/camelcase` danach, ein Ordner `patches/<rev8>` hat Vorrang. Passt eine neue Version nicht mehr, werden ihre Uploads nach dem dritten Versuch abgelehnt; nach einer Korrektur das Image neu bauen und `/engines/<rev8>.failed` löschen (sonst nach einem Tag von selbst).

Geprüft mit echten Replays (Prüfsummen im Replay gegen die Nachsimulation, Ergebnis siehe unten):

| Format | Revision | Aufgezeichnet |
|---|---|---|
| 7.0 | 397f2b23 (v0.9.5) | 12/2024 – 04/2025 |
| 8.0 | 938c7f23, da659fca, 541bc230, 67a05767 | 01/2025 – 12/2025 |
| 8.1 | e6489dca | 02/2026 – 06/2026 |
| 8.2 | 22cbbb44 | 06/2026 – 08/2026 |
| 8.3 | a8827b49 | 08/2026 – 11/2026 |
| 8.4 | ef9709b6 | 11/2026 – 12/2026 |

Stand 19.12.2026: Von 381 Replays vor `ef9709b6` (3 min bis 6 h Spielzeit) liefen 374 exakt synchron, 7 (alle `541bc230`) weichen ab, keines scheiterte. Dazu 18 von 18 mit `ef9709b6`, deren Zahlen mit dem Windows-Build übereinstimmen.

Bekannte Ursache für Abweichungen: `iwTempleBuilding` (Fenster des Weintempels) ändert in RTTR den Produktionsmodus sofort am Gebäude statt erst mit dem Spielbefehl. Ab da kann schon die Originalpartie asynchron sein, und das Replay lässt sich nicht mehr exakt nachspielen. Der Fehler besteht auch in `ae98f3f4` (30.11.2026). Der Report zeigt in solchen Fällen eine Warnung.

Stände nach `ef9709b6` sind nur auf Bau und Start geprüft, weil es noch keine Replays davon gibt.

## Entwickeln

```bash
python dev.py                             # ohne Docker und ohne Abschottung, http://localhost:8090
python -m unittest discover -s tests
```
