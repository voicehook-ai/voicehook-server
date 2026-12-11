"""Delta hört nur zu (Karte XXXXXXXX, Kundentermin 09.12.2026).

Inhaber hatte einen Kundentermin im Call. Delta antwortete hörbar („Moment, ich schau kurz.“, „Mhm.“), zuletzt auf
einen Satz, den Inhaber an die Kundin gerichtet hatte. Einen Modus für den ganzen Raum gab es nicht: „Ton aus“ wirkt
erst, wenn ALLE Menschen ihn drücken, und Sprechen hebt ihn auf. Code entscheidet:
  * Der Inhaber (signiert vh.owner=1) setzt „Delta hört nur zu“ allein für den ganzen Raum, per Knopf oder
    „Delta, hör nur zu“ (nur Aufforderung am Satzanfang, nie als Frage); aus mit „Delta, du kannst wieder reden“.
    Sprechen hebt es nicht auf. Der Zustand liegt in den Raum-Metadaten (übersteht Neuladen).
  * Dann: keine Antwort, kein Wartesatz, kein „Mhm“, keine Agenten-says (wie „niemand hört zu“), Mitschrift läuft.
  * Ein Mensch angesprochen („Inhaber, ...“ am Satzanfang), weder Delta noch ein Agent, mindestens 2 Menschen im
    Raum: Delta schweigt. Erwähnung zählt nicht.
"""

from __future__ import annotations

import asyncio
import inspect
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from livekit.agents import StopResponse

from agent import humanstate as hs
from agent import lang as call_lang
from agent import worker
from agent.tests.test_address_priority import _Msg, _part, _world
from agent.tests.test_silent_mode import _pkt
from agent.tests.test_status_takt import _setup


@pytest.fixture(autouse=True)
def _de(monkeypatch):  # noqa: ANN001
    monkeypatch.setattr(call_lang, "_current", "de")


def _p(**attrs) -> SimpleNamespace:
    return SimpleNamespace(attributes=dict(attrs))


OWNER = {"vh.owner": "1"}


# ----- Zustand: Raum-Metadaten (B3, übersteht Neuladen und Wiederbeitritt) ---------------------------------
def test_listen_only_lives_in_room_metadata_not_participant():
    meta = hs.merge_listen_meta('{"vh.lang":"de","vh.ac":1}', True)
    st = hs.state_of([_p(**OWNER), _p()], meta)                        # Inhaber und Kundin, Raum trägt den Modus
    assert st.get("listen_only") is True and hs.silent(st)
    assert hs.state_of([], meta).get("listen_only") is True             # Inhaber lädt neu: Raum ohne Menschen
    assert '"vh.lang":"de"' in meta and '"vh.ac":1' in meta              # andere Schlüssel bleiben
    off = hs.merge_listen_meta(meta, False)
    assert "listen_only" not in hs.state_of([_p(**OWNER)], off) and '"vh.lang":"de"' in off


def test_listen_only_participant_attribute_does_nothing():
    st = hs.state_of([_p(**OWNER, **{hs.ATTR_LISTEN: "1"}), _p(**{hs.ATTR_LISTEN: "1"})])   # Teilnehmer-Attribut zählt nicht
    assert "listen_only" not in st and not hs.silent(st)
    assert hs.state_of([_p(**OWNER)], "kein json") == {"mic_muted": False, "speaker_muted": False, "away": False}


@pytest.mark.parametrize(("text", "want"), [
    ("Delta, hör nur zu.", "on"), ("Delta, ab jetzt nur zuhören.", "on"), ("Delta, listen only.", "on"),
    ("Delta, du kannst wieder reden.", "off"), ("Delta, sprich wieder.", "off"),
    ("Delta, you can talk again.", "off"),
    ("Hör nur zu, Delta.", "on"), ("Delta, just listen.", "on"),
    ("Ich will heute nur zuhören.", None),          # ohne Anrede an Delta kein Befehl
    ("Delta, was ist offen?", None),
    # B1 (Review): Fragen und Erwähnungen schalten nie
    ("Delta, muss ich nur zuhören?", None),
    ("Delta, wann können wir wieder sprechen?", None),
    ("Delta, muss ich nur zuhören", None),          # Fragewort ohne Fragezeichen (STT)
    ("Delta, wann können wir wieder sprechen", None),
    ("Delta, ich glaube, Anna will nur zuhören.", None),
    ("Delta, die Kundin sagt, wir können wieder sprechen.", None),
    ("Delta, listen to this.", None),
    # Sprachbefehl hat Vorrang (Nachprüfung Ilka): nie "off"/"on", wenn eine Sprache genannt ist
    ("Delta, sprich wieder Deutsch.", None), ("Delta, speak English.", None),
    ("Delta, sprich Englisch und hör nur zu.", None), ("Delta, speak English and listen only.", None),
])
def test_listen_intent(text: str, want: str | None):
    assert hs.listen_intent(text) == want


