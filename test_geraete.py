"""Server und Netzwerk: node_exporter und SNMP werden nachgestellt"""
import asyncio, socket, threading, time
import httpx, pytest
from geraete import Gedaechtnis, Geraetepark, Netzgeraet, Rechner, buchsen, lese_metriken, platten, raid, sicherung

GB = 1024 ** 3


def metriken(ruhe=1000.0, arbeit=100.0, rein=5_000_000, raus=1_000_000, aktiv=2):
    return f"""# HELP node_boot_time_seconds Node boot time
node_boot_time_seconds 1.7e+09
node_cpu_seconds_total{{cpu="0",mode="idle"}} {ruhe}
node_cpu_seconds_total{{cpu="0",mode="user"}} {arbeit}
node_cpu_seconds_total{{cpu="1",mode="idle"}} {ruhe}
node_cpu_seconds_total{{cpu="1",mode="system"}} {arbeit}
node_load1 1.42
node_memory_MemTotal_bytes {64 * GB}
node_memory_MemAvailable_bytes {48 * GB}
node_filesystem_size_bytes{{device="/dev/md2",fstype="ext4",mountpoint="/"}} {933 * GB}
node_filesystem_avail_bytes{{device="/dev/md2",fstype="ext4",mountpoint="/"}} {431 * GB}
node_filesystem_size_bytes{{device="/dev/md2",fstype="ext4",mountpoint="/var/lib/x"}} {933 * GB}
node_filesystem_size_bytes{{device="/dev/md1",fstype="ext4",mountpoint="/boot"}} {GB}
node_filesystem_size_bytes{{device="tmpfs",fstype="tmpfs",mountpoint="/run"}} {GB}
node_filesystem_size_bytes{{device="/dev/sdc1",fstype="ext4",mountpoint="/srv/mit \\"Zeichen\\""}} {1800 * GB}
node_filesystem_avail_bytes{{device="/dev/sdc1",fstype="ext4",mountpoint="/srv/mit \\"Zeichen\\""}} {1700 * GB}
node_hwmon_chip_names{{chip="platform_coretemp_0",chip_name="coretemp"}} 1
node_hwmon_temp_celsius{{chip="platform_coretemp_0",sensor="temp1"}} 51
node_hwmon_temp_celsius{{chip="nvme_nvme0",sensor="temp1"}} 63
node_network_receive_bytes_total{{device="eno1"}} {rein}
node_network_transmit_bytes_total{{device="eno1"}} {raus}
node_network_receive_bytes_total{{device="vethabc"}} 9e+15
node_md_disks_required{{device="md2"}} 2
node_md_disks{{device="md2",state="active"}} {aktiv}
node_md_disks{{device="md2",state="failed"}} {2 - aktiv}
node_uname_info{{nodename="kiste",release="6.12"}} 1
node_os_info{{pretty_name="Debian GNU/Linux 13 (trixie)"}} 1
node_scrape_collector_success{{collector="x"}} NaN
server_backup_laeuft 0
server_backup_letzter_erfolg 1.8e+09
"""


def test_rechner():
    r = Rechner(None, "kiste", {})
    assert r.url == "http://kiste:9100/metrics" and Rechner(None, "a:1", {}).url == "http://a:1/metrics"
    eins = r.rechne(lese_metriken(metriken()), 100)
    assert eins["cpu"] is None and eins["netz"] is None                   # ein Zählerstand allein sagt noch nichts
    zwei = r.rechne(lese_metriken(metriken(1007.5, 102.5, 7_000_000, 1_500_000)), 110)
    assert zwei["cpu"] == 25.0 and zwei["netz"] == {"rein": 200_000, "raus": 50_000}
    assert zwei["ram"] == {"belegt": 16 * GB, "gesamt": 64 * GB, "prozent": 25.0} and zwei["kerne"] == 2
    assert zwei["temperatur"] == 51 and zwei["hostname"] == "kiste" and zwei["system"].startswith("Debian") and zwei["seit"] == 1.7e9
    neustart = r.rechne(lese_metriken(metriken(1, 1, 10, 10)), 120)
    assert neustart["cpu"] is None and neustart["netz"] is None
    with pytest.raises(ValueError):
        r.rechne(lese_metriken("<html>"), 130)


