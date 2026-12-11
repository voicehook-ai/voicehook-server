"""notify_me ohne Session und ohne Raum (Korrektur Produktentscheidung 07.12.): der Agent ist fertig, kein Mensch
online, kein Raum da. Das System legt selbst einen neuen Call an und schickt die SMS mit dem Link.
Kein Raumname als Eingabe."""

from __future__ import annotations

import asyncio
import logging

import pytest
from fastapi import HTTPException

from agent import agent_call, mcp_server
from agent.billing import call_me, db, notify_me
from agent.tests._zeit import ruhe_jetzt

from .test_call_me import E164, FakeProvider
from .test_notify_before_join import REFUSAL, _owner, _req
from .test_notify_me import FakeSms, _token_pin


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    call_me._locks.clear()
    notify_me._fallbacks.clear()
    agent_call._HITS.clear()
    monkeypatch.setenv(call_me.FLAG_ENV, "1")
    monkeypatch.setenv("INVITE_SECRET", "test-invite-secret")
    sms, dialer = FakeSms(), FakeProvider()
    notify_me.set_sms_sender(sms)
    call_me.set_provider(dialer)
    yield sms, dialer
    call_me.set_provider(None)
    notify_me.set_sms_sender(None)


def _go(key, reason="done", message="Bin fertig"):
    async def run():
        out = await mcp_server._notify_new_call(_req(key), "203.0.113.9", reason, message)
        n = len(notify_me._fallbacks)
        for t in list(notify_me._fallbacks.values()):
            t.cancel()
        return out, n
    return asyncio.run(run())


def _calls() -> int:
    conn = agent_call.connect()
    try:
        return conn.execute("SELECT COUNT(*) FROM agent_calls").fetchone()[0]
    finally:
        conn.close()


def test_fertig_melden_legt_neuen_call_an_und_schickt_sms_mit_link(_clean, caplog):
    sms, dialer = _clean
    acc, key = _owner()
    n0 = _calls()
    with caplog.at_level(logging.INFO):
        out, fallbacks = _go(key)
    assert out["status"] == "sms_sent" and fallbacks == 0 and dialer.calls == []   # kein Anruf ins Leere
    room = out["room"]
    assert _calls() == n0 + 1 and agent_call.creator_state(room) == (acc, "not_opened")
    assert f"/r/{room}?invite=" in out["operator_invite_url"] and out["expires_in"] > 0
    assert "gets in through the SMS link" in out["next_action"] and "human_url" not in out
    assert len(sms.sent) == 1 and sms.sent[0][0] == E164
    token, pin = _token_pin(sms.sent[0][1])
    url = notify_me.redeem(token, account_id=None, pin=pin)                        # Inhaber tippt den Link
    assert f"/r/{room}?invite=" in url and url != out["operator_invite_url"]       # Menschen-Link, nicht der des Agenten
    text = "\n".join(caplog.messages)
    for geheim in (acc, key, E164, token, pin, "Bin fertig"):   # der Raumname steht wie bei create_call im Log
        assert geheim not in text
    assert "[notify] neuer call status=sms_sent" in text


@pytest.mark.parametrize("key", [None, "vhak_kein-gueltiger"])
def test_ohne_gueltigen_schluessel_feste_ablehnung_und_kein_call(_clean, key):
    sms, _ = _clean
    n0 = _calls()
    with pytest.raises(HTTPException) as e:
        _go(key)
    assert (e.value.status_code, e.value.detail) == (404, mcp_server.NOTIFY_NEEDS_KEY)   # sagt, was fehlt
    assert _calls() == n0 and sms.sent == []


@pytest.mark.parametrize("prefs, why", [(ruhe_jetzt(), "quiet_hours"),
                                        ({"enabled": False}, "not_enabled"), ({"reasons": ["blocked"]}, "reason")])
def test_ablehnung_durch_kontoregeln_erzeugt_keinen_call(_clean, prefs, why):
    sms, _ = _clean
    _acc, key = _owner(f"{why}@example.com", **prefs)
    n0 = _calls()
    assert _go(key)[0] == {"status": "refused", "why": why}
    assert _calls() == n0 and sms.sent == []


