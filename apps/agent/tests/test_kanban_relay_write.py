"""Kanban für Wächter und Helfer: Karte mit Wortlaut, Unterpunkt, Entscheidung verknüpfen,
Wächter-Sicht scope=all (Relay)."""

from __future__ import annotations

import pytest

from agent import agent_keys
from agent import kanban_store as ks

from .test_bridge import _env, client  # noqa: F401
from .test_kanban_routes import (  # noqa: F401
    _bridge_join,
    _dec,
    _err,
    _h,
    _iso,
    _new,
    _relay,
    acc,
    sent,
)

BASE = "/api/activity/relay/tasks"
W = "Bau mir bitte die Preisseite mit drei Stufen."


@pytest.fixture
def own(client, acc):  # noqa: F811
    a, _ = acc
    _v, key = agent_keys.create(a, "Haupt")
    return a, _h(_relay(client, _bridge_join(client, "haupt", key)))


def _post(client, hdr, path, **body):  # noqa: F811
    return client.post(BASE + path, headers=hdr, json={"from": "Wächter", **body})


def test_create_wording_orders_and_idempotent(client, own, sent):  # noqa: F811
    a, h = own
    r = _post(client, h, "", title="Preisseite", wording=W, assignee="Dev 2")
    assert r.status_code == 201, r.text
    c = r.json()["card"]
    assert r.json()["result"] == "created"
    assert c["source"]["wording"] == W and c["assignee"]["label"] == "Dev 2" and c["state"] == "beauftragt"
    assert len(c["orders"]) == 1 and c["orders"][0]["id"].startswith("a-") and len(c["orders"][0]["id"]) == 10
    assert c["orders"][0]["wording"] == W
    assert any(p[3] is not None or p[2].get("op") == "upsert" for p in sent)   # Push an die Call-Seite
    r2 = _post(client, h, "", title="anderer Titel", wording="  " + W.upper() + "  ")
    assert r2.status_code == 200 and r2.json()["result"] == "same" and r2.json()["card"]["nr"] == c["nr"]
    assert len(ks.list_cards(a, ks.Actor("owner", "owner"), "all")) == 1


def test_create_in_arbeit_and_limits(client, own):  # noqa: F811
    _a, h = own
    r = _post(client, h, "", title="X", wording=W, assignee="Dev 2", state="in_arbeit")
    c = r.json()["card"]
    assert c["state"] == "in_arbeit" and c["picked"]["by_label"] == "Dev 2"
    assert _err(_post(client, h, "", title="X", wording="y", state="in_arbeit")) == (422, "invalid_value")
    assert _err(_post(client, h, "", title="X", wording="y", state="beendet")) == (422, "invalid_value")
    assert _err(_post(client, h, "", title="X" * (ks.TEXT_MAX + 1), wording="y")) == (422, "invalid_value")
    assert _err(_post(client, h, "", title="X", wording=("Auftrag " * 400)[:ks.WORDING_MAX + 1])) == (422, "invalid_value")
    assert _err(_post(client, h, "", title="X")) == (400, "bad_request")
    # nie gekürzt: genau an der Grenze bleibt der Wortlaut vollständig
    ok = _post(client, h, "", title="Grenze", wording=("Auftrag " * 400)[:ks.WORDING_MAX]).json()["card"]
    assert len(ok["source"]["wording"]) == ks.WORDING_MAX


def test_subpoint_add_and_idempotent(client, own, sent):  # noqa: F811
    a, h = own
    nr = _post(client, h, "", title="Preisseite", wording=W).json()["card"]["nr"]
    r = _post(client, h, f"/{nr}/points", text="Stufen definieren", wording="Und die Stufen bitte monatlich.")
    assert r.status_code == 201 and r.json()["result"] == "point_added"
    c = r.json()["card"]
    assert [p["text"] for p in c["points"]] == ["Stufen definieren"] and len(c["orders"]) == 2
    r2 = _post(client, h, f"/{nr}/points", text="  stufen DEFINIEREN ", wording="Und die Stufen bitte monatlich.")
    assert r2.status_code == 200 and r2.json()["result"] == "same"
    assert len(r2.json()["card"]["points"]) == 1 and len(r2.json()["card"]["orders"]) == 2
    assert _err(_post(client, h, "/99/points", text="x")) == (404, "unknown_card")
    ks.transition(a, nr, {"type": "move", "state": "beendet"}, ks.Actor("owner", "owner"))
    assert _err(_post(client, h, f"/{nr}/points", text="neu")) == (409, "invalid_transition")


