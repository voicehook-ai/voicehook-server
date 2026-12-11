"""LLM-Fehler beenden nie den Call (Prod 20.10.2026, tide-rapid-signal-T9LV: Gemini 402).

Gegen das echte livekit-agents 1.8.3: eine Fake-LLM wirft einen 402-artigen
APIStatusError (retryable=False). Die nackte AgentSession schließt beim 4. Fehler mit
CloseReason.ERROR (das war der Call-Abbruch), die Worker-Session nie; nach dem Fehler
antwortet sie normal, sobald das LLM wieder geht.
"""

from __future__ import annotations

import asyncio
import logging
import uuid

from livekit.agents import Agent, AgentSession, APIConnectionError, APIStatusError, llm
from livekit.agents.llm import ChatChunk, ChoiceDelta
from livekit.agents.types import DEFAULT_API_CONNECT_OPTIONS

from agent import llmguard
from agent.llmguard import KeepAliveSession, LLMFailureGuard


class FlakyLLM(llm.LLM):
    def __init__(self) -> None:
        super().__init__()
        self.exc: Exception | None = APIStatusError(
            "gemini llm: client error", status_code=402, retryable=False,
            body="Your prepayment credits are depleted")
        self.calls = 0

    def chat(self, *, chat_ctx, tools=None, conn_options=DEFAULT_API_CONNECT_OPTIONS, **_kw):  # noqa: ANN001
        self.calls += 1
        return _Stream(self, chat_ctx=chat_ctx, tools=tools or [], conn_options=conn_options)


class _Stream(llm.LLMStream):
    async def _run(self) -> None:
        if self._llm.exc is not None:
            raise self._llm.exc
        self._event_ch.send_nowait(ChatChunk(id=str(uuid.uuid4()),
                                             delta=ChoiceDelta(role="assistant", content="Hallo zurück")))


async def _turns(session: AgentSession, n: int) -> list[str]:
    """n Nutzer-Turns; liefert je Turn 'ok', 'fail' oder 'closed'."""
    out: list[str] = []
    for i in range(n):
        try:
            await asyncio.wait_for(session.run(user_input=f"frage {i}"), 5)
            out.append("ok")
        except RuntimeError:
            out.append("closed")
        except Exception:  # noqa: BLE001
            out.append("fail")
        await asyncio.sleep(0.05)
    return out


def _assistant_texts(session: AgentSession) -> list[str]:
    return [m.text_content for m in session.history.messages() if m.role == "assistant"]


def test_plain_agentsession_closes_on_repeated_402():
    """Repro (Stand main): livekit schließt die Session beim 4. unrecoverable LLM-Fehler."""

    async def run() -> list:
        s = AgentSession(llm=FlakyLLM())
        closed: list = []
        s.on("close", lambda ev: closed.append(getattr(ev.reason, "value", ev.reason)))
        await s.start(Agent(instructions="x"))
        await _turns(s, 5)
        return closed

    assert asyncio.run(run()) == ["error"]


def test_keepalive_session_survives_and_recovers():
    """Fix: 6x 402 und 2x 503 -> keine Session-Schließung; LLM wieder da -> normale Antwort."""

    async def run() -> tuple[list, list[str], list[str], list[str]]:
        fake = FlakyLLM()
        s = KeepAliveSession(llm=fake)
        closed: list = []
        s.on("close", lambda ev: closed.append(ev.reason))
        await s.start(Agent(instructions="x"))
        first = await _turns(s, 6)
        fake.exc = APIStatusError("server error", status_code=503, retryable=False)
        second = await _turns(s, 2)
        fake.exc = None
        third = await _turns(s, 2)
        texts = _assistant_texts(s)
        await s.aclose()
        return closed, first + second, third, texts

    closed, failing, recovered, texts = asyncio.run(run())
    assert closed == [] or closed[-1].value != "error"  # aclose am Ende ist kein Fehler-Ende
    assert "closed" not in failing
    assert recovered == ["ok", "ok"]
    assert texts[-1] == "Hallo zurück"


def test_positive_control_normal_turn():
    """Positivkontrolle: ohne Fehler antwortet die Worker-Session ganz normal."""

    async def run() -> tuple[list[str], list[str]]:
        fake = FlakyLLM()
        fake.exc = None
        s = KeepAliveSession(llm=fake)
        await s.start(Agent(instructions="x"))
        res = await _turns(s, 1)
        texts = _assistant_texts(s)
        await s.aclose()
        return res, texts

    res, texts = asyncio.run(run())
    assert res == ["ok"] and texts == ["Hallo zurück"]


def test_stt_tts_errors_still_use_livekit_path():
    """Nur LLM-Fehler werden geschluckt; STT/TTS laufen weiter über livekit."""
    calls: list = []

    class Err:
        type = "tts_error"
        recoverable = False

    orig = AgentSession._on_error
    try:
        AgentSession._on_error = lambda self, e: calls.append(e.type)  # type: ignore[method-assign]
        KeepAliveSession._on_error(object.__new__(KeepAliveSession), Err())  # type: ignore[arg-type]
        e = Err()
        e.type = "llm_error"
        KeepAliveSession._on_error(object.__new__(KeepAliveSession), e)  # type: ignore[arg-type]
        e2 = Err()
        e2.type = "realtime_model_error"
        KeepAliveSession._on_error(object.__new__(KeepAliveSession), e2)  # type: ignore[arg-type]
    finally:
        AgentSession._on_error = orig  # type: ignore[method-assign]
    assert calls == ["tts_error"]


