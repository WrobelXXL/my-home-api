"""Merkt sich die Messwerte, damit es Statistiken gibt. Die sonnenBatterie verrät ohne Anmeldung nur den Augenblick.

Alle fünf Minuten kommt der Mittelwert in eine kleine SQLite-Datei, das sind im Jahr etwa 10 MB.
"""
import asyncio, logging, sqlite3, time
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

log = logging.getLogger("uvicorn.error")
SCHRITT = 300                                                             # Sekunden je Eintrag
ANTEIL = SCHRITT / 3600                                                   # aus kW werden damit kWh
BEHALTEN = 800                                                            # Tage
SPALTEN = ("solar", "haushalt", "bezug", "einspeisung", "geladen", "entladen", "auto", "prozent", "ladestand")
ENERGIEN = SPALTEN[:7]
TAGE = {"woche": 7, "monat": 30}


def messwerte(d):
    """Aus der Antwort von /api/haus. Bezug und Einspeisung getrennt, sonst heben sie sich im Mittel auf"""
    def teil(wert, vorzeichen):
        return None if wert is None else max(0.0, wert * vorzeichen)
    netz, batterie = d["netz"]["kw"], d["batterie"]["kw"]
    return (d["solar"]["kw"], d["haushalt"]["kw"], teil(netz, 1), teil(netz, -1), teil(batterie, -1), teil(batterie, 1),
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
                db.execute(f"INSERT OR IGNORE INTO werte VALUES ({', '.join('?' * (len(SPALTEN) + 1))})", [self.fach, *mittel(reihen)])
                db.execute("DELETE FROM werte WHERE zeit < ?", [self.fach - BEHALTEN * 86400])
        except sqlite3.Error as e:
            log.warning("Verlauf nicht gespeichert: %s", e)

    def mitternacht(self, jetzt, vor=0):
        tag = datetime.fromtimestamp(jetzt, self.zone).date() - timedelta(days=vor)
        return int(datetime(tag.year, tag.month, tag.day, tzinfo=self.zone).timestamp())     # auch bei Sommerzeit richtig

    def lies(self, zeitraum="tag", jetzt=None):
        """tag: alle fünf Minuten in kW. woche und monat: Summen je Tag in kWh"""
        jetzt = int(jetzt or time.time())
        tage = TAGE.get(zeitraum, 1)
        von = self.mitternacht(jetzt, tage - 1)
        zeilen, seit = [], None
        if self.bereit:
            with closing(self.oeffne()) as db:
                zeilen = db.execute("SELECT * FROM werte WHERE zeit >= ? AND zeit <= ? ORDER BY zeit", [von, jetzt]).fetchall()
                seit = db.execute("SELECT MIN(zeit) FROM werte").fetchone()[0]
        if self.reihen and self.fach is not None and self.fach >= von and not (zeilen and zeilen[-1][0] == self.fach):
            zeilen.append((self.fach, *mittel(self.reihen)))              # was gerade erst gesammelt wird
            seit = seit or self.fach

        def summen(auswahl):
            return {s: round(sum(z[i] or 0 for z in auswahl) * ANTEIL, 2) for i, s in enumerate(ENERGIEN, 1)}

        if tage == 1:
            punkte = [{"zeit": z[0], **dict(zip(SPALTEN, z[1:]))} for z in zeilen]
        else:
            grenzen = [self.mitternacht(jetzt, i) for i in range(tage - 1, -1, -1)] + [jetzt + 1]
            punkte = []
            for a, b in zip(grenzen, grenzen[1:]):
                auswahl = [z for z in zeilen if a <= z[0] < b]
                punkte.append({"zeit": a, **(summen(auswahl) if auswahl else dict.fromkeys(ENERGIEN))})
        return {"zeitraum": zeitraum if tage > 1 else "tag", "von": von, "bis": self.mitternacht(jetzt, -1), "schritt": SCHRITT, "seit": seit,
                "punkte": punkte, "summen": summen(zeilen) if zeilen else None}

    async def laufe(self, hole, pause=10):
        while True:
            await asyncio.sleep(pause)
            self.merke(hole())
