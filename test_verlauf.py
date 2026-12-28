import sqlite3
from datetime import datetime
from zoneinfo import ZoneInfo
import pytest
from logik import haus, speicher
from verlauf import Verlauf

BERLIN = ZoneInfo("Europe/Berlin")


def daten(solar=3000, netz=0, batterie=0, prozent=50):
    return haus({"Production_W": solar, "Consumption_W": 600, "GridFeedIn_W": netz, "Pac_total_W": batterie, "USOC": prozent}, {}, 10)


def um(*zeit):
    return int(datetime(*zeit, tzinfo=BERLIN).timestamp())


@pytest.fixture
def v(tmp_path):
    return Verlauf(tmp_path / "neu" / "v.db", BERLIN)


def fuelle(v, von, bis, **werte):
    for t in range(von, bis, 60):
        v.merke(daten(**werte), t)


def test_ein_tag(v):
    a = um(2026, 6, 1, 12)
    fuelle(v, a, a + 3600, solar=3000, netz=1000, batterie=-1400)
    d = v.lies("tag", jetzt=a + 3600)
    assert len(d["punkte"]) == 12 and d["punkte"][0]["solar"] == 3 and d["seit"] == a
    assert d["summen"] == {"solar": 3.0, "haushalt": 0.6, "direkt": 0.6, "bezug": 0, "einspeisung": 1.0, "geladen": 1.4, "entladen": 0, "auto": None}
    assert d["von"] == um(2026, 6, 1) and d["bis"] == um(2026, 6, 2)


def test_bezug_und_einspeisung_heben_sich_nicht_auf(v):
    a = um(2026, 6, 1, 12)
    for i in range(10):
        v.merke(daten(netz=1000 if i % 2 else -1000), a + i * 30)
    p = v.lies("tag", jetzt=a + 299)["punkte"][0]
    assert p["bezug"] == p["einspeisung"] == 0.5


def test_woche_mit_luecke_und_sommerzeit(v):
    fuelle(v, um(2026, 3, 27, 12), um(2026, 3, 27, 13))
    fuelle(v, um(2026, 3, 29, 0), um(2026, 3, 29, 23, 55))                # dieser Tag hat nur 23 Stunden
    montag = um(2026, 3, 30, 8)
    d = v.lies("woche", 1, montag)
    assert [datetime.fromtimestamp(p["zeit"], BERLIN).hour for p in d["punkte"]] == [0] * 7
    assert [p["solar"] for p in d["punkte"]] == [None, None, None, None, 3.0, None, 68.75] and d["summen"]["solar"] == 71.75
    assert d["von"] == um(2026, 3, 23) and d["bis"] == um(2026, 3, 30)
    diese = v.lies("woche", jetzt=montag)
    assert diese["von"] == um(2026, 3, 30) and diese["summen"] is None and diese["seit"] == um(2026, 3, 27, 12)
    assert len(v.lies("monat", jetzt=montag)["punkte"]) == 31 and len(v.lies("monat", 1, montag)["punkte"]) == 28


def test_jahr_und_blaettern(v):
    fuelle(v, um(2025, 12, 31, 12), um(2025, 12, 31, 13))
    fuelle(v, um(2026, 1, 1, 12), um(2026, 1, 1, 14), prozent=20)
    fuelle(v, um(2026, 1, 2, 12), um(2026, 1, 2, 13), prozent=90)
    jetzt = um(2026, 1, 2, 13)
    d = v.lies("jahr", jetzt=jetzt)
    assert len(d["punkte"]) == 12 and d["punkte"][0]["solar"] == 9 and d["punkte"][1]["solar"] is None
    assert (d["punkte"][0]["prozent_min"], d["punkte"][0]["prozent_max"]) == (20, 90)
    assert v.lies("jahr", 1, jetzt)["summen"]["solar"] == 3 and v.lies("jahr", 1, jetzt)["bis"] == um(2026, 1, 1)
    assert v.lies("monat", 1, jetzt)["punkte"][30]["solar"] == 3
    assert v.lies("tag", 1, jetzt)["summen"]["solar"] == 6 and len(v.lies("tag", 1, jetzt)["punkte"]) == 24
    assert v.lies("tag", 3, jetzt)["summen"] is None


def test_direkt(v):
    a = um(2026, 6, 1, 12)
    for i in range(10):
        v.merke(daten(solar=2000 if i % 2 else 0), a + i * 30)            # im Mittel 1 kW, das Haus braucht 0,6
    assert v.lies("tag", jetzt=a + 299)["punkte"][0]["direkt"] == 0.3


def test_alte_datei_ohne_direkt(tmp_path):
    a = um(2026, 6, 1, 12)
    with sqlite3.connect(tmp_path / "v.db") as db:
        db.execute("CREATE TABLE werte (zeit INTEGER PRIMARY KEY, solar REAL, haushalt REAL, bezug REAL, einspeisung REAL, geladen REAL, entladen REAL, auto REAL, prozent REAL, ladestand REAL)")
        db.execute("INSERT INTO werte VALUES (?, 3, 0.6, 0, 1, 1.4, 0, NULL, 50, NULL)", [a])
    db.close()
    v = Verlauf(tmp_path / "v.db", BERLIN)
    fuelle(v, a + 300, a + 900)
    d = v.lies("tag", jetzt=a + 900)
    assert [(p["direkt"], p["solar"], p["prozent"]) for p in d["punkte"]] == [(0.6, 3, 50)] * 3


def test_neustart_und_aufraeumen(v, tmp_path):
    a = um(2026, 6, 1, 12)
    fuelle(v, a, a + 120)
    v.schreibe()
    w = Verlauf(tmp_path / "neu" / "v.db", BERLIN)
    fuelle(w, a + 180, a + 420, solar=9000)                               # dasselbe Fach noch einmal, dann das nächste
    assert [p["solar"] for p in w.lies("tag", jetzt=a + 420)["punkte"]] == [3, 9]
    spaeter = a + 3700 * 86400
    fuelle(w, spaeter, spaeter + 600)
    assert w.lies("tag", jetzt=spaeter + 600)["seit"] == spaeter


def test_ohne_verbindung_und_ohne_speicher(v, tmp_path):
    v.merke(haus(None, {}, 10), 1000)
    assert v.lies("tag", jetzt=1000)["punkte"] == [] and v.lies("tag", jetzt=1000)["summen"] is None
    (tmp_path / "datei").write_text("")
    k = Verlauf(tmp_path / "datei" / "v.db", BERLIN)                      # geht nicht, darf aber nichts mitreißen
    fuelle(k, 0, 900)
    assert not k.bereit and len(k.lies("tag", jetzt=899)["punkte"]) == 1


def test_speicher():
    s = {"RemainingCapacity_Wh": 384, "RSOC": 5, "USOC": 0, "Pac_total_W": -5}
    assert speicher(s) == {"inhalt_kwh": 0.38, "groesse_kwh": 7.7, "stunden": None}
    assert speicher(s | {"USOC": 50, "Pac_total_W": 1000})["stunden"] == 3.8
    assert speicher({}) == {"inhalt_kwh": None, "groesse_kwh": None, "stunden": None}
    assert speicher(s | {"RSOC": 0})["groesse_kwh"] is None
