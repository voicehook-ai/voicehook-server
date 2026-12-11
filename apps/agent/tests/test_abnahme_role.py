"""Rolle abnahme (abnahme_role.py, Sicherheitsblick Team 07.12.): die Abnahme läuft auf einer Kopie des Zustands
mit echten Adressen und derselben .env. Nichts darf einen echten Menschen erreichen oder Geld kosten. Jede
Sperre sitzt an der Sende-Stelle und ist fail-closed; hier wird das Netz selbst ersetzt, damit ein
Durchrutscher als echter Sendeversuch auffiele."""
import asyncio
from types import SimpleNamespace

import pytest

from agent import abnahme_role, kundenlernen, power_gpu
from agent.billing import mail, stripe_api


@pytest.fixture(params=["http", "worker"])
def abnahme(request, monkeypatch):
    """Beide Erkennungen: die HTTP-Instanz über die Rolle, der Worker nur über seinen Namen."""
    monkeypatch.delenv(abnahme_role.ROLE_ENV, raising=False)
    monkeypatch.delenv(abnahme_role.AGENT_NAME_ENV, raising=False)
    if request.param == "http":
        monkeypatch.setenv(abnahme_role.ROLE_ENV, "abnahme")
    else:
        monkeypatch.setenv(abnahme_role.AGENT_NAME_ENV, abnahme_role.ABNAHME_AGENT_NAME)


@pytest.fixture
def prod(monkeypatch):
    monkeypatch.delenv(abnahme_role.ROLE_ENV, raising=False)
    monkeypatch.setenv(abnahme_role.AGENT_NAME_ENV, "voice-ai")


def _kein_netz(monkeypatch, mod):
    def _boom(*a, **k):
        pytest.fail(f"Netzaufruf aus {mod.__name__} trotz Rolle abnahme")
    monkeypatch.setattr(mod.urllib.request, "urlopen", _boom)


def test_erkennung(abnahme):
    assert abnahme_role.is_abnahme() is True


def test_erkennung_prod(prod):
    assert abnahme_role.is_abnahme() is False and abnahme_role.blocked("x") is False
    abnahme_role.block("x")   # wirft nicht


def test_mail_geht_nie_raus(abnahme, monkeypatch):
    monkeypatch.setenv("RESEND_SENDING_API_KEY", "re_test")       # Schlüssel da: die Sperre muss trotzdem halten
    _kein_netz(monkeypatch, mail)
    with pytest.raises(mail.MailError, match="blocked in role abnahme"):
        mail.send("jemand@example.org", {"subject": "x", "html": "y"})


def test_stripe_checkout_geht_nie_raus(abnahme, monkeypatch):
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_x")
    _kein_netz(monkeypatch, stripe_api)
    with pytest.raises(stripe_api.StripeError, match="blocked in role abnahme"):
        stripe_api.create_checkout_session({"mode": "payment"})


@pytest.mark.parametrize("method", ["POST", "DELETE", "GET"])
def test_runpod_start_stopp_und_aufraeumen_gehen_nie_raus(abnahme, monkeypatch, method):
    """Start (POST), Stopp (DELETE) und der Aufräumlauf (GET der Pod-Liste, dann DELETE) laufen alle über
    Http.request. Auch Lesen ist zu: der Aufräumlauf hielte den Pod des echten Betriebs für eine Waise."""
    import aiohttp

    monkeypatch.setattr(aiohttp, "ClientSession", lambda *a, **k: pytest.fail("RunPod-Aufruf trotz Rolle abnahme"))
    with pytest.raises(abnahme_role.AbnahmeBlocked, match="runpod " + method):
        asyncio.run(power_gpu.Http().request(method, "https://rest.runpod.io/v1/pods"))


def test_posthog_schluessel_ist_leer(abnahme, monkeypatch):
    monkeypatch.setenv("VOICEHOOK_POSTHOG_KEY", "phc_" + "a" * 43)
    monkeypatch.delenv(kundenlernen.ENV_DISABLED, raising=False)   # ohne die Unit-Zeile: die Rolle allein reicht
    assert kundenlernen._key() == ""


def test_ausserhalb_der_abnahme_aendert_sich_nichts(prod, monkeypatch):
    """Positivkontrolle: dieselben Aufrufe erreichen ohne die Rolle die Sende-Stelle."""
    monkeypatch.setenv("RESEND_SENDING_API_KEY", "re_test")
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_x")
    seen = []

    class _R:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self, *a):
            return b'{"id": "cs_1", "url": "https://stripe.example/x"}'

    monkeypatch.setattr(mail.urllib.request, "urlopen", lambda req, **k: (seen.append("mail"), _R())[1])
    mail.send("jemand@example.org", {"subject": "x", "html": "y"})
    monkeypatch.setattr(stripe_api.urllib.request, "urlopen", lambda req, **k: (seen.append("stripe"), _R())[1])
    assert stripe_api.create_checkout_session({"mode": "payment"})["id"] == "cs_1"
    assert seen == ["mail", "stripe"]


