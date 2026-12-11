"""Unit tests for the LiveKit worker skeleton (PR-3).

We don't spin up a real LiveKit server in CI — these tests verify the
worker's shape: entrypoint signature, WorkerOptions construction, agent name
defaulting + override via env.
"""

from __future__ import annotations

import inspect

import pytest
from livekit.agents import WorkerOptions

from agent import ordinal_speech, ttsflush
from agent.worker import AGENT_NAME, build_worker_options, entrypoint


def test_entrypoint_is_async_with_single_ctx_arg():
    sig = inspect.signature(entrypoint)
    assert inspect.iscoroutinefunction(entrypoint)
    params = list(sig.parameters.values())
    assert len(params) == 1
    assert params[0].name == "ctx"


def test_worker_options_uses_voice_ai_name_by_default():
    assert AGENT_NAME == "voice-ai"
    opts = build_worker_options()
    assert isinstance(opts, WorkerOptions)
    assert opts.agent_name == "voice-ai"
    assert opts.entrypoint_fnc is entrypoint


def test_worker_options_respects_env_override(monkeypatch):
    monkeypatch.setenv("VOICEHOOK_AGENT_NAME", "test-agent-xyz")
    # AGENT_NAME is captured at import-time; re-import the module to pick it up
    import importlib

    import agent.worker as worker_mod

    importlib.reload(worker_mod)
    try:
        assert worker_mod.AGENT_NAME == "test-agent-xyz"
        assert worker_mod.build_worker_options().agent_name == "test-agent-xyz"
    finally:
        monkeypatch.delenv("VOICEHOOK_AGENT_NAME", raising=False)
        importlib.reload(worker_mod)


def test_entrypoint_subscribes_to_audio():
    """Regression guard (#55): the agent MUST connect with explicit audio
    auto-subscribe, else STT silently gets no input (recurring post-deploy bug)."""
    import inspect as _inspect
    src = _inspect.getsource(entrypoint)
    assert "auto_subscribe=AutoSubscribe.AUDIO_ONLY" in src, \
        "ctx.connect must use AutoSubscribe.AUDIO_ONLY so STT receives audio"


# ----- Pipeline-Auswahl: normal (Default) vs. Gemini-Live-Testworker ---------
def test_build_session_default_is_classic_stt_llm_tts(monkeypatch):
    import agent.worker as w
    monkeypatch.setenv("VOICEHOOK_DELTA_STREAM", "off")   # alter Pfad (Satzende-Detektor); Strom: test_deltastream
    monkeypatch.delenv("VOICEHOOK_PIPELINE", raising=False)
    seen = {}
    monkeypatch.setattr(w, "KeepAliveSession", lambda **kw: seen.update(kw) or "S")
    monkeypatch.setattr(w, "build_stt", lambda: "STT")
    monkeypatch.setattr(w, "build_tts", lambda: "TTS")
    monkeypatch.setattr(w, "build_llm", lambda: "LLM")
    monkeypatch.setattr(w, "build_turn_detector", lambda: "EOT")
    for k in ("VOICEHOOK_EOT_MODE", "VOICEHOOK_EOT_MIN_S", "VOICEHOOK_EOT_MAX_S", "VOICEHOOK_BARGE_MIN_S"):
        monkeypatch.delenv(k, raising=False)
    assert w.build_session() == "S"
    # Vorab-Generierung im Normal-Modus aus (Kosten ohne messbaren Latenz-Nutzen, 09.10.);
    # Satzende: livekit-Detektor + dynamic 0,5/4 s (Produktentscheidung 17.10.)
    assert seen == {"stt": "STT", "tts": "TTS", "llm": "LLM",
                    # Marken-Filter, livekit-Defaults, Ordnungszahlen als Wort (Produktentscheidung 10.11., ordinal_speech),
                    # Aussprache-Tabelle nur für die TTS (pronounce.py, 18.10.)
                    "tts_text_transforms": [w.tts_tag_filter, ttsflush.sentence_spacer, "filter_markdown", "filter_emoji",
                                            ordinal_speech.tts_transform, w.tts_transform],
                    "turn_handling": {"preemptive_generation": {"enabled": False},
                                      "turn_detection": "EOT",
                                      # Satzende nur am Inhalt (Produktentscheidung 22.10., Board #7): min 0, max Notbremse
                                      "endpointing": {"mode": "fixed", "min_delay": 0.0, "max_delay": 3.0},
                                      # Barge-in erst ab 1 s Nutzersprache (Hintergrundstimmen, 21.10.)
                                      "interruption": {"min_duration": 1.0}}}
    assert w.is_live() is False


def test_build_session_preemptive_env_switch(monkeypatch):
    import agent.worker as w
    monkeypatch.setenv("VOICEHOOK_DELTA_STREAM", "off")   # alter Pfad (Satzende-Detektor); Strom: test_deltastream
    monkeypatch.delenv("VOICEHOOK_PIPELINE", raising=False)
    seen = {}
    monkeypatch.setattr(w, "KeepAliveSession", lambda **kw: seen.update(kw) or "S")
    for k, v in (("build_stt", "STT"), ("build_tts", "TTS"), ("build_llm", "LLM"), ("build_turn_detector", "EOT")):
        monkeypatch.setattr(w, k, lambda v=v: v)
    monkeypatch.delenv("VOICEHOOK_PREEMPTIVE_GENERATION", raising=False)
    assert w.preemptive_generation() is False
    for on in ("1", "true", "ON"):
        monkeypatch.setenv("VOICEHOOK_PREEMPTIVE_GENERATION", on)
        assert w.preemptive_generation() is True
    w.build_session()
    assert seen["turn_handling"]["preemptive_generation"] == {"enabled": True}
    for off in ("0", "", "nein"):
        monkeypatch.setenv("VOICEHOOK_PREEMPTIVE_GENERATION", off)
        assert w.preemptive_generation() is False


def test_build_session_preemptive_really_off_in_livekit(monkeypatch):
    """Gegen das echte livekit-agents 1.8.3: die Option kommt in der Session an, andere
    Turn-Defaults bleiben unverändert (preemptive_generation.enabled = False; Endpointing
    s. test_build_session_endpointing_in_livekit)."""
    from livekit.agents import AgentSession

    import agent.worker as w
    monkeypatch.setenv("VOICEHOOK_DELTA_STREAM", "off")   # alter Pfad (Satzende-Detektor); Strom: test_deltastream
    monkeypatch.delenv("VOICEHOOK_PIPELINE", raising=False)
    monkeypatch.delenv("VOICEHOOK_PREEMPTIVE_GENERATION", raising=False)
    monkeypatch.delenv("VOICEHOOK_BARGE_MIN_S", raising=False)
    for k in ("build_stt", "build_tts", "build_llm"):
        monkeypatch.setattr(w, k, lambda: None)
    import asyncio

    async def _build():  # AgentSession braucht eine laufende Event-Loop
        return w.build_session(), AgentSession()

    s, ref = asyncio.run(_build())
    assert s.options.preemptive_generation["enabled"] is False
    assert ref.options.preemptive_generation["enabled"] is True          # livekit-Default
    assert s.options.preemptive_generation["max_retries"] == ref.options.preemptive_generation["max_retries"]
    # einzige Abweichung: Barge-in erst ab VOICEHOOK_BARGE_MIN_S (21.10.), Rest livekit-Default
    assert s.options.interruption == {**ref.options.interruption, "min_duration": 1.0}


