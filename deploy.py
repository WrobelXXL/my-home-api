"""Startet den Deploy in Coolify, sobald auf GitHub etwas Neues liegt. Läuft als eigener Container neben der API.

GitHub kann einem Coolify im Heimnetz nicht Bescheid sagen, also fragt dieser Dienst nach. Er merkt sich nichts:
Ob ein Stand schon an der Reihe war, steht in der Liste der letzten Deploys in Coolify.
"""
import logging, os, re, time
import httpx

log = logging.getLogger("deploy")
PAUSE = 120                   # Sekunden zwischen zwei Runden
NOCHMAL = 1800                # so lange warten, falls Coolify zu einem gestarteten Deploy nie einen Stand nennt
LAEUFT = {"queued", "in_progress"}


class Fehler(Exception):
    pass


class Verweigert(Fehler):
    pass


def lies(client, wer, *anfrage, **mehr):
    try:
        r = client.request(*anfrage, **mehr)
    except httpx.HTTPError as e:
        raise Fehler(f"{wer} antwortet nicht ({type(e).__name__})") from None
    if r.status_code == 401 and wer == "Coolify":
        raise Fehler("Coolify lehnt DEPLOY_TOKEN ab")
    if r.status_code == 403 and wer == "Coolify":
        raise Verweigert("Coolify verweigert den Zugriff: API einschalten und dem Token read und deploy erlauben")
    if r.status_code != 200:
        raise Fehler(f"{wer} antwortet mit HTTP {r.status_code}")
    return r


def repo(adresse):
    """https://github.com/Wer/Was.git, git@github.com:Wer/Was oder Wer/Was -> wer/was, sonst None"""
    m = re.fullmatch(r"(?:https://github\.com/|git@github\.com:)?([\w.-]+/[\w.-]+?)(?:\.git)?/?", (adresse or "").strip())
    return m[1].lower() if m else None


class Waechter:
    def __init__(self, client, coolify, token, repos, github="https://github.com"):
        self.client, self.coolify, self.github = client, coolify.rstrip("/"), github
        self.kopf = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
        self.repos = {r.lower() for r in repos}
        self.gestartet, self.gemeldet = {}, {}

    def api(self, art, pfad, **mehr):
        try:
            return lies(self.client, "Coolify", art, f"{self.coolify}/api/v1/{pfad}", headers=self.kopf, **mehr).json()
        except ValueError:
            raise Fehler("Coolify antwortet nicht mit JSON, stimmt DEPLOY_COOLIFY?") from None

    def neuester(self, name, zweig):
        """Neuester Stand auf GitHub, wie ihn auch git abfragt. Zählt nicht auf das Limit der GitHub-API"""
        r = lies(self.client, f"GitHub ({name})", "GET", f"{self.github}/{name}.git/info/refs", params={"service": "git-upload-pack"})
        m = re.search(rf"([0-9a-f]{{40}}) refs/heads/{re.escape(zweig)}\n", r.text)
        if not m:
            raise Fehler(f"{name} hat keinen Zweig {zweig}")
        return m[1]

    def pruefe(self, app, name):
        stand = self.neuester(name, app.get("git_branch") or "main")
        liste = self.api("GET", f"deployments/applications/{app['uuid']}", params={"take": 30})["deployments"]
        liste = [d for d in liste if not d.get("pull_request_id")]
        if any(d.get("status") in LAEUFT for d in liste):
            return
        if any(d.get("commit") == stand for d in liste):                  # auch ein gescheiterter zählt, sonst baut er endlos
            return
        alt, wann = self.gestartet.get(app["uuid"], (None, 0))
        if alt == stand and time.monotonic() - wann < NOCHMAL:
            return
        self.gestartet[app["uuid"]] = stand, time.monotonic()
        try:
            antwort = self.api("POST", "deploy", json={"uuid": app["uuid"]})
        except Verweigert:                                               # lesen ging eben noch, es liegt also am Recht. Nächste Runde wieder
            del self.gestartet[app["uuid"]]
            raise Fehler(f"{name}: neuer Stand {stand[:7]} wartet, dem Token fehlt in Coolify das Recht deploy") from None
        log.info("%s: neuer Stand %s, %s", name, stand[:7], "; ".join(d.get("message", "") for d in antwort.get("deployments", [])))

    def melde(self, wo, text):
        if text and self.gemeldet.get(wo) != text:                        # nicht jede Runde dieselbe Zeile
            log.warning("%s", text)
        elif not text and self.gemeldet.get(wo):
            log.info("%s geht wieder", wo)
        self.gemeldet[wo] = text

    def runde(self):
        try:
            apps = [(a, repo(a.get("git_repository"))) for a in self.api("GET", "applications")]
            self.melde("Coolify", None)
        except Fehler as e:
            return self.melde("Coolify", str(e))
        apps = [(a, n) for a, n in apps if n and n in self.repos]
        fehlt = self.repos - {n for _, n in apps}
        self.melde("Auswahl", f"In Coolify nicht gefunden: {', '.join(sorted(fehlt))}" if fehlt else None)
        for app, name in apps:
            try:
                self.pruefe(app, name)
                self.melde(name, None)
            except (Fehler, KeyError, TypeError) as e:
                self.melde(name, str(e) if isinstance(e, Fehler) else f"{name}: unerwartete Antwort von Coolify")


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    token = os.environ.get("DEPLOY_TOKEN", "").strip()
    if not token:
        log.info("Kein DEPLOY_TOKEN gesetzt, neue Versionen holt Coolify nur von Hand")
        while True:
            time.sleep(3600)
    w = Waechter(httpx.Client(timeout=20, trust_env=False), os.environ["DEPLOY_COOLIFY"], token, os.environ["DEPLOY_REPOS"].split())
    log.info("Prüfe alle %s Sekunden: %s", PAUSE, ", ".join(sorted(w.repos)))
    while True:
        w.runde()
        time.sleep(PAUSE)


if __name__ == "__main__":
    main()
