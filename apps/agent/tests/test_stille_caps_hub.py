"""Stille Caps (Produktentscheidung 10.11.2026: „Warum ist das System so ultraunflexibel und beschränkend?“, Karte
ZVdXqXNr): Der Knotenpunkt prüfte nur die LETZTE Zeile eines activity-Pakets. Frühere neue Zeilen
desselben Pakets kamen nie als Ansage an. Eine zweite Priorität binnen HUB_PRIO_GAP_S fiel ganz weg,
auch ohne Notice. Jetzt: alle neuen Zeilen (Erstpaket eines Absenders: nur die letzte, kein Rückstau),
und die zweite Priorität wird normal eingereiht."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from agent import claimcheck, relay, v5mode
from agent.tests.test_multi_operator import CL, _build


@pytest.fixture
def hub(monkeypatch):
    monkeypatch.setenv(relay.ENV_DELTA_HUB, "1")
    yield
    v5mode.set_active(False)


async def _setup(monkeypatch):
    v5mode.set_active(True)
    session, agent, room, h = _build()
    room.remote_participants = {CL: SimpleNamespace(identity=CL, attributes={"vh.owner_agent": "1"})}
    await h.on_agent_presence(True, "Claude", None, operators=[CL])
    replies: list[str] = []
    session.generate_reply = lambda instructions="", allow_interruptions=True, **k: replies.append(instructions)
    for k, v in (("takt_quiet_s", lambda: 0.0),):
        monkeypatch.setattr(relay, k, v)
    for k in ("HUB_PRIO_QUIET_S", "HUB_PRIO_AFTER_S", "HUB_GAP_S"):
        monkeypatch.setattr(relay, k, 0.0)
    monkeypatch.setattr(relay, "HUB_SPEAK_WINDOW_S", 60.0)

    async def send(lines):
        await h.on_activity(SimpleNamespace(topic="operator.activity", participant=SimpleNamespace(identity=CL),
                                            data=json.dumps({"lines": lines}).encode()))
        for _ in range(20):
            h.status_takt_tick()
            await asyncio.sleep(0.02)

    for _ in range(10):
        h.status_takt_tick()
        await asyncio.sleep(0.02)
    replies.clear()
    return replies, send


async def test_alle_neuen_zeilen_eines_pakets(hub, monkeypatch):
    replies, send = await _setup(monkeypatch)
    await send(["PR ist gemergt"])
    await send(["PR ist gemergt", "Deploy ist live", "Tests sind grün"])   # zwei neue Zeilen in einem Paket
    joined = " ".join(replies)
    assert "Deploy ist live" in joined and "Tests sind grün" in joined, replies


async def test_erstpaket_ohne_rueckstau(hub, monkeypatch):
    replies, send = await _setup(monkeypatch)
    await send(["PR ist gemergt", "Deploy ist live"])                    # erstes Paket: nur die letzte
    joined = " ".join(replies)
    assert "Deploy ist live" in joined and "PR ist gemergt" not in joined


async def test_zweite_prioritaet_wird_eingereiht_nicht_verworfen(hub, monkeypatch):
    replies, send = await _setup(monkeypatch)
    await send(["klemmt: Server antwortet nicht"])
    await send(["klemmt: Server antwortet nicht", "blocker: Datenbank voll"])
    assert any("Datenbank voll" in r for r in replies), replies


def test_belege_ohne_obergrenze():
    log = claimcheck.EvidenceLog()
    for i in range(1000):
        log.add("Milan", f"Schritt {i} erledigt", done=True)
    assert len(log._items) == 1000   # bei maxlen=300 fielen die ersten 700 still raus
    assert any(t == "Schritt 0 erledigt" for _a, t, _d in log._items)
