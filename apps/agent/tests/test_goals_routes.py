"""Ziele: HTTP-API (goals_routes.py) und Elemente über die Brücke (status, activity, show, decide).

Pflicht (Inhaber): Ziele ändern nur der Konto-Inhaber und EIGENE Agenten (Schlüssel je Konto); ein fremder
Agent aus dem Call wird serverseitig abgelehnt. Positivkontrolle je Regel. Das Board ist öffentlich
sichtbar: Log nur mit Metadaten."""

from __future__ import annotations

import logging

import pytest

from agent import agent_keys, goals
from agent import kanban_store as ks
from agent.kanban_account import tag  # noqa: F401

from .test_bridge import ROOM, FakeRoom, _env, _h, client  # noqa: F401
from .test_kanban_routes import _bridge_join, _err, _iso, _lk, _new, acc, make_account, sent  # noqa: F401

GEHEIM = "Geheimer Zielsatz Kunde Müller Rabatt 40 Prozent"
OWNER = ks.Actor("owner", "owner", "Inhaber", "api")


def _mk(a: str, title: str = "Preisseite online bringen") -> int:
    return goals.create_goal(a, title, actor=OWNER)["goal"]["nr"]


def _pkgs(sent_, op=None):
    return [(room, p, ids) for room, t, p, ids in sent_ if t == goals.TOPIC and (op is None or p["op"] == op)]


# ----- Konto-Inhaber ---------------------------------------------------------------------------

ROUTES = [("GET", "/api/account/goals"), ("POST", "/api/account/goals"), ("POST", "/api/account/goals/assign"),
          ("PATCH", "/api/account/goals/1"), ("DELETE", "/api/account/goals/1")]


@pytest.mark.parametrize("method,path", ROUTES)
def test_owner_routen_brauchen_anmeldung(client, method, path):  # noqa: F811
    r = client.request(method, path, json={})
    assert r.status_code == 401 and r.json()["ok"] is False


def test_inhaber_anlegen_aendern_loeschen_paket_nur_an_den_inhaber(client, acc, sent):  # noqa: F811
    a, h = acc
    r = client.post("/api/account/goals", headers=h, json={"title": "Preisseite online bringen",
                                                           "done_when": "Seite live", "project": "produkt"})
    assert r.status_code == 201 and r.headers["cache-control"] == "no-store"
    g = r.json()["goal"]
    assert (g["nr"], g["project"], g["created_by"]["kind"]) == (1, "produkt", "owner")
    assert [(room, p["op"], p["goal"]["nr"], ids) for room, p, ids in _pkgs(sent)] == [(ROOM, "upsert", 1, ["owner-1"])]
    # Dublette: 200 same, kein neues Paket
    r = client.post("/api/account/goals", headers=h, json={"title": "online bringen Preisseite"})
    assert r.status_code == 200 and r.json()["result"] == "same" and len(_pkgs(sent)) == 1
    r = client.patch("/api/account/goals/1", headers=h, json={"state": "erreicht", "done_when": ""})
    assert r.status_code == 200 and r.json()["goal"]["state"] == "erreicht" and r.json()["goal"]["closed_at"]
    assert [p["goal"]["state"] for _r, p, _i in _pkgs(sent, "upsert")] == ["offen", "erreicht"]
    lst = client.get("/api/account/goals", headers=h).json()
    assert [x["nr"] for x in lst["goals"]] == [1] and lst["states"] == ["offen", "erreicht", "verworfen"]
    assert lst["projects"] == ["voicehook", "produkt", "kunden", "sonstiges"]
    r = client.delete("/api/account/goals/1", headers=h)
    assert r.status_code == 200 and r.json()["deleted"] == 1
    assert _pkgs(sent, "delete")[0][1] == {"op": "delete", "nr": 1}
    assert _err(client.patch("/api/account/goals/1", headers=h, json={"title": "Nix hier"})) == (404, "unknown_goal")
    # Pakete gingen nie an den Gast (gast-9) und nie an Owner eines anderen Kontos (fremd-1)
    assert all(ids == ["owner-1"] for _r, _p, ids in _pkgs(sent))


