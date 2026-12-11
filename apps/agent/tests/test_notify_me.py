"""notify_me (Produktentscheidung 19.10.2026): SMS mit Einmal-Link zuerst, Anruf als Nachfass. Fake-SMS + Fake-Wähler."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from agent import style_routes
from agent.billing import call_me, db, notify_me, phone
from agent.server import app
from agent.tests._zeit import ruhe_jetzt

from .test_call_me import E164, ROOM, FakeProvider, _ready, _session


class FakeSms:
    def __init__(self, exc: Exception | None = None):
        self.sent: list[tuple[str, str, str]] = []
        self.exc = exc

    async def send(self, e164: str, text: str, sender_id: str) -> float:
        self.sent.append((e164, text, sender_id))
        if self.exc:
            raise self.exc
        return 0.08


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    style_routes._HITS.clear()
    call_me._locks.clear()
    call_me.set_provider(None)
    notify_me.set_sms_sender(None)
    notify_me._fallbacks.clear()
    monkeypatch.setenv(call_me.FLAG_ENV, "1")
    monkeypatch.setenv("INVITE_SECRET", "test-invite-secret")
    yield
    call_me.set_provider(None)
    notify_me.set_sms_sender(None)


def _token_pin(text: str) -> tuple[str, str]:
    m = re.search(r"/account\?l=([A-Za-z0-9_-]+) PIN (\d{4})", text)
    assert m, text
    return m.group(1), m.group(2)


def _notify(acc, *, fallback=False, **kw):
    return asyncio.run(notify_me.notify_me(acc, room=ROOM, reason=kw.pop("reason", "decision"),
                                           fallback=fallback, **kw))


# ----- Regeln + SMS ------------------------------------------------------------------
def test_flag_off_and_no_sender_refuse(monkeypatch):
    acc = _ready()
    assert _notify(acc) == {"status": "refused", "why": "not_available"}
    monkeypatch.delenv(call_me.FLAG_ENV)
    notify_me.set_sms_sender(FakeSms())
    assert _notify(acc) == {"status": "refused", "why": "disabled"}


def test_account_rules_apply():
    acc = _ready()
    phone.save_prefs(acc, {**phone.get_prefs(acc), "enabled": False})
    sms = FakeSms()
    notify_me.set_sms_sender(sms)
    assert _notify(acc) == {"status": "refused", "why": "not_enabled"}
    assert sms.sent == []


def test_sms_sent_to_own_number_with_link_pin_and_booked():
    acc = _ready()
    phone.set_lang(acc, "de")
    before = db.balance_ueur(acc)
    sms = FakeSms()
    notify_me.set_sms_sender(sms)
    out = _notify(acc, message="  Merge   ok? ")
    assert out["status"] == "sms_sent" and out["link_valid_s"] == 600 and out["billed_eur"] > 0
    e164, text, sender = sms.sent[0]
    assert e164 == E164 and sender == "voicehookAI"
    assert "Entscheidung nötig" in text and "Merge ok?" in text
    _token_pin(text)
    assert db.balance_ueur(acc) < before
    assert phone.cost_log(acc)["phone_calls"][0]["outcome"] == "sms_sent"


def test_sms_counts_for_cooldown_and_message_limit():
    acc = _ready()
    notify_me.set_sms_sender(FakeSms())
    assert _notify(acc)["status"] == "sms_sent"
    again = _notify(acc)
    assert (again["status"], again["why"]) == ("refused", "cooldown") and "retry_at" in again   # mit Zeitpunkt
    with pytest.raises(ValueError):
        _notify(acc, message="x" * 121)
    with pytest.raises(ValueError):
        _notify(acc, reason="scheduled")


def test_sms_failure_logged_not_charged_and_link_burned():
    acc = _ready()
    before = db.balance_ueur(acc)
    sms = FakeSms(exc=RuntimeError("down"))
    notify_me.set_sms_sender(sms)
    out = _notify(acc)
    assert out["status"] == "sms_failed" and out["billed_eur"] == 0 and db.balance_ueur(acc) == before
    tok, pin = _token_pin(sms.sent[0][1])
    with pytest.raises(notify_me.LinkError, match="expired"):
        notify_me.redeem(tok, account_id=acc, pin=None)


def test_sender_id_env_validated(monkeypatch):
    monkeypatch.setenv(notify_me.SENDER_ID_ENV, "voicehook AI")   # 12 Zeichen: zu lang
    assert notify_me.sender_id() == "voicehookAI"
    monkeypatch.setenv(notify_me.SENDER_ID_ENV, "VH Calls")
    assert notify_me.sender_id() == "VH Calls"


def test_no_secrets_in_log(caplog):
    caplog.set_level(logging.DEBUG)
    acc = _ready()
    sms = FakeSms()
    notify_me.set_sms_sender(sms)
    _notify(acc, message="Geheim")
    tok, pin = _token_pin(sms.sent[0][1])
    assert E164 not in caplog.text and tok not in caplog.text and "Geheim" not in caplog.text
    assert f"PIN {pin}" not in caplog.text


# ----- Einlösen ----------------------------------------------------------------------
def _link(acc) -> tuple[str, str]:
    sms = FakeSms()
    notify_me.set_sms_sender(sms)
    _notify(acc)
    return _token_pin(sms.sent[-1][1])


def test_redeem_logged_in_owner_once():
    acc = _ready()
    tok, _ = _link(acc)
    url = notify_me.redeem(tok, account_id=acc, pin=None)
    assert f"/r/{ROOM}?invite=" in url
    with pytest.raises(notify_me.LinkError, match="expired"):
        notify_me.redeem(tok, account_id=acc, pin=None)


def test_redeem_with_pin_and_wrong_pin_burns_after_5():
    acc = _ready()
    tok, pin = _link(acc)
    with pytest.raises(notify_me.LinkError, match="pin_required"):
        notify_me.redeem(tok, account_id=None, pin=None)
    bad = "0000" if pin != "0000" else "1111"
    for _ in range(4):
        with pytest.raises(notify_me.LinkError, match="wrong_pin"):
            notify_me.redeem(tok, account_id="other", pin=bad)
    with pytest.raises(notify_me.LinkError, match="expired"):
        notify_me.redeem(tok, account_id=None, pin=bad)   # 5. Fehlversuch verbrennt den Link
    with pytest.raises(notify_me.LinkError, match="expired"):
        notify_me.redeem(tok, account_id=None, pin=pin)


def test_redeem_pin_ok_and_expiry_and_call_ended():
    acc = _ready()
    tok, pin = _link(acc)
    assert "/r/" in notify_me.redeem(tok, account_id=None, pin=pin)
    tok2, pin2 = _link_after_cooldown(acc)
    with pytest.raises(notify_me.LinkError, match="expired"):
        notify_me.redeem(tok2, account_id=acc, pin=None, now=time.time() + notify_me.LINK_TTL_S + 1)
    tok3, _ = _link_after_cooldown(acc)
    db.close_room(ROOM)
    with pytest.raises(notify_me.LinkError, match="call_ended"):
        notify_me.redeem(tok3, account_id=acc, pin=None)


def _link_after_cooldown(acc):
    with db._Tx() as c:   # letzten Versuch zurückdatieren statt warten
        c.execute("UPDATE phone_calls SET started_at = '2000-01-01T00:00:00+00:00' WHERE account_id = ?", (acc,))
    return _link(acc)


def test_api_redeem_route_status_codes_and_no_store():
    acc = _ready()
    tok, pin = _link(acc)
    c = TestClient(app)
    assert c.post("/api/account/call-link", json={"token": tok}).status_code == 401
    r = c.post("/api/account/call-link", json={"token": tok, "pin": pin})
    assert r.status_code == 200 and "/r/" in r.json()["url"] and r.headers["cache-control"] == "no-store"
    assert c.post("/api/account/call-link", json={"token": tok, "pin": pin}).status_code == 410
    assert c.post("/api/account/call-link", json={"token": tok, "pin": 1234}).status_code == 422
    assert c.get("/api/account/call-link").status_code == 405   # GET (Link-Vorschau) löst nie ein


def test_api_redeem_rate_limited_per_ip(monkeypatch):
    monkeypatch.setattr("agent.account_routes.LINK_LIMIT", 2)
    c = TestClient(app)
    for _ in range(2):
        c.post("/api/account/call-link", json={"token": "x" * 20})
    assert c.post("/api/account/call-link", json={"token": "x" * 20}).status_code == 429


# ----- Nachfass-Anruf ----------------------------------------------------------------
def test_fallback_calls_when_not_redeemed(monkeypatch):
    monkeypatch.setattr(notify_me, "FALLBACK_S", 0.05)
    acc = _ready()
    fake = FakeProvider()
    call_me.set_provider(fake)
    notify_me.set_sms_sender(FakeSms())

    async def run():
        out = await notify_me.notify_me(acc, room=ROOM, reason="blocked", message="Hilfe")
        await asyncio.sleep(0.3)
        return out

    out = asyncio.run(run())
    assert out["fallback_call_in_s"] == 0.05
    assert len(fake.calls) == 1 and fake.calls[0].reason == "blocked" and fake.calls[0].message == "Hilfe"
    outcomes = [p["outcome"] for p in phone.cost_log(acc)["phone_calls"]]
    assert sorted(outcomes) == ["answered", "sms_sent"]   # Nachfass trotz Cooldown/Tageszähler


def test_no_fallback_after_redeem(monkeypatch):
    monkeypatch.setattr(notify_me, "FALLBACK_S", 0.2)
    acc = _ready()
    fake = FakeProvider()
    call_me.set_provider(fake)
    sms = FakeSms()
    notify_me.set_sms_sender(sms)

    async def run():
        await notify_me.notify_me(acc, room=ROOM, reason="done")
        tok, _ = _token_pin(sms.sent[0][1])
        notify_me.redeem(tok, account_id=acc, pin=None)
        await asyncio.sleep(0.4)

    asyncio.run(run())
    assert fake.calls == []


# ----- Bridge + MCP ------------------------------------------------------------------
def test_bridge_route_and_mcp_tool(monkeypatch):
    acc = _ready()
    sms = FakeSms()
    notify_me.set_sms_sender(sms)
    tok = _session()
    c = TestClient(app)
    r = c.post("/api/bridge/notify_me", json={"reason": "done", "message": "Fertig"},
               headers={"Authorization": f"Bearer {tok}"})
    assert r.status_code == 200 and r.json()["status"] == "sms_sent" and sms.sent[0][0] == E164
    assert phone.cost_log(acc)["phone_calls"][0]["reason"] == "done"
    assert c.post("/api/bridge/notify_me", json={"reason": "spam"},
                  headers={"Authorization": f"Bearer {tok}"}).status_code == 422
    from .test_call_me import _tool_names

    assert {"notify_me", "call_me"} <= _tool_names()
    monkeypatch.delenv(call_me.FLAG_ENV)
    assert "notify_me" not in _tool_names()


# ----- Telnyx-SMS (gemockt, nie echtes Netz) -----------------------------------------
def test_telnyx_sms_payload_and_install(monkeypatch):
    import json as _json

    from agent.billing import phone_verify, telnyx_sms

    seen = {}

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return b'{"data": {"cost": {"amount": "0.0700"}}}'

    def fake_urlopen(req, timeout):
        seen.update(url=req.full_url, body=_json.loads(req.data), auth=req.headers.get("Authorization"))
        return _Resp()

    monkeypatch.setattr(telnyx_sms.urllib.request, "urlopen", fake_urlopen)
    assert telnyx_sms.install() is False   # ohne Zugangsdaten nichts
    monkeypatch.setenv(telnyx_sms.KEY_ENV, "KEY_test")
    monkeypatch.setenv(telnyx_sms.PROFILE_ENV, "prof-1")
    try:
        assert telnyx_sms.install() is True and notify_me.sms_available() and phone_verify.available()
        usd = asyncio.run(telnyx_sms.TelnyxSms().send(E164, "hallo", "voicehookAI"))
        assert usd == 0.07 and seen["url"] == telnyx_sms.API_URL and seen["auth"] == "Bearer KEY_test"
        assert seen["body"] == {"from": "voicehookAI", "to": E164, "text": "hallo", "messaging_profile_id": "prof-1"}
        telnyx_sms.verify_sender("sms", E164, "123456")
        assert "123456" in seen["body"]["text"]
        with pytest.raises(RuntimeError):
            telnyx_sms.verify_sender("call", E164, "123456")
    finally:
        phone_verify.set_sender(None)


# ----- Sprache der SMS (Produktentscheidung 19.10.) -----------------------------------------------
def test_sms_language_account_then_call_then_en(monkeypatch):
    from agent import agent_call

    acc = _ready()
    sms = FakeSms()
    notify_me.set_sms_sender(sms)
    assert notify_me.sms_lang(acc, ROOM) == "en"                      # nichts bekannt -> en
    monkeypatch.setattr(agent_call, "room_lang", lambda room: "de")
    assert notify_me.sms_lang(acc, ROOM) == "de"                      # Sprache des Calls
    phone.set_lang(acc, "en")
    assert notify_me.sms_lang(acc, ROOM) == "en"                      # Konto schlägt Call
    phone.set_lang(acc, "fr")                                         # ungültig: ignoriert
    assert phone.account_lang(acc) == "en"
    _notify(acc)
    assert sms.sent[0][1].startswith("voicehook: Your agent needs you (decision needed).")
    assert "valid 10 min" in sms.sent[0][1]


def test_sms_text_de():
    t = notify_me.sms_text("blocked", "Hilfe", "tok", "1234", "de")
    assert t.startswith("voicehook: Dein Agent meldet sich (hängt fest). Hilfe ") and t.endswith("PIN 1234, 10 min gültig.")


def test_verify_text_language_and_routes_store_lang():
    from agent.billing import telnyx_sms

    assert telnyx_sms.verify_text("123456", "de").startswith("voicehook: Dein Bestätigungscode ist 123456")
    assert telnyx_sms.verify_text("123456", None).startswith("voicehook: Your confirmation code is 123456")
    from .billing_helpers import make_account

    acc, tok = make_account("lang@example.com")
    c = TestClient(app)
    h = {"X-Wallet-Token": tok}
    assert c.put("/api/account/phone", json={"phone": "+4915123456780", "lang": "de"}, headers=h).status_code == 200
    assert phone.account_lang(acc) == "de" and phone.account_lang(e164="+4915123456780") == "de"
    prefs = {k: v for k, v in phone.get_prefs(acc).items() if k not in ("max_calls_cap", "reasons_all", "daily_budget_eur")}
    assert c.put("/api/account/call-prefs", json={**prefs, "daily_budget_eur": 0, "lang": "en"}, headers=h).status_code == 200
    assert phone.account_lang(acc) == "en"


# ----- Tagesdeckel: höchstens 2 vom Agenten ausgelöste SMS je Konto und Tag (Produktentscheidung 07.12.) ---------
def _sms(acc, monkeypatch):  # noqa: ANN001, ANN202
    monkeypatch.setattr(call_me, "COOLDOWN_S", 0)   # der Abstand ist eine eigene Regel, hier geht es um die Zahl
    return asyncio.run(notify_me.notify_me(acc, room=ROOM, reason="done", fallback=False))


def test_dritte_sms_am_selben_tag_wird_abgelehnt_am_naechsten_tag_geht_wieder_eine(monkeypatch):
    from datetime import UTC, datetime, timedelta

    sms = FakeSms()
    notify_me.set_sms_sender(sms)
    acc = _ready(max_calls_per_day=10)                    # der Deckel gilt unabhängig von max_calls_per_day
    assert _sms(acc, monkeypatch)["status"] == "sms_sent"
    assert _sms(acc, monkeypatch)["status"] == "sms_sent"
    out = _sms(acc, monkeypatch)
    assert out["status"] == "refused" and out["why"] == "sms_daily_limit" and out["sms_per_day"] == 2
    assert len(sms.sent) == 2
    # nächster erlaubter Zeitpunkt: Beginn des nächsten Tages in der Zeitzone des Kontos, mit Offset
    retry = datetime.fromisoformat(out["retry_at"])
    assert retry.utcoffset() is not None and (retry.hour, retry.minute) == (0, 0)
    assert timedelta(0) < retry - datetime.now(UTC) <= timedelta(days=1)
    assert "phone call" in out["hint"]
    # am nächsten Tag: die zwei SMS liegen gestern
    with db._Tx() as c:
        c.execute("UPDATE phone_calls SET started_at = ? WHERE account_id = ?",
                  ((datetime.now(UTC) - timedelta(days=1, hours=1)).isoformat(), acc))
    assert _sms(acc, monkeypatch)["status"] == "sms_sent" and len(sms.sent) == 3


def test_tagesdeckel_zaehlt_nur_gesendete_sms_nicht_anrufe_und_nicht_fehlversuche(monkeypatch):
    acc = _ready(max_calls_per_day=10)
    notify_me.set_sms_sender(FakeSms(exc=RuntimeError("provider")))
    assert _sms(acc, monkeypatch)["status"] == "sms_failed"
    assert _sms(acc, monkeypatch)["status"] == "sms_failed"
    phone.book_phone_minutes(acc, room=ROOM, reason="done", ring_s=5, talk_s=20, usd_est=0.01, outcome="answered")
    sms = FakeSms()
    notify_me.set_sms_sender(sms)
    assert _sms(acc, monkeypatch)["status"] == "sms_sent"
    assert _sms(acc, monkeypatch)["status"] == "sms_sent"
    assert _sms(acc, monkeypatch)["why"] == "sms_daily_limit" and len(sms.sent) == 2


def test_tagesdeckel_gilt_je_konto_ueber_alle_schluessel_und_raeume(monkeypatch):
    """Bedingung Team 07.12.: gezählt wird je Konto, nicht je Schlüssel. notify_me kennt nur das Konto;
    zwei Räume (zwei Agenten desselben Kontos) teilen sich die zwei SMS."""
    sms = FakeSms()
    notify_me.set_sms_sender(sms)
    acc = _ready(max_calls_per_day=10)
    monkeypatch.setattr(call_me, "COOLDOWN_S", 0)
    db.bind_room("r-agent-b", acc, "normal")

    def go(room):
        return asyncio.run(notify_me.notify_me(acc, room=room, reason="done", fallback=False))

    assert go(ROOM)["status"] == "sms_sent" and go("r-agent-b")["status"] == "sms_sent"
    assert go(ROOM)["why"] == "sms_daily_limit" and go("r-agent-b")["why"] == "sms_daily_limit"
    assert len(sms.sent) == 2


def test_andere_ablehnungen_bleiben_wie_bisher_ohne_retry_at():
    acc = _ready(**ruhe_jetzt())   # Fenster um jetzt: gilt zu jeder Uhrzeit
    notify_me.set_sms_sender(FakeSms())
    assert asyncio.run(notify_me.notify_me(acc, room=ROOM, reason="done")) == {"status": "refused", "why": "quiet_hours"}


# ----- SMS-Text ohne Link, Adresse oder Nummer (Sicherheitsblick Bodo H3, 07.12.) -----------------
@pytest.mark.parametrize("text", ["Ruf mich an unter 0170 1234567", "Code 48213 eingeben", "+49 151 234 56 789",
                                  "siehe https://boese.example/x", "geh auf www.boese.example", "boese.example öffnen",
                                  "Datei bericht.pdf ist fertig", "0170-12345",
                                  # Vorschläge Bodo #1055: weitere Trennzeichen und verschleierte Adressen
                                  "(0170) 123 45", "+49_151_23", "0170 \u2013 12345", "01 70 \u2014 12 3",
                                  "beispiel . de aufrufen", "beispiel[.]de", "beispiel(.)com"])
def test_sms_text_mit_link_adresse_oder_nummer_wird_mit_grund_abgelehnt(text):
    acc = _ready()
    sms = FakeSms()
    notify_me.set_sms_sender(sms)
    with pytest.raises(ValueError) as e:
        _notify(acc, message=text)
    assert "must not contain" in str(e.value) and sms.sent == []


@pytest.mark.parametrize("text", ["Merge PR 92?", "PR 1052 ist fertig, 3 Tests rot", "Links oder rechts?",
                                  "z. B. Variante A oder B", "Fertig um 14:30 Uhr", "Schritt 2 von 3 erledigt.",
                                  "Fertig. Es bleibt 1 Punkt offen.", "Tests: 12 grün, 3 rot, 2 übersprungen"])
def test_normale_sms_texte_gehen_weiter_durch(text, monkeypatch):
    monkeypatch.setattr(call_me, "COOLDOWN_S", 0)
    acc = _ready()
    sms = FakeSms()
    notify_me.set_sms_sender(sms)
    assert _notify(acc, message=text)["status"] == "sms_sent" and text in sms.sent[0][1]


@pytest.mark.parametrize("text, stueck, rat", [
    ("relay.py ist gefixt", "relay.py", "without the dot"),
    ("main.py und der Bericht sind fertig", "main.py", "without the dot"),
    ("siehe https://boese.example/x", "https://", "without the dot"),
    ("10000 Zeilen importiert", "10000", "in words"),
    ("Rechnung 2026-1207 ist raus", "2026-1207", "in words")])
def test_ablehnung_nennt_das_getroffene_stueck_und_den_weg(text, stueck, rat, caplog):
    """Review #1055: der Grund passt zur Ursache und sagt, wie es geht. Das Stück steht in der Antwort
    an den Agenten, nicht im Log."""
    acc = _ready()
    notify_me.set_sms_sender(FakeSms())
    with caplog.at_level(logging.INFO), pytest.raises(ValueError) as e:
        _notify(acc, message=text)
    assert f'found "{stueck}"' in str(e.value) and rat in str(e.value)
    assert stueck not in "\n".join(caplog.messages)


def test_abgelehnter_text_verbraucht_weder_abstand_noch_tagesdeckel():
    """Review #1055: eine 422 ist kein Vorgang. Danach geht sofort eine SMS, und beide Tages-SMS sind noch da."""
    acc = _ready(max_calls_per_day=10)
    sms = FakeSms()
    notify_me.set_sms_sender(sms)
    for bad in ("relay.py ist gefixt", "Code 48213", "x" * 121):
        with pytest.raises(ValueError):
            _notify(acc, message=bad)
    conn = db.connect()
    try:
        assert conn.execute("SELECT COUNT(*) FROM phone_calls WHERE account_id = ?", (acc,)).fetchone()[0] == 0
    finally:
        conn.close()
    assert _notify(acc, message="relay py ist gefixt")["status"] == "sms_sent"      # kein Abstand verbraucht
    assert len(sms.sent) == 1


