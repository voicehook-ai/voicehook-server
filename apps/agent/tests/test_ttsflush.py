"""Erster Satz früher an die TTS (ttsflush.py, Produktentscheidung 22.10.).

Gegen die echte Library (livekit-agents 1.8.3, StreamAdapter + blingfire): der erste fertige
Satz muss bei der TTS ankommen, BEVOR die LLM-Antwort zu Ende ist. Negativkontrolle: ohne
Flush hält der Satz-Tokenizer ihn bis zum Ende (das war der Prod-Befund tts > llm1)."""

from __future__ import annotations

import asyncio
import contextlib
from types import SimpleNamespace

import pytest
from livekit.agents import Agent, tts, utils
from livekit.agents.llm import ChatChunk, ChoiceDelta
from livekit.agents.types import DEFAULT_API_CONNECT_OPTIONS

from agent import ttsflush
from agent.outfilter import SpeechFilter

SR = 24000


# ----- ends_sentence ------------------------------------------------------------------

@pytest.mark.parametrize("text", [
    "Das ist der erste Satz.",
    "Claude baut gerade den Fix. ",
    "Soll ich das übernehmen?",
    "Das klappt jetzt wieder!",
    "Er sagte: »Das geht so.«",
    "Ich schaue gleich nach…",
])
def test_ends_sentence_yes(text):
    assert ttsflush.ends_sentence(text)


@pytest.mark.parametrize("text", [
    "Das ist der erste Satz",          # kein Satzzeichen
    "Ja.",                             # zu kurz, wartet wie bisher
    "Die Liste hat Punkt 1.",          # Zahlpunkt
    "Das kostet etwa 2.",              # Zahl, evtl. 2.5
    "Das sind Dinge wie z.B.",         # Abkürzung mit Punkt im Wort
    "Das dauert noch ca.",             # Abkürzung
    "Wir prüfen das bzw.",
    "Gespräch mit Dr.",
    "",
])
def test_ends_sentence_no(text):
    assert not ttsflush.ends_sentence(text)


def test_enabled_env(monkeypatch):
    monkeypatch.delenv(ttsflush.ENV, raising=False)
    assert ttsflush.enabled()
    monkeypatch.setenv(ttsflush.ENV, "0")
    assert not ttsflush.enabled()


# ----- SpeechFilter: Satzende genau am Chunk-Ende --------------------------------------

def _filter() -> SpeechFilter:
    return SpeechFilter(allow_wait=lambda: False, on_wait=lambda: None, on_content=lambda *_a: None)


def test_speechfilter_releases_sentence_at_chunk_end(monkeypatch):
    monkeypatch.delenv(ttsflush.ENV, raising=False)
    f = _filter()
    assert f.feed("Claude baut gerade den Fix.") == "Claude baut gerade den Fix."
    assert f.feed(" Danach testet er.") == " Danach testet er."


def test_speechfilter_holds_ambiguous_end(monkeypatch):
    monkeypatch.delenv(ttsflush.ENV, raising=False)
    f = _filter()
    assert f.feed("Es gibt Dinge wie z.B.") == ""
    assert f.feed(" Tests.") == "Es gibt Dinge wie z.B. "   # Trennung wie bisher erst am Leerraum


def test_speechfilter_env_off_waits_for_next_chunk(monkeypatch):
    """Negativkontrolle: ohne Feature wartet der Satz auf Leerraum (alter Stand)."""
    monkeypatch.setenv(ttsflush.ENV, "0")
    f = _filter()
    assert f.feed("Claude baut gerade den Fix.") == ""
    assert f.feed(" Danach").startswith("Claude baut")


# ----- flushing_tts_node gegen die echte Library ---------------------------------------

