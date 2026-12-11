"""Eigener Agent des Inhabers führt Inhaber-Aktionen aus (Produktentscheidung 06.11.: "Räum selber ab",
Karten per Stimme steuern): move, assign, title, reopen, discard auf ALLEN Karten des Kontos.

Entscheidung 28 (Inhaber): "nur via cli inkl schlüssel". Inhaber-Aktionen nur für die CLI, die
mit dem Agenten-Schlüssel vhak_ des Raum-Kontos beigetreten ist (signiertes vh.owner_key=1 im
LiveKit-Token). Bridge, MCP, Pump-Token, Schlüssel ohne Call sowie ow-/Login-Joins: 403
owner_only. Nur solange der Inhaber der einzige Mensch im Raum ist (Gast: 403 guest_present).
Im Verlauf steht der Agent als Akteur. Gäste: 403 bei allem. Jede Regel mit Positivkontrolle."""

from __future__ import annotations

import asyncio
import logging

import pytest

from agent import agent_keys, kanban_routes, mcp_server, style_routes
from agent import kanban_account as ka
from agent import kanban_store as ks
from agent.tokens import mint_livekit_token

from .billing_helpers import make_account
from .test_bridge import ROOM, FakeRoom, _env, _h, client  # noqa: F401
from .test_kanban_routes import (  # noqa: F401
    _ROOM_ACC,
    _bridge_join,
    _err,
    _iso,
    _lk,
    _new,
    _owner_part,
    acc,
    minted,
    sent,
)

OPS_ALL = (("move", {"state": "beauftragt"}), ("assign", {"assignee": "dev-3"}), ("title", {"title": "Neu."}),
           ("reopen", {}), ("discard", {}))


def _cli_key(identity: str = "own-1", label: str = "haupt", *, kid: str | None = None,
             key_tag: str | None = None) -> str:
    """LiveKit-Token einer CLI, die mit dem vhak_-Schlüssel des Raum-Kontos beigetreten ist
    (wie server.operator_token_get: vh.owner_key = Konto-Tag, vh.owner_kid = Schlüssel-Kennung)."""
    a = _ROOM_ACC["a"]
    if kid is None:
        kid = agent_keys.create(a, "cli")[0]["id"]
    attrs = {"vh.role": "agent", "vh.transport": "cli", "vh.name": label, **ka.owner_attrs(a),
             ka.ATTR_OWNER_KEY: ka.tag(a) if key_tag is None else key_tag, ka.ATTR_OWNER_KID: kid}
    return mint_livekit_token(api_key="API_TEST", api_secret="secret_test_value", room=ROOM,
                              identity=identity, agent_name=None, name=label, attributes=attrs)


def _parts(*extra: dict) -> list[dict]:
    """Inhaber allein; Delta (kind AGENT), Mitschnitt und ein EIGENER Agent stören nicht."""
    return [_owner_part("owner-1"), {"identity": "voice-ai", "kind": 4, "attributes": {}},
            {"identity": "rec-1", "attributes": {}},
            {"identity": "agent-x", "attributes": {"vh.role": "agent", **ka.owner_attrs(_ROOM_ACC["a"])}}, *extra]


@pytest.fixture
def alone(sent, monkeypatch):  # noqa: F811
    monkeypatch.setattr(kanban_routes, "_participants", lambda room: _parts())
    return sent


def _own_session(client, a: str, ident: str = "haupt") -> str:  # noqa: F811
    _view, key = agent_keys.create(a, "Haupt")
    return _bridge_join(client, ident, key)["session"]


def _post(client, tok: str, nr: int, op: str, body: dict | None = None):  # noqa: F811
    return client.post(f"/api/cli/tasks/{nr}/{op}", headers=_h(tok), json=body or {})


def _nrs(client, tok: str, scope: str = "all") -> list[int]:  # noqa: F811
    r = client.get(f"/api/cli/tasks?scope={scope}", headers=_h(tok))
    assert r.status_code == 200, r.text
    return [c["nr"] for c in r.json()["cards"]]


def _call(name: str, **kw):
    from mcp.server.mcpserver.exceptions import ToolError

    async def go():
        srv = mcp_server.build()
        try:
            res = await srv.call_tool(name, kw)
        except ToolError as e:
            return "error", str(e).rsplit(": ", 2)[-2] + ": " + str(e).rsplit(": ", 1)[-1]
        return "ok", res
    return asyncio.run(go())


def _structured(res) -> dict:
    return res.structured_content or {}


