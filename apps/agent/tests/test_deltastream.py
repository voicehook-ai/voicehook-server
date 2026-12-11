"""Delta-Strom (Produktentscheidung 28.10.2026, Karte #21): Delta entscheidet je Update in einem LLM-Aufruf.

Repro-first je Verhalten:
  1. Update -> Entscheidung: jedes Deepgram-Final committet, Delta liefert eine Marke.
  2. Abbruch: neues Update während eines laufenden Aufrufs -> der alte zählt als abgebrochen, nichts stapelt.
  3. Router angesprochen -> [router]: Delta schweigt, Turn geht an die Operatoren; kein Adressierungs-Gate.
  4. Smalltalk -> [antwort]: Text ohne Marke an die TTS.
  5. Denkpause -> [schweigen]: nichts gesprochen, Turn bleibt offen, Stille entscheidet genau einmal neu.
Dazu: Barge-in über VAD im manual-Modus gegen das echte livekit, Schalter "off" = alter Pfad.
Keine Latenzzahlen (reale Latenz misst Inhaber im Testcall); synthetische Texte.
"""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace

import pytest
from livekit.agents import Agent, StopResponse, llm

from agent import addressing as adr
from agent import deltastream as dstream
from agent import lang as call_lang
from agent.deltastream import ANTWORT, KURZ, ROUTER, SCHWEIGEN, DeltaStream, FlagParser


@pytest.fixture(autouse=True)
def _ohne_mindeststille(monkeypatch, request):
    """Bestehende Tests prüfen die Entscheidungslogik ohne die Übergangs-Wartezeit (eigene Tests unten)."""
    if "mindeststille" not in request.node.name:
        monkeypatch.setenv("VOICEHOOK_DELTA_MIN_SILENCE_S", "0")


@pytest.fixture(autouse=True)
def _de(monkeypatch):  # noqa: ANN001, ANN202
    monkeypatch.setattr(call_lang, "_current", "de")
    adr.CONTEXT.reset()
    yield
    adr.CONTEXT.reset()


class _Fut:
    def __init__(self) -> None:
        self.cbs: list = []

    def add_done_callback(self, cb) -> None:  # noqa: ANN001
        self.cbs.append(cb)

    def done_(self) -> None:
        for cb in self.cbs:
            cb(self)


def _ds(**kw):  # noqa: ANN003, ANN202
    seen = {"commits": [], "redecide": 0, "closed": 0, "speaking": False}

    def commit():  # noqa: ANN202
        f = _Fut()
        seen["commits"].append(f)
        return f

    def redecide() -> None:
        seen["redecide"] += 1

    def close() -> None:
        seen["closed"] += 1

    ds = DeltaStream(commit=commit, redecide=redecide, agent_speaking=lambda: seen["speaking"],
                     on_close=close, model=lambda: "gemini-3.5-flash-lite", **kw)
    return ds, seen


def _u(ds, mid: str = "m1"):  # noqa: ANN001, ANN202
    """Nutzer-Nachricht des Commits, wie on_user_turn_completed sie markiert."""
    msg = SimpleNamespace(role="user", id=mid)
    ds.mark(msg)
    return msg


def _final(ds, seen) -> None:  # noqa: ANN001
    """Final kommt, Commit sofort fertig (letztes Final < 0,5 s, livekit wartet nicht)."""
    ds.on_transcript(final=True)
    if seen["commits"]:
        seen["commits"][-1].done_()


# ----- Marke -----
@pytest.mark.parametrize(("chunks", "flag", "text"), [
    (["[schweigen]"], SCHWEIGEN, ""),
    (["[antwort] Gern, ", "das mache ich."], ANTWORT, "Gern, "),
    (["[ku", "rz] Mhm."], KURZ, "Mhm."),
    (["[router]"], ROUTER, ""),
    (["  [Answer] Sure."], ANTWORT, "Sure."),
    (["[emo:happy][antwort] Hallo!"], ANTWORT, "[emo:happy]Hallo!"),   # visuelle Marke bleibt
    (["Ohne Marke geantwortet."], ANTWORT, "Ohne Marke geantwortet."),  # Modell vergaß die Marke
    (["[Projekt X] ist fertig."], ANTWORT, "[Projekt X] ist fertig."),  # Klammertext, keine Marke
])
def test_flag_parser(chunks, flag, text) -> None:  # noqa: ANN001
    p = FlagParser()
    got, out = None, ""
    for c in chunks:
        f, t = p.feed(c)
        if f is not None and got is None:
            got, out = f, t
    assert got == flag and out == text


def test_flag_parser_empty_stream_is_silence() -> None:
    p = FlagParser()
    assert p.feed("  ") == (None, "")
    assert p.flush() == (SCHWEIGEN, "")


# ----- 1. Update -> Entscheidung, 4. Smalltalk -> antwort -----
def test_final_commits_and_answer_closes_turn(caplog) -> None:  # noqa: ANN001
    caplog.set_level(logging.INFO, logger="voicehook.deltastream")
    ds, seen = _ds()
    ds.on_user_state(speaking=True)
    _final(ds, seen)
    assert len(seen["commits"]) == 1
    assert ds.claim([_u(ds)]) is True
    n = ds.start()
    ds.decided(n, ANTWORT)
    assert seen["closed"] == 1 and not ds.turn_open
    line = next(r.getMessage() for r in caplog.records if "turn zu=" in r.getMessage())
    assert "aufrufe=1 abgebrochen=0 flags=antwort" in line
    assert "Ohne" not in line   # nur Zahlen


def test_interim_alone_is_no_update() -> None:
    ds, seen = _ds()
    ds.on_user_state(speaking=True)
    ds.on_transcript(final=False)
    ds.on_transcript(final=False)
    assert seen["commits"] == []


# ----- 2. Abbruch bei neuem Update -----
def test_new_update_aborts_running_call_no_stacking() -> None:
    ds, seen = _ds()
    ds.on_user_state(speaking=True)
    _final(ds, seen)
    assert ds.claim([_u(ds)])
    n1 = ds.start()
    _final(ds, seen)                       # Nutzer spricht weiter: neues Final
    assert len(seen["commits"]) == 2       # livekit unterbricht die alte Antwort (source user_turn)
    assert ds.claim([_u(ds)])
    n2 = ds.start()
    ds.decided(n1, ANTWORT)                # zu spät: überholt, zählt nicht
    assert seen["closed"] == 0 and ds.inflight == n2
    ds.abort(n1)                           # alter Stream wird geschlossen
    assert ds.aborted == 1 and ds.calls == 2