def test_build_session_endpointing_in_livekit(monkeypatch):
    """Gegen das echte livekit-agents 1.8.3 (Produktentscheidung 17.10., Decision Board Option A): lokaler
    Satzende-Detektor (v1-mini, de-Schwelle 0,35), Endpointing dynamic 0,5/4 s; per Env
    einstellbar, ungültige Werte fallen auf den Default."""
    import asyncio

    from livekit.agents.inference import TurnDetector

    import agent.worker as w
    monkeypatch.setenv("VOICEHOOK_DELTA_STREAM", "off")   # alter Pfad (Satzende-Detektor); Strom: test_deltastream
    monkeypatch.delenv("VOICEHOOK_PIPELINE", raising=False)
    monkeypatch.delenv("LIVEKIT_REMOTE_EOT_URL", raising=False)
    monkeypatch.delenv("LIVEKIT_DEV_MODE", raising=False)
    for k in ("VOICEHOOK_EOT_MODE", "VOICEHOOK_EOT_MIN_S", "VOICEHOOK_EOT_MAX_S", "VOICEHOOK_EOT_DE_THRESHOLD"):
        monkeypatch.delenv(k, raising=False)
    for k in ("build_stt", "build_tts", "build_llm"):
        monkeypatch.setattr(w, k, lambda: None)

    async def _build():
        return w.build_session()

    import logging
    seen: list[str] = []
    h = logging.Handler()
    h.emit = lambda r: seen.append(r.getMessage())
    logging.getLogger("livekit.agents").addHandler(h)
    try:
        s = asyncio.run(_build())
    finally:
        logging.getLogger("livekit.agents").removeHandler(h)
    assert not [m for m in seen if "non-default turn detection threshold" in m]  # kein Warn-Rauschen je Call
    assert s.options.endpointing == {"mode": "fixed", "min_delay": 0.0, "max_delay": 3.0, "alpha": 0.9}
    td = s.turn_detection
    assert isinstance(td, TurnDetector) and td.model == "turn-detector-v1-mini"
    from livekit.agents.language import LanguageCode
    th = td._opts.thresholds
    assert th.lookup(LanguageCode("de")) == 0.35 and th.lookup(LanguageCode("en")) == 0.36  # en unverändert
    # dynamic lernt keine Lücken zwischen Anliegen (> max_delay), wohl aber Pausen im Satz
    from livekit.agents.voice import agent_activity
    from livekit.agents.voice.endpointing import DynamicEndpointing

    def _run(e, gaps):
        t = 0.0
        for g in gaps:
            t += g
            e.on_start_of_speech(t)
            t += 2.0
            e.on_end_of_speech(t)
        return round(e.min_delay, 2)

    opts = {"mode": "dynamic", "min_delay": 0.5, "max_delay": 4.0, "alpha": 0.9}
    assert _run(DynamicEndpointing(0.5, 4.0, 0.9), [0, 15, 18]) > 3.0       # Library allein: kriecht hoch
    assert _run(agent_activity.create_endpointing(opts), [0, 15, 18]) == 0.5
    assert _run(agent_activity.create_endpointing(opts), [0, 1.5, 1.5]) > 0.6  # Pause im Satz: gelernt
    assert type(agent_activity.create_endpointing({**opts, "mode": "fixed"})).__name__ == "SemanticEndpointing"
    monkeypatch.setenv("VOICEHOOK_EOT_MODE", "dynamic")
    assert type(agent_activity.create_endpointing({**opts, "mode": "fixed"})).__name__ == "BaseEndpointing"
    w.install_capped_dynamic_endpointing()                                     # idempotent
    assert agent_activity.create_endpointing._vh_capped is True
    monkeypatch.setenv("VOICEHOOK_EOT_MODE", "fixed")
    monkeypatch.setenv("VOICEHOOK_EOT_MIN_S", "0.8")
    monkeypatch.setenv("VOICEHOOK_EOT_MAX_S", "x")
    assert w.endpointing_options() == {"mode": "fixed", "min_delay": 0.8, "max_delay": 4.0}
    monkeypatch.setenv("VOICEHOOK_EOT_MODE", "dynamic")
    monkeypatch.setenv("VOICEHOOK_EOT_MAX_S", "0.2")                     # max nie unter min
    assert w.endpointing_options() == {"mode": "dynamic", "min_delay": 0.8, "max_delay": 0.8}
    monkeypatch.setenv("VOICEHOOK_EOT_MODE", "quatsch")                  # unbekannt -> Default semantisch
    assert w.endpointing_options() == {"mode": "fixed", "min_delay": 0.0, "max_delay": 0.2}


def test_build_session_live_uses_realtime_model_only(monkeypatch):
    import agent.live as live
    import agent.worker as w
    monkeypatch.setenv("VOICEHOOK_PIPELINE", "live")
    seen = {}
    monkeypatch.setattr(w, "KeepAliveSession", lambda **kw: seen.update(kw) or "S")
    monkeypatch.setattr(live, "build_live_llm", lambda **_: "REALTIME")
    monkeypatch.setattr(live, "build_live_vad", lambda: "VAD")
    assert w.build_session() == "S"
    # Lokale VAD: Signal "Nutzer spricht" in Echtzeit (fix/live-user-priority)
    assert seen == {"llm": "REALTIME", "vad": "VAD"}
    assert w.is_live() is True


def test_build_session_live_local_vad_switch_off(monkeypatch):
    import agent.live as live
    import agent.worker as w
    monkeypatch.setenv("VOICEHOOK_PIPELINE", "live")
    monkeypatch.setenv("VOICEHOOK_LIVE_LOCAL_VAD", "0")
    seen = {}
    monkeypatch.setattr(w, "KeepAliveSession", lambda **kw: seen.update(kw) or "S")
    monkeypatch.setattr(live, "build_live_llm", lambda **_: "REALTIME")
    assert live.build_live_vad() is None
    assert w.build_session() == "S"
    assert seen == {"llm": "REALTIME"}


def test_build_live_vad_default_loads_silero(monkeypatch):
    import agent.gate as gate
    import agent.live as live
    monkeypatch.delenv("VOICEHOOK_LIVE_LOCAL_VAD", raising=False)
    monkeypatch.setattr(gate, "load_vad", lambda: "SILERO")
    assert live.build_live_vad() == "SILERO"


# ----- Transkript-Segmente (Overlay: eine Zeile je Turn, nach t sortiert) -----------
def test_segments_user_interims_share_id_until_final_then_new_id():
    import agent.worker as w
    clock = [1000.0]
    seg = w.TranscriptSegments(clock=lambda: clock[0])
    seg.user_speaking(999.2)                       # VAD: Sprechbeginn
    a = seg.user(None, False)
    clock[0] = 1000.5
    b = seg.user(None, False)
    c = seg.user(None, True)
    assert a["id"] == b["id"] == c["id"]
    assert a["t"] == b["t"] == c["t"] == 999.2     # Sprechbeginn, nicht Eingang
    assert (a["final"], b["final"], c["final"]) == (False, False, True)
    clock[0] = 1005.0
    d = seg.user(None, False)
    assert d["id"] != a["id"] and d["t"] == 1005.0  # neues Segment, ohne VAD: Eingang


