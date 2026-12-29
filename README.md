# my-home-api

Holt die Energiewerte und entscheidet, was das Haus auf [my-home-web](https://github.com/WrobelXXL/my-home-web)
zeigt: Leistung von Solar, Haushalt, Netz und Batterie, die Balken der Batterie, ob das Auto da ist und lädt.
Alles wird nur gelesen, nichts geschaltet.

## In Coolify einrichten

1. Neue Ressource → **Public Repository** → `https://github.com/WrobelXXL/my-home-api`, Build Pack **Docker Compose**.
2. Unter **Environment Variables** eintragen:

| Name | Was | Nötig |
|---|---|---|
| `SONNEN_HOST` | IP-Adresse der sonnenBatterie | ja |
| `SONNEN_TOKEN` | Auth-Token der sonnenBatterie, zeigt die Ladezyklen immer aktuell | freiwillig |
| `SIGEN_HOST` | IP-Adresse des Wechselrichters von Sigenergy, für die Wallbox | freiwillig |
| `SIGEN_WALLBOX_ID` | Geräte-ID der Wallbox. Leer = wird unter 1 bis 10 gesucht | freiwillig |
| `OHNE_KABEL` | `weg`: ohne Kabel gilt das Auto als weggefahren | freiwillig |
| `HA_URL` | Adresse von Home Assistant, z. B. `http://192.168.1.10:8123` | für die Sensoren darunter |
| `HA_TOKEN` | Home Assistant → Profil → Sicherheit → **Langlebige Zugriffstoken** | für die Sensoren darunter |
| `WALLBOX_LEISTUNG` | Sensor mit der Ladeleistung in W oder kW | freiwillig |
| `WALLBOX_STATUS` | Sensor mit dem Zustand, z. B. `charging`, `connected`, `A`, `B`, `C` | freiwillig |
| `AUTO_ANWESEND` | Sensor, der sagt, ob das Auto da ist | freiwillig |
| `AUTO_LADESTAND` | Sensor mit dem Akkustand des Autos in Prozent | freiwillig |
| `WETTER` | Wetter-Entität, z. B. `weather.forecast_home`. Nur für die eigene Seite, die Karte kennt das Wetter schon | freiwillig |
| `BREITENGRAD`, `LAENGENGRAD` | Wohnort, für Tag und Nacht | freiwillig |
| `ZEITZONE` | Wann ein Tag in den Statistiken anfängt, sonst `Europe/Berlin` | freiwillig |

3. **Deploy**. Eine Domain braucht die API nicht: Die Webseite findet sie im Netz von Coolify als `http://my-home-api:8000`.

Für die Wallbox muss in der mySigen-App **Modbus TCP Server** eingeschaltet sein (Einstellungen → Systemeinstellungen).
Gelesen werden die AC-Wallbox und das DC-Lademodul.

Batterie und Wechselrichter sollten im Router feste IP-Adressen haben. Die API hat keinen Login und gehört nur ins Heimnetz.

## Statistiken

Die API merkt sich alle fünf Minuten die Mittelwerte, im Docker-Volume `verlauf`, zehn Jahre lang (etwa 20 MB im
Jahr). Sie fangen mit dem ersten Deploy an, die Batterie selbst merkt sich keine älteren Werte. Zu sehen sind Tag, Woche, Monat
und Jahr, auch zurückgeblättert: Erzeugung, Verbrauch, Direktverbrauch, Netz, Batterie und Ladestand.

## Server und Netzwerk

Für die Karte „Mein Server“. Alles ist freiwillig, was fehlt, zeigt die Karte als „noch nicht verbunden“.

| Name | Was |
|---|---|
| `SERVER_HOST`, `RASPI_HOST`, `NAS_HOST` | IP-Adressen der Linux-Rechner |
| `ROUTER_HOST`, `SWITCH_HOST` | IP-Adressen von Router und Switch |
| `SNMP_COMMUNITY` | Zugang für SNMP v2c, nur lesend. Ohne ihn ist nur zu sehen, ob Router und Switch antworten |
| `PLATTEN` | Namen für Platten, z. B. `nas:sdc1=Server-Backup, nas:sda1=Daten` |

Auf jedem Linux-Rechner läuft dafür der node-exporter: `sudo apt install prometheus-node-exporter`. Er hat keinen Login.
Steht der Rechner im Internet, darf er nur auf der VPN-Adresse lauschen, in `/etc/default/prometheus-node-exporter`:
`ARGS="--web.listen-address=<VPN-Adresse>:9100"`.

Das Backup meldet der Server über den Ordner `/var/lib/prometheus/node-exporter`, in einer Datei mit der Endung `.prom`. Gelesen werden
`server_backup_laeuft`, `_gelungen`, `_letzter_erfolg`, `_dauer_sekunden`, `_groesse_bytes`, `_neu_bytes`, `_datenbanken_gut`
und `_datenbanken_fehler`.

## Neue Versionen von selbst holen

GitHub erreicht ein Coolify im Heimnetz nicht, deshalb wirkt dort „Auto Deploy“ nicht. Der Dienst `deploy` fragt alle zwei
Minuten bei GitHub nach und startet den Deploy selbst:

1. Coolify → **Settings** → **Advanced** → **API Access** einschalten.
2. **Keys & Tokens** → **API tokens** → Token anlegen und **beide** Rechte ankreuzen, **read** und **deploy**.
3. Ihn hier als `DEPLOY_TOKEN` eintragen und ein letztes Mal von Hand deployen.

Beobachtet werden `my-home-api` und `my-home-web`. Andere kommen in `DEPLOY_REPOS`, als `Name/Repo` mit Leerzeichen getrennt.
Scheitert ein Deploy, versucht er es erst beim nächsten Push wieder. Der Token gehört nur in Coolify, nie in ein Repo.

## Wann das Auto zu sehen ist

- Es lädt oder ist angesteckt: Es steht da, mit Kabel.
- `AUTO_ANWESEND` meldet `off`, `not_home` oder `0`: Es ist weg. Geeignet sind z. B. eine Frigate-Kamera, die Autos
  erkennt, oder ein Gerätetracker.
- Kein Kabel und `OHNE_KABEL` ist `weg`: Es ist weg.
- Nichts davon bekannt: Es steht da, ohne Kabel.

## Aufbau

`logik.py` macht aus Messwerten das Bild · `quellen.py` und `sigen.py` fragen die Geräte ab · `verlauf.py` merkt sich Werte für die Statistiken · `geraete.py` fragt Server und Netzwerk ab ·
`main.py` Adressen und Einstellungen · `deploy.py` holt neue Versionen ·
`python -m pytest` testet alles ohne echte Geräte
