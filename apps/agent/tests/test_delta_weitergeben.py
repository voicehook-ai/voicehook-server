"""Weitergeben statt absagen (Produktentscheidung 05.11.2026, 10:03: "du sollst die Sachen weitergeben an Timo
immer, wenn du nicht weißt, was zu tun ist. Gehört in den Standardprompt von Voicehook Delta rein.").

Fall im Call (v5-Modus): Inhaber "Kannst du es für mich ausfüllen?", Delta "... keinen Zugriff auf
E-Mails". Ursache: Ausgabefilter fing nur "keinen Zugriff" ohne Beiwort ab (conversation.REFUSAL);
mit Beiwort griff nur claimcheck.ACCESS_REFUSAL, und der hängte bei irgendeinem gemeinsamen
Wortstamm mit einer Agenten-Zeile ("keine", "Mails") nur "Laut Timo:" davor und ließ die Absage
durch. Erkannte Absagen wurden zu "Ich prüfe das gerade." ohne jede Weitergabe.
Geprüft: Absage -> Haltesatz + echte Weitergabe des Nutzerwunsches (v5 und Normal), ohne Agent der
Notiz-Satz, Regel vorn im Prompt (Normal DE/EN, v5), jeweils mit Positivkontrolle."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from livekit.agents import llm as lk_llm

from agent import lang as call_lang
from agent import solo as solo_mode
from agent import v5mode
from agent.core import core_normal
from agent.outfilter import SpeechFilter

ASK = "Kannst du es für mich ausfüllen?"
REFUSALS = [
    "Ich habe keinen Zugriff auf E-Mails.",
    "Ich habe leider keinen direkten Zugriff auf deine E-Mails.",   # Live: kam mit "Laut Timo:" durch
    "Dafür fehlt mir der Zugriff auf deine E-Mails.",
    "Das Formular kann ich nicht für dich ausfüllen.",
    "Ausfüllen ist für mich nicht möglich.",
    "Ich habe keine Möglichkeit, das auszufüllen.",
]


@pytest.fixture(autouse=True)
def _de(monkeypatch):  # noqa: ANN001
    monkeypatch.setattr(call_lang, "_current", "de")
    monkeypatch.setattr(solo_mode, "first_person", lambda: False)
    yield
    v5mode.set_active(False)


async def _relay(*, agent_in_call: bool = True):  # noqa: ANN202
    from unittest.mock import AsyncMock, MagicMock

    from agent.relay import RelayAgent, build_relay_handlers
    from agent.tests.test_status_takt import CL, Clock, TaktSession

    room = MagicMock()
    room.local_participant.publish_data = AsyncMock()
    attrs = {"vh.role": "agent", "vh.name": "Timo", "vh.owner_agent": "1"}
    room.remote_participants = ({CL: SimpleNamespace(identity=CL, name=CL, attributes=attrs)}
                                if agent_in_call else {})
    agent = RelayAgent(instructions="x", speakers=None)
    agent.update_instructions = AsyncMock()
    session = TaktSession()
    session.agent_state = "listening"
    h = build_relay_handlers(session, agent, room=room, say_quiet=0.01, hold_s=30, clock=Clock())
    if agent_in_call:
        await h.on_agent_presence(True, "Timo", operators=[CL])
    # Beleg eines Agenten mit gemeinsamem Wortstamm ("Mails"): früher wurde die Absage nur "Laut Timo:"
    agent.claim_evidence.add("Timo", "Formular aus den Mails vorbereitet, keine Fehler")
    return agent, room, CL


def _routed(room) -> list[tuple[dict, dict]]:  # noqa: ANN001
    out = []
    for c in room.local_participant.publish_data.await_args_list:
        if c.kwargs.get("topic") == "transcript" and c.kwargs.get("destination_identities"):
            out.append((json.loads(c.kwargs["payload"].decode()), c.kwargs))
    return out


async def _answer(agent, model_text: str, user: str = ASK) -> str:  # noqa: ANN001
    """Deltas Antwort durch den Ausgabeweg von llm_node (RelayAgent._clean_stream)."""
    items = [lk_llm.ChatMessage(role="user", content=[user])]

    async def stream():  # noqa: ANN202
        for part in model_text.split(" "):
            yield part + " "

    out = "".join([c async for c in agent._clean_stream(stream(), items)])
    for _ in range(5):   # Weitergabe läuft als Task
        await asyncio.sleep(0)
    return out.strip()


@pytest.mark.asyncio
@pytest.mark.parametrize("v5", [True, False], ids=["v5", "normal"])
@pytest.mark.parametrize("refusal", REFUSALS)
async def test_refusal_becomes_handoff_to_agent(v5, refusal):  # noqa: ANN001
    """(a) v5-Modus und (b) Normal: gesprochen wird der Haltesatz, der Nutzerwunsch geht an Timo."""
    v5mode.set_active(v5)
    agent, room, CL = await _relay()
    said = await _answer(agent, refusal + " Du kannst es aber selbst ausfüllen.")
    assert said == "Gebe ich an Timo weiter.", said                 # Rest der Absage-Antwort fällt weg
    (payload, kw), = _routed(room)
    assert kw["destination_identities"] == [CL]
    assert payload["routed_by_delta"] and payload["addressed_ids"] == [CL]
    assert payload["delta_route"]["question"] == ASK


@pytest.mark.asyncio
@pytest.mark.parametrize("v5", [True, False], ids=["v5", "normal"])
async def test_normal_answer_is_not_handed_off(v5):  # noqa: ANN001
    """Positivkontrolle: eine echte Antwort bleibt, nichts wird weitergegeben."""
    v5mode.set_active(v5)
    agent, room, _cl = await _relay()
    said = await _answer(agent, "Klar, welches Formular meinst du?")
    assert said == "Klar, welches Formular meinst du?"
    assert _routed(room) == []


@pytest.mark.asyncio
async def test_no_agent_says_note_line():
    """(d) Kein Agent im Call: ehrlicher Satz statt des Notiz-Satzes, der nichts speicherte (Karte XXXXXXXX);
    nichts gesendet."""
    from agent.deltaroute import NO_AGENT_LINE

    v5mode.set_active(True)
    agent, room, _cl = await _relay(agent_in_call=False)
    said = await _answer(agent, "Ich habe keinen Zugriff auf E-Mails.")
    assert said == NO_AGENT_LINE
    assert _routed(room) == []


@pytest.mark.asyncio
async def test_ask_agent_line_is_spoken_after_real_handoff_only():
    """ask_agent gibt "Gebe ich an Timo weiter." zurück: der Satz geht durch den Ausgabefilter; ohne
    vorherige Weitergabe bleibt er eine erfundene Handlung und wird verworfen."""
    from agent.delta_tools import make_tools

    agent, room, _cl = await _relay()
    # ohne vorherige Weitergabe war der Satz bis 07.12. "erfunden" und fiel weg (Stille, Agent nie
    # geweckt, lucid-flux-flux-J34G). Jetzt macht der Code die Zusage wahr: genau eine echte Weitergabe.
    assert await _answer(agent, "Gebe ich an Timo weiter.") == "Gebe ich an Timo weiter."
    assert len(_routed(room)) == 1
    tools = {t.id: t for t in make_tools({"agent": agent})}
    out = await tools["ask_agent"](question=ASK, to="Timo")
    assert out == "Gebe ich an Timo weiter."
    assert await _answer(agent, out) == out


def test_solo_and_throttle_paths_unchanged():
    """Solo (Delta ist der Agent): keine Weitergabe; ohne handoff wie bisher (Haltesatz bzw. still)."""
    calls = []
    f = SpeechFilter(allow_wait=lambda: False, on_wait=lambda: None, on_content=lambda: None,
                     allow_route=lambda: False, solo=lambda: True,
                     handoff=lambda: calls.append(1) or "Gebe ich an Timo weiter.")
    assert (f.feed("Das ist leider nicht möglich. ") + f.flush()).strip() == "Das ist leider nicht möglich."
    assert calls == []
    f = SpeechFilter(allow_wait=lambda: False, on_wait=lambda: None, on_content=lambda: None,
                     allow_route=lambda: False, handoff=lambda: None)
    assert (f.feed("Ich habe keinen Zugriff auf E-Mails. ") + f.flush()).strip() == ""


# ----- (c) Prompt: Regel ganz vorn, DE und EN, Normal und v5 -------------------------------------
def test_prompt_has_handoff_rule_first_de_en(monkeypatch):  # noqa: ANN001
    de = core_normal("Timo", visual=False)
    assert "WEITERGEBEN, vor allem anderen" in de and ASK in de and "Gebe ich an Timo weiter." in de
    assert de.index("WEITERGEBEN") < de.index("\n1. ")
    assert "E-Mails, Dateien, Konten, Formulare, Browser" in de and "ask_agent" in de
    monkeypatch.setattr(call_lang, "_current", "en")
    en = core_normal("Timo", visual=False)
    assert "HAND IT ON, before anything else" in en and "Passing that on to Timo." in en
    assert "Can you fill it in for me?" in en and en.index("HAND IT ON") < en.index("\n1. ")


def test_v5_prompt_has_handoff_rule_at_front():
    from agent.v5graph import SYSTEM, v5_core

    out = v5_core("Timo")
    assert "WEITERGEBEN, vor allem anderen" in out and "Gebe ich an Timo weiter." in out and ASK in out
    assert out.index("WEITERGEBEN") < out.index(SYSTEM)
    assert "Gebe ich an deinen Agenten weiter." in v5_core(None)
    assert "WEITERGEBEN" not in v5_core("Timo", solo=True)          # Solo: Delta ist selbst der Agent


# ----- (d) Leere Zusage wird echte Weitergabe (Produktentscheidung 07.12., lucid-flux-flux-J34G) ---------------
# Beleg aus dem Call: 7 Antworten "invented:pass_on verworfen" + "antwort ganz verworfen", kein einziges
# [delta-route]; Inhaber sagte dreimal Ja, Delta fragte erneut "Soll Timo ...?", der Agent wurde nie geweckt.
def _filter(calls, *, solo=False, hub=False, line="Gebe ich an Timo weiter."):  # noqa: ANN001, ANN202
    return SpeechFilter(allow_wait=lambda: False, on_wait=lambda: None, on_content=lambda: None,
                        allow_route=lambda: False, solo=lambda: solo, handoff_in_solo=lambda: hub,
                        handoff=lambda: calls.append(1) or line)


@pytest.mark.parametrize("satz", ["Ich gebe das an Timo weiter.", "Alles klar, ich leite das an Timo weiter.",
                                  "Okay, das gebe ich direkt weiter.", "I'll pass that on to Timo."])
def test_zusage_ohne_ask_agent_wird_echte_weitergabe(satz):
    calls: list = []
    f = _filter(calls)
    assert (f.feed(satz + " ") + f.flush()).strip() == "Gebe ich an Timo weiter."
    assert calls == [1] and f.handed_off
    assert f.drop_reasons and f.drop_reasons[0].startswith("invented:")   # Messung bleibt sichtbar


def test_zusage_im_solo_raum_nur_mit_knotenpunkt():
    """Solo ohne Knotenpunkt: der Agent bekommt den Turn selbst, keine zweite Zustellung. Solo MIT
    Knotenpunkt (der Fall vom 07.12.): Sätze ohne Namen gehen nur an Delta, also muss das Netz greifen."""
    calls: list = []
    f = _filter(calls, solo=True, hub=False)
    assert (f.feed("Ich gebe das an Timo weiter. ") + f.flush()).strip() == "" and calls == []
    f = _filter(calls, solo=True, hub=True)
    assert (f.feed("Ich gebe das an Timo weiter. ") + f.flush()).strip() == "Gebe ich an Timo weiter."
    assert calls == [1]


def test_zusage_einmal_je_antwort_und_ohne_weg_wie_bisher():
    calls: list = []
    f = _filter(calls)
    out = f.feed("Ich gebe das an Timo weiter. Ich leite es sofort weiter. ") + f.flush()
    assert out.strip() == "Gebe ich an Timo weiter." and calls == [1]
    ohne = SpeechFilter(allow_wait=lambda: False, on_wait=lambda: None, on_content=lambda: None,
                        allow_route=lambda: False, handoff=lambda: None)
    assert (ohne.feed("Ich gebe das an Timo weiter. ") + ohne.flush()).strip() == ""


def test_andere_erfundene_handlungen_bleiben_verworfen():
    """Nur die Zusage einer Weitergabe wird wahr gemacht; "ich schicke dir eine Mail" bleibt erfunden."""
    calls: list = []
    f = _filter(calls)
    assert (f.feed("Ich schicke dir gleich eine Mail dazu. ") + f.flush()).strip() == ""
    assert calls == [] and not f.handed_off


@pytest.mark.asyncio
async def test_zusage_weckt_den_agenten_im_relay_auch_im_solo_knotenpunkt(monkeypatch):  # noqa: ANN001
    """Ende zu Ende im Relay: "Ja." des Nutzers, Delta sagt nur die Zusage -> der Agent bekommt den Turn
    über route_to (Datenpaket an seine Identität), Delta sagt den Satz der echten Weitergabe."""
    from agent import relay

    monkeypatch.setenv(relay.ENV_DELTA_HUB, "1")
    agent, room, cl = await _relay()
    monkeypatch.setattr(solo_mode, "first_person", lambda: True)
    assert _routed(room) == []
    frage = "Soll Timo die Wunschfirmen direkt importieren?"
    agent._note_own_said("Ich habe die Datei gesehen. " + frage)   # Deltas letzter Satz war die Frage
    out = await _answer(agent, "Ich gebe das an Timo weiter.", user="Ja.")
    assert out == "Gebe ich an Timo weiter."
    sent = _routed(room)
    assert len(sent) == 1 and sent[0][1]["destination_identities"] == [cl]
    payload = sent[0][0]
    assert payload.get("routed_by_delta") is True
    # Review #1049: Inhalt des Pakets, nicht nur die Anzahl. Frage UND Antwort, wahrer Grund.
    text = payload["text"]
    assert frage in text and "Antwort der Person: Ja." in text
    assert "Delta hat die Weitergabe zugesagt" in text and "absagen" not in text


@pytest.mark.asyncio
async def test_zusage_ohne_vorherige_frage_gibt_den_nutzersatz_weiter(monkeypatch):  # noqa: ANN001
    """Deltas letzter Satz war keine Frage: der Auftrag der Person geht unverändert, mit dem Grund Zusage."""
    from agent import relay

    monkeypatch.setenv(relay.ENV_DELTA_HUB, "1")
    agent, room, _cl = await _relay()
    agent._note_own_said("Die Datei liegt im Ordner.")
    auftrag = "Bitte importier die Wunschfirmen aus der Datei."
    assert await _answer(agent, "Ich gebe das an Timo weiter.", user=auftrag) == "Gebe ich an Timo weiter."
    text = _routed(room)[0][0]["text"]
    assert auftrag in text and "Delta fragte" not in text and "Delta hat die Weitergabe zugesagt" in text


@pytest.mark.asyncio
@pytest.mark.parametrize("hub", ["", "1"], ids=["ohne_knotenpunkt", "knotenpunkt"])
@pytest.mark.parametrize("refusal", REFUSALS)
async def test_absage_im_solo_raum_bleibt_unveraendert(monkeypatch, hub, refusal):  # noqa: ANN001
    """Hinweis #1049 (b), gemessen statt behauptet: im Solo-Raum erkennt der Filter eine Absage gar
    nicht erst (says_cannot und claimcheck sind dort aus), also gibt handoff_in_solo dort nichts weiter,
    mit und ohne Knotenpunkt. Nur die Zusage ändert sich in diesem PR."""
    from agent import relay

    monkeypatch.setattr(solo_mode, "first_person", lambda: True)
    monkeypatch.setenv(relay.ENV_DELTA_HUB, hub)
    agent, room, _cl = await _relay()
    assert await _answer(agent, refusal) != "Gebe ich an Timo weiter."
    assert _routed(room) == []


# ---- Folgepunkt #1049 (Ilka): letzte Frage aus Deltas letzter Antwort, auch bei einer Absage ------------------ #
@pytest.mark.asyncio
async def test_zusage_frage_mit_nachsatz_geht_nicht_mehr_verloren(monkeypatch):  # noqa: ANN001
    """Live 07.12.: frage_len=0 bei der Zusage. Delta fragt und hängt einen Satz an; vorher zählte nur der
    allerletzte Satz."""
    from agent import relay

    monkeypatch.setenv(relay.ENV_DELTA_HUB, "1")
    agent, room, _cl = await _relay()
    frage = "Soll Timo die Wunschfirmen direkt importieren?"
    agent._note_own_said("Ich habe die Datei gesehen. " + frage + " Sag einfach Bescheid.")
    assert agent._last_own_question() == frage
    assert await _answer(agent, "Ich gebe das an Timo weiter.", user="Ja.") == "Gebe ich an Timo weiter."
    text = _routed(room)[0][0]["text"]
    assert frage in text and "Antwort der Person: Ja." in text


def test_letzte_frage_nur_aus_der_letzten_antwort_nie_eine_alte():
    """Eine Frage von vor drei Antworten ist kein Bezug mehr für ein "Ja"."""
    from agent.relay import RelayAgent

    a = RelayAgent.__new__(RelayAgent)
    from collections import deque

    a.own_said = deque()
    a._note_own_said("Soll Timo das ansehen?")
    a._note_own_said("Die Datei liegt im Ordner. Mehr weiß ich nicht.")
    assert a._last_own_question() is None
    a._note_own_said("Erst A? Oder doch B? Ich warte.")
    assert a._last_own_question() == "Oder doch B?"                      # die letzte Frage der Antwort


@pytest.mark.asyncio
async def test_absage_gibt_deltas_frage_mit_neutral_benannt(monkeypatch, refusal=None):  # noqa: ANN001
    """Auch bei einer Absage erfährt der Agent, worauf die Person geantwortet hat (vorher frage_len=0)."""
    from agent import relay

    monkeypatch.setenv(relay.ENV_DELTA_HUB, "1")
    agent, room, _cl = await _relay()
    frage = "Soll Timo den Chart neu rechnen?"
    agent._note_own_said(frage + " Ich kann das nicht selbst.")
    out = await _answer(agent, "Das kann ich leider nicht.", user="Ja, mach das.")
    assert out == "Gebe ich an Timo weiter."
    text = _routed(room)[0][0]["text"]
    assert f"Delta fragte zuvor: {frage} Die Person sagte: Ja, mach das." in text
    assert "Antwort der Person" not in text                              # das Wort gehört nur zur Zusage