async def test_wrap_abort_counts_and_closes_inner() -> None:
    ds, _seen = _ds()
    closed = []

    async def inner():  # noqa: ANN202
        try:
            yield "[ant"
            yield "wort] Eins. "
            yield "Zwei."
        finally:
            closed.append(1)

    n = ds.start()
    gen = ds.wrap(inner(), n)
    assert await gen.__anext__() == "Eins. "
    await gen.aclose()                     # Abbruch von außen vor dem Ende
    assert closed == [1]
    assert ds.inflight is None and ds.aborted == 0 and _seen["closed"] == 1   # Marke kam schon: entschieden

    hang = asyncio.Event()

    async def slow():  # noqa: ANN202
        yield "[ant"                       # Marke noch nicht ganz da
        await hang.wait()                  # LLM rechnet noch
        yield "wort] zu spät"

    n = ds.start()
    gen = ds.wrap(slow(), n)
    task = asyncio.ensure_future(gen.__anext__())
    await asyncio.sleep(0.01)
    task.cancel()                          # livekit bricht die Antwort ab (neues Update)
    with pytest.raises(asyncio.CancelledError):
        await task
    await gen.aclose()
    assert ds.aborted == 1 and ds.inflight is None and _seen["closed"] == 1   # abgebrochen, nicht entschieden


async def test_wrap_silence_returns_at_once_and_drains_in_background() -> None:
    """schweigen: sofort nichts mehr weiterreichen; der Rest wird im Hintergrund zu Ende gelesen
    (Gemini meldet cached_content_token_count erst im letzten Chunk) und danach geschlossen."""
    ds, seen = _ds()
    pulled, closed = [], []
    gate = asyncio.Event()

    async def inner():  # noqa: ANN202
        try:
            for c in ("[schwei", "gen]"):
                pulled.append(c)
                yield c
            await gate.wait()              # Modell rechnet noch, letzter Chunk mit usage kommt später
            pulled.append("usage")
            yield ""
        finally:
            closed.append(1)

    ds.on_user_state(speaking=True)
    ds.on_transcript(final=True)
    n = ds.start()
    out = [c async for c in ds.wrap(inner(), n)]   # kehrt zurück, ohne auf das Stream-Ende zu warten
    assert out == [] and pulled == ["[schwei", "gen]"] and closed == []
    assert ds.last_flag == SCHWEIGEN and ds.turn_open and seen["closed"] == 0
    gate.set()
    for _ in range(5):
        await asyncio.sleep(0)
    assert pulled[-1] == "usage" and closed == [1] and not ds._drains


async def test_wrap_router_drains_chat_chunks() -> None:
    ds, seen = _ds()
    pulled = []

    def chunk(text: str):  # noqa: ANN202
        return llm.ChatChunk(id="c", delta=llm.ChoiceDelta(role="assistant", content=text))

    async def inner():  # noqa: ANN202
        for c in ("[router]", ""):
            pulled.append(c)
            yield chunk(c)

    n = ds.start()
    out = [c async for c in ds.wrap(inner(), n)]
    assert out == [] and seen["closed"] == 1
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert pulled == ["[router]", ""]


async def test_wrap_chat_chunks_strip_flag() -> None:
    ds, _seen = _ds()

    def chunk(text: str):  # noqa: ANN202
        return llm.ChatChunk(id="c", delta=llm.ChoiceDelta(role="assistant", content=text))

    async def inner():  # noqa: ANN202
        yield chunk("[kurz]")
        yield chunk(" Mhm.")

    n = ds.start()
    out = [c.delta.content async for c in ds.wrap(inner(), n)]
    assert "".join(out) == "Mhm." and ds.last_flag == KURZ


# ----- 3. Router angesprochen -> übergeben -----
def test_router_flag_closes_turn_and_forwards() -> None:
    ds, seen = _ds()
    ds.on_user_state(speaking=True)
    _final(ds, seen)
    ds.claim([_u(ds)])
    ds.decided(ds.start(), ROUTER)
    assert seen["closed"] == 1     # Weiterleitung an die Operatoren (worker._ops_turn_flush)


# ----- 5. Denkpause -> schweigen, Stille entscheidet einmal neu -----
def test_thinking_pause_silence_then_redecide_once() -> None:
    ds, seen = _ds()
    ds.on_user_state(speaking=True)
    _final(ds, seen)                               # "Ich wollte noch ..." (Satz läuft)
    ds.claim([_u(ds)])
    ds.decided(ds.start(), SCHWEIGEN)              # Aufruf lief, während er sprach
    assert seen["redecide"] == 0 and seen["closed"] == 0
    ds.on_user_state(speaking=False)               # VAD-Stille beginnt, kein neuer Text
    assert seen["redecide"] == 1 and len(seen["commits"]) == 1
    assert ds.claim([SimpleNamespace(role="system", text_content=dstream.REDECIDE)])
    n = ds.start()
    assert ds.call_silent is True
    ds.decided(n, SCHWEIGEN)                       # Denkpause: weiter schweigen
    ds.on_user_state(speaking=True)
    ds.on_user_state(speaking=False)               # noch eine Stille ohne Text: keine Schleife
    assert seen["redecide"] == 1 and seen["closed"] == 0 and ds.turn_open


def test_silence_during_call_redecides_after_flag() -> None:
    ds, seen = _ds()
    ds.on_user_state(speaking=True)
    _final(ds, seen)
    ds.claim([_u(ds)])
    n = ds.start()
    ds.on_user_state(speaking=False)               # Stille, während der Aufruf läuft: kein Abbruch
    assert seen["redecide"] == 0 and len(seen["commits"]) == 1
    ds.decided(n, SCHWEIGEN)                       # Aufruf nahm "spricht noch" an -> neu mit Stille
    assert seen["redecide"] == 1


def test_silence_with_pending_interim_commits() -> None:
    ds, seen = _ds()
    ds.on_user_state(speaking=True)
    ds.on_transcript(final=False)
    ds.on_user_state(speaking=False)               # Stille mit offenem Interim: livekit sammelt das Final ein
    assert len(seen["commits"]) == 1 and ds.committing
    ds.on_transcript(final=True)                   # genau dieses Final gehört zum Commit
    seen["commits"][-1].done_()
    assert len(seen["commits"]) == 1


# ----- hörbare Ausgabe: Update wartet, Barge-in nur per VAD -----
def test_update_waits_for_audible_output() -> None:
    ds, seen = _ds()
    seen["speaking"] = True
    ds.on_user_state(speaking=True)
    ds.on_transcript(final=True)                   # "Mhm" während der Router spricht
    assert seen["commits"] == [] and ds.deferred
    seen["speaking"] = False
    ds.on_agent_state(speaking=False)              # Ausgabe zu Ende (oder per VAD unterbrochen)
    assert len(seen["commits"]) == 1


