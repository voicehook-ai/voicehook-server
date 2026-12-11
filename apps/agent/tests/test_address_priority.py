"""Vorrang des Angesprochenen in der Sprech-Queue (relay.py, Produktentscheidung 10.10.2026): spricht der
Nutzer genau einen Agenten oder Delta an, antwortet der zuerst. Alte, nicht begonnene says der
anderen werden verworfen (Besitzer bekommt revise reason addressed_other), neue warten bis der
Angesprochene beginnt (längstens VH_ADDRESSED_HOLD_S). 2A: fragt ein Agent Delta, verweist Delta
einmal kurz an den Menschen."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from livekit.agents import StopResponse

from agent import lang
from agent.relay import ADDRESSED_OTHER, TOPIC_REVISE, TOPIC_SAY_STATUS, delta_asked_line
from agent.tests.test_multi_operator import CL, DS, _build, _drain, _finish_all, _pkt, _pub


def _part(identity: str, label: str | None = None, human_name: str | None = None):
    attrs = {"vh.role": "agent", "vh.name": label} if label else {}
    return SimpleNamespace(identity=identity, kind=0, attributes=attrs, name=human_name or identity)


def _world(**kw):
    session, agent, room, h = _build(**kw)
    room.remote_participants = {CL: _part(CL, "Claude"), DS: _part(DS, "DeepSeek"),
                                "gast-1": _part("gast-1", human_name="Inhaber")}
    return session, agent, room, h


async def test_addressed_agent_speaks_first_old_says_of_others_dropped():
    session, agent, room, h = _world()
    await h.on_say(_pkt(DS, {"text": "DeepSeek eins.", "seq": 1}))      # läuft schon
    await h.on_say(_pkt(DS, {"text": "DeepSeek zwei.", "seq": 2}))      # wartet
    await h.on_say(_pkt(CL, {"text": "Claude eins.", "seq": 1}))        # wartet
    a = agent.operator_address_turn("Claude, wie ist der Stand?")
    assert a["to"] == ["Claude"] and a["target"] == CL
    await h.on_say(_pkt(DS, {"text": "DeepSeek drei.", "seq": 3}))      # neu: wartet auf Claude
    await _drain()
    await _finish_all(session)
    assert session.said == ["DeepSeek eins.", "Claude eins.", "DeepSeek drei."]
    rev = [(p, d) for p, d in _pub(room, TOPIC_REVISE)]
    assert len(rev) == 1 and rev[0][1] == [DS]
    assert rev[0][0]["reason"] == ADDRESSED_OTHER and rev[0][0]["unspoken"] == ["DeepSeek zwei."]
    dropped = [p for p, _d in _pub(room, TOPIC_SAY_STATUS) if p["state"] == "dropped"]
    assert [(p["seq"], p["reason"]) for p in dropped] == [(2, ADDRESSED_OTHER)]


async def test_hold_ends_after_timeout_when_addressed_agent_stays_silent(monkeypatch):
    monkeypatch.setenv("VH_ADDRESSED_HOLD_S", "0.2")
    session, agent, room, h = _world()
    agent.operator_address_turn("Claude, schau mal bitte")
    await h.on_say(_pkt(DS, {"text": "DeepSeek wartet.", "seq": 1}))
    await _drain()
    assert session.said == []                                          # zurückgestellt
    await _finish_all(session)
    import asyncio
    await asyncio.sleep(0.3)
    await _finish_all(session)
    assert session.said == ["DeepSeek wartet."]                         # nach der Frist


async def test_delta_addressed_all_queued_dropped_and_delta_first():
    session, agent, room, h = _world()
    await h.on_say(_pkt(DS, {"text": "DeepSeek eins.", "seq": 1}))
    await h.on_say(_pkt(CL, {"text": "Claude eins.", "seq": 1}))     # wartet hinter DeepSeek
    a = agent.operator_address_turn("Data, keep me updated on the board and activity")
    assert a["delta"] and a["target"] == "delta"
    session.handles[0].finish()                                        # DeepSeek eins fertig
    await h.on_say(_pkt(CL, {"text": "Claude neu.", "seq": 2}))
    await _drain()
    assert "Claude neu." not in session.said                           # wartet auf Delta
    session.delta("speaking")                                          # Delta beginnt zu antworten
    session.delta("listening")
    await _finish_all(session)
    assert session.said[-1] == "Claude neu."
    assert [d for _p, d in _pub(room, TOPIC_REVISE)] == [[CL]]          # nur Claudes alte Aussage


async def test_without_address_queue_unchanged():
    session, agent, room, h = _world()
    await h.on_say(_pkt(DS, {"text": "D1.", "seq": 1}))
    await h.on_say(_pkt(CL, {"text": "C1.", "seq": 1}))
    a = agent.operator_address_turn("Wie ist der Stand von allem?")
    assert a["to"] == [] and a["target"] is None
    await _finish_all(session)
    assert session.said == ["D1.", "C1."] and _pub(room, TOPIC_REVISE) == []


async def test_two_agents_addressed_no_priority():
    session, agent, room, h = _world()
    a = agent.operator_address_turn("Claude und DeepSeek, bitte beide kurz")
    assert set(a["to"]) == {"Claude", "DeepSeek"} and a["target"] is None


async def test_agent_asks_delta_delta_refers_to_human_once():
    session, agent, room, h = _world()
    await h.on_say(_pkt(DS, {"text": "Delta, kannst du die Logs prüfen?", "seq": 1}))
    await _finish_all(session)
    await h.on_say(_pkt(DS, {"text": "Delta, und die Tests?", "seq": 2}))
    await _finish_all(session)
    lines = [t for t in session.said if t.startswith("Das beantwortet")]
    assert lines == ["Das beantwortet am besten Inhaber."]              # gedrosselt: einmal


def test_delta_asked_line_languages():
    lang.set_current("en")
    try:
        assert delta_asked_line("Inhaber") == "Inhaber can answer that best."
        assert delta_asked_line(None) == "The person in the call can answer that best."
    finally:
        lang.set_current("de")
    assert delta_asked_line(None) == "Das beantwortet am besten der Mensch im Call."


class _Msg:
    def __init__(self, text: str) -> None:
        self.text_content = text


async def test_turn_hook_delta_addressed_served_by_hook():
    session, agent, room, h = _world()
    seen = []
    agent.on_delta_addressed = lambda text: seen.append(text) or True
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(None, _Msg("Delta, Updates jede Minute"))
    assert seen == ["Delta, Updates jede Minute"]


async def test_turn_delta_addressed_answers_even_with_queue():
    session, agent, room, h = _world()
    agent.on_delta_addressed = lambda text: False
    await h.on_say(_pkt(DS, {"text": "DeepSeek redet.", "seq": 1}))
    await agent.on_user_turn_completed(None, _Msg("Delta, was ist hier los?"))  # keine StopResponse
    # seit 22.10.: auch ohne Anrede keine StopResponse; die Queue spielt zuerst, Delta wartet in
    # llm_node (_after_operator) und antwortet danach selbst
    await h.on_say(_pkt(DS, {"text": "DeepSeek zwei.", "seq": 2}))
    await agent.on_user_turn_completed(None, _Msg("Und was jetzt?"))


# ----- P0 10.10. (spark-signal-rapid-AL5Y): kein Dauer-Vorrang für einen stummen Delta ------

def _state(session, old: str, new: str) -> None:
    session.agent_state = new
    session.listeners["agent_state_changed"](SimpleNamespace(old_state=old, new_state=new))


async def test_repeated_delta_address_never_extends_window_says_go_out(monkeypatch):
    """Mensch spricht Delta 5x hintereinander an, Delta bleibt stumm (Wartesatz verworfen,
    Gemini leer): das Fenster endet ab der ERSTEN Anrede, danach wird gesprochen."""
    import asyncio

    from agent import relay as rl
    monkeypatch.setenv("VH_ADDRESSED_HOLD_S", "0.3")
    session, agent, room, h = _world()
    await h.on_say(_pkt(DS, {"text": "DeepSeek wartet.", "seq": 1}))
    session.handles[0].finish()
    agent.operator_address_turn("Delta, bist du noch da?")
    await h.on_say(_pkt(DS, {"text": "DeepSeek zwei.", "seq": 2}))
    for _ in range(4):                                                   # 4 weitere Anreden im Fenster
        await asyncio.sleep(0.06)
        a = agent.operator_address_turn("Delta, hallo?")
        assert a["target"] == "delta"                                    # gleiches Fenster
    await _drain()
    assert "DeepSeek zwei." not in session.said
    await asyncio.sleep(0.15)                                            # 0,3 s ab der ersten Anrede
    await _finish_all(session)
    assert "DeepSeek zwei." in session.said
    # danach Abkühlung: eine neue Anrede an Delta hält die says nicht wieder auf
    assert agent.operator_address_turn("Delta, und jetzt?")["target"] is None
    await h.on_say(_pkt(DS, {"text": "DeepSeek drei.", "seq": 3}))
    await _finish_all(session)
    assert session.said[-1] == "DeepSeek drei."
    assert rl.ADDRESS_COOLDOWN_S >= 10


async def test_delta_thinks_but_says_nothing_releases_and_fallback(monkeypatch):
    """Delta denkt und spricht danach nicht (alles verworfen bzw. leer): Fenster sofort frei,
    Ersatzsatz statt Stille, wartende says gehen raus."""
    import asyncio

    from agent import relay as rl
    monkeypatch.setattr(rl, "DELTA_SILENT_CHECK_S", 0.05)
    monkeypatch.setenv("VH_ADDRESSED_HOLD_S", "30")
    session, agent, room, h = _world()
    agent.operator_address_turn("Delta, bist du noch da?")
    await h.on_say(_pkt(DS, {"text": "DeepSeek wartet.", "seq": 1}))
    await _drain()
    assert session.said == []
    _state(session, "listening", "thinking")
    _state(session, "thinking", "listening")                            # nichts gesprochen
    await asyncio.sleep(0.1)
    await _finish_all(session)
    assert session.said[0] == rl.DELTA_HEARD and "DeepSeek wartet." in session.said


# ----- P0 10.10.: Agent hört nicht zu, Delta überbrückt ----------------------------------

async def _setup_listen(monkeypatch):
    from agent import relay as rl
    monkeypatch.setattr(rl, "NOT_LISTENING_S", 0.1)
    session, agent, room, h = _world()
    await h.on_agent_presence(True, "Claude", None, operators=[CL, DS])
    return session, agent, h


async def test_busy_agent_addressed_delta_bridges_once_per_phase(monkeypatch):
    import asyncio

    from agent.alive import busy_sentence
    session, agent, h = await _setup_listen(monkeypatch)
    await h.on_alive(_pkt(CL, {"alive": True, "idle_s": 30}))           # Claude steckt in Tools
    await h.on_alive(_pkt(DS, {"alive": True, "idle_s": 0}))            # DeepSeek wartet in next
    agent.operator_address_turn("Claude, wie weit bist du?")
    await asyncio.sleep(0.2)
    agent.operator_address_turn("Claude, hallo?")                       # gleiche Wartephase
    await asyncio.sleep(0.2)
    lines = [t for t in session.said if t == busy_sentence("Claude")]
    assert lines == ["Claude ist gerade beschäftigt. Ich habe es notiert, die Antwort kommt gleich."]
    await h.on_alive(_pkt(CL, {"alive": True, "idle_s": 0}))            # wieder in next: Phase vorbei
    await h.on_alive(_pkt(CL, {"alive": True, "idle_s": 30}))
    agent.operator_address_turn("Claude, und jetzt?")
    await asyncio.sleep(0.2)
    assert [t for t in session.said if t == busy_sentence("Claude")] == lines * 2


async def test_polling_or_answering_agent_no_bridge(monkeypatch):
    import asyncio

    from agent.alive import busy_sentence
    session, agent, h = await _setup_listen(monkeypatch)
    await h.on_alive(_pkt(DS, {"alive": True, "idle_s": 0}))
    agent.operator_address_turn("DeepSeek, kurz?")                      # hört zu
    await h.on_alive(_pkt(CL, {"alive": True, "idle_s": 30}))
    agent.operator_address_turn("Claude, Stand?")
    await h.on_say(_pkt(CL, {"text": "Bin gleich so weit.", "seq": 1}))  # antwortet selbst
    await asyncio.sleep(0.2)
    assert busy_sentence("DeepSeek") not in session.said and busy_sentence("Claude") not in session.said


async def test_unknown_alive_never_bridges(monkeypatch):
    import asyncio

    from agent.alive import busy_sentence
    session, agent, h = await _setup_listen(monkeypatch)                # kein Lebenszeichen
    agent.operator_address_turn("Claude, Stand?")
    await asyncio.sleep(0.2)
    assert busy_sentence("Claude") not in session.said


# ----- "arbeitet": Turn abgeholt, aber still (P0 10.10., 89WL) ---------------------------

async def _setup_working(monkeypatch):
    from agent import relay as rl
    monkeypatch.setattr(rl, "NOT_LISTENING_S", 0.1)
    monkeypatch.setattr(rl, "WORKING_ACK_S", 0.1)
    session, agent, room, h = _world()
    await h.on_agent_presence(True, "Claude", None, operators=[CL, DS])
    replies: list[str] = []
    session.generate_reply = lambda instructions="", allow_interruptions=True, **k: replies.append(instructions)
    return session, agent, room, h, replies


def _working_pubs(room) -> list[dict]:
    import json as _json

    from agent.alive import TOPIC_WORKING
    return [_json.loads(c.kwargs["payload"]) for c in room.local_participant.publish_data.call_args_list
            if c.kwargs.get("topic") == TOPIC_WORKING]


async def test_picked_up_but_silent_delta_says_working_and_chip(monkeypatch):
    import asyncio
    session, agent, room, h, _r = await _setup_working(monkeypatch)
    agent.delta_fresh_update = lambda op: None                          # nichts Frisches
    await h.on_alive(_pkt(CL, {"alive": True, "idle_s": 0}))            # Claude wartet in next
    agent.operator_address_turn("Claude, mach bitte den Deploy")
    await asyncio.sleep(0.2)
    assert session.said.count("Claude arbeitet dran.") == 1
    await h.on_say(_pkt(CL, {"text": "Deploy läuft.", "seq": 1}))
    await asyncio.sleep(0.05)
    assert _working_pubs(room) == [{"op": CL, "on": True}, {"op": CL, "on": False}]


async def test_picked_up_answer_within_ack_window_no_working(monkeypatch):
    import asyncio
    session, agent, room, h, _r = await _setup_working(monkeypatch)
    await h.on_alive(_pkt(CL, {"alive": True, "idle_s": 0}))
    agent.operator_address_turn("Claude, Stand?")
    await h.on_say(_pkt(CL, {"text": "Bin dran.", "seq": 1}))          # Quittung nach < 8 s
    await asyncio.sleep(0.2)
    assert "Claude arbeitet dran." not in session.said and _working_pubs(room) == []


async def test_working_prefers_fresh_update(monkeypatch):
    import asyncio
    session, agent, room, h, replies = await _setup_working(monkeypatch)
    agent.delta_fresh_update = lambda op: "[Status-Takt] Sag: Claude baut gerade den Fix."
    await h.on_alive(_pkt(CL, {"alive": True, "idle_s": 0}))
    agent.operator_address_turn("Claude, wie weit?")
    await asyncio.sleep(0.2)
    assert replies == ["[Status-Takt] Sag: Claude baut gerade den Fix."]
    assert "Claude arbeitet dran." not in session.said


async def test_wait_line_already_said_no_double_announcement(monkeypatch):
    import asyncio

    from agent.outfilter import WaitThrottle
    session, agent, room, h, _r = await _setup_working(monkeypatch)
    agent.delta_fresh_update = lambda op: None
    agent.wait_throttle = WaitThrottle()
    await h.on_alive(_pkt(CL, {"alive": True, "idle_s": 0}))
    agent.operator_address_turn("Claude, prüf das bitte")
    agent.wait_throttle.waited()                                        # Delta: "Moment, Claude schaut."
    await asyncio.sleep(0.2)
    assert "Claude arbeitet dran." not in session.said
    assert _working_pubs(room) == [{"op": CL, "on": True}]              # Chip trotzdem


# ----- "arbeitet dran" gedrosselt (Produktentscheidung 17.10.): Fragment-Turns ohne say -> ein Satz ------

async def test_fragment_turns_without_say_working_line_once(monkeypatch):
    import asyncio

    session, agent, room, h, _r = await _setup_working(monkeypatch)
    agent.delta_fresh_update = lambda op: None
    await h.on_alive(_pkt(CL, {"alive": True, "idle_s": 0}))
    for frag in ("Claude, schau mal", "Claude, in den Deploy", "Claude, und die Tests"):
        agent.operator_address_turn(frag)
        await asyncio.sleep(0.15)                                       # je Fragment ein Turn
    await asyncio.sleep(0.5)                                            # Zeit vergeht, aber kein say: gleiches Anliegen
    agent.operator_address_turn("Claude, noch was")
    await asyncio.sleep(0.2)
    assert session.said.count("Claude arbeitet dran.") == 1


async def test_fragment_turns_fresh_update_once(monkeypatch):
    import asyncio
    session, agent, room, h, replies = await _setup_working(monkeypatch)
    agent.delta_fresh_update = lambda op: "[Status-Takt] Sag: Claude baut gerade den Fix."
    await h.on_alive(_pkt(CL, {"alive": True, "idle_s": 0}))
    for frag in ("Claude, wie weit", "Claude, also beim Fix", "Claude, hallo?"):
        agent.operator_address_turn(frag)
        await asyncio.sleep(0.15)
    await asyncio.sleep(0.2)
    assert replies == ["[Status-Takt] Sag: Claude baut gerade den Fix."]


async def test_working_line_again_after_say_no_time_gap(monkeypatch):
    """Seit 23.10. keine 60-s-Sperre: nach einem eigenen say des Agenten (neues Anliegen) sofort
    wieder; ohne say nie zweimal (inhaltliche Regel)."""
    import asyncio

    session, agent, room, h, _r = await _setup_working(monkeypatch)
    agent.delta_fresh_update = lambda op: None
    await h.on_alive(_pkt(CL, {"alive": True, "idle_s": 0}))
    agent.operator_address_turn("Claude, mach den Deploy")
    await asyncio.sleep(0.2)
    assert session.said.count("Claude arbeitet dran.") == 1
    agent.operator_address_turn("Claude, und?")                         # gleiches Anliegen, kein say
    await asyncio.sleep(0.2)
    assert session.said.count("Claude arbeitet dran.") == 1
    await h.on_say(_pkt(CL, {"text": "Deploy läuft.", "seq": 1}))       # Agent spricht selbst
    await asyncio.sleep(0.05)
    for hd in session.handles:
        if not hd.done():
            hd.finish()
    await asyncio.sleep(0.05)
    agent.operator_address_turn("Claude, Stand?")                       # neues Anliegen, sofort
    await asyncio.sleep(0.2)
    assert session.said.count("Claude arbeitet dran.") == 2


async def test_working_line_throttle_per_operator(monkeypatch):
    import asyncio
    session, agent, room, h, _r = await _setup_working(monkeypatch)
    agent.delta_fresh_update = lambda op: None
    await h.on_alive(_pkt(CL, {"alive": True, "idle_s": 0}))
    await h.on_alive(_pkt(DS, {"alive": True, "idle_s": 0}))
    agent.operator_address_turn("Claude, prüf das")
    await asyncio.sleep(0.2)
    agent.operator_address_turn("DeepSeek, prüf du das andere")         # eigener Operator, eigene Sperre
    await asyncio.sleep(0.2)
    agent.operator_address_turn("Claude, noch ein Fragment")
    agent.operator_address_turn("DeepSeek, und noch eins")
    await asyncio.sleep(0.2)
    assert session.said.count("Claude arbeitet dran.") == 1
    assert session.said.count("DeepSeek arbeitet dran.") == 1


# ----- Satzende (Produktentscheidung 17.10.): Turn-Ende gibt den Operator-Turn frei, Quittung nach 2 s ----

async def test_turn_end_releases_operator_turn_before_address(monkeypatch):
    session, agent, room, h = _world()
    order: list[str] = []
    agent.operator_user_turn = lambda: order.append("ops")
    real = agent.operator_address_turn
    agent.operator_address_turn = lambda t: order.append("address") or real(t)
    with pytest.raises(StopResponse):   # Agent angesprochen: Delta schweigt (21.10.)
        await agent.on_user_turn_completed(None, _Msg("Claude, schau mal in den Deploy"))
    assert order == ["ops", "address"]
    agent.on_delta_addressed = lambda text: True                         # auch bei StopResponse-Turns
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(None, _Msg("Delta, Updates jede Minute"))
    assert order.count("ops") == 2


async def test_working_line_after_ack_window_not_not_listening(monkeypatch):
    """Quittung kommt WORKING_ACK_S nach dem Turn-Ende, nicht erst nach NOT_LISTENING_S."""
    import asyncio

    from agent import relay as rl
    session, agent, room, h, _r = await _setup_working(monkeypatch)
    monkeypatch.setattr(rl, "NOT_LISTENING_S", 5.0)
    agent.delta_fresh_update = lambda op: None
    await h.on_alive(_pkt(CL, {"alive": True, "idle_s": 0}))
    agent.operator_address_turn("Claude, schau mal in den Deploy und die Tests")
    await asyncio.sleep(0.25)
    assert session.said.count("Claude arbeitet dran.") == 1


async def test_working_line_waits_for_delta_and_skips_after_his_wait_line(monkeypatch):
    """Delta denkt/spricht noch, wenn die Quittung fällig ist: verschieben; sagt er dabei selbst
    einen Wartesatz, entfällt "arbeitet dran" (keine Doppelung)."""
    import asyncio

    from agent import relay as rl
    from agent.outfilter import WaitThrottle
    session, agent, room, h, _r = await _setup_working(monkeypatch)
    monkeypatch.setattr(rl, "WORKING_RECHECK_S", 0.05)
    agent.delta_fresh_update = lambda op: None
    agent.wait_throttle = WaitThrottle()
    await h.on_alive(_pkt(CL, {"alive": True, "idle_s": 0}))
    session.agent_state = "thinking"
    agent.operator_address_turn("Claude, prüf das bitte")
    await asyncio.sleep(0.3)
    assert "Claude arbeitet dran." not in session.said                  # Delta ist dran
    agent.wait_throttle.waited()                                        # "Moment, Claude schaut."
    session.agent_state = "listening"
    await asyncio.sleep(0.2)
    assert "Claude arbeitet dran." not in session.said


async def test_working_line_deferred_while_user_speaks_then_once(monkeypatch):
    import asyncio

    from agent import relay as rl
    session, agent, room, h, _r = await _setup_working(monkeypatch)
    monkeypatch.setattr(rl, "WORKING_RECHECK_S", 0.05)
    agent.delta_fresh_update = lambda op: None
    await h.on_alive(_pkt(CL, {"alive": True, "idle_s": 0}))
    session.user_state = "speaking"
    agent.operator_address_turn("Claude, schau mal")
    await asyncio.sleep(0.3)
    assert "Claude arbeitet dran." not in session.said                  # nie über laufende Rede
    session.user_state = "listening"
    await asyncio.sleep(0.2)
    assert session.said.count("Claude arbeitet dran.") == 1


async def test_working_line_gives_up_after_defer_max(monkeypatch):
    import asyncio

    from agent import relay as rl
    session, agent, room, h, _r = await _setup_working(monkeypatch)
    monkeypatch.setattr(rl, "WORKING_RECHECK_S", 0.05)
    monkeypatch.setattr(rl, "WORKING_DEFER_MAX_S", 0.2)
    agent.delta_fresh_update = lambda op: None
    await h.on_alive(_pkt(CL, {"alive": True, "idle_s": 0}))
    session.agent_state = "speaking"
    agent.operator_address_turn("Claude, schau mal")
    await asyncio.sleep(0.4)
    session.agent_state = "listening"
    await asyncio.sleep(0.2)
    assert "Claude arbeitet dran." not in session.said