def test_segments_live_item_id_and_late_final_keeps_speech_start():
    """Live: Gemini schickt das finale Nutzer-Transkript erst nach Deltas Antwort. t bleibt
    der Sprechbeginn, damit die UI den Nutzer VOR Deltas Antwort einsortiert."""
    import agent.worker as w
    clock = [50.0]
    seg = w.TranscriptSegments(clock=lambda: clock[0])
    seg.user_speaking(49.0)
    u1 = seg.user("GI_a", False)
    clock[0] = 52.0
    seg.agent_speaking(51.5)
    ag = seg.agent("GR_x", None)
    clock[0] = 55.0
    u2 = seg.user("GI_a", True)
    assert u1["id"] == u2["id"] == "GI_a" and u2["t"] == 49.0 and u2["final"] is True
    assert ag == {"id": "GR_x", "t": 51.5, "final": True}
    assert u2["t"] < ag["t"]
    seg.user_speaking(56.0)
    clock[0] = 57.0
    u3 = seg.user("GI_b", False)
    assert u3["id"] == "GI_b" and u3["t"] == 56.0


def test_segments_agent_ids_unique_across_turns():
    """(b) Zusammenkleben: zwei Antworten tragen nie dieselbe id, auch ohne/mit gleicher item-id."""
    import agent.worker as w
    seg = w.TranscriptSegments(clock=lambda: 10.0)
    ids = [seg.agent(None, 9.0)["id"], seg.agent(None, 9.5)["id"], seg.agent("X", None)["id"],
           seg.agent("X", None)["id"]]
    assert len(set(ids)) == 4


def test_live_worker_refuses_room_when_month_budget_used_up(monkeypatch):
    """Budget weg -> keine Live-Session wird gebaut, der Job endet sofort."""
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock

    import agent.worker as w
    from agent import budget

    monkeypatch.setenv("VOICEHOOK_PIPELINE", "live")
    from agent import freetier

    monkeypatch.setenv("VOICEHOOK_LIVE_BUDGET_USD_MONTH", "1")
    budget.add_usd(1.0)
    freetier.register_room("r1", "live", [], exempt=True)  # Admin-/Owner-Raum: nur der zählt im Deckel
    built = []
    monkeypatch.setattr(w, "build_session", lambda **_: built.append(1))
    ctx = SimpleNamespace(
        connect=AsyncMock(),
        room=SimpleNamespace(name="r1", local_participant=SimpleNamespace(identity="a")),
        job=SimpleNamespace(id="j1"),
        shutdown=MagicMock(),
    )
    asyncio.run(w.entrypoint(ctx))
    assert built == []
    ctx.shutdown.assert_called_once_with(reason="live_budget_exhausted")


def test_live_worker_books_cost_and_ends_call_at_budget():
    import inspect as _inspect

    import agent.worker as w

    src = _inspect.getsource(w.entrypoint)
    assert "budget.add_usd(usd)" in src
    assert '"live_budget"' in src


# ----- Kostenmeldung: nur bei geänderter Summe, mit Basis; Budget unverändert ----
class _Emitter:
    def __init__(self):
        self.handlers = {}

    def on(self, event, fn=None):
        if fn is None:
            return lambda f: self.on(event, f)
        self.handlers.setdefault(event, []).append(fn)
        return fn

    def emit(self, event, ev):
        for fn in self.handlers.get(event, []):
            fn(ev)


def _run_entrypoint_with_metrics(monkeypatch, *, live_mode, metrics, exempt=True, keep_secs=False):
    """Treibt entrypoint mit Fake-Raum/Session und liefert die gesendeten cost-Payloads.

    `secs` (Sekunden seit Job-Start) muss in jedem Payload stehen; ohne keep_secs wird
    es nach dieser Prüfung entfernt, damit die Betrags-Tests exakt vergleichen."""
    import asyncio
    import json
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock

    import agent.worker as w

    if live_mode:
        monkeypatch.setenv("VOICEHOOK_PIPELINE", "live")
    else:
        monkeypatch.delenv("VOICEHOOK_PIPELINE", raising=False)
        monkeypatch.setenv("VOICEHOOK_STT_GATE", "0")
        from agent import freetier
        if exempt:
            freetier.register_room("r1", "normal", [], exempt=True)  # fail-closed seit PR #93
        else:  # Gratis-Raum eines Kunden: gezählt, nicht exempt
            freetier.register_room("r1", "normal", freetier.identity_keys("anon-cost-0001", "7.7.7.7"))
    session = _Emitter()
    session.start = AsyncMock()
    session.aclose = AsyncMock()
    monkeypatch.setattr(w, "build_session", lambda **_: session)
    room = _Emitter()
    room.name = "r1"
    room.remote_participants = {}
    room.local_participant = SimpleNamespace(identity="voice-ai", publish_data=AsyncMock())
    ctx = SimpleNamespace(connect=AsyncMock(), room=room, job=SimpleNamespace(id="j1"),
                          shutdown=MagicMock(), delete_room=AsyncMock())

    async def _go():
        await w.entrypoint(ctx)
        for m in metrics:
            session.emit("metrics_collected", SimpleNamespace(metrics=m))
            await asyncio.sleep(0)
        await asyncio.sleep(0)

    asyncio.run(_go())
    sent = [json.loads(c.kwargs["payload"]) for c in room.local_participant.publish_data.call_args_list
            if c.kwargs.get("topic") == "cost"]
    for p in sent:
        assert isinstance(p["secs"], int) and p["secs"] >= 0
        if not keep_secs:
            del p["secs"]
    return sent


def _metric(kind, **kw):
    return type(kind, (), kw)()


_COST_METRICS = [
    _metric("TTSMetrics", characters_count=100),
    _metric("VADMetrics"),                              # kein Betrag -> keine Meldung
    _metric("TTSMetrics", characters_count=0),          # Betrag 0 -> keine Meldung
    _metric("STTMetrics", audio_duration=60.0),
]


def _eur_normal(*usds):
    from agent.billing import pricing
    return round(sum(pricing.charge_ueur(u, "normal") for u in usds) / 1e6, 4)


def test_cost_topic_customer_room_sends_euro_without_usd(monkeypatch):
    """Produktentscheidung 01.10.: Kundenpreis in EUR (Faktor + MwSt); Rohkosten nie im Kundenraum,
    sonst wäre die Marge ablesbar."""
    sent = _run_entrypoint_with_metrics(monkeypatch, live_mode=False, metrics=_COST_METRICS, exempt=False)
    assert len(sent) == 2                                   # Positivkontrolle: echte Änderungen kommen an
    assert sent[0] == {"eur": _eur_normal(0.003), "mode": "pipeline"}
    assert sent[0]["eur"] == 0.0096                         # 0,003 USD x 0,8924 x 3 x 1,19
    assert sent[1] == {"eur": _eur_normal(0.003, 0.0097), "mode": "pipeline"}
    assert all("usd" not in p and "basis" not in p for p in sent)


