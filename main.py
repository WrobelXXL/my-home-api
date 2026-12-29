"""API für das Haus: holt die Messwerte und sagt der Webseite, was sie zeigen soll.

  GET /api/haus                         Solar, Haushalt, Netz, Batterie, Auto, Technik, Sonnenstand und Wetter
  GET /api/verlauf?zeitraum=tag         heute alle fünf Minuten in kW, mit woche oder monat die Summen je Tag in kWh,
                                        mit jahr je Monat. zurueck=1 zeigt gestern, die letzte Woche und so weiter
  GET /api/server                       Server, Raspberry Pi, NAS, Router und Switch: läuft es, Last, Temperatur, Platten, Backup
  GET /api/server/verlauf?geraet=nas    CPU, RAM, Temperatur und Netz der letzten 24 Stunden, mit zeitraum=woche oder monat länger
"""
import asyncio, os
from contextlib import asynccontextmanager
from typing import Literal
from zoneinfo import ZoneInfo
import httpx
from fastapi import FastAPI, Query, Response
from geraete import Geraetepark
from logik import haus, sonnenstand
from quellen import Quelle, home_assistant, sonnen, sonnen_batterie
from sigen import wallbox
from verlauf import Verlauf


def wert(name, sonst=""):
    return os.environ.get(name, "").strip() or sonst


SONNEN_HOST = wert("SONNEN_HOST")
if not SONNEN_HOST:
    raise SystemExit("SONNEN_HOST fehlt, das ist die Adresse der sonnenBatterie im Heimnetz")
BREITE, LAENGE = float(wert("BREITENGRAD", "51.2")), float(wert("LAENGENGRAD", "10.4"))
SENSOREN = {
    "leistung": wert("WALLBOX_LEISTUNG"),
    "status": wert("WALLBOX_STATUS"),
    "anwesend": wert("AUTO_ANWESEND"),
    "ladestand": wert("AUTO_LADESTAND"),
    "wetter": wert("WETTER"),
}

client = httpx.AsyncClient(timeout=4, trust_env=False)
batterie = Quelle("Die sonnenBatterie", sonnen(client, SONNEN_HOST), None, pause=5)
quellen = [batterie]
zyklen = None
if wert("SONNEN_TOKEN"):
    zyklen = Quelle("Die Ladezyklen", sonnen_batterie(client, SONNEN_HOST, wert("SONNEN_TOKEN")), {}, pause=900, haltbar=86400)
    quellen.append(zyklen)
ha = None
if wert("HA_URL") and wert("HA_TOKEN") and any(SENSOREN.values()):
    ha = Quelle("Home Assistant", home_assistant(client, wert("HA_URL"), wert("HA_TOKEN"), SENSOREN), {}, pause=5)
    quellen.append(ha)

sigen = None
if wert("SIGEN_HOST"):
    sigen = Quelle("Die Wallbox", wallbox(wert("SIGEN_HOST"), int(wert("SIGEN_WALLBOX_ID", "0")), int(wert("SIGEN_PORT", "502"))), {}, pause=5)
    quellen.append(sigen)
OHNE_KABEL_WEG = wert("OHNE_KABEL", "da").lower() == "weg"
park = Geraetepark(client, wert)
verlauf = Verlauf(wert("VERLAUF_DATEI", "/daten/verlauf.db"), ZoneInfo(wert("ZEITZONE", "Europe/Berlin")))


def stand():
    fahrzeug = dict(ha.wert if ha else {})
    fahrzeug.update({k: v for k, v in (sigen.wert if sigen else {}).items() if v is not None})    # direkt gelesen geht vor
    wetter = fahrzeug.pop("wetter", None)
    sonne, steigt = sonnenstand(BREITE, LAENGE)
    d = haus(batterie.wert, fahrzeug, sonne, OHNE_KABEL_WEG, steigt, wetter)
    d["batterie"]["zyklen"] = zyklen.wert.get("zyklen") if zyklen else None
    return d


@asynccontextmanager
async def leben(_):
    aufgaben = [asyncio.create_task(q.laufe()) for q in quellen] + [asyncio.create_task(verlauf.laufe(stand))] + [asyncio.create_task(a) for a in park.aufgaben()]
    yield
    for a in aufgaben:
        a.cancel()
    park.gedaechtnis.schreibe()
    verlauf.schreibe()                                                    # beim Neustart geht so nichts verloren
    await client.aclose()


app = FastAPI(lifespan=leben, docs_url=None, redoc_url=None, openapi_url=None)


@app.get("/api/haus")
async def lies(antwort: Response):
    antwort.headers["Cache-Control"] = "no-store"
    return stand()


@app.get("/api/verlauf")
def lies_verlauf(antwort: Response, zeitraum: Literal["tag", "woche", "monat", "jahr"] = "tag", zurueck: int = Query(0, ge=0, le=3660)):
    antwort.headers["Cache-Control"] = "no-store"
    return verlauf.lies(zeitraum, zurueck)


@app.get("/api/server")
def lies_server(antwort: Response):
    antwort.headers["Cache-Control"] = "no-store"
    return park.stand()


@app.get("/api/server/verlauf")
def lies_serververlauf(antwort: Response, geraet: Literal["server", "raspi", "nas", "router", "switch"], zeitraum: Literal["stunden", "woche", "monat"] = "stunden"):
    antwort.headers["Cache-Control"] = "no-store"
    return park.gedaechtnis.lies(geraet, zeitraum)
