"""Server-Ansagen "X ist jetzt im Call." / "X hat den Call verlassen." (Knotenpunkt, Produktentscheidung 06.11.) wurden vom
eigenen Ausgabefilter verworfen: zweiter Abnahme-Lauf 08.12., 02:14:58 UTC, "[announce] neu quelle=ext", danach
"claim verworfen: len=38" und "antwort ganz verworfen". Der Beleg ist das Ereignis selbst."""

from __future__ import annotations

import asyncio

import pytest

from agent import relay, v5mode
from agent.tests.test_multi_operator import CL, _build

IM_CALL = "Claude ist jetzt im Call."
WEG = "Claude hat den Call verlassen."


@pytest.fixture
def hub(monkeypatch):  # noqa: ANN001
    monkeypatch.setenv(relay.ENV_DELTA_HUB, "1")
    monkeypatch.setattr(relay, "takt_quiet_s", lambda: 0.0)
    v5mode.set_active(True)
    yield
    v5mode.set_active(False)


async def _ticks(h) -> None:  # noqa: ANN001
    for _ in range(10):
        h.status_takt_tick()
        await asyncio.sleep(0.02)


async def _mit_board(agent, h):  # noqa: ANN001, ANN202
    """Der Agent hat schon etwas gemeldet: erst dann kennt die Beleg-Sammlung seinen Namen, und die Regel
    "Arbeitsstand Dritter" greift (wie im Abnahme-Lauf)."""
    agent.claim_evidence.add_board("Claude", {"doing": "Kanban prüfen", "open": [], "done": ["Start"]})


async def _raum():  # noqa: ANN202
    session, agent, _room, h = _build()
    session.generate_reply = lambda instructions="", allow_interruptions=True, **k: None
    await h.on_agent_presence(True, "Claude", None, operators=[CL])
    await _mit_board(agent, h)
    await _ticks(h)
    return agent, h


@pytest.mark.asyncio
async def test_abschied_wird_nach_dem_ereignis_nicht_mehr_verworfen(hub):
    """Vorher: "unbacked", ersetzt durch "Einen Stand von Claude habe ich noch nicht."."""
    agent, h = await _raum()
    await h.on_agent_presence(False, None, None, operators=[])
    await _ticks(h)
    assert agent._claim_check(WEG) == (WEG, "ok")


@pytest.mark.asyncio
async def test_erfundener_abschied_ohne_ereignis_bleibt_ersetzt(hub):
    """Gegenprobe (Ilka): der Agent ist im Call, niemand ist gegangen. Sagt Delta den Satz von sich aus, wird er
    weiter ersetzt, auch direkt nach der Beitritts-Ansage."""
    agent, _h = await _raum()
    text, art = agent._claim_check(WEG)
    assert art == "unbacked" and WEG not in text


@pytest.mark.asyncio
async def test_beitritt_ging_und_geht_durch(hub):
    agent, _h = await _raum()
    assert agent._claim_check(IM_CALL) == (IM_CALL, "ok")


@pytest.mark.asyncio
async def test_abschied_belegt_nichts_anderes(hub):
    agent, h = await _raum()
    await h.on_agent_presence(False, None, None, operators=[])
    await _ticks(h)
    for s in ("Claude hat den Deploy abgeschlossen.", "Claude hat aufgelegt.", "Der Export ist korrigiert."):
        text, art = agent._claim_check(s)
        assert art == "unbacked" and s not in text, (s, art, text)


@pytest.mark.asyncio
async def test_beleg_erst_wenn_die_ansage_drankommt(hub):
    """Der Beleg wird beim Sprechen eingetragen, nicht beim Einreihen."""
    agent, h = await _raum()
    await h.on_agent_presence(False, None, None, operators=[])
    assert agent._claim_check(WEG)[1] == "unbacked"
    await _ticks(h)
    assert agent._claim_check(WEG)[1] == "ok"
