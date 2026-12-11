"""notify_me vor dem Beitritt (Produktentscheidung 07.12.: "das tool muss das immer unterstützen für den account
owner und der mcp muss eingeloggt sein"): SMS mit Einmal-Link in den eigenen create_call-Raum,
bevor der Mensch geöffnet hat. Nur der per Agenten-Schlüssel angemeldete Ersteller; jeder andere
Fall bekommt dieselbe feste Ablehnung (Review-Vorgabe Ilka). Kontoregeln unverändert."""

from __future__ import annotations

import asyncio
import re
import time
from datetime import UTC, datetime

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from agent import agent_call, agent_keys, mcp_server, style_routes
from agent.billing import call_me, db, notify_me, phone
from agent.tests._zeit import ruhe_jetzt

from .billing_helpers import make_account, paid_account
from .test_call_me import E164, FakeProvider, _prefs
from .test_notify_me import FakeSms, _token_pin

REFUSAL = (404, "unknown or expired bridge session")


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    style_routes._HITS.clear()
    call_me._locks.clear()
    notify_me._fallbacks.clear()
    monkeypatch.setenv(call_me.FLAG_ENV, "1")
    monkeypatch.setenv("INVITE_SECRET", "test-invite-secret")
    sms, dialer = FakeSms(), FakeProvider()
    notify_me.set_sms_sender(sms)
    call_me.set_provider(dialer)
    yield sms, dialer
    call_me.set_provider(None)
    notify_me.set_sms_sender(None)


def _owner(email: str = "ersteller@example.com", **prefs) -> tuple[str, str]:
    """Konto mit Guthaben, bestätigter Nummer, Freigabe und Agenten-Schlüssel -> (Konto, Schlüssel)."""
    acc, _ = paid_account(2000, email)
    phone.set_phone(acc, E164)
    with db._Tx() as c:
        c.execute("UPDATE accounts SET phone_verified_at = ? WHERE id = ?", (datetime.now(UTC).isoformat(), acc))
    phone.save_prefs(acc, _prefs(**prefs))
    return acc, agent_keys.create(acc, "Claude")[1]


def _req(key: str | None) -> Request:
    headers = [(b"authorization", f"Bearer {key}".encode())] if key else []
    return Request({"type": "http", "method": "POST", "path": "/mcp", "query_string": b"", "headers": headers})


def _room(name: str, creator: str | None, **kw) -> str:
    agent_call.create(name, "de", creator=creator, **kw)
    return name


def _notify(key: str | None, room: str | None, reason: str = "done"):
    async def go():
        out = await mcp_server._notify_before_join(_req(key), room, reason, "Bitte reinkommen")
        for t in list(notify_me._fallbacks.values()):   # Nachfass-Timer nicht in den nächsten Test tragen
            t.cancel()
        return out, len(notify_me._fallbacks)
    return asyncio.run(go())


def _refused(key: str | None, room: str | None) -> tuple[int, str]:
    with pytest.raises(HTTPException) as e:
        _notify(key, room)
    return e.value.status_code, e.value.detail


def test_ersteller_bekommt_sms_vor_dem_oeffnen_und_der_link_fuehrt_in_den_call(_clean):
    sms, dialer = _clean
    acc, key = _owner()
    room = _room("blau-tiger-wald-U98L", acc)
    out, fallbacks = _notify(key, room)
    assert out["status"] == "sms_sent" and "fallback_call_in_s" not in out
    assert fallbacks == 0 and dialer.calls == []          # ungeöffnet: kein Anruf ins Leere
    assert len(sms.sent) == 1 and sms.sent[0][0] == E164
    token, pin = _token_pin(sms.sent[0][1])
    url = notify_me.redeem(token, account_id=None, pin=pin)   # Handy ohne Login: PIN
    assert f"/r/{room}?invite=" in url
    assert agent_call.creator_state(room) == (acc, "not_opened")   # Einlösen öffnet nicht selbst
    with pytest.raises(notify_me.LinkError):                  # Einmal-Link
        notify_me.redeem(token, account_id=acc, pin=None)


@pytest.mark.parametrize("fall", ["kein_schluessel", "ungueltiger_schluessel", "fremdes_konto",
                                  "unbekannter_raum", "abgelaufen", "anonymer_raum", "kein_raum"])
def test_jeder_andere_fall_bekommt_dieselbe_feste_ablehnung(_clean, fall):
    sms, _ = _clean
    acc, key = _owner()
    _, fremd = _owner("fremd@example.com")
    room = _room("blau-tiger-wald-8EVN", acc)
    alt = _room("blau-tiger-wald-YFXS", acc, now=time.time() - agent_call.ttl_s() - 60)
    anon = _room("blau-tiger-wald-RYNK", None)
    args = {"kein_schluessel": (None, room), "ungueltiger_schluessel": ("vhak_kein-gueltiger", room),
            "fremdes_konto": (fremd, room), "unbekannter_raum": (key, "gibt-es-nicht-XX00"),
            "abgelaufen": (key, alt), "anonymer_raum": (key, anon), "kein_raum": (key, None)}[fall]
    assert _refused(*args) == REFUSAL
    assert sms.sent == []