def test_link_decision_ok_404_409(client, own):  # noqa: F811
    a, h = own
    n1 = _post(client, h, "", title="Eins", wording="eins bitte").json()["card"]["nr"]
    n2 = _post(client, h, "", title="Zwei", wording="zwei bitte").json()["card"]["nr"]
    _dec(a, "d-1", None)
    r = _post(client, h, f"/{n1}/link", decision="d-1")
    assert r.status_code == 200 and r.json()["result"] == "linked"
    assert [d["id"] for d in r.json()["card"]["decisions"]] == ["d-1"]
    assert _post(client, h, f"/{n1}/link", decision="d-1").json()["result"] == "same"
    assert _err(_post(client, h, f"/{n2}/link", decision="d-1")) == (409, "already_linked")
    assert _err(_post(client, h, f"/{n1}/link", decision="d-nix")) == (404, "unknown_decision")
    assert _err(_post(client, h, "/99/link", decision="d-1")) == (404, "unknown_card")


def test_foreign_agent_403(client, acc):  # noqa: F811
    a, _ = acc
    guest = _h(_relay(client, _bridge_join(client, "gast")))
    n = _new(a)["nr"]
    _dec(a, "d-9", None)
    for path, body in (("", {"title": "X", "wording": "y"}), (f"/{n}/points", {"text": "x"}),
                       (f"/{n}/link", {"decision": "d-9"})):
        assert _err(_post(client, guest, path, **body)) == (403, "not_owner_agent"), path
    assert _err(client.get(BASE + "?scope=all&from=W", headers=guest)) == (403, "not_owner_agent")
    assert len(ks.list_cards(a, ks.Actor("owner", "owner"), "all")) == 1


def test_list_scope_all_for_watcher(client, own):  # noqa: F811
    a, h = own
    foreign = _new(a, {"key": "dev-3", "label": "Dev 3", "kind": "agent"})
    n = _post(client, h, "", title="Preisseite", wording=W, assignee="Dev 2").json()["card"]["nr"]
    _post(client, h, f"/{n}/points", text="Stufen")
    _dec(a, "d-5", None)
    _post(client, h, f"/{n}/link", decision="d-5")
    r = client.get(BASE + "?scope=all&from=Wächter", headers=h)
    assert r.status_code == 200
    cards = {c["nr"]: c for c in r.json()["cards"]}
    assert set(cards) == {foreign["nr"], n}
    c = cards[n]
    assert c["assignee"]["label"] == "Dev 2" and [p["text"] for p in c["points"]] == ["Stufen"]
    assert [o["id"][:2] for o in c["orders"]] == ["a-"] and [d["id"] for d in c["decisions"]] == ["d-5"]
    # mine bleibt wie bisher eng (Helfer sieht nur eigene)
    assert client.get(BASE + "?scope=mine&from=Wächter", headers=h).json()["cards"] == []


def test_mirror_open_with_card_nr_is_deterministic(acc):  # noqa: F811
    a, _ = acc
    ag = ks.Actor("agent", "dev-2", "Dev 2", "board", owner_agent=True)
    c = _new(a, {"key": "dev-2", "label": "Dev 2", "kind": "agent"}, title="Preisseite bauen")
    r = ks.mirror(a, ag, "open", "ganz anderer Text ohne Ähnlichkeit", card=c["nr"])
    assert r == {"result": "same", "nr": c["nr"]}
    other = _new(a, {"key": "dev-3", "label": "Dev 3", "kind": "agent"})
    assert ks.mirror(a, ag, "open", "irgendwas", card=other["nr"]) == {"result": "unassigned"}
    assert len(ks.list_cards(a, ks.Actor("owner", "owner"), "all")) == 2