def test_cost_topic_admin_room_adds_raw_usd_and_basis(monkeypatch):
    sent = _run_entrypoint_with_metrics(monkeypatch, live_mode=False, metrics=_COST_METRICS)
    assert len(sent) == 2
    assert sent[0] == {"eur": _eur_normal(0.003), "mode": "pipeline", "usd": 0.003,
                       "basis": {"tts_chars": 100}, "prices_as_of": "2026-10-09"}
    assert sent[1]["usd"] == 0.0127                      # 0,003 TTS + 0,0097 STT (inkl. Diarisierung)
    assert sent[1]["basis"] == {"tts_chars": 100, "stt_audio_s": 60.0}


def test_cost_topic_silent_without_metrics(monkeypatch):
    assert _run_entrypoint_with_metrics(monkeypatch, live_mode=False, metrics=[]) == []


def test_live_cost_still_booked_into_month_budget(monkeypatch):
    from agent import budget, freetier

    freetier.register_room("r1", "live", [], exempt=True)  # Demo-/Admin-Raum (Live-Worker ist fail-closed)
    rt = _metric("RealtimeModelMetrics", input_tokens=1000, output_tokens=500,
                 input_token_details=None, output_token_details=None)
    sent = _run_entrypoint_with_metrics(monkeypatch, live_mode=True, metrics=[rt])
    expected = (1000 * 3.00 + 500 * 12.00) / 1e6
    assert budget.spent_usd() == __import__("pytest").approx(expected)
    from agent.billing import pricing
    assert sent == [{"eur": round(pricing.charge_ueur(expected, "live") / 1e6, 4), "mode": "live",
                     "usd": round(expected, 5),
                     "basis": {"rt_audio_in_tokens": 1000, "rt_audio_out_tokens": 500,
                               "rt_text_in_tokens": 0, "rt_text_out_tokens": 0},
                     "prices_as_of": "2026-10-09"}]


# ----- UI-Paket 6: Operator-Text ab Sprechbeginn (transcript.live) ---------------
def test_transcript_live_start_and_end_for_operator_speech(monkeypatch):
    """Sprechbeginn einer Operator-Ausgabe -> transcript.live phase=start mit vollem
    Text; Ende -> phase=end. Eigenantworten senden nichts; `transcript` bleibt wie es war."""
    import asyncio
    import json
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock

    import agent.worker as w

    monkeypatch.delenv("VOICEHOOK_PIPELINE", raising=False)
    monkeypatch.setenv("VOICEHOOK_STT_GATE", "0")
    from agent import freetier
    freetier.register_room("r1", "normal", [], exempt=True)
    session = _Emitter()
    session.start = AsyncMock()
    session.aclose = AsyncMock()
    session.current_speech = None
    cbs = []
    op = SimpleNamespace(id="speech_op1", interrupted=False, done=lambda: False,
                         add_done_callback=lambda f: cbs.append(f))
    own = SimpleNamespace(id="speech_own", interrupted=False, done=lambda: False,
                          add_done_callback=lambda f: cbs.append(f))
    session.say = MagicMock(return_value=op)
    session.interrupt = MagicMock()
    monkeypatch.setattr(w, "build_session", lambda **_: session)
    got = {}
    real = w.build_relay_handlers

    def _cap(*a, **kw):
        got["h"] = real(*a, **kw)
        return got["h"]
    monkeypatch.setattr(w, "build_relay_handlers", _cap)
    room = _Emitter()
    room.name = "r1"
    room.remote_participants = {}
    room.local_participant = SimpleNamespace(identity="voice-ai", publish_data=AsyncMock())
    ctx = SimpleNamespace(connect=AsyncMock(), room=room, job=SimpleNamespace(id="j1"),
                          shutdown=MagicMock(), delete_room=AsyncMock())

    @dataclass_pkt
    class _P:
        topic: str
        data: bytes

    async def _go():
        await w.entrypoint(ctx)
        await got["h"].on_say(_P("operator.say", json.dumps({"text": "Hallo Inhaber, hier ist der Plan."}).encode()))
        session.current_speech = own                       # Eigenantwort: kein transcript.live
        session.emit("agent_state_changed", SimpleNamespace(old_state="thinking", new_state="speaking"))
        session.current_speech = op
        session.emit("agent_state_changed", SimpleNamespace(old_state="listening", new_state="speaking"))
        session.emit("agent_state_changed", SimpleNamespace(old_state="listening", new_state="speaking"))  # kein Doppel
        await asyncio.sleep(0)
        op.interrupted = True
        for f in list(cbs):
            f(op)
        await asyncio.sleep(0)
        await asyncio.sleep(0)

    asyncio.run(_go())
    live = [json.loads(c.kwargs["payload"]) for c in room.local_participant.publish_data.call_args_list
            if c.kwargs.get("topic") == "transcript.live"]
    tts = live[0].pop("tts", None)   # Engine je Satz (Produktentscheidung 28.10.)
    assert isinstance(tts, dict) and tts.get("engine") == "google"
    assert live == [
        {"phase": "start", "role": "operator", "id": "speech_op1", "text": "Hallo Inhaber, hier ist der Plan."},
        {"phase": "end", "role": "operator", "id": "speech_op1", "interrupted": True},
    ]
    tr = [c for c in room.local_participant.publish_data.call_args_list if c.kwargs.get("topic") == "transcript"]
    assert tr == []                                        # Echo-Topic unberührt (kommt erst nach dem Sprechen)


from dataclasses import dataclass as dataclass_pkt  # noqa: E402


def test_worker_options_haben_prewarm_fuer_google_importe():
    import sys

    import agent.worker as w

    opts = w.build_worker_options()
    assert opts.prewarm_fnc is w.prewarm_process
    w.prewarm_process(None)
    assert "google.genai.types" in sys.modules


def test_entrypoint_waermt_tts_der_session(monkeypatch):
    import agent.worker as w

    warmed = []
    monkeypatch.setattr(w, "warm_tts", warmed.append)
    monkeypatch.setattr(_Emitter, "tts", "TTS", raising=False)
    _run_entrypoint_with_metrics(monkeypatch, live_mode=False, metrics=[])
    assert warmed == ["TTS"]


def test_entrypoint_live_waermt_kein_tts(monkeypatch):
    import agent.worker as w

    warmed = []
    monkeypatch.setattr(w, "warm_tts", warmed.append)
    _run_entrypoint_with_metrics(monkeypatch, live_mode=True, metrics=[])
    assert warmed == []