def test_platten_raid_backup():
    m = lese_metriken(metriken())
    p = platten(m, {"sdc1": "Backup"})
    assert [x["name"] for x in p] == ["System", "Backup"] and p[0]["prozent"] == 53.8 and p[1]["belegt"] == 100 * GB
    assert raid(m) == {"gut": True, "baut": False, "aktiv": 2, "soll": 2} and raid({}) is None
    assert raid(lese_metriken(metriken(aktiv=1)))["gut"] is False
    assert sicherung(m)["letzter_erfolg"] == 1.8e9 and sicherung(m)["neu_bytes"] is None and sicherung({}) is None


def test_buchsen():
    assert buchsen({9: "sfp-sfpplus1", 2: "ether2", 1: "ether1", 8: "ether8"}) == [1, 2, 8, 9]
    assert buchsen({60: "te1", 49: "gi1", 58: "gi10", 50: "gi2"}) == [49, 50, 58, 60]


def test_gedaechtnis(tmp_path):
    g, t = Gedaechtnis(tmp_path / "a" / "g.db"), 1_800_000_000
    an = {"id": "nas", "eingerichtet": True, "da": True, "cpu": 10, "ram": {"prozent": 20}, "temperatur": 40, "netz": {"rein": 5, "raus": 6}}
    g.merke([an, {"id": "router", "eingerichtet": False, "da": None}], t)
    g.merke([{**an, "cpu": 30}], t + 10)
    g.merke([{"id": "nas", "eingerichtet": True, "da": False}], t + 300)
    g.schreibe()
    v = g.lies("nas", "stunden", t + 400)
    assert len(v["punkte"]) == 1 and v["punkte"][0]["cpu"] == 20 and v["punkte"][0]["da"] == 0.5 and v["bis"] - v["von"] == 86400
    assert g.verfuegbar(t + 400) == {"nas": (50.0, t)} and g.lies("router", "monat", t)["punkte"] == []
    kaputt = Gedaechtnis(tmp_path / "a" / "g.db" / "geht-nicht")
    kaputt.merke([an], t); kaputt.schreibe()
    assert kaputt.lies("nas", "woche")["punkte"] == [] and kaputt.verfuegbar() == {}


def test_park(tmp_path):
    antwort = [httpx.Response(200, text=metriken()), httpx.Response(500)]
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda _: antwort[0]))
    e = {"SERVER_HOST": "kiste", "PLATTEN": "nas:sdc1=Nein, server:sdc1 = Große Platte,quatsch", "GERAETE_DATEI": str(tmp_path / "g.db")}
    p = Geraetepark(client, lambda n, sonst="": e.get(n, "") or sonst)
    s = {g["id"]: g for g in p.stand()["geraete"]}
    assert list(s) == ["server", "raspi", "nas", "router", "switch"] and s["server"]["da"] is None and s["nas"]["eingerichtet"] is False
    asyncio.run(p.quellen["server"].einmal())
    d = p.stand()
    assert d["geraete"][0]["da"] is True and d["geraete"][0]["platten"][1]["name"] == "Große Platte" and d["backup"]["laeuft"] == 0 and "backup" not in d["geraete"][0]
    antwort.pop(0)
    asyncio.run(p.quellen["server"].einmal())
    assert p.stand()["geraete"][0]["da"] is True                          # ein Aussetzer zählt noch nicht
    p.quellen["server"].zeit -= 41
    assert p.stand()["geraete"][0]["da"] is False


def snmp_ersatz(port, daten):
    """Ein kleiner SNMP-Agent mit pysnmp als Gegenprobe, nicht mit derselben Bibliothek wie die API"""
    from pyasn1.codec.ber import decoder, encoder
    from pysnmp.proto import api
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", port)); s.settimeout(0.3)
    mod = api.PROTOCOL_MODULES[api.SNMP_VERSION_2C]
    oids = sorted(daten, key=lambda o: tuple(map(int, o.split("."))))
    nummer = [tuple(map(int, o.split("."))) for o in oids]

    def laufe():
        while not ende.is_set():
            try:
                roh, von = s.recvfrom(65535)
            except TimeoutError:
                continue
            frage, _ = decoder.decode(roh, asn1Spec=mod.Message())
            if str(mod.apiMessage.get_community(frage)) != "lesen":
                continue
            a = mod.apiMessage.get_response(frage)
            pdu, apdu, liste = mod.apiMessage.get_pdu(frage), mod.apiMessage.get_pdu(a), []
            mehr = pdu.isSameTypeWith(mod.GetBulkRequestPDU())
            for oid, _w in mod.apiPDU.get_varbinds(pdu):
                o = tuple(oid)
                if not mehr:
                    liste.append((oid, daten.get(".".join(map(str, o)), mod.NoSuchObject(""))))
                    continue
                danach = [i for i, n in enumerate(nummer) if n > o][:int(mod.apiBulkPDU.get_max_repetitions(pdu))]
                liste += [(nummer[i], daten[oids[i]]) for i in danach] or [(oid, mod.EndOfMibView(""))]
            mod.apiPDU.set_varbinds(apdu, liste)
            s.sendto(encoder.encode(a), von)
        s.close()
    ende = threading.Event()
    threading.Thread(target=laufe, daemon=True).start()
    return ende