# ----- CLI mit Schlüssel: darf --------------------------------------------------------------

def test_cli_key_discards_own_mirror_card(client, acc, alone):  # noqa: F811
    """(a) Agent legt über das Statusboard-Mirror eine Karte an und verwirft sie im selben Call."""
    a, _h0 = acc
    tok = _cli_key()
    me = ks.Actor("agent", "haupt", "haupt", "board", owner_agent=True)   # wie KanbanLive.agent_actor
    r = ks.mirror(a, me, "doing", "Preisseite: Tabelle neu bauen.")
    assert r["result"] == "created", r
    nr = r["nr"]
    assert nr in _nrs(client, tok, "mine")
    d = _post(client, tok, nr, "discard")
    assert d.status_code == 200, d.text
    assert "verworfen" in d.json()["card"]["marks"]
    assert nr not in _nrs(client, tok, "mine") and nr not in _nrs(client, tok, "all")
    assert ks.get_card(a, nr)["nr"] == nr   # nicht physisch gelöscht, nur markiert
    last = ks.events(a, nr)[-1]
    assert (last["actor_kind"], last["actor_label"], last["actor_via"]) == ("agent", "haupt", "owner_ops:livekit")


def test_cli_key_owner_ops_on_foreign_agent_card(client, acc, alone):  # noqa: F811
    """(b) Verschieben, umbenennen, zuweisen, verwerfen, zurückholen auf der Karte eines ANDEREN
    Agenten; im Verlauf steht der handelnde Agent, nie der Owner."""
    a, _h0 = acc
    tok = _cli_key()
    other = ks.Actor("agent", "dev-2", "dev-2", "board", owner_agent=True)
    nr = ks.mirror(a, other, "doing", "Backend: Kontext-Prüfung bauen.")["nr"]
    assert _post(client, tok, nr, "move", {"state": "wartet"}).status_code == 409   # wartet braucht Frage
    r = _post(client, tok, nr, "move", {"state": "beauftragt"})
    assert r.status_code == 200 and r.json()["card"]["state"] == "beauftragt", r.text
    r = _post(client, tok, nr, "title", {"title": "Backend: Kontext-Prüfung fertig bauen."})
    assert r.json()["card"]["title"] == "Backend: Kontext-Prüfung fertig bauen."
    r = _post(client, tok, nr, "assign", {"assignee": "dev-3"})
    assert r.json()["card"]["assignee"]["key"] == "dev-3"
    assert "verworfen" in _post(client, tok, nr, "discard").json()["card"]["marks"]
    assert "verworfen" not in _post(client, tok, nr, "reopen").json()["card"]["marks"]
    rows = [e for e in ks.events(a, nr) if e["action"] != "created"]
    mine = [e for e in rows if e["actor_label"] == "haupt"]
    assert mine and all(e["actor_kind"] == "agent" and e["actor_via"] == "owner_ops:livekit" for e in mine)
    assert not any(e["actor_kind"] == "owner" for e in rows)


def test_join_sets_owner_key_only_with_key(client, acc, minted):  # noqa: F811
    """Das Merkmal setzt nur der Server beim CLI-Join mit vhak_ des Raum-Kontos; Login und
    fremder Schlüssel nie (ow-Einladung: gleicher Zweig wie Login, owner_agent_account (d))."""
    a, h = acc
    _view, key = agent_keys.create(a, "werkbank")
    _b, _t = make_account("gast@example.com")
    _v2, foreign = agent_keys.create(_b, "fremd")
    q = f"/api/token?room={ROOM}&identity=op-1&invite=1&name=dev-2&ttl_seconds=86400"
    assert client.get(q, headers=_h(key)).status_code == 200
    assert minted["attributes"].get(ka.ATTR_OWNER_KEY) == ka.tag(a)
    assert minted["attributes"].get(ka.ATTR_OWNER_KID) == _view["id"]
    assert minted["ttl_seconds"] == ka.OWNER_KEY_TTL_S   # gedeckelt (sonst bis 86400)
    for headers in (h, _h(foreign), {}):
        minted.clear()
        assert client.get(q, headers=headers).status_code == 200
        assert ka.ATTR_OWNER_KEY not in minted["attributes"], headers
        assert ka.ATTR_OWNER_KID not in minted["attributes"], headers
        assert minted["ttl_seconds"] == 86400   # ohne Merkmal unverändert


# ----- alles andere: 403 --------------------------------------------------------------------

