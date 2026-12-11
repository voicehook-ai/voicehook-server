"""Konto-Kanban K3: HTTP-API (kanban_routes.py, agent_keys.py).

Plan docs/design/kanban-konto.md Abschnitte 17, 18, 20, 28; Format kanban-schnittstellen.md
Abschnitte 2, 3, 6 und 10d (Inhaber, Karte 39: NUR eigene Agenten des Konto-Inhabers).
Jede Regel mit Positivkontrolle: der eigene Agent darf, der Agent eines Gasts im selben Raum
bekommt 403 not_owner_agent und keine Ereignisse."""

from __future__ import annotations

import logging

import pytest

from agent import agent_keys, kanban_routes, style_routes
from agent import helper_hub as helpers
from agent import kanban_account as ka
from agent import kanban_store as ks
from agent import server as srv
from agent.billing import call_me
from agent.tokens import mint_livekit_token

from .billing_helpers import make_account, paid_account
from .test_bridge import ROOM, FakeRoom, _env, _h, client  # noqa: F401

OWNER = ks.Actor("owner", "owner", "Inhaber", "api")
TITLE = "voicehook CLI: dev-2 baut task pick und task done."


@pytest.fixture(autouse=True)
def _iso(monkeypatch):
    style_routes._HITS.clear()
    monkeypatch.setattr(helpers, "HUBS", helpers.Hubs())
    monkeypatch.setattr(helpers, "_room_ended", lambda room: None)
    monkeypatch.setattr(kanban_routes, "_participants", lambda room: [])
    monkeypatch.setattr(agent_keys, "_participants", lambda room: [])
    yield
    ks.unsubscribe_all()


_ROOM_ACC: dict = {}


def _owner_part(ident: str, account: str | None = None, *, owner: bool = True) -> dict:
    """Teilnehmer-Eintrag eines Menschen (LiveKit-Liste): signiertes vh.owner=1 plus Konto-Tag."""
    attrs = {"vh.owner": "1", ka.ATTR_OWNER_ACCT: ka.tag(account or _ROOM_ACC["a"])} if owner else {}
    return {"identity": ident, "attributes": attrs}


@pytest.fixture
def acc(monkeypatch):
    """Konto des Inhabers; der Raum ROOM gehört ihm (laufender Call)."""
    a, tok = make_account("inhaber@example.com")
    monkeypatch.setattr(call_me, "account_for_room", lambda room: a if room == ROOM else None)
    monkeypatch.setattr(ka, "account_for_room", lambda room: a if room == ROOM else None)   # eine Quelle
    _ROOM_ACC["a"] = a
    return a, {"X-Wallet-Token": tok}


@pytest.fixture
def sent(monkeypatch):
    out: list[tuple[str, str, dict, list | None]] = []
    # Menschen im Raum: der Inhaber (signiert), ein Gast, ein Owner mit Tag eines anderen Kontos
    monkeypatch.setattr(kanban_routes, "_participants", lambda room: [
        _owner_part("owner-1"), _owner_part("gast-9", owner=False), _owner_part("fremd-1", "acc-fremd")])
    monkeypatch.setattr(kanban_routes, "_rooms", lambda account: [ROOM])
    monkeypatch.setattr(kanban_routes, "_send",
                        lambda room, topic, payload, ids=None: out.append((room, topic, payload, ids)) or True)
    return out


def _lk(identity: str, label: str, *, owner: bool) -> str:
    attrs = {"vh.role": "agent", "vh.transport": "cli", "vh.name": label}
    if owner:
        attrs.update(ka.owner_attrs(_ROOM_ACC["a"]))
    return mint_livekit_token(api_key="API_TEST", api_secret="secret_test_value", room=ROOM,
                              identity=identity, agent_name=None, name=label, attributes=attrs)


def _new(account: str, assignee: dict | None = None, title: str = TITLE) -> dict:
    return ks.create_card(account, title, actor=OWNER, assignee=assignee)


def _err(r) -> tuple[int, str]:
    return r.status_code, r.json().get("error")


# ----- Owner-Routen --------------------------------------------------------------------------

OWNER_ROUTES = [("GET", "/api/account/kanban"), ("GET", "/api/account/kanban/1"),
                ("PATCH", "/api/account/kanban/1"), ("POST", "/api/account/kanban/1/points/0"),
                ("DELETE", "/api/account/kanban/1"), ("DELETE", "/api/account/kanban?all=1"),
                ("GET", "/api/account/kanban/granularity"), ("PUT", "/api/account/kanban/granularity"),
                ("GET", "/api/account/agent-keys"), ("POST", "/api/account/agent-keys"),
                ("DELETE", "/api/account/agent-keys/x")]


@pytest.mark.parametrize("method,path", OWNER_ROUTES)
def test_owner_routes_require_login(client, method, path):  # noqa: F811
    r = client.request(method, path, json={})
    assert r.status_code == 401 and r.json()["ok"] is False and r.json()["code"] == 401