# ----- Aufrufe je Turn (Kostenformel) -----
def test_calls_per_turn_typical_sentence(caplog) -> None:  # noqa: ANN001
    """Drei Final-Segmente + Stille: 3 Commits, 2 davon abgebrochen, eine Nach-Entscheidung."""
    caplog.set_level(logging.INFO, logger="voicehook.deltastream")
    ds, seen = _ds()
    ds.on_user_state(speaking=True)
    prev = None
    for _ in range(3):
        _final(ds, seen)
        ds.claim([_u(ds)])
        n = ds.start()
        if prev is not None:
            ds.abort(prev)
        prev = n
    ds.decided(prev, SCHWEIGEN)
    ds.on_user_state(speaking=False)
    ds.claim([SimpleNamespace(role="system", text_content=dstream.REDECIDE)])
    ds.decided(ds.start(), ANTWORT)
    line = next(r.getMessage() for r in caplog.records if "turn zu=" in r.getMessage())
    assert "aufrufe=4 abgebrochen=2 flags=schweigen,antwort" in line
    # Tokens je Aufruf: eigene Zeile, auch nach dem Turn-Ende (Metrik kommt am Stream-Ende)
    ds.on_metrics(SimpleNamespace())                               # keine LLMMetrics: ignoriert
    m = type("LLMMetrics", (), {"prompt_tokens": 4000, "prompt_cached_tokens": 3500, "completion_tokens": 2})
    ds.on_metrics(m())
    calls = [r.getMessage() for r in caplog.records if "] aufruf in=" in r.getMessage()]
    assert len(calls) == 1 and "in=4000 cache=3500 out=2" in calls[0]
    # Kostenformel: (Input - Cache) x Input + Cache x Cache-Preis + Ausgabe x Output, Preise aus live.LLM_PRICES
    from agent.live import llm_prices
    p_in, p_out, p_cache = llm_prices("gemini-3.5-flash-lite")
    assert f"usd={500 * p_in + 3500 * p_cache + 2 * p_out:.5f}" in calls[0]
    assert "KOSTEN" not in caplog.text


def test_claim_ignores_other_generate_reply() -> None:
    ds, seen = _ds()
    assert ds.claim([_u(ds)]) is False          # kein Update angestoßen
    ds.on_user_state(speaking=True)
    _final(ds, seen)
    assert ds.claim([SimpleNamespace(role="user"), SimpleNamespace(role="system", text_content="Sag X.")]) is False
    _final(ds, seen)
    ds.unclaim()                                                      # Befehl hat den Turn erledigt
    assert ds.claim([_u(ds)]) is False
    _final(ds, seen)
    m = _u(ds, "m7")
    extra = SimpleNamespace(role="system", text_content="Ausdrucks-Hinweis")   # livekit hängt Zeilen an
    assert ds.claim([m, extra]) is True
    _final(ds, seen)
    _u(ds, "m8")
    assert ds.claim([SimpleNamespace(role="user", id="alt")]) is False         # andere Nachricht: kein Update