def test_snmp():
    pytest.importorskip("pysnmp")
    from pysnmp.proto import rfc1902 as t
    IF, IFX, HW = "1.3.6.1.2.1.2.2.1.", "1.3.6.1.2.1.31.1.1.1.", "1.3.6.1.4.1.14988.1.1.3.100.1."
    d = {"1.3.6.1.2.1.1.3.0": t.TimeTicks(360000), "1.3.6.1.2.1.1.5.0": t.OctetString("mt"), "1.3.6.1.2.1.25.3.3.1.2.1": t.Integer32(8), "1.3.6.1.2.1.25.3.3.1.2.2": t.Integer32(12),
         HW + "2.14": t.OctetString("cpu-temperature"), HW + "3.14": t.Gauge32(47), HW + "2.15": t.OctetString("fan1-speed"), HW + "3.15": t.Gauge32(4000)}
    for i, (name, art, an) in enumerate([("ether1", 6, 1), ("ether2", 6, 2), ("sfp-sfpplus1", 6, 1), ("bridge1", 209, 1), ("vlan700-wan", 135, 1)], 1):
        d |= {f"{IF}3.{i}": t.Integer32(art), f"{IF}8.{i}": t.Integer32(an), f"{IFX}1.{i}": t.OctetString(name), f"{IFX}6.{i}": t.Counter64(1000 * i), f"{IFX}10.{i}": t.Counter64(0), f"{IFX}15.{i}": t.Gauge32(1000)}
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    ende = snmp_ersatz(port, d)
    try:
        g = Netzgeraet("127.0.0.1", "lesen", port)
        eins = asyncio.run(g.snmp())
        assert eins["hostname"] == "mt" and eins["cpu"] == 10 and eins["temperatur"] == 47 and eins["netz"] is None
        assert abs(time.time() - 3600 - eins["seit"]) < 5
        assert [(p["name"], p["an"], p["mbit"]) for p in eins["ports"]] == [("ether1", True, 1000), ("ether2", False, None), ("sfp-sfpplus1", True, 1000)]
        d[f"{IFX}6.5"] = t.Counter64(5000 + 1_000_000)
        g.alt = (g.alt[0] - 10, g.alt[1])
        zwei = asyncio.run(g.snmp())
        assert 80_000 < zwei["netz"]["rein"] <= 100_000 and zwei["netz"]["raus"] == 0      # nur der Internetanschluss
    finally:
        ende.set()


def test_ohne_snmp():
    s = socket.create_server(("127.0.0.1", 0))
    g = Netzgeraet("127.0.0.1")
    d = asyncio.run(g())                                                  # auch eine Absage heißt: Gerät ist da
    s.close()
    assert d["antwort_ms"] >= 0 and d["snmp"] is False
    async def stumm():
        return None
    g.erreichbar = stumm
    with pytest.raises(OSError):
        asyncio.run(g())


def test_einrichten_ist_kein_ausfall(tmp_path):
    g, t = Gedaechtnis(tmp_path / "g.db"), 1_800_000_000
    def lauf(*folge):
        for i, (nas, server) in enumerate(folge):
            g.merke([{"id": "nas", "eingerichtet": True, "da": nas}, {"id": "server", "eingerichtet": True, "da": server}], t + i * 300)
        g.schreibe()
    lauf((False, False), (False, False), (True, False), (True, False), (False, False), (True, False))
    assert g.verfuegbar(t + 1800) == {"nas": (75.0, t + 600)}              # ab der ersten Antwort, der Server hat noch nie geantwortet
    assert g.verfuegbar(t + 31 * 86400) == {}                              # nichts mehr aus den letzten 30 Tagen