class _FakeTTS(tts.TTS):
    """Nicht-streamende TTS (wie Selfhost): notiert, wann welcher Text ankommt."""

    def __init__(self) -> None:
        super().__init__(capabilities=tts.TTSCapabilities(streaming=False), sample_rate=SR,
                         num_channels=1)
        self.calls: list[str] = []
        self.first = asyncio.Event()

    @property
    def model(self) -> str:
        return "fake"

    @property
    def provider(self) -> str:
        return "fake"

    def synthesize(self, text, *, conn_options=DEFAULT_API_CONNECT_OPTIONS):  # noqa: ANN001, ANN201
        self.calls.append(text)
        self.first.set()
        return _FakeChunked(tts=self, input_text=text, conn_options=conn_options)

    def _set_expressive(self, _on: bool) -> None:  # 1.8.3 ruft das am Session-TTS
        pass


class _FakeChunked(tts.ChunkedStream):
    async def _run(self, output_emitter) -> None:  # noqa: ANN001
        output_emitter.initialize(request_id=utils.shortuuid(), sample_rate=SR, num_channels=1,
                                  mime_type="audio/pcm")
        output_emitter.push(b"\x00\x00" * 480)
        output_emitter.flush()


def _agent(fake: _FakeTTS):
    activity = SimpleNamespace(
        tts=fake,
        _resolve_expressive_options=lambda: None,
        session=SimpleNamespace(conn_options=SimpleNamespace(tts_conn_options=DEFAULT_API_CONNECT_OPTIONS)),
    )
    return SimpleNamespace(_get_activity_or_raise=lambda: activity)


async def _first_sentence_before_llm_end(monkeypatch, *, on: bool, chunks: list[str]) -> tuple[bool, list[str]]:
    """Echte Kette wie in Prod: SpeechFilter (_clean_stream) -> Session-Transforms
    (tts_tag_filter, filter_markdown, filter_emoji, pronounce) -> RelayAgent.tts_node ->
    livekits Default-tts_node mit StreamAdapter + blingfire. `chunks` = LLM-Chunks des ersten
    Satzes; danach "denkt" das LLM, bis die TTS den ersten Satz hat (oder 1 s)."""
    from livekit.agents.voice.transcription.text_transforms import _apply_text_transforms

    from agent.relay import RelayAgent

    if on:
        monkeypatch.delenv(ttsflush.ENV, raising=False)
    else:
        monkeypatch.setenv(ttsflush.ENV, "0")
    fake = _FakeTTS()
    state: dict = {}
    filt = _filter()

    async def llm_text():
        for c in chunks:
            out = filt.feed(c)
            if out:
                yield out
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(fake.first.wait(), timeout=1.0)
        state["before"] = fake.first.is_set()
        out = filt.feed(" Danach testet er alles noch einmal.") + filt.flush()
        if out:
            yield out

    from agent.worker import tts_transforms

    text = _apply_text_transforms(llm_text(), tts_transforms())
    agent = _agent(fake)
    node = RelayAgent.tts_node(agent, text, None)
    frames = [f async for f in node]
    assert frames, "Audio muss rauskommen"
    return state["before"], fake.calls


@pytest.mark.parametrize("chunks", [
    ["Claude baut gerade ", "den Fix für die Anmeldung."],    # Chunk endet genau auf "."
    ["Claude baut gerade den Fix ", "für die Anmeldung. "],   # mit Leerzeichen
    ["Claude baut gerade den Fix für die Anmeldung. Da"],     # nächster Satz beginnt im Chunk
])
async def test_positive_control_first_sentence_reaches_tts_before_llm_ends(monkeypatch, chunks):
    before, calls = await _first_sentence_before_llm_end(monkeypatch, on=True, chunks=chunks)
    assert before is True
    assert calls[0].strip() == "Claude baut gerade den Fix für die Anmeldung."
    spoken = " ".join(c.strip() for c in calls)
    assert spoken.endswith("Danach testet er alles noch einmal.")
    assert "  " not in spoken


async def test_negative_control_feature_off_first_sentence_waits_for_llm_end(monkeypatch):
    """Alter Stand (Env aus): der fertige erste Satz hängt in Filter/Transforms/Tokenizer, bis
    die LLM-Antwort weitergeht oder endet (Prod: tts > llm1)."""
    before, calls = await _first_sentence_before_llm_end(
        monkeypatch, on=False, chunks=["Claude baut gerade ", "den Fix für die Anmeldung."])
    assert before is False
    assert calls


