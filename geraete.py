"""Server und Netzwerk: was läuft, wie ausgelastet, wie lange schon. Nur lesend.

Rechner mit Linux:   der prometheus-node-exporter liefert alle Messwerte über HTTP (Port 9100)
Router und Switch:   ob sie antworten, mit SNMP dazu Laufzeit, Last, Temperatur und jede Buchse
"""
import asyncio, logging, math, re, sqlite3, time
from collections import defaultdict
from contextlib import closing
from pathlib import Path
from quellen import Quelle

log = logging.getLogger("uvicorn.error")
ZEILE = re.compile(r"^([a-zA-Z_:][\w:]*)(?:\{(.*)\})?\s+(\S+)")
FELD = re.compile(r'(\w+)="((?:[^"\\]|\\.)*)"')
ECHT = {"ext2", "ext3", "ext4", "xfs", "btrfs", "zfs", "f2fs", "ntfs", "ntfs3", "exfat"}
LEITUNG = re.compile(r"^(eth|en|wlan|wl|bond)")


def lese_metriken(text):
    """Das Textformat von Prometheus: {Name: [(Felder, Wert), ...]}"""
    alle = defaultdict(list)
    for z in text.splitlines():
        if z.startswith("node_") or z.startswith("server_backup_"):
            if m := ZEILE.match(z):
                wert = float(m[3])
                if math.isfinite(wert):
                    alle[m[1]].append((dict(FELD.findall(m[2] or "")), wert))
    return alle


def einzeln(m, name, sonst=None):
    return m[name][0][1] if m.get(name) else sonst


def anteil(teil, ganz):
    return None if teil is None or not ganz else round(max(0.0, min(100.0, teil / ganz * 100)), 1)


def temperatur(m):
    """Am liebsten der Prozessor, sonst der wärmste Fühler"""
    zonen = [w for f, w in m.get("node_thermal_zone_temp", []) if "cpu" in f.get("type", "") or "pkg" in f.get("type", "")]
    chips = {f.get("chip"): f.get("chip_name", "") for f, _ in m.get("node_hwmon_chip_names", [])}
    fuehler = [(chips.get(f.get("chip"), "") + f.get("chip", ""), w) for f, w in m.get("node_hwmon_temp_celsius", []) if 0 < w < 130]
    kern = [w for n, w in fuehler if re.search(r"coretemp|k10temp|cpu", n)]
    alle = zonen or kern or [w for _, w in fuehler]
    return round(max(alle), 1) if alle else None


def platten(m, namen):
    frei = {(f.get("device"), f.get("mountpoint")): w for f, w in m.get("node_filesystem_avail_bytes", [])}
    gesehen, liste = set(), []
    for f, ganz in sorted(m.get("node_filesystem_size_bytes", []), key=lambda x: len(x[0].get("mountpoint", ""))):
        geraet, ort = f.get("device", ""), f.get("mountpoint", "")
        if f.get("fstype") not in ECHT or geraet in gesehen or ort.startswith("/boot") or not ganz:
            continue
        gesehen.add(geraet)
        kurz = geraet.rsplit("/", 1)[-1]
        belegt = ganz - frei.get((geraet, ort), 0)
        liste.append({"name": namen.get(kurz) or ("System" if ort == "/" else kurz), "belegt": belegt, "gesamt": ganz, "prozent": anteil(belegt, ganz)})
    return liste


def raid(m):
    soll = {f["device"]: w for f, w in m.get("node_md_disks_required", []) if "device" in f}
    aktiv = {f["device"]: w for f, w in m.get("node_md_disks", []) if f.get("state") == "active"}
    if not soll:
        return None
    baut = any(w for f, w in m.get("node_md_state", []) if f.get("state") in ("recovering", "recovery", "resync"))
    return {"gut": all(aktiv.get(g, 0) >= n for g, n in soll.items()), "baut": baut, "aktiv": int(min(aktiv.get(g, 0) for g in soll)), "soll": int(max(soll.values()))}


