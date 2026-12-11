"""Geräte-Login (Produktentscheidung 09.11., Entscheidung Nr. 1 "Ja, beides", Karte XXXXXXXX (b)): der Rechner-
Schlüssel vhdv_ aus `voicehook-agent connect`/`login` gilt wie ein Agenten-Schlüssel des Kontos.
Join mit ihm = eigener Agent (signiert vh.owner_agent=1, vh.owner_kid=dev:<id>); fremdes Konto,
getrennter Rechner oder falscher Schlüssel = Gast. Kanban-REST außerhalb des Calls geht ebenso."""
from __future__ import annotations

from agent import agent_keys, logredact
from agent import device_store as ds
from agent import kanban_account as ka

from .billing_helpers import make_account
from .test_bridge import ROOM, _env, _h, client  # noqa: F401
from .test_device_caretaker import _dev, _pair  # noqa: F401
from .test_kanban_routes import _iso, _new, acc, minted, sent  # noqa: F401

Q = f"/api/token?room={ROOM}&identity=op-1&invite=1&name=dev-2"


def test_join_mit_geraet_des_raumkontos_ist_eigener_agent(client, acc, minted):  # noqa: F811
    a, h = acc
    tok = _pair(client, h, "devbox")
    assert client.get(Q, headers=_h(tok)).status_code == 200
    attrs = minted["attributes"]
    assert attrs.get(agent_keys.OWNER_ATTR) == "1"
    dev = ds.lookup(tok)
    assert attrs.get(ka.ATTR_OWNER_KID) == agent_keys.DEVICE_KID + dev["id"]
    assert attrs.get(ka.ATTR_OWNER_KEY) == ka.tag(a)
    assert agent_keys.key_alive(attrs[ka.ATTR_OWNER_KID], a)


def test_fremdes_getrenntes_oder_falsches_geraet_ist_gast(client, acc, minted):  # noqa: F811
    a, h = acc
    _b, bh = make_account("gast@example.com")
    foreign = _pair(client, {"X-Wallet-Token": bh}, "fremder Rechner")
    mine = _pair(client, h, "devbox")
    did = ds.lookup(mine)["id"]
    assert ds.revoke(a, did)
    for t in (foreign, mine, "vhdv_falsch"):
        minted.clear()
        assert client.get(Q, headers=_h(t)).status_code == 200
        assert agent_keys.OWNER_ATTR not in minted["attributes"], t
    assert not agent_keys.key_alive(agent_keys.DEVICE_KID + did, a)


def test_kanban_rest_mit_geraet_und_widerruf(client, acc):  # noqa: F811
    a, h = acc
    tok = _pair(client, h, "devbox")
    c = _new(a)
    r = client.get("/api/cli/tasks?scope=open", headers=_h(tok))
    assert r.status_code == 200, r.text
    assert [x["nr"] for x in r.json()["cards"]] == [c["nr"]]
    assert ds.revoke(a, ds.lookup(tok)["id"])
    assert ds.lookup(tok) is None and agent_keys.lookup(tok) is None   # Review #896 (2)
    assert agent_keys.owner_account(tok, ROOM) is None
    assert client.get("/api/cli/tasks", headers=_h(tok)).status_code == 401


def test_helfer_und_lookup():
    assert agent_keys.is_key("vhak_x") and agent_keys.is_key("vhdv_x")
    assert not agent_keys.is_key("vhx_x") and not agent_keys.is_key(None)
    assert agent_keys.lookup("vhdv_unbekannt") is None
    assert agent_keys.key_id("vhdv_unbekannt", "konto") is None


def test_geraete_schluessel_wird_im_log_geschwaerzt():
    line = "GET /api/cli/tasks Authorization vhdv_ABCdef123-_x und vhak_Q1w2"
    out = logredact.redact_query(line)
    assert "ABCdef123" not in out and "Q1w2" not in out


def test_bridge_join_mit_geraet(client, acc):  # noqa: F811
    from agent import bridge

    from .test_kanban_routes import _bridge_join

    a, h = acc
    tok = _pair(client, h, "devbox")
    _bridge_join(client, "haupt", tok)
    _bridge_join(client, "gast", "vhdv_falsch")
    flags = {s.identity: s.owner_agent for s in bridge.REGISTRY.sessions.values()}
    assert flags == {"haupt": True, "gast": False}