def test_owner_list_card_move_delete(client, acc, sent):  # noqa: F811
    a, h = acc
    c = _new(a, {"key": "dev-2", "label": "dev-2", "kind": "agent"})
    r = client.get("/api/account/kanban", headers=h)
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    body = r.json()
    assert [s["key"] for s in body["states"]][:4] == ["beauftragt", "in_arbeit", "wartet", "beendet"]
    assert [x["nr"] for x in body["cards"]] == [c["nr"]] and body["granularity"] == "order"
    assert client.get("/api/account/kanban?state=nix", headers=h).status_code == 422
    assert client.get("/api/account/kanban?agent=dev-3", headers=h).json()["cards"] == []
    one = client.get(f"/api/account/kanban/{c['nr']}", headers=h).json()
    assert one["card"]["title"] == TITLE and isinstance(one["events"], list)
    assert _err(client.get("/api/account/kanban/99", headers=h)) == (404, "unknown_card")
    r = client.patch(f"/api/account/kanban/{c['nr']}", headers=h,
                     json={"state": "beendet", "version": c["version"]})
    assert r.status_code == 200, r.text
    assert r.json()["card"]["state"] == "beendet" and r.json()["card"]["proof"]["kind"] == "owner"
    assert any(t == "delta.kanban" and p["op"] == "upsert" for _, t, p, _ in sent)
    stale = client.patch(f"/api/account/kanban/{c['nr']}", headers=h, json={"title": "Neu.", "version": 0})
    assert _err(stale) == (409, "version_conflict") and stale.json()["card"]["nr"] == c["nr"]
    assert client.delete(f"/api/account/kanban/{c['nr']}", headers=h).json()["deleted"] == [c["nr"]]
    assert ("delta.kanban", {"op": "delete", "nr": c["nr"]}) in [(t, p) for _, t, p, _ in sent]
    assert _err(client.get(f"/api/account/kanban/{c['nr']}", headers=h)) == (404, "unknown_card")


def test_owner_merge_into(client, acc, sent):  # noqa: F811
    a, h = acc
    ziel = _new(a, None, "Prüfkette: Regelprofil je Projekt live.")
    alt = _new(a, {"key": "dev-2", "label": "dev-2", "kind": "agent"}, "Backend baut die Kontext-Prüfung.")
    r = client.patch(f"/api/account/kanban/{alt['nr']}", headers=h, json={"merge_into": ziel["nr"]})
    assert r.status_code == 200, r.text
    assert "verworfen" in r.json()["card"]["marks"]
    z = client.get(f"/api/account/kanban/{ziel['nr']}", headers=h).json()["card"]
    assert [p["text"] for p in z["points"]] == ["Backend baut die Kontext-Prüfung."]
    pushed = [p["card"]["nr"] for _, t, p, _ in sent if t == "delta.kanban" and p.get("op") == "upsert"]
    assert alt["nr"] in pushed and ziel["nr"] in pushed
    assert _err(client.patch(f"/api/account/kanban/{ziel['nr']}", headers=h,
                             json={"merge_into": ziel["nr"]})) == (422, "invalid_value")
    assert _err(client.patch(f"/api/account/kanban/{ziel['nr']}", headers=h,
                             json={"merge_into": "x"})) == (400, "bad_request")


def test_owner_reassign_and_delete_many(client, acc, sent):  # noqa: F811
    a, h = acc
    c1 = _new(a, {"key": "dev-2", "label": "dev-2", "kind": "agent"})
    c2 = _new(a, None, "Preisseite: dev-3 baut die Tabelle neu.")
    r = client.patch(f"/api/account/kanban/{c2['nr']}", headers=h, json={"assignee": "dev-2"})
    assert r.json()["card"]["assignee"]["key"] == "dev-2"
    assert client.delete("/api/account/kanban", headers=h).status_code == 400
    r = client.delete("/api/account/kanban?agent=dev-2", headers=h)
    assert sorted(r.json()["deleted"]) == sorted([c1["nr"], c2["nr"]])
    _new(a)
    assert len(client.delete("/api/account/kanban?all=1", headers=h).json()["deleted"]) == 1
    assert client.get("/api/account/kanban", headers=h).json()["cards"] == []
    assert any(p.get("op") == "reset" for _, _, p, _ in sent)


def test_owner_granularity(client, acc):  # noqa: F811
    _, h = acc
    assert client.get("/api/account/kanban/granularity", headers=h).json()["mode"] == "order"
    assert client.put("/api/account/kanban/granularity", headers=h, json={"mode": "topic"}).json()["mode"] == "topic"
    assert client.put("/api/account/kanban/granularity", headers=h, json={"mode": "x"}).status_code == 422


def test_other_account_sees_nothing(client, acc):  # noqa: F811
    a, _h = acc
    c = _new(a)
    _b, tok = make_account("fremd@example.com")
    hb = {"X-Wallet-Token": tok}
    assert client.get("/api/account/kanban", headers=hb).json()["cards"] == []
    assert _err(client.delete(f"/api/account/kanban/{c['nr']}", headers=hb)) == (404, "unknown_card")