def sicherung(m):
    """Was das Backup-Skript des Servers in den textfile-Ordner des Exporters schreibt"""
    if not any(n.startswith("server_backup_") for n in m):
        return None
    return {n: einzeln(m, f"server_backup_{n}") for n in ("laeuft", "gelungen", "letzter_erfolg", "dauer_sekunden", "groesse_bytes", "neu_bytes", "datenbanken_gut", "datenbanken_fehler")}


class Rechner:
    """Ein Rechner mit node_exporter. CPU und Netz sind Zähler, daraus wird erst mit zwei Abfragen ein Tempo"""
    def __init__(self, client, ort, namen):
        self.client, self.url, self.namen, self.alt = client, f"http://{ort if ':' in ort else ort + ':9100'}/metrics", namen, None

    async def __call__(self):
        a = await self.client.get(self.url)
        a.raise_for_status()
        return self.rechne(lese_metriken(a.text), time.monotonic())

    def rechne(self, m, jetzt):
        if not m.get("node_cpu_seconds_total"):
            raise ValueError("kein node_exporter")
        ruhe = sum(w for f, w in m["node_cpu_seconds_total"] if f.get("mode") in ("idle", "iowait"))
        zeit = sum(w for f, w in m["node_cpu_seconds_total"] if f.get("mode") not in ("guest", "guest_nice"))
        netz = {f["device"]: w for f, w in m.get("node_network_receive_bytes_total", []) if LEITUNG.match(f.get("device", ""))}
        karte = max(netz, key=netz.get, default=None)
        rein = netz.get(karte)
        raus = next((w for f, w in m.get("node_network_transmit_bytes_total", []) if f.get("device") == karte), None)
        neu, alt = (jetzt, ruhe, zeit, karte, rein, raus), self.alt
        self.alt = neu
        cpu = tempo = None
        if alt and zeit > alt[2] and jetzt > alt[0]:                      # nach einem Neustart fangen die Zähler bei null an
            cpu = anteil(zeit - alt[2] - (ruhe - alt[1]), zeit - alt[2])
            if karte and karte == alt[3] and rein >= alt[4] and (raus or 0) >= (alt[5] or 0):
                tempo = {"rein": (rein - alt[4]) / (jetzt - alt[0]), "raus": ((raus or 0) - (alt[5] or 0)) / (jetzt - alt[0])}
        ganz, frei = einzeln(m, "node_memory_MemTotal_bytes"), einzeln(m, "node_memory_MemAvailable_bytes")
        belegt = None if ganz is None or frei is None else ganz - frei
        name = m["node_uname_info"][0][0] if m.get("node_uname_info") else {}
        system = m["node_os_info"][0][0] if m.get("node_os_info") else {}
        return {
            "hostname": name.get("nodename"), "system": system.get("pretty_name"), "seit": einzeln(m, "node_boot_time_seconds"),
            "kerne": len({f.get("cpu") for f, _ in m["node_cpu_seconds_total"]}), "cpu": cpu, "last": einzeln(m, "node_load1"),
            "ram": {"belegt": belegt, "gesamt": ganz, "prozent": anteil(belegt, ganz)}, "temperatur": temperatur(m),
            "netz": tempo, "platten": platten(m, self.namen), "raid": raid(m), "backup": sicherung(m),
        }


IF = "1.3.6.1.2.1.2.2.1."
IFX = "1.3.6.1.2.1.31.1.1.1."
FEST = {"sysName": "1.3.6.1.2.1.1.5.0", "sysDescr": "1.3.6.1.2.1.1.1.0", "sysUpTime": "1.3.6.1.2.1.1.3.0"}


def text(w):
    return w.decode("utf-8", "replace") if isinstance(w, bytes) else str(w)


