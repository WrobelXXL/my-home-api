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
| `HA_URL` | Adresse von Home Assistant, z. B. `http://192.168.1.10:8123` | für Wallbox und Auto |
| `HA_TOKEN` | Home Assistant → Profil → Sicherheit → **Langlebige Zugriffstoken** | für Wallbox und Auto |
| `WALLBOX_LEISTUNG` | Sensor mit der Ladeleistung in W oder kW | freiwillig |
| `WALLBOX_STATUS` | Sensor mit dem Zustand, z. B. `charging`, `connected`, `A`, `B`, `C` | freiwillig |
| `AUTO_ANWESEND` | Sensor, der sagt, ob das Auto da ist | freiwillig |
| `AUTO_LADESTAND` | Sensor mit dem Akkustand des Autos in Prozent | freiwillig |
| `BREITENGRAD`, `LAENGENGRAD` | Wohnort, für Tag und Nacht | freiwillig |

3. **Deploy**. Eine Domain braucht die API nicht, sie läuft auf Port 8091 (`API_PORT`).

Die sonnenBatterie sollte im Router eine feste IP-Adresse haben. Die API hat keinen Login und gehört nur ins Heimnetz.

## Wann das Auto zu sehen ist

- Es lädt oder ist angesteckt: Es steht da, mit Kabel.
- `AUTO_ANWESEND` meldet `off`, `not_home` oder `0`: Es ist weg. Geeignet sind z. B. eine Frigate-Kamera, die Autos
  erkennt, oder ein Gerätetracker.
- Nichts davon bekannt: Es steht da, ohne Kabel.

## Aufbau

`logik.py` macht aus Messwerten das Bild · `quellen.py` fragt die Geräte ab · `main.py` Adressen und Einstellungen ·
`python -m pytest` testet alles ohne echte Geräte
