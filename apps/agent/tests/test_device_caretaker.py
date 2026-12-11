"""Verbundene Rechner + Hausmeister (device_store.py, device_routes.py, Produktentscheidung 28.10.2026).

Device-Flow (start/poll/erlauben/ablehnen/ablaufen), nur Hash gespeichert, Calls nur des
eigenen Kontos, Hausmeister-Credential -> Kanban relay/tasks (owner_agent), fremdes Konto 403,
Call vorbei 410, Helfer-Credentials je Label (/status, owner_agent), getrennter Rechner 401,
Unsichtbarkeit (vh.caretaker=hidden) mit Test-Schalter VOICEHOOK_CARETAKER_VISIBLE.
Jede Regel mit Positivkontrolle."""

from __future__ import annotations

import base64
import json
import time

import pytest

from agent import agent_keys, bridge, device_routes, style_routes
from agent import device_store as ds
from agent import kanban_account as ka
from agent import kanban_store as ks
from agent import server as srv

from .billing_helpers import make_account
from .test_bridge import ROOM, FakeRoom, _env, _h, client  # noqa: F401
from .test_kanban_routes import _iso, acc, sent  # noqa: F401

OTHER = "fremd-raum-ZZ99"


@pytest.fixture(autouse=True)
def _dev(monkeypatch):
    style_routes._HITS.clear()
    for fn in ("_require_active_room", "_require_human_for_operator", "_ensure_room"):
        monkeypatch.setattr(srv, fn, lambda *a, **k: None)
    monkeypatch.setattr(srv, "_room_has_payer", lambda room: False)
    monkeypatch.setattr(device_routes, "CARETAKERS", {})
    monkeypatch.setattr(device_routes, "_LOCKS", {})
    monkeypatch.setattr(device_routes, "_LAST_CALLS", {})
    monkeypatch.setattr(device_routes, "_room_ended", lambda room: None)
    monkeypatch.delenv("VOICEHOOK_CARETAKER_VISIBLE", raising=False)
    yield


def _pair(client, owner_h, name="MacBook Inhaber") -> str:  # noqa: F811
    r = client.post("/api/device/start", json={"name": name})
    assert r.status_code == 200, r.text
    j = r.json()
    assert client.post("/api/device/pairing", headers=owner_h, json={"code": j["user_code"], "allow": True}).status_code == 200
    r = client.post("/api/device/poll", json={"device_code": j["device_code"]})
    assert r.status_code == 200, r.text
    return r.json()["device_token"]


# ----- Device-Flow ---------------------------------------------------------------------------

def test_start_shape_and_validation(client):  # noqa: F811
    r = client.post("/api/device/start", json={"name": "  MacBook   Inhaber "})
    assert r.status_code == 200
    j = r.json()
    assert set(j) == {"device_code", "user_code", "verify_url", "interval", "expires_in"}
    assert len(j["user_code"]) == 8 and all(ch in ds.USER_ALPHABET for ch in j["user_code"])
    assert j["verify_url"] == f"https://voicehook.ai/device?code={j['user_code']}"
    assert j["interval"] == 5 and j["expires_in"] == 600
    for bad in ("", "   ", "x" * 41, "a|b", "a\x00b"):
        assert client.post("/api/device/start", json={"name": bad}).status_code == 422, bad
    assert client.post("/api/device/start", json={"name": "x" * 40}).status_code == 200   # Grenze


def test_start_rate_limited(client):  # noqa: F811
    codes = [client.post("/api/device/start", json={"name": "R"}).status_code for _ in range(12)]
    assert codes[:device_routes.START_LIMIT] == [200] * device_routes.START_LIMIT and codes[-1] == 429