# ----- Agenten-Schlüssel ---------------------------------------------------------------------

def test_agent_keys_hash_only_once_and_delete(client, acc, caplog):  # noqa: F811
    a, h = acc
    caplog.set_level(logging.DEBUG)
    r = client.post("/api/account/agent-keys", headers=h, json={"label": "werkbank"})
    assert r.status_code == 201, r.text
    tok, kid = r.json()["token"], r.json()["key"]["id"]
    assert tok.startswith("vhak_") and r.json()["key"]["hint"] == tok[-4:]
    listed = client.get("/api/account/agent-keys", headers=h)
    assert tok not in listed.text and [k["id"] for k in listed.json()["keys"]] == [kid]
    conn = ks.connect()
    row = conn.execute("SELECT * FROM kanban_agent_key WHERE id = ?", (kid,)).fetchone()
    assert tok not in tuple(str(x) for x in row) and row["account"] == a
    assert tok not in caplog.text
    assert agent_keys.lookup(tok) == (a, "werkbank")
    assert client.delete(f"/api/account/agent-keys/{kid}", headers=h).status_code == 200
    assert agent_keys.lookup(tok) is None
    assert _err(client.delete(f"/api/account/agent-keys/{kid}", headers=h)) == (404, "unknown_key")


def test_agent_key_outside_call_and_wrong_key(client, acc):  # noqa: F811
    a, _h0 = acc
    _view, tok = agent_keys.create(a, "werkbank")
    c = _new(a)
    r = client.get("/api/cli/tasks?scope=open", headers=_h(tok))
    assert r.status_code == 200 and [x["nr"] for x in r.json()["cards"]] == [c["nr"]]
    r = client.post(f"/api/cli/tasks/{c['nr']}/pick", headers={**_h(tok), "X-VH-Agent": "werkbank: preisseite"},
                    json={"eta": "15:30"})
    assert r.status_code == 200, r.text
    assert r.json()["card"]["picked"]["by_label"] == "werkbank: preisseite"
    assert _err(client.get("/api/cli/tasks", headers=_h("vhak_falsch"))) == (401, "auth_invalid")
    assert _err(client.get("/api/cli/tasks")) == (401, "auth_missing")


# ----- Nur eigene Agenten (10d), CLI ---------------------------------------------------------

def test_cli_owner_agent_full_cycle_guest_rejected(client, acc, sent):  # noqa: F811
    a, _h0 = acc
    c = _new(a)
    own = _lk("own-1", "dev-2", owner=True)
    guest = _lk("gast-1", "dev-2", owner=False)   # gleicher Name, aber über die Einladung eines Gasts
    for path, body in (("", None), (f"/{c['nr']}/pick", {}), (f"/{c['nr']}/update", {"note": "x"}),
                       (f"/{c['nr']}/done", {"proof": "pr:612"}), (f"/{c['nr']}/release", {})):
        r = (client.get("/api/cli/tasks", headers=_h(guest)) if body is None
             else client.post("/api/cli/tasks" + path, headers=_h(guest), json=body))
        assert _err(r) == (403, "not_owner_agent"), path
    assert ks.get_card(a, c["nr"])["picked"] is None and ks.known_agents(a) == []
    # Positivkontrolle: eigener Agent
    assert client.get("/api/cli/tasks?scope=open", headers=_h(own)).json()["cards"][0]["nr"] == c["nr"]
    r = client.post(f"/api/cli/tasks/{c['nr']}/pick", headers=_h(own), json={"eta": "15:30"})
    assert r.status_code == 200 and r.json()["card"]["state"] == "in_arbeit"
    assert client.post(f"/api/cli/tasks/{c['nr']}/update", headers=_h(own), json={"note": "Halb fertig."}).is_success
    assert _err(client.post(f"/api/cli/tasks/{c['nr']}/done", headers=_h(own), json={})) == (400, "bad_request")
    assert client.post(f"/api/cli/tasks/{c['nr']}/release", headers=_h(own), json={}).json()["card"]["picked"] is None
    assert client.post(f"/api/cli/tasks/{c['nr']}/pick", headers=_h(own), json={}).is_success
    r = client.post(f"/api/cli/tasks/{c['nr']}/done", headers=_h(own), json={"proof": "pr:612"})
    assert r.json()["card"]["state"] == "beendet" and r.json()["card"]["proof"] == {**r.json()["card"]["proof"],
                                                                                    "kind": "pr", "value": "612"}