def buchsen(namen):
    """Ordnet die Anschlüsse nach dem, was auf dem Gerät steht: ether1, gi1 ..., danach SFP. Namen: {Index: Name}"""
    def platz(i):
        n = namen[i].lower()
        zahl = re.findall(r"\d+", n)
        return ("sfp" in n or n.startswith("te"), int(zahl[-1]) if zahl else i, i)
    return sorted(namen, key=platz)


class Netzgeraet:
    """Router oder Switch. Ohne SNMP nur: antwortet es, und wie schnell"""
    def __init__(self, ort, gemeinschaft="", port=161):
        self.ort, self.gemeinschaft, self.port, self.alt, self.gruss = ort, gemeinschaft, port, None, None

    async def erreichbar(self):
        """Ein Verbindungsversuch. Auch eine Absage ist eine Antwort"""
        async def klopfe(port):
            start = time.perf_counter()
            try:
                _, s = await asyncio.wait_for(asyncio.open_connection(self.ort, port), 2)
                s.close()
            except ConnectionRefusedError:
                pass
            return round((time.perf_counter() - start) * 1000, 1)
        for e in asyncio.as_completed([klopfe(p) for p in (443, 80, 22, 8291)]):
            try:
                return await e
            except OSError:
                continue
        return None

    async def __call__(self):
        ms, werte = await asyncio.gather(self.erreichbar(), self.snmp() if self.gemeinschaft else asyncio.sleep(0, None))
        if ms is None and werte is None:
            raise OSError("keine Antwort")
        return {"antwort_ms": ms, "snmp": werte is not None, **(werte or {})}

    async def snmp(self):
        from puresnmp import Client, PyWrapper, V2C
        from puresnmp.exc import SnmpError
        c = PyWrapper(Client(self.ort, V2C(self.gemeinschaft), port=self.port))

        async def spalte(oid, umwandeln=int):
            try:
                return {int(str(z.oid).rsplit(".", 1)[-1]): umwandeln(z.value) async for z in c.bulkwalk([oid], bulk_size=25)}
            except (SnmpError, ValueError, TypeError):
                return {}
        try:
            async with asyncio.timeout(9):
                name, lange = text(await c.get(FEST["sysName"])), await c.get(FEST["sysUpTime"])
                art, an, titel, rein, raus, tempo, last, cisco, fuehler, grad = await asyncio.gather(
                    spalte(IF + "3"), spalte(IF + "8"), spalte(IFX + "1", text), spalte(IFX + "6"), spalte(IFX + "10"), spalte(IFX + "15"),
                    spalte("1.3.6.1.2.1.25.3.3.1.2"), spalte("1.3.6.1.4.1.9.6.1.101.1.9"),
                    spalte("1.3.6.1.4.1.14988.1.1.3.100.1.2", text), spalte("1.3.6.1.4.1.14988.1.1.3.100.1.3"))
        except (SnmpError, OSError, TimeoutError, ValueError, TypeError) as e:
            if self.gruss != str(e):
                log.warning("%s antwortet nicht auf SNMP: %s", self.ort, type(e).__name__)
            self.gruss = str(e)
            return None
        self.gruss = None
        return self.rechne(name, lange, art, an, titel, rein, raus, tempo, last, cisco, fuehler, grad, time.monotonic())

    def rechne(self, name, lange, art, an, titel, rein, raus, tempo, last, cisco, fuehler, grad, jetzt):
        sekunden = lange.total_seconds() if hasattr(lange, "total_seconds") else float(lange) / 100
        echt = buchsen({i: titel.get(i, "") for i, a in art.items() if a == 6})
        zaehler, alt, je = {i: (rein.get(i, 0), raus.get(i, 0)) for i in titel}, self.alt, {}
        self.alt = (jetzt, zaehler)
        if alt and jetzt > alt[0]:
            je = {i: tuple(max(0, n - a) / (jetzt - alt[0]) for n, a in zip(z, alt[1][i])) for i, z in zaehler.items() if i in alt[1]}
        # Beim Router zählt das Internet, sonst die Summe aller Buchsen
        netz_an = [i for i, n in titel.items() if "wan" in n.lower() or "pppoe" in n.lower()][:1] or echt
        warm = [grad[i] for i, n in fuehler.items() if "temperature" in n.lower() and i in grad]
        cpu = sum(last.values()) / len(last) if last else next(iter(cisco.values()), None)
        return {
            "hostname": name, "seit": time.time() - sekunden, "cpu": None if cpu is None else round(cpu, 1), "temperatur": max(warm) if warm else None,
            "netz": {"rein": sum(je[i][0] for i in netz_an if i in je), "raus": sum(je[i][1] for i in netz_an if i in je)} if je else None,
            "ports": [{"name": titel.get(i, ""), "an": an.get(i) == 1, "mbit": tempo.get(i) if an.get(i) == 1 else None, "rein": je.get(i, (None,))[0], "raus": je.get(i, (None, None))[1]} for i in echt],
        }