def test_poll_pending_approve_once(client, acc):  # noqa: F811
    a, owner_h = acc
    j = client.post("/api/device/start", json={"name": "MacBook"}).json()
    r = client.post("/api/device/poll", json={"device_code": j["device_code"]})
    assert r.status_code == 428 and r.json() == {"status": "pending"}
    assert client.post("/api/device/poll", json={"device_code": j["device_code"]}).status_code == 429   # zu schnell
    info = client.get("/api/device/pairing", params={"code": j["user_code"].lower()}, headers=owner_h)
    assert info.status_code == 200 and info.json() == {"name": "MacBook", "status": "pending"}
    assert client.get("/api/device/pairing", params={"code": j["user_code"]}).status_code == 401   # nicht angemeldet
    assert client.post("/api/device/pairing", json={"code": j["user_code"], "allow": True}).status_code == 401
    r = client.post("/api/device/pairing", headers=owner_h, json={"code": j["user_code"], "allow": True})
    assert r.status_code == 200 and r.json()["status"] == "approved"
    r = client.post("/api/device/poll", json={"device_code": j["device_code"]})
    assert r.status_code == 200
    tok = r.json()["device_token"]
    assert tok.startswith("vhdv_") and r.json()["account_hint"] == "i***@e***.com"
    assert ds.lookup(tok)["account"] == a
    # genau einmal
    assert client.post("/api/device/poll", json={"device_code": j["device_code"]}).status_code == 410
    assert client.post("/api/device/pairing", headers=owner_h, json={"code": j["user_code"], "allow": True}).status_code == 409


def test_deny_and_expire_and_unknown(client, acc, monkeypatch):  # noqa: F811
    _a, owner_h = acc
    j = client.post("/api/device/start", json={"name": "Fremd"}).json()
    assert client.post("/api/device/pairing", headers=owner_h, json={"code": j["user_code"], "allow": False}).json() == {"status": "denied"}
    assert client.post("/api/device/poll", json={"device_code": j["device_code"]}).status_code == 403
    j2 = client.post("/api/device/start", json={"name": "Alt"}).json()
    real = time.time
    monkeypatch.setattr(ds.time, "time", lambda: real() + ds.CODE_TTL_S + 1)
    assert client.post("/api/device/poll", json={"device_code": j2["device_code"]}).status_code == 410
    assert client.post("/api/device/pairing", headers=owner_h, json={"code": j2["user_code"], "allow": True}).status_code == 410
    monkeypatch.setattr(ds.time, "time", real)
    assert client.post("/api/device/poll", json={"device_code": "nix"}).status_code == 410
    r = client.get("/api/device/pairing", params={"code": "AAAAAAAA"}, headers=owner_h)
    assert r.status_code == 200 and r.json() == {"status": "unknown"}
    assert client.post("/api/device/pairing", headers=owner_h, json={"code": "AAAAAAAA", "allow": True}).status_code == 404


def test_only_hashes_stored(client, acc):  # noqa: F811
    _a, owner_h = acc
    j = client.post("/api/device/start", json={"name": "MacBook"}).json()
    client.post("/api/device/pairing", headers=owner_h, json={"code": j["user_code"], "allow": True})
    tok = client.post("/api/device/poll", json={"device_code": j["device_code"]}).json()["device_token"]
    c = ks.connect()
    try:
        dump = "\n".join(str(tuple(r)) for t in ("device_pairing", "device_token")
                         for r in c.execute(f"SELECT * FROM {t}"))  # noqa: S608
    finally:
        c.close()
    assert tok not in dump and j["device_code"] not in dump
    assert ds._hash(tok) in dump and ds._hash(j["device_code"]) in dump   # Positivkontrolle


def test_account_list_and_revoke(client, acc):  # noqa: F811
    _a, owner_h = acc
    tok = _pair(client, owner_h)
    r = client.get("/api/account/devices", headers=owner_h)
    assert r.status_code == 200
    devs = r.json()["devices"]
    assert [d["name"] for d in devs] == ["MacBook Inhaber"] and "hash" not in devs[0]
    assert client.get("/api/device/calls", headers=_h(tok)).status_code == 200
    _b, tok_b = make_account("andere@example.com")
    assert client.delete(f"/api/account/devices/{devs[0]['id']}", headers={"X-Wallet-Token": tok_b}).status_code == 404
    assert client.delete(f"/api/account/devices/{devs[0]['id']}", headers=owner_h).status_code == 200
    assert client.get("/api/account/devices", headers=owner_h).json()["devices"] == []
    for m, path in (("get", "/api/device/calls"), ("post", f"/api/device/calls/{ROOM}/caretaker")):
        assert getattr(client, m)(path, headers=_h(tok)).status_code == 401, path
    assert client.post(f"/api/device/calls/{ROOM}/helpers", headers=_h(tok), json={"labels": ["dev-1"]}).status_code == 401
    assert client.get("/api/device/calls").status_code == 401
    assert client.get("/api/device/calls", headers=_h("vhdv_falsch")).status_code == 401


