"""Merkt sich die Messwerte, damit es Statistiken gibt. Die sonnenBatterie verrät ohne Anmeldung nur den Augenblick.

Alle fünf Minuten kommt der Mittelwert in eine kleine SQLite-Datei, das sind im Jahr etwa 20 MB.
"""
import asyncio, logging, sqlite3, time
from contextlib import closing
from datetime import date, datetime, timedelta
from pathlib import Path

log = logging.getLogger("uvicorn.error")
SCHRITT = 300                                                             # Sekunden je Eintrag
ANTEIL = SCHRITT / 3600                                                   # aus kW werden damit kWh
BEHALTEN = 3660                                                           # Tage, also zehn Jahre
ENERGIEN = ("solar", "haushalt", "direkt", "bezug", "einspeisung", "geladen", "entladen", "auto")
SPALTEN = (*ENERGIEN, "prozent", "ladestand")
# Direkt heißt: vom Dach sofort ins Haus. Die ersten Einträge haben die Spalte noch nicht, dort reicht der Mittelwert
LESEN = ["COALESCE(direkt, MIN(solar, haushalt))" if s == "direkt" else s for s in SPALTEN]


def messwerte(d):
    """Aus der Antwort von /api/haus. Bezug und Einspeisung getrennt, sonst heben sie sich im Mittel auf"""
    def teil(wert, vorzeichen):
        return None if wert is None else max(0.0, wert * vorzeichen)
    netz, batterie, solar, haushalt = d["netz"]["kw"], d["batterie"]["kw"], d["solar"]["kw"], d["haushalt"]["kw"]
    direkt = None if solar is None or haushalt is None else max(0.0, min(solar, haushalt))
    return (solar, haushalt, direkt, teil(netz, 1), teil(netz, -1), teil(batterie, -1), teil(batterie, 1),
            d["auto"]["kw"], d["batterie"]["prozent"], d["auto"]["ladestand"])


def mittel(reihen):
    spalten = ([w for w in s if w is not None] for s in zip(*reihen))
    return [round(sum(s) / len(s), 3) if s else None for s in spalten]