def test_inhaber_eingaben_werden_geprueft(client, acc, sent):  # noqa: F811
    a, h = acc
    for body, err in (({}, (400, "bad_request")), ({"title": 5}, (400, "bad_request")),
                      ({"title": "x" * 81}, (422, "invalid_value")),
                      ({"title": "Ok", "project": "mars"}, (422, "invalid_value")),
                      ({"title": "Ok", "done_when": "y" * 201}, (422, "invalid_value"))):
        assert _err(client.post("/api/account/goals", headers=h, json=body)) == err, body
    n = _mk(a)
    for body, err in (({}, (400, "bad_request")), ({"state": "x"}, (422, "invalid_value")),
                      ({"title": 3}, (400, "bad_request")), ({"nope": 1}, (400, "bad_request"))):
        assert _err(client.patch(f"/api/account/goals/{n}", headers=h, json=body)) == err, body
    assert _err(client.patch("/api/account/goals/abc", headers=h, json={"title": "Nix hier"})) == (422, "invalid_value")
    assert goals.list_goals(a)[0]["title"] == "Preisseite online bringen"
    assert sent == []   # nichts davon hat etwas gepusht


def test_inhaber_ordnet_karte_um_push_an_inhaber_und_entscheidung_im_call_409(client, acc, sent):  # noqa: F811
    a, h = acc
    n = _mk(a)
    c = _new(a)
    r = client.post("/api/account/goals/assign", headers=h, json={"kind": "card", "ref": c["nr"], "goal": n})
    assert r.status_code == 200 and r.json()["changed"] is True and r.json()["goal_by"] == "owner"
    assert ks.get_card(a, c["nr"])["goal"] == n
    up = [p for _r, t, p, _i in sent if t == "delta.kanban" and p["op"] == "upsert"]
    assert up and up[-1]["card"]["goal"] == n and up[-1]["card"]["goal_by"] == "owner"
    r = client.post("/api/account/goals/assign", headers=h, json={"kind": "card", "ref": c["nr"], "goal": None})
    assert r.status_code == 200 and ks.get_card(a, c["nr"])["goal"] is None          # ohne Ziel, bleibt
    assert _err(client.post("/api/account/goals/assign", headers=h,
                            json={"kind": "card", "ref": c["nr"], "goal": 99})) == (404, "unknown_goal")
    assert _err(client.post("/api/account/goals/assign", headers=h,
                            json={"kind": "card", "ref": "x", "goal": n})) == (422, "invalid_value")
    assert _err(client.post("/api/account/goals/assign", headers=h,
                            json={"kind": "frage", "ref": 1, "goal": n})) == (422, "invalid_value")
    # Entscheidung: läuft der Call der Frage noch, 409 in_call; sonst (Call vorbei) geht es
    item = {"id": "dc1", "number": 1, "op": "op", "agent": "dev-2", "question": "Preisseite grün?",
            "options": ["Ja", "Nein"], "created": 1.0, "state": "open"}
    ks.on_decision(a, ROOM, item, "created", owner_agent=True)
    body = {"kind": "decision", "ref": "dc1", "goal": n}
    assert _err(client.post("/api/account/goals/assign", headers=h, json=body)) == (409, "invalid_transition")
    ks.on_decision(a, "alter-raum", {**item, "id": "dc2"}, "created", owner_agent=True)
    r = client.post("/api/account/goals/assign", headers=h, json={**body, "ref": "dc2"})
    assert r.status_code == 200 and ks.get_decision(a, "dc2")["goal"] == n


def test_loeschen_raeumt_karten_auf_und_pusht_sie(client, acc, sent):  # noqa: F811
    a, h = acc
    n = _mk(a)
    c = _new(a)
    goals.assign(a, "card", c["nr"], n, actor=OWNER)
    r = client.delete(f"/api/account/goals/{n}", headers=h)
    assert r.json()["cards"] == [c["nr"]] and ks.get_card(a, c["nr"])["goal"] is None
    up = [p for _r, t, p, _i in sent if t == "delta.kanban" and p["op"] == "upsert"]
    assert up and up[-1]["card"]["goal"] is None