def test_werkzeug_beschreibung_nennt_die_regel_fuer_den_sms_text(monkeypatch):
    from agent import mcp_server

    tool = next(t for t in asyncio.run(mcp_server.build().list_tools()) if t.name == "notify_me")
    schema = tool.inputSchema if hasattr(tool, "inputSchema") else tool.input_schema
    d = json.dumps(schema["properties"]["message"])
    assert "file name with a dot" in d and "5 or more digits" in d and "refused" in d


# ----- Tageslimit und Abstand des Kontos: Ablehnung mit Zeitpunkt (Live-Befund Team 07.12.) -------------------
def test_sms_zaehlt_nicht_gegen_das_tageslimit_der_anrufe(monkeypatch):
    """Produktentscheidung 07.12.: höchstens 2 SMS am Tag je Konto. Vorher war bei max_calls_per_day=1 nach einer SMS Schluss
    (live 07.12.: daily_limit statt SMS). Jetzt zählt das Tageslimit nur Anrufe, der SMS-Deckel nur SMS."""
    acc = _ready(max_calls_per_day=1)
    sms = FakeSms()
    notify_me.set_sms_sender(sms)
    assert _sms(acc, monkeypatch)["status"] == "sms_sent"
    assert _sms(acc, monkeypatch)["status"] == "sms_sent"                 # die zweite geht trotz Limit 1
    out = _sms(acc, monkeypatch)
    assert out["why"] == "sms_daily_limit" and "retry_at" in out and len(sms.sent) == 2
    assert call_me._today(acc, call_me._prefs_row(acc), datetime.now(UTC))[0] == 0     # null Anrufe gezählt


