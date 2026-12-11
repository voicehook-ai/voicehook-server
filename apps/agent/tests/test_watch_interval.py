"""Watcher-Takt (watch_interval.py): Relay-GET, Owner-Routen. Positivkontrolle: Owner darf, Gast 403."""

from __future__ import annotations

import pytest

from agent import server as srv
from agent import watch_interval as wi
from agent.tests import test_bridge as tb
from agent.tests.test_bridge import FakeRoom, _h, _join

from .test_bridge import _env  # noqa: F401

client = tb.client


@pytest.fixture(autouse=True)
def _iso(monkeypatch):
    monkeypatch.setenv("VOICEHOOK_SOLO_DEFAULT", "0")
    monkeypatch.setattr(FakeRoom, "metadata", "", raising=False)
    wi._MEM.clear()


def _tok(c):
    j = _join(c)
    r = c.post("/api/bridge/activity/relay-token", headers=_h(j["session"]), json={"label": "Mac"})
    assert r.status_code == 200, r.text
    return j, r.json()["token"]


def _room(j):
    return next(iter(__import__("agent.bridge", fromlist=["REGISTRY"]).REGISTRY.sessions.values())).room_name


def test_relay_get_null_then_set_value(client, monkeypatch):
    j, tok = _tok(client)
    r = client.get("/api/activity/relay/watch", headers=_h(tok))
    assert r.status_code == 200 and r.json() == {"interval_min": None, "lang": "de"}
    room = _room(j)
    monkeypatch.setattr(srv, "_is_room_owner", lambda room, req: True)
    p = client.post("/api/room/watch-interval", json={"room": room, "interval_min": 5})
    assert p.status_code == 200 and p.json()["interval_min"] == 5
    assert client.get("/api/activity/relay/watch", headers=_h(tok)).json() == {"interval_min": 5, "lang": "de"}
    monkeypatch.setitem(srv._ROOM_LANG, room, "en")
    assert client.get("/api/activity/relay/watch", headers=_h(tok)).json()["lang"] == "en"


def test_relay_get_auth(client):
    assert client.get("/api/activity/relay/watch").status_code == 401
    assert client.get("/api/activity/relay/watch", headers=_h("x.y.z")).status_code == 403
    j, tok = _tok(client)
    # Session-Token ist kein Relay-Token
    assert client.get("/api/activity/relay/watch", headers=_h(j["session"])).status_code in (401, 403)


@pytest.mark.parametrize("bad", [0, 2, 60, -1, "5", None, 5.5, True, [5]])
def test_set_rejects_bad_values(client, monkeypatch, bad):
    monkeypatch.setattr(srv, "_is_room_owner", lambda room, req: True)
    r = client.post("/api/room/watch-interval", json={"room": "prime-solar-lumen-WG7Q", "interval_min": bad})
    assert r.status_code == 422
    assert wi.get("prime-solar-lumen-WG7Q") is None


@pytest.mark.parametrize("ok", [1, 5, 10, 15])
def test_set_accepts_allowed(client, monkeypatch, ok):
    monkeypatch.setattr(srv, "_is_room_owner", lambda room, req: True)
    r = client.post("/api/room/watch-interval", json={"room": "prime-solar-lumen-WG7Q", "interval_min": ok})
    assert r.status_code == 200 and wi.get("prime-solar-lumen-WG7Q") == ok


def test_owner_only(client, monkeypatch):
    room = "prime-solar-lumen-WG7Q"
    monkeypatch.setattr(srv, "_is_room_owner", lambda r, req: False)
    assert client.post("/api/room/watch-interval", json={"room": room, "interval_min": 5}).status_code == 403
    assert wi.get(room) is None
    g = client.get("/api/room/watch-interval", params={"room": room})
    assert g.status_code == 200 and g.json() == {"owner": False, "account": False}
    monkeypatch.setattr(srv, "_is_room_owner", lambda r, req: True)
    wi.put(room, 10)
    assert client.get("/api/room/watch-interval", params={"room": room}).json() == {"owner": True, "interval_min": 10}


def test_guest_sees_only_whether_room_has_account(client, monkeypatch):
    from agent import kanban_account

    room = "prime-solar-lumen-WG7Q"
    monkeypatch.setattr(srv, "_is_room_owner", lambda r, req: False)
    monkeypatch.setattr(kanban_account, "account_for_room", lambda r: "acc_secret_42" if r == room else None)
    g = client.get("/api/room/watch-interval", params={"room": room})
    assert g.json() == {"owner": False, "account": True}   # Positivkontrolle
    assert "acc_secret_42" not in g.text                    # nie welches Konto
    assert client.get("/api/room/watch-interval", params={"room": "calm-ember-tide-XTWQ"}).json() == {
        "owner": False, "account": False}
    assert client.get("/api/room/watch-interval", params={"room": "!!"}).json() == {"owner": False}


def test_invalid_room_is_guest(client, monkeypatch):
    monkeypatch.setattr(srv, "_is_room_owner", lambda r, req: True)
    assert client.get("/api/room/watch-interval", params={"room": "!!"}).json() == {"owner": False}
