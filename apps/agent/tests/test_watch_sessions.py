"""Session-Liste des Session Watchers (watch_sessions.py): Relay-POST/GET-Zyklus, Owner-Routen,
Grenzen (422), 404. Positivkontrolle: Owner darf, Gast 403; gültige Liste wird angenommen."""

from __future__ import annotations

import pytest

from agent import server as srv
from agent import watch_sessions as ws
from agent.tests import test_bridge as tb
from agent.tests.test_bridge import FakeRoom, _h, _join

from .test_bridge import _env  # noqa: F401

client = tb.client


@pytest.fixture(autouse=True)
def _iso(monkeypatch):
    monkeypatch.setenv("VOICEHOOK_SOLO_DEFAULT", "0")
    monkeypatch.setattr(FakeRoom, "metadata", "", raising=False)
    ws._SESS.clear()
    ws._PICKS.clear()


def _tok(c, label="Mac"):
    j = _join(c)
    r = c.post("/api/bridge/activity/relay-token", headers=_h(j["session"]), json={"label": label})
    assert r.status_code == 200, r.text
    return j, r.json()["token"]


def _room():
    return next(iter(__import__("agent.bridge", fromlist=["REGISTRY"]).REGISTRY.sessions.values())).room_name


def _e(i="a1", **kw):
    d = {"id": i, "name": "Resend-Einrichtung", "topic": "Domain prüfen", "last_active": 1_700_000_000.5,
         "parent": None, "parent_name": "", "on": False, "in_call": False, "agent": "claude"}
    d.update(kw)
    return d


def test_post_get_picks_cycle(client, monkeypatch):
    _j, tok = _tok(client)
    room = _room()
    r = client.post("/api/activity/relay/sessions", headers=_h(tok), json={"sessions": [_e("a1"), _e("b2", parent="a1", parent_name="Resend")]})
    assert r.status_code == 200 and r.json() == {"ok": True, "n": 2}
    assert client.get("/api/activity/relay/sessions", headers=_h(tok)).json()["picks"] == []
    monkeypatch.setattr(srv, "_is_room_owner", lambda rm, req: True)
    g = client.get("/api/room/watch-sessions", params={"room": room})
    assert g.headers["cache-control"] == "no-store"
    j = g.json()
    assert j["owner"] is True and [m["machine"] for m in j["machines"]] == ["Mac"]
    assert [s["id"] for s in j["machines"][0]["sessions"]] == ["a1", "b2"]
    p = client.post("/api/room/watch-sessions", json={"room": room, "machine": "Mac", "id": "a1", "on": True})
    assert p.status_code == 200 and p.json() == {"ok": True}
    # Seite sieht den Schalter sofort, CLI holt ihn genau einmal
    assert client.get("/api/room/watch-sessions", params={"room": room}).json()["machines"][0]["sessions"][0]["on"] is True
    picks = client.get("/api/activity/relay/sessions", headers=_h(tok)).json()["picks"]
    assert len(picks) == 1 and picks[0]["id"] == "a1" and picks[0]["on"] is True and picks[0]["at"] > 0
    assert client.get("/api/activity/relay/sessions", headers=_h(tok)).json()["picks"] == []


def test_pending_pick_survives_list_replace(client, monkeypatch):
    _j, tok = _tok(client)
    room = _room()
    client.post("/api/activity/relay/sessions", headers=_h(tok), json={"sessions": [_e("a1")]})
    monkeypatch.setattr(srv, "_is_room_owner", lambda rm, req: True)
    client.post("/api/room/watch-sessions", json={"room": room, "machine": "Mac", "id": "a1", "on": True})
    client.post("/api/activity/relay/sessions", headers=_h(tok), json={"sessions": [_e("a1", on=False)]})
    assert ws.machines(room)[0]["sessions"][0]["on"] is True   # noch nicht abgeholt: Wahl gilt
    client.get("/api/activity/relay/sessions", headers=_h(tok))
    client.post("/api/activity/relay/sessions", headers=_h(tok), json={"sessions": [_e("a1", on=False)]})
    assert ws.machines(room)[0]["sessions"][0]["on"] is False   # abgeholt: CLI-Stand gilt