def test_livekit_still_has_private_on_error():
    """Freshness: der Override greift nur, solange livekit `_on_error` so heißt und nutzt."""
    import inspect

    from livekit.agents.voice import agent_activity

    assert hasattr(AgentSession, "_on_error")
    assert "self._session._on_error(error)" in inspect.getsource(agent_activity.AgentActivity._on_error)


# -- LLMFailureGuard: Hinweissatz, Drossel, Alarm ------------------------------------------

class _Ev:
    def __init__(self, exc: Exception, *, recoverable: bool = False, typ: str = "llm_error") -> None:
        self.error = type("E", (), {"type": typ, "recoverable": recoverable, "error": exc})()


class _SpySession:
    def __init__(self) -> None:
        self.said: list[str] = []
        self.handlers: dict = {}

    def on(self, name, fn):  # noqa: ANN001
        self.handlers[name] = fn

    def say(self, text, **kw):  # noqa: ANN001
        assert kw.get("add_to_chat_ctx") is False  # nie in Deltas Verlauf (keine Wiederholung)
        self.said.append(text)


def _billing() -> APIStatusError:
    return APIStatusError("gemini llm: client error", status_code=402, retryable=False,
                          body="Your prepayment credits are depleted")


def test_guard_says_varied_throttled_and_alarms_once(caplog):
    now = [0.0]
    s = _SpySession()
    g = LLMFailureGuard(s, room="r-1", clock=lambda: now[0], has_agent=lambda: False).attach()
    with caplog.at_level(logging.WARNING, logger="voicehook.llmguard"):
        s.handlers["error"](_Ev(_billing()))
        s.handlers["error"](_Ev(_billing()))          # sofort danach: gedrosselt
        now[0] = 31.0
        s.handlers["error"](_Ev(_billing()))
        now[0] = 62.0
        s.handlers["error"](_Ev(APIConnectionError("timeout")))
    assert len(s.said) == 3
    assert len(set(s.said)) == 3                       # nie zweimal derselbe Satz in Folge
    assert all(t in llmguard.FALLBACK_SOLO_DE for t in s.said)
    billing = [r for r in caplog.records if "[llm-billing]" in r.getMessage()]
    assert len(billing) == 1 and billing[0].levelno == logging.ERROR
    msg = billing[0].getMessage()
    assert "r-1" in msg and "402" in msg
    assert "prepayment" not in caplog.text             # nur Metadaten, kein Fehlertext
    assert g.failures == 4


def test_guard_ignores_recoverable_and_non_llm():
    s = _SpySession()
    g = LLMFailureGuard(s).attach()
    s.handlers["error"](_Ev(_billing(), recoverable=True))
    s.handlers["error"](_Ev(_billing(), typ="tts_error"))
    assert s.said == [] and g.failures == 0 and not g.billing_alerted


def test_guard_solo_and_english_and_live(monkeypatch):
    s = _SpySession()
    LLMFailureGuard(s, has_agent=lambda: False).attach().on_error(_Ev(_billing()))
    assert s.said[0] in llmguard.FALLBACK_SOLO_DE
    monkeypatch.setattr(llmguard.call_lang, "_current", "en")
    s2 = _SpySession()
    LLMFailureGuard(s2, has_agent=lambda: False).attach().on_error(_Ev(_billing()))
    assert s2.said[0] in llmguard.FALLBACK_SOLO_EN
    s3 = _SpySession()
    LLMFailureGuard(s3, live=True).attach().on_error(_Ev(_billing(), typ="realtime_model_error"))
    assert s3.said == []                               # Live: kein TTS ohne Modell


def test_guard_silent_while_agent_connected(caplog):
    """Produktentscheidung 04.11.: Agent per Bridge arbeitet, Delta-LLM liefert 402 -> keine Störungsmeldung,
    Alarm im Log bleibt; geht der Agent, spricht Delta wieder den Solo-Satz."""
    agent = [True]
    now = [0.0]
    s = _SpySession()
    g = LLMFailureGuard(s, room="r-2", clock=lambda: now[0], has_agent=lambda: agent[0]).attach()
    with caplog.at_level(logging.WARNING, logger="voicehook.llmguard"):
        for i in range(4):
            now[0] = 40.0 * i
            s.handlers["error"](_Ev(_billing()))
    assert s.said == []
    assert g.failures == 4
    assert any("[llm-billing]" in r.getMessage() for r in caplog.records)
    agent[0] = False
    now[0] = 400.0
    s.handlers["error"](_Ev(_billing()))
    assert len(s.said) == 1 and s.said[0] in llmguard.FALLBACK_SOLO_DE


def test_resource_exhausted_is_billing():
    assert llmguard.is_billing_error(APIStatusError("429 RESOURCE_EXHAUSTED", status_code=429))
    assert not llmguard.is_billing_error(APIStatusError("server error", status_code=503))


def test_guard_say_failure_never_raises():
    class Boom(_SpySession):
        def say(self, text, **kw):  # noqa: ANN001
            raise RuntimeError("AgentSession isn't running")

    LLMFailureGuard(Boom()).on_error(_Ev(_billing()))  # darf nicht werfen


def test_worker_builds_keepalive_session():
    """Worker-Session ist die KeepAliveSession (Normal- und Live-Pfad nutzen build_session)."""
    from agent import worker as w

    async def _build():
        return w.build_session()

    assert isinstance(asyncio.run(_build()), KeepAliveSession)
