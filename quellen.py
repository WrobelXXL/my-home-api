"""Holt die Messwerte, nur lesend: die sonnenBatterie direkt, auf Wunsch weitere aus Home Assistant."""
import asyncio, logging, time
import httpx

log = logging.getLogger("uvicorn.error")
HALTBAR = 60                  # so viele Sekunden gilt der letzte Wert noch, wenn eine Abfrage scheitert


class Quelle:
    def __init__(self, name, hole, leer, pause, haltbar=HALTBAR):
        self.name, self.hole, self.leer, self.pause, self.haltbar = name, hole, leer, pause, haltbar
        self.letzter, self.zeit, self.fehler = leer, None, None

    @property
    def wert(self):
        frisch = self.zeit is not None and time.monotonic() - self.zeit < self.haltbar
        return self.letzter if frisch else self.leer

    async def einmal(self):
        try:
            self.letzter = await self.hole()
            self.zeit = time.monotonic()
            if self.fehler:
                log.info("%s antwortet wieder", self.name)
            self.fehler = None
        except (httpx.HTTPError, OSError, EOFError, ValueError, KeyError, TypeError, AttributeError) as e:
            grund = f"HTTP {e.response.status_code}" if isinstance(e, httpx.HTTPStatusError) else str(e) if type(e) is ValueError and str(e) else type(e).__name__
            if grund != self.fehler:                                      # nicht alle 5 Sekunden dieselbe Zeile
                log.warning("%s antwortet nicht: %s", self.name, grund)
            self.fehler = grund

    async def laufe(self):
        while True:
            await self.einmal()
            await asyncio.sleep(self.pause)


def sonnen(client, host):
    async def hole():
        r = await client.get(f"http://{host}/api/v2/status")
        r.raise_for_status()
        d = r.json()
        # Nur Zahlen durchlassen, alles andere wäre später ein Rätsel
        werte = {k: float(d[k]) for k in ("Production_W", "Consumption_W", "GridFeedIn_W", "Pac_total_W", "USOC")}
        werte.update({k: float(d[k]) for k in ("RSOC", "RemainingCapacity_Wh", "Uac", "Fac") if isinstance(d.get(k), (int, float))})
        return werte | {"SystemStatus": str(d.get("SystemStatus") or ""), "OperatingMode": str(d.get("OperatingMode") or "")}
    return hole


def sonnen_batterie(client, host, token):
    """Die Ladezyklen verrät die Batterie nur mit ihrem API-Token"""
    async def hole():
        r = await client.get(f"http://{host}/api/v2/battery", headers={"Auth-Token": token})
        r.raise_for_status()
        return {"zyklen": int(float(r.json()["cyclecount"]))}
    return hole


def home_assistant(client, url, token, sensoren):
    """sensoren = {"leistung": "sensor.…", "status": …, "anwesend": …, "ladestand": …, "wetter": …}, leere werden ausgelassen"""
    async def einer(art, name):
        r = await client.get(f"{url.rstrip('/')}/api/states/{name}", headers={"Authorization": f"Bearer {token}"})
        if r.status_code == 404:
            log.warning("Home Assistant kennt %s nicht", name) if name not in gemeldet else None
            gemeldet.add(name)
            return art, None
        r.raise_for_status()
        d = r.json()
        if art in ("status", "anwesend", "wetter"):
            return art, d["state"]
        try:
            zahl = float(d["state"])
        except ValueError:                                                # "unavailable" und Ähnliches
            return art, None
        if art == "leistung" and str(d.get("attributes", {}).get("unit_of_measurement", "W")).lower() != "kw":
            zahl /= 1000
        return art, zahl

    gemeldet = set()

    async def hole():
        return dict(await asyncio.gather(*(einer(a, n) for a, n in sensoren.items() if n)))
    return hole
