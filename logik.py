"""Aus Messwerten wird das Bild vom Haus. Hier steht die ganze Logik, ohne Netzwerk und gut zu testen."""
import math
from datetime import datetime, timedelta, timezone

RUHE_KW = 0.05                # darunter gilt eine Leistung als "aus"
BALKEN = 5
LEER_AB = 10                  # unter so viel Prozent wird die Batterie rot


def kw(watt):
    return None if watt is None else round(watt / 1000, 2) + 0.0         # + 0.0 macht aus -0.0 eine 0.0


def richtung(wert, plus, minus):
    """+3 kW -> plus, -3 kW -> minus, fast nichts -> ruht"""
    if wert is None:
        return None
    return "ruht" if abs(wert) < RUHE_KW else plus if wert > 0 else minus


def batterie(prozent, leistung):
    """leistung in kW, + = gibt Strom ab, - = lädt"""
    if prozent is not None:
        prozent = max(0, min(100, round(prozent)))
    return {
        "prozent": prozent,
        "kw": leistung,
        "zustand": richtung(leistung, "entlaedt", "laedt"),
        # Mindestens ein Balken, damit man auch bei 0 % das Rot sieht
        "balken": None if prozent is None else max(1, math.ceil(prozent / 100 * BALKEN)),
        "balken_max": BALKEN,
        "leer": None if prozent is None else prozent < LEER_AB,
    }


BETRIEBSART = {"1": "Manuell", "2": "Eigenverbrauch", "10": "Zeitsteuerung"}


def speicher(s):
    """Inhalt und Größe der Batterie in kWh, dazu wie viele Stunden sie noch lädt oder reicht"""
    inhalt, stand, leistung = s.get("RemainingCapacity_Wh"), s.get("RSOC"), kw(s.get("Pac_total_W"))
    if inhalt is None or not stand or stand < 3:                          # aus fast nichts lässt sich nichts hochrechnen
        return {"inhalt_kwh": kw(inhalt), "groesse_kwh": None, "stunden": None}
    groesse, prozent, stunden = inhalt / stand / 10, s.get("USOC"), None
    if prozent is not None and leistung is not None and abs(leistung) >= 0.1:
        stunden = groesse * (prozent if leistung > 0 else 100 - prozent) / 100 / abs(leistung)
    return {"inhalt_kwh": kw(inhalt), "groesse_kwh": round(groesse, 1), "stunden": None if not stunden or stunden > 48 else round(stunden, 1)}


# ---------- Auto und Wallbox ----------

UNBEKANNT = {"", "unknown", "unavailable", "none"}
LAEDT = {"charging", "c", "c1", "c2", "d", "d1", "d2", "laden", "lädt", "laedt"}
FREI = {"a", "a1", "a2", "available", "disconnected", "not connected", "not_connected", "unplugged", "idle", "off",
        "false", "frei", "standby", "nicht angesteckt", "nicht verbunden", "getrennt", "no vehicle", "ready"}
WEG = {"not_home", "off", "false", "away", "abwesend", "weg", "clear"}


def sauber(text):
    t = str(text if text is not None else "").strip().lower()
    return None if t in UNBEKANNT else t


def auto(leistung=None, status=None, anwesend=None, ladestand=None, ohne_kabel_weg=False):
    """leistung der Wallbox in kW, status = ihr Text, anwesend = Zustand eines Sensors für das Auto.
    ohne_kabel_weg: Wer daheim immer ansteckt, kann "kein Kabel" als "weggefahren" werten"""
    status, anwesend = sauber(status), sauber(anwesend)
    if leistung is not None and leistung >= RUHE_KW:
        stecker = "laedt"
    elif status is None:
        stecker = None
    elif status in FREI:
        stecker = "frei"
    elif status in LAEDT:
        stecker = "laedt" if leistung is None else "angesteckt"           # meldet Laden, es fließt aber nichts
    else:
        stecker = "angesteckt"

    if stecker in ("laedt", "angesteckt"):
        da = True                                                         # am Kabel heißt: steht im Carport
    elif anwesend is None:
        da = False if ohne_kabel_weg and stecker == "frei" else None
    else:
        try:
            da = float(anwesend) > 0                                      # z. B. die Anzahl Autos aus Frigate
        except ValueError:
            da = anwesend not in WEG
    return {
        "da": da is not False,                                            # unbekannt: lieber zeigen
        "da_bekannt": da is not None,
        "stecker": stecker,
        "kw": leistung,
        "ladestand": None if ladestand is None else round(ladestand),
    }


# ---------- Tag und Nacht ----------


def sonnenhoehe(breite, laenge, jetzt=None):
    """Höhe der Sonne in Grad, unter 0 ist sie untergegangen. Auf etwa ein halbes Grad genau"""
    t = (jetzt or datetime.now(timezone.utc)).timestamp() / 86400 - 10957.5   # Tage seit 1.1.2000, 12 Uhr
    g = math.radians(357.529 + 0.98560028 * t)
    l = math.radians(280.459 + 0.98564736 * t + 1.915 * math.sin(g) + 0.020 * math.sin(2 * g))
    e = math.radians(23.439)
    rekt = math.atan2(math.cos(e) * math.sin(l), math.cos(l))
    dekl = math.asin(math.sin(e) * math.sin(l))
    stunde = math.radians((280.46062 + 360.98564737 * t + laenge) % 360) - rekt
    b = math.radians(breite)
    return round(math.degrees(math.asin(math.sin(b) * math.sin(dekl) + math.cos(b) * math.cos(dekl) * math.cos(stunde))), 1)


def sonnenstand(breite, laenge, jetzt=None):
    """Höhe der Sonne und ob sie gerade steigt, also ob es Morgen oder Abend ist"""
    jetzt = jetzt or datetime.now(timezone.utc)
    hoehe = sonnenhoehe(breite, laenge, jetzt)
    return hoehe, sonnenhoehe(breite, laenge, jetzt + timedelta(minutes=20)) > hoehe


# ---------- Alles zusammen ----------


def haus(sonnen, fahrzeug, sonne, ohne_kabel_weg=False, steigt=None, wetter=None):
    """sonnen = Antwort der sonnenBatterie oder None, fahrzeug = Werte von Wallbox und Auto, siehe auto(),
    wetter = Zustand einer Wetter-Entität aus Home Assistant, z. B. rainy"""
    s = sonnen or {}
    netz = s.get("GridFeedIn_W")
    netz = kw(None if netz is None else -netz)                             # wir zählen Bezug positiv
    return {
        "verbunden": sonnen is not None,
        "sonne": sonne,
        "steigt": steigt,
        "wetter": sauber(wetter),
        "solar": {"kw": None if s.get("Production_W") is None else max(0.0, kw(s["Production_W"]))},
        "haushalt": {"kw": kw(s.get("Consumption_W"))},
        "netz": {"kw": netz, "zustand": richtung(netz, "bezug", "einspeisung")},
        "batterie": batterie(s.get("USOC"), kw(s.get("Pac_total_W"))) | speicher(s),
        "technik": {"volt": s.get("Uac"), "hertz": None if s.get("Fac") is None else round(s["Fac"], 2),
                    "am_netz": s["SystemStatus"].lower() == "ongrid" if s.get("SystemStatus") else None,
                    "betriebsart": BETRIEBSART.get(s.get("OperatingMode"))},
        "auto": auto(**fahrzeug, ohne_kabel_weg=ohne_kabel_weg),
    }