# ----- Calls des Kontos -----------------------------------------------------------------------

def test_calls_only_own_live_rooms(client, acc, monkeypatch):  # noqa: F811
    a, owner_h = acc
    tok = _pair(client, owner_h)
    from agent.billing import db

    db.set_room_creator(ROOM, a)
    db.set_room_creator("leer-raum-AA11", a)
    _b, _tb = make_account("andere@example.com")
    db.set_room_creator(OTHER, _b)
    owner = {"identity": "owner-1", "attributes": {"vh.owner": "1", ka.ATTR_OWNER_ACCT: ka.tag(a)}}
    parts = {ROOM: [owner, {"identity": "voice-ai-1", "attributes": {}}], OTHER: [owner], "leer-raum-AA11": []}
    monkeypatch.setattr(device_routes, "_participants", lambda room: parts.get(room))
    r = client.get("/api/device/calls", headers=_h(tok))
    assert r.status_code == 200
    calls = r.json()["calls"]
    assert [c["room"] for c in calls] == [ROOM] and calls[0]["owner_present"] is True
    assert isinstance(calls[0]["started_at"], float) and calls[0]["started_at"] > 0
    parts[ROOM] = [{"identity": "gast-1", "attributes": {"vh.owner": "1", ka.ATTR_OWNER_ACCT: ka.tag(_b)}}]
    assert client.get("/api/device/calls", headers=_h(tok)).json()["calls"][0]["owner_present"] is False
    monkeypatch.setattr(device_routes, "_room_ended", lambda room: "hangup")
    monkeypatch.setattr(device_routes, "CALLS_TICK_S", 0.05)
    assert client.get("/api/device/calls", params={"wait": 0.3}, headers=_h(tok)).json()["calls"] == []  # Änderung
    t0 = time.monotonic()
    assert client.get("/api/device/calls", params={"wait": 0.3}, headers=_h(tok)).json()["calls"] == []
    assert time.monotonic() - t0 >= 0.25   # Long-Poll wartete


# ----- Hausmeister ----------------------------------------------------------------------------

def _caretaker(client, tok, room=ROOM):  # noqa: F811
    return client.post(f"/api/device/calls/{room}/caretaker", headers=_h(tok))


def _claims(room_inst) -> dict:
    tok = room_inst.connected_with[1]
    return json.loads(base64.urlsafe_b64decode(tok.split(".")[1] + "=="))


def test_caretaker_credential_kanban_owner(client, acc, sent):  # noqa: F811
    a, owner_h = acc
    tok = _pair(client, owner_h)
    r = _caretaker(client, tok)
    assert r.status_code == 200, r.text
    j = r.json()
    assert set(j) == {"url", "token", "expires_at"} and j["url"].endswith("/api/activity/relay")
    assert j["expires_at"] > time.time()
    rh = _h(j["token"])
    r = client.get("/api/activity/relay/tasks?scope=all&from=Hausmeister", headers=rh)
    assert r.status_code == 200, r.text
    r = client.post("/api/activity/relay/tasks", headers=rh,
                    json={"from": "dev-1", "title": "Preisseite", "wording": "Bau die Preisseite."})
    assert r.status_code == 201, r.text
    assert len(ks.list_cards(a, ks.Actor("owner", "owner"), "all")) == 1
    # eine Session je (Raum, Rechner): zweiter Aufruf, keine zweite Teilnahme
    assert _caretaker(client, tok).status_code == 200 and len(FakeRoom.instances) == 1
    attrs = _claims(FakeRoom.instances[0])["attributes"]
    assert attrs[agent_keys.OWNER_ATTR] == "1" and attrs[ka.ATTR_OWNER_ACCT] == ka.tag(a)
    assert attrs["vh.caretaker"] == "hidden"   # Standard unsichtbar (Produktentscheidung 05.11.)
    pub = FakeRoom.instances[0].local_participant.published
    assert not [t for t, _p in pub if t == "operator.activity"]   # keine Beitrittszeile
    s = next(iter(bridge.REGISTRY.sessions.values()))
    assert agent_keys.session_owner(s) and s.surface == "caretaker"


