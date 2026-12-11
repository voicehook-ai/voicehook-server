"""Telefon-Bein mit Delta (Live 27.10.2026, call_me, Raum bold-pulse-onyx-YD5F).

Befund: Telefon klingelte, Stimme da, aber (1) die message wurde nie gesprochen, (2) "hörst du
mich?" ging an den Router statt "ja", (3) Delta führte nicht, (4) Delta kannte Telefon und
Browser nicht. Hier belegt: feste Eröffnung beim Abheben, Wahrnehmungsfragen im Code, Teilnehmer
mit Kanal samt Telefonregeln. Positivkontrollen: Browser allein bekommt keine Telefonregeln,
echte Fähigkeitsfragen bleiben bei ask_agent."""

from __future__ import annotations

import datetime
from types import SimpleNamespace

import pytest
from livekit.agents import StopResponse

from agent import core, delta_turn, lang
from agent import worker as w
from agent.participants import KIND_PHONE, participants, participants_block

from .test_address_helper import _Msg
from .test_address_priority import _world

SIP, STANDARD = 3, 0


@pytest.fixture(autouse=True)
def _de():
    lang.set_current("de")
    yield
    lang.set_current("de")


def _sip(status="active", **attrs):
    a = {"sip.callStatus": status, **attrs}
    return SimpleNamespace(identity="phone", kind=SIP, attributes=a, name="+49 171 5551234")


def _web(name="Inhaber", ident="gast-1"):
    return SimpleNamespace(identity=ident, kind=STANDARD, attributes={"vh.name": name}, name=name)


class _Room:
    def __init__(self, *ps, age_s=2.0):
        self.metadata = ""
        self.remote_participants = {p.identity: p for p in ps}
        self.handlers = {}
        self.creation_time = datetime.datetime.now(datetime.UTC) - datetime.timedelta(seconds=age_s)

    def on(self, ev, cb):
        self.handlers.setdefault(ev, []).append(cb)

    def emit(self, ev, *a):
        for cb in self.handlers.get(ev, []):
            cb(*a)


class _Session:
    def __init__(self):
        self.said, self.replies = [], []
        self.user_state = self.agent_state = "listening"

    def say(self, text, allow_interruptions=True):
        self.said.append((text, allow_interruptions))

    def generate_reply(self, user_input="", allow_interruptions=True):
        self.replies.append((user_input, allow_interruptions))


# ---- (1) Eröffnung beim Abheben ------------------------------------------------------- #
def test_opening_text_message_and_who():
    t = delta_turn.phone_opening_text(
        {"vh.call_message": "Router-Testanruf: Klingelt dein Telefon?", "vh.call_from": "Router"}, "Inhaber")
    assert t == "Hallo Inhaber, hier ist voicehook für Router. Router-Testanruf: Klingelt dein Telefon?"
    assert len(t.split()) < 20 and t.endswith("?") and t.count("?") == 1


def test_opening_adds_question_when_message_is_none():
    t = delta_turn.phone_opening_text({"vh.call_message": "Das Deployment ist fertig."})
    assert t == "Hallo, hier ist voicehook für deinen Agenten. Das Deployment ist fertig. Hast du kurz Zeit?"


def test_opening_reason_and_fallback_and_english():
    assert delta_turn.phone_opening_text({"vh.call_reason": "decision"}).endswith(
        "Es gibt eine Entscheidung für dich. Hast du kurz Zeit?")
    assert delta_turn.phone_opening_text(None).endswith("Ich habe etwas für dich. Hast du kurz Zeit?")
    en = delta_turn.phone_opening_text({"vh.call_from": "Router", "vh.call_reason": "decision"}, "Inhaber", en=True)
    assert en == "Hello Inhaber, this is voicehook for Router. There is a decision waiting for you. Do you have a minute?"


def test_opening_has_no_dashes():
    t = delta_turn.phone_opening_text({"vh.call_message": "Fertig — bitte prüfen?"})
    assert "—" not in t and "–" not in t


async def test_message_is_spoken_when_phone_picks_up_not_while_ringing():
    s, p = _Session(), _sip("ringing", **{"vh.call_message": "Router-Testanruf: Klingelt dein Telefon?",
                                          "vh.call_from": "Router"})
    room = _Room(_web(), p)
    w.wire_phone_opening(s, room, live=False)
    assert s.said == []                                   # klingelt noch: schweigen
    p.attributes["sip.callStatus"] = "active"
    room.emit("participant_attributes_changed", {"sip.callStatus": "active"}, p)
    room.emit("participant_attributes_changed", {"x": "1"}, p)
    assert s.said == [("Hallo, hier ist voicehook für Router. Router-Testanruf: Klingelt dein Telefon?", False)]


async def test_opening_independent_of_greeting_gate_and_agent_in_room():
    """Raum älter als 60 s UND Operator im Raum: wire_greeting schwiege, die Eröffnung nicht."""
    op = SimpleNamespace(identity="claude-bridge-1", kind=STANDARD, attributes={"vh.role": "agent"}, name="Router")
    s = _Session()
    w.wire_phone_opening(s, _Room(op, _sip(**{"vh.call_message": "Ich habe eine Frage zum Deploy."}), age_s=300),
                         live=False)
    assert len(s.said) == 1 and "Ich habe eine Frage zum Deploy. Hast du kurz Zeit?" in s.said[0][0]


async def test_opening_without_attributes_and_never_a_number_as_name():
    s = _Session()
    w.wire_phone_opening(s, _Room(_sip()), live=False)   # LiveKit-Name ist die Nummer
    assert s.said == [("Hallo, hier ist voicehook für deinen Agenten. Ich habe etwas für dich. Hast du kurz Zeit?",
                       False)]
    assert "171" not in s.said[0][0]