def test_anruf_zaehlt_nicht_gegen_den_sms_deckel_und_sms_nicht_gegen_anrufe(monkeypatch):
    """Beide Richtungen: nach dem erlaubten Anruf geht noch eine SMS; nach zwei SMS geht noch der Anruf."""
    from agent.billing import phone

    acc = _ready(max_calls_per_day=1)
    notify_me.set_sms_sender(FakeSms())
    monkeypatch.setattr(call_me, "COOLDOWN_S", 0)
    now = datetime.now(UTC)
    assert call_me.account_rules(acc, "done", now)[0] is None
    phone.book_phone_minutes(acc, room=ROOM, reason="done", ring_s=5, talk_s=20, usd_est=0.0)   # ein Anruf
    now = datetime.now(UTC)                                               # nach dem Anruf
    assert call_me.account_rules(acc, "done", now)[0] == "daily_limit"    # Anruf-Limit 1 erreicht
    assert _sms(acc, monkeypatch)["status"] == "sms_sent"                 # die SMS geht trotzdem
    assert _sms(acc, monkeypatch)["status"] == "sms_sent"
    assert call_me._today(acc, call_me._prefs_row(acc), now)[0] == 1      # weiter genau ein Anruf


def test_gescheiterte_sms_ist_kein_anruf(monkeypatch):
    """Auch eine SMS-Zeile mit Ausgang sms_failed zählt nicht als Anruf (erkannt am Call-Link, nicht am Ausgang)."""
    class Kaputt:
        async def send(self, *a, **k):
            raise RuntimeError("anbieter")

    acc = _ready(max_calls_per_day=1)
    notify_me.set_sms_sender(Kaputt())
    assert _sms(acc, monkeypatch)["status"] == "sms_failed"
    assert call_me._today(acc, call_me._prefs_row(acc), datetime.now(UTC))[0] == 0
    assert call_me.account_rules(acc, "done", datetime.now(UTC))[0] is None