def test_konto_loeschen_alles_nimmt_die_ziele_mit(client, acc, sent):  # noqa: F811
    a, h = acc
    _mk(a)
    assert client.delete("/api/account/kanban?all=1", headers=h).status_code == 200
    assert goals.list_goals(a) == []


# ----- Eigene Agenten: Schlüssel je Konto, nie fremde ----------------------------------------------

def test_agent_schluessel_legt_an_aendert_nur_eigene_fremdes_konto_sieht_nichts(client, acc, sent):  # noqa: F811
    a, _h0 = acc
    _v, key = agent_keys.create(a, "werkbank")
    hh = _h(key)
    # Klick-Pflicht (Leitsterne): Agenten legen nicht an, sie schlagen vor (CLI goal propose -> decide-Karte)
    r = client.post("/api/cli/goals", headers={**hh, "X-VH-Agent": "dev-2"}, json={"title": "Zahlung umstellen"})
    assert _err(r) == (403, "owner_only") and goals.list_goals(a) == [] and _pkgs(sent) == []
    g = {"nr": _mk(a, "Zahlung umstellen")}
    with ks._tx() as c:   # Altbestand: Ziel, das dev-2 vor der Klick-Pflicht angelegt hat
        c.execute("UPDATE kanban_goal SET created_by = ? WHERE account = ? AND nr = ?",
                  ('{"kind": "agent", "key": "dev-2", "label": "dev-2"}', a, g["nr"]))
    # fremdes Ziel des Inhabers: 403 not_yours
    other = _mk(a, "Ziel des Inhabers")
    r = client.patch(f"/api/cli/goals/{other}", headers={**hh, "X-VH-Agent": "dev-2"}, json={"title": "Gekapert"})
    assert _err(r) == (403, "not_yours") and goals.get_goal(a, other)["title"] == "Ziel des Inhabers"
    # eigenes ändert er (Titel), Zustand und Pin nur der Inhaber
    r = client.patch(f"/api/cli/goals/{g['nr']}", headers={**hh, "X-VH-Agent": "dev-2"}, json={"title": "Zahlung neu"})
    assert r.status_code == 200 and r.json()["goal"]["title"] == "Zahlung neu"
    assert _pkgs(sent, "upsert")[0][2] == ["owner-1"]
    for body in ({"state": "erreicht"}, {"pinned": True}):
        r = client.patch(f"/api/cli/goals/{g['nr']}", headers={**hh, "X-VH-Agent": "dev-2"}, json=body)
        assert _err(r) == (403, "owner_only"), body
    assert {x["nr"] for x in client.get("/api/cli/goals", headers=hh).json()["goals"]} == {g["nr"], other}
    # Schlüssel eines ANDEREN Kontos: sieht und ändert nur sein Konto
    b, _t = make_account("gast@example.com")
    _v2, foreign = agent_keys.create(b, "fremd")
    assert client.get("/api/cli/goals", headers=_h(foreign)).json()["goals"] == []
    r = client.patch(f"/api/cli/goals/{other}", headers=_h(foreign), json={"title": "Gekapert"})
    assert _err(r) == (404, "unknown_goal")
    assert goals.get_goal(a, other)["title"] == "Ziel des Inhabers"
    assert _err(client.get("/api/cli/goals", headers=_h("vhak_falsch"))) == (401, "auth_invalid")
    assert _err(client.get("/api/cli/goals")) == (401, "auth_missing")


def test_agent_aus_dem_call_eigener_darf_fremder_wird_abgelehnt(client, acc, sent):  # noqa: F811
    a, _h0 = acc
    n = _mk(a)
    own, guest = _lk("own-1", "dev-2", owner=True), _lk("gast-1", "dev-2", owner=False)   # gleicher Name
    for method, path, body in (("get", "/api/cli/goals", None),
                               ("post", "/api/cli/goals", {"title": "Gast Ziel hier"}),
                               ("patch", f"/api/cli/goals/{n}", {"title": "Gast Titel"})):
        r = client.request(method.upper(), path, headers=_h(guest), json=body)
        assert _err(r) == (403, "not_owner_agent"), path
    assert [g["title"] for g in goals.list_goals(a)] == ["Preisseite online bringen"] and sent == []
    r = client.patch(f"/api/cli/goals/{n}", headers=_h(own), json={"title": "Eigener Titel"})     # Positivkontrolle
    assert _err(r) == (403, "not_yours")   # eigener Agent: kommt durch die Identität, nur nicht an fremde Ziele
    assert client.get("/api/cli/goals", headers=_h(own)).json()["goals"][0]["nr"] == n


