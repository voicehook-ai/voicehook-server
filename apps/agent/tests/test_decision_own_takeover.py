"""Live 09.11.2026 (ember-orbit, Karte XXXXXXXX): Entscheidung #13 legte die Relay-Spiegelung des
Haupt-Agenten an (sender "devbox: [R] Bodo · Head …"). Bodos eigener Join wollte sie um 14:48:17
löschen und bekam 403, weil der Anleger (Relay-Identität) noch im Call war.

Fix (Bodo und Team 09.11.): Übernahme nur wenn BEIDES gilt: signierter eigener Agent des
Raumkontos mit vh.owner_kid (Anfragender und Anleger) UND gleicher Vorname wie die Helfer-Session
der Karte (addressing.first_name). Der Name allein reicht nie: Gast mit gleichem Namen bleibt 403.
Jede Übernahme schreibt eine Audit-Zeile mit Label und Schlüssel-Kennung."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from agent import agent_keys
from agent.decisions import DecisionError

from .test_decisions import _board, _hub, _rpc

BODO = "[R] 🛡️ Bodo · Head of Infrastructure & Security"
SENDER = "devbox: [R] 🛡️ Bodo · Head of Infrastructure"   # sender höchstens 64 Zeichen


def _own(*idents: str):
    kids = {i: f"kid-{i}" for i in idents}
    return lambda ident: kids.get(ident)


def _card(b):
    return b.apply("relay-main", "devbox", {"question": "Q?", "options": ["a", "b"], "sender": SENDER})[1]


def test_own_agent_same_name_may_delete_while_creator_present():
    b, _ = _board()
    out = _card(b)
    _it, res, dropped = b.apply("bodo-join", BODO, {"id": out["id"], "delete": True},
                                present=lambda _op: True, own_kid=_own("bodo-join", "relay-main"))
    assert res["deleted"] and dropped == [out["id"]]
    assert len(b.audit) == 1   # genau eine Zeile je Übernahme (Team 09.11.)
    row = b.audit[-1]
    assert (row["action"], row["n"], row["via"]) == ("takeover", out["number"], "kid-bodo-join")
    assert "Bodo" in row["speaker"]


def test_answered_card_hidden_by_own_agent_with_audit():
    """Genau der Live-Fall: #13 war schon per Klick beantwortet, Löschen = ausblenden."""
    b, _ = _board()
    out = _card(b)
    b.items[out["id"]].state = "decided"
    _it, res, _ = b.apply("bodo-join", BODO, {"id": out["id"], "delete": True},
                          present=lambda _op: True, own_kid=_own("bodo-join", "relay-main"))
    assert res["hidden"] is True
    assert [a["action"] for a in b.audit] == ["takeover"]


@pytest.mark.parametrize("own,agent,why", [
    (_own("relay-main"), BODO, "Gast mit gleichem Namen (nicht signiert)"),
    (_own("bodo-join"), BODO, "Anleger kein eigener Agent"),
    (_own("bodo-join", "relay-main"), "[R] ⚓ Ilka · Head of Product", "anderer Vorname"),
    (_own("bodo-join", "relay-main"), "Bru", "Teilwort"),
    (_own("bodo-join", "relay-main"), "devbox session", "Gattungswort"),
    (None, BODO, "kein Haken (fail-closed)"),
])
def test_takeover_refused(own, agent, why):
    b, _ = _board()
    out = _card(b)
    with pytest.raises(DecisionError) as e:
        b.apply("bodo-join", agent, {"id": out["id"], "delete": True}, present=lambda _op: True, own_kid=own)
    assert e.value.status == 403, why
    assert not b.audit


def test_relay_helper_with_same_name_stays_403():
    """Anfrage über das Relay (mit sender): nie über diesen Weg, auch nicht signiert."""
    b, _ = _board()
    out = _card(b)
    with pytest.raises(DecisionError):
        b.apply("other-relay", "devbox", {"id": out["id"], "delete": True,
                                         "sender": "qwp: [R] 🛡️ Bodo · Head of Security"},
                present=lambda _op: True, own_kid=_own("other-relay", "relay-main"))


def _agent(ident: str, name: str, *, owner: bool, kid: str | None = "k1"):
    attrs = {"vh.role": "agent", "vh.name": name}
    if owner:
        attrs["vh.owner_agent"] = "1"
        if kid:
            attrs["vh.owner_kid"] = kid
    return SimpleNamespace(identity=ident, name=name, attributes=attrs, kind=0)


def test_hub_guest_with_same_name_gets_403_owner_agent_ok(monkeypatch):
    async def go():
        main = _agent("relay-main", "devbox", owner=True)
        guest = _agent("guest-x", BODO, owner=False)
        nokid = _agent("nokid-x", BODO, owner=True, kid=None)
        bodo = _agent("bodo-join", BODO, owner=True, kid="kid-77")
        hub, _lp = _hub(main, guest, nokid, bodo)
        owners = {"relay-main", "nokid-x", "bodo-join"}
        hub.is_owner_agent = lambda ident: ident in owners
        hub.account_for = lambda: "acc-1"
        alive = {"k1", "kid-77"}
        monkeypatch.setattr(agent_keys, "key_alive", lambda kid, acc: acc == "acc-1" and kid in alive)
        made = await _rpc(hub, "relay-main", {"question": "Q?", "options": ["a", "b"], "sender": SENDER})
        for who in ("guest-x", "nokid-x"):
            res = await _rpc(hub, who, {"id": made["id"], "delete": True})
            assert (res["ok"], res["status"]) == (False, 403), who
        alive.discard("kid-77")   # widerrufener Schlüssel: sofort keine Übernahme mehr
        res = await _rpc(hub, "bodo-join", {"id": made["id"], "delete": True})
        assert (res["ok"], res["status"]) == (False, 403)
        alive.add("kid-77")
        res = await _rpc(hub, "bodo-join", {"id": made["id"], "delete": True})
        assert res["ok"] and res["deleted"]
        rows = [a for a in hub.board.audit if a["action"] == "takeover"]
        assert len(rows) == 1 and rows[0]["via"] == "kid-77"
    asyncio.run(go())


def test_update_by_own_agent_one_audit_row_and_owner_moves():
    """Ändern statt Löschen: eine Audit-Zeile, Antworten gehen ab jetzt an den Übernehmer."""
    b, _ = _board()
    out = _card(b)
    it, _res, _ = b.apply("bodo-join", BODO, {"id": out["id"], "question": "Neu?"},
                          present=lambda _op: True, own_kid=_own("bodo-join", "relay-main"))
    assert (it.question, it.op, it.sender) == ("Neu?", "bodo-join", None)
    assert [a["action"] for a in b.audit] == ["takeover"]
    # danach ist Bodo der Anleger: weitere Änderungen ohne Übernahme, keine weitere Zeile
    b.apply("bodo-join", BODO, {"id": out["id"], "question": "Neuer?"},
            present=lambda _op: True, own_kid=_own("bodo-join", "relay-main"))
    assert len(b.audit) == 1