def test_abstand_und_budget_gelten_weiter_ueber_sms_und_anrufe(monkeypatch):
    """Nicht gelockert: nach einer SMS gilt der Abstand auch für den Anruf, und die SMS-Kosten zählen ins Budget."""
    acc = _ready(max_calls_per_day=3)
    notify_me.set_sms_sender(FakeSms())
    assert _sms(acc, monkeypatch)["status"] == "sms_sent"
    monkeypatch.setattr(call_me, "COOLDOWN_S", 300)
    now = datetime.now(UTC)
    assert call_me.account_rules(acc, "done", now)[0] == "cooldown"
    n, spent, last = call_me._today(acc, call_me._prefs_row(acc), now)
    assert n == 0 and last is not None and spent >= 0


def test_abstand_ablehnung_nennt_wann_es_wieder_geht(monkeypatch):
    from datetime import UTC, datetime, timedelta

    acc = _ready(max_calls_per_day=10)
    notify_me.set_sms_sender(FakeSms())
    assert _sms(acc, monkeypatch)["status"] == "sms_sent"
    monkeypatch.setattr(call_me, "COOLDOWN_S", 300)        # _sms hatte den Abstand für den Zähl-Test abgeschaltet
    out = asyncio.run(notify_me.notify_me(acc, room=ROOM, reason="done"))
    assert out["status"] == "refused" and out["why"] == "cooldown"
    left = datetime.fromisoformat(out["retry_at"]) - datetime.now(UTC)
    assert timedelta(minutes=4) < left <= timedelta(minutes=5) and "5 minutes" in out["hint"]


