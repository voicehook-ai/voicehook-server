"""Transkript-Name, wenn Delta in der Stimme eines Agenten spricht (Produktentscheidung 28.10.): im Solo-Call
spricht Deltas Session-TTS mit der Stimme des Lead-Agenten. Die Zeile heißt dann
"Router (Delta)" statt "Delta", damit klar ist, dass nicht der Agent selbst gesprochen hat."""

from __future__ import annotations

from pathlib import Path

from agent import solo, worker
from agent.opvoice import OperatorVoices
from agent.worker import AgentLiveText, TranscriptSegments

DELTA = "de-DE-Chirp3-HD-Charon"
OTHER = "de-DE-Chirp3-HD-Puck"


class _TTS:
    def __init__(self, voice: str) -> None:
        self.voice = voice

    def on(self, *_a) -> None:  # noqa: ANN002
        pass


def _names(ident: str) -> str:
    return {"op-router": "Router", "op-dev3": "dev-3"}.get(ident, "")


def test_same_voice_as_agent_names_agent_with_delta() -> None:
    assert solo.delta_speaker(DELTA, {"op-router": DELTA}, _names) == "Router (Delta)"


def test_own_voice_stays_delta() -> None:
    """Positivkontrolle: eigene Stimme, die kein Agent hat -> nur "Delta"."""
    assert solo.delta_speaker(DELTA, {"op-dev3": OTHER}, _names) == "Delta"
    assert solo.delta_speaker(DELTA, {}, _names) == "Delta"
    assert solo.delta_speaker(None, {"op-router": DELTA}, _names) == "Delta"


def test_lead_first_and_nameless_agent() -> None:
    by_op = {"op-dev3": DELTA, "op-router": DELTA}   # Lead zuerst (worker._delta_who sortiert)
    assert solo.delta_speaker(DELTA, by_op, _names) == "dev-3 (Delta)"
    assert solo.delta_speaker(DELTA, {"op-x": DELTA}, _names) == "Delta"


def test_solo_lead_gets_delta_voice_and_label(monkeypatch) -> None:  # noqa: ANN001
    """Echte Stimmvergabe: Lead ohne Wunsch bekommt im Solo Deltas Stimme, also gleiche Stimme
    -> "<Lead> (Delta)"; ohne Solo eine eigene Stimme -> "Delta"."""
    monkeypatch.setattr(solo, "is_solo", lambda: True)
    v = OperatorVoices(tts_factory=_TTS, warm=False, delta=DELTA)
    v.assign("op-router")
    assert v.voice_for("op-router") == DELTA
    assert solo.delta_speaker(DELTA, dict(v.by_identity), _names) == "Router (Delta)"

    monkeypatch.setattr(solo, "is_solo", lambda: False)
    w = OperatorVoices(tts_factory=_TTS, warm=False, delta=DELTA)
    w.assign("op-dev3")
    assert w.voice_for("op-dev3") != DELTA
    assert solo.delta_speaker(DELTA, dict(w.by_identity), _names) == "Delta"


def test_live_text_interim_and_final_carry_speaker() -> None:
    sent: list[dict] = []
    seg = TranscriptSegments(clock=lambda: 1000.0)
    seg.agent_speaking(999.5)
    who = ["Router (Delta)"]
    al = AgentLiveText(sent.append, seg, lambda d, fn: None, clock=lambda: 100.0,
                       speaker=lambda sid: who[0] if sid == "s" else "Delta")
    al.chunk("s", "Der Build läuft.", speaking=True)
    al.done("s")
    assert [m["speaker"] for m in sent] == ["Router (Delta)", "Router (Delta)"]
    assert sent[-1]["final"] is True


def test_live_text_default_speaker_is_delta() -> None:
    sent: list[dict] = []
    seg = TranscriptSegments(clock=lambda: 1000.0)
    seg.agent_speaking(999.5)
    al = AgentLiveText(sent.append, seg, lambda d, fn: None, clock=lambda: 100.0)
    al.chunk("s", "Hallo.", speaking=True)
    assert sent[0]["speaker"] == "Delta"


def test_worker_final_line_uses_delta_who() -> None:
    """Final aus conversation_item_added und AgentLiveText nehmen denselben Namen."""
    src = Path(__file__).resolve().parents[1].joinpath("worker.py").read_text()
    assert '"speaker": _delta_who(hid),' in src
    assert "speaker=_delta_who)" in src


def test_join_announce_in_agent_voice_is_marked(monkeypatch) -> None:  # noqa: ANN001
    """Solo, zweiter Agent: Delta sagt "dev-3 ist dabei" in dev-3s Stimme. Die Zeile gehört
    dev-3 (Delta), nicht dem Lead, dessen Stimme die Session sonst hat."""
    monkeypatch.setattr(solo, "is_solo", lambda: True)
    monkeypatch.setattr(worker, "VOICED_FOR", {})
    v = OperatorVoices(tts_factory=_TTS, warm=False, delta=DELTA)
    v.assign("op-router")
    v.assign("op-dev3")
    v.audio_for = lambda ident, text: None   # noqa: ARG005  keine echte Synthese

    class _Session:
        def say(self, text, audio=None, allow_interruptions=True):  # noqa: ANN001, ANN202, ARG002
            return type("H", (), {"id": "speech_9"})()

    assert worker._announce_in_own_voice(_Session(), v, "op-dev3", "dev-3 ist dabei.") is True
    assert worker.VOICED_FOR == {"speech_9": "op-dev3"}
    # Lead selbst: keine eigene Ansage, kein Eintrag (Positivkontrolle)
    assert worker._announce_in_own_voice(_Session(), v, "op-router", "x") is False
    assert worker.VOICED_FOR == {"speech_9": "op-dev3"}