# ----- Nutzer-Transkript live (fix/live-user-priority, Overlay-Format) ----------------
def _entrypoint_transcripts(monkeypatch, live_mode: bool, events: list, human_attrs: dict | None = None,
                            bot_attrs: dict | None = None):
    import asyncio
    import json
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock

    import agent.worker as w
    from agent import freetier

    if live_mode:
        monkeypatch.setenv("VOICEHOOK_PIPELINE", "live")
        freetier.register_room("r1", "live", [], exempt=True)
    else:
        monkeypatch.delenv("VOICEHOOK_PIPELINE", raising=False)
        monkeypatch.setenv("VOICEHOOK_STT_GATE", "0")
        freetier.register_room("r1", "normal", [], exempt=True)
    session = _Emitter()
    session.start = AsyncMock()
    session.aclose = AsyncMock()
    session.current_speech = None
    monkeypatch.setattr(w, "build_session", lambda **_: session)
    got = {}
    real = w.build_relay_handlers

    def _cap(*a, **kw):
        got["h"] = real(*a, **kw)
        return got["h"]
    monkeypatch.setattr(w, "build_relay_handlers", _cap)
    room = _Emitter()
    room.name = "r1"
    human = SimpleNamespace(identity="inhaber-laptop-web", attributes=dict(human_attrs or {}), kind=None, name="Inhaber")
    session._room_io = SimpleNamespace(linked_participant=human)
    bot = SimpleNamespace(identity="claude-cli", attributes={"vh.role": "agent", "vh.name": "Claude",
                                                             **(bot_attrs or {})},
                          kind=None, name="claude")
    room.remote_participants = {human.identity: human, bot.identity: bot}   # wie LiveKit: nach Identität
    room.local_participant = SimpleNamespace(identity="voice-ai", publish_data=AsyncMock())
    ctx = SimpleNamespace(connect=AsyncMock(), room=room, job=SimpleNamespace(id="j1"),
                          shutdown=MagicMock(), delete_room=AsyncMock())
    seen = []

    async def _go():
        await w.entrypoint(ctx)
        orig = got["h"].on_user_transcript
        got["h"].on_user_transcript = lambda ev: (seen.append(ev.is_final), orig(ev))
        for name, ev in events:
            if name == "_sleep":  # Zeit vergehen lassen (Timer im Worker)
                await asyncio.sleep(ev)
                continue
            if name == "_op_packet":  # Operator reagiert (operator.say/activity/status)
                room.emit("data_received", SimpleNamespace(
                    topic=ev, participant=room.remote_participants["claude-cli"], data=b'{"text": "ok"}'))
                await asyncio.sleep(0)
                continue
            if name == "_attrs":  # Attribute des verknüpften Menschen wechseln (Gast/Besitzer, #928)
                session._room_io.linked_participant.attributes = dict(ev)
                continue
            if name == "_call":  # beliebiger Eingriff am laufenden Call: ev(session, room)
                ev(session, room)
                continue
            if name == "_turn_end":  # livekit-Turn-Ende (RelayAgent.on_user_turn_completed)
                session.start.call_args.kwargs["agent"].operator_user_turn()
                await asyncio.sleep(0)
                continue
            session.emit(name, ev)
            await asyncio.sleep(0)
        await asyncio.sleep(0)

    asyncio.run(_go())
    out = []
    for c in room.local_participant.publish_data.call_args_list:
        if c.kwargs.get("topic") == "transcript":
            out.append((json.loads(c.kwargs["payload"]), c.kwargs.get("destination_identities")))
    return out, seen


def test_user_transcript_interims_to_humans_with_segment_id(monkeypatch):
    import time
    from types import SimpleNamespace as N
    T0 = time.time() - 2  # VAD-Sprechbeginn vor 2 s
    ev = [("user_state_changed", N(new_state="speaking", old_state="listening", created_at=T0)),
          ("user_input_transcribed", N(transcript="Sag mal", is_final=False, item_id="GI_1")),
          ("user_input_transcribed", N(transcript="Sag mal, wie weit", is_final=False, item_id="GI_1")),
          ("user_input_transcribed", N(transcript="Sag mal, wie weit ist es?", is_final=True, item_id="GI_1"))]
    out, seen = _entrypoint_transcripts(monkeypatch, True, ev)
    assert seen == [False, False, True]          # Relay-Queue bekommt jede Fassung (Live)
    assert [m["final"] for m, _ in out] == [False, False, True]
    assert {m["id"] for m, _ in out} == {"GI_1"}
    assert all(m["t"] == round(T0, 3) and m["role"] == "user" for m, _ in out)
    assert [d for _, d in out] == [["inhaber-laptop-web"], ["inhaber-laptop-web"], None]  # Interims nur an Menschen
    assert out[-1][0]["text"] == "Sag mal, wie weit ist es?"


def test_user_transcript_normal_mode_same_format(monkeypatch):
    import time
    from types import SimpleNamespace as N
    T0 = time.time() - 1
    ev = [("user_state_changed", N(new_state="speaking", old_state="listening", created_at=T0)),
          ("user_input_transcribed", N(transcript="Hallo", is_final=False, item_id=None)),
          ("user_input_transcribed", N(transcript="Hallo Delta.", is_final=True, item_id=None)),
          ("user_input_transcribed", N(transcript="Und", is_final=False, item_id=None))]
    out, _seen = _entrypoint_transcripts(monkeypatch, False, ev + [("_turn_end", None)] + ev[1:2])
    out = [(m, d) for m, d in out if d != ["claude-cli"]]                       # nur die Mitschrift
    assert [m["final"] for m, _ in out] == [False, True, False, False]
    # eine Zeile je livekit-Turn (Produktentscheidung 17.10.): id hält über Finals bis zum Turn-Ende
    assert out[0][0]["id"] == out[1][0]["id"] == out[2][0]["id"] != out[3][0]["id"]
    assert [m["text"] for m, _ in out] == ["Hallo", "Hallo Delta.", "Hallo Delta. Und", "Hallo"]
    assert out[0][0]["t"] == round(T0, 3)


# ----- Normal: Fragmente an Operatoren erst am livekit-Turn-Ende, als EIN Turn (Produktentscheidung 17.10.) ---
def _frag_events(*finals, end=True, still=True):
    from types import SimpleNamespace as N
    ev = [("user_state_changed", N(new_state="speaking", old_state="listening", created_at=None))]
    ev += [("user_input_transcribed", N(transcript=t, is_final=True, item_id=None)) for t in finals]
    if still:
        ev.append(("user_state_changed", N(new_state="listening", old_state="speaking", created_at=None)))
    if end:
        ev.append(("_turn_end", None))
    return ev


def test_normal_fragments_reach_operators_once_at_turn_end(monkeypatch):
    import agent.bridge as bridge

    out, _seen = _entrypoint_transcripts(monkeypatch, False, _frag_events(
        "Claude, schau mal", "in den Deploy,", "und die Tests."))
    to_humans = [m for m, d in out if d == ["inhaber-laptop-web"]]
    to_ops = [m for m, d in out if d == ["claude-cli"]]
    # Menschen sofort, EINE Zeile (gleiche id), Text wächst je Final (Produktentscheidung 17.10.)
    assert [m["text"] for m in to_humans] == ["Claude, schau mal", "Claude, schau mal in den Deploy,",
                                              "Claude, schau mal in den Deploy, und die Tests."]
    assert len({m["id"] for m in to_humans}) == 1 and to_ops and to_ops[0]["id"] == to_humans[0]["id"]
    assert len(to_ops) == 1 and out[-1][1] == ["claude-cli"]                     # Operator erst am Ende
    m = to_ops[0]
    assert m["text"] == "Claude, schau mal in den Deploy, und die Tests." and m["final"] is True
    assert m["role"] == "user" and "_parts" not in m
    assert all(d is not None for _m, d in out)  # nichts mehr an alle (Operator hätte jedes Fragment)
    evs = [e for e in (bridge.user_turn_event(mm) for mm, d in out if "claude-cli" in d) if e]
    assert [e["text"] for e in evs] == ["Claude, schau mal in den Deploy, und die Tests."]