def test_cli_eingaben_werden_geprueft(client, acc, sent):  # noqa: F811
    a, _h0 = acc
    _v, key = agent_keys.create(a, "werkbank")
    for body in ({}, {"title": "x" * 81}, {"title": "Ok", "project": "mars"}, {"title": "Gut"}):
        # Klick-Pflicht: jedes Anlegen eines Agenten 403 owner_only; ungültige Felder schon vorher 400
        assert _err(client.post("/api/cli/goals", headers=_h(key), json=body))[0] in (400, 403), body
    assert _err(client.post("/api/cli/goals", headers=_h(key), json={"title": "Gut"})) == (403, "owner_only")
    assert goals.list_goals(a) == []


def test_routen_loggen_keine_inhalte(client, acc, sent, caplog):  # noqa: F811
    a, h = acc
    _v, key = agent_keys.create(a, "werkbank")
    with caplog.at_level(logging.DEBUG):
        r = client.post("/api/account/goals", headers=h, json={"title": GEHEIM, "done_when": GEHEIM})
        n = r.json()["goal"]["nr"]
        client.post("/api/cli/goals", headers=_h(key), json={"title": GEHEIM + " Agent", "done_when": GEHEIM})
        client.patch(f"/api/account/goals/{n}", headers=h, json={"title": GEHEIM + " neu", "done_when": GEHEIM})
        client.post("/api/account/goals/assign", headers=h, json={"kind": "card", "ref": _new(a)["nr"], "goal": n})
        client.post("/api/account/goals", headers=h, json={"title": "x" * 300})
        client.delete(f"/api/account/goals/{n}", headers=h)
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "goal created" in text and "goal deleted" in text                 # Positivkontrolle
    for wort in ("Geheimer", "Müller", "Rabatt", "Zielsatz"):
        assert wort not in text, wort


# ----- Elemente über die Brücke: status, activity, show, decide ---------------------------------------

def _published(topic: str) -> list[dict]:
    return [p for t, p in FakeRoom.instances[-1].local_participant.published if t == topic]


def _status(client, sess: str, **payload):  # noqa: F811
    r = client.post("/api/bridge/send", headers=_h(sess["session"]),
                    json={"topic": "operator.status", "payload": {"doing": "dev-2 baut die Preisseite.", **payload}})
    assert r.status_code == 200, r.text


