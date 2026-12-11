"""Doppelter Helfer (Produktentscheidung 20.10.2026): dieselbe Helfer-Session (gleiches `from` im selben
Call) meldete sich nach einem Deploy des Haupt-Agenten mit einem neuen Relay-Token anderen
Labels ("Helfer devbox: voicehook-dev", danach "Helfer laptop-01: voicehook-dev"). Server,
Delta und Seite schlüsselten Helfer nach "<Label>: <from>", daher zwei Karten. Jetzt: ein
Eintrag je `from`, der neueste gewinnt, die alte Karte fällt weg. Positivkontrolle: zwei
verschiedene Helfer bleiben zwei."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock

import pytest

from agent import lang as call_lang
from agent.boardcache import BoardCache
from agent.helpers import HelperFeed, helper_ident
from agent.relay import RelayAgent
from agent.tests.test_bridge import FakeRoom

from .test_activity_attribution import M, _three_ops


@pytest.fixture(autouse=True)
def _de(monkeypatch):  # noqa: ANN001, ANN202
    monkeypatch.setattr(call_lang, "_current", "de")
    monkeypatch.setenv("VOICEHOOK_SOLO_DEFAULT", "0")
    monkeypatch.setattr(FakeRoom, "metadata", "", raising=False)


def _line(t: str, label: str, frm: str, text: str) -> str:
    return f"{t} relay: Helfer {label}: {frm}: {text}"


def test_ident_ist_from_ohne_label():
    assert helper_ident("devbox: voicehook-dev") == helper_ident("laptop-01: voicehook-dev")
    assert helper_ident("devbox: Voicehook  Dev") == helper_ident("devbox: voicehook dev")
    assert helper_ident("devbox: A") != helper_ident("devbox: B")


def test_feed_gleiches_from_neues_label_ein_eintrag_neuester_gewinnt():
    t = [0.0]
    f = HelperFeed(lambda: t[0])
    f.note({"lines": [_line("10:00:00", "devbox", "voicehook-dev", "Tests laufen")]})
    t[0] = 5.0
    f.note({"lines": [_line("10:00:00", "devbox", "voicehook-dev", "Tests laufen"),
                      _line("10:00:05", "laptop-01", "voicehook-dev", "PR offen")]})
    ents = f.entries()
    assert [e["key"] for e in ents] == ["laptop-01: voicehook-dev"]
    assert ents[0]["lines"] == ["Tests laufen", "PR offen"]   # Verlauf zieht mit um
    assert f.lines("devbox: voicehook-dev") == ["Tests laufen", "PR offen"]


def test_feed_board_unter_altem_label_kein_zweiter_eintrag():
    t = [0.0]
    f = HelperFeed(lambda: t[0])
    f.touch("devbox: voicehook-dev", "op1")
    t[0] = 3.0
    f.note({"lines": [_line("10:00:03", "laptop-01", "voicehook-dev", "weiter")]})
    ents = f.entries({"devbox: voicehook-dev": {"doing": "Ring"}})
    assert len(ents) == 1
    assert ents[0]["key"] == "laptop-01: voicehook-dev" and ents[0]["board"] == {"doing": "Ring"}


def test_feed_positivkontrolle_zwei_helfer_bleiben_zwei():
    t = [0.0]
    f = HelperFeed(lambda: t[0])
    f.note({"lines": [_line("10:00:00", "devbox", "voicehook-dev", "PR 458 gemergt"),
                      _line("10:00:01", "devbox", "Produkt Review", "Tests gelaufen, 12 rot")]})
    assert sorted(e["key"] for e in f.entries()) == ["devbox: Produkt Review", "devbox: voicehook-dev"]


def _subs(c: BoardCache) -> list[str]:
    return [json.loads(p)["sub"] for t, p in c.replay() if t == "operator.status" and "sub" in json.loads(p)]


def test_boardcache_neues_label_ersetzt_alte_karte():
    c = BoardCache()
    c.note("operator.status", "op1", json.dumps({"sub": "devbox: voicehook-dev", "doing": "alt"}).encode())
    c.note("operator.status", "op2", json.dumps({"sub": "laptop-01: voicehook-dev", "doing": "neu"}).encode())
    assert _subs(c) == ["laptop-01: voicehook-dev"]


def test_boardcache_positivkontrolle_zwei_helfer():
    c = BoardCache()
    c.note("operator.status", "op1", json.dumps({"sub": "devbox: voicehook-dev", "doing": "x"}).encode())
    c.note("operator.status", "op1", json.dumps({"sub": "devbox: Produkt Review", "doing": "y"}).encode())
    assert sorted(_subs(c)) == ["devbox: Produkt Review", "devbox: voicehook-dev"]


def _pkt(obj: dict, op: str = M) -> object:
    from types import SimpleNamespace  # noqa: PLC0415

    return SimpleNamespace(data=json.dumps(obj).encode(), participant=SimpleNamespace(identity=op))


@pytest.mark.asyncio
async def test_delta_kennt_den_helfer_nur_einmal():
    agent = RelayAgent(instructions="x", speakers=None)
    agent.update_instructions = AsyncMock()
    h, clock, _s = await _three_ops(agent)
    await h.on_status(_pkt({"sub": "devbox: voicehook-dev", "doing": "Alter Stand"}))
    clock.t += 5
    await h.on_status(_pkt({"sub": "laptop-01: voicehook-dev", "doing": "Neuer Stand"}))
    instr = agent.update_instructions.await_args.args[0]
    assert instr.count("Helfer voicehook-dev") == 1
    assert "Neuer Stand" in instr and "Alter Stand" not in instr
    # Positivkontrolle: ein anderer Helfer kommt dazu, beide stehen da
    await h.on_status(_pkt({"sub": "devbox: Produkt Review", "doing": "Review"}))
    instr = agent.update_instructions.await_args.args[0]
    assert instr.count("Helfer voicehook-dev") == 1 and instr.count("Helfer Produkt Review") == 1
