"""Live-Fund 22.10. (Raum orbit-prime-brisk-57DM): was ein Agent über die Bridge sagte, fehlte im
Transkript der anderen. Ursache im Code: bei Ton aus / weg (Handy-Tab im Hintergrund setzt
vh.away) beginnt keine say zu sprechen; die Mitschrift kommt aber nur aus Gesprochenem
(worker: conversation_item_added). Die say stand nur auf der Merkliste und wurde beim
Zurückkommen verworfen, sie war danach nirgends mehr sichtbar. Jetzt: Mitschrift-Zeile
role=operator mit op/speaker und unspoken:true."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from agent import lang as call_lang
from agent.relay import TOPIC_TRANSCRIPT
from agent.tests.test_silent_mode import BACK, SILENT, _pkt, _room_of, _sent
from agent.tests.test_status_takt import CL, _setup


@pytest.fixture(autouse=True)
def _de(monkeypatch):  # noqa: ANN001
    monkeypatch.setattr(call_lang, "_current", "de")


def _op_lines(room) -> list[dict]:  # noqa: ANN001
    return [m for m in _sent(room, TOPIC_TRANSCRIPT) if m.get("role") == "operator"]


@pytest.mark.asyncio
async def test_silent_say_still_lands_in_transcript_with_owner():
    agent, session, h, _clock = await _setup(mode=None)
    room = _room_of(h)
    room.remote_participants["user-x"] = SimpleNamespace(identity="user-x", name="Inhaber", attributes={})
    session.output = MagicMock()
    h.on_human_state(SILENT)
    n = len(session.said)
    await h.on_say(_pkt("Das Morgenbriefing ist fertig."))
    await asyncio.sleep(0.05)
    assert len(session.said) == n                       # weiterhin nicht gesprochen
    lines = _op_lines(room)
    assert lines, "say bei Ton aus fehlt im Transkript"
    m = lines[-1]
    assert m["text"] == "Das Morgenbriefing ist fertig." and m["op"] == CL
    assert m["speaker"] == "Claude" and m["unspoken"] is True and m["final"] is True
    h.on_human_state(BACK)
    await asyncio.sleep(0.05)
    assert len(_op_lines(room)) == len(lines)          # Rückkehr: keine Doppelzeile


@pytest.mark.asyncio
async def test_not_silent_no_extra_unspoken_line():
    agent, session, h, _clock = await _setup(mode=None)
    room = _room_of(h)
    await h.on_say(_pkt("Kurzer Stand."))
    await asyncio.sleep(0.05)
    assert not [m for m in _op_lines(room) if m.get("unspoken")]   # gesprochen: Worker schreibt mit


def test_bridge_peer_sees_unspoken_line_as_operator_line():
    """Andere Bridge-Agenten werten role=operator final wie eine gesprochene Operator-Zeile."""
    from agent import bridge

    payload = json.loads(json.dumps({"role": "operator", "text": "x", "op": CL, "unspoken": True,
                                     "final": True}))
    assert bridge._is_final(payload)