def test_normal_turn_end_without_fragments_sends_nothing(monkeypatch):
    out, _seen = _entrypoint_transcripts(monkeypatch, False, _frag_events())
    assert [d for _m, d in out if d == ["claude-cli"]] == []


def test_normal_two_turns_after_operator_reacted_are_two_turns(monkeypatch):
    """Positivkontrolle: Operator hat dazwischen gesprochen (say) -> normaler neuer Turn;
    activity/status allein sind keine Antwort -> Ergänzung."""
    ev = (_frag_events("Claude, mach den Deploy.") + [("_op_packet", "operator.say")]
          + _frag_events("Und dann", "die Tests."))
    out, _seen = _entrypoint_transcripts(monkeypatch, False, ev)
    msgs = [m for m, d in out if d == ["claude-cli"]]
    assert [m["text"] for m in msgs] == ["Claude, mach den Deploy.", "Und dann die Tests."]
    assert all("continues" not in m for m in msgs)
    for topic in ("operator.activity", "operator.status"):
        ev = (_frag_events("Claude, mach den Deploy.") + [("_op_packet", topic)]
              + _frag_events("Und dann", "die Tests."))
        out, _seen = _entrypoint_transcripts(monkeypatch, False, ev)
        msgs = [m for m, d in out if d == ["claude-cli"]]
        assert msgs[-1]["text"] == "Claude, mach den Deploy. Und dann die Tests." and "continues" in msgs[-1]


def test_normal_second_turn_without_reaction_continues_first(monkeypatch):
    """Live-Fall 27.10.: zwei Finals, zwei Turn-Enden, Operator ohne Reaktion dazwischen ->
    zweite Nachricht mit continues + ganzem Text."""
    import agent.bridge as bridge

    ev = _frag_events("Es kostet ja a einhundert Chip.") + _frag_events("Pro Stunde?")
    out, _seen = _entrypoint_transcripts(monkeypatch, False, ev)
    msgs = [m for m, d in out if d == ["claude-cli"]]
    assert [m["text"] for m in msgs] == ["Es kostet ja a einhundert Chip.",
                                         "Es kostet ja a einhundert Chip. Pro Stunde?"]
    assert "continues" not in msgs[0] and msgs[1]["continues"] == msgs[0]["id"] != msgs[1]["id"]
    evs = [bridge.user_turn_event(m) for m in msgs]
    assert "continues" not in evs[0] and evs[0]["turn_id"] == msgs[0]["id"]
    assert evs[1]["continues"] == msgs[0]["id"] and evs[1]["text"] == msgs[1]["text"] and evs[1]["note"]
    # dritter Teil ohne Reaktion: weiter an den zweiten gehängt, ganzer Text
    out, _seen = _entrypoint_transcripts(monkeypatch, False, ev + _frag_events("Und wann?"))
    m3 = [m for m, d in out if d == ["claude-cli"]][2]
    assert m3["text"] == "Es kostet ja a einhundert Chip. Pro Stunde? Und wann?"


def test_delta_tell_beendet_die_ergaenzung(monkeypatch):
    """Live 10.11. (solar-swift-clear-3A3N): im Call galt "kein say", Operatoren reagierten per
    delta.tell; jeder neue Turn hing 5 Minuten als Ergänzung am alten (1161 Zeichen, 12-mal gesendet)."""
    ev = (_frag_events("Claude, mach den Deploy.") + [("_op_packet", "delta.tell")]
          + _frag_events("Und dann", "die Tests."))
    out, _seen = _entrypoint_transcripts(monkeypatch, False, ev)
    msgs = [m for m, d in out if d == ["claude-cli"]]
    assert [m["text"] for m in msgs] == ["Claude, mach den Deploy.", "Und dann die Tests."]
    assert all("continues" not in m for m in msgs)


def test_gesprochene_antwort_beendet_die_ergaenzung():
    from agent.worker import OperatorReactions
    r = OperatorReactions()
    r.sent("a", "u1", "x")
    r.sent("b", "u1", "x")
    r.spoken()                                   # Delta hat gesprochen: der nächste Satz ist ein neuer Turn
    assert r.pending("a") is None and r.pending("b") is None


def test_operator_reactions_state():
    from agent.worker import OperatorReactions
    r = OperatorReactions()
    assert r.pending("a") is None
    r.sent("a", "u1", "x")
    r.sent("b", "u1", "x")
    r.on_packet("operator.say_status", "a")      # kein Reaktionsthema
    assert r.pending("a") == ("u1", "x")
    r.on_packet("operator.say", "a")
    assert r.pending("a") is None and r.pending("b") == ("u1", "x")  # je Operator getrennt


def test_normal_late_final_safety_net(monkeypatch):
    """Final ohne weiteres Turn-Ende (nachgerückt): spätestens OPS_TURN_SAFETY_S nach dem
    letzten Final an die Operatoren, aber nie, solange der Nutzer noch spricht."""
    import agent.worker as w
    monkeypatch.setattr(w, "OPS_TURN_SAFETY_S", 0.05)
    out, _seen = _entrypoint_transcripts(monkeypatch, False, _frag_events("Claude, hallo?", end=False)
                                         + [("_sleep", 0.15)])
    assert [m["text"] for m, d in out if d == ["claude-cli"]] == ["Claude, hallo?"]
    out, _seen = _entrypoint_transcripts(monkeypatch, False, _frag_events("Claude,", end=False, still=False)
                                         + [("_sleep", 0.15)])
    assert [m for m, d in out if d == ["claude-cli"]] == []                      # spricht noch
    monkeypatch.setattr(w, "OPS_TURN_HARD_S", 0.1)                              # user_state hängt (Tab zu)
    out, _seen = _entrypoint_transcripts(monkeypatch, False, _frag_events("Claude, deploy das", end=False,
                                                                          still=False) + [("_sleep", 0.3)])
    assert [m["text"] for m, d in out if d == ["claude-cli"]] == ["Claude, deploy das"]


def test_normal_takt_command_not_buffered_for_operators(monkeypatch):
    out, _seen = _entrypoint_transcripts(monkeypatch, False, _frag_events("Updates aus."))
    assert [m for m, d in out if d == ["claude-cli"]] == []


def test_operator_turn_buffer_merges_and_clears():
    from agent.worker import OperatorTurnBuffer
    b = OperatorTurnBuffer()
    assert b.take() is None
    b.add({"role": "user", "text": " Claude,  schau ", "id": "u1", "t": 1.0, "final": True, "speaker": "Inhaber"})
    b.add({"role": "user", "text": "mal.", "id": "u2", "t": 2.0, "final": True})
    assert b.take() == {"role": "user", "text": "Claude, schau mal.", "id": "u1", "t": 1.0, "final": True,
                        "speaker": "Inhaber", "_parts": 2, "_seqs": None, "speaker_owner": False}
    assert b.take() is None


# ----- Live: Nutzer-Turn an Operatoren bei Antwortbeginn (fix/live-user-text-operator) ---
# Gemini schließt das Eingabe-Transkript erst bei turn_complete, also nach Deltas ganzer
# Antwort; Operatoren (Bridge/CLI `next`) bekamen den Turn deshalb erst danach.
def _live_ops(monkeypatch, events, settle="0"):
    monkeypatch.setenv("VOICEHOOK_LIVE_USER_SETTLE_S", settle)
    out, _seen = _entrypoint_transcripts(monkeypatch, True, events)
    to_ops = [(m, d) for m, d in out if d == ["claude-cli"]]
    return out, to_ops