def test_replace_and_two_machines(client):
    _j, tok = _tok(client, "Mac")
    room = _room()
    client.post("/api/activity/relay/sessions", headers=_h(tok), json={"sessions": [_e("a1"), _e("a2")]})
    client.post("/api/activity/relay/sessions", headers=_h(tok), json={"sessions": [_e("a3")]})
    assert [s["id"] for s in ws.machines(room)[0]["sessions"]] == ["a3"]
    ws.put(room, "Linux", [_e("z1", in_call=True)])
    assert [m["machine"] for m in ws.machines(room)] == ["Mac", "Linux"]
    assert ws.in_call(room) == [("Resend-Einrichtung", "Domain prüfen")]


def test_owner_only(client, monkeypatch):
    _j, tok = _tok(client)
    room = _room()
    client.post("/api/activity/relay/sessions", headers=_h(tok), json={"sessions": [_e("a1")]})
    monkeypatch.setattr(srv, "_is_room_owner", lambda rm, req: False)
    assert client.get("/api/room/watch-sessions", params={"room": room}).json() == {"owner": False}
    r = client.post("/api/room/watch-sessions", json={"room": room, "machine": "Mac", "id": "a1", "on": True})
    assert r.status_code == 403
    assert client.get("/api/activity/relay/sessions", headers=_h(tok)).json()["picks"] == []


def test_pick_validation_and_404(client, monkeypatch):
    _j, tok = _tok(client)
    room = _room()
    client.post("/api/activity/relay/sessions", headers=_h(tok), json={"sessions": [_e("a1")]})
    monkeypatch.setattr(srv, "_is_room_owner", lambda rm, req: True)
    for bad in ({"room": room, "machine": "Mac", "id": "a1", "on": "yes"}, {"room": room, "machine": "Mac", "id": "a1"},
                {"room": room, "machine": 3, "id": "a1", "on": True}, [1]):
        assert client.post("/api/room/watch-sessions", json=bad).status_code == 422
    assert client.post("/api/room/watch-sessions", json={"room": room, "machine": "Nope", "id": "a1", "on": True}).status_code == 404
    assert client.post("/api/room/watch-sessions", json={"room": room, "machine": "Mac", "id": "zz", "on": True}).status_code == 404
    assert client.post("/api/room/watch-sessions", json={"room": room, "machine": "Mac", "id": "a1", "on": True}).status_code == 200


@pytest.mark.parametrize("bad", [
    {"id": "has space"}, {"id": ""}, {"id": "x" * 41}, {"name": ""}, {"name": "n" * 41}, {"topic": "t" * 81},
    {"parent": "bad id!"}, {"parent_name": "p" * 41}, {"agent": "a" * 13}, {"project": "p" * 41}, {"project": 5}, {"on": "true"}, {"in_call": 1},
    {"last_active": "now"}, {"last_active": True}, {"last_active": -5},
])
def test_relay_post_422_per_field(client, bad):
    _j, tok = _tok(client)
    r = client.post("/api/activity/relay/sessions", headers=_h(tok), json={"sessions": [_e(**bad)]})
    assert r.status_code == 422, (bad, r.text)
    assert ws.machines(_room()) == []


def test_relay_post_limits_and_edges(client):
    _j, tok = _tok(client)
    assert client.post("/api/activity/relay/sessions", headers=_h(tok), json={"sessions": [_e(f"s{i}") for i in range(81)]}).status_code == 422
    r = client.post("/api/activity/relay/sessions", headers=_h(tok), json={"sessions": [_e(f"s{i}") for i in range(80)]})
    assert r.status_code == 200 and r.json()["n"] == 80
    # Grenzwerte: 40/80/12 Zeichen, last_active null, leeres Thema, leere Liste
    e = _e("m" * 40, name="n" * 40, topic="t" * 80, agent="a" * 12, last_active=None)
    assert client.post("/api/activity/relay/sessions", headers=_h(tok), json={"sessions": [e]}).status_code == 200
    assert client.post("/api/activity/relay/sessions", headers=_h(tok), json={"sessions": [_e(topic="")]}).status_code == 200
    assert client.post("/api/activity/relay/sessions", headers=_h(tok), json={"sessions": []}).json() == {"ok": True, "n": 0}
    for body in ({}, {"sessions": "x"}, []):
        assert client.post("/api/activity/relay/sessions", headers=_h(tok), json=body).status_code == 422


def test_project_optional_and_stored(client):
    _j, tok = _tok(client)
    e = _e("a1", project="voicehook-v4")
    nop = _e("a2")
    assert client.post("/api/activity/relay/sessions", headers=_h(tok), json={"sessions": [e, nop]}).status_code == 200
    got = {x["id"]: x["project"] for x in ws.machines(_room())[0]["sessions"]}
    assert got == {"a1": "voicehook-v4", "a2": ""}