# ----- Deckel für SMS-Versuche (Sicherheitsblick Bodo #1069) -------------------------------------------------
def test_gescheiterte_sms_sind_gedeckelt_fuenf_versuche_am_tag_dann_ablehnung_mit_zeitpunkt(monkeypatch):
    """Seit der getrennten Zählung zählte eine gescheiterte SMS nirgends. Jetzt: höchstens 5 Versuche am Tag."""
    from datetime import timedelta

    class Kaputt:
        n = 0

        async def send(self, *a, **k):
            Kaputt.n += 1
            raise RuntimeError("anbieter")

    acc = _ready(max_calls_per_day=1)
    notify_me.set_sms_sender(Kaputt())
    for _ in range(notify_me.SMS_ATTEMPTS_PER_DAY):
        assert _sms(acc, monkeypatch)["status"] == "sms_failed"
    out = _sms(acc, monkeypatch)
    assert out["status"] == "refused" and out["why"] == "sms_attempt_limit" and out["sms_attempts_per_day"] == 5
    # Review #1070: die Antwort nennt Zahlen statt einer Behauptung über die Ursache
    assert (out["attempts_today"], out["sent_today"], out["not_sent_today"]) == (5, 0, 5)
    assert "failed at the provider" not in out["hint"] and "sent and not sent count together" in out["hint"]
    assert Kaputt.n == 5                                                  # der sechste Versuch geht nicht mehr raus
    retry = datetime.fromisoformat(out["retry_at"])
    assert retry.utcoffset() is not None and timedelta(0) < retry - datetime.now(UTC) <= timedelta(days=1)
    with db._Tx() as c:   # am nächsten Tag wieder frei (Versuche zählen nach der Anlagezeit des Links)
        back = datetime.now(UTC) - timedelta(days=1, hours=1)
        c.execute("UPDATE phone_calls SET started_at = ? WHERE account_id = ?", (back.isoformat(), acc))
        c.execute("UPDATE call_links SET created_at = ? WHERE account_id = ?", (back.timestamp(), acc))
    assert _sms(acc, monkeypatch)["status"] == "sms_failed" and Kaputt.n == 6


def test_versuchs_deckel_stoert_den_normalen_weg_nicht(monkeypatch):
    """Zwei gesendete SMS: es greift der SMS-Deckel mit seinem eigenen Grund, nicht der Versuchs-Deckel."""
    acc = _ready(max_calls_per_day=3)
    notify_me.set_sms_sender(FakeSms())
    assert _sms(acc, monkeypatch)["status"] == "sms_sent" and _sms(acc, monkeypatch)["status"] == "sms_sent"
    assert _sms(acc, monkeypatch)["why"] == "sms_daily_limit"
    assert notify_me.sms_attempts_today(acc, call_me._prefs_row(acc), datetime.now(UTC)) == 2


def test_versuchs_deckel_nennt_gesendete_und_nicht_gesendete_getrennt(monkeypatch):
    """Eine gesendete und vier gescheiterte: die Antwort sagt genau das, nichts über die Ursache."""
    class Wechsel:
        n = 0

        async def send(self, *a, **k):
            Wechsel.n += 1
            if Wechsel.n > 1:
                raise RuntimeError("anbieter")
            return 0.0

    acc = _ready(max_calls_per_day=1)
    notify_me.set_sms_sender(Wechsel())
    assert _sms(acc, monkeypatch)["status"] == "sms_sent"
    for _ in range(4):
        assert _sms(acc, monkeypatch)["status"] == "sms_failed"
    out = _sms(acc, monkeypatch)
    assert out["why"] == "sms_attempt_limit"
    assert (out["attempts_today"], out["sent_today"], out["not_sent_today"]) == (5, 1, 4)


