"""Folge zu #572 (Produktentscheidung 21.10.2026): Helfer-Anrede auch im Live-Modus und kurze Bestätigung.

1) Live: "Steuern, schick mir die Belege" (Helfer Steuern aktiv) bricht Geminis eigene Antwort
   auf GENAU diesen Turn ab (schon am Zwischentranskript), nie eine Operator-say oder eine
   Antwort auf einen früheren Turn. Zwei Treffer: fester Satz "Meinst du A oder B?" (Ansage).
2) Normal und Live: kurze, wechselnde Bestätigung nur mit dem Helfer-Namen ("Geht an Steuern."),
   je Helfer gedrosselt (20 s), Solo neutral (keine Ich-Form).
Positivkontrolle: Satz ohne Helfer-Namen unverändert (Gemini antwortet, nichts gesagt).
Auf der Basis (#572) rot: Live sagte nichts und brach nichts ab, Normal bestätigte nicht.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from livekit.agents import StopResponse

from agent import lang as call_lang
from agent import solo as solo_mode
from agent.addressing import HELPER_ACK_SOLO_DE, HelperAck, helper_ack_line, helper_addressed

from .test_address_priority import _Msg, _world
from .test_multi_operator import CL, _drain, _pkt
from .test_say_queue import FakeHandle

H = ["Steuern", "Lager-Box"]


@pytest.fixture(autouse=True)
def _de():
    call_lang.set_current("de")
    solo_mode.reset()
    yield
    solo_mode.reset()
    call_lang.set_current("de")


async def _helpers_world(live: bool = False):
    session, agent, room, h = _world(live=live)
    for sub in ("Mac: Steuern", "devbox: Lager-Box"):
        await h.on_status(_pkt(CL, {"sub": sub, "doing": "arbeitet", "open": [], "done": []}))
    await _drain()
    return session, agent, room, h


def _tr(text: str, final: bool, item: str = "GI_1") -> SimpleNamespace:
    return SimpleNamespace(transcript=text, is_final=final, item_id=item)


def _gemini_reply(session) -> FakeHandle:  # noqa: ANN001
    """Vom Server angestoßene Gemini-Antwort (speech_created, user_initiated False)."""
    g = FakeHandle("Gemini antwortet selbst")
    session.listeners["speech_created"](SimpleNamespace(user_initiated=False, speech_handle=g))
    return g


# ---- Regel: Zwischentranskript nur mit sicherer Anrede ------------------------------ #
@pytest.mark.parametrize("text,want", [
    ("Steuern, schick", {"to": ["Steuern"]}),
    ("Hey Lager-Box mach", {"to": ["Lager-Box"]}),
    ("Steuern", {}),                       # kann noch "Steuern sind fällig" werden
    ("Also Steuern sind", {}),
    ("Ich zahle Steuern", {}),
    ("das prüfen, Steuern", {}),           # Vokativ am Ende erst am finalen Satz
])
def test_partial_rule(text, want):
    assert helper_addressed(text, H, ["Claude"], partial=True) == want


# ---- Bestätigung: Name, Wechsel, Drossel, Solo ------------------------------------- #
def test_ack_varies_throttles_per_helper_and_solo_is_neutral():
    ack = HelperAck(gap_s=20.0)
    a = ack.take("Steuern", 0.0)
    assert a == "Geht an Steuern."
    assert ack.take("steuern", 5.0) is None                 # gleicher Helfer < 20 s: still
    b = ack.take("Lager-Box", 6.0)
    assert b == "Gebe ich an Lager-Box weiter."             # anderer Helfer, anderer Satz
    c = ack.take("Steuern", 21.0)
    assert c is not None and "Steuern" in c and c != a       # nach 20 s wieder, gewechselt
    solo = [helper_ack_line("Steuern", i, solo=True) for i in range(len(HELPER_ACK_SOLO_DE))]
    assert all("ich" not in s.lower().split() for s in solo)
    assert helper_ack_line("Steuern", en=True) == "Going to Steuern."


async def test_normal_acks_with_name_and_throttles():
    session, agent, _room, _h = await _helpers_world()
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(None, _Msg("Steuern, schick mir die Belege"))
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(None, _Msg("Steuern, und die von Oktober"))
    await _drain()
    assert session.said == ["Geht an Steuern."]                # zweiter Satz in 20 s: gedrosselt
    assert all("Belege" not in s and "Oktober" not in s for s in session.said)


async def test_normal_solo_ack_neutral():
    solo_mode.set_current(True)
    solo_mode.set_present(True)
    session, agent, _room, _h = await _helpers_world()
    agent.operator_address_turn("Steuern, schick mir die Belege")
    agent.operator_address_turn("Lager-Box, mach das Update")
    await _drain()
    assert session.said == ["Geht an Steuern.", "Lager-Box bekommt das."]


async def test_normal_without_helper_name_unchanged():
    session, agent, _room, _h = await _helpers_world()
    a = agent.operator_address_turn("Schick mir die Belege")
    await _drain()
    assert "helper" not in a and session.said == []


# ---- Live: Gemini antwortet nicht selbst ------------------------------------------- #
async def test_live_helper_cuts_gemini_reply_of_this_turn_and_acks():
    session, _agent, _room, h = await _helpers_world(live=True)
    g = _gemini_reply(session)                                 # Generation zu diesem Turn
    h.on_user_transcript(_tr("Steuern, schick", False))
    assert g.interrupted is True                               # schon am Zwischentranskript
    h.on_user_transcript(_tr("Steuern, schick mir die Belege", True))
    await _drain()
    assert len(session.said) == 1 and "Geht an Steuern." in session.said[0]
    assert "Belege" not in session.said[0]


async def test_live_never_cuts_operator_say_or_older_reply():
    session, _agent, _room, h = await _helpers_world(live=True)
    old = _gemini_reply(session)                               # Antwort auf den vorigen Turn
    h.on_user_transcript(_tr("Wie spät ist es?", True, "GI_0"))   # voriger Turn zu
    assert old.interrupted is False                            # Positivkontrolle: ohne Namen bleibt sie
    op = session.say("Claude sagt etwas.")                    # Operator-Ausgabe (user_initiated)
    session.listeners["speech_created"](SimpleNamespace(user_initiated=True, speech_handle=op))
    g = _gemini_reply(session)
    h.on_user_transcript(_tr("Steuern, schick mir die Belege", True))
    await _drain()
    assert g.interrupted is True
    assert old.interrupted is False and op.interrupted is False


async def test_live_ambiguous_asks_fixed_sentence():
    session, _agent, _room, h = await _helpers_world(live=True)
    g = _gemini_reply(session)
    h.on_user_transcript(_tr("Steuern! Lager-Box, ihr beide", True))
    await _drain()
    assert g.interrupted is True
    assert len(session.said) == 1 and "Meinst du Steuern oder Lager-Box?" in session.said[0]


async def test_live_without_helper_name_unchanged():
    session, _agent, _room, h = await _helpers_world(live=True)
    g = _gemini_reply(session)
    h.on_user_transcript(_tr("Schick mir die", False))
    h.on_user_transcript(_tr("Schick mir die Belege", True))
    await _drain()
    assert g.interrupted is False and session.said == []