def test_cli_errors(client, acc):  # noqa: F811
    a, _h0 = acc
    own = _lk("own-1", "dev-2", owner=True)
    assert _err(client.post("/api/cli/tasks/99/pick", headers=_h(own), json={})) == (404, "unknown_card")
    assert _err(client.post("/api/cli/tasks/x/pick", headers=_h(own), json={})) == (422, "invalid_value")
    c = _new(a)
    assert _err(client.post(f"/api/cli/tasks/{c['nr']}/fly", headers=_h(own), json={})) == (400, "bad_request")
    assert _err(client.get("/api/cli/tasks?scope=nix", headers=_h(own))) == (422, "invalid_value")
    other = mint_livekit_token(api_key="API_TEST", api_secret="secret_test_value", room="anderer-raum-1",
                               identity="o", agent_name=None,
                               attributes={"vh.role": "agent", "vh.transport": "cli", agent_keys.OWNER_ATTR: "1", ka.ATTR_OWNER_ACCT: ka.tag("x")})
    assert _err(client.get("/api/cli/tasks", headers=_h(other))) == (404, "no_account")
    r = client.post(f"/api/cli/tasks/{c['nr']}/pick", headers=_h(own), json={})
    assert r.is_success
    dev3 = _lk("own-2", "dev-3", owner=True)
    r = client.post(f"/api/cli/tasks/{c['nr']}/pick", headers=_h(dev3), json={})
    assert _err(r) == (409, "already_picked") and r.json()["detail"] == "dev-2"
    assert _err(client.post(f"/api/cli/tasks/{c['nr']}/update", headers=_h(dev3), json={"note": "x"})) == \
        (403, "not_yours")


def test_pump_token_hub_inherits_owner_flag(client, acc):  # noqa: F811
    a, _h0 = acc
    _new(a)
    own, guest = _lk("own-1", "dev-2", owner=True), _lk("gast-1", "gast", owner=False)
    p_own = client.post("/api/helper/credential", headers=_h(own), json={"label": "Mac"}).json()
    p_guest = client.post("/api/helper/credential", headers=_h(guest), json={"label": "Mac"}).json()
    assert client.get("/api/cli/tasks?scope=open", headers=_h(p_own["pump"]["token"])).status_code == 200
    assert _err(client.get("/api/cli/tasks", headers=_h(p_guest["pump"]["token"]))) == (403, "not_owner_agent")
    # nach Neustart (Hub ohne Flag): nur das signierte Teilnehmer-Attribut zählt, sonst nein
    for hub in helpers.HUBS.hubs.values():
        del hub.owner_agent
    assert _err(client.get("/api/cli/tasks", headers=_h(p_own["pump"]["token"]))) == (403, "not_owner_agent")


# ----- Nur eigene Agenten (10d), Relay-Helfer ------------------------------------------------

def _bridge_join(client, identity: str, key: str | None = None) -> dict:  # noqa: F811
    body = {"invite_url": f"https://voicehook.ai/r/{ROOM}", "name": identity, "identity": identity,
            "model": "opus-5.5"}
    r = client.post("/api/bridge/join", json=body, headers=_h(key) if key else {})
    assert r.status_code == 200, r.text
    return r.json()


def _relay(client, j: dict) -> str:  # noqa: F811
    r = client.post("/api/bridge/activity/relay-token", headers=_h(j["session"]), json={"label": "Mac"})
    assert r.status_code == 200, r.text
    return r.json()["token"]


def test_relay_helper_owner_vs_guest(client, acc, sent):  # noqa: F811
    a, _h0 = acc
    _view, key = agent_keys.create(a, "Haupt")
    own = _relay(client, _bridge_join(client, "haupt", key))
    guest = _relay(client, _bridge_join(client, "gast"))
    c = _new(a, {"key": "h\nscout", "label": "Scout", "kind": "helper"})
    for path, body in ((f"/{c['nr']}/pick", {"from": "Scout"}), (f"/{c['nr']}/update", {"from": "Scout", "note": "x"}),
                       (f"/{c['nr']}/done", {"from": "Scout", "proof": "ok"}), (f"/{c['nr']}/release", {"from": "Scout"})):
        assert _err(client.post("/api/activity/relay/tasks" + path, headers=_h(guest), json=body)) == \
            (403, "not_owner_agent"), path
    assert _err(client.get("/api/activity/relay/tasks?from=Scout", headers=_h(guest))) == (403, "not_owner_agent")
    # Positivkontrolle
    r = client.get("/api/activity/relay/tasks?from=Scout", headers=_h(own))
    assert r.status_code == 200 and [x["nr"] for x in r.json()["cards"]] == [c["nr"]]
    r = client.post(f"/api/activity/relay/tasks/{c['nr']}/pick", headers=_h(own), json={"from": "Scout"})
    assert r.status_code == 200 and r.json()["card"]["picked"]["by_key"] == "h\nscout"


def test_helper_task_only_into_owner_inbox(client, acc, sent):  # noqa: F811
    from agent import bridge

    a, h = acc
    _view, key = agent_keys.create(a, "Haupt")
    _bridge_join(client, "haupt", key)
    _bridge_join(client, "gast")
    sessions = {s.identity: s for s in bridge.REGISTRY.sessions.values()}
    for s in sessions.values():
        s.relay_saw("Mac: Scout")   # beide Haupt-Agenten kennen einen Helfer "Scout"
    c = _new(a, None)
    r = client.patch(f"/api/account/kanban/{c['nr']}", headers=h,
                     json={"assignee": {"key": "h\nscout", "label": "Scout", "kind": "helper"}})
    assert r.status_code == 200, r.text
    own_box = [e for q in sessions["haupt"].relay_inbox.values() for e in q]
    assert [e["type"] for e in own_box] == ["helper_task"] and own_box[0]["nr"] == c["nr"]
    assert all(not q for q in sessions["gast"].relay_inbox.values())