def test_tageslimit_und_abstand_gelten(_clean, monkeypatch):
    sms, _ = _clean
    _acc, key = _owner("limit-nc@example.com", max_calls_per_day=1)
    assert _go(key)[0]["status"] == "sms_sent"
    n1 = _calls()
    out, _n = _go(key)
    assert out["status"] == "refused" and out["why"] in ("cooldown", "daily_limit")
    assert _calls() == n1 and len(sms.sent) == 1


def test_zu_lange_nachricht_wird_abgelehnt_ohne_call(_clean):
    sms, _ = _clean
    _acc, key = _owner("lang-nc@example.com")
    n0 = _calls()
    with pytest.raises(HTTPException) as e:
        _go(key, message="x" * 500)
    assert e.value.status_code == 422 and _calls() == n0 and sms.sent == []


def test_sms_fehler_meldet_ehrlich_und_gibt_den_call_trotzdem_zurueck(_clean):
    _sms, _ = _clean
    notify_me.set_sms_sender(FakeSms(exc=RuntimeError("provider")))
    acc, key = _owner("fehler-nc@example.com")
    out, _n = _go(key)
    assert out["status"] == "sms_failed" and agent_call.creator_state(out["room"]) == (acc, "not_opened")
    # Review #1052: nicht dieselbe Anweisung wie im Erfolgsfall, der Agent soll nicht in join warten
    assert "No working SMS link" in out["next_action"] and "Do not wait in join" in out["next_action"]
    assert "gets in through the SMS link" not in out["next_action"]


def test_insufficient_bekommt_ebenfalls_die_ehrliche_anweisung(_clean, monkeypatch):
    from agent.billing import phone

    acc, key = _owner("leer-nc@example.com")
    real = phone.book_phone_minutes
    monkeypatch.setattr(phone, "book_phone_minutes", lambda *a, **k: {**real(*a, **{**k, "usd_est": 0.0}),
                                                                      "status": "insufficient"})
    out, _n = _go(key)
    assert out["status"] == "insufficient" and "No working SMS link" in out["next_action"] and acc


def test_werkzeug_ohne_session_und_raum_nimmt_den_neuen_weg(_clean):
    """Schema: nur reason ist Pflicht; die Beschreibung nennt den Weg ohne Raum."""
    tool = next(t for t in asyncio.run(mcp_server.build().list_tools()) if t.name == "notify_me")
    schema = tool.inputSchema if hasattr(tool, "inputSchema") else tool.input_schema
    assert schema.get("required", []) == ["reason"]
    assert "creates a NEW call" in tool.description and "no session and no room" in tool.description
    assert db is not None


# ----- derselbe Weg für die CLI: POST /api/agent/notify_me mit Agenten-Schlüssel ----------
def _post(key, body):
    from fastapi.testclient import TestClient

    from agent.server import app

    h = {"Authorization": f"Bearer {key}"} if key else {}
    with TestClient(app) as c:
        return c.post("/api/agent/notify_me", json=body, headers={**h, "X-Forwarded-For": "203.0.113.77"})


def test_cli_route_legt_call_an_und_schickt_sms(_clean):
    sms, dialer = _clean
    acc, key = _owner("cli-nc@example.com")
    r = _post(key, {"reason": "decision", "message": "Links oder rechts?"})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["status"] == "sms_sent" and agent_call.creator_state(out["room"]) == (acc, "not_opened")
    assert f"/r/{out['room']}?invite=" in out["operator_invite_url"] and "human_url" not in out
    assert len(sms.sent) == 1 and dialer.calls == []


@pytest.mark.parametrize("key", [None, "vhak_kein-gueltiger", "irgendwas"])
def test_cli_route_ohne_gueltigen_schluessel_feste_404(_clean, key):
    sms, _ = _clean
    n0 = _calls()
    r = _post(key, {"reason": "done"})
    assert r.status_code == 404 and r.json()["detail"] == mcp_server.NOTIFY_NEEDS_KEY
    assert _calls() == n0 and sms.sent == []


def test_cli_route_regeln_und_eingaben(_clean):
    sms, _ = _clean
    _acc, key = _owner("cli-ruhe@example.com", **ruhe_jetzt())
    assert _post(key, {"reason": "done"}).json() == {"status": "refused", "why": "quiet_hours"}
    _acc2, key2 = _owner("cli-ok@example.com")
    assert _post(key2, {"reason": "scheduled"}).status_code == 422
    assert _post(key2, {"reason": "done", "message": "x" * 300}).status_code == 422
    assert sms.sent == []