def _ev_turn(final_text="Sag mal, wie weit ist es?", interim="Sag mal, wie weit ist es?",
             *, delta_speaks=True, user_still=True):
    from types import SimpleNamespace as N
    ev = [("user_state_changed", N(new_state="speaking", old_state="listening", created_at=None)),
          ("user_input_transcribed", N(transcript=interim, is_final=False, item_id="GI_1"))]
    if user_still:
        ev.append(("user_state_changed", N(new_state="listening", old_state="speaking", created_at=None)))
    if delta_speaks:
        ev.append(("agent_state_changed", N(new_state="speaking", old_state="listening", created_at=None)))
    ev.append(("_sleep", 0.05))
    ev.append(("user_input_transcribed", N(transcript=final_text, is_final=True, item_id="GI_1")))
    return ev


def test_live_operator_bekommt_nutzer_turn_bei_antwortbeginn(monkeypatch):
    import agent.bridge as bridge

    out, to_ops = _live_ops(monkeypatch, _ev_turn())
    # genau einmal an den Operator, VOR Geminis Final, als finaler user-Turn
    assert len(to_ops) == 1
    m, _ = to_ops[0]
    assert m["role"] == "user" and m["final"] is True and m["text"] == "Sag mal, wie weit ist es?"
    assert m["id"] == "GI_1"
    i_ops = out.index(to_ops[0])
    i_final = next(i for i, (mm, _d) in enumerate(out) if mm["final"] and _d != ["claude-cli"])
    assert i_ops < i_final
    # Geminis Final danach nur an Menschen (Overlay), nicht nochmal an den Operator
    assert out[i_final][1] == ["inhaber-laptop-web"]
    assert all(d is not None for _m, d in out)  # nichts an alle (Operator hätte es doppelt)
    # Bridge `next` macht daraus genau einen type:user mit Text
    evs = [bridge.user_turn_event(mm) for mm, d in out if d is None or "claude-cli" in d]
    evs = [e for e in evs if e is not None]
    assert [(e["type"], e["text"]) for e in evs] == [("user", "Sag mal, wie weit ist es?")]


def test_live_operator_rest_kommt_mit_geminis_final(monkeypatch):
    _out, to_ops = _live_ops(monkeypatch, _ev_turn(final_text="Sag mal, wie weit ist es? Und wann?"))
    assert [m["text"] for m, _ in to_ops] == ["Sag mal, wie weit ist es?", "Und wann?"]


def test_live_ohne_antwort_bleibt_das_final_der_weg(monkeypatch):
    """Delta schweigt (Persona): kein Vorziehen, Geminis Final geht wie bisher an alle."""
    out, to_ops = _live_ops(monkeypatch, _ev_turn(delta_speaks=False))
    assert to_ops == []
    finals = [(m, d) for m, d in out if m["final"]]
    assert len(finals) == 1 and finals[0][1] is None
    assert finals[0][0]["text"] == "Sag mal, wie weit ist es?"


def test_live_kein_vorziehen_solange_nutzer_spricht(monkeypatch):
    """Barge-in: Delta spricht noch, Nutzer redet -> nichts an Operatoren vor dem Final."""
    out, to_ops = _live_ops(monkeypatch, _ev_turn(user_still=False))
    assert to_ops == []
    assert [d for m, d in out if m["final"]] == [None]


def test_live_settle_wartet_auf_stehende_zwischenfassung(monkeypatch):
    """Settle 10 s: in 50 ms geht nichts vorab, das Final bleibt der Weg (an alle)."""
    out, to_ops = _live_ops(monkeypatch, _ev_turn(), settle="10")
    assert to_ops == []
    assert [d for m, d in out if m["final"]] == [None]


def test_linked_human_speaker_names_the_transcribed_human():
    """Mehrere Menschen: user_speaker schweigt, der verlinkte Mensch (RoomIO) wird genannt."""
    from types import SimpleNamespace as N

    import agent.worker as w
    ana = N(identity="anna-web", name="Anna", attributes={}, kind=None)
    oli = N(identity="inhaber-web", name="Inhaber", attributes={}, kind=None)
    room = N(remote_participants={"a": ana, "o": oli})
    sess = N(_room_io=N(linked_participant=N(identity="inhaber-web")))
    assert w.user_speaker(room) is None
    assert w.linked_human_speaker(room, sess) == "Inhaber"
    assert w.linked_human_speaker(room, N(_room_io=None)) is None
    assert w.linked_human_speaker(room, N(_room_io=N(linked_participant=N(identity="weg")))) is None


def test_transcript_segments_hold_resets_text_on_new_provider_item():
    """hold_turn: neue item_id = neuer Turn -> neue Zeile OHNE den Text des vorigen."""
    from agent.worker import TranscriptSegments
    ts = TranscriptSegments(clock=lambda: 1000.0, hold_turn=True)
    a = ts.user("i1", True, "switch to German")
    b = ts.user("i2", True, "build the page")
    assert a["id"] == "i1" and b["id"] == "i2" and b["text"] == "build the page"
    c = ts.user(None, True, "und weiter")                       # ohne item_id: gleicher Turn
    assert c["id"] == "i2" and c["text"] == "build the page und weiter"
    ts.user_turn_end()
    d = ts.user(None, False, "neu")
    assert d["id"] not in ("i1", "i2") and d["text"] == "neu"


def test_transcript_segments_hold_new_row_after_agent_spoke():
    """Live-Bug 29.10. flux-onyx-bold-FEUA: Inhaber spricht im selben Turn weiter, nachdem Delta oder
    ein Agent gesprochen hat. Die gehaltene Zeile stand ÜBER deren Zeile, die Seite zeigte das Neue
    weder in der Live-Zeile (nur die neueste Zeile tickt) noch unten in der Mitschrift (34 von 140
    Finals). Nach fremder Ausgabe beginnt das nächste Stück eine neue Zeile ohne den alten Text."""
    from agent.worker import TranscriptSegments
    now = [1000.0]
    ts = TranscriptSegments(clock=lambda: now[0], hold_turn=True)
    a = ts.user(None, False, "erster")
    b = ts.user(None, True, "erster Teil")
    assert a["id"] == b["id"]
    now[0] = 1003.0
    ts.agent_speaking(1003.0)                       # Delta spricht dazwischen
    now[0] = 1005.0
    ts.user_speaking(1005.0)
    c = ts.user(None, False, "zweiter")
    assert c["id"] != b["id"] and c["text"] == "zweiter" and c["t"] == 1005.0
    d = ts.user(None, True, "zweiter Teil")
    assert d["id"] == c["id"] and d["text"] == "zweiter Teil"
    e = ts.user(None, True, "und dritter")         # ohne fremde Ausgabe: dieselbe Zeile wie bisher
    assert e["id"] == c["id"] and e["text"] == "zweiter Teil und dritter"
    assert ts.held_since is not None                # Operator-Takt des Turns läuft weiter