def test_caretaker_other_account_403_unknown_404_ended_410(client, acc, monkeypatch):  # noqa: F811
    _a, owner_h = acc
    tok = _pair(client, owner_h)
    _b, _tb = make_account("andere@example.com")
    monkeypatch.setattr(ka, "account_for_room", lambda room: {ROOM: _a, OTHER: _b}.get(room))
    assert _caretaker(client, tok, OTHER).status_code == 403
    assert client.post(f"/api/device/calls/{OTHER}/helpers", headers=_h(tok), json={"labels": ["x"]}).status_code == 403
    assert _caretaker(client, tok, "unbekannt-raum-1").status_code == 404
    assert _caretaker(client, tok, "bad room!").status_code == 404
    assert not FakeRoom.instances   # nie beigetreten
    monkeypatch.setattr(device_routes, "_room_ended", lambda room: "hangup")
    assert _caretaker(client, tok).status_code == 410
    monkeypatch.setattr(device_routes, "_room_ended", lambda room: None)
    assert _caretaker(client, tok).status_code == 200   # Positivkontrolle


def test_call_over_relay_410(client, acc):  # noqa: F811
    _a, owner_h = acc
    tok = _pair(client, owner_h)
    j = _caretaker(client, tok).json()
    s = next(iter(bridge.REGISTRY.sessions.values()))
    from .test_bridge import _call

    _call(client, s.end, "call_ended")
    r = client.post("/api/activity/relay/status", headers=_h(j["token"]), json={"from": "dev-1", "doing": "x"})
    assert r.status_code == 410
    # neuer Aufruf: neue Session, neue Credentials
    j2 = _caretaker(client, tok).json()
    assert client.post("/api/activity/relay/status", headers=_h(j2["token"]),
                       json={"from": "dev-1", "doing": "x"}).status_code == 200


def test_revoke_ends_caretaker(client, acc):  # noqa: F811
    _a, owner_h = acc
    tok = _pair(client, owner_h)
    j = _caretaker(client, tok).json()
    did = client.get("/api/account/devices", headers=owner_h).json()["devices"][0]["id"]
    assert client.delete(f"/api/account/devices/{did}", headers=owner_h).status_code == 200
    assert FakeRoom.instances[0].disconnected
    assert client.post("/api/activity/relay/status", headers=_h(j["token"]),
                       json={"from": "dev-1", "doing": "x"}).status_code == 410


def test_helpers_per_label_status_owner(client, acc, sent):  # noqa: F811
    a, owner_h = acc
    tok = _pair(client, owner_h)
    r = client.post(f"/api/device/calls/{ROOM}/helpers", headers=_h(tok), json={"labels": ["dev-1", "dev-2", "dev-1"]})
    assert r.status_code == 200, r.text
    hs = r.json()["helpers"]
    assert [x["label"] for x in hs] == ["dev-1", "dev-2"] and hs[0]["token"] != hs[1]["token"]
    assert set(hs[0]) == {"label", "url", "token", "expires_at"}
    for hlp in hs:
        r = client.post("/api/activity/relay/status", headers=_h(hlp["token"]),
                        json={"from": hlp["label"], "doing": "baut"})
        assert r.status_code == 200, r.text
    pub = FakeRoom.instances[0].local_participant.published
    subs = [p["sub"] for t, p in pub if t == "operator.status" and "sub" in p]
    assert subs == ["MacBook Inhaber: dev-1", "MacBook Inhaber: dev-2"]   # derselbe Platz wie der Hausmeister
    r = client.get("/api/activity/relay/tasks?from=dev-1", headers=_h(hs[0]["token"]))
    assert r.status_code == 200   # owner_agent
    # Grenzen
    assert client.post(f"/api/device/calls/{ROOM}/helpers", headers=_h(tok), json={"labels": []}).status_code == 422
    assert client.post(f"/api/device/calls/{ROOM}/helpers", headers=_h(tok),
                       json={"labels": [f"s{i}" for i in range(21)]}).status_code == 422
    assert client.post(f"/api/device/calls/{ROOM}/helpers", headers=_h(tok), json={"labels": ["x" * 41]}).status_code == 422