def test_kontoregeln_gelten_unveraendert_ruhezeit_und_tageslimit(_clean):
    sms, _ = _clean
    ruhe, key_ruhe = _owner("ruhe@example.com", **ruhe_jetzt())
    out, _n = _notify(key_ruhe, _room("blau-tiger-wald-2NZX", ruhe), reason="done")
    assert out == {"status": "refused", "why": "quiet_hours"} and sms.sent == []
    acc, key = _owner("limit@example.com", max_calls_per_day=1)
    room = _room("blau-tiger-wald-9MHY", acc)
    assert _notify(key, room)[0]["status"] == "sms_sent"
    out2, _n = _notify(key, room)
    assert out2["status"] == "refused" and len(sms.sent) == 1


def test_link_ungueltig_wenn_der_raum_inzwischen_verfallen_ist(_clean):
    sms, _ = _clean
    acc, key = _owner()
    # Raum verfällt in 5 min, der SMS-Link gilt 10 min: nach 6 min ist nur noch der Link gültig
    room = _room("blau-tiger-wald-997Z", acc, now=time.time() - agent_call.ttl_s() + 300)
    _notify(key, room)
    token, _pin = _token_pin(sms.sent[0][1])
    with pytest.raises(notify_me.LinkError, match="call_ended"):
        notify_me.redeem(token, account_id=acc, pin=None, now=time.time() + 360)


def test_fremdes_konto_loest_den_link_eines_ungeoeffneten_raums_nicht_ohne_pin_ein(_clean):
    sms, _ = _clean
    acc, key = _owner()
    other, _ = make_account("anderer@example.com")
    _notify(key, _room("blau-tiger-wald-GD4V", acc))
    token, _pin = _token_pin(sms.sent[0][1])
    with pytest.raises(notify_me.LinkError, match="pin_required"):
        notify_me.redeem(token, account_id=other, pin=None)


def _opened(room: str, days_ago: float = 0.0) -> None:
    conn = agent_call.connect()
    try:
        conn.execute("UPDATE agent_calls SET opened_at = ? WHERE room = ?", (time.time() - days_ago * 86400, room))
        conn.commit()
    finally:
        conn.close()


def test_geoeffnet_und_beendet_bekommt_die_feste_ablehnung_ohne_sms_und_ohne_anruf(_clean):
    """Review #1046: opened_at vor 3 Tagen, kein Wallet -> keine berechnete SMS, kein Nachfass."""
    sms, dialer = _clean
    acc, key = _owner()
    room = _room("blau-tiger-wald-RMBV", acc)
    _opened(room, days_ago=3)
    assert db.room_wallet(room) is None
    assert _refused(key, room) == REFUSAL
    assert sms.sent == [] and dialer.calls == [] and notify_me._fallbacks == {}


def test_geoeffnet_und_laufend_sendet_sms_mit_nachfass(_clean):
    sms, _ = _clean
    acc, key = _owner()
    room = _room("blau-tiger-wald-WFHH", acc)
    _opened(room)
    db.bind_room(room, acc, "normal")
    out, _n = _notify(key, room)
    assert out["status"] == "sms_sent" and out["fallback_call_in_s"] == notify_me.FALLBACK_S
    assert len(sms.sent) == 1


def test_session_und_room_zusammen_wird_abgelehnt_und_schema_kennt_room(_clean):
    """Hinweis #1046: room nicht still ignorieren."""
    sms, _ = _clean
    srv = mcp_server.build()
    tool = next(t for t in asyncio.run(srv.list_tools()) if t.name == "notify_me")
    props = tool.inputSchema["properties"] if hasattr(tool, "inputSchema") else tool.input_schema["properties"]
    assert "room" in props and "session" in props
    required = (tool.inputSchema if hasattr(tool, "inputSchema") else tool.input_schema).get("required", [])
    assert required == ["reason"]
    with pytest.raises(Exception, match="422"):
        asyncio.run(srv.call_tool("notify_me", {"reason": "done", "session": "x" * 20, "room": "blau-tiger-wald-WRHN"}))
    assert sms.sent == []


def test_jede_ablehnung_schreibt_eine_metadaten_zeile_ohne_raum_konto_schluessel(_clean, caplog):
    """Zweitblick Bodo #1046 (H2): Proben erkennbar, Antwort bleibt die feste 404."""
    import logging

    acc, key = _owner()
    _, fremd = _owner("fremd2@example.com")
    room = _room("blau-tiger-wald-6323", acc)
    vorbei = _room("blau-tiger-wald-NAMT", acc)
    _opened(vorbei, days_ago=3)
    faelle = {"kein_schluessel": (None, room), "fremder_raum": (fremd, room),
              "unbekannt_oder_verfallen": (key, "gibt-es-nicht-XX01"), "call_vorbei": (key, vorbei)}
    for grund, args in faelle.items():
        caplog.clear()
        with caplog.at_level(logging.INFO, logger="voicehook.mcp"):
            assert _refused(*args) == REFUSAL
        lines = [m for m in caplog.messages if m.startswith("[notify] vor beitritt abgelehnt")]
        assert len(lines) == 1 and f"grund={grund} " in lines[0], (grund, caplog.messages)
        text = "\n".join(caplog.messages)
        for geheim in (room, vorbei, "gibt-es-nicht-XX01", acc, key, fremd, E164):
            assert geheim not in text
        assert ("konto=- " in lines[0]) == (grund == "kein_schluessel")   # Konto-Hash nur wenn bekannt
        assert re.search(r" raum=[0-9a-f]{8}$", lines[0])