async def test_opening_again_after_hangup_and_redial():
    s, p = _Session(), _sip()
    room = _Room(p)
    w.wire_phone_opening(s, room, live=False)
    room.emit("participant_disconnected", p)
    room.emit("participant_connected", p)
    assert len(s.said) == 2


async def test_opening_live_uses_system_turn_not_interruptible():
    s = _Session()
    w.wire_phone_opening(s, _Room(_sip(**{"vh.call_message": "Klingelt dein Telefon?"})), live=True)
    assert len(s.replies) == 1 and s.replies[0][1] is False and "Klingelt dein Telefon?" in s.replies[0][0]


async def test_no_opening_for_browser_only_or_review():
    s = _Session()
    w.wire_phone_opening(s, _Room(_web()), live=False)
    w.wire_phone_opening(s, _Room(_sip()), live=False, review=True)
    assert s.said == []


# ---- (2) Wahrnehmungsfragen: Delta antwortet selbst ----------------------------------- #
@pytest.mark.parametrize("text", ["hörst du mich", "Hörst du mich?", "kannst du mich hören", "Hallo, hörst du mich gut",
                                  "Delta, hörst du mich"])
def test_hear_is_answered_in_code(text):
    assert delta_turn.perception_answer(text) == "Ja, ich höre dich gut."
    assert not delta_turn.delta_routes(text)


def test_there_and_english():
    assert delta_turn.perception_answer("bist du noch da") == "Ja, ich bin da."
    assert delta_turn.perception_answer("can you hear me") == "Yes, I can hear you well."


@pytest.mark.parametrize("text", ["hörst du mich", "bist du da", "kannst du mich hören"])
def test_is_question_knows_social_questions_without_question_mark(text):
    assert delta_turn.is_question(text)


@pytest.mark.parametrize("text", ["kann der Agent deployen?", "kannst du das deployen", "hörst du mich und dann deploy mal",
                                  "ja", "ja bitte mach das", "nein danke", "bist du sicher dass das klappt"])
def test_positive_control_capability_and_answers_not_intercepted(text):
    """Echte Fähigkeitsfrage / Auftrag / normale Antwort am Telefon: kein fester Satz."""
    assert delta_turn.perception_answer(text) is None


async def test_relay_hear_question_delta_says_yes_no_agent_route():
    session, agent, _room, _h = _world()
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(None, _Msg("hörst du mich"))
    assert any("Ja, ich höre dich gut." in t for t in session.said)


async def test_relay_capability_question_not_intercepted_and_answer_goes_on():
    """Eröffnung -> Antwort des Menschen läuft wie jeder Turn (Punkt 4): nichts fängt sie ab."""
    _session, agent, _room, _h = _world()
    for t in ("kann der Agent deployen?", "ja, ich hab Zeit", "nein, gerade nicht"):
        assert agent.operator_perception(t) is False


def test_core_rule2_exempts_conversation_questions_everywhere():
    for pick in (core.core_normal, core.core_live):
        for code in ("de", "en"):
            lang.set_current(code)
            txt = pick(None)
            assert ("hörst du mich" in txt) if code == "de" else ("do you hear me" in txt)
            assert "ask_agent" in txt            # Fähigkeitsfragen bleiben bei ask_agent
    lang.set_current("de")


# ---- (3)/(4) Teilnehmer mit Kanal, Telefonregeln --------------------------------------- #
def _people(*ps):
    return participants(_Room(*ps), is_human=w.is_human, is_operator=w.is_operator_agent)


def test_phone_and_browser_in_participants_with_channel_de():
    people = _people(_web(), _sip())
    kinds = {i: k for i, _l, k in people}
    assert kinds == {"gast-1": "Mensch", "phone": KIND_PHONE}
    block = participants_block(people)
    assert "Inhaber (Mensch im Browser)" in block and "(Mensch am Telefon)" in block
    assert "171" not in block                              # nie die Nummer
    for part in ("Telefonregeln", "keine Listen", "nie auf Karten, Board, Bildschirm", "Zahlen und Uhrzeiten als Wörter",
                 "Grund dieses Anrufs"):
        assert part in block


def test_phone_rules_en_and_solo():
    lang.set_current("en")
    block = participants_block(_people(_web(), _sip()))
    assert "human on the phone" in block and "human in the browser" in block
    assert "never point to cards, board, screen" in block and "out as words" in block
    lang.set_current("de")


def test_phone_rules_solo_speaks_as_the_calling_agent(monkeypatch):
    from agent import solo
    monkeypatch.setattr(solo, "first_person", lambda: True)
    block = participants_block(_people(_sip()))
    assert "Du bist der Agent, der anruft." in block and "Telefonregeln" in block


def test_positive_control_browser_only_has_no_phone_rules():
    people = _people(_web())
    block = participants_block(people)
    assert "Inhaber (Mensch im Browser)" in block
    assert "Telefon" not in block and "Telefonregeln" not in block
    lang.set_current("en")
    assert "phone" not in participants_block(people)


def test_phone_only_call_names_no_number_and_is_a_human():
    people = _people(_sip())
    assert people[0][2] == KIND_PHONE and "171" not in people[0][1]
    assert w.user_speaker(_Room(_sip())) is None   # namenlos -> keine Zuschreibung


def test_all_call_prefs_reasons_have_a_sentence():
    # Gründe der Anrufregeln (call_prefs.reasons): done, blocked, decision, scheduled
    from agent.delta_turn import phone_opening_text

    for reason in ("done", "blocked", "decision", "scheduled"):
        text = phone_opening_text({"vh.call_reason": reason, "vh.call_from": "Router"}, "Inhaber")
        assert "Ich habe etwas für dich" not in text, reason
        assert text.startswith("Hallo Inhaber, hier ist voicehook für Router.") and text.endswith("?"), text