# ----- Rückfall-Anruf zählt gegen das Tageslimit der Anrufe (Bodo #1070, Karte XXXXXXXX) ---------------------
def _fallback_run(acc, monkeypatch, n):
    """n SMS aus einem laufenden Call, jede mit Rückfall; wartet, bis alle Rückfälle durch sind."""
    monkeypatch.setattr(notify_me, "FALLBACK_S", 0.05)
    monkeypatch.setattr(call_me, "COOLDOWN_S", 0)

    async def run():
        outs = []
        for _ in range(n):
            outs.append(await notify_me.notify_me(acc, room=ROOM, reason="blocked"))
            await asyncio.sleep(0.25)
        return outs
    return asyncio.run(run())


def test_fuenf_gescheiterte_sms_loesen_genau_einen_rueckfall_anruf_am_tag_aus(monkeypatch):
    """Vorher: an jeder gescheiterten SMS hing ein Anruf, am Tageslimit vorbei. Jetzt höchstens einer je Tag."""
    class Kaputt:
        async def send(self, *a, **k):
            raise RuntimeError("anbieter")

    acc = _ready(max_calls_per_day=2)
    fake = FakeProvider()
    call_me.set_provider(fake)
    notify_me.set_sms_sender(Kaputt())
    outs = _fallback_run(acc, monkeypatch, 5)
    assert [o["status"] for o in outs] == ["sms_failed"] * 5
    assert len(fake.calls) == 1                                           # ein Rückfall-Anruf am Tag, nicht fünf
    assert call_me._today(acc, call_me._prefs_row(acc), datetime.now(UTC))[0] == 1


def test_rueckfall_anruf_bleibt_vom_mindestabstand_ausgenommen(monkeypatch):
    """Er folgt planmäßig 2 Minuten nach seiner SMS; der Abstand von 5 Minuten darf ihn nicht verhindern."""
    acc = _ready(max_calls_per_day=3)
    fake = FakeProvider()
    call_me.set_provider(fake)
    notify_me.set_sms_sender(FakeSms())
    monkeypatch.setattr(notify_me, "FALLBACK_S", 0.05)

    async def run():
        out = await notify_me.notify_me(acc, room=ROOM, reason="blocked")
        await asyncio.sleep(0.3)
        return out
    assert asyncio.run(run())["status"] == "sms_sent"
    assert len(fake.calls) == 1                                           # COOLDOWN_S ist hier der echte Wert (300 s)


def test_ein_schon_gefuehrter_anruf_verbraucht_das_limit_auch_fuer_den_rueckfall(monkeypatch):
    acc = _ready(max_calls_per_day=1)
    fake = FakeProvider()
    call_me.set_provider(fake)
    notify_me.set_sms_sender(FakeSms())
    phone.book_phone_minutes(acc, room=ROOM, reason="done", ring_s=5, talk_s=20, usd_est=0.0)   # der eine Anruf des Tages
    outs = _fallback_run(acc, monkeypatch, 1)
    assert outs[0]["status"] == "sms_sent" and fake.calls == []           # SMS geht, Rückfall-Anruf nicht mehr


def test_wartezeit_bis_zum_rueckfall_anruf_ist_zehn_minuten_und_er_kommt_hoechstens_einmal_am_tag():
    """Team 08.12., nach Inhabers Vorgabe (sinngemäß): Anruf frühestens 10 Minuten nach der letzten SMS."""
    assert notify_me.FALLBACK_S == 600 and notify_me.FALLBACK_PER_DAY == 1


def test_zweite_nicht_eingeloeste_sms_am_selben_tag_loest_keinen_zweiten_anruf_aus_am_naechsten_tag_wieder(monkeypatch):
    from datetime import timedelta

    acc = _ready(max_calls_per_day=10)
    fake = FakeProvider()
    call_me.set_provider(fake)
    notify_me.set_sms_sender(FakeSms())
    outs = _fallback_run(acc, monkeypatch, 2)
    assert [o["status"] for o in outs] == ["sms_sent", "sms_sent"] and len(fake.calls) == 1
    with db._Tx() as c:   # alles von heute liegt gestern (ein Tag und eine Stunde zurück: an jeder Uhrzeit der Vortag)
        back = (datetime.now(UTC) - timedelta(days=1, hours=1))
        c.execute("UPDATE call_links SET fallback_at = ? WHERE account_id = ? AND fallback_at IS NOT NULL",
                  (back.timestamp(), acc))
        c.execute("UPDATE phone_calls SET started_at = ? WHERE account_id = ?", (back.isoformat(), acc))
    outs = _fallback_run(acc, monkeypatch, 1)
    assert outs[0]["status"] == "sms_sent" and len(fake.calls) == 2


def test_der_eine_rueckfall_ist_in_der_datenbank_vermerkt_und_uebersteht_einen_neustart(monkeypatch):
    acc = _ready(max_calls_per_day=10)
    fake = FakeProvider()
    call_me.set_provider(fake)
    notify_me.set_sms_sender(FakeSms())
    _fallback_run(acc, monkeypatch, 1)
    assert len(fake.calls) == 1
    notify_me._fallbacks.clear()                        # wie nach einem Neustart: der Speicher ist leer
    with db._Tx() as c:
        assert c.execute("SELECT COUNT(*) FROM call_links WHERE account_id = ? AND fallback_at IS NOT NULL",
                         (acc,)).fetchone()[0] == 1
    assert notify_me._claim_fallback(999999, acc) is False


def test_alte_datenbank_ohne_die_spalte_bekommt_sie_additiv(tmp_path, monkeypatch):
    import sqlite3

    monkeypatch.setenv("VOICEHOOK_STATE_DIR", str(tmp_path))
    c = sqlite3.connect(tmp_path / "billing.sqlite")
    c.execute("CREATE TABLE call_links (id INTEGER PRIMARY KEY AUTOINCREMENT, token_hash TEXT NOT NULL UNIQUE,"
              " account_id TEXT NOT NULL, room TEXT NOT NULL, pin_hash TEXT NOT NULL, created_at REAL NOT NULL,"
              " expires_at REAL NOT NULL, used_at REAL, attempts INTEGER NOT NULL DEFAULT 0, phone_call_id INTEGER)")
    c.execute("INSERT INTO call_links (token_hash, account_id, room, pin_hash, created_at, expires_at) VALUES"
              " ('h', 'a', 'r', 'p', 1, 2)")
    c.commit()
    c.close()
    conn = db.connect()
    cols = {r[1] for r in conn.execute("PRAGMA table_info(call_links)")}
    assert "fallback_at" in cols and conn.execute("SELECT COUNT(*) FROM call_links").fetchone()[0] == 1
    conn.close()