def test_switch(monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.delenv(dstream.ENV, raising=False)
    assert dstream.enabled() is True
    for off in ("0", "off", "false", "no", "aus"):
        monkeypatch.setenv(dstream.ENV, off)
        assert dstream.enabled() is False
    monkeypatch.setenv(dstream.ENV, "1")
    assert dstream.enabled() is True


# ----- Relay: kein Gate vor Delta, Hinweis + Marke im selben Aufruf -----
def _relay_ds():  # noqa: ANN202
    from agent.tests.test_address_priority import CL, _part, _world

    session, agent, room, h = _world()
    room.remote_participants = {CL: _part(CL, "VH-Promo"), "gast-1": _part("gast-1", human_name="Inhaber")}
    ds, seen = _ds()
    agent.delta_stream = ds
    flushed = []
    agent.operator_user_turn = lambda: flushed.append(1)
    agent.on_delta_addressed = lambda text: False
    return session, agent, ds, seen, flushed


async def test_relay_router_addressed_no_gate_delta_decides(caplog) -> None:  # noqa: ANN001
    from agent.tests.test_address_priority import _Msg

    caplog.set_level("INFO")
    _s, agent, ds, _seen, flushed = _relay_ds()
    await agent.on_user_turn_completed(None, _Msg("Router, kannst du die STT prüfen?"))   # kein StopResponse
    assert "Delta schweigt" not in caplog.text
    assert flushed == []          # Weiterleitung erst, wenn Delta entschieden hat


async def test_relay_old_path_positive_control(caplog) -> None:  # noqa: ANN001
    """Ohne Strom (Schalter off): dasselbe Gate wie bisher."""
    from agent.tests.test_address_priority import _Msg

    caplog.set_level("INFO")
    _s, agent, _ds_, _seen, flushed = _relay_ds()
    agent.delta_stream = None
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(None, _Msg("Router, kannst du die STT prüfen?"))
    assert "Agent angesprochen" in caplog.text and "Delta schweigt" in caplog.text
    assert flushed == [1]


async def test_relay_command_closes_turn() -> None:
    from agent.tests.test_address_priority import _Msg

    _s, agent, ds, seen, _flushed = _relay_ds()
    ds.on_transcript(final=True)
    agent.operator_lang_voice = lambda text: True        # fester Befehl (Sprachwechsel)
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(None, _Msg("sprich Englisch"))
    assert seen["closed"] == 1 and ds.want is False


async def _run_llm(agent, monkeypatch, out: list[str], user: str = "Wie geht's dir heute?"):  # noqa: ANN001, ANN202
    seen: dict = {}

    async def fake_llm_node(_agent, ctx, _tools, _ms):  # noqa: ANN001, ANN202
        seen["items"] = list(ctx.items)
        for c in out:
            yield c

    monkeypatch.setattr(Agent.default, "llm_node", fake_llm_node)
    ctx = llm.ChatContext.empty()
    msg = ctx.add_message(role="user", content=user)
    if agent.delta_stream is not None:
        agent.delta_stream.mark(msg)         # wie on_user_turn_completed nach dem Commit
    got = [c async for c in agent.llm_node(ctx, [], None)]
    return "".join(c if isinstance(c, str) else (c.delta.content or "") for c in got), seen.get("items", [])


async def test_relay_smalltalk_answer_spoken_without_mark(monkeypatch) -> None:  # noqa: ANN001
    _s, agent, ds, seen, _f = _relay_ds()
    ds.on_user_state(speaking=True)
    _final(ds, seen)
    text, items = await _run_llm(agent, monkeypatch, ["[antwort] Mir geht's gut, ", "danke."])
    assert text == "Mir geht's gut, danke."
    hint = items[-1]
    assert hint.id == dstream.HINT_ID and "[schweigen]" in hint.text_content and "spricht gerade noch" in hint.text_content
    assert seen["closed"] == 1


async def test_relay_router_flag_silent(monkeypatch) -> None:  # noqa: ANN001
    _s, agent, ds, seen, _f = _relay_ds()
    _final(ds, seen)
    text, _items = await _run_llm(agent, monkeypatch, ["[router]"], user="Router, schau dir das an.")
    assert text == "" and seen["closed"] == 1


async def test_relay_no_update_no_mark(monkeypatch) -> None:  # noqa: ANN001  Positivkontrolle
    """Kein Update angestoßen (z. B. Ansage per generate_reply): normaler Aufruf ohne Hinweis."""
    _s, agent, _ds_, _seen, _f = _relay_ds()
    text, items = await _run_llm(agent, monkeypatch, ["Hallo zusammen."])
    assert text == "Hallo zusammen." and not any(getattr(i, "id", None) == dstream.HINT_ID for i in items)


# ----- livekit: Barge-in über VAD im manual-Modus (echte Library) -----
def test_install_vad_barge_in_manual_mode() -> None:
    from livekit.agents.voice import agent_activity

    dstream.install()
    dstream.install()                                  # idempotent
    fn = agent_activity.AgentActivity.on_vad_inference_done
    assert fn._vh_stream is True
    hits = []
    fake = SimpleNamespace(_turn_detection="manual", _interruption_by_audio_activity_enabled=False,
                           _session=SimpleNamespace(options=SimpleNamespace(interruption={"min_duration": 1.0}),
                                                    agent_state="thinking"),
                           _interrupt_by_audio_activity=lambda: hits.append(1), min_endpointing_delay=0.0,
                           _user_silence_event=asyncio.Event())
    fn(fake, SimpleNamespace(speech_duration=0.4, speaking=True, raw_accumulated_silence=0.0))
    assert hits == [] and not fake._user_silence_event.is_set()      # kurzes Klopfen: kein Abbruch
    fn(fake, SimpleNamespace(speech_duration=1.2, speaking=True, raw_accumulated_silence=0.0))
    assert hits == []                      # Antwort entschieden, noch stumm: wartet auf die Stille
    fake._session.agent_state = "speaking"
    fn(fake, SimpleNamespace(speech_duration=1.2, speaking=True, raw_accumulated_silence=0.0))
    assert hits == [1] and fake._interruption_by_audio_activity_enabled is True   # hörbar: Barge-in
    fn(fake, SimpleNamespace(speech_duration=1.2, speaking=False, raw_accumulated_silence=0.3))
    assert fake._user_silence_event.is_set()


def test_build_session_stream_is_manual(monkeypatch) -> None:  # noqa: ANN001
    import agent.worker as w

    monkeypatch.delenv("VOICEHOOK_PIPELINE", raising=False)
    monkeypatch.delenv(dstream.ENV, raising=False)
    seen = {}
    monkeypatch.setattr(w, "KeepAliveSession", lambda **kw: seen.update(kw) or "S")
    for k, v in (("build_stt", "STT"), ("build_tts", "TTS"), ("build_llm", "LLM")):
        monkeypatch.setattr(w, k, lambda v=v, **_: v)
    called = []
    monkeypatch.setattr(w, "build_turn_detector", lambda: called.append("eot") or "EOT")
    monkeypatch.setattr(w, "install_capped_dynamic_endpointing", lambda: called.append("cap"))
    from agent import noiseturn
    monkeypatch.setattr(noiseturn, "install", lambda: called.append("noise"))
    w.build_session()
    th = seen["turn_handling"]
    assert th["turn_detection"] == "manual" and th["endpointing"]["min_delay"] == 0.0
    assert th["interruption"]["min_duration"] == 1.0          # Barge-in-Schwelle unverändert
    assert called == []                                       # kein Detektor, keine Notbremse, kein Geräusch-Gate
    monkeypatch.setenv(dstream.ENV, "off")                    # Positivkontrolle: alter Pfad 1:1
    w.build_session()
    assert seen["turn_handling"]["turn_detection"] == "EOT" and called == ["cap", "noise", "eot"]


# ----- Kosten: Satz läuft -> kein LLM-Aufruf -----
@pytest.mark.parametrize(("text", "end"), [
    ("Ich wollte noch sagen, dass", False), ("und dann", False), ("", False), (None, False),
    ("Wie spät ist es?", True), ("Das war's.", True), ("Super!", True), ('Er sagte "Stopp."', True),
    ("Ich weiß nicht…", True), ("Okay. ", True),
])
def test_ends_sentence(text, end) -> None:  # noqa: ANN001
    assert dstream.ends_sentence(text) is end


def test_continues_needs_speech_and_open_sentence() -> None:
    ds, _seen = _ds()
    assert ds.continues("und dann") is False          # Stille: immer entscheiden
    ds.on_user_state(speaking=True)
    assert ds.continues("und dann") is True
    assert ds.continues("Wie spät ist es?") is False  # Satzzeichen: entscheiden wie bisher


def test_skip_then_silence_redecides_once(caplog) -> None:  # noqa: ANN001
    """Teiltext ohne Satzzeichen, er spricht: kein Aufruf; Stille -> genau eine Nach-Entscheidung.
    Vorher 2 Aufrufe (schweigen + Nach-Entscheidung), jetzt 1."""
    caplog.set_level(logging.INFO, logger="voicehook.deltastream")
    ds, seen = _ds()
    ds.on_user_state(speaking=True)
    _final(ds, seen)
    assert ds.claim([_u(ds)])
    ds.skip()
    assert ds.calls == 0 and ds.last_flag == SCHWEIGEN and ds.turn_open and seen["closed"] == 0
    ds.on_user_state(speaking=False)
    assert seen["redecide"] == 1
    ds.claim([SimpleNamespace(role="system", text_content=dstream.REDECIDE)])
    ds.decided(ds.start(), ANTWORT)
    line = next(r.getMessage() for r in caplog.records if "turn zu=" in r.getMessage())
    assert "aufrufe=1 abgebrochen=0 flags=schweigen,antwort" in line
    assert "ohne_llm grund=satz_laeuft" in caplog.text


def test_skip_supersedes_running_call() -> None:
    ds, seen = _ds()
    ds.on_user_state(speaking=True)
    _final(ds, seen)
    ds.claim([_u(ds)])
    n1 = ds.start()
    _final(ds, seen)
    ds.claim([_u(ds)])
    ds.skip()                                  # Commit bricht n1 ab (livekit), kein neuer Aufruf
    ds.decided(n1, ANTWORT)                    # zu spät: überholt
    assert ds.inflight is None and ds.aborted == 1 and seen["closed"] == 0


def test_sum_line_ct_per_minute(caplog, monkeypatch) -> None:  # noqa: ANN001
    """Je Aufruf laufende Summe des Calls: ct/Min Kundenpreis = abgerechnete USD x Kurs x Faktor x MwSt."""
    caplog.set_level(logging.INFO, logger="voicehook.deltastream")
    monkeypatch.delenv("VOICEHOOK_LLM_CACHE_DISCOUNT", raising=False)
    ds, _seen = _ds()
    ds.t0 -= 60.0                              # eine Minute Call
    m = type("LLMMetrics", (), {"prompt_tokens": 10000, "prompt_cached_tokens": 4000, "completion_tokens": 0,
                                "total_tokens": 10000, "metadata": None})
    ds.on_metrics(m())
    line = next(r.getMessage() for r in caplog.records if "] summe " in r.getMessage())
    from agent.billing import pricing
    from agent.live import llm_prices
    p_in, _p_out, _p_cache = llm_prices("gemini-3.5-flash-lite")
    billed = 10000 * p_in                      # ohne Cache-Rabatt abgerechnet (Default)
    kunde = billed * pricing.usd_eur() * pricing.factor("normal") * (1 + pricing.vat_rate()) * 100
    assert "aufrufe=1 ohne_llm=0 in_je=10000 cache_anteil=0.40" in line
    assert f"ct_min_kunde={kunde:.2f}" in line and f"usd_abgerechnet={billed:.4f}" in line


async def test_relay_open_sentence_no_llm_call(monkeypatch) -> None:  # noqa: ANN001
    _s, agent, ds, seen, _f = _relay_ds()
    ds.on_user_state(speaking=True)
    _final(ds, seen)
    called = []

    async def fake_llm_node(_agent, ctx, _tools, _ms):  # noqa: ANN001, ANN202
        called.append(1)
        yield "[schweigen]"

    monkeypatch.setattr(Agent.default, "llm_node", fake_llm_node)
    ctx = llm.ChatContext.empty()
    ds.mark(ctx.add_message(role="user", content="Ich wollte dich noch fragen, ob"))
    got = [c async for c in agent.llm_node(ctx, [], None)]
    assert got == [] and called == [] and ds.last_flag == SCHWEIGEN and ds.sum_skipped == 1


async def test_relay_finished_sentence_while_speaking_calls_llm(monkeypatch) -> None:  # noqa: ANN001
    """Positivkontrolle: Satzzeichen am Ende, VAD spricht noch -> Aufruf wie bisher (frühe Antwort)."""
    _s, agent, ds, seen, _f = _relay_ds()
    ds.on_user_state(speaking=True)
    _final(ds, seen)
    text, _items = await _run_llm(agent, monkeypatch, ["[antwort] Gern."], user="Kannst du mir helfen?")
    assert text == "Gern." and ds.sum_skipped == 0 and ds.calls == 0 and seen["closed"] == 1


def test_stille_holt_letztes_wort_vor_der_entscheidung():
    """Bug 29.10. ("Session watcher" ohne "watcher", Äußerung zerstückelt): Stille vor dem
    letzten Final. Jetzt: Finalize anstoßen, entschieden wird mit dem nachgereichten Final."""
    from agent import deltastream as ds

    commits, flushes = [], []
    s = ds.DeltaStream(commit=lambda: commits.append(1), redecide=lambda: None,
                       agent_speaking=lambda: False, flush=lambda: flushes.append(1) or True)
    s.on_user_state(speaking=True)
    s.on_transcript(final=True)          # "Session"
    n = len(commits)
    s.on_user_state(speaking=False)      # VAD: Stille, "watcher" noch nicht final
    assert flushes == [1] and len(commits) == n and s.await_final
    s.on_transcript(final=True)          # "watcher" nach Finalize
    assert len(commits) == n + 1 and not s.await_final


def test_stille_ohne_nachzuegler_entscheidet_bei_filter_schluss():
    from agent import deltastream as ds

    commits = []
    s = ds.DeltaStream(commit=lambda: commits.append(1), redecide=lambda: None,
                       agent_speaking=lambda: False, flush=lambda: True)
    s.on_user_state(speaking=True)
    s.on_transcript(final=False)
    s.on_user_state(speaking=False)
    assert not commits and s.await_final
    s.on_gate_closed()                   # nichts kam nach: jetzt entscheiden
    assert commits == [1] and not s.await_final


def test_weiterreden_bricht_warten_ab_ohne_flush_wie_bisher():
    from agent import deltastream as ds

    commits = []
    s = ds.DeltaStream(commit=lambda: commits.append(1), redecide=lambda: None, agent_speaking=lambda: False)
    s.on_user_state(speaking=True)
    s.on_transcript(final=False)
    s.on_user_state(speaking=False)      # ohne Strom mit Filter: sofort wie bisher
    assert commits == [1]


async def test_router_uebergabe_sagt_kurz_bescheid():
    """Produktentscheidung 29.10. (Karte 15): bei Übergabe an den Router sagt Delta kurz, dass er weitergibt."""
    from agent import deltastream as ds

    async def llm():
        yield "[router]"
        yield " rest, der nie gesprochen wird"

    s = ds.DeltaStream(commit=lambda: None, redecide=lambda: None, agent_speaking=lambda: False,
                       router_ack=lambda: "Ich gebe das an den Router weiter.")
    s.inflight = 1
    out = [x async for x in s.wrap(llm(), 1)]
    assert out == ["Ich gebe das an den Router weiter."]
    s2 = ds.DeltaStream(commit=lambda: None, redecide=lambda: None, agent_speaking=lambda: False)
    s2.inflight = 1
    assert [x async for x in s2.wrap(llm(), 1)] == []          # Positivkontrolle: ohne ack still


async def test_router_ansage_nur_bei_erster_uebergabe_in_folge():
    """Produktentscheidung 06.11.: dieselbe Ansage bei jeder Übergabe in Folge war "ganz ganz nervig"."""
    from agent import deltastream as ds

    async def llm(mark="[router]"):
        yield mark
        yield " text"

    s = ds.DeltaStream(commit=lambda: None, redecide=lambda: None, agent_speaking=lambda: False,
                       router_ack=lambda: "Ich gebe das an den Router weiter.")
    s.inflight = 1
    assert [x async for x in s.wrap(llm(), 1)] == ["Ich gebe das an den Router weiter."]
    s.inflight = 2
    assert [x async for x in s.wrap(llm(), 2)] == []            # zweite Übergabe in Folge: still
    s.decided(None, ds.ANTWORT)                                 # Delta antwortet selbst
    s.inflight = 3
    assert [x async for x in s.wrap(llm(), 3)] == ["Ich gebe das an den Router weiter."]
    s._acked_at -= ds.ROUTER_ACK_GAP_S + 1                      # lange keine Übergabe
    s.inflight = 4
    assert [x async for x in s.wrap(llm(), 4)] == ["Ich gebe das an den Router weiter."]


async def test_mindeststille_entscheidet_erst_nach_einer_sekunde(monkeypatch):
    """Produktentscheidung 29.10. (Übergang): Delta entscheidet erst nach >= 1 s Stille, nie während er spricht."""
    import asyncio

    from agent import deltastream as ds

    monkeypatch.setenv(ds.ENV_MIN_SILENCE, "0.3")
    commits = []
    s = ds.DeltaStream(commit=lambda: commits.append(1), redecide=lambda: None, agent_speaking=lambda: False)
    s.on_user_state(speaking=True)
    s.on_transcript(final=True)                 # Teiltext mitten im Sprechen
    assert commits == []
    s.on_user_state(speaking=False)             # Stille beginnt
    assert commits == []                        # noch nicht 0,3 s still
    await asyncio.sleep(0.15)
    s.on_user_state(speaking=True)              # spricht weiter: Wartezeit verfällt
    s.on_user_state(speaking=False)
    await asyncio.sleep(0.2)
    assert commits == []
    await asyncio.sleep(0.2)
    assert commits == [1]                       # nach 0,3 s Stille genau eine Entscheidung


async def test_mindeststille_final_in_kurzer_sprechphase_bleibt_nicht_haengen(monkeypatch):
    """Bug 29.10. (pulse-pulse-drift-7AU6): VAD flattert (still -> spricht 50 ms -> still), das Final
    kommt in der kurzen Sprechphase. Danach wartete jede Stille auf ein Finalize, Delta schwieg."""
    import asyncio

    from agent import deltastream as ds

    monkeypatch.setenv(ds.ENV_MIN_SILENCE, "0.2")
    commits = []
    s = ds.DeltaStream(commit=lambda: commits.append(1), redecide=lambda: None, agent_speaking=lambda: False,
                       flush=lambda: True)
    s.on_user_state(speaking=True)
    s.on_transcript(final=False)
    s.on_user_state(speaking=False)      # Stille, Interim offen -> Finalize
    s.on_user_state(speaking=True)       # VAD flattert
    s.on_transcript(final=True)          # Final kommt in der Mini-Sprechphase
    s.on_user_state(speaking=False)      # Stille: Final liegt vor, nichts nachzuholen
    await asyncio.sleep(0.35)
    assert commits == [1]                # Delta entscheidet, statt ewig zu warten


async def test_commit_ohne_abschluss_blockiert_nie_dauerhaft(monkeypatch):
    """clear-pulse-bold-ZBLH (06.11.): Nutzer sprach direkt beim Commit weiter, dessen Future kam nie
    zurück; committing blieb True, Delta antwortete 6 Minuten nicht mehr. Der Watchdog gibt frei."""
    import asyncio

    from agent import deltastream as ds

    monkeypatch.setattr(ds, "COMMIT_STUCK_S", 0.1)
    monkeypatch.setenv(ds.ENV_MIN_SILENCE, "0")
    loop = asyncio.get_running_loop()
    commits = []

    def commit():
        commits.append(1)
        return loop.create_future()          # wird nie erfüllt (Hänger)

    s = ds.DeltaStream(commit=commit, redecide=lambda: None, agent_speaking=lambda: False)
    s.on_transcript(final=True)
    s.on_user_state(speaking=False)
    await asyncio.sleep(0.02)
    assert commits == [1] and s.committing
    s.on_transcript(final=True)                 # neuer Satz während des hängenden Commits
    await asyncio.sleep(0.25)
    assert s.committing is True or len(commits) >= 2
    assert len(commits) >= 2                    # Watchdog: freigegeben und neu eingesammelt


# ----- livekit 1.8.11: Turn bleibt nach Commit + Sprechbeginn nicht verklemmt (Live 12.11. flux-lucid-orbit-T4LC) -----
async def test_start_of_speech_after_commit_reopens_turn() -> None:
    """Sprechbeginn genau im Abschluss-Fenster: livekit bricht den Abschluss-Task ab, ließ aber
    `_user_turn_committed` stehen und verwarf danach jedes Final (audio_recognition.py:1220-1231).
    Mit dem Patch ist der Turn wieder offen; ohne (Original) bleibt der Merker gesetzt."""
    import asyncio

    from livekit.agents import vad as lk_vad
    from livekit.agents.voice import audio_recognition
    from opentelemetry import trace

    dstream.install()
    fn = audio_recognition.AudioRecognition._on_vad_event
    assert fn._vh_reopen is True

    reopened_calls: list = []

    def fake():  # noqa: ANN202
        task = asyncio.get_running_loop().create_future()
        return SimpleNamespace(
            _stt_flush_requested=False, _active_vad_speech_started_at=None, _vad_speech_started=False,
            _speech_start_time=None, _cancel_transcription_timeout=lambda: None,
            _end_eou_wait_span=lambda *a, **k: None, _ensure_user_turn_span=lambda start_time: trace.INVALID_SPAN,
            _speaking=False,
            _turn_detector_stream=None, _turn_detector_prediction_fut=None, _turn_detector_flushed=False,
            _end_of_turn_task=task, _session=SimpleNamespace(amd=None), _turn_detection_mode="manual",
            _user_turn_committed=True, _audio_transcript="Hi,",
            _hooks=SimpleNamespace(on_start_of_speech=lambda ev, speech_start_time: None,
                                   _agent=SimpleNamespace(delta_stream=SimpleNamespace(
                                       reopened=lambda: reopened_calls.append(1)))))

    ev = lk_vad.VADEvent(type=lk_vad.VADEventType.START_OF_SPEECH, samples_index=0, timestamp=0.0,
                         speech_duration=0.1, silence_duration=0.0)
    before = fake()
    await fn._vh_orig(before, ev)                        # Positivkontrolle: Original lässt den Merker stehen
    assert before._user_turn_committed is True and before._end_of_turn_task.cancelled()
    after = fake()
    await fn(after, ev)
    assert after._user_turn_committed is False and after._end_of_turn_task.cancelled()
    assert after._audio_transcript == "Hi,"              # Review #974 (2): der Satz davor bleibt für den nächsten Commit
    assert reopened_calls == [1]                         # Zweitreview B1: Delta-Strom sammelt den gehaltenen Text ein
    other = fake()
    other._turn_detection_mode = "vad"                   # nur manual (Delta-Strom) wird angefasst
    await fn(other, ev)
    assert other._user_turn_committed is True


def test_reopen_patch_bound_to_checked_livekit_version() -> None:
    """Review #974: Versionssprung von livekit fällt hier auf; dann die Zeilen in audio_recognition neu prüfen."""
    from pathlib import Path

    from livekit.agents import __version__ as lk_version

    assert lk_version == dstream.REOPEN_LIVEKIT_VERSION
    pin = Path(__file__).resolve().parents[3] / "pyproject.toml"
    assert f'"livekit-agents=={dstream.REOPEN_LIVEKIT_VERSION}"' in pin.read_text(encoding="utf-8")


def test_reopened_collects_held_text_at_next_silence() -> None:
    """Zweitreview #974 B1: nach dem Wieder-Öffnen ohne neues Final committet der Delta-Strom bei der nächsten Stille."""
    acts: list = []
    ds = SimpleNamespace(committing=True, new_text=False, user_speaking=False, _act=lambda why: acts.append(why))
    dstream.DeltaStream.reopened(ds)
    assert ds.committing is False and ds.new_text is True and acts == ["stille"]
    ds2 = SimpleNamespace(committing=True, new_text=False, user_speaking=True, _act=lambda why: acts.append(why))
    dstream.DeltaStream.reopened(ds2)
    assert ds2.new_text is True and acts == ["stille"]   # spricht noch: erst bei der Stille


# ---- Messfeld satzzeichen= an der Entscheidung (08.12.) -------------------------------------------------------- #
def _entscheidung(caplog, text, flag, *, note: bool = True) -> tuple[str, DeltaStream]:  # noqa: ANN001
    caplog.set_level(logging.INFO, logger="voicehook.deltastream")
    ds, seen = _ds()
    ds.on_user_state(speaking=True)
    _final(ds, seen)
    assert ds.claim([_u(ds)]) is True
    n = ds.start()
    if note:
        ds.note_text(text)
    ds.decided(n, flag)
    return next(r.getMessage() for r in caplog.records if "entscheidung=" in r.getMessage()), ds


@pytest.mark.parametrize(("text", "want"), [
    ("Ich möchte, dass du als Nächstes", "satzzeichen=nein"),
    ("Ich möchte, dass du als Nächstes.", "satzzeichen=ja"),
    ("Wie ist der Stand?", "satzzeichen=ja"),
    ("", "satzzeichen=nein"),
    (None, "satzzeichen=unbekannt"),
])
def test_entscheidung_loggt_satzzeichen_ohne_text(caplog, text, want) -> None:  # noqa: ANN001
    """Nur ja/nein/unbekannt und die Marke. Der Text der Person steht nie im Log und wird nicht gespeichert."""
    line, ds = _entscheidung(caplog, text, ANTWORT)
    assert "entscheidung=antwort" in line and line.endswith(want)
    if text:
        assert text not in caplog.text and "Nächstes" not in caplog.text and "Stand" not in caplog.text
        assert text not in repr(vars(ds))


def test_entscheidung_ohne_note_text_ist_unbekannt(caplog) -> None:  # noqa: ANN001
    line, _ds_ = _entscheidung(caplog, "egal", SCHWEIGEN, note=False)
    assert "entscheidung=schweigen" in line and line.endswith("satzzeichen=unbekannt")


@pytest.mark.parametrize(("ctx_last", "last_final", "want"), [
    ("Ich möchte, dass du als Nächstes", "Ich möchte, dass du als Nächstes", "Ich möchte, dass du als Nächstes"),
    ("Hallo. Ich möchte, dass du als Nächstes", "Ich möchte, dass du als Nächstes", "Ich möchte, dass du als Nächstes"),
    # Review #1100: der letzte role=user-Eintrag ist eine eingespeiste Agenten-Meldung oder Notiz
    ("[Deine eigene Info von Ilka] Die Tests sind grün.", "Ich möchte, dass du als Nächstes", None),
    ("Notiz: Karte 12 bis Freitag.", "Ich möchte, dass du als Nächstes", None),
    ("Ich möchte, dass du als Nächstes", None, None),      # Worker hat noch keinen fertigen Turn
    (None, "Wie ist der Stand?", None),
    ("", "", None),
])
def test_person_text_nur_der_fertige_turn_der_person(ctx_last, last_final, want) -> None:  # noqa: ANN001
    assert dstream.person_text(ctx_last, last_final) == want


def test_agenten_meldung_mit_punkt_ergibt_unbekannt_nicht_ja(caplog) -> None:  # noqa: ANN001
    """Der Fall, der die Messung verfälscht hätte: die Meldung endet mit Punkt, der Satz der Person nicht."""
    text = dstream.person_text("[Deine eigene Info von Ilka] Die Tests sind grün.", "Ich möchte, dass du als Nächstes")
    line, _ds_ = _entscheidung(caplog, text, ANTWORT)
    assert line.endswith("satzzeichen=unbekannt")



# ---- Delta hält sich zurück (Produktentscheidung 08.12., Bedingungen Review #1129) --------------------------------------- #
async def _run_wrap(ds, chunks):  # noqa: ANN001, ANN202
    async def inner():  # noqa: ANN202
        for c in chunks:
            yield c

    ds.on_user_state(speaking=True)
    ds.on_transcript(final=True)
    n = ds.start()
    return [c async for c in ds.wrap(inner(), n)]


def _chat(content=None, tools=None):  # noqa: ANN001, ANN202
    from livekit.agents import llm as lk_llm

    delta = lk_llm.ChoiceDelta(role="assistant", content=content, tool_calls=tools or [])
    return lk_llm.ChatChunk(id="x", delta=delta)


def _tool(name: str):  # noqa: ANN202
    from livekit.agents import llm as lk_llm

    return lk_llm.FunctionToolCall(name=name, arguments="{}", call_id="c1")


@pytest.mark.parametrize("chunks", [["[antwort] Die Rechnungen von gestern ", "sind alle bezahlt."], ["[antwort]Ja."]])
async def test_antwort_text_wird_abgegeben_nur_quittung(chunks) -> None:
    ds, seen = _ds()
    ds.defer, ds.defer_commit = (lambda named: True), (lambda: "Claude arbeitet dran.")
    out = await _run_wrap(ds, chunks)
    assert out == ["Claude arbeitet dran."] and ds.handed_to_agent == 1
    assert seen["closed"] == 1 and not ds.turn_open


async def test_kurz_und_schweigen_bleiben_unberuehrt() -> None:
    ds, _ = _ds()
    ds.defer, ds.defer_commit = (lambda named: True), (lambda: "Claude arbeitet dran.")
    assert "".join(await _run_wrap(ds, ["[kurz] Mhm, verstehe, erzähl weiter."])).strip() == "Mhm, verstehe, erzähl weiter."
    ds2, _ = _ds()
    ds2.defer, ds2.defer_commit = (lambda named: True), (lambda: "Claude arbeitet dran.")
    assert await _run_wrap(ds2, ["[schweigen]"]) == [] and ds2.handed_to_agent == 0


@pytest.mark.parametrize("tool", ["decide_answer", "ui", "ask_agent", "kanban_move"])
async def test_werkzeug_nach_antwort_laeuft_durch(tool) -> None:
    """Blocker 3 (Ilka): ein Werkzeug-Aufruf nach [antwort] darf nie verschluckt werden; Auflage 2: dann auch keine
    Quittung und kein Vermerk (sonst folgt fälschlich „antwortet gerade nicht“)."""
    ds, _ = _ds()
    committed = []
    ds.defer, ds.defer_commit = (lambda named: True), (lambda: committed.append(1) or "Claude arbeitet dran.")
    out = await _run_wrap(ds, [_chat("[antwort] Gern, "), _chat("das mache ich."), _chat(None, [_tool(tool)])])
    calls = [t.name for c in out if not isinstance(c, str) for t in (c.delta.tool_calls or [])]
    texts = "".join(c if isinstance(c, str) else (c.delta.content or "") for c in out)
    assert calls == [tool]                                     # Werkzeug kommt an
    assert "mache ich" not in texts and "arbeitet dran" not in texts and committed == [] and ds.handed_to_agent == 0


async def test_reiner_werkzeug_aufruf_wird_nie_abgefangen() -> None:
    ds, _ = _ds()
    ds.defer, ds.defer_commit = (lambda named: True), (lambda: "Claude arbeitet dran.")
    out = await _run_wrap(ds, [_chat(None, [_tool("decide_answer")])])
    assert [t.name for c in out if not isinstance(c, str) for t in (c.delta.tool_calls or [])] == ["decide_answer"]
    assert ds.handed_to_agent == 0


async def test_ohne_uebernahme_wie_bisher_und_fehler_wie_bisher() -> None:
    for defer in (lambda named: False, lambda named: 1 / 0, None):
        ds, _ = _ds()
        ds.defer = defer
        assert "".join(await _run_wrap(ds, ["[antwort] Die Rechnungen sind bezahlt."])).strip() == "Die Rechnungen sind bezahlt."


async def test_router_nach_abgabe_ohne_rueckfrage(monkeypatch) -> None:
    """Hoch (Ilka): [router] ergab im Knotenpunkt „Wen soll ich fragen?“; nach einer Abgabe nie."""
    from agent import deltastream as dsmod

    monkeypatch.setattr(dsmod, "_hub_on", lambda: True)
    ds, _ = _ds()
    ds.defer, ds.defer_commit = (lambda named: True), (lambda: "")
    out = await _run_wrap(ds, ["[router]"])
    assert dsmod.HUB_NO_TARGET not in "".join(out) and ds.handed_to_agent == 1


async def test_delta_beim_namen_genannt_kommt_beim_rueckruf_an() -> None:
    ds, _ = _ds()
    got = []
    ds.defer = lambda named: got.append(named) or not named
    ds.delta_named = True
    assert "".join(await _run_wrap(ds, ["[antwort] Es ist zwölf Uhr."])).strip() == "Es ist zwölf Uhr." and got == [True]


def test_zaehler_kollidiert_nicht_mit_dem_bestehenden_feld() -> None:
    """Die erste Fassung überschrieb das bestehende Feld `deferred` (Update während hörbarer Ausgabe)."""
    ds, _ = _ds()
    assert ds.deferred is False and ds.handed_to_agent == 0

# ---- Denkpause (Abnahme D2, 09.12.): Satz ohne Satzzeichen -> länger warten ------------------------------------ #
async def test_denkpause_satz_ohne_satzzeichen_wartet_laenger(monkeypatch):
    """„Ich möchte, dass du als Nächstes“ + Stille: Delta entscheidet erst nach Mindeststille + Denkpause."""
    import asyncio

    from agent import deltastream as ds

    monkeypatch.setenv(ds.ENV_MIN_SILENCE, "0.1")
    monkeypatch.setenv(ds.ENV_THINK_PAUSE, "0.3")
    commits = []
    s = ds.DeltaStream(commit=lambda: commits.append(1), redecide=lambda: None, agent_speaking=lambda: False)
    s.on_user_state(speaking=True)
    s.on_transcript(final=True, text="Ich möchte, dass du als Nächstes")
    s.on_user_state(speaking=False)
    await asyncio.sleep(0.2)
    assert commits == []                         # ohne Denkpause hätte Delta hier entschieden
    await asyncio.sleep(0.3)
    assert commits == [1]


async def test_denkpause_spricht_weiter_dann_satzende_ohne_zusatz(monkeypatch):
    import asyncio

    from agent import deltastream as ds

    monkeypatch.setenv(ds.ENV_MIN_SILENCE, "0.1")
    monkeypatch.setenv(ds.ENV_THINK_PAUSE, "0.5")
    commits = []
    s = ds.DeltaStream(commit=lambda: commits.append(1), redecide=lambda: None, agent_speaking=lambda: False)
    s.on_user_state(speaking=True)
    s.on_transcript(final=True, text="Ich möchte, dass du als Nächstes")
    s.on_user_state(speaking=False)
    await asyncio.sleep(0.15)
    s.on_user_state(speaking=True)               # er spricht weiter
    s.on_transcript(final=True, text="die Rechnungen prüfst.")
    s.on_user_state(speaking=False)
    await asyncio.sleep(0.2)
    assert commits == [1]                        # Satzende: nur die Mindeststille, keine Denkpause


async def test_mit_satzzeichen_keine_denkpause(monkeypatch):
    import asyncio

    from agent import deltastream as ds

    monkeypatch.setenv(ds.ENV_MIN_SILENCE, "0.1")
    monkeypatch.setenv(ds.ENV_THINK_PAUSE, "2")
    commits = []
    s = ds.DeltaStream(commit=lambda: commits.append(1), redecide=lambda: None, agent_speaking=lambda: False)
    s.on_user_state(speaking=True)
    s.on_transcript(final=True, text="Prüf bitte die Rechnungen.")
    s.on_user_state(speaking=False)
    await asyncio.sleep(0.2)
    assert commits == [1]


def test_denkpause_wert_aus_env_mit_grenzen(monkeypatch):
    from agent import deltastream as ds

    monkeypatch.delenv(ds.ENV_THINK_PAUSE, raising=False)
    assert ds.think_pause_s() == 2.5
    for bad in ("x", "-1", "99", "nan"):
        monkeypatch.setenv(ds.ENV_THINK_PAUSE, bad)
        assert ds.think_pause_s() == 2.5
    monkeypatch.setenv(ds.ENV_THINK_PAUSE, "0")
    assert ds.think_pause_s() == 0.0


def test_worker_gibt_den_text_an_den_strom():
    import inspect

    from agent import worker

    assert "dstream.on_transcript(final=bool(is_final), text=text)" in inspect.getsource(worker)


async def test_teiltext_ohne_satzzeichen_nach_fertigem_satz_keine_denkpause(monkeypatch):
    """Review #1130: Nur fertige Stücke zählen. Ein Teiltext ohne Satzzeichen (Nachzügler, der nie final
    wird) nach einem fertigen Satz mit Punkt darf keine Denkpause auslösen."""
    import asyncio

    from agent import deltastream as ds

    monkeypatch.setenv(ds.ENV_MIN_SILENCE, "0.1")
    monkeypatch.setenv(ds.ENV_THINK_PAUSE, "2")
    commits = []
    s = ds.DeltaStream(commit=lambda: commits.append(1), redecide=lambda: None, agent_speaking=lambda: False)
    s.on_user_state(speaking=True)
    s.on_transcript(final=True, text="Prüf bitte die Rechnungen.")
    s.on_transcript(final=False, text="und dann")
    assert s.open_sentence is False
    s.on_user_state(speaking=False)
    await asyncio.sleep(0.25)
    assert commits == [1]