def test_dritte_sms_am_tag_wird_abgelehnt_ohne_call_mit_naechstem_zeitpunkt(_clean, monkeypatch):
    """Produktentscheidung 07.12.: höchstens 2 SMS pro Tag je Konto. Der Deckel greift auch auf dem Weg ohne Raum,
    je Konto über zwei Schlüssel (Bedingung Bodo), und erzeugt keinen Call."""
    from agent import agent_keys

    sms, _ = _clean
    monkeypatch.setattr(call_me, "COOLDOWN_S", 0)
    acc, key_a = _owner("deckel-nc@example.com", max_calls_per_day=10)
    _, key_b = agent_keys.create(acc, "Zweiter Agent")
    assert _go(key_a)[0]["status"] == "sms_sent" and _go(key_b)[0]["status"] == "sms_sent"
    n = _calls()
    for key in (key_a, key_b):
        out, _n = _go(key)
        assert out["status"] == "refused" and out["why"] == "sms_daily_limit"
        assert out["retry_at"] and out["sms_per_day"] == 2 and "phone call" in out["hint"]
    assert _calls() == n and len(sms.sent) == 2


# ----- CLI-Route MIT Raum: SMS in genau den Call, den der Agent schon angelegt hat (Produktentscheidung 08.12.) ----------
def test_cli_route_mit_raum_schickt_sms_in_genau_diesen_raum_ohne_neuen_call(_clean):
    """Raum solid-quartz-flux-XAQA, 08.12.: create_call mit Schlüssel, der Join wartet mit 409 auf den
    Menschen, die CLI konnte keine SMS auslösen. Jetzt: SMS in diesen Raum, kein zweiter Call."""
    from .test_notify_before_join import _room

    sms, dialer = _clean
    acc, key = _owner("cli-raum@example.com")
    room = _room("warte-auf-mensch-AB12", acc)
    before = _calls()
    r = _post(key, {"reason": "decision", "message": "Kurz rein bitte", "room": room})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["status"] == "sms_sent" and _calls() == before          # kein neuer Call
    assert len(sms.sent) == 1 and dialer.calls == []                   # ungeöffnet: kein Nachfass-Anruf
    assert agent_call.creator_state(room) == (acc, "not_opened")       # der Raum bleibt, wie er war


@pytest.mark.parametrize("fall", ["fremder_raum", "unbekannter_raum", "kein_schluessel", "raum_ohne_ersteller"])
def test_cli_route_mit_raum_gleiche_feste_404_wie_das_werkzeug(_clean, fall):
    from .test_notify_before_join import _room

    sms, _ = _clean
    acc, key = _owner("cli-raum2@example.com")
    _acc2, key2 = _owner("anderer@example.com")
    room = _room("gehoert-acc-AB12", acc)
    anon = _room("ohne-ersteller-AB12", None)
    k, rm = {"fremder_raum": (key2, room), "unbekannter_raum": (key, "gibt-es-nicht-AB12"),
             "kein_schluessel": (None, room), "raum_ohne_ersteller": (key, anon)}[fall]
    before = _calls()
    r = _post(k, {"reason": "done", "room": rm})
    assert (r.status_code, r.json()["detail"]) == REFUSAL
    assert sms.sent == [] and _calls() == before                       # nichts gesendet, nichts angelegt


def test_cli_route_ohne_raum_bleibt_der_neue_call(_clean):
    sms, _ = _clean
    _acc, key = _owner("cli-ohne@example.com")
    before = _calls()
    r = _post(key, {"reason": "done", "room": None})
    assert r.status_code == 200 and r.json()["status"] == "sms_sent" and _calls() == before + 1
    assert _post(key, {"reason": "done", "room": "x" * 101}).status_code == 422


# ----- verständliche Ablehnungen (Team 08.12.: drei Versuche, dreimal dieselbe 404, der Weg war nicht zu finden) --
def test_ablehnung_ohne_schluessel_ist_fuer_keinen_und_fuer_ungueltigen_schluessel_gleich(_clean):
    """Kein Orakel: der Text verrät nicht, ob es den Schlüssel oder ein Konto gibt."""
    a = _post(None, {"reason": "done"}).json()
    b = _post("vhak_" + "0" * 43, {"reason": "done"}).json()
    c = _post("irgendwas", {"reason": "done"}).json()
    assert a == b == c and "agent key" in a["detail"] and "Authorization" in a["detail"]


