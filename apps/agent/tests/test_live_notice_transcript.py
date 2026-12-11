"""Live: angewiesene Ansagen (speak_notice) landen mit ihrem festen Text in der Mitschrift,
auch wenn Gemini die Ausgabe-Transkription nur bruchstückhaft oder gar nicht liefert
(gemini-3.8-live, EN-Gruß 0/2/7 von 30 Zeichen; belegt mit tests/e2e/live_transcript_lang.py)."""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import PropertyMock, patch

from agent import lang as call_lang
from agent.relay import (
    NOTICE_ATTR,
    RelayAgent,
    live_notice_text,
    register_live_notice,
    speak_notice,
)


class Handle:
    def __init__(self) -> None:
        self.cbs: list = []
        self.interrupted = False

    def add_done_callback(self, cb) -> None:  # noqa: ANN001
        self.cbs.append(cb)

    def finish(self) -> None:
        for cb in self.cbs:
            cb(self)


class Session:
    def __init__(self) -> None:
        self.current_speech = None
        self.agent_state = "listening"
        self.calls: list[dict] = []

    def generate_reply(self, **kw):  # noqa: ANN003, ANN201
        self.calls.append(kw)
        h = Handle()
        self.last = h
        return h


async def _gen(chunks):  # noqa: ANN001, ANN202
    for c in chunks:
        await asyncio.sleep(0)
        yield c


def _run_node(session: Session, chunks: list[str]) -> list[str]:
    agent = RelayAgent(instructions="x", speakers=None)

    async def go():
        with patch.object(RelayAgent, "session", new_callable=PropertyMock, return_value=session):
            return [c async for c in agent.transcription_node(_gen(chunks), None)]
    return asyncio.run(go())


def test_speak_notice_live_registers_text_and_forgets_it_when_done():
    s = Session()
    call_lang.set_current("en")
    try:
        speak_notice(s, "Hi, I'm Delta. How can I help?", live=True)
    finally:
        call_lang.set_current("de")
    h = s.last
    s.current_speech = h
    assert live_notice_text(s) == "Hi, I'm Delta. How can I help?"
    assert "instructions" not in s.calls[0]                     # käme als role=model an (06.10.)
    assert s.calls[0]["user_input"].startswith("[System] System notice for the user.")
    h.finish()
    assert live_notice_text(s) is None and getattr(s, NOTICE_ATTR) == {}


def test_partial_gemini_transcript_is_replaced_by_the_notice_text(caplog):
    caplog.set_level(logging.INFO)
    s, h = Session(), Handle()
    register_live_notice(s, h, "Hi, I'm Delta. How can I help?")
    s.current_speech = h
    assert _run_node(s, ["Hi, I'", "m"]) == ["Hi, I'm Delta. How can I help?"]
    assert "Ansage-Text eingesetzt len=30" in caplog.text and "Delta" not in caplog.text.replace(
        "[live-transcript]", "")


def test_no_gemini_transcript_but_spoken_still_gives_the_line():
    s, h = Session(), Handle()
    register_live_notice(s, h, "Hallo, ich bin Delta. Wie kann ich helfen?")
    s.current_speech, s.agent_state = h, "speaking"
    assert _run_node(s, []) == ["Hallo, ich bin Delta. Wie kann ich helfen?"]
    s.agent_state = "listening"                       # nichts gesprochen, nichts gesendet: keine Zeile
    assert _run_node(s, []) == []


def test_other_speech_passes_through_unchanged():
    s, h = Session(), Handle()
    register_live_notice(s, h, "Hi, I'm Delta.")
    s.current_speech = SimpleNamespace()               # eine normale Antwort spielt gerade
    assert _run_node(s, ["Paris ", "is the capital."]) == ["Paris ", "is the capital."]
    s.current_speech = None
    assert _run_node(s, ["a", "b"]) == ["a", "b"]
