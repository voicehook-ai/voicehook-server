"""Stimmwahl des Menschen überlebt Handover/Rejoin des Workers (Bug Produktentscheidung 22.10.2026).

Prod-Log Raum orbit-prime-brisk-57DM, 18:10:36: neuer Worker (Handover) joint, die Seite schickt
delta.voice {voice: Leda} an den ERSTEN voice-ai-Teilnehmer, das ist noch der alte, gehende
Worker ("[voice-pick] ... Leda" im blue-Log), der neue bekommt nichts und spricht Charon bis
zum Ende. Zweites Loch: das Paket an einen frisch gejointen Worker kommt vor seinem
data_received-Handler an und verfällt.

Fix (deltavoice.py, worker.py): der Worker hält die Wahl als Attribut ATTR am Menschen (Server-
Zustand des Raums, überlebt jeden Worker); jeder Worker übernimmt sie beim Start und bei jeder
Attribut-Änderung (sync_from_people); delta.voice vor dem Handler wird gepuffert.
Jeder Test hat eine Positivkontrolle.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from agent import deltavoice, solo
from agent import lang as call_lang
from agent.opvoice import OperatorVoices

DELTA = "de-DE-Chirp3-HD-Charon"
LEDA = "de-DE-Chirp3-HD-Leda"


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    monkeypatch.delenv("VOICEHOOK_TTS_VOICE", raising=False)
    deltavoice.set_chosen(None)
    call_lang.set_current("de")
    yield
    deltavoice.set_chosen(None)
    call_lang.set_current("de")


class _TTS:
    def __init__(self, voice: str) -> None:
        self.voice, self.updates = voice, 0

    def on(self, *_a) -> None:  # noqa: ANN002
        pass

    def update_options(self, *, voice_name: str, language: str) -> None:
        assert language == voice_name[:5]
        self.voice, self.updates = voice_name, self.updates + 1


def _new_worker() -> tuple[OperatorVoices, _TTS]:
    """Frischer Worker-Prozess nach Handover: keine Wahl im Prozess, Session spricht Charon."""
    deltavoice.set_chosen(None)
    v = OperatorVoices(tts_factory=_TTS, warm=False, delta=DELTA)
    tts = _TTS(DELTA)
    v.default_tts = tts
    return v, tts


def _human(ident: str = "gast-1", **attrs: str) -> SimpleNamespace:
    return SimpleNamespace(identity=ident, attributes=dict(attrs))


def _is_human(p) -> bool:  # noqa: ANN001
    return p.identity.startswith("gast-")


def test_attr_value_roundtrip():
    assert deltavoice.attr_value("Leda") == "Leda"
    assert deltavoice.attr_value("") == "Charon"          # Standard explizit, nie leer
    assert deltavoice.pick_from_people([_human(**{deltavoice.ATTR: "Leda"})], _is_human) == "Leda"
    # Positivkontrolle: ohne Attribut, ungültig oder nur am Agenten -> keine Wahl (None)
    assert deltavoice.pick_from_people([_human()], _is_human) is None
    assert deltavoice.pick_from_people([_human(**{deltavoice.ATTR: "Bogus"})], _is_human) is None
    assert deltavoice.pick_from_people([_human("agent-x", **{deltavoice.ATTR: "Leda"})], _is_human) is None


@pytest.mark.parametrize("is_solo", [False, True])
def test_new_worker_takes_pick_from_human_attribute(monkeypatch, is_solo):
    monkeypatch.setattr(solo, "is_solo", lambda: is_solo)
    voices, tts = _new_worker()
    people = [_human(**{deltavoice.ATTR: "Leda"})]
    cur = deltavoice.sync_from_people(people, _is_human, voices, tts, None, solo=is_solo)
    assert cur == tts.voice == LEDA                       # Delta spricht nach Handover Leda
    assert deltavoice.chosen() == "Leda"
    # zweiter Sync (jede Attribut-Änderung) stellt nichts mehr um
    n = tts.updates
    assert deltavoice.sync_from_people(people, _is_human, voices, tts, cur, solo=is_solo) == cur
    assert tts.updates == n
    # Positivkontrolle: ohne Attribut bleibt der Default Charon unangetastet
    voices2, tts2 = _new_worker()
    assert deltavoice.sync_from_people([_human()], _is_human, voices2, tts2, None, solo=is_solo) is None
    assert tts2.voice == DELTA and tts2.updates == 0 and deltavoice.chosen() is None


def test_solo_lead_agent_wish_does_not_beat_attribute(monkeypatch):
    monkeypatch.setenv("VOICEHOOK_OPERATOR_OWN_VOICES", "1")   # alter Weg: Wunsch des Agenten zählt
    monkeypatch.setattr(solo, "is_solo", lambda: True)
    voices, tts = _new_worker()
    voices.assign("claude-1", wish="Puck")
    cur = solo.apply_voice(tts, solo.call_voice(voices.voice_for("claude-1"), None, voices.delta), DELTA)
    assert cur == "de-DE-Chirp3-HD-Puck"
    cur = deltavoice.sync_from_people([_human(**{deltavoice.ATTR: "Leda"})], _is_human, voices, tts, cur,
                                      solo=True, agent="claude-1")
    assert cur == tts.voice == LEDA
    # Positivkontrolle: Mensch stellt auf Standard -> wieder die Stimme ohne Wahl (Agent: Puck)
    cur = deltavoice.sync_from_people([_human(**{deltavoice.ATTR: "Charon"})], _is_human, voices, tts, cur,
                                      solo=True, agent="claude-1")
    assert cur == tts.voice == "de-DE-Chirp3-HD-Puck" and deltavoice.chosen() is None


def test_change_during_call_via_attribute(monkeypatch):
    monkeypatch.setattr(solo, "is_solo", lambda: False)
    voices, tts = _new_worker()
    cur = deltavoice.sync_from_people([_human(**{deltavoice.ATTR: "Leda"})], _is_human, voices, tts, None,
                                      solo=False)
    cur = deltavoice.sync_from_people([_human(**{deltavoice.ATTR: "Zephyr"})], _is_human, voices, tts, cur,
                                      solo=False)
    assert cur == tts.voice == "de-DE-Chirp3-HD-Zephyr"   # ab dem nächsten Satz, kein Reconnect
    # Positivkontrolle: Englisch im Call -> gleicher Sprecher in en-US
    call_lang.set_current("en")
    voices2, tts2 = _new_worker()
    tts2.voice = voices2.delta = "en-US-Chirp3-HD-Charon"
    cur2 = deltavoice.sync_from_people([_human(**{deltavoice.ATTR: "Leda"})], _is_human, voices2, tts2, None,
                                       solo=False)
    assert cur2 == "en-US-Chirp3-HD-Leda"


def test_worker_persists_and_restores_pick():
    src = (Path(__file__).resolve().parents[1] / "worker.py").read_text(encoding="utf-8")
    i = src.index("def _on_voice_packet")
    body = src[i:src.index("@ctx.room.on(\"data_received\")", i)]
    assert "deltavoice.ATTR" in body and "update_participant" in body   # Wahl am Menschen halten
    j = src.index("def _sync_role")
    sync = src[j:src.index("for _ev in (\"participant_connected\"", j)]
    assert "deltavoice.sync_from_people(" in sync                        # Start + Attribut-Änderung
    # delta.voice vor dem Handler wird gepuffert und nachgespielt
    k = src.index("await ctx.connect(")
    assert src.index("_early_voice", k) < src.index("@ctx.room.on(\"data_received\")")
    assert "early_voice_done[0] = True" in src
    # Positivkontrolle: der alte Weg (nur Paket, kein Zustand) ist weiter da
    assert "deltavoice.apply_pick(" in body