def test_operator_task_only_to_owner_identity(client, acc, sent, monkeypatch):  # noqa: F811
    a, h = acc
    parts = [{"identity": "own-1", "attributes": {"vh.role": "agent", "vh.name": "dev-2", **ka.owner_attrs(a)}},
             {"identity": "alt-1", "attributes": {"vh.role": "agent", "vh.name": "dev-2", **ka.owner_attrs("acc-fremd")}},
             {"identity": "gast-1", "attributes": {"vh.role": "agent", "vh.name": "dev-2"}}]
    monkeypatch.setattr(kanban_routes, "_participants", lambda room: parts)
    c = _new(a)
    assert client.patch(f"/api/account/kanban/{c['nr']}", headers=h, json={"assignee": "dev-2"}).is_success
    tasks = [(p, ids) for _, t, p, ids in sent if t == "operator.task"]
    assert tasks and all(ids == ["own-1"] for _, ids in tasks)
    assert tasks[0][0]["type"] == "task" and tasks[0][0]["nr"] == c["nr"]


# ----- Join: Attribut vh.owner_agent nur serverseitig ----------------------------------------

@pytest.fixture
def minted(monkeypatch):
    seen: dict = {}
    for fn in ("_operator_invite_gate", "_require_active_room", "_require_human_for_operator", "_ensure_room"):
        monkeypatch.setattr(srv, fn, lambda *a, **k: None)
    monkeypatch.setattr(srv, "_room_has_payer", lambda room: False)
    monkeypatch.setattr(srv, "mint_livekit_token", lambda **kw: seen.update(kw) or "tok")
    return seen


def test_join_sets_owner_attr_only_with_room_account_key(client, acc, minted):  # noqa: F811
    a, _h0 = acc
    _view, key = agent_keys.create(a, "werkbank")
    _b, _t = make_account("gast@example.com")
    _v2, foreign = agent_keys.create(_b, "fremd")
    q = f"/api/token?room={ROOM}&identity=op-1&invite=1&name=dev-2"
    assert client.get(q, headers=_h(key)).status_code == 200
    assert minted["attributes"].get(agent_keys.OWNER_ATTR) == "1"
    for headers, extra in (({}, ""), (_h(foreign), ""), (_h("vhak_falsch"), ""), ({}, "&owner_agent=true")):
        minted.clear()
        assert client.get(q + extra, headers=headers).status_code == 200
        assert agent_keys.OWNER_ATTR not in minted["attributes"], (headers, extra)


def test_join_with_owner_login_sets_attr(client, acc, minted, monkeypatch):  # noqa: F811
    a, h = acc
    q = f"/api/token?room={ROOM}&identity=op-1&invite=1&name=dev-2"
    assert client.get(q, headers=h).status_code == 200
    assert minted["attributes"].get(agent_keys.OWNER_ATTR) == "1"
    _b, tok = make_account("gast2@example.com")
    minted.clear()
    assert client.get(q, headers={"X-Wallet-Token": tok}).status_code == 200
    assert agent_keys.OWNER_ATTR not in minted["attributes"]


def test_bridge_join_flag(client, acc):  # noqa: F811
    from agent import bridge

    a, _h0 = acc
    _view, key = agent_keys.create(a, "Haupt")
    _bridge_join(client, "haupt", key)
    _bridge_join(client, "gast")
    flags = {s.identity: s.owner_agent for s in bridge.REGISTRY.sessions.values()}
    assert flags == {"haupt": True, "gast": False}
    from agent.tokens import verify_livekit_token

    attrs = [verify_livekit_token(r.connected_with[1], api_key="API_TEST", api_secret="secret_test_value")
             ["attributes"] for r in FakeRoom.instances]
    assert sorted(x.get(agent_keys.OWNER_ATTR, "") for x in attrs) == ["", "1"]


# ----- Store: owner_agent am Actor -----------------------------------------------------------

def test_store_rejects_foreign_actor_incl_mirror(acc):
    a, _h0 = acc
    c = _new(a)
    foreign = ks.Actor("agent", "dev-2", "dev-2", "cli", owner_agent=False)
    mine = ks.Actor("agent", "dev-2", "dev-2", "cli", owner_agent=True)
    for fn in (lambda: ks.transition(a, c["nr"], {"type": "pick"}, foreign),
               lambda: ks.list_cards(a, foreign, "open"),
               lambda: ks.mirror(a, foreign, "doing", "Karte bauen.")):
        with pytest.raises(ks.KanbanError) as e:
            fn()
        assert (e.value.code, e.value.error) == (403, "not_owner_agent")
    assert [x["nr"] for x in ks.list_cards(a, ks.Actor("owner", "owner"), "all")] == [c["nr"]]
    assert ks.actor({"kind": "agent", "key": "x", "owner_agent": True}).owner_agent is False  # nie aus Daten
    assert ks.transition(a, c["nr"], {"type": "pick"}, mine)[0]["state"] == "in_arbeit"


