"""python -m pytest   (braucht: pip install -r requirements.txt pytest)"""
import http.server, json, os, threading, time
from datetime import datetime, timezone
import pytest

SONNEN = {"Production_W": 5200, "Consumption_W": 900, "GridFeedIn_W": 1300, "Pac_total_W": -3000, "USOC": 64, "IP": "x"}
ZUSTAENDE = {
    "sensor.wb": {"state": "11000", "attributes": {"unit_of_measurement": "W"}},
    "sensor.wbs": {"state": "charging", "attributes": {}},
    "sensor.soc": {"state": "57.4", "attributes": {}},
}
kaputt = threading.Event()


class Ersatz(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        code, d = 404, {}
        if kaputt.is_set():
            code = 500
        elif self.path == "/api/v2/status":
            code, d = 200, SONNEN
        elif self.path.startswith("/api/states/"):
            if self.headers["Authorization"] != "Bearer nur-ein-test":
                code = 401
            elif (d := ZUSTAENDE.get(self.path.split("/")[-1])):
                code = 200
        self.send_response(code)
        self.end_headers()
        self.wfile.write(json.dumps(d or {}).encode())

    def log_message(self, *_):
        pass


server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Ersatz)
threading.Thread(target=server.serve_forever, daemon=True).start()
ORT = f"127.0.0.1:{server.server_port}"
os.environ.update(SONNEN_HOST=ORT, HA_URL=f"http://{ORT}/", HA_TOKEN="nur-ein-test", WALLBOX_LEISTUNG="sensor.wb",
                  WALLBOX_STATUS="sensor.wbs", AUTO_LADESTAND="sensor.soc", AUTO_ANWESEND="sensor.fehlt")

import main, quellen                                                      # noqa: E402
from fastapi.testclient import TestClient                                 # noqa: E402
from logik import auto, batterie, haus, sonnenhoehe                       # noqa: E402


def test_ganzer_weg():
    kaputt.clear()
    with TestClient(main.app) as c:
        for _ in range(50):
            d = c.get("/api/haus").json()
            if d["verbunden"] and d["auto"]["stecker"]:
                break
            time.sleep(0.1)
        assert d["solar"] == {"kw": 5.2} and d["haushalt"] == {"kw": 0.9}
        assert d["netz"] == {"kw": -1.3, "zustand": "einspeisung"}
        assert d["batterie"] == {"prozent": 64, "kw": -3.0, "zustand": "laedt", "balken": 4, "balken_max": 5, "leer": False}
        assert d["auto"] == {"da": True, "da_bekannt": True, "stecker": "laedt", "kw": 11.0, "ladestand": 57}


@pytest.mark.anyio
async def test_ausfall(monkeypatch):
    async def ja():
        return {"USOC": 5.0}

    async def nein():
        raise ValueError
    q = quellen.Quelle("Test", ja, None, 5)
    assert q.wert is None
    await q.einmal()
    q.hole = nein
    await q.einmal()
    assert q.wert == {"USOC": 5.0} and q.fehler                           # kurz weg: alter Wert bleibt
    monkeypatch.setattr(quellen, "HALTBAR", 0)
    assert q.wert is None                                                 # länger weg: nichts Altes zeigen


@pytest.fixture
def anyio_backend():
    return "asyncio"


def test_ohne_alles():
    d = haus(None, {}, 0.0)
    assert not d["verbunden"] and d["solar"]["kw"] is None and d["netz"] == {"kw": None, "zustand": None}
    assert d["batterie"]["balken"] is None and d["auto"]["da"] and not d["auto"]["da_bekannt"]


@pytest.mark.parametrize("prozent,balken,leer", [(0, 1, True), (9, 1, True), (10, 1, False), (20, 1, False), (21, 2, False), (55, 3, False), (100, 5, False), (104, 5, False)])
def test_balken(prozent, balken, leer):
    b = batterie(prozent, 0.0)
    assert (b["balken"], b["leer"], b["zustand"]) == (balken, leer, "ruht")


@pytest.mark.parametrize("leistung,status,anwesend,stecker,da", [
    (11, "x", None, "laedt", True), (0, "charging", None, "angesteckt", True), (0, "Connected", None, "angesteckt", True),
    (0, "disconnected", None, "frei", None), (0, "A", "not_home", "frei", False), (0, "B2", "not_home", "angesteckt", True),
    (None, "C2", None, "laedt", True), (None, "unavailable", None, None, None), (None, "Not connected", "home", "frei", True),
    (None, None, "off", None, False), (None, None, "on", None, True), (None, None, "0", None, False), (None, None, "1", None, True),
    (None, None, "unavailable", None, None), (None, None, "Büro", None, True), (0, None, None, None, None),
])
def test_auto(leistung, status, anwesend, stecker, da):
    a = auto(leistung, status, anwesend)
    assert a["stecker"] == stecker and (a["da"] if a["da_bekannt"] else None) == da
    assert a["da"] == (da is not False)


def test_sonne():
    def um(*z):
        return sonnenhoehe(51.2, 10.4, datetime(*z, tzinfo=timezone.utc))
    assert um(2026, 6, 21, 11, 20) == pytest.approx(62.2, abs=0.5)        # höchster Stand im Sommer
    assert um(2026, 12, 21, 11, 16) == pytest.approx(15.4, abs=0.5)       # und im Winter
    assert um(2026, 12, 21, 23, 0) < -50
