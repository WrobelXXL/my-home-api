"""API für das Haus: holt die Messwerte und sagt der Webseite, was sie zeigen soll.

  GET /api/haus   Solar, Haushalt, Netz, Batterie, Auto, Sonnenstand und Wetter
"""
import asyncio, os
from contextlib import asynccontextmanager
import httpx
from fastapi import FastAPI, Response
from logik import haus, sonnenstand
from quellen import Quelle, home_assistant, sonnen
from sigen import wallbox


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
ha = None
if wert("HA_URL") and wert("HA_TOKEN") and any(SENSOREN.values()):
    ha = Quelle("Home Assistant", home_assistant(client, wert("HA_URL"), wert("HA_TOKEN"), SENSOREN), {}, pause=5)
    quellen.append(ha)

sigen = None
if wert("SIGEN_HOST"):
    sigen = Quelle("Die Wallbox", wallbox(wert("SIGEN_HOST"), int(wert("SIGEN_WALLBOX_ID", "0")), int(wert("SIGEN_PORT", "502"))), {}, pause=5)
    quellen.append(sigen)
OHNE_KABEL_WEG = wert("OHNE_KABEL", "da").lower() == "weg"


@asynccontextmanager
async def leben(_):
    aufgaben = [asyncio.create_task(q.laufe()) for q in quellen]
    yield
    for a in aufgaben:
        a.cancel()
    await client.aclose()


app = FastAPI(lifespan=leben, docs_url=None, redoc_url=None, openapi_url=None)


@app.get("/api/haus")
async def lies(antwort: Response):
    antwort.headers["Cache-Control"] = "no-store"
    fahrzeug = dict(ha.wert if ha else {})
    fahrzeug.update({k: v for k, v in (sigen.wert if sigen else {}).items() if v is not None})    # direkt gelesen geht vor
    wetter = fahrzeug.pop("wetter", None)
    sonne, steigt = sonnenstand(BREITE, LAENGE)
    return haus(batterie.wert, fahrzeug, sonne, OHNE_KABEL_WEG, steigt, wetter)