# ----- Verwaist im Hintergrund ---------------------------------------------------------------

def test_orphan_sweep_marks_and_pushes(acc, sent):
    a, _h0 = acc
    c = _new(a)
    mine = ks.Actor("agent", "dev-2", "dev-2", "cli", owner_agent=True)
    ks.transition(a, c["nr"], {"type": "pick"}, mine, now=1000.0)
    wait = kanban_routes.orphan_sweep(now=1000.0 + 10)
    assert 0 < wait <= ks.orphan_s() and "verwaist" not in ks.get_card(a, c["nr"])["marks"]
    kanban_routes.orphan_sweep(now=1000.0 + ks.orphan_s() + 1)
    assert "verwaist" not in ks.get_card(a, c["nr"])["marks"]      # Konto-Frist ist stale_s()
    kanban_routes.orphan_sweep(now=1000.0 + ks.stale_s() + 1)
    assert "verwaist" in ks.get_card(a, c["nr"])["marks"]
    assert any(t == "delta.kanban" and p["card"]["nr"] == c["nr"] for _, t, p, _ in sent if p.get("op") == "upsert")


def test_active_rooms_sind_eigene_raeume_nicht_bezahlte():
    """Produktentscheidung 26.10.: Inhaber = Ersteller. Push geht in die laufenden Raeume, die das Konto
    angelegt hat, auch wenn ein Gast sie mit eigenem Wallet zahlt oder sie gratis laufen; nie in
    Raeume, die das Konto nur bezahlt; beendete und alte Raeume nicht."""
    import time as _t

    from agent import billing_routes, freetier
    from agent.billing import db

    a, _t1 = make_account("raeume@example.com")
    g, _t2 = paid_account(1000, email="raeume-gast@example.com")
    billing_routes.register_new_room("raum-gratis-1", "normal", None, [], 3600, account=a)
    billing_routes.register_new_room("raum-gastzahlt-1", "normal", None, [], 3600, account=a)
    db.bind_room("raum-gastzahlt-1", g, "normal")              # Gast zahlt
    billing_routes.register_new_room("raum-von-g-1", "normal", g, None, 3600, account=g)
    db.bind_room("raum-nur-bezahlt-1", a, "normal")             # A zahlt nur, hat nicht angelegt
    billing_routes.register_new_room("raum-zu-1", "normal", None, [], 3600, account=a)
    freetier.mark_room_ended("raum-zu-1", "hangup")
    assert kanban_routes._rooms(a) == ["raum-gratis-1", "raum-gastzahlt-1"]
    assert kanban_routes._rooms(g) == ["raum-von-g-1"]
    assert db.active_rooms(a, now=_t.time() + db.DEFAULT_BIND_TTL_S + 60) == []   # alt: weg
    assert kanban_routes._rooms("acc_niemand") == []


# ----- Sicherheit (Karte 39): kein Rundsenden, kein Fremdkonto ---------------------------------

def test_delta_kanban_nur_an_signierte_owner_dieses_kontos(client, acc, sent):  # noqa: F811
    a, h = acc
    c = _new(a)
    assert client.patch(f"/api/account/kanban/{c['nr']}", headers=h, json={"title": "Neu gefasst."}).is_success
    assert client.delete(f"/api/account/kanban/{c['nr']}", headers=h).is_success
    assert client.delete("/api/account/kanban?all=1", headers=h).is_success
    out = [(p["op"], ids) for _r, t, p, ids in sent if t == "delta.kanban"]
    assert {op for op, _ in out} >= {"upsert", "delete"}
    assert all(ids == ["owner-1"] for _op, ids in out), out    # Gast und Fremdkonto-Owner nie; ids nie None


def test_delta_kanban_ohne_owner_im_raum_geht_an_niemanden(client, acc, sent, monkeypatch):  # noqa: F811
    a, h = acc
    monkeypatch.setattr(kanban_routes, "_participants", lambda room: [_owner_part("gast-9", owner=False)])
    c = _new(a)
    assert client.patch(f"/api/account/kanban/{c['nr']}", headers=h, json={"title": "Neu gefasst."}).is_success
    assert [x for x in sent if x[1] == "delta.kanban"] == []


def test_raum_gehoert_anderem_konto_nichts_gesendet(client, acc, sent, monkeypatch):  # noqa: F811
    a, h = acc
    c = _new(a)
    monkeypatch.setattr(ka, "account_for_room", lambda room: "acc-B")   # Gast B bindet den Wallet
    assert client.patch(f"/api/account/kanban/{c['nr']}", headers=h, json={"title": "Neu gefasst."}).is_success
    assert sent == []


def test_agent_von_a_bekommt_nichts_fuer_karten_von_b(client, acc, monkeypatch):  # noqa: F811
    a, _h0 = acc
    own = _lk("own-1", "dev-2", owner=True)          # Token trägt Tag von A
    assert client.get("/api/cli/tasks", headers=_h(own)).status_code == 200   # Positivkontrolle
    monkeypatch.setattr(ka, "account_for_room", lambda room: "acc-B")
    assert _err(client.get("/api/cli/tasks", headers=_h(own))) == (403, "not_owner_agent")