async def test_flush_would_drop_text_in_this_livekit_version():
    """Warum kein stream.flush() je Satz: livekit-agents 1.8.3 verwirft nach dem ersten
    Segment jeden weiteren Text (SynthesizeStream.push_text: Warnung + return)."""
    fake = _FakeTTS()
    adapter = tts.StreamAdapter(tts=fake)
    async with adapter.stream() as stream:
        stream.push_text("Claude baut gerade den Fix für die Anmeldung. ")
        stream.flush()
        stream.push_text("Danach testet er alles noch einmal. ")
        stream.end_input()
        async for _ in stream:
            pass
    await adapter.aclose()
    assert not any("Danach" in c for c in fake.calls)


def test_relay_tts_node_wraps_only_when_enabled(monkeypatch):
    from agent.relay import RelayAgent

    seen = {}
    monkeypatch.setattr(Agent.default, "tts_node", lambda _a, text, _ms: seen.setdefault("t", []).append(text))
    monkeypatch.delenv(ttsflush.ENV, raising=False)
    RelayAgent.tts_node(object(), "roh", None)
    monkeypatch.setenv(ttsflush.ENV, "0")
    RelayAgent.tts_node(object(), "roh", None)
    assert seen["t"][0] != "roh" and seen["t"][1] == "roh"


def test_google_tts_tokenizer_retains_format(monkeypatch):
    from agent import voice

    monkeypatch.delenv(ttsflush.ENV, raising=False)
    t = voice.build_tts(voice="de-DE-Chirp3-HD-Charon")
    assert t._opts.tokenizer._config.retain_format is True
    monkeypatch.setenv(ttsflush.ENV, "0")
    t = voice.build_tts(voice="de-DE-Chirp3-HD-Charon")
    assert t._opts.tokenizer._config.retain_format is False


async def test_pronounce_releases_word_with_punctuation(monkeypatch):
    from agent.pronounce import tts_transform

    monkeypatch.delenv(ttsflush.ENV, raising=False)
    gate = asyncio.Event()
    got: list[str] = []

    async def src():
        yield "Claude baut den Fix."
        await gate.wait()
        yield " Ende"

    async def run():
        async for c in tts_transform(src()):
            got.append(c)

    task = asyncio.create_task(run())
    await asyncio.sleep(0.05)
    assert "".join(got).endswith("Fix.")
    gate.set()
    await task


# ----- ttft: Chunks nicht in place leeren ----------------------------------------------

async def test_clean_stream_does_not_mutate_llm_chunks(monkeypatch):
    """livekits Metrik-Task liest dieselben Chunk-Objekte; ein in place geleerter Chunk (Satz
    noch im Filter) ließ die ttft-Uhr nie starten (Prod: ttft=-). Das Original bleibt roh."""
    from livekit.agents import llm

    from agent.tests.test_delta_core import _normal

    agent, _h = _normal()
    raw = [ChatChunk(id="1", delta=ChoiceDelta(role="assistant", content="Claude baut ")),
           ChatChunk(id="1", delta=ChoiceDelta(role="assistant", content="gerade den Fix. Gleich"))]

    async def fake_llm_node(_agent, ctx, _tools, _ms):
        for c in raw:
            yield c

    monkeypatch.setattr(Agent.default, "llm_node", fake_llm_node)
    ctx = llm.ChatContext.empty()
    ctx.add_message(role="system", content="KERN")
    ctx.add_message(role="user", content="hallo")
    out = [c async for c in agent.llm_node(ctx, [], None)]
    assert raw[0].delta.content == "Claude baut " and raw[0].has_response()   # Original unverändert
    text = "".join(c if isinstance(c, str) else (c.delta.content or "") for c in out)
    assert text.startswith("Claude baut gerade den Fix.")