def test_guest_agent_never_owner(client, acc, sent):  # noqa: F811
    """Positivkontrolle der Gegenseite: Agent eines Gasts über die klassische Einladung bleibt fremd."""
    from .test_kanban_routes import _bridge_join, _relay

    guest = _relay(client, _bridge_join(client, "gast"))
    r = client.get("/api/activity/relay/tasks?from=x", headers=_h(guest))
    assert r.status_code == 403


def test_invisible_switch(client, acc, monkeypatch):  # noqa: F811
    _a, owner_h = acc
    tok = _pair(client, owner_h)
    monkeypatch.setenv("VOICEHOOK_CARETAKER_VISIBLE", "0")
    assert _caretaker(client, tok).status_code == 200
    assert _claims(FakeRoom.instances[0])["attributes"]["vh.caretaker"] == "hidden"
    pub = FakeRoom.instances[0].local_participant.published
    assert not [t for t, _p in pub if t == "operator.activity"]   # keine Beitrittszeile
    assert device_routes.caretaker_attrs() == {"vh.caretaker": "hidden"}
    monkeypatch.setenv("VOICEHOOK_CARETAKER_VISIBLE", "1")
    assert device_routes.caretaker_attrs() == {"vh.caretaker": "visible"}
    monkeypatch.delenv("VOICEHOOK_CARETAKER_VISIBLE")
    assert device_routes.caretaker_attrs() == {"vh.caretaker": "hidden"}   # Standard


def test_no_secrets_in_logs(client, acc, caplog):  # noqa: F811
    _a, owner_h = acc
    caplog.set_level("DEBUG")
    j = client.post("/api/device/start", json={"name": "MacBook"}).json()
    client.post("/api/device/pairing", headers=owner_h, json={"code": j["user_code"], "allow": True})
    tok = client.post("/api/device/poll", json={"device_code": j["device_code"]}).json()["device_token"]
    cred = _caretaker(client, tok).json()["token"]
    text = caplog.text
    for secret in (tok, j["device_code"], j["user_code"], cred):
        assert secret not in text
    assert "device connected" in text   # Positivkontrolle: es wird geloggt, nur ohne Geheimnisse


def test_worker_hides_hidden_caretaker():
    """Worker: ausgeblendeter Hausmeister zählt nie als anwesender Agent (Ansage, Stimme, Lead,
    Teilnehmerliste), seine Pakete bleiben Agenten-Pakete; sichtbar zählt er wie ein Agent."""
    from types import SimpleNamespace

    from agent import worker

    def part(ident, attrs):
        return SimpleNamespace(identity=ident, attributes=attrs, kind=0, name=ident)

    hidden = part("caretaker-ab12cd34", {"vh.role": "agent", "vh.caretaker": "hidden", "vh.name": "Hausmeister"})
    visible = part("caretaker-ff00ff00", {"vh.role": "agent", "vh.caretaker": "visible", "vh.name": "Hausmeister"})
    dev = part("claude-dev-1", {"vh.role": "agent", "vh.name": "dev-1"})
    room = SimpleNamespace(remote_participants={hidden.identity: hidden})
    assert worker.is_operator_agent(hidden) and worker.is_hidden_caretaker(hidden)
    assert not worker.operator_agent_present(room) and worker.operator_agent_name(room) is None
    assert worker.room_people(room) == []
    room.remote_participants = {hidden.identity: hidden, dev.identity: dev}
    assert worker.operator_agent_present(room) and worker.operator_agent_name(room) == "dev-1"
    assert [i for i, _l, _k in worker.room_people(room)] == ["claude-dev-1"]
    room.remote_participants = {visible.identity: visible}   # Positivkontrolle: Testphase sichtbar
    assert worker.operator_agent_present(room) and not worker.is_hidden_caretaker(visible)