class Verlauf:
    def __init__(self, datei, zone):
        self.datei, self.zone, self.fach, self.reihen = Path(datei), zone, None, []
        try:
            self.datei.parent.mkdir(parents=True, exist_ok=True)
            with closing(self.oeffne()) as db, db:
                db.execute(f"CREATE TABLE IF NOT EXISTS werte (zeit INTEGER PRIMARY KEY, {', '.join(f'{s} REAL' for s in SPALTEN)})")
                da = {z[1] for z in db.execute("PRAGMA table_info(werte)")}
                for neu in (s for s in SPALTEN if s not in da):           # Datei aus einer älteren Version
                    db.execute(f"ALTER TABLE werte ADD COLUMN {neu} REAL")
            self.bereit = True
        except (OSError, sqlite3.Error) as e:                             # ohne Speicherplatz geht nur der Verlauf nicht
            log.warning("Verlauf wird nicht gespeichert: %s", e)
            self.bereit = False

    def oeffne(self):
        return sqlite3.connect(self.datei, timeout=5)

    def merke(self, daten, jetzt=None):
        """Sammelt und schreibt, sobald die nächsten fünf Minuten anfangen"""
        fach = int(jetzt or time.time()) // SCHRITT * SCHRITT
        if self.fach is not None and fach != self.fach:
            self.schreibe()
        self.fach = fach
        if daten["verbunden"]:
            self.reihen.append(messwerte(daten))

    def schreibe(self):
        reihen, self.reihen = self.reihen, []
        if not reihen or not self.bereit:
            return
        try:
            with closing(self.oeffne()) as db, db:
                # Nach einem Neustart gibt es das Fach vielleicht schon, dann gilt der erste Eintrag
                db.execute(f"INSERT OR IGNORE INTO werte (zeit, {', '.join(SPALTEN)}) VALUES ({', '.join('?' * (len(SPALTEN) + 1))})", [self.fach, *mittel(reihen)])
                db.execute("DELETE FROM werte WHERE zeit < ?", [self.fach - BEHALTEN * 86400])
        except sqlite3.Error as e:
            log.warning("Verlauf nicht gespeichert: %s", e)

    def grenzen(self, zeitraum, zurueck, jetzt):
        """Anfang jedes Fachs und zum Schluss das Ende. Kalendertage, damit es auch bei Sommerzeit stimmt"""
        heute = datetime.fromtimestamp(jetzt, self.zone).date()
        if zeitraum == "jahr":
            tage = [date(heute.year - zurueck, m, 1) for m in range(1, 13)] + [date(heute.year - zurueck + 1, 1, 1)]
        elif zeitraum == "monat":
            n = heute.year * 12 + heute.month - 1 - zurueck
            erster, ende = date(n // 12, n % 12 + 1, 1), date((n + 1) // 12, (n + 1) % 12 + 1, 1)
            tage = [erster + timedelta(days=i) for i in range((ende - erster).days + 1)]
        else:
            anzahl = 7 if zeitraum == "woche" else 1
            erster = heute - timedelta(days=(heute.weekday() if anzahl == 7 else 0) + zurueck * anzahl)
            tage = [erster + timedelta(days=i) for i in range(anzahl + 1)]
        return [int(datetime(t.year, t.month, t.day, tzinfo=self.zone).timestamp()) for t in tage]

    def lies(self, zeitraum="tag", zurueck=0, jetzt=None):
        """tag: alle fünf Minuten in kW. woche und monat: Summen je Tag in kWh, jahr: je Monat.
        zurueck: 0 = jetzt, 1 = gestern, letzte Woche, letzter Monat oder letztes Jahr und so weiter"""
        jetzt = int(jetzt or time.time())
        grenzen = self.grenzen(zeitraum, zurueck, jetzt)
        von, bis = grenzen[0], grenzen[-1]
        frisch = [self.fach, *mittel(self.reihen)] if self.reihen and self.fach is not None else None     # was gerade erst gesammelt wird
        with closing(self.oeffne() if self.bereit else sqlite3.connect(":memory:")) as db:
            if not self.bereit:
                db.execute(f"CREATE TABLE werte (zeit INTEGER PRIMARY KEY, {', '.join(SPALTEN)})")
            felder = f"({', '.join(['zeit', *SPALTEN])})"
            if frisch:                                                    # nur für diese Abfrage, wird nicht gespeichert
                db.execute(f"INSERT OR IGNORE INTO werte {felder} VALUES ({', '.join('?' * len(frisch))})", frisch)
            seit = db.execute("SELECT MIN(zeit) FROM werte").fetchone()[0]
            summe = ", ".join(f"ROUND(SUM({LESEN[i]}) * {ANTEIL}, 2)" for i in range(len(ENERGIEN)))

            def fach(a, b):
                z = db.execute(f"SELECT {summe}, MIN(prozent), MAX(prozent) FROM werte WHERE zeit >= ? AND zeit < ?", [a, b]).fetchone()
                return dict(zip((*ENERGIEN, "prozent_min", "prozent_max"), z))
            if zeitraum == "tag":
                zeilen = db.execute(f"SELECT zeit, {', '.join(LESEN)} FROM werte WHERE zeit >= ? AND zeit < ? ORDER BY zeit", [von, bis])
                punkte = [dict(zip(("zeit", *SPALTEN), z)) for z in zeilen]
            else:
                punkte = [{"zeit": a, **fach(a, b)} for a, b in zip(grenzen, grenzen[1:])]
            summen = {k: v for k, v in fach(von, bis).items() if k in ENERGIEN}
        return {"zeitraum": zeitraum, "zurueck": zurueck, "von": von, "bis": bis, "schritt": SCHRITT, "seit": seit,
                "punkte": punkte, "summen": summen if any(v is not None for v in summen.values()) else None}

    async def laufe(self, hole, pause=10):
        while True:
            await asyncio.sleep(pause)
            self.merke(hole())
