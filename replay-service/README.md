# RTTR Replay-Service

Webseite, auf der man Replays hochlädt und als Report zurückbekommt. Nutzt den Analyzer aus `../replay-analyzer`. Außerdem lassen sich Karten analysieren (Kartendatei oder Replay, siehe [`../map-analysis`](../map-analysis/README.md)): Das läuft ebenfalls in der Sandbox, braucht aber keinen RTTR-Build und dauert nur Sekunden.

Der Dienst besteht aus zwei Hälften, die auf einem oder auf zwei Rechnern laufen, dazu kommt eine [Verwaltung](#verwaltung) fürs eigene Netz:

```
public (klein, im Internet)                      worker (Rechenleistung, kein offener Port)

Browser ─► proxy ─┬► web ────┐                ┌── worker ──┬─ spool1 ─ sandbox1 (kein Netz)
                  └► upload ─┴─ data          │            ├─ spool2 ─ sandbox2 (kein Netz)
                       ▲        (SQLite,      │            └─ requests ─► builder ─► engines
                       │         Dateien)     │
                       └──────── HTTPS ───────┘  fragt nach Aufträgen, bringt Reports zurück
```

**public**

- **proxy** (nginx): einziger Zugang von außen. Nimmt Uploads vollständig an, bevor die Anwendung sie sieht, begrenzt Verbindungen und Anfragen je Besucher (IPv4-Adresse oder IPv6-/64) und holt mit `DOMAIN` selbst HTTPS-Zertifikate.
- **web**: Upload, Status, Reports, Warteschlange. Prüft nur die ersten 17 Bytes eines Replays (Signatur, Format, RTTR-Revision). Der n-te Auftrag eines Besuchers innerhalb einer Stunde kommt nach dem (n-1)-ten aller anderen.
- **upload**: dasselbe Programm wie web, für Uploads und Worker, damit große Übertragungen die Seiten nicht ausbremsen.
- **janitor**: gibt Aufträge verstummter Worker zurück in die Warteschlange, löscht Abgelaufenes.

**worker**

- **worker**: holt Aufträge ab, verteilt sie auf die Sandboxen und liefert die Reports ab.
- **sandbox**: liest und simuliert die Replays, analysiert Karten. Kein Netz, keine Datenbank, kein Token, schreibgeschütztes System, begrenzter Speicher. Beendet sich nach jedem Auftrag und startet leer neu.
- **builder**: baut `replay-stats` für jede RTTR-Revision, die zum ersten Mal hochgeladen wird, in das Volume `engines`. Nur Commits ab v0.9.5 aus Branches und Tags des offiziellen Repositorys oder, falls dort nicht vorhanden, des Forks [rxhan/s25client](https://github.com/rxhan/s25client). Pull Requests zählen nicht. Bekommt vom worker nur die Revision, nie Replays.

Mehrere Teile einer Partie werden automatisch erkannt und zusammengefügt; verschiedene Partien in einem Upload ergeben je einen Report. Replays werden nach der Auswertung auf beiden Seiten gelöscht, Reports nach 30 Tagen. Schlägt eine Auswertung fehl, bleiben die Replays höchstens 3 Tage auf der Webseite, damit sie wiederholt werden kann (`KEEP_FAILED_DAYS`; zusammen höchstens 500 MB, die ältesten gehen zuerst). IP-Adressen werden nur als Pseudonym für das Upload-Limit gespeichert, höchstens etwa zwei Stunden oder bis der Auftrag fertig ist. Das Zugriffsprotokoll des proxy enthält nur gekürzte Adressen und keine Links zu Reports. Der worker erfährt keine IP-Adressen.

## Einrichten (Debian 13)

Docker mit Compose v2 und Buildx wird gebraucht. Beide Ordner, `replay-service` und `replay-analyzer`, müssen nebeneinander liegen.

### Alles auf einem Rechner

```bash
cd replay-service
cp .env.example .env
docker compose up -d --build
docker compose exec web python workers.py add lokal      # gibt WORKER_TOKEN=... aus, in .env eintragen
docker compose up -d
```

Die Seite läuft dann auf `http://127.0.0.1:8080` (Adresse über `BIND` in `.env`).

### Webseite und Auswertung getrennt

Auf dem öffentlichen Server reichen 1 Kern, 1 GB RAM und etwa 10 GB Platz. In `.env` steht dort `COMPOSE_PROFILES=public`, dazu die Angaben aus „Öffentlicher Betrieb“.

```bash
docker compose up -d --build
docker compose exec web python workers.py add zuhause    # Token, wird nur einmal angezeigt
```

Auf dem Rechner mit der Rechenleistung steht in `.env`:

```bash
COMPOSE_PROFILES=worker
SERVER_URL=https://replays.example.org
WORKER_TOKEN=rttr_...
```

Dann `docker compose up -d --build`, und `docker compose logs worker` meldet `connected`. Der Rechner braucht keinen offenen Port und keine feste Adresse.

- **Worker aus oder ohne Netz:** Uploads bleiben möglich, die Seite zeigt, dass der Auftrag wartet. Meldet sich ein Worker zwei Minuten nicht, darf ein anderer den Auftrag übernehmen. Kommt der erste vorher zurück, liefert er einfach ab. Nach drei abgebrochenen Versuchen gilt der Auftrag als fehlgeschlagen. Geplantes Stoppen gibt laufende Aufträge sofort zurück und zählt nicht als Versuch.
- **Mehrere Worker:** je Rechner ein eigenes Token. Jeder bekommt nur Aufträge, deren RTTR-Version er schon hat, und baut fehlende selbst.
- **Token verwalten:** `python workers.py list` und `python workers.py remove <name>` (gilt sofort). Auf dem Server liegt nur ein Hash.
- **Vertrauen:** Wer den öffentlichen Server übernimmt, kann dem Worker nur Dateien und Revisionsnummern schicken. Dateien öffnet nur die Sandbox, gebaut werden nur Stände aus dem offiziellen Repository und dem Fork. Wer dort in einen Branch schreiben darf, bestimmt also Code, der im builder und in der Sandbox läuft. Wer ein Worker-Token hat, kann wartende Replays lesen und falsche Reports abliefern, erreicht aber weder Datenbank noch fertige Reports.
- Über `http://` verweigert der Worker die Arbeit, weil das Token sonst lesbar wäre. Für Tests im eigenen Netz: `ALLOW_HTTP=1`.

Die Schnittstelle ist in [web/worker_api.py](web/worker_api.py) beschrieben.

## Verwaltung

Eine Seite für den Betreiber, die auf dem Rechner des Workers läuft und nur im eigenen Netz erreichbar ist. Die öffentliche Webseite hat keine Anmeldeseite, nur die Schnittstelle [web/admin_api.py](web/admin_api.py) mit eigenem Token.

- **Warteschlange:** Aufträge abbrechen, vorziehen, fehlgeschlagene neu starten, löschen. Auswertung pausieren, Uploads sperren.
- **Worker:** wer ist online, Token erzeugen und sperren.
- **RTTR-Versionen:** Builds dieses Rechners mit Protokoll, gescheiterte erneut bauen, Versionen vorab bauen.

Einrichten:

1. Auf dem Server der Webseite: `docker compose exec web python workers.py admin` gibt `ADMIN_TOKEN=...` aus. Ein neuer Aufruf ersetzt das alte Token.
2. Auf dem Rechner des Workers in `.env`: `COMPOSE_PROFILES=worker,admin`, `ADMIN_TOKEN` und `ADMIN_BIND` (z. B. `0.0.0.0:8081`), dann `docker compose up -d --build`.
3. Dort das Passwort festlegen: `docker compose exec admin python admin.py password`. Ein neues Passwort beendet alle Anmeldungen. Nach 5 falschen Versuchen ist die Anmeldung eine Minute gesperrt.

Die Seite nimmt nur Anfragen von privaten Adressen an. Trotzdem keinen Port dafür im Router freigeben: Sie läuft ohne HTTPS, das Passwort ist also im eigenen Netz mitlesbar. Deshalb dafür ein eigenes Passwort nehmen.

## Öffentlicher Betrieb

1. Eigener Server oder eigene VM, getrennt von anderen Projekten. Die Auswertung kann woanders laufen (siehe oben).
2. Domain auf die VM zeigen lassen (A- und AAAA-Eintrag), Ports 80 und 443 freigeben.
3. In `.env` setzen: `COMPOSE_FILE=compose.yml:compose.https.yml`, `DOMAIN`, `ACME_EMAIL`. Damit werden die Nutzungsbedingungen von Let's Encrypt akzeptiert. Dann `docker compose up -d --build`. Zertifikat und Verlängerung erledigt nginx.
4. Impressum und Datenschutzerklärung ergänzen (fehlen noch). Läuft die Auswertung auf einem anderen Rechner, gehört das hinein.

### Hinter einem vorhandenen Reverse-Proxy

Laufen auf dem Server schon andere Seiten, übernimmt deren Reverse-Proxy HTTPS, und der eigene proxy bekommt keinen offenen Port. Beide teilen sich ein Docker-Netz:

```bash
docker network create --ipv6 web-edge
```

In `.env`: `COMPOSE_FILE=compose.yml:compose.behind-proxy.yml` und `FRONT_NETWORK=web-edge`, ohne `DOMAIN`. Der vorhandene Proxy kommt ebenfalls in das Netz `web-edge` und leitet weiter, hier für Caddy:

```
replays.example.org {
    header Strict-Transport-Security "max-age=31536000"
    reverse_proxy http://rttr-replays:8080
}
```

Er muss die Adresse des Besuchers als letzte in `X-Forwarded-For` eintragen (Caddy macht das von selbst), sonst gelten die Limits für alle gemeinsam. In das Netz gehört nur, was vertrauenswürdig ist.

Auf kleinen Servern mit `WEB_MEMORY=192m` und `PROXY_MEMORY=96m` begrenzen. Im Betrieb braucht die Webseite zusammen etwa 150 MB.

### Pflege

Regelmäßig: `docker compose build --pull && docker compose up -d` für Sicherheitsupdates der Basis-Images (auf beiden Rechnern; laufende Auswertungen beginnen danach von vorn). Sichern muss man nur das Volume `data`, es enthält auch die Worker; `engines` lässt sich neu bauen.

Der Betrieb hinter Caddy ist mit echter Domain erprobt. Das eigene HTTPS über `DOMAIN` ist nur auf gültige Konfiguration geprüft.

## Lasttest

`tests/load.py` simuliert viele Besucher mit eigenen Adressen. `tests/load.yml` startet dafür eine getrennte Kopie des Dienstes:

```bash
L="docker compose -p rttr-load -f compose.yml -f tests/load.yml"
$L up -d
$L exec web python workers.py add last     # Token in .env eintragen, dann noch einmal: $L up -d
docker run --rm --network rttr-load_edge --cap-add NET_ADMIN -v "$PWD/tests:/t:ro" -v "$PWD/../replays:/r:ro" \
    python:3.13-slim-trixie sh -c "apt-get update && apt-get install -y iproute2 && python /t/load.py /r --visitors 200 --uploads 24"
$L down -v
```

Stand 19.12.2026 auf 3 Kernen, alles auf einem Rechner, noch ohne Worker-Schnittstelle:

| Lage | Antwortzeit der Seiten |
|---|---|
| 400 Besucher, 136 Anfragen/s, beide Sandboxen ausgelastet | Median 3 ms, 95 % 8 ms, max 76 ms |
| 3000 absichtlich langsame Verbindungen von 50 Adressen | max 12 ms |
| 24 gleichzeitige Uploads mit je 60 MB | max 2,1 s |

Der Engpass ist die Simulation: 8 lange Partien brauchen zusammen 5 Minuten. Mehr Durchsatz gibt es durch mehr Kerne und weitere Sandboxen (Dienst `sandbox3` mit eigenem Spool, dazu `SPOOL_DIRS` und Volume beim worker) oder weitere Worker-Rechner.

## Abgleich

Prüft, ob der Linux-Build dieselben Zahlen liefert wie die vorhandenen `*.sim.json` (unter Windows erzeugt):

```bash
docker compose run --rm --no-deps -v "$PWD/tests:/tests:ro" -v "$PWD/../replays:/replays:ro" \
    sandbox1 python3 /tests/compare_engine.py /engines/ef9709b6 /replays
```

`tests/check_replays.py` simuliert einen Ordner mit Replays beliebiger Versionen und meldet, ob sie zu den aufgezeichneten Prüfsummen passen (Aufruf genauso, Argumente: Replay-Ordner und Ausgabeordner).

## RTTR-Versionen

Ein Upload mit unbekannter Revision wartet (`waiting_engine`), der worker erfährt das beim nächsten Abgleich und legt die Revision in `requests` ab, der builder baut sie (auf 3 Kernen etwa 8 Minuten), danach startet der Auftrag von selbst. Höchstens `BUILDS_PER_DAY` Builds am Tag, bis zu drei Versuche je Version. Eine Version belegt etwa 35 MB.

Stände aus dem Fork müssen dort in einem Branch oder Tag stehen. Wird ein Branch gelöscht oder umgeschrieben, bevor die Version einmal gebaut wurde, ist sie nicht mehr zu finden. Eine andere Ausweichquelle lässt sich beim builder über `ENGINE_FORK` angeben. Aus welcher Quelle ein Stand kam, steht in `engine.json`.

```bash
docker compose logs builder                                               # Verlauf
docker compose exec builder sh -c 'tail -n 40 /cache/logs/*.log'          # Build-Protokolle
docker compose exec builder bash /opt/engine/build_engine.sh <revision>   # von Hand
```

Eine Quelle passt für alle Versionen: `replay-stats/compat.h` gleicht Unterschiede der Schnittstelle aus, `camelcase.sed` benennt für Stände nach `ef9709b6` die Methoden um. Die Patches in `patches/default` gelten bis `ef9709b6`, die in `patches/camelcase` danach, `default-fork` und `camelcase-fork` für Stände des Forks mit eigener Prüfung in `AddGC`, ein Ordner `patches/<rev8>` hat Vorrang. Passt eine neue Version nicht mehr, werden ihre Uploads nach dem dritten Versuch abgelehnt; nach einer Korrektur das Image neu bauen und in der Verwaltung „Erneut bauen“ wählen (sonst nach einem Tag von selbst).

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
                                          # Verwaltung auf 8091, Passwort: dev-password
python -m unittest discover -s tests
```