def test_vhak_schluessel_von_a_wird_im_raum_von_b_nicht_owner(client, acc, minted, monkeypatch):  # noqa: F811
    a, _h0 = acc
    _v, key = agent_keys.create(a, "werkbank")
    q = f"/api/token?room={ROOM}&identity=op-1&invite=1&name=dev-2"
    assert client.get(q, headers=_h(key)).status_code == 200
    assert minted["attributes"][ka.ATTR_OWNER_ACCT] == ka.tag(a)       # Positivkontrolle
    minted.clear()
    monkeypatch.setattr(ka, "account_for_room", lambda room: "acc-B")
    assert client.get(q, headers=_h(key)).status_code == 200
    assert agent_keys.OWNER_ATTR not in minted["attributes"]
    assert agent_keys.owns_room(key, ROOM) is False


def test_session_owner_endet_mit_kontowechsel(client, acc, monkeypatch):  # noqa: F811
    from agent import bridge

    a, _h0 = acc
    _view, key = agent_keys.create(a, "Haupt")
    _bridge_join(client, "haupt", key)
    s = next(iter(bridge.REGISTRY.sessions.values()))
    assert agent_keys.session_owner(s) is True
    monkeypatch.setattr(ka, "account_for_room", lambda room: "acc-B")
    assert agent_keys.session_owner(s) is False


def test_lk_send_data_leere_zielliste_sendet_nie_an_alle(monkeypatch):
    from agent import bridge_routes

    calls: list = []
    monkeypatch.setenv("LIVEKIT_API_KEY", "k")
    monkeypatch.setenv("LIVEKIT_API_SECRET", "s" * 32)
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: calls.append(a) or None)
    assert bridge_routes.lk_send_data("r", "delta.kanban", {"op": "reset"}, []) is False
    assert calls == []


def test_helfer_schluessel_eine_form():
    from agent import decisions

    assert ka.helper_key("Scout") == decisions.source_key(None, "Scout") == decisions.source_key("any-op", "Scout")


# ----- K5: Entscheidungen auf der Kontoseite beantworten -------------------------------------

def _dec(account: str, did: str, nr: int | None, *, room: str = "r-vorbei", options=None,
         card_type: str = "decision", question: str = "Preisstufen zuerst monatlich zeigen?") -> None:
    item = {"id": did, "number": 41, "question": question, "options": options or [], "agent": "dev-2",
            "card": nr, "card_type": card_type}
    if card_type == "done":
        item.update(title=question, state="unseen", summary="Live und getestet.")
    ks.on_decision(account, room, item, "created", owner_agent=True)


def test_answer_decision_owner_click_moves_card(client, acc, sent):  # noqa: F811
    a, h = acc
    c = _new(a, {"key": "dev-2", "label": "dev-2", "kind": "agent"})
    _dec(a, "d-41", c["nr"], options=["Monatlich", "Jährlich"])
    assert ks.get_card(a, c["nr"])["state"] == "wartet"
    lst = client.get("/api/account/kanban", headers=h).json()["decisions_open"]
    assert [(d["id"], d["card"], d["in_call"], d["asked_by"]) for d in lst] == [("d-41", c["nr"], False, "dev-2")]
    url = "/api/account/kanban/decisions/d-41/answer"
    assert _err(client.post(url, headers=h, json={"verdict": "yes"})) == (422, "invalid_value")
    assert _err(client.post(url, headers=h, json={"verdict": "option", "option": 5})) == (422, "invalid_value")
    assert _err(client.post(url, headers=h, json={"verdict": "other"})) == (422, "invalid_value")
    r = client.post(url, headers=h, json={"verdict": "option", "option": 0})
    assert r.status_code == 200, r.text
    assert r.json()["decision"]["state"] == "decided" and r.json()["decision"]["option"] == 0
    card = r.json()["cards"][0]
    assert card["nr"] == c["nr"] and card["state"] == "beauftragt" and card["open_decisions"] == 0
    d = ks.get_decision(a, "d-41")
    assert (d["answered_by"], d["answered_via"], d["answered_role"]) == ("owner", "click", "owner")
    assert any(t == "delta.kanban" and p.get("card", {}).get("nr") == c["nr"] for _, t, p, _ in sent)
    assert _err(client.post(url, headers=h, json={"verdict": "option", "option": 1})) == (409, "invalid_transition")
    assert client.get("/api/account/kanban", headers=h).json()["decisions_open"] == []
    assert _err(client.post("/api/account/kanban/decisions/nix/answer", headers=h,
                            json={"verdict": "yes"})) == (404, "unknown_decision")


