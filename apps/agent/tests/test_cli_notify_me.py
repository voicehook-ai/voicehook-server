"""notify_me / call_me für den direkt verbundenen CLI-Agenten (Produktentscheidung 19.10.2026).

`voicehook-agent notify-me|call-me` per WebRTC hat keine Bridge-Session: POST /api/cli/notify_me
und /api/cli/call_me nehmen den Bearer der CLI (LiveKit-Token vh.role agent + vh.transport cli
oder Pump-Token, wie /api/card/image), das Konto kommt aus der Raumbindung. Geprüft: 401/403,
sms_sent bzw. answered für den gebundenen Raum, refused no_account, 422 Grund, 429 Rate-Limit.
Positivkontrolle: auf origin/main rot (Routen fehlen)."""

from __future__ import annotations

import pytest

from agent import bridge_routes, style_routes
from agent.billing import call_me, db, notify_me, phone
from agent.tokens import mint_livekit_token

from .test_bridge import ROOM, _env, _h  # noqa: F401
from .test_call_me import E164, FakeProvider, _ready
from .test_helper_access import _cli_hub, _cli_jwt, _iso, client  # noqa: F401
from .test_notify_me import FakeSms

NOTIFY = "/api/cli/notify_me"
CALL = "/api/cli/call_me"


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    style_routes._HITS.clear()
    call_me._locks.clear()
    call_me.set_provider(None)
    notify_me.set_sms_sender(None)
    notify_me._fallbacks.clear()
    monkeypatch.setattr(bridge_routes, "_CLI_NOTIFY_SENDS", {})
    monkeypatch.setenv(call_me.FLAG_ENV, "1")
    monkeypatch.setenv("INVITE_SECRET", "test-invite-secret")
    yield
    call_me.set_provider(None)
    notify_me.set_sms_sender(None)


def _bound() -> str:
    """Konto wie in test_call_me, zusätzlich an den Raum des CLI-Tokens gebunden."""
    acc = _ready()
    db.bind_room(ROOM, acc, "normal")
    return acc


def test_requires_cli_operator_bearer(client, monkeypatch):  # noqa: F811
    _bound()
    notify_me.set_sms_sender(FakeSms())
    human = mint_livekit_token(api_key="API_TEST", api_secret="secret_test_value", room=ROOM,
                               identity="host", agent_name=None)
    bridge_tok = mint_livekit_token(api_key="API_TEST", api_secret="secret_test_value", room=ROOM,
                                    identity="x-bridge", agent_name=None,
                                    attributes={"vh.role": "agent", "vh.transport": "bridge"})
    for path in (NOTIFY, CALL):
        assert client.post(path, json={"reason": "done"}).status_code == 401
        for tok in (human, bridge_tok):
            assert client.post(path, headers=_h(tok), json={"reason": "done"}).status_code == 403
        assert client.post(path, headers=_h("x.y.z"), json={"reason": "done"}).status_code == 404


def test_notify_me_sms_sent_for_bound_room(client, monkeypatch):  # noqa: F811
    acc = _bound()
    sms = FakeSms()
    notify_me.set_sms_sender(sms)
    jwt = _cli_jwt(client, monkeypatch)
    r = client.post(NOTIFY, headers=_h(jwt), json={"reason": "done", "message": "Fertig"})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["status"] == "sms_sent" and out["link_valid_s"] == 600
    assert sms.sent[0][0] == E164 and "Fertig" in sms.sent[0][1]
    assert phone.cost_log(acc)["phone_calls"][0]["reason"] == "done"


def test_call_me_answered_for_bound_room(client, monkeypatch):  # noqa: F811
    acc = _bound()
    fake = FakeProvider()
    call_me.set_provider(fake)
    jwt = _cli_jwt(client, monkeypatch)
    r = client.post(CALL, headers=_h(jwt), json={"reason": "blocked", "message": "Hilfe"})
    assert r.status_code == 200 and r.json()["status"] == "answered"
    assert fake.calls[0].e164 == E164 and fake.calls[0].reason == "blocked"
    assert phone.cost_log(acc)["phone_calls"][0]["reason"] == "blocked"


def test_pump_token_works_too(client, monkeypatch):  # noqa: F811
    _bound()
    notify_me.set_sms_sender(FakeSms())
    _, keys = _cli_hub(client, monkeypatch)
    r = client.post(NOTIFY, headers=_h(keys["pump"]), json={"reason": "decision"})
    assert r.status_code == 200 and r.json()["status"] == "sms_sent"


def test_refused_without_account(client, monkeypatch):  # noqa: F811
    notify_me.set_sms_sender(FakeSms())
    call_me.set_provider(FakeProvider())
    h = _h(_cli_jwt(client, monkeypatch))   # Raum ohne Bindung
    assert client.post(NOTIFY, headers=h, json={"reason": "done"}).json() == {"status": "refused", "why": "no_account"}
    assert client.post(CALL, headers=h, json={"reason": "done"}).json() == {"status": "refused", "why": "no_account"}


def test_bad_reason_and_message_422(client, monkeypatch):  # noqa: F811
    _bound()
    notify_me.set_sms_sender(FakeSms())
    call_me.set_provider(FakeProvider())
    h = _h(_cli_jwt(client, monkeypatch))
    for path in (NOTIFY, CALL):
        assert client.post(path, headers=h, json={"reason": "scheduled"}).status_code == 422
        assert client.post(path, headers=h, json={"reason": "spam"}).status_code == 422
    assert client.post(NOTIFY, headers=h, json={"reason": "done", "message": "x" * 121}).status_code == 422
    assert client.post(CALL, headers=h, json={"reason": "done", "message": "x" * 201}).status_code == 422


def test_rate_limit_per_operator(client, monkeypatch):  # noqa: F811
    notify_me.set_sms_sender(FakeSms())
    h = _h(_cli_jwt(client, monkeypatch))   # ohne Konto: refused, zählt aber fürs Limit
    codes = [client.post(NOTIFY, headers=h, json={"reason": "done"}).status_code
             for _ in range(bridge_routes.CLI_NOTIFY_LIMIT)]
    assert codes == [200] * bridge_routes.CLI_NOTIFY_LIMIT
    assert client.post(NOTIFY, headers=h, json={"reason": "done"}).status_code == 429
    assert client.post(CALL, headers=h, json={"reason": "done"}).status_code == 429   # gemeinsames Fenster
