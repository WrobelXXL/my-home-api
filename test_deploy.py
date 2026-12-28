import json, logging
import httpx, pytest
import deploy
from deploy import Waechter, repo

A, B = "a" * 40, "b" * 40


class Welt:
    """Nachbau von Coolify und GitHub"""
    def __init__(self):
        self.stand, self.liste, self.gestartet, self.code = {"ich/api": A, "ich/web": A}, {"u1": [], "u2": []}, [], 200
        self.darf = True
        self.apps = [{"uuid": "u1", "git_repository": "https://github.com/Ich/api", "git_branch": "main"},
                     {"uuid": "u2", "git_repository": "Ich/web.git", "git_branch": "main"},
                     {"uuid": "u3", "git_repository": "ich/fremd", "git_branch": "main"}, {"uuid": "u4", "git_repository": None}]

    def __call__(self, q):
        p = q.url.path
        if q.url.host == "github.com":
            assert "authorization" not in q.headers                      # der Token darf nie zu GitHub
            s = self.stand.get(p[1:].split(".git")[0])
            return httpx.Response(200, text=f"001e# service=git-upload-pack\n0000{B} HEAD\n003f{'c' * 40} refs/heads/main2\n003d{s} refs/heads/main\n0000") if s else httpx.Response(401)
        assert q.headers["authorization"] == "Bearer geheim-test"
        if self.code != 200:
            return httpx.Response(self.code)
        if p == "/api/v1/applications":
            return httpx.Response(200, json=self.apps)
        if p.startswith("/api/v1/deployments/applications/"):
            l = self.liste[p.split("/")[-1]]
            return httpx.Response(200, json={"count": len(l), "deployments": l})
        assert (q.method, p) == ("POST", "/api/v1/deploy")
        if not self.darf:
            return httpx.Response(403)
        u = json.loads(q.content)["uuid"]
        self.gestartet.append(u)
        return httpx.Response(200, json={"deployments": [{"message": "queued", "resource_uuid": u}]})


@pytest.fixture
def welt():
    w = Welt()
    w.w = Waechter(httpx.Client(transport=httpx.MockTransport(w)), "http://coolify:8080/", "geheim-test", ["Ich/api", "ich/web"])
    return w


def d(commit, status="finished", pr=0):
    return {"commit": commit, "status": status, "pull_request_id": pr}


def test_neuer_stand(welt):
    welt.liste = {"u1": [d(B)], "u2": [d(A), d(B)]}
    welt.w.runde()
    assert welt.gestartet == ["u1"]                                       # u2 ist aktuell, u3 geht uns nichts an
    welt.w.runde()
    assert welt.gestartet == ["u1"]                                       # nicht doppelt, auch wenn Coolify noch nichts zeigt


@pytest.mark.parametrize("liste", [[d(A, "failed"), d(B)], [d("HEAD", "queued")], [d("HEAD", "in_progress"), d(B)], [d(B), d(A)]])
def test_nicht_starten(welt, liste):
    """Gescheitert: nicht endlos bauen. Läuft: abwarten. Von Hand zurückgesetzt: so lassen"""
    welt.liste = {"u1": liste, "u2": [d(A)]}
    welt.w.runde()
    assert welt.gestartet == []


def test_vorschau_zaehlt_nicht(welt):
    welt.liste = {"u1": [d(A, pr=7), d(B)], "u2": [d(A)]}
    welt.w.runde()
    assert welt.gestartet == ["u1"]


def test_spaeter_noch_einmal(welt, monkeypatch):
    welt.liste["u2"] = [d(A)]
    welt.w.runde()
    welt.liste["u1"] = [d("HEAD", "failed")]
    jetzt = deploy.time.monotonic()
    monkeypatch.setattr(deploy.time, "monotonic", lambda: jetzt + 60)
    welt.w.runde()
    assert welt.gestartet == ["u1"]
    monkeypatch.setattr(deploy.time, "monotonic", lambda: jetzt + deploy.NOCHMAL + 60)
    welt.w.runde()
    assert welt.gestartet == ["u1", "u1"]


@pytest.mark.parametrize("code, text", [(401, "lehnt DEPLOY_TOKEN ab"), (403, "API einschalten"), (302, "HTTP 302"), (500, "HTTP 500")])
def test_fehler_nur_einmal(welt, caplog, code, text):
    caplog.set_level(logging.INFO)
    welt.code = code
    welt.w.runde(); welt.w.runde()
    assert caplog.text.count(text) == 1 and "geheim-test" not in caplog.text
    welt.code, welt.liste = 200, {"u1": [d(A)], "u2": [d(A)]}
    welt.w.runde()
    assert "Coolify geht wieder" in caplog.text and welt.gestartet == []


def test_token_darf_nur_lesen(welt, caplog):
    caplog.set_level(logging.INFO)
    welt.darf, welt.liste["u2"] = False, [d(A)]
    welt.w.runde(); welt.w.runde()
    assert caplog.text.count("fehlt in Coolify das Recht deploy") == 1 and "geht wieder" not in caplog.text
    welt.darf = True
    welt.w.runde()                                                        # sofort, nicht erst nach einer halben Stunde
    assert welt.gestartet == ["u1"]


def test_ein_kaputtes_repo_stoert_nicht(welt, caplog):
    del welt.stand["ich/api"]
    welt.w.runde()
    assert welt.gestartet == ["u2"] and "GitHub (ich/api) antwortet mit HTTP 401" in caplog.text


def test_unbekanntes_repo(welt, caplog):
    welt.w.repos.add("ich/neu")
    welt.w.runde()
    assert "nicht gefunden: ich/neu" in caplog.text


@pytest.mark.parametrize("adresse, name", [("https://github.com/A/b.c.git", "a/b.c"), ("git@github.com:A/b.git", "a/b"), ("A/b", "a/b"),
                                           ("https://gitlab.com/a/b", None), ("https://github.com/a/b/c", None), ("", None), (None, None)])
def test_repo(adresse, name):
    assert repo(adresse) == name