def test_bridge_status_goal_wird_aufgeloest_und_vererbt_an_activity_und_show(client, acc):  # noqa: F811
    a, _h0 = acc
    g1, g2 = _mk(a, "Preisseite online bringen"), _mk(a, "Onboarding Chat reparieren")
    _v, key = agent_keys.create(a, "Haupt")
    j = _bridge_join(client, "haupt", key)
    _status(client, j, goal="Onboarding Chat reparieren")                     # Titel -> Nr
    assert _published("operator.status")[-1]["goal"] == g2
    # activity ohne goal erbt, mit goal gewinnt (der Feed geht nur alle paar Sekunden raus: Fenster erzwingen)
    from agent import bridge

    sess = next(iter(bridge.REGISTRY.sessions.values()))

    def feed() -> dict:
        client.portal.call(sess._publish_activity)
        return _published("operator.activity")[-1]

    assert client.post("/api/bridge/activity", headers=_h(j["session"]), json={"text": "Chat Tests gestartet"}).status_code == 200
    f = feed()
    assert f["goals"][-1] == g2 and len(f["goals"]) == len(f["lines"])
    r = client.post("/api/bridge/activity", headers=_h(j["session"]), json={"text": "Preisseite geprüft", "goal": g1})
    assert r.status_code == 200
    f = feed()
    assert f["goals"][-2:] == [g2, g1] and len(f["goals"]) == len(f["lines"])
    r = client.post("/api/bridge/show", headers=_h(j["session"]), json={"text": "Entwurf", "title": "Preis"})
    assert r.status_code == 200
    assert _published("operator.card")[-1]["goal"] == g2                       # geerbt
    r = client.post("/api/bridge/show", headers=_h(j["session"]), json={"text": "Entwurf 2", "goal": g1})
    assert _published("operator.card")[-1]["goal"] == g1                       # ausdrücklich
    r = client.post("/api/bridge/show", headers=_h(j["session"]), json={"text": "Entwurf 3", "goal": 0})
    assert "goal" not in _published("operator.card")[-1]                       # 0: ohne Ziel
    # status mit neuem Ziel wechselt das Session-Ziel; status ohne goal behält es
    _status(client, j, goal=g1)
    _status(client, j)
    assert _published("operator.status")[-1]["goal"] == g1
    client.post("/api/bridge/show", headers=_h(j["session"]), json={"text": "Entwurf 4"})
    assert _published("operator.card")[-1]["goal"] == g1
    # unbekanntes Ziel: ignoriert, nie angelegt, Session-Ziel bleibt
    _status(client, j, goal="gibt es nicht")
    assert _published("operator.status")[-1]["goal"] == g1 and len(goals.list_goals(a)) == 2
    # goal 0 im status nimmt das Session-Ziel weg
    _status(client, j, goal=0)
    assert "goal" not in _published("operator.status")[-1]
    client.post("/api/bridge/show", headers=_h(j["session"]), json={"text": "Entwurf 5"})
    assert "goal" not in _published("operator.card")[-1]
    # falscher Typ: 422
    r = client.post("/api/bridge/show", headers=_h(j["session"]), json={"text": "x", "goal": [1]})
    assert r.status_code == 422


def test_bridge_fremder_agent_bekommt_nie_ein_ziel(client, acc):  # noqa: F811
    a, _h0 = acc
    g = _mk(a)
    j = _bridge_join(client, "gast")                          # ohne Schlüssel des Raumkontos: fremder Agent
    _status(client, j, goal=g)
    assert "goal" not in _published("operator.status")[-1]    # nicht aufgelöst, nicht durchgereicht
    from agent import bridge

    client.post("/api/bridge/activity", headers=_h(j["session"]), json={"text": "Fremde Zeile", "goal": g})
    client.portal.call(next(iter(bridge.REGISTRY.sessions.values()))._publish_activity)
    assert "goals" not in _published("operator.activity")[-1]
    client.post("/api/bridge/show", headers=_h(j["session"]), json={"text": "Fremd", "goal": g})
    assert "goal" not in _published("operator.card")[-1]
    # Positivkontrolle: derselbe Aufruf eines eigenen Agenten (anderer Raum-Teilnehmer) bekommt das Ziel
    _v, key = agent_keys.create(a, "Haupt")
    j2 = _bridge_join(client, "haupt", key)
    _status(client, j2, goal=g)
    assert _published("operator.status")[-1]["goal"] == g


def test_bridge_decide_goal_geht_in_den_rpc(client, acc, monkeypatch):  # noqa: F811
    from agent import bridge

    a, _h0 = acc
    g = _mk(a)
    seen: list[dict] = []

    async def fake(self, req):  # noqa: ANN001
        seen.append(dict(req))
        return {"ok": True, "id": "d12345678", "number": 1}

    monkeypatch.setattr(bridge.Session, "decide", fake)
    _v, key = agent_keys.create(a, "Haupt")
    j = _bridge_join(client, "haupt", key)
    r = client.post("/api/bridge/decide", headers=_h(j["session"]), json={"question": "Grün färben ja oder nein?", "goal": g})
    assert r.status_code == 200, r.text
    assert seen[-1]["goal"] == g
    r = client.post("/api/bridge/decide", headers=_h(j["session"]), json={"question": "Grün färben ja oder nein?", "goal": [1]})
    assert r.status_code == 422                               # Formfehler vor dem RPC
    r = client.post("/api/bridge/decide", headers=_h(j["session"]), json={"question": "Noch eine Frage hier?"})
    assert "goal" not in seen[-1]                             # nicht genannt: der Hub erbt (Worker)