# ----- Relay: nichts wird gesprochen, Sprechen hebt es nicht auf -------------------------------------
@pytest.mark.asyncio
async def test_listen_only_blocks_says_and_survives_speaking(caplog: pytest.LogCaptureFixture):
    caplog.set_level("INFO")
    agent, session, h, _clock = await _setup(mode=None)
    session.output = MagicMock()
    h.on_human_state({"mic_muted": False, "speaker_muted": False, "away": False, "listen_only": True})
    session.output.set_audio_enabled.assert_called_with(False)
    assert agent.listen_only is True and "[listen-only] an" in caplog.text
    n = len(session.said)
    await h.on_say(_pkt("Der Login-Fix ist gemergt und das Deploy auf Staging läuft gerade."))
    await asyncio.sleep(0.05)
    assert len(session.said) == n                                     # Agenten-say nicht gesprochen
    await h.on_user_text("Anna, das zeige ich Ihnen gleich.")         # Sprechen hebt es NICHT auf
    await asyncio.sleep(0.05)
    assert agent.listen_only is True
    session.output.set_audio_enabled.assert_called_with(False)
    h.on_human_state({"mic_muted": False, "speaker_muted": False, "away": False})   # Inhaber schaltet aus
    session.output.set_audio_enabled.assert_called_with(True)
    assert agent.listen_only is False


async def test_listen_only_turn_gets_no_answer(caplog: pytest.LogCaptureFixture):
    caplog.set_level("INFO")
    session, agent, _room, _h = _world()
    agent.listen_only = True
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(None, _Msg("Was kostet das im Monat?"))
    assert session.said == [] and "Delta hört nur zu: schweigt" in caplog.text


async def test_listen_command_itself_gets_no_answer(caplog: pytest.LogCaptureFixture):
    caplog.set_level("INFO")
    session, agent, _room, _h = _world()
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(None, _Msg("Delta, hör nur zu."))
    assert session.said == [] and "Befehl nur zuhören (on)" in caplog.text


# ----- Mensch angesprochen: Delta schweigt (B2: nur echte Anrede, erst ab 2 Menschen) -------------------
def _two_humans():
    session, agent, room, h = _world()                     # Mensch im Raum: "Inhaber"
    room.remote_participants["gast-2"] = _part("gast-2", human_name="Anna")
    return session, agent, room, h


async def test_human_addressed_delta_silent(caplog: pytest.LogCaptureFixture):
    caplog.set_level("INFO")
    session, agent, _room, _h = _two_humans()
    a = agent.operator_address_turn("Inhaber, kannst du mir das Angebot schicken?")
    assert a["human"] and not a["delta"] and not a["agent"]
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(None, _Msg("Inhaber, kannst du mir das Angebot schicken?"))
    assert session.said == [] and "Mensch angesprochen: Delta schweigt" in caplog.text


@pytest.mark.parametrize("text", [
    "Ich habe Inhaber das Angebot geschickt.",      # nur erwähnt
    "Delta, was ist offen?",                       # Delta angesprochen
    "Claude, ist der Fix live?",                   # Agent angesprochen
    "Was ist offen?",                              # niemand
    # B2 (Review): Erwähnung mit Komma oder Frage-Ende ist keine Anrede
    "Anna hat mir gestern das Angebot geschickt, was steht da drin?",
    "Gestern hat Anna, die Kundin, angerufen. Was wollte sie?",
    "Was meint ihr dazu, Anna?",
    "Die Mail vom Inhaber, was stand da drin?",
])
async def test_human_gate_positive_controls(text: str):
    _session, agent, _room, _h = _two_humans()
    assert not agent.operator_address_turn(text)["human"]


@pytest.mark.parametrize("text", ["Anna, kannst du das kurz zeigen?", "Hallo Anna, schön dass Sie da sind.",
                                  "Inhaber: schick mir das bitte."])
async def test_human_gate_real_address(text: str):
    _session, agent, _room, _h = _two_humans()
    assert agent.operator_address_turn(text)["human"]


async def test_human_gate_needs_two_humans():
    session, agent, _room, _h = _world()                  # nur Inhaber: ein Mensch, Delta antwortet ihm
    assert not agent.operator_address_turn("Inhaber, kannst du mir das Angebot schicken?")["human"]


# ----- Worker: nur der Inhaber schaltet -------------------------------------------------------
def test_worker_listen_only_owner_check_wired():
    src = inspect.getsource(worker)
    assert 'if p is None or not speaker_owner(p):' in src
    assert "await room_meta.set_listen(on)" in src   # Lock + Soll-Wert (roommeta.py, Karte XXXXXXXX)
    assert 'ctx.room.on("room_metadata_changed", _push_human_state)' in src
    assert 'set_listen_only(p, data["listen_only"], "knopf")' in src
    assert 'set_listen_only(fresh if msg["speaker_owner"] else None, li == "on", "stimme")' in src


@pytest.mark.parametrize(("text", "want"), [
    ("Delta, sprich wieder Deutsch.", "de"), ("Delta, speak English.", "en"),
    ("Delta, sprich Englisch und hör nur zu.", "en"),      # mehrdeutig: nur die Sprache wechselt
    ("Delta, hör nur zu.", None),
])
def test_language_wins_over_listen(text: str, want: str | None):
    from agent.delta_turn import strip_address
    from agent.langswitch import parse_lang

    rest = strip_address(text) or text
    assert (parse_lang(rest) or parse_lang(hs.strip_listen(rest))) == want


def test_worker_lang_cmd_strips_listen_clause():
    assert "return parse_lang(q) or parse_lang(strip_listen(q))" in inspect.getsource(worker)
