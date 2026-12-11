"""SpeechGate: in der Stille geht kein Audio zur STT, Sprache mit Vor- und Nachlauf."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from livekit.agents.vad import VADEventType

from agent.gate import DEFAULT_PREROLL_S, SpeechGate, gate_enabled

FRAME_S = 0.1


def _frame(i: int, speech: bool):
    return SimpleNamespace(i=i, speech=speech, sample_rate=16000, samples_per_channel=int(16000 * FRAME_S))


class FakeClock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


class FakeVADStream:
    """Meldet START beim ersten Sprach-Frame, END beim ersten Stille-Frame danach."""

    def __init__(self) -> None:
        self.q: asyncio.Queue = asyncio.Queue()
        self.speaking = False

    def push_frame(self, f) -> None:  # noqa: ANN001
        if f.speech and not self.speaking:
            self.speaking = True
            self.q.put_nowait(SimpleNamespace(type=VADEventType.START_OF_SPEECH))
        elif not f.speech and self.speaking:
            self.speaking = False
            self.q.put_nowait(SimpleNamespace(type=VADEventType.END_OF_SPEECH))

    def end_input(self) -> None:
        self.q.put_nowait(None)

    async def aclose(self) -> None:
        pass

    def __aiter__(self):
        return self

    async def __anext__(self):
        ev = await self.q.get()
        if ev is None:
            raise StopAsyncIteration
        return ev


class FakeVAD:
    def stream(self) -> FakeVADStream:
        return FakeVADStream()


def _run(pattern: str, **kw) -> tuple[list[int], SpeechGate]:
    clock = FakeClock()
    gate = SpeechGate(FakeVAD(), clock=clock, **kw)

    async def src():
        for i, c in enumerate(pattern):
            clock.t = i * FRAME_S
            yield _frame(i, c == "S")

    async def main():
        return [f.i async for f in gate.filter(src())]

    return asyncio.run(main()), gate


def test_pure_silence_sends_nothing():
    out, gate = _run("." * 100)
    assert out == []
    assert gate.passed_s == 0.0
    assert gate.dropped_s > 10.0 - DEFAULT_PREROLL_S - 0.2   # nur der Vorlauf bleibt im Puffer


def test_speech_passes_with_preroll_and_hangover():
    # 20 Stille, 5 Sprache, 30 Stille; Vorlauf 0,3 s = 3 Frames, Nachlauf 1,0 s
    out, _ = _run("." * 20 + "S" * 5 + "." * 30, preroll_s=0.3, hangover_s=1.0)
    assert out[0] == 17  # Vorlauf: 3 Frames vor dem ersten Sprach-Frame
    assert set(range(20, 25)) <= set(out)  # alle Sprach-Frames
    assert 25 + 9 in out  # Nachlauf läuft noch knapp 1 s
    assert 25 + 12 not in out  # danach wieder zu
    assert out == sorted(out)  # Reihenfolge bleibt


def test_positive_control_without_gate_everything_would_pass():
    # Kontrolle: bei durchgehender Sprache geht alles durch (Gate blockiert nicht blind)
    out, gate = _run("S" * 50)
    assert out == list(range(50))
    assert gate.dropped_s == 0.0


def test_gate_default_on_and_switchable(monkeypatch):
    monkeypatch.delenv("VOICEHOOK_STT_GATE", raising=False)
    assert gate_enabled()
    monkeypatch.setenv("VOICEHOOK_STT_GATE", "0")
    assert not gate_enabled()


def test_relay_agent_without_gate_uses_livekit_default(monkeypatch):
    from livekit.agents import Agent

    from agent.relay import RelayAgent

    seen = {}
    monkeypatch.setattr(Agent.default, "stt_node", lambda self, audio, ms: seen.setdefault("audio", audio))
    RelayAgent(instructions="x").stt_node("RAW", None)
    assert seen["audio"] == "RAW"


# ----- Finalize beim Schließen (P1 23.10., Raum lucid-vivid-nova-Z3WT) -------------------
def _run_closes(pattern: str, **kw) -> tuple[list[int], list[int]]:
    """Wie _run, zusätzlich: nach welchem durchgelassenen Frame on_close kam."""
    clock = FakeClock()
    gate = SpeechGate(FakeVAD(), clock=clock, **kw)
    out: list[int] = []
    closes: list[int] = []

    async def src():
        for i, c in enumerate(pattern):
            clock.t = i * FRAME_S
            yield _frame(i, c == "S")

    async def main():
        async for f in gate.filter(src(), on_close=lambda: closes.append(out[-1])):
            out.append(f.i)

    asyncio.run(main())
    assert gate.closes == len(closes)
    return out, closes


def test_close_after_hangover_fires_once_after_last_frame():
    out, closes = _run_closes("." * 5 + "S" * 5 + "." * 30, preroll_s=0.2, hangover_s=1.0)
    assert closes == [out[-1]]                         # genau einmal, nach dem letzten Frame


def test_no_finalize_during_ongoing_speech():
    out, closes = _run_closes("S" * 60)
    assert closes == [] and out == list(range(60))     # Sprache läuft: nie Finalize
    out, closes = _run_closes("S" * 10 + "." * 5 + "S" * 10 + "." * 3, hangover_s=1.0)
    assert closes == []                                # kurze Pause < Nachlauf: kein Finalize


def test_finalize_per_utterance():
    _, closes = _run_closes("S" * 5 + "." * 20 + "S" * 5 + "." * 20, hangover_s=1.0)
    assert len(closes) == 2


class FakeDeepgramStream:
    """Wie Deepgram ohne Endpoint: Wörter kommen nur interim; final erst bei flush()
    (Plugin: Finalize) oder weiterem Audio danach. Stille-Frames tragen kein Wort."""

    def __init__(self) -> None:
        from livekit.agents import stt

        self._stt = stt
        self.q: asyncio.Queue = asyncio.Queue()
        self.pending: list[str] = []
        self.flushes = 0
        self.flush_at_pending: list[int] = []
        self.start_time_offset = 0.0

    def _ev(self, kind, text):  # noqa: ANN001, ANN202
        return self._stt.SpeechEvent(type=kind, request_id="r",
                                     alternatives=[self._stt.SpeechData(language="de", text=text)])

    def push_frame(self, f) -> None:  # noqa: ANN001
        w = getattr(f, "word", None)
        if w:
            self.pending.append(w)
            self.q.put_nowait(self._ev(self._stt.SpeechEventType.INTERIM_TRANSCRIPT, " ".join(self.pending)))

    def flush(self) -> None:
        self.flushes += 1
        self.flush_at_pending.append(len(self.pending))
        if self.pending:
            self.q.put_nowait(self._ev(self._stt.SpeechEventType.FINAL_TRANSCRIPT, " ".join(self.pending)))
            self.pending = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a) -> None:  # noqa: ANN002
        pass

    def __aiter__(self):
        return self

    async def __anext__(self):
        return await self.q.get()


class FakeSTT:
    def __init__(self) -> None:
        self.capabilities = SimpleNamespace(streaming=True)
        self.stream_obj = FakeDeepgramStream()
        self.opened = 0

    def stream(self, conn_options=None):  # noqa: ANN001, ANN201
        self.opened += 1
        return self.stream_obj


def _agent_with_stt(gate):  # noqa: ANN001, ANN202
    from agent.relay import RelayAgent

    a = RelayAgent(instructions="x", gate=gate, speakers=None)
    fake = FakeSTT()
    a._activity = SimpleNamespace(
        stt=fake, _audio_recognition=None,
        session=SimpleNamespace(conn_options=SimpleNamespace(stt_conn_options=None),
                                _recorder_io=None, _started_at=None))
    return a, fake


def _sentence_audio(clock, words, silence_frames):  # noqa: ANN001, ANN202
    async def src():
        i = 0
        for w in words:
            clock.t = i * FRAME_S
            f = _frame(i, True)
            f.word = w
            yield f
            i += 1
        for _ in range(silence_frames):
            clock.t = i * FRAME_S
            yield _frame(i, False)
            i += 1
            await asyncio.sleep(0)
        await asyncio.Event().wait()  # Raum-Audio endet im Call nicht
    return src()


async def _finals(agent, audio, n=1, timeout=2.0):  # noqa: ANN001, ANN202
    from livekit.agents import stt

    out = []
    gen = agent.stt_node(audio, None)

    async def take():
        async for ev in gen:
            if ev.type == stt.SpeechEventType.FINAL_TRANSCRIPT:
                out.append(ev.alternatives[0].text)
                if len(out) >= n:
                    return
    try:
        await asyncio.wait_for(take(), timeout)
    except TimeoutError:
        pass
    finally:
        await gen.aclose()
    return out


def test_pause_without_deepgram_endpoint_finalizes_whole_sentence():
    """Audio endet ohne Deepgram-Endpoint -> Finalize -> ganzer Satz final (nicht nur "Dem")."""
    from agent import eotsemantic

    eotsemantic.HINT.reset_turn()
    clock = FakeClock()
    agent, fake = _agent_with_stt(SpeechGate(FakeVAD(), clock=clock, hangover_s=1.0))
    words = ["Dem", "Agenten", "sag", "bitte", "Bescheid."]
    got = asyncio.run(_finals(agent, _sentence_audio(clock, words, 20)))
    assert got == ["Dem Agenten sag bitte Bescheid."]
    assert fake.stream_obj.flushes == 1 and fake.opened == 1   # ein Finalize, keine Neuverbindung
    assert eotsemantic.HINT.turn_text == "Dem Agenten sag bitte Bescheid."


def test_positive_control_without_finalize_rest_hangs():
    """Rot auf main: ohne Finalize beim Schließen kommt kein Final (Rest hängt)."""
    clock = FakeClock()
    gate = SpeechGate(FakeVAD(), clock=clock, hangover_s=1.0)
    orig = gate.filter
    gate.filter = lambda audio, on_close=None: orig(audio)    # Schließen ohne Rückruf = main
    agent, fake = _agent_with_stt(gate)
    got = asyncio.run(_finals(agent, _sentence_audio(clock, ["Dem", "Rest"], 20), timeout=0.5))
    assert got == [] and fake.stream_obj.flushes == 0


def test_ja_comma_becomes_final_and_short_answer():
    from agent import eotsemantic

    eotsemantic.HINT.reset_turn()
    clock = FakeClock()
    agent, fake = _agent_with_stt(SpeechGate(FakeVAD(), clock=clock, hangover_s=1.0))
    got = asyncio.run(_finals(agent, _sentence_audio(clock, ["Ja,"], 20)))
    assert got == ["Ja,"] and eotsemantic.HINT.short_answer()


def test_no_finalize_while_speaking_in_stt_node():
    clock = FakeClock()
    agent, fake = _agent_with_stt(SpeechGate(FakeVAD(), clock=clock, hangover_s=1.0))
    got = asyncio.run(_finals(agent, _sentence_audio(clock, ["wort"] * 40, 3), timeout=0.5))
    assert got == [] and fake.stream_obj.flushes == 0          # Nachlauf läuft noch


class LagVADStream(FakeVADStream):
    """START_OF_SPEECH erst `lag` Frames nach dem ersten Sprach-Frame (VAD langsamer als Echtzeit,
    Live-Call 27.10. drift-swift-ivory-9B93: bis 0,4 s plus Event-Loop-Blockaden)."""

    def __init__(self, lag: int) -> None:
        super().__init__()
        self.lag, self.seen = lag, 0

    def push_frame(self, f) -> None:  # noqa: ANN001
        if f.speech and not self.speaking:
            self.seen += 1
            if self.seen > self.lag:
                self.speaking = True
                self.q.put_nowait(SimpleNamespace(type=VADEventType.START_OF_SPEECH))
        elif not f.speech and self.speaking:
            self.speaking = False
            self.q.put_nowait(SimpleNamespace(type=VADEventType.END_OF_SPEECH))


def _run_lag(pattern: str, lag: int, **kw) -> list[int]:
    clock = FakeClock()
    vad = SimpleNamespace(stream=lambda: LagVADStream(lag))
    gate = SpeechGate(vad, clock=clock, **kw)

    async def src():
        for i, c in enumerate(pattern):
            clock.t = i * FRAME_S
            yield _frame(i, c == "S")

    async def main():
        return [f.i async for f in gate.filter(src())]

    return asyncio.run(main())


def test_late_vad_keeps_word_start_with_default_preroll():
    lag = int(round(1.0 / FRAME_S))   # VAD meldet 1,0 s zu spät
    out = _run_lag("." * 30 + "S" * 20 + "." * 5, lag)
    assert 30 in out                  # erster Sprach-Frame (Wortanfang) geht an die STT


def test_positive_control_old_preroll_lost_word_start():
    lag = int(round(1.0 / FRAME_S))
    out = _run_lag("." * 30 + "S" * 20 + "." * 5, lag, preroll_s=0.5)
    assert 30 not in out              # mit 0,5 s Vorlauf war der Wortanfang weg
