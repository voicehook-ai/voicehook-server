"""Stille Caps (Produktentscheidung 10.11., Karte XXXXXXXX Paket 2): Was der Ausgabefilter verwirft, bekommt der Besitzer
mit Grund zu sehen (delta.filtered), nie Gäste; ein Prompt-Leak nur mit Grund, nie mit Text."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from agent import relay
from agent.outfilter import SpeechFilter


def test_filter_meldet_verworfene_saetze_mit_grund():
    got = []
    f = SpeechFilter(allow_wait=lambda: False, on_wait=lambda: None, on_content=lambda: None,
                     repeats=lambda s: "Datenbank" in s, on_drop=lambda why, core: got.append((why, core)))
    f.feed("Milan trägt die Daten in die Datenbank ein. Neu ist die Bonago-Liste. ")
    f.flush()
    assert got and got[0][1].startswith("Milan trägt die Daten") and got[0][0]


async def test_relay_sendet_nur_an_signierten_owner():
    """Review #924: Empfänger nur über Hub._signed_owner (vh.owner + Kontotag + Mensch); ohne Haken niemand."""
    from agent.tests.test_status_takt import Clock, TaktSession

    room = MagicMock()
    room.local_participant.publish_data = AsyncMock()
    room.remote_participants = {
        "oli": SimpleNamespace(identity="oli", attributes={"vh.owner": "1"}),
        "alt": SimpleNamespace(identity="alt", attributes={"vh.owner": "1"}),   # Owner mit falschem Kontotag
        "gast": SimpleNamespace(identity="gast", attributes={}),
    }
    agent = relay.RelayAgent(instructions="x", speakers=None)
    agent.update_instructions = AsyncMock()
    relay.build_relay_handlers(TaktSession(), agent, room=room, say_quiet=0.01, hold_s=30, clock=Clock())
    agent.on_filtered("dedupe", "Milan trägt die Daten ein.")          # ohne signed_owner: niemand
    await asyncio.sleep(0.01)
    assert not [c for c in room.local_participant.publish_data.call_args_list
                if c.kwargs.get("topic") == relay.TOPIC_DELTA_FILTERED]
    agent.signed_owner = lambda ident: ident == "oli"                    # Hub entscheidet (Kontotag)
    agent.on_filtered("dedupe", "Milan trägt die Daten ein.")
    agent.on_filtered("leak", "GEHEIMER PROMPTTEXT")
    agent.on_filtered("leak_rest", "3")
    await asyncio.sleep(0.01)
    calls = [c for c in room.local_participant.publish_data.call_args_list
             if c.kwargs.get("topic") == relay.TOPIC_DELTA_FILTERED]
    assert len(calls) == 3 and all(c.kwargs["destination_identities"] == ["oli"] for c in calls)
    bodies = [json.loads(c.kwargs["payload"]) for c in calls]
    assert bodies[0]["reason"] == "dedupe" and bodies[0]["text"] == "Milan trägt die Daten ein."
    assert bodies[1]["reason"] == "leak" and bodies[1]["text"] == ""
    assert bodies[2] == {**bodies[2], "reason": "leak_rest", "text": "", "count": 3}


def test_handgriff_gekuerzt_und_partial_werden_gemeldet():
    """Review #924: Kürzungen nie still, mit Grund an on_drop."""
    from agent.outfilter import SpeechFilter

    got = []
    f = SpeechFilter(allow_wait=lambda: False, on_wait=lambda: None, on_content=lambda: None,
                     on_drop=lambda why, core: got.append(why))
    f._report("handgriff_cut", "x")
    f._report("partial", "y")
    assert got == ["handgriff_cut", "partial"]
