"""Liest die Wallbox von Sigenergy über Modbus TCP, nur lesend. Die Adresse ist die des Wechselrichters.

Es gibt zwei Bauarten: die AC-Wallbox hat eine eigene Geräte-ID, das DC-Lademodul steckt im Wechselrichter und
kennt auch den Akkustand des Autos. Welche da ist, findet das Programm selbst heraus.
"""
import asyncio, logging, struct

log = logging.getLogger("uvicorn.error")
IDS = range(1, 11)                                                        # hier wird gesucht, wenn keine ID angegeben ist


class Abgelehnt(ValueError):
    """Das Gerät antwortet, kennt diese ID oder Adresse aber nicht"""


async def lies(leser, schreiber, geraet, adresse, anzahl):
    schreiber.write(struct.pack(">HHHBBHH", adresse, 0, 6, geraet, 4, adresse, anzahl))      # 4 = nur lesen
    await schreiber.drain()
    nummer, _, laenge = struct.unpack(">HHH", await leser.readexactly(6))
    d = await leser.readexactly(laenge)
    if d[1] & 0x80:
        raise Abgelehnt(f"Modbus-Fehler {d[2]}")
    if nummer != adresse or d[1] != 4 or d[2] != anzahl * 2 or len(d) != 3 + anzahl * 2:
        raise ValueError("unerwartete Modbus-Antwort")
    return d[3:]


# Zustand der AC-Wallbox nach IEC 61851. Start (0) und Fehler (6, 7) sagen nichts über das Auto
AC = {1: "A", 2: "B1", 3: "B2", 4: "connected", 5: "C2"}
# Zustand des DC-Moduls. Fehler (4, 9) und "nicht verfügbar" (7) bleiben unbekannt
DC = {0: "idle", 1: "connected", 2: "connected", 3: "charging", 5: "connected", 6: "connected", 8: "connected", 10: "connected"}


async def ac(leser, schreiber, geraet):
    zustand, _, watt = struct.unpack(">HIi", await lies(leser, schreiber, geraet, 32000, 5))
    return {"status": AC.get(zustand), "leistung": watt / 1000}


async def dc(leser, schreiber, geraet):
    d = await lies(leser, schreiber, geraet, 31500, 14)
    watt, prozent = struct.unpack(">iH", d[4:10])
    zustand, = struct.unpack(">H", d[26:28])
    status = DC.get(zustand)
    return {"status": status, "leistung": watt / 1000,
            "ladestand": prozent / 10 if status not in (None, "idle") and 0 < prozent <= 1000 else None}


def wallbox(host, geraet=None, port=502, frist=1.5):
    gefunden = None

    async def frage(art, nummer, frist):
        try:
            async with asyncio.timeout(4):
                leser, schreiber = await asyncio.open_connection(host, port)
        except OSError:                                                   # dann braucht es auch keine weitere ID
            raise ValueError("nicht erreichbar, Modbus TCP eingeschaltet?") from None
        try:
            async with asyncio.timeout(frist):
                return await art(leser, schreiber, nummer)
        finally:
            schreiber.close()

    async def hole():
        nonlocal gefunden
        if gefunden:
            return await frage(*gefunden, 4)
        geantwortet = False
        for art in (ac, dc):
            for nummer in ([geraet] if geraet else IDS):
                try:
                    werte = await frage(art, nummer, frist)
                except Abgelehnt:                                         # antwortet, hat dort aber keine Wallbox
                    geantwortet = True
                    continue
                except (TimeoutError, EOFError, ConnectionError):                          # manche Geräte schweigen bei fremder ID
                    continue
                gefunden = (art, nummer)
                log.info("Wallbox gefunden: %s, Geräte-ID %s", art.__name__.upper(), nummer)
                return werte
        raise ValueError("keine Wallbox gefunden" if geantwortet else "Modbus antwortet nicht")
    return hole