def test_answer_rejected_while_call_runs_and_other_account(client, acc, sent):  # noqa: F811
    a, h = acc
    c = _new(a, {"key": "dev-2", "label": "dev-2", "kind": "agent"})
    _dec(a, "d-call", c["nr"], room=ROOM)                       # ROOM läuft (Fixture sent)
    assert client.get("/api/account/kanban", headers=h).json()["decisions_open"][0]["in_call"] is True
    r = client.post("/api/account/kanban/decisions/d-call/answer", headers=h, json={"verdict": "yes"})
    assert _err(r) == (409, "invalid_transition") and r.json()["detail"] == "in_call"
    assert ks.get_decision(a, "d-call")["state"] == "open"
    _b, tok_b = make_account("fremd@example.com")
    r = client.post("/api/account/kanban/decisions/d-call/answer", headers={"X-Wallet-Token": tok_b},
                    json={"verdict": "yes"})
    assert _err(r) == (404, "unknown_decision")                 # Positivkontrolle oben: Inhaber sieht sie
    assert client.post("/api/account/kanban/decisions/d-call/answer", json={"verdict": "yes"}).status_code == 401


def test_answer_done_card_seen_closes_card(client, acc, sent):  # noqa: F811
    a, h = acc
    c = _new(a, {"key": "dev-2", "label": "dev-2", "kind": "agent"})
    _dec(a, "d-done", c["nr"], card_type="done", question=TITLE)
    url = "/api/account/kanban/decisions/d-done/answer"
    assert _err(client.post(url, headers=h, json={"verdict": "yes"})) == (422, "invalid_value")
    r = client.post(url, headers=h, json={"verdict": "seen"})
    assert r.status_code == 200, r.text
    card = ks.get_card(a, c["nr"])
    assert card["state"] == "beendet" and card["closed"]["answered_by"] == "owner"


def test_join_ohne_einladung_mit_schluessel_des_raumkontos(client, acc, monkeypatch):  # noqa: F811
    """Team 10.11.: der Kundenserver hat nach connect nur den Schlüssel, keinen Einladungslink. Mit der
    Einladungspflicht (VH_REQUIRE_OPERATOR_INVITE=1) zählt der Schlüssel GENAU des Raumkontos als Einladung;
    ein fremder Schlüssel und gar keiner bleiben 403."""
    seen: dict = {}
    for fn in ("_require_active_room", "_require_human_for_operator", "_ensure_room"):
        monkeypatch.setattr(srv, fn, lambda *a, **k: None)
    monkeypatch.setattr(srv, "_room_has_payer", lambda room: False)
    monkeypatch.setattr(srv, "mint_livekit_token", lambda **kw: seen.update(kw) or "tok")
    monkeypatch.setenv("VH_REQUIRE_OPERATOR_INVITE", "1")
    a, _h0 = acc
    _v, key = agent_keys.create(a, "kundenserver")
    _b, _t = make_account("fremd-join@example.com")
    _v2, foreign = agent_keys.create(_b, "fremd")
    q = f"/api/token?room={ROOM}&identity=op-1&invite=1&name=dev-2"
    assert client.get(q, headers=_h(key)).status_code == 200
    assert seen["attributes"][ka.ATTR_OWNER_ACCT] == ka.tag(a)
    assert client.get(q, headers=_h(foreign)).status_code == 403
    assert client.get(q).status_code == 403


def test_join_ohne_einladung_cookie_session_reicht_nicht(client, acc, monkeypatch):  # noqa: F811
    """Review #927: nur der Schlüssel-Header umgeht das Gate, nie die Cookie-Session des Besitzers
    (Cross-Site-GET mit bekanntem Slug könnte sonst Tokens erzeugen und Voice-AI starten)."""
    for fn in ("_require_active_room", "_require_human_for_operator", "_ensure_room"):
        monkeypatch.setattr(srv, fn, lambda *a, **k: None)
    monkeypatch.setattr(srv, "_room_has_payer", lambda room: False)
    monkeypatch.setattr(srv, "mint_livekit_token", lambda **kw: "tok")
    monkeypatch.setenv("VH_REQUIRE_OPERATOR_INVITE", "1")
    _a, h = acc
    q = f"/api/token?room={ROOM}&identity=op-1&invite=1&name=dev-2"
    assert client.get(q, headers=h).status_code == 403


def test_join_mit_schluessel_rate_limit(client, acc, monkeypatch):  # noqa: F811
    for fn in ("_require_active_room", "_require_human_for_operator", "_ensure_room"):
        monkeypatch.setattr(srv, fn, lambda *a, **k: None)
    monkeypatch.setattr(srv, "_room_has_payer", lambda room: False)
    monkeypatch.setattr(srv, "mint_livekit_token", lambda **kw: "tok")
    monkeypatch.setenv("VH_REQUIRE_OPERATOR_INVITE", "1")
    monkeypatch.setattr(srv, "JOIN_KEY_LIMIT", 2)
    a, _h0 = acc
    _v, key = agent_keys.create(a, "kundenserver")
    q = f"/api/token?room={ROOM}&identity=op-1&invite=1&name=dev-2"
    assert [client.get(q, headers=_h(key)).status_code for _ in range(3)] == [200, 200, 429]