WERTE = ("cpu", "ram", "temperatur", "rein", "raus", "da")
ZEITRAEUME = {"stunden": (86400, 600), "woche": (7 * 86400, 3600), "monat": (30 * 86400, 4 * 3600)}      # wie lange zurück, Sekunden je Punkt


class Gedaechtnis:
    """Alle fünf Minuten der Mittelwert je Gerät, 400 Tage lang"""
    SCHRITT, TAGE = 300, 400

    def __init__(self, datei):
        self.datei, self.fach, self.reihen = Path(datei), None, defaultdict(list)
        try:
            self.datei.parent.mkdir(parents=True, exist_ok=True)
            with closing(self.oeffne()) as db, db:
                db.execute(f"CREATE TABLE IF NOT EXISTS geraete (geraet TEXT, zeit INTEGER, {', '.join(f'{w} REAL' for w in WERTE)}, PRIMARY KEY (geraet, zeit)) WITHOUT ROWID")
            self.bereit = True
        except (OSError, sqlite3.Error) as e:
            log.warning("Verlauf der Geräte wird nicht gespeichert: %s", e)
            self.bereit = False

    def oeffne(self):
        return sqlite3.connect(self.datei, timeout=5)

    def merke(self, geraete, jetzt=None):
        fach = int(jetzt or time.time()) // self.SCHRITT * self.SCHRITT
        if self.fach is not None and fach != self.fach:
            self.schreibe()
        self.fach = fach
        for g in geraete:
            if g["eingerichtet"] and g["da"] is not None:
                n = g.get("netz") or {}
                self.reihen[g["id"]].append((g.get("cpu"), (g.get("ram") or {}).get("prozent"), g.get("temperatur"), n.get("rein"), n.get("raus"), float(g["da"])))

    def schreibe(self):
        reihen, self.reihen = self.reihen, defaultdict(list)
        if not reihen or not self.bereit:
            return
        zeilen = []
        for geraet, r in reihen.items():
            spalten = [[w for w in s if w is not None] for s in zip(*r)]
            zeilen.append([geraet, self.fach, *(round(sum(s) / len(s), 3) if s else None for s in spalten)])
        try:
            with closing(self.oeffne()) as db, db:
                db.executemany(f"INSERT OR IGNORE INTO geraete VALUES ({', '.join('?' * (len(WERTE) + 2))})", zeilen)
                db.execute("DELETE FROM geraete WHERE zeit < ?", [self.fach - self.TAGE * 86400])
        except sqlite3.Error as e:
            log.warning("Verlauf der Geräte nicht gespeichert: %s", e)

    def lies(self, geraet, zeitraum, jetzt=None):
        lang, schritt = ZEITRAEUME[zeitraum]
        bis = (int(jetzt or time.time()) // schritt + 1) * schritt
        punkte = []
        if self.bereit:
            mittel = ", ".join(f"ROUND(AVG({w}), 3)" for w in WERTE)
            with closing(self.oeffne()) as db:
                punkte = [dict(zip(("zeit", *WERTE), z)) for z in db.execute(
                    f"SELECT zeit / ? * ? AS fach, {mittel} FROM geraete WHERE geraet = ? AND zeit >= ? GROUP BY fach ORDER BY fach", [schritt, schritt, geraet, bis - lang])]
        return {"geraet": geraet, "zeitraum": zeitraum, "von": bis - lang, "bis": bis, "schritt": schritt, "punkte": punkte}

    def verfuegbar(self, jetzt=None):
        """{Gerät: (Prozent der letzten 30 Tage, seit wann gezählt wird)}. Gezählt wird ab der ersten Antwort, das Einrichten ist kein Ausfall"""
        if not self.bereit:
            return {}
        try:
            with closing(self.oeffne()) as db:
                zeilen = db.execute(
                    "SELECT geraet, AVG(da), MIN(zeit) FROM geraete JOIN (SELECT geraet, MIN(zeit) AS erste FROM geraete WHERE da > 0 GROUP BY geraet) USING (geraet) "
                    "WHERE zeit >= MAX(?, erste) GROUP BY geraet", [int(jetzt or time.time()) - 30 * 86400]).fetchall()
        except sqlite3.Error as e:                                        # daran darf die Abfrage der Geräte nicht scheitern
            log.warning("Verlauf der Geräte nicht lesbar: %s", e)
            return {}
        return {g: (round(p * 100, 2), s) for g, p, s in zeilen}


class Geraetepark:
    PAUSE = 10

    def __init__(self, client, wert):
        namen = defaultdict(dict)                                         # "nas:sdc1=Server-Backup, server:md2=System"
        for teil in wert("PLATTEN").split(","):
            if m := re.match(r"\s*(\w+):([\w-]+)\s*=\s*(.+?)\s*$", teil):
                namen[m[1]][m[2]] = m[3]
        gemeinschaft = wert("SNMP_COMMUNITY")
        self.quellen, self.beginn = {}, time.monotonic()
        for g in ("server", "raspi", "nas"):
            ort = wert(f"{g.upper()}_HOST")
            self.quellen[g] = Quelle(f"Gerät {g}", Rechner(client, ort, namen[g]), {}, self.PAUSE, haltbar=40) if ort else None
        for g in ("router", "switch"):
            ort = wert(f"{g.upper()}_HOST")
            self.quellen[g] = Quelle(f"Gerät {g}", Netzgeraet(ort, gemeinschaft), {}, self.PAUSE, haltbar=40) if ort else None
        self.gedaechtnis = Gedaechtnis(wert("GERAETE_DATEI", "/daten/geraete.db"))
        self.zeiten, self.zeiten_stand = {}, 0.0

    def stand(self):
        if time.monotonic() - self.zeiten_stand > 60 or not self.zeiten_stand:
            self.zeiten, self.zeiten_stand = self.gedaechtnis.verfuegbar(), time.monotonic()
        liste, backup = [], None
        for g, q in self.quellen.items():
            w = dict(q.wert) if q else {}
            # Erst nach einer Minute ohne Antwort gilt ein Gerät als ausgefallen, davor ist es unbekannt
            da = None if not q else True if w else False if time.monotonic() - self.beginn > 60 or q.zeit else None
            backup = w.pop("backup", None) or backup
            p, seit = self.zeiten.get(g, (None, None))
            liste.append({"id": g, "eingerichtet": q is not None, "da": da, "verfuegbar": p, "gezaehlt_seit": seit, **w})
        return {"zeit": time.time(), "geraete": liste, "backup": backup}

    def aufgaben(self):
        return [q.laufe() for q in self.quellen.values() if q] + [self.merke()]

    async def merke(self):
        while True:
            await asyncio.sleep(self.PAUSE)
            self.gedaechtnis.merke(self.stand()["geraete"])
