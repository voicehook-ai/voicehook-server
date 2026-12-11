"""Transkript-Lag (Produktentscheidung 19.10.): Deltas eigener Text kam erst nach dem Sprechende in die
Mitschrift (livekit 1.8.3 feuert conversation_item_added nach wait_for_playout). Jetzt gehen
die Stücke aus transcription_node ab dem ersten Audio-Frame als Zwischenfassung
(final:false, gleiche id) raus, das Final nimmt dieselbe id."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import PropertyMock, patch

from agent.relay import RelayAgent
from agent.worker import AgentLiveText, TranscriptSegments


class Clock:
    def __init__(self) -> None:
        self.t = 100.0

    def __call__(self) -> float:
        return self.t


class Later:
    """call_later-Ersatz: merkt Timer, run() feuert sie."""

    def __init__(self) -> None:
        self.pending: list = []

    def __call__(self, delay, fn):  # noqa: ANN001, ANN204
        tm = SimpleNamespace(delay=delay, fn=fn, cancelled=False)
        tm.cancel = lambda: setattr(tm, "cancelled", True)
        self.pending.append(tm)
        return tm

    def run(self) -> None:
        todo, self.pending = self.pending, []
        for tm in todo:
            if not tm.cancelled:
                tm.fn()


def _live(clock=None):  # noqa: ANN001, ANN202
    sent: list[dict] = []
    later = Later()
    seg = TranscriptSegments(clock=lambda: 1000.0)
    seg.agent_speaking(999.5)
    al = AgentLiveText(sent.append, seg, later, clock=clock or Clock())
    return al, seg, sent, later


async def _gen(chunks):  # noqa: ANN001, ANN202
    for c in chunks:
        await asyncio.sleep(0)
        yield c


def test_transcription_node_streams_interims_before_final() -> None:
    """Repro: zwischen den Stücken gehen Pakete raus (vor conversation_item_added)."""
    clock = Clock()
    al, seg, sent, later = _live(clock)
    handle = SimpleNamespace(id="speech_1")
    session = SimpleNamespace(current_speech=handle, agent_state="speaking")
    agent = RelayAgent(instructions="x", speakers=None)
    seen_during: list[int] = []

    def on_text(h, chunk):  # noqa: ANN001, ANN202
        al.chunk(str(h.id), chunk, speaking=True)
        clock.t += 0.3  # Sprechtempo: jedes Stück nach der Drossel-Lücke
        seen_during.append(len(sent))

    agent.on_agent_text = on_text

    async def go():  # noqa: ANN202
        with patch.object(RelayAgent, "session", new_callable=PropertyMock, return_value=session):
            return [c async for c in agent.transcription_node(_gen(["Hallo ", "Inhaber, ", "der Build läuft."]), None)]

    out = asyncio.run(go())
    assert out == ["Hallo ", "Inhaber, ", "der Build läuft."]  # Text bleibt unverändert
    assert seen_during == [1, 2, 3]
    assert [m["text"] for m in sent] == ["Hallo", "Hallo Inhaber,", "Hallo Inhaber, der Build läuft."]
    assert all(m["final"] is False and m["role"] == "agent" for m in sent)
    assert len({m["id"] for m in sent}) == 1
    assert sent[0]["t"] == 999.5  # Wiedergabebeginn
    # Final aus conversation_item_added: gleiche id, final:true, genau einmal
    pid = al.final("speech_1")
    final = seg.agent("item_x", None, pending_id=pid)
    assert final["id"] == sent[0]["id"] and final["final"] is True
    n = len(sent)
    al.done("speech_1")
    assert len(sent) == n  # done nach Final: kein zweites Final
    assert al.final("speech_1") is None
    assert later.pending == []


def test_holds_until_speaking_then_flushes() -> None:
    al, _seg, sent, _later = _live()
    al.chunk("s", "Der Build ")
    al.chunk("s", "läuft.")
    assert sent == []  # LLM schneller als Audio: vor dem ersten Frame keine Zeile
    al.speaking("s")
    assert [m["text"] for m in sent] == ["Der Build läuft."]


def test_interrupted_before_first_frame_sends_nothing() -> None:
    al, _seg, sent, _later = _live()
    al.chunk("s", "Gleich fertig.")
    al.done("s")
    assert sent == []


def test_throttle_first_immediate_rest_batched() -> None:
    clock = Clock()
    al, _seg, sent, later = _live(clock)
    al.chunk("s", "Eins ", speaking=True)
    al.chunk("s", "zwei ", speaking=True)
    al.chunk("s", "drei", speaking=True)
    assert [m["text"] for m in sent] == ["Eins"]  # erstes Paket ohne Verzögerung
    assert len(later.pending) == 1 and 0 < later.pending[0].delay <= AgentLiveText.MIN_GAP_S
    clock.t += 0.25
    later.run()
    assert [m["text"] for m in sent] == ["Eins", "Eins zwei drei"]


def test_operator_handle_gets_no_agent_interims() -> None:
    al, _seg, sent, _later = _live()
    al.chunk("op", "Der Build ist grün.", operator=True, speaking=True)
    al.speaking("op")
    assert sent == []
    assert al.final("op") is None


def test_interrupted_after_start_closes_row() -> None:
    al, _seg, sent, later = _live()
    al.chunk("s", "Ich schau ", speaking=True)
    al.done("s")  # Abbruch ohne Final (kein Wort übrig): Zeile schließen
    assert [m["final"] for m in sent] == [False, True]
    assert sent[0]["id"] == sent[1]["id"] and sent[1]["text"] == "Ich schau"
    al.chunk("s", "weiter", speaking=True)  # Nachzügler nach dem Ende: nichts
    assert len(sent) == 2
    assert later.pending == []


def test_no_pending_keeps_old_id() -> None:
    """Positivkontrolle: ohne Zwischenfassung bleibt das Final wie bisher (Item-id)."""
    _al, seg, _sent, _later = _live()
    assert seg.agent("item_7", None)["id"] == "item_7"
