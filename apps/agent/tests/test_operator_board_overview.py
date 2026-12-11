"""Überblick für den Haupt-Agenten (Produktentscheidung 21.10.2026, Router-Fund): der Haupt-Join (CLI 0.22.1
per WebRTC) sah weder die Boards noch die offenen Fragen seiner Helfer, `voicehook-agent board`
lieferte boards=[], open=[]. Der Worker kennt beides (role["subs"], decisions.Board); RPC_LIST
trägt jetzt zusätzlich `boards` (Helfer-Boards des Raums) und `recent` (zuletzt entschiedene
Fragen), Bridge GET /api/bridge/decisions und MCP `decisions` reichen das durch. Nur Agenten im
Raum, nie Gäste; ins Log nur Zahlen. Positivkontrolle: auf origin/main rot (kein `boards`,
kein `helper_boards`, kein `fit_listing`)."""

from __future__ import annotations

import asyncio
import json
import logging
from types import SimpleNamespace

from agent import decisions as dm

from .test_address_priority import _world
from .test_decisions import _PEERS, _hub, _rpc
from .test_multi_operator import CL, _drain, _pkt

HELPERS = [("Mac: Steuern", "Belege sortieren"), ("devbox: Lager-Box", "Update einspielen"),
           ("Mac: voicehook-dev", "Ring-Test")]


async def _list(hub, caller: str) -> dict:  # noqa: ANN001
    return json.loads(await hub.list_rpc(SimpleNamespace(caller_identity=caller, payload="{}")))


async def _three_helpers():
    _session, _agent, _room, h = _world()
    for sub, doing in HELPERS:
        await h.on_status(_pkt(CL, {"sub": sub, "doing": doing, "open": ["Pelikan"], "done": ["Reiher"],
                                    "state": "frage",
                                    "meta": {"doing": {"context": "Wir pruefen alles der Reihe nach. " * 30,
                                                       "faq": [{"q": "Warum?", "a": "Weil."}]}}}))
    await _drain()
    return h


async def test_worker_lists_every_helper_board_with_name_age_and_short_meta():
    h = await _three_helpers()
    rows = h.helper_boards()
    assert sorted(r["name"] for r in rows) == ["Lager-Box", "Steuern", "voicehook-dev"]
    by = {r["from"]: r for r in rows}
    st = by["Mac: Steuern"]
    assert st["doing"] == "Belege sortieren" and st["open"] == ["Pelikan"] and st["done"] == ["Reiher"]
    assert st["state"] == "frage" and isinstance(st["age_s"], int) and st["age_s"] >= 0
    meta = st["meta"][0]
    # 23.10. (Inhaber): Kontext für den Haupt-Agenten ungekürzt, die Paketgröße regelt fit_listing
    assert meta["kind"] == "doing" and len(meta["context"]) == 1019 and meta["faq"] == [{"q": "Warum?", "a": "Weil."}]


async def test_router_sees_three_helper_boards_and_questions_guest_gets_nothing(caplog):
    caplog.set_level(logging.DEBUG)
    h = await _three_helpers()
    hub, _lp = _hub(*_PEERS.values())
    hub.boards_for = h.helper_boards
    # Router claude-x pumpt drei Helfer-Fragen (Hub/Relay: sender) und stellt eine eigene
    for sub, _d in HELPERS:
        await _rpc(hub, "claude-x", {"question": f"Flamingo von {sub.split(': ')[1]}?", "sender": sub})
    own = await _rpc(hub, "claude-x", {"question": "Eigene Kranich-Frage?"})
    other = await _rpc(hub, "dev2-bridge", {"question": "Storch fertig?"})
    hub.board.decide(other["id"], "yes", None, "inhaber", "Inhaber", "click")
    out = await _list(hub, "claude-x")
    assert out["ok"] is True and out["count"] == 4
    assert [r.get("sender") for r in out["open"]] == [s for s, _d in HELPERS] + [None]
    assert [r["from"] for r in out["open"][:3]] == [f"Claude: {s}" for s, _d in HELPERS]
    mine = next(r for r in out["open"] if r["id"] == own["id"])
    assert mine["mine"] is True and mine["state"] == "open" and isinstance(mine["age_s"], int)
    assert sorted(b["name"] for b in out["boards"]) == ["Lager-Box", "Steuern", "voicehook-dev"]
    rec = out["recent"]
    assert [r["id"] for r in rec] == [other["id"]] and rec[0]["state"] == "decided"
    assert rec[0]["verdict"] == "yes" and rec[0]["by"] == "Inhaber" and rec[0]["decided_age_s"] >= 0
    # Positivkontrolle: Gast nie, unbekannte Identität (fremder Raum) nie
    guest = await _list(hub, "inhaber")
    assert guest["status"] == 403 and "boards" not in guest and "open" not in guest
    stranger = await _list(hub, "fremd-raum-agent")
    assert stranger["status"] == 425 and "boards" not in stranger
    text = caplog.text + " ".join(str(r.args) for r in caplog.records)
    assert "boards=3" in text or ("boards=%d" in text and "3" in text)
    for s in ("Flamingo", "Kranich", "Storch", "Belege", "Pelikan", "Reiher", "Steuern"):
        assert s not in text


async def test_list_without_boards_source_still_lists_questions():
    hub, _lp = _hub(*_PEERS.values())
    await _rpc(hub, "claude-x", {"question": "Kurz?"})

    def boom() -> list:
        raise RuntimeError("x")
    hub.boards_for = boom
    out = await _list(hub, "claude-x")
    assert out["count"] == 1 and out["boards"] == [] and out["recent"] == []


def test_fit_listing_stays_under_rpc_limit_and_keeps_open_questions():
    big = {"ok": True, "count": 3,
           "open": [{"id": str(i), "question": "q", "context": "c" * 1500} for i in range(3)],
           "recent": [{"id": f"r{i}", "context": "c" * 1500} for i in range(15)],
           "boards": [{"from": f"Mac: H{i}", "doing": "d" * 200,
                       "meta": [{"kind": "doing", "item": "d", "context": "m" * 300}]} for i in range(20)]}
    out = dm.fit_listing(big, limit=6000)
    assert len(json.dumps(out).encode()) <= 6000
    assert len(out["open"]) == 3 and "truncated" not in out
    small = {"ok": True, "open": [{"id": "1", "context": "kurz"}], "recent": [], "boards": []}
    assert dm.fit_listing(json.loads(json.dumps(small))) == small


def test_bridge_route_passes_boards_and_recent(monkeypatch):
    from agent import bridge_routes  # noqa: PLC0415

    class S:
        room_name = "r"

        def touch(self) -> None:
            pass

        async def open_decisions(self) -> dict:
            return {"ok": True, "open": [], "count": 0, "recent": [{"id": "a"}],
                    "boards": [{"from": "Mac: A", "name": "A"}]}
    monkeypatch.setattr(bridge_routes, "_live", lambda s: None)
    out = asyncio.run(bridge_routes.bridge_decisions(S()))
    assert out == {"ok": True, "open": [], "count": 0, "recent": [{"id": "a"}],
                   "boards": [{"from": "Mac: A", "name": "A"}]}