ROOM2 = "gruen-fuchs-berg-CD34"
ROOM3 = "rot-adler-see-EF56"


def _join_room(c, room, label="Mac"):
    j = _join(c, invite_url=f"https://voicehook.ai/r/{room}")
    r = c.post("/api/bridge/activity/relay-token", headers=_h(j["session"]), json={"label": label})
    assert r.status_code == 200, r.text
    return r.json()["token"]


def test_picks_saved_on_account_across_rooms(client, monkeypatch):
    from agent import kanban_account

    monkeypatch.setattr(kanban_account, "account_for_room",
                        lambda r: {tb.ROOM: "acc-A", ROOM2: "acc-A", ROOM3: "acc-B"}.get(r))
    monkeypatch.setattr(srv, "_is_room_owner", lambda rm, req: True)
    tok1 = _join_room(client, tb.ROOM)
    client.post("/api/activity/relay/sessions", headers=_h(tok1), json={"sessions": [_e("a1"), _e("a2", on=True)]})
    assert client.get("/api/activity/relay/sessions", headers=_h(tok1)).json()["saved"] == {}
    for sid, on in (("a1", True), ("a2", False)):
        r = client.post("/api/room/watch-sessions", json={"room": tb.ROOM, "machine": "Mac", "id": sid, "on": on})
        assert r.status_code == 200
    # neuer Call desselben Kontos: CLI bekommt die Wahl
    tok2 = _join_room(client, ROOM2)
    assert client.get("/api/activity/relay/sessions", headers=_h(tok2)).json()["saved"] == {"a1": True, "a2": False}
    # CLI meldet die Liste mit eigenem Stand: gespeicherte Wahl gilt für die Seite
    client.post("/api/activity/relay/sessions", headers=_h(tok2), json={"sessions": [_e("a1", on=False), _e("a2", on=True), _e("a3")]})
    got = {s["id"]: s["on"] for s in ws.machines(ROOM2)[0]["sessions"]}
    assert got == {"a1": True, "a2": False, "a3": False}
    # anderes Konto sieht nichts; andere Maschine desselben Kontos auch nicht
    tok3 = _join_room(client, ROOM3)
    assert client.get("/api/activity/relay/sessions", headers=_h(tok3)).json()["saved"] == {}
    tok4 = _join_room(client, ROOM2, label="Linux")
    assert client.get("/api/activity/relay/sessions", headers=_h(tok4)).json()["saved"] == {}


def test_saved_picks_bounded_and_upsert(monkeypatch):
    monkeypatch.setattr(ws, "PICKS_PER_ACCOUNT", 5)
    for i in range(8):
        assert ws.save_pick("acc-A", "Mac", f"s{i}", True)
    assert ws.save_pick("acc-B", "Mac", "x", True)
    got = ws.saved_for("acc-A", "Mac")
    assert len(got) == 5 and "s0" not in got and "s7" in got           # älteste raus
    ws.save_pick("acc-A", "Mac", "s7", False)
    assert ws.saved_for("acc-A", "Mac")["s7"] is False                  # Upsert
    assert ws.saved_for("acc-B", "Mac") == {"x": True}                  # anderes Konto unberührt
    assert ws.saved_for(None, "Mac") == {} and ws.save_pick(None, "Mac", "q", True) is False


def test_scrub_secrets(client):
    _j, tok = _tok(client)
    r = client.post("/api/activity/relay/sessions", headers=_h(tok),
                    json={"sessions": [_e(topic="key sk-ant-api03-abcdefghijklmnopqrstuvwxyz0123456789")]})
    assert r.status_code == 200
    assert "sk-ant" not in ws.machines(_room())[0]["sessions"][0]["topic"]


def test_relay_auth(client):
    assert client.post("/api/activity/relay/sessions", json={"sessions": []}).status_code == 401
    assert client.get("/api/activity/relay/sessions").status_code == 401
    assert client.get("/api/activity/relay/sessions", headers=_h("x.y.z")).status_code == 403


def test_bounded_memory():
    for i in range(ws._ROOMS_MAX + 5):
        ws.put(f"room-{i}", "Mac", [_e("a1")])
    assert len(ws._SESS) == ws._ROOMS_MAX and "room-0" not in ws._SESS