# ----- Räume: Abnahme-Räume nur beim Abnahme-Worker, und der nimmt nur solche ---------------------------------
class _Req:
    def __init__(self, room):
        self.room = SimpleNamespace(name=room)
        self.did = None

    async def accept(self):
        self.did = "accept"

    async def reject(self):
        self.did = "reject"


def _take(room):
    r = _Req(room)
    asyncio.run(abnahme_role.request_job(r))
    return r.did


def test_echter_worker_nimmt_nie_einen_abnahme_raum(prod):
    assert _take("abn-ivory-quiet-L3ZM") == "reject"
    assert _take("ivory-quiet-cobalt-S5DD") == "accept"         # alles andere wie bisher
    assert _take("") == "accept"


@pytest.mark.parametrize("name", ["voice-ai", "voice-ai-live", "voice-ai-d2", ""])
def test_jeder_nicht_abnahme_worker_lehnt_das_praefix_ab(monkeypatch, name):
    monkeypatch.delenv(abnahme_role.ROLE_ENV, raising=False)
    monkeypatch.setenv(abnahme_role.AGENT_NAME_ENV, name)
    assert _take("abn-x") == "reject" and _take("x") == "accept"


def test_abnahme_worker_nimmt_nur_abnahme_raeume(monkeypatch):
    monkeypatch.delenv(abnahme_role.ROLE_ENV, raising=False)
    monkeypatch.setenv(abnahme_role.AGENT_NAME_ENV, abnahme_role.ABNAHME_AGENT_NAME)
    assert _take("abn-ivory-quiet-L3ZM") == "accept"
    assert _take("ivory-quiet-cobalt-S5DD") == "reject"         # ein echter Raum liefe sonst auf der Kopie
    assert _take("") == "reject"


def test_beide_worker_haengen_die_annahme_regel_ein():
    from agent import worker
    from agent.delta2 import worker as d2

    assert worker.build_worker_options().request_fnc is worker.request_job
    assert d2.build_worker_options().request_fnc is abnahme_role.request_job
    r = _Req("abn-x")
    asyncio.run(worker.request_job(r))
    assert r.did in ("accept", "reject")                        # reicht an abnahme_role durch


class _Kaputt:
    """req, dessen Raum sich nicht lesen lässt (Review #1075)."""
    did = None

    @property
    def room(self):
        raise RuntimeError("kaputt")

    async def accept(self):
        self.did = "accept"

    async def reject(self):
        self.did = "reject"


def test_kaputter_request_verliert_nie_einen_echten_call(prod):
    r = _Kaputt()
    asyncio.run(abnahme_role.request_job(r))
    assert r.did == "accept"


def test_fehler_in_der_pruefung_selbst_nimmt_beim_echten_worker_an(prod, monkeypatch):
    monkeypatch.setattr(abnahme_role, "worker_may_take", lambda room: 1 / 0)
    assert _take("ivory-quiet-cobalt-S5DD") == "accept"


def test_kaputter_request_beim_abnahme_worker_wird_abgelehnt(monkeypatch):
    """Der Abnahme-Worker nimmt nur nachweislich eigene Räume: im Zweifel nein, sonst liefe ein echter Raum auf der Kopie."""
    monkeypatch.delenv(abnahme_role.ROLE_ENV, raising=False)
    monkeypatch.setenv(abnahme_role.AGENT_NAME_ENV, abnahme_role.ABNAHME_AGENT_NAME)
    r = _Kaputt()
    asyncio.run(abnahme_role.request_job(r))
    assert r.did == "reject"


class _OhneRaum:
    """req ganz ohne Attribut room (Review #1075)."""
    did = None

    async def accept(self):
        self.did = "accept"

    async def reject(self):
        self.did = "reject"


def test_request_ohne_raum_echter_worker_nimmt_an(prod):
    r = _OhneRaum()
    asyncio.run(abnahme_role.request_job(r))
    assert r.did == "accept"


def test_request_ohne_raum_abnahme_worker_lehnt_ab(monkeypatch):
    monkeypatch.delenv(abnahme_role.ROLE_ENV, raising=False)
    monkeypatch.setenv(abnahme_role.AGENT_NAME_ENV, abnahme_role.ABNAHME_AGENT_NAME)
    r = _OhneRaum()
    asyncio.run(abnahme_role.request_job(r))
    assert r.did == "reject"


def test_auch_eine_werfende_logzeile_verhindert_die_antwort_nicht(prod, monkeypatch):
    """Ilka: wirft die Logzeile, wurde der Job weder angenommen noch abgelehnt, und ein echter Call blieb ohne Delta."""
    def _boom(*a, **k):
        raise RuntimeError("log kaputt")
    monkeypatch.setattr(abnahme_role.logger, "warning", _boom)
    monkeypatch.setattr(abnahme_role.logger, "error", _boom)
    assert _take("abn-x") == "reject"                       # Ablehnung kommt trotz kaputter Logzeile an
    monkeypatch.setattr(abnahme_role, "worker_may_take", lambda room: 1 / 0)
    assert _take("ivory-quiet-cobalt-S5DD") == "accept"     # Fehler in der Prüfung UND kaputtes Log: angenommen
