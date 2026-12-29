"""python -m pytest   (braucht: pip install -r requirements.txt pytest)"""
import asyncio, http.server, json, os, struct, tempfile, threading, time
from datetime import datetime, timezone
import pytest

SONNEN = {"Production_W": 5200, "Consumption_W": 900, "GridFeedIn_W": 1300, "Pac_total_W": -3000, "USOC": 64, "IP": "x",
          "RSOC": 66, "RemainingCapacity_Wh": 6600, "Uac": 236.0, "Fac": 49.978, "SystemStatus": "OnGrid", "OperatingMode": "2"}
ZUSTAENDE = {
    "sensor.wb": {"state": "11000", "attributes": {"unit_of_measurement": "W"}},
    "sensor.wbs": {"state": "charging", "attributes": {}},
    "weather.haus": {"state": "Lightning-Rainy", "attributes": {}},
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
        elif self.path == "/api/v2/battery" and self.headers["Auth-Token"] == "auch-ein-test":
            code, d = 200, {"cyclecount": 1827.0}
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
ORDNER = os.path.join(tempfile.mkdtemp(), "daten")
os.environ.update(VERLAUF_DATEI=os.path.join(ORDNER, "verlauf.db"), GERAETE_DATEI=os.path.join(ORDNER, "geraete.db"), SONNEN_HOST=ORT, SONNEN_TOKEN="auch-ein-test", HA_URL=f"http://{ORT}/", HA_TOKEN="nur-ein-test", WALLBOX_LEISTUNG="sensor.wb",
                  WALLBOX_STATUS="sensor.wbs", AUTO_LADESTAND="sensor.soc", AUTO_ANWESEND="sensor.fehlt",
                  WETTER="weather.haus")

import main, quellen, sigen                                                      # noqa: E402
from fastapi.testclient import TestClient                                 # noqa: E402
from logik import auto, batterie, haus, sonnenhoehe, sonnenstand                       # noqa: E402


def test_ganzer_weg():
    kaputt.clear()
    with TestClient(main.app) as c:
        for _ in range(50):
            d = c.get("/api/haus").json()
            if d["verbunden"] and d["auto"]["stecker"] and d["batterie"]["zyklen"]:
                break
            time.sleep(0.1)
        assert d["solar"] == {"kw": 5.2} and d["haushalt"] == {"kw": 0.9}
        assert d["netz"] == {"kw": -1.3, "zustand": "einspeisung"}
        assert d["batterie"] == {"prozent": 64, "kw": -3.0, "zustand": "laedt", "balken": 4, "balken_max": 5, "leer": False,
                                 "inhalt_kwh": 6.6, "groesse_kwh": 10.0, "stunden": 1.2, "zyklen": 1827}
        assert d["technik"] == {"volt": 236.0, "hertz": 49.98, "am_netz": True, "betriebsart": "Eigenverbrauch"}
        assert c.get("/api/verlauf?zeitraum=quark").status_code == 422 and c.get("/api/verlauf?zeitraum=jahr&zurueck=1").json()["summen"] is None and c.get("/api/verlauf?zurueck=-1").status_code == 422 and c.get("/api/verlauf").json()["zeitraum"] == "tag"
        assert d["auto"] == {"da": True, "da_bekannt": True, "stecker": "laedt", "kw": 11.0, "ladestand": 57}
        assert d["wetter"] == "lightning-rainy" and d["steigt"] in (True, False)


@pytest.mark.anyio
async def test_ausfall():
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
    q.haltbar = 0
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


def test_ohne_kabel():
    assert not auto(0, "A", ohne_kabel_weg=True)["da"] and auto(0, "B2", ohne_kabel_weg=True)["da"]
    assert auto(0, "A", "home", ohne_kabel_weg=True)["da"] and auto(ohne_kabel_weg=True)["da"]


class Modbus:
    """Ersatz für den Wechselrichter: geraete = {ID: {Adresse: Register}}, alles andere lehnt er ab"""
    def __init__(self, geraete, schweigt=False):
        self.geraete, self.fragen, self.schweigt = geraete, [], schweigt

    async def __aenter__(self):
        self.server = await asyncio.start_server(self.antworte, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *_):
        self.server.close()

    async def antworte(self, r, w):
        try:
            while True:
                nr, _, _, geraet, code, adresse, n = struct.unpack(">HHHBBHH", await r.readexactly(12))
                self.fragen.append((geraet, code, adresse))
                reg = self.geraete.get(geraet, {})
                if all(a in reg for a in range(adresse, adresse + n)):
                    d = bytes([geraet, code, n * 2]) + b"".join(reg[a].to_bytes(2) for a in range(adresse, adresse + n))
                elif self.schweigt:
                    continue
                else:
                    d = bytes([geraet, code | 0x80, 2])
                w.write(struct.pack(">HHH", nr, 0, len(d)) + d)
        except (EOFError, OSError):
            pass
        finally:
            w.close()


@pytest.mark.anyio
@pytest.mark.parametrize("zustand,watt,stecker", [(5, 11040, "laedt"), (5, 0, "angesteckt"), (4, 0, "angesteckt"), (3, 0, "angesteckt"),
                                                  (2, 0, "angesteckt"), (1, 0, "frei"), (0, 0, None), (7, 0, None)])
async def test_ac_wallbox(zustand, watt, stecker):
    async with Modbus({1: {30578: 1}, 3: {32000: zustand, 32001: 1, 32002: 2, 32003: watt >> 16, 32004: watt & 0xffff}}) as m:
        hole = sigen.wallbox("127.0.0.1", port=m.port)
        werte = await hole()
        assert werte["leistung"] == watt / 1000 and auto(**werte)["stecker"] == stecker
        m.fragen.clear()
        await hole()
        assert m.fragen == [(3, 4, 32000)]                                # gefunden: nur noch eine Frage, nur lesend


@pytest.mark.anyio
async def test_dc_modul():
    reg = dict.fromkeys(range(31500, 31514), 0) | {31503: 9500, 31504: 573, 31513: 3}
    async with Modbus({2: reg}) as m:
        a = auto(**await sigen.wallbox("127.0.0.1", port=m.port)())
        assert (a["stecker"], a["kw"], a["ladestand"], a["da"]) == ("laedt", 9.5, 57, True)
        reg.update({31503: 0, 31504: 0, 31513: 0})
        a = auto(**await sigen.wallbox("127.0.0.1", 2, m.port)())
        assert (a["stecker"], a["ladestand"], a["da_bekannt"]) == ("frei", None, False)


@pytest.mark.anyio
async def test_wallbox_fehlt():
    async with Modbus({}) as m:
        q = quellen.Quelle("Test", sigen.wallbox("127.0.0.1", port=m.port), {}, 5)
        await q.einmal()
        assert q.wert == {} and q.fehler == "keine Wallbox gefunden"
    async with Modbus({4: {32000: 4, 32001: 0, 32002: 0, 32003: 0, 32004: 0}}, schweigt=True) as m:
        assert (await sigen.wallbox("127.0.0.1", port=m.port, frist=.1)())["status"] == "connected"
        q = quellen.Quelle("Test", sigen.wallbox("127.0.0.1", 9, m.port, .1), {}, 5)
        await q.einmal()
        assert q.wert == {} and q.fehler == "Modbus antwortet nicht"
    q = quellen.Quelle("Test", sigen.wallbox("127.0.0.1", port=1), {}, 5)
    await q.einmal()
    assert q.wert == {} and q.fehler.startswith("nicht erreichbar")


def test_sonne():
    def um(*z):
        return sonnenhoehe(51.2, 10.4, datetime(*z, tzinfo=timezone.utc))
    assert um(2026, 6, 21, 11, 20) == pytest.approx(62.2, abs=0.5)        # höchster Stand im Sommer
    assert um(2026, 12, 21, 11, 16) == pytest.approx(15.4, abs=0.5)       # und im Winter
    assert um(2026, 12, 21, 23, 0) < -50


@pytest.mark.parametrize("stunde, steigt", [(7, True), (10, True), (13, False), (18, False), (23, False), (2, True)])
def test_morgen_oder_abend(stunde, steigt):
    assert sonnenstand(51.2, 10.4, datetime(2026, 6, 21, stunde, tzinfo=timezone.utc))[1] is steigt


def test_ohne_wetter():
    assert haus(None, {}, 5)["wetter"] is None and haus(None, {}, 5, wetter="unavailable")["wetter"] is None