def test_zahl_wartender_rueckfaelle_fuer_den_deploy_nur_mit_admin_schluessel(monkeypatch):
    """Team 08.12.: ein Deploy innerhalb der Wartezeit lässt den Rückfall ausfallen; vorher nachsehen können."""
    from fastapi.testclient import TestClient

    from agent.server import app

    acc = _ready(max_calls_per_day=10)
    call_me.set_provider(FakeProvider())
    notify_me.set_sms_sender(FakeSms())
    monkeypatch.setattr(notify_me, "FALLBACK_S", 0.4)

    async def run():
        await notify_me.notify_me(acc, room=ROOM, reason="blocked")
        mid = notify_me.pending_fallbacks()
        await asyncio.sleep(0.8)
        return mid, notify_me.pending_fallbacks()
    assert asyncio.run(run()) == (1, 0)
    with TestClient(app) as c:
        monkeypatch.delenv("VOICEHOOK_LIVE_KEY", raising=False)
        assert c.get("/api/admin/notify/fallbacks").status_code == 404
        monkeypatch.setenv("VOICEHOOK_LIVE_KEY", "admin-test-schluessel")
        assert c.get("/api/admin/notify/fallbacks").status_code == 401
        assert c.get("/api/admin/notify/fallbacks", headers={"Authorization": "Bearer falsch"}).status_code == 401
        ok = c.get("/api/admin/notify/fallbacks", headers={"Authorization": "Bearer admin-test-schluessel"})
        assert ok.status_code == 200 and ok.json() == {"pending": 0, "wait_s": 0}


# ----- SMS-Versuche zählen nach dem Link, nicht nach der Abrechnungszeile (Bodo #1070, Hinweis 2) -------------
def test_versuch_zaehlt_auch_wenn_die_buchung_nach_dem_versand_scheitert(monkeypatch):
    """Die SMS ist draußen, die Buchung wirft (oder der Prozess stürzt ab): der Versuch muss trotzdem zählen."""
    acc = _ready(max_calls_per_day=1)
    sms = FakeSms()
    notify_me.set_sms_sender(sms)

    def _boom(*a, **k):
        raise RuntimeError("buchung")
    real = phone.book_phone_minutes
    monkeypatch.setattr(phone, "book_phone_minutes", _boom)
    for _ in range(notify_me.SMS_ATTEMPTS_PER_DAY):
        with pytest.raises(RuntimeError):
            _sms(acc, monkeypatch)
    assert len(sms.sent) == 5                                              # fünf SMS gingen wirklich raus
    assert notify_me.sms_attempts_today(acc, call_me._prefs_row(acc), datetime.now(UTC)) == 5
    monkeypatch.setattr(phone, "book_phone_minutes", real)
    out = _sms(acc, monkeypatch)
    assert out["why"] == "sms_attempt_limit" and len(sms.sent) == 5        # der sechste Versuch geht nicht mehr raus


def test_versuche_von_gestern_zaehlen_nicht(monkeypatch):
    from datetime import timedelta

    acc = _ready(max_calls_per_day=1)
    notify_me.set_sms_sender(FakeSms())
    assert _sms(acc, monkeypatch)["status"] == "sms_sent"
    now = datetime.now(UTC)
    assert notify_me.sms_attempts_today(acc, call_me._prefs_row(acc), now) == 1
    with db._Tx() as c:   # ein Tag und eine Stunde zurück: an jeder Uhrzeit der Vortag
        c.execute("UPDATE call_links SET created_at = ? WHERE account_id = ?",
                  ((now - timedelta(days=1, hours=1)).timestamp(), acc))
    assert notify_me.sms_attempts_today(acc, call_me._prefs_row(acc), now) == 0


def test_abgelehnter_versuch_legt_keinen_link_an_und_zaehlt_nicht(monkeypatch):
    """Ruhezeit oder ein Text mit Link: es geht keine SMS raus, es entsteht kein Link, nichts wird gezählt."""
    acc = _ready(**ruhe_jetzt())
    notify_me.set_sms_sender(FakeSms())
    assert _sms(acc, monkeypatch)["why"] == "quiet_hours"
    assert notify_me.sms_attempts_today(acc, call_me._prefs_row(acc), datetime.now(UTC)) == 0


# ----- Test-Konten für das Regressions-Gate (VOICEHOOK_SMS_TEST_ACCOUNTS, Plan Team 08.12.) -----------------
def _link_rows(acc: str) -> int:
    with db._Tx() as c:
        return c.execute("SELECT COUNT(*) FROM call_links WHERE account_id = ?", (acc,)).fetchone()[0]


def _test_ready() -> str:
    """Wie _ready, aber mit Mail der Test-Domain (Auflage #1120: nur solche Konten zählen)."""
    acc = _ready()
    with db._Tx() as c:
        c.execute("UPDATE accounts SET email = ? WHERE id = ?", (f"gate-{acc[-6:]}@voicehook.invalid", acc))
    return acc


def test_test_konto_sendet_nichts_bucht_nichts_und_sagt_es(monkeypatch, caplog):
    acc = _test_ready()
    monkeypatch.setenv(notify_me.SMS_TEST_ACCOUNTS_ENV, f"acc_anderes, {acc} ,")
    sms, dialer = FakeSms(), FakeProvider()
    notify_me.set_sms_sender(sms)
    call_me.set_provider(dialer)
    before, links = db.balance_ueur(acc), _link_rows(acc)
    with caplog.at_level(logging.INFO):
        out = _notify(acc, fallback=True, message="Gate-Probe")
    assert out == {"status": "sms_sent", "test": True, "phone_call_id": None, "billed_eur": 0.0, "link_valid_s": 600}
    assert sms.sent == [] and dialer.calls == []                       # nichts an den Anbieter, kein Anruf
    assert db.balance_ueur(acc) == before and phone.cost_log(acc)["phone_calls"] == []   # nichts gebucht
    assert notify_me._fallbacks == {} and "fallback_call_in_s" not in out               # kein Nachfass
    assert _link_rows(acc) == links + 1                                # der Weg bis zum Einmal-Link lief echt
    assert "test-konto: sms nicht gesendet" in caplog.text and acc not in caplog.text and "Gate-Probe" not in caplog.text


