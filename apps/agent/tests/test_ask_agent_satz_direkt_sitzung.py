"""Gegen die echte livekit-Sitzung (kein Sim): ein Werkzeug spricht per session.say und wirft StopResponse.
Belegt die Mechanik, auf der relay.say_handoff_direct beruht: der Satz steht im Verlauf, und das Modell wird
nach dem Werkzeug NICHT noch einmal aufgerufen. Gegenprobe: ohne StopResponse gibt es den zweiten Aufruf."""

from __future__ import annotations

import asyncio
import uuid

from livekit.agents import Agent, AgentSession, StopResponse, function_tool, llm
from livekit.agents.llm import ChatChunk, ChoiceDelta, FunctionToolCall
from livekit.agents.types import DEFAULT_API_CONNECT_OPTIONS

SATZ = "Gebe ich an Claude weiter."


class ToolLLM(llm.LLM):
    """Erster Aufruf: nur der Werkzeug-Aufruf, kein Text. Jeder weitere: ein Satz (der zweite Modell-Aufruf)."""

    def __init__(self) -> None:
        super().__init__()
        self.calls = 0

    def chat(self, *, chat_ctx, tools=None, conn_options=DEFAULT_API_CONNECT_OPTIONS, **_kw):  # noqa: ANN001, ANN201
        self.calls += 1
        return _Stream(self, chat_ctx=chat_ctx, tools=tools or [], conn_options=conn_options)


class _Stream(llm.LLMStream):
    async def _run(self) -> None:
        if self._llm.calls == 1:
            delta = ChoiceDelta(role="assistant", tool_calls=[
                FunctionToolCall(name="ask_agent", arguments="{}", call_id="call_1")])
        else:
            delta = ChoiceDelta(role="assistant", content="Zweiter Modell-Aufruf.")
        self._event_ch.send_nowait(ChatChunk(id=str(uuid.uuid4()), delta=delta))


def _lauf(direkt: bool) -> tuple[int, list[str]]:
    async def run() -> tuple[int, list[str]]:
        model = ToolLLM()
        s = AgentSession(llm=model)

        @function_tool(name="ask_agent", description="hand over")
        async def ask_agent() -> str:
            if direkt:
                s.say(SATZ, allow_interruptions=True)
                raise StopResponse()
            return SATZ

        await s.start(Agent(instructions="x", tools=[ask_agent]))
        await asyncio.wait_for(s.run(user_input="Bitte prüf die Rechnungen."), 10)
        await asyncio.sleep(0.2)
        texts = [m.text_content for m in s.history.messages() if m.role == "assistant"]
        await s.aclose()
        return model.calls, texts

    return asyncio.run(run())


def test_direkt_kein_zweiter_modell_aufruf_und_satz_im_verlauf():
    calls, texts = _lauf(direkt=True)
    assert calls == 1, calls
    assert texts == [SATZ], texts


def test_gegenprobe_ohne_stopresponse_fragt_das_modell_noch_einmal():
    calls, texts = _lauf(direkt=False)
    assert calls == 2, calls
    assert texts == ["Zweiter Modell-Aufruf."], texts
