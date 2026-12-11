"""Abgebrochene says nie als Satzfragment zurück (Inhaber, Live 20.10.2026).

Live-Beleg: "Noch kurz von vorhin: ihre offenen Einträge und Entscheidungen jetzt in ganzen
Sätzen um, ..." (#539 hat Merkliste und Requeue auf Satzanfang gestellt). Die restlichen Wege,
auf denen ein Rest den Call verlässt, gingen noch ab der Schnittstelle: operator.revise nach
interrupt/overwrite (der Agent soll den Rest neu senden und bekam das Fragment) und nach dem
Nutzer-Stopp. Soll: immer ab dem Anfang des abgebrochenen Satzes.
"""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

import pytest
from livekit.agents import StopResponse

from agent import lang as call_lang
from agent.relay import TOPIC_REVISE
from agent.tests.test_relay import (
    TOPIC_INTERRUPT,
    TOPIC_SAY,
    _fake_agent,
    _handle,
    _published,
    _room,
    _session_with_handles,
)
from agent.tests.test_relay import _pkt as _rpkt
from agent.tests.test_say_queue import QUIET
from agent.tests.test_user_stop import _build, _msg, _pkt, _pub

INHABER = ("Alle Sessions formulieren ihre offenen Einträge und Entscheidungen jetzt in ganzen "
          "Sätzen um, mit Produkt, was und wozu.")
FRAGMENT = "ihre offenen Einträge und Entscheidungen jetzt in ganzen Sätzen um, mit Produkt, was und wozu."


@pytest.fixture(autouse=True)
def _de(monkeypatch):  # noqa: ANN001, ANN202
    monkeypatch.setattr(call_lang, "_current", "de")


async def _drain() -> None:
    for _ in range(5):
        await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_revise_after_interrupt_starts_at_sentence() -> None:
    room = _room()
    a = _handle(spoken="Der Fix ist gebaut. Alle Sessions formulieren")
    session = _session_with_handles(a)
    h = _build_relay(session, room)
    await h.on_say(_rpkt(TOPIC_SAY, {"text": "Der Fix ist gebaut. " + INHABER, "seq": 1}))
    await h.on_interrupt(_rpkt(TOPIC_INTERRUPT, {}))
    await _drain()
    rev = _published(room, TOPIC_REVISE)
    assert rev and rev[-1]["unspoken"] == [INHABER]
    assert FRAGMENT not in rev[-1]["unspoken"]


@pytest.mark.asyncio
async def test_revise_after_interrupt_keeps_finished_sentence_out() -> None:   # Positivkontrolle
    room = _room()
    a = _handle(spoken="Der Fix ist gebaut.")
    session = _session_with_handles(a)
    h = _build_relay(session, room)
    await h.on_say(_rpkt(TOPIC_SAY, {"text": "Der Fix ist gebaut. " + INHABER, "seq": 1}))
    await h.on_interrupt(_rpkt(TOPIC_INTERRUPT, {}))
    await _drain()
    assert _published(room, TOPIC_REVISE)[-1]["unspoken"] == [INHABER]   # gesagter Satz nicht doppelt


@pytest.mark.asyncio
async def test_user_stop_revise_starts_at_sentence() -> None:
    session, agent, room, h = _build()
    await h.on_say(_pkt("claude-1", {"text": INHABER, "seq": 1}))
    session.handles[0].cut_at = "Alle Sessions formulieren"
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(MagicMock(), new_message=_msg("Erledigt."))
    await asyncio.sleep(QUIET * 4)
    await _drain()
    rev = _pub(room, TOPIC_REVISE)
    assert rev and rev[0][0]["unspoken"] == [INHABER]


def _build_relay(session, room):  # noqa: ANN001, ANN202
    from agent.relay import build_relay_handlers  # noqa: PLC0415

    return build_relay_handlers(session, _fake_agent(), room=room)