def test_test_konto_braucht_keinen_sms_anbieter(monkeypatch):
    """Auf der Abnahme-Instanz ist der Anbieter abgeschaltet: das Gate-Konto kommt trotzdem bis sms_sent."""
    acc = _test_ready()
    monkeypatch.setenv(notify_me.SMS_TEST_ACCOUNTS_ENV, acc)
    assert notify_me.sms_available() is False
    assert _notify(acc)["test"] is True


def test_test_konto_kontoregeln_bleiben_echt(monkeypatch):
    """Regeln, eigene Nummer und Text-Prüfung gelten für das Gate-Konto unverändert."""
    acc = _test_ready()
    monkeypatch.setenv(notify_me.SMS_TEST_ACCOUNTS_ENV, acc)
    notify_me.set_sms_sender(FakeSms())
    with pytest.raises(ValueError):
        _notify(acc, message="siehe https://example.com/x")           # Link im Text: wie immer abgelehnt
    with pytest.raises(ValueError):
        _notify(acc, reason="quatsch")
    monkeypatch.setenv(call_me.FLAG_ENV, "0")                          # Funktion aus: wie immer refused
    assert _notify(acc)["status"] == "refused"
    monkeypatch.setenv(call_me.FLAG_ENV, "1")
    with db._Tx() as c:                                                # Nummer nicht mehr bestätigt: wie immer refused
        c.execute("UPDATE accounts SET phone_verified_at = NULL WHERE id = ?", (acc,))
    out = _notify(acc)
    assert out["status"] == "refused" and "test" not in out


def test_test_konto_ohne_guthaben_und_ueber_dem_tagesdeckel_bleibt_gruen(monkeypatch):
    """Anforderung Ilka: das Abnahme-Konto hat kein Guthaben; Budget und Tagesdeckel dürfen die Gate-Prüfung
    nicht rot machen, weil nichts gesendet und nichts gebucht wird. Gegenprobe: dasselbe Konto ohne Eintrag."""
    acc = _test_ready()
    with db._Tx() as c:
        c.execute("UPDATE accounts SET balance_ueur = 0 WHERE id = ?", (acc,))
    notify_me.set_sms_sender(FakeSms())
    assert _notify(acc)["status"] in ("refused", "insufficient")       # Gegenprobe: ohne Eintrag kein sms_sent
    monkeypatch.setenv(notify_me.SMS_TEST_ACCOUNTS_ENV, acc)
    for _ in range(notify_me.SMS_PER_DAY + 2):                         # öfter als der Tagesdeckel
        assert _notify(acc) == {"status": "sms_sent", "test": True, "phone_call_id": None, "billed_eur": 0.0,
                                "link_valid_s": 600}


def test_api_version_zeigt_sms_test_nur_wenn_ein_konto_eingetragen_ist(monkeypatch):
    """Merkmal ohne Sendung (Anforderung Ilka): das Gate liest es, bevor es die SMS-Prüfung fährt."""
    with TestClient(app) as c:
        monkeypatch.delenv(notify_me.SMS_TEST_ACCOUNTS_ENV, raising=False)
        assert "sms_test" not in c.get("/api/version").json()
        monkeypatch.setenv(notify_me.SMS_TEST_ACCOUNTS_ENV, " , ")
        assert "sms_test" not in c.get("/api/version").json()
        monkeypatch.setenv(notify_me.SMS_TEST_ACCOUNTS_ENV, "acc_geheim123")
        body = c.get("/api/version")
        assert body.json()["sms_test"] is True and "acc_geheim123" not in body.text


@pytest.mark.parametrize("env", [None, "", " , ", "acc_anderes", "ACC_GROSS"])
def test_andere_konten_bleiben_unveraendert(monkeypatch, env):
    """Gegenprobe: ohne Eintrag, mit leerem Eintrag oder mit fremden IDs wird echt gesendet und gebucht."""
    acc = _ready()
    if env is None:
        monkeypatch.delenv(notify_me.SMS_TEST_ACCOUNTS_ENV, raising=False)
    else:
        monkeypatch.setenv(notify_me.SMS_TEST_ACCOUNTS_ENV, env)
    sms = FakeSms()
    notify_me.set_sms_sender(sms)
    before = db.balance_ueur(acc)
    out = _notify(acc)
    assert out["status"] == "sms_sent" and "test" not in out and out["billed_eur"] > 0
    assert len(sms.sent) == 1 and db.balance_ueur(acc) < before


def test_is_test_account_nur_exakter_vergleich(monkeypatch):
    a, b = _test_ready(), _test_ready()
    monkeypatch.setenv(notify_me.SMS_TEST_ACCOUNTS_ENV, f"{a},{b}")
    assert notify_me.is_test_account(a) and notify_me.is_test_account(b)
    for nein in (a[:-1], a + "x", a.upper(), "", None, f"{a},{b}", "*"):
        assert notify_me.is_test_account(nein) is False


def test_echtes_konto_in_der_liste_bekommt_weiter_echte_sms(monkeypatch, caplog):
    """Auflage #1120: die Variable steht in der Prod-.env. Ein echtes Konto darin (Tippfehler, falsche
    ID) wird ignoriert: echte SMS, echt gebucht, laute Logzeile ohne ID."""
    acc = _ready()                                                     # Mail einer echten Domain
    monkeypatch.setenv(notify_me.SMS_TEST_ACCOUNTS_ENV, acc)
    sms = FakeSms()
    notify_me.set_sms_sender(sms)
    before = db.balance_ueur(acc)
    with caplog.at_level(logging.WARNING):
        out = _notify(acc)
    assert out["status"] == "sms_sent" and "test" not in out and out["billed_eur"] > 0
    assert len(sms.sent) == 1 and db.balance_ueur(acc) < before
    assert "kein test-konto" in caplog.text and acc not in caplog.text


def test_unbekanntes_konto_in_der_liste_zaehlt_nicht(monkeypatch):
    monkeypatch.setenv(notify_me.SMS_TEST_ACCOUNTS_ENV, "acc_gibt_es_nicht")
    assert notify_me.is_test_account("acc_gibt_es_nicht") is False