def test_bridge_with_key_no_owner_ops(client, acc, alone):  # noqa: F811
    """Bridge-Session (auch mit Schlüssel): Liste und Agenten-Befehle ja, Inhaber-Aktionen nie."""
    a, _h0 = acc
    tok = _own_session(client, a)
    c = _new(a)
    assert _nrs(client, tok, "open") == [c["nr"]]
    for op, body in OPS_ALL:
        assert _err(_post(client, tok, c["nr"], op, body)) == (403, "owner_only"), op
    assert ks.get_card(a, c["nr"])["marks"] == []


def test_lk_owner_without_key_no_owner_ops(client, acc, alone):  # noqa: F811
    """CLI-Token mit vh.owner_agent=1, aber ohne Schlüssel-Merkmal (ow-Einladung, Login)."""
    a, _h0 = acc
    c = _new(a)
    tok = _lk("own-1", "haupt", owner=True)
    for op, body in OPS_ALL:
        assert _err(_post(client, tok, c["nr"], op, body)) == (403, "owner_only"), op
    assert _post(client, _cli_key(), c["nr"], "discard").status_code == 200   # Positivkontrolle


def test_pump_token_no_owner_ops(client, acc, alone):  # noqa: F811
    a, _h0 = acc
    c = _new(a)
    pump = client.post("/api/helper/credential", headers=_h(_cli_key()), json={"label": "Mac"}).json()
    tok = pump["pump"]["token"]
    assert _nrs(client, tok, "open") == [c["nr"]]
    assert _err(_post(client, tok, c["nr"], "discard")) == (403, "owner_only")


def test_agent_key_outside_call_no_owner_ops(client, acc, alone):  # noqa: F811
    a, _h0 = acc
    _view, key = agent_keys.create(a, "werkbank")
    c = _new(a)
    for op, body in OPS_ALL:
        assert _err(_post(client, key, c["nr"], op, body)) == (403, "owner_only"), op


def test_owner_ops_need_owner_in_room(client, acc, sent, monkeypatch):  # noqa: F811
    a, _h0 = acc
    c = _new(a)
    monkeypatch.setattr(kanban_routes, "_participants", lambda room: [])   # Inhaber nicht im Raum
    assert _err(_post(client, _cli_key(), c["nr"], "discard")) == (403, "owner_only")
    assert "verworfen" not in ks.get_card(a, c["nr"])["marks"]


@pytest.mark.parametrize("guest", [
    _owner_part("gast-9", owner=False),                 # Gast-Mensch ohne vh.owner
    {"identity": "fremd-1", "attributes": {"vh.owner": "1", ka.ATTR_OWNER_ACCT: "x"}},   # anderes Konto
    {"identity": "sip-1", "kind": 3, "attributes": {}},  # Telefon-Teilnehmer zählt als Mensch
    # Mensch, der als Agent beitrat (invite=1, Legacy) bzw. Gast-Agent: vh.role=agent ohne Owner-Attribut
    {"identity": "host-tarn", "attributes": {"vh.role": "agent", "vh.transport": "cli"}},
    # Agent mit vh.owner_agent, aber Konto-Tag eines anderen Kontos
    {"identity": "agent-fremd", "attributes": {"vh.role": "agent", agent_keys.OWNER_ATTR: "1",
                                               ka.ATTR_OWNER_ACCT: "x"}},
])
def test_guest_human_present_blocks_owner_ops(client, acc, alone, monkeypatch, guest):  # noqa: F811
    """Review 06.11.: der Agent hört auch Gäste. Mensch außer dem Inhaber im Raum -> 403
    guest_present bei allen Inhaber-Aktionen; Agenten-Befehle gehen weiter."""
    a, _h0 = acc
    tok = _cli_key()
    c = _new(a)
    monkeypatch.setattr(kanban_routes, "_participants", lambda room: _parts(guest))
    for op, body in OPS_ALL:
        assert _err(_post(client, tok, c["nr"], op, body)) == (403, "guest_present"), op
    card = ks.get_card(a, c["nr"])
    assert card["marks"] == [] and card["title"] == c["title"]
    assert _nrs(client, tok, "open") == [c["nr"]]
    monkeypatch.setattr(kanban_routes, "_participants", lambda room: _parts())   # Positivkontrolle
    assert "verworfen" in _post(client, tok, c["nr"], "discard").json()["card"]["marks"]


