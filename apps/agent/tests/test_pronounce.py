"""Aussprache-Tabelle für die TTS (pronounce.py): "gemergt" soll englisch klingen."""

from __future__ import annotations

import asyncio

import pytest

from agent import core, opvoice, pronounce
from agent import lang as call_lang


@pytest.mark.parametrize(("src", "want"), [
    ("Ich habe das gemergt.", "Ich habe das gemörtscht."),
    ("PR ist gemerged", "PR ist gemörtscht"),
    ("Soll ich mergen?", "Soll ich mörtschen?"),
    ("Er mergt gleich", "Er mörtscht gleich"),
    ("Merge ist durch", "Mörtsch ist durch"),
    ("der Merge-Konflikt", "der Mörtsch-Konflikt"),
    ("Gemergt! MERGEN", "Gemörtscht! MÖRTSCHEN"),
])
def test_de_respelled_case_preserving(src, want):
    assert pronounce.respell(src) == want


def test_word_boundary_only():
    # Merger/Emergency: kein ganzes Wort aus der Tabelle -> unverändert
    assert pronounce.respell("Merger und Emergency") == "Merger und Emergency"


def test_en_untouched():
    call_lang.set_current("en")
    assert pronounce.respell("I merged it, merge done, gemergt") == \
        "I merged it, merge done, gemergt"
    assert pronounce.respell("gemergt", lang="en") == "gemergt"


async def _run(chunks):
    async def gen():
        for c in chunks:
            yield c
    return "".join([c async for c in pronounce.tts_transform(gen())])


def test_stream_split_word():
    # LLM-Stream zerlegt das Wort: erst an der Wortgrenze ersetzen
    out = asyncio.run(_run(["Ich habe ge", "mer", "gt und ", "will mer", "gen"]))
    assert out == "Ich habe gemörtscht und will mörtschen"


def test_session_wires_transform_after_defaults():
    from agent import worker

    async def build():  # AgentSession braucht eine laufende Loop
        return list(worker.build_session().options.tts_text_transforms)
    tr = asyncio.run(build())
    assert tr.index(pronounce.tts_transform) > tr.index("filter_emoji") > tr.index("filter_markdown")


class _FakeStream:
    def __init__(self, sink):
        self.sink = sink

    def push_text(self, t):
        self.sink.append(t)

    def end_input(self):
        pass

    def __aiter__(self):
        return self

    async def __anext__(self):
        raise StopAsyncIteration


class _FakeTTS:
    def __init__(self):
        self.pushed: list[str] = []

    def stream(self):
        return _FakeStream(self.pushed)


def test_operator_voice_path_gets_respelling():
    # operator.say in Operator-Stimme: opvoice.tts_frames mit den Session-Transforms
    tts = _FakeTTS()

    async def go():
        async for _ in opvoice.tts_frames(tts, "Ist gemergt.", [pronounce.tts_transform]):
            pass
    asyncio.run(go())
    assert "".join(tts.pushed) == "Ist gemörtscht."


def test_display_text_untouched():
    # Anzeige/Transkript laufen über clean_spoken/transcription_node, nicht über die Tabelle
    assert "gemergt" in core.clean_spoken("Ich habe das gemergt.")