def test_transcript_segments_agent_speaking_mid_fragment_keeps_row():
    """Agent beginnt mitten in einer Zwischenfassung: das Final dieses Stücks bleibt in seiner Zeile
    (kein doppelter Text), erst das nächste Stück beginnt die neue Zeile."""
    from agent.worker import TranscriptSegments
    ts = TranscriptSegments(clock=lambda: 1000.0, hold_turn=True)
    a = ts.user(None, False, "eins")
    ts.agent_speaking(1000.5)
    b = ts.user(None, True, "eins zwei")
    assert b["id"] == a["id"] and b["text"] == "eins zwei"
    c = ts.user(None, False, "drei")
    assert c["id"] != a["id"] and c["text"] == "drei"


def test_gehaltene_zeile_schliesst_nach_pause_und_hoechstalter():
    """Produktentscheidung 06.11. (rapid-nova-signal-ST27): ohne Delta-/Agenten-Rede endete die Zeile nie, dieselbe
    id wuchs auf 46 Fassungen. Nach HOLD_GAP_S Pause oder HOLD_MAX_S beginnt eine neue Zeile."""
    from agent.worker import TranscriptSegments

    t = [1000.0]
    seg = TranscriptSegments(clock=lambda: t[0], hold_turn=True)
    a = seg.user(None, True, "Erster Satz.")
    t[0] += 3
    b = seg.user(None, True, "Zweiter Satz.")
    assert b["id"] == a["id"] and b["text"] == "Erster Satz. Zweiter Satz."   # kurze Pause: gleiche Zeile
    t[0] += TranscriptSegments.HOLD_GAP_S + 1
    c = seg.user(None, True, "Neuer Gedanke.")
    assert c["id"] != a["id"] and c["text"] == "Neuer Gedanke."               # lange Pause: neue Zeile
    for _ in range(int(TranscriptSegments.HOLD_MAX_S / 5) + 1):              # Dauerrede ohne Pause
        t[0] += 5
        d = seg.user(None, True, "weiter.")
    assert d["id"] != c["id"]                                                  # spätestens nach 60 s neu
    t[0] += 20
    e = seg.user(None, False, "Zwischen")                                     # Zwischenfassung beginnt
    t[0] += 20
    f = seg.user(None, True, "Zwischenfassung fertig.")
    assert f["id"] == e["id"]                                                  # nie mitten im Stück


def test_speaker_owner_nur_mit_signiertem_attribut():
    """Nina/Team 10.11. (voicehook-agents PR 54): Agenten auf Kundenservern hören nur auf den Besitzer; das
    Transkript trägt speaker_owner aus dem signierten vh.owner, nie aus Name oder Label (fail-closed)."""
    from types import SimpleNamespace

    from agent.worker import speaker_owner
    assert speaker_owner(SimpleNamespace(attributes={"vh.owner": "1"})) is True
    assert speaker_owner(SimpleNamespace(attributes={"vh.name": "Inhaber"}, name="Inhaber")) is False
    assert speaker_owner(None) is False


def test_nutzer_final_traegt_speaker_owner(monkeypatch):
    out, _seen = _entrypoint_transcripts(monkeypatch, False, _frag_events("Claude, mach den Deploy."))
    users = [m for m, _d in out if m.get("role") == "user"]
    assert users and all("speaker_owner" in m for m in users)
    assert all(m["speaker_owner"] is False for m in users)   # Mensch im Test ohne vh.owner: Gast
    # Positivkontrolle (Review #928): signierter Besitzer -> true
    out, _seen = _entrypoint_transcripts(monkeypatch, False, _frag_events("Claude, mach den Deploy."),
                                         human_attrs={"vh.owner": "1"})
    users = [m for m, _d in out if m.get("role") == "user"]
    assert users and all(m["speaker_owner"] is True for m in users)


def test_bridge_reicht_speaker_owner_durch():
    from agent import bridge
    ev = bridge.user_turn_event({"role": "user", "final": True, "text": "x", "speaker_owner": True})
    assert ev["speaker_owner"] is True
    ev = bridge.user_turn_event({"role": "user", "final": True, "text": "x", "speaker_owner": "true"})
    assert ev["speaker_owner"] is False                       # nur echtes True, sonst False
    assert bridge.helper_user_turn_event("x", "Remo")["speaker_owner"] is False


def test_puffer_merkt_turn_nummern_der_fragmente():
    """D8: solo_wake prüft je Turn, ob Delta weitergereicht hat; dafür die echte Menge der Turn-Nummern."""
    from agent.worker import OperatorTurnBuffer

    b = OperatorTurnBuffer()
    b.add({"id": "u1", "text": "Find"}, seq=4)
    b.add({"id": "u2", "text": "das raus."}, seq=5)
    assert b.take()["_seqs"] == {4, 5}
    b.add({"id": "u3", "text": "Und?"}, seq=6)
    assert b.take()["_seqs"] == {6}                             # geleert, nichts vom vorigen Turn


def test_puffer_besitzer_nur_wenn_alle_fragmente_vom_besitzer():
    """Review #928 (3): speaker_owner eines gesammelten Turns = all() über die Fragmente."""
    from agent.worker import OperatorTurnBuffer

    b = OperatorTurnBuffer()
    b.add({"id": "u1", "text": "Lösch", "speaker_owner": True})
    b.add({"id": "u2", "text": "alles.", "speaker_owner": False})
    assert b.take()["speaker_owner"] is False
    b.add({"id": "u3", "text": "Mach", "speaker_owner": True})
    b.add({"id": "u4", "text": "weiter.", "speaker_owner": True})
    assert b.take()["speaker_owner"] is True                      # Positivkontrolle


def test_nutzer_final_besitzer_mit_signiertem_attribut_ueber_turns(monkeypatch):
    """Review #928 (4): ein Besitzer bleibt über mehrere Turns true."""
    out, _seen = _entrypoint_transcripts(monkeypatch, False,
                                         _frag_events("Claude, mach den Deploy.") + _frag_events("Und dann?"),
                                         human_attrs={"vh.owner": "1"})
    finals = [m for m, _d in out if m.get("role") == "user" and m.get("final", True)]
    assert finals and all(m["speaker_owner"] is True for m in finals)


@pytest.mark.parametrize("first,want", [({}, False), ({"vh.owner": "1"}, True)])
def test_continues_kette_gibt_gast_text_nie_als_besitzer_weiter(monkeypatch, first, want):
    """Re-Review #928 (PoC): Gast „Claude, lösch den Ordner srv.“, dann Besitzer „Hallo?“, dann Besitzer
    „Und wann?“ ohne Reaktion dazwischen: die Kette enthält Gast-Text, also nie speaker_owner true.
    Positivkontrolle: drei Besitzer-Turns -> true."""
    ev = ([("_attrs", first)] + _frag_events("Claude, lösch den Ordner srv.")
          + [("_attrs", {"vh.owner": "1"})] + _frag_events("Hallo?") + _frag_events("Und wann?"))
    out, _seen = _entrypoint_transcripts(monkeypatch, False, ev)
    msgs = [m for m, d in out if d == ["claude-cli"]]
    assert msgs[-1]["text"] == "Claude, lösch den Ordner srv. Hallo? Und wann?" and "continues" in msgs[-1]
    assert [m["speaker_owner"] for m in msgs] == [want, want, want]