def test_guest_bridge_agent_403_everything(client, acc, sent):  # noqa: F811
    """(c) Agent eines Gasts (Bridge ohne Schlüssel bzw. ow-Einladung): 403 bei allem."""
    a, _h0 = acc
    guest = _bridge_join(client, "gast")["session"]
    c = _new(a)
    assert _err(client.get("/api/cli/tasks", headers=_h(guest))) == (403, "not_owner_agent")
    for op, body in (("pick", {}), ("update", {"note": "x"}), ("done", {"proof": "x"}), ("release", {}),
                     *OPS_ALL):
        assert _err(_post(client, guest, c["nr"], op, body)) == (403, "not_owner_agent"), op
    card = ks.get_card(a, c["nr"])
    assert card["marks"] == [] and card["title"] == c["title"] and card["picked"] is None


def test_lk_guest_owner_ops_403(client, acc, alone):  # noqa: F811
    a, _h0 = acc
    c = _new(a)
    guest = _lk("gast-1", "dev-2", owner=False)
    for op, body in OPS_ALL:
        assert _err(_post(client, guest, c["nr"], op, body)) == (403, "not_owner_agent"), op


def test_other_account_bridge_owner_is_not_owner(client, acc, sent):  # noqa: F811
    a, _h0 = acc
    b, _t = make_account("fremd@example.com")
    _v, key = agent_keys.create(b, "fremd")
    tok = _bridge_join(client, "fremd", key)["session"]
    c = _new(a)
    assert _err(_post(client, tok, c["nr"], "discard")) == (403, "not_owner_agent")


def test_unknown_session(client, acc, sent):  # noqa: F811
    a, _h0 = acc
    c = _new(a)
    assert _err(_post(client, "x" * 40, c["nr"], "discard"))[0] == 404


def test_store_rights_owner_ops_only_with_flag():
    a = ks.Actor("agent", "dev-2", "dev-2", "cli", owner_agent=True)
    flag = ks.Actor("agent", "dev-2", "dev-2", "cli", owner_agent=True, owner_ops=True)
    helper = ks.Actor("helper", "h\nscout", "Scout", "relay", owner_agent=True, owner_ops=True)
    guest = ks.Actor("agent", "dev-2", "dev-2", "cli", owner_agent=False, owner_ops=True)
    card = {"assignee": None, "picked": None, "marks": [], "state": "beauftragt", "closed": None}
    for op in ("move", "assign", "reopen", "discard", "title"):
        assert ks.authorize(a, op, card).error == "owner_only", op
        assert ks.authorize(flag, op, card) is None, op
        assert ks.authorize(helper, op, card).error == "owner_only", op
        assert ks.authorize(guest, op, card).error == "not_owner_agent", op
        assert ks.authorize(ks.Actor("owner", "owner", "Inhaber"), op, card) is None, op
    for op in ("merge", "correct", "delete", "owner_cmd"):
        assert ks.authorize(flag, op, card) is not None, op   # bleibt Owner
    assert ks.actor({"kind": "agent", "key": "x", "owner_ops": True}).owner_ops is False   # nie aus Daten


def test_owner_ops_account_rate_bucket(client, acc, alone, monkeypatch):  # noqa: F811
    """Ratenlimit je Konto für Inhaber-Aktionen, unabhängig vom Label (Review 06.11.)."""
    a, _h0 = acc
    tok = _cli_key()
    c = _new(a)
    keys: list[str] = []
    real = style_routes._rate_ok
    monkeypatch.setattr(style_routes, "_rate_ok", lambda k, *r: keys.append(k) or real(k, *r))
    assert _post(client, tok, c["nr"], "title", {"title": "Neu."}).status_code == 200
    assert f"kanban-owner-ops:{a}" in keys
    monkeypatch.setattr(style_routes, "_rate_ok", lambda k, *r: not k.startswith("kanban-owner-ops:"))
    assert _err(_post(client, tok, c["nr"], "title", {"title": "Neu 2."})) == (429, "rate_limited")
    assert _nrs(client, tok, "open") == [c["nr"]]   # Agenten-Befehle hängen nicht an diesem Topf


def test_owner_ops_audit_log(client, acc, alone, caplog):  # noqa: F811
    a, _h0 = acc
    c = _new(a, title="Geheimer Titel bleibt aus dem Log.")
    caplog.set_level(logging.INFO, logger="agent.kanban.routes")
    assert _post(client, _cli_key(), c["nr"], "discard").status_code == 200
    assert "kanban discard" in caplog.text and "via=livekit owner_ops=True" in caplog.text
    assert "Geheimer" not in caplog.text
    assert ks.events(a, c["nr"])[-1]["actor_via"] == "owner_ops:livekit"