def test_agenten_schluessel_auf_sitzungs_route_zeigt_auf_die_richtige(_clean):
    """POST /api/bridge/notify_me mit vhak_ (Timos dritter Versuch): 404 wie bisher, aber mit dem Weg."""
    from fastapi.testclient import TestClient

    from agent import bridge_routes
    from agent.server import app

    sms, _ = _clean
    _acc, key = _owner("falsche-route@example.com")
    with TestClient(app) as c:
        gut = c.post("/api/bridge/notify_me", json={"reason": "done"}, headers={"Authorization": f"Bearer {key}"})
        erfunden = c.post("/api/bridge/notify_me", json={"reason": "done"},
                          headers={"Authorization": "Bearer vhak_" + "0" * 43})
        sitzung = c.post("/api/bridge/notify_me", json={"reason": "done"},
                         headers={"Authorization": "Bearer kein-schluessel-format"})
    assert gut.status_code == 404 and gut.json()["detail"] == bridge_routes.KEY_NOT_SESSION
    assert "/api/agent/notify_me" in gut.json()["detail"]
    assert erfunden.json() == gut.json()                      # nur das Format zählt: gültig und erfunden gleich
    assert sitzung.json()["detail"] == "unknown or expired bridge session"   # ein Sitzungs-Token: wie bisher
    assert sms.sent == []


def test_raumname_im_feld_session_bekommt_den_hinweis_auf_room(_clean):
    """MCP notify_me mit session=Raumname (Timos erster Versuch). Nur das Format entscheidet; ob es den Raum
    gibt, verrät die Antwort nicht (bekannter und erfundener Raumname: gleiche Antwort)."""
    from .test_notify_before_join import _room

    acc, _key = _owner("raum-als-session@example.com")
    echt = _room("solid-quartz-flux-AB12", acc)
    assert mcp_server._ROOMLIKE.fullmatch(echt) and mcp_server._ROOMLIKE.fullmatch("gibt-es-nicht-ZZ99")
    assert not mcp_server._ROOMLIKE.fullmatch("vhs_" + "a" * 40) and not mcp_server._ROOMLIKE.fullmatch("abc")
    assert "`room`" in mcp_server.SESSION_IS_ROOM and "join" in mcp_server.SESSION_IS_ROOM


# ----- test_only für das Regressions-Gate (Bedingung Ilka #1120) -----------------------------------------------
@pytest.mark.parametrize("fall", ["echtes_konto", "kein_schluessel", "id_vertippt"])
def test_test_only_lehnt_jedes_nicht_test_konto_ab_ohne_anlegen_und_senden(_clean, monkeypatch, fall):
    from agent import bridge_routes

    sms, dialer = _clean
    acc, key = _owner(f"echt-{fall}@example.com")
    monkeypatch.setenv(notify_me.SMS_TEST_ACCOUNTS_ENV, "acc_vertippt" if fall == "id_vertippt" else acc)
    before = _calls()
    r = _post(None if fall == "kein_schluessel" else key, {"reason": "decision", "test_only": True})
    assert r.status_code == 409 and r.json()["detail"] == bridge_routes.TEST_ONLY_REFUSAL
    assert sms.sent == [] and dialer.calls == [] and _calls() == before   # nichts angelegt, nichts gesendet


def test_test_only_mit_test_konto_geht_durch_ohne_sms(_clean, monkeypatch):
    sms, _ = _clean
    acc, key = _owner("gate@voicehook.invalid")
    monkeypatch.setenv(notify_me.SMS_TEST_ACCOUNTS_ENV, acc)
    r = _post(key, {"reason": "decision", "test_only": True})
    assert r.status_code == 200 and r.json()["status"] == "sms_sent" and r.json()["test"] is True
    assert sms.sent == []


def test_ohne_test_only_bleibt_alles_wie_bisher(_clean):
    sms, _ = _clean
    _acc, key = _owner("normal-ohne-flag@example.com")
    r = _post(key, {"reason": "decision"})
    assert r.status_code == 200 and r.json()["status"] == "sms_sent" and "test" not in r.json() and len(sms.sent) == 1