# ----- Hausmeister holt Sessions (Bug 28.10.: Ja auf "Session X dazuholen?" -> niemand kam) ----

def test_calls_long_poll_waits_while_unchanged(client, acc, monkeypatch):  # noqa: F811
    """Ein laufender Call darf den Long-Poll nicht zur Dauerschleife machen: die CLI fragt mit
    wait=25 und schlief 0 s, der Server antwortete sofort, sobald ein Call lief -> ~400
    Abfragen je Minute, Rechner-Ratenlimit (600/10 min) leer, jede Helfer-Anfrage 429.
    Gleiche Liste wie bei der letzten Antwort an diesen Rechner -> warten bis Änderung/Frist."""
    a, owner_h = acc
    tok = _pair(client, owner_h)
    from agent.billing import db

    db.set_room_creator(ROOM, a)
    owner = {"identity": "owner-1", "attributes": {"vh.owner": "1", ka.ATTR_OWNER_ACCT: ka.tag(a)}}
    parts = {ROOM: [owner]}
    monkeypatch.setattr(device_routes, "_participants", lambda room: parts.get(room))
    monkeypatch.setattr(device_routes, "CALLS_TICK_S", 0.05)
    t0 = time.monotonic()
    first = client.get("/api/device/calls", params={"wait": 0.4}, headers=_h(tok)).json()["calls"]
    assert [c["room"] for c in first] == [ROOM] and time.monotonic() - t0 < 0.3   # neu: sofort
    t0 = time.monotonic()
    again = client.get("/api/device/calls", params={"wait": 0.4}, headers=_h(tok)).json()["calls"]
    assert [c["room"] for c in again] == [ROOM] and time.monotonic() - t0 >= 0.35  # unverändert: wartet
    parts[ROOM] = [{"identity": "gast", "attributes": {}}]                         # Änderung: sofort
    t0 = time.monotonic()
    changed = client.get("/api/device/calls", params={"wait": 0.4}, headers=_h(tok)).json()["calls"]
    assert changed[0]["owner_present"] is False and time.monotonic() - t0 < 0.3
    t0 = time.monotonic()                                                          # wait=0: nie warten
    client.get("/api/device/calls", headers=_h(tok))
    assert time.monotonic() - t0 < 0.3


def test_watcher_board_with_card_meta_is_accepted(client, acc, sent):  # noqa: F811
    """CLI 0.33.0+ schreibt die Kanban-Kartennummer in meta.doing.card; der Server lehnte jedes
    solche Board mit 422 ab -> die abonnierte Session tauchte nie im Call auf."""
    a, owner_h = acc
    tok = _pair(client, owner_h)
    hs = client.post(f"/api/device/calls/{ROOM}/helpers", headers=_h(tok), json={"labels": ["dev-1"]}).json()["helpers"]
    meta = {"doing": {"context": "Sitzung dev-1 arbeitet.", "faq": [{"q": "Was?", "a": "Baut."}], "card": 7}}
    r = client.post("/api/activity/relay/status", headers=_h(hs[0]["token"]),
                    json={"from": "dev-1", "doing": "baut", "state": "arbeitet", "meta": meta})
    assert r.status_code == 200, r.text
    for bad in (0, -1, "7", True, 1.5):   # Positivkontrolle: nur Kartennummern >= 1
        meta["doing"]["card"] = bad
        r = client.post("/api/activity/relay/status", headers=_h(hs[0]["token"]),
                        json={"from": "dev-1", "doing": "baut", "meta": meta})
        assert r.status_code == 422, bad