# ----- MCP: Liste und Agenten-Befehle, nie Inhaber-Aktionen -----------------------------------

def test_mcp_tasks_list_and_no_owner_ops(client, acc, alone):  # noqa: F811
    a, _h0 = acc
    tok = _own_session(client, a)
    guest = _bridge_join(client, "gast")["session"]
    me = ks.Actor("agent", "haupt", "haupt", "board", owner_agent=True)
    nr = ks.mirror(a, me, "doing", "Doku: Abschnitt Kanban ergänzen.")["nr"]
    st, res = _call("tasks", session=tok, scope="mine")
    assert st == "ok" and nr in [c["nr"] for c in _structured(res)["cards"]]
    for op in ("discard", "move", "title", "assign", "reopen"):
        assert _call("task", session=tok, nr=nr, op=op)[0] == "error", op   # gibt es über MCP nicht
    assert kanban_routes.OWNER_OPS   # Route kennt sie, MCP nicht
    st, res = _call("task", session=tok, nr=nr, op="update", note="Halb fertig.")
    assert st == "ok", res   # Positivkontrolle: Agenten-Befehl auf eigener Karte
    assert "verworfen" not in ks.get_card(a, nr)["marks"]
    assert _call("tasks", session=guest) == ("error", "403: not_owner_agent")
    assert _call("task", session=guest, nr=nr, op="update", note="x") == ("error", "403: not_owner_agent")


def test_owner_key_must_match_room_account_tag(client, acc, alone):  # noqa: F811
    """vh.owner_key ist der Konto-Tag; ein anderer Wert (alt "1", fremdes Konto) gilt nicht."""
    a, _h0 = acc
    c = _new(a)
    for bad in ("1", ka.tag("acc-fremd"), ""):
        assert _err(_post(client, _cli_key(key_tag=bad), c["nr"], "discard")) == (403, "owner_only"), bad
    assert _post(client, _cli_key(), c["nr"], "discard").status_code == 200   # Positivkontrolle


def test_revoked_key_stops_owner_ops_at_once(client, acc, alone):  # noqa: F811
    a, _h0 = acc
    c = _new(a)
    view, _key = agent_keys.create(a, "cli")
    tok = _cli_key(kid=view["id"])
    assert _post(client, tok, c["nr"], "title", {"title": "Vorher."}).status_code == 200
    assert agent_keys.delete(a, view["id"])
    assert _err(_post(client, tok, c["nr"], "discard")) == (403, "owner_only")
    assert _err(_post(client, _cli_key(kid="gibts-nicht"), c["nr"], "discard")) == (403, "owner_only")
    assert "verworfen" not in ks.get_card(a, c["nr"])["marks"]


def test_owner_ops_bucket_before_livekit(client, acc, alone, monkeypatch):  # noqa: F811
    """Ratenlimit je Konto greift VOR der Teilnehmerabfrage (kein LiveKit-Aufruf bei 429)."""
    a, _h0 = acc
    c = _new(a)
    tok = _cli_key()
    calls: list[str] = []
    monkeypatch.setattr(kanban_routes, "_participants", lambda room: calls.append(room) or _parts())
    monkeypatch.setattr(style_routes, "_rate_ok", lambda k, *r: not k.startswith("kanban-owner-ops:"))
    assert _err(_post(client, tok, c["nr"], "discard")) == (429, "rate_limited")
    assert calls == []


def test_bridge_join_meldet_ob_der_agent_eigener_oder_gast_ist(client, acc, alone):  # noqa: F811
    """Befund 08.12., erster echter Abnahme-Lauf: der Join gab owner_agent nie zurück; der Agent konnte nicht
    sehen, dass er für Delta als Gast galt, und der Prüfpunkt C2 war mit Standard True immer grün."""
    a, _h0 = acc
    _view, key = agent_keys.create(a, "Haupt")
    assert _bridge_join(client, "haupt", key)["owner_agent"] is True          # Schlüssel des Raum-Kontos
    _b, _t = make_account("gast-join@example.com")
    _v2, foreign = agent_keys.create(_b, "fremd")
    assert _bridge_join(client, "fremd", foreign)["owner_agent"] is False      # Schlüssel eines anderen Kontos
    assert _bridge_join(client, "ohne", None)["owner_agent"] is False          # ohne Schlüssel
