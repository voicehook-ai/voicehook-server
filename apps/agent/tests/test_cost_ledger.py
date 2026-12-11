"""Kosten-Ledger je Call (Billing-Audit Punkt 5): eine Zeile in billing.sqlite/call_ledger
beim Call-Ende, für jeden Zahler (auch Owner/Operator/Gratis), Mengen aus dem CostMeter,
Schreibfehler blockieren den Abbau nie; Auswertung über scripts/ledger_report.py."""

from __future__ import annotations

import asyncio
import importlib.util
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from livekit.agents.metrics import LLMMetrics, RealtimeModelMetrics

import agent.worker as w
from agent import freetier, live
from agent.billing import db, ledger, pricing

from .billing_helpers import paid_account
from .test_worker import _Emitter, _metric

REPORT = Path(__file__).resolve().parents[3] / "scripts" / "ledger_report.py"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    for k in ("VOICEHOOK_PRICE_FACTOR_NORMAL", "VOICEHOOK_PRICE_FACTOR_LIVE", "VOICEHOOK_VAT_RATE",
              "VOICEHOOK_USD_EUR", "VH_FREE_EXEMPT_KEYS", "VH_FREE_EXEMPT_ACCOUNTS"):
        monkeypatch.delenv(k, raising=False)


def _llm(prompt: int, completion: int, total: int) -> LLMMetrics:
    return LLMMetrics(label="g", request_id="r", timestamp=0.0, duration=1.0, ttft=0.1,
                      cancelled=False, completion_tokens=completion, prompt_tokens=prompt,
                      prompt_cached_tokens=0, total_tokens=total, tokens_per_second=0.0)


def _rt(*, audio_in: int, text_in: int, cached: int, audio_out: int, text_out: int,
        thinking: int = 0) -> RealtimeModelMetrics:
    i, o = audio_in + text_in, audio_out + text_out
    return RealtimeModelMetrics(
        label="g", request_id="r", timestamp=0.0, input_tokens=i, output_tokens=o,
        total_tokens=i + o + thinking,
        input_token_details=RealtimeModelMetrics.InputTokenDetails(
            audio_tokens=audio_in, text_tokens=text_in, cached_tokens=cached),
        output_token_details=RealtimeModelMetrics.OutputTokenDetails(
            audio_tokens=audio_out, text_tokens=text_out))


class _Gate:
    """SpeechGate-Attrappe: so viele Sekunden hat der Mensch gesprochen (Gate passed)."""

    passed_s = 42.25

    def __init__(self, *_a, **_k):
        pass


def _run(monkeypatch, *, live_mode=False, metrics=(), summary=(), room="r1", gate=False,
         end=True, shutdown_cb=False):
    """entrypoint mit Fake-Raum/Session; Metriken senden, dann Call-Ende über session close."""
    import agent.gate as gate_mod
    import agent.history as history

    if live_mode:
        monkeypatch.setenv("VOICEHOOK_PIPELINE", "live")
    else:
        monkeypatch.delenv("VOICEHOOK_PIPELINE", raising=False)
        monkeypatch.setenv("VOICEHOOK_STT_GATE", "1" if gate else "0")
        if gate:
            monkeypatch.setattr(gate_mod, "load_vad", lambda: object())
            monkeypatch.setattr(gate_mod, "SpeechGate", _Gate)
        monkeypatch.setenv("VOICEHOOK_DELTA_SUMMARY", "1")
    sum_llm = _Emitter()

    async def _summ(_p: str) -> str:
        return ""

    _summ.llm = sum_llm  # type: ignore[attr-defined]
    monkeypatch.setattr(history, "gemini_summarizer", lambda *a, **k: _summ)
    session = _Emitter()
    session.start = AsyncMock()
    session.aclose = AsyncMock()
    session.say = MagicMock(return_value=SimpleNamespace(wait_for_playout=AsyncMock()))
    session.generate_reply = MagicMock(return_value=SimpleNamespace(wait_for_playout=AsyncMock()))
    monkeypatch.setattr(w, "build_session", lambda **_: session)
    r = _Emitter()
    r.name = room
    r.remote_participants = {}
    r.local_participant = SimpleNamespace(identity="voice-ai", publish_data=AsyncMock())
    ctx = SimpleNamespace(connect=AsyncMock(), room=r, job=SimpleNamespace(id="j1"),
                          shutdown=MagicMock(), delete_room=AsyncMock())
    cbs: list = []
    if shutdown_cb:
        ctx.add_shutdown_callback = cbs.append

    async def _go():
        await w.entrypoint(ctx)
        for m in metrics:
            session.emit("metrics_collected", SimpleNamespace(metrics=m))
            await asyncio.sleep(0)
        for m in summary:
            sum_llm.emit("metrics_collected", m)
            await asyncio.sleep(0)
        if end:
            session.emit("close", SimpleNamespace(reason=SimpleNamespace(value="user_initiated")))
        for _ in range(10):
            await asyncio.sleep(0)
        for cb in cbs:
            if getattr(cb, "__name__", "") == "_ledger_on_shutdown":
                await cb("worker_drain")

    asyncio.run(_go())
    return ctx


def _rows() -> list[dict]:
    conn = db.connect()
    try:
        return [dict(r) for r in conn.execute("SELECT * FROM call_ledger ORDER BY id").fetchall()]
    finally:
        conn.close()


# ---- Normal: alle Einheiten, Wallet-Zahler ------------------------------------

def test_normal_wallet_call_writes_one_row_with_all_units(monkeypatch):
    acc = paid_account(1000, session_id="cs_led")[0]
    db.bind_room("r1", acc, "normal")
    stt = _metric("STTMetrics", audio_duration=60.0)
    tts = _metric("TTSMetrics", characters_count=1000)
    main = _llm(2000, 100, 2600)          # 500 Denk-Tokens
    summ = _llm(4000, 200, 4200)
    ctx = _run(monkeypatch, metrics=[stt, tts, main], summary=[summ], gate=True)

    rows = _rows()
    assert len(rows) == 1
    r = rows[0]
    usd = (60 * live.PRICE_STT_PER_S + 1000 * live.PRICE_TTS_PER_CHAR
           + (2000 + 4000) * live.PRICE_LLM_IN + (600 + 200) * live.PRICE_LLM_OUT)
    billed = sum(pricing.charge_ueur(u, "normal") for u in (
        60 * live.PRICE_STT_PER_S, 1000 * live.PRICE_TTS_PER_CHAR,
        2000 * live.PRICE_LLM_IN + 600 * live.PRICE_LLM_OUT,
        4000 * live.PRICE_LLM_IN + 200 * live.PRICE_LLM_OUT))
    assert r["room"] == "r1" and r["job"] == "j1" and r["mode"] == "normal"
    assert r["payer_category"] == "wallet" and r["account_id"] == acc
    assert r["stt_audio_s"] == 60.0 and r["tts_chars"] == 1000
    assert r["llm_in_tokens"] == 6000
    assert r["llm_out_tokens"] == 800            # inkl. 500 Denk-Tokens
    assert r["llm_total_tokens"] == 6800
    assert r["summarizer_tokens"] == 4200
    assert r["human_speech_s"] == pytest.approx(42.2, abs=0.06)
    assert r["usd_cost"] == pytest.approx(usd, abs=1e-6)
    assert r["prices_as_of"] == live.PRICES_AS_OF
    assert r["billed_ueur"] == billed
    assert r["charged_wallet_ueur"] == 10_000_000 - db.balance_ueur(acc) == billed
    assert r["charged_free_ueur"] == 0
    assert r["end_reason"] == "session_close:user_initiated"
    assert r["live_in_audio_tokens"] == r["live_out_text_tokens"] == 0
    assert r["started_at"] <= r["ended_at"] and r["duration_s"] >= 0
    ctx.shutdown.assert_called_once()
    assert db.room_binding("r1")[2] == "closed"   # Wallet-Bindung wird weiter geschlossen


def test_gratis_room_books_free_pot_share(monkeypatch):
    freetier.register_room("r1", "normal", ["anon:" + "b" * 64])
    stt = _metric("STTMetrics", audio_duration=60.0)
    _run(monkeypatch, metrics=[stt])
    r = _rows()[0]
    assert r["payer_category"] == "free" and r["account_id"] is None
    assert r["charged_free_ueur"] == r["billed_ueur"] == pricing.charge_ueur(60 * live.PRICE_STT_PER_S,
                                                                            "normal")
    assert r["charged_wallet_ueur"] == 0
    assert r["human_speech_s"] is None   # Gate aus


# ---- Live: Text/Audio/Cache getrennt ------------------------------------------

def test_live_call_records_realtime_units(monkeypatch):
    freetier.register_room("r1", "live", [], exempt=True)
    m = _rt(audio_in=1000, text_in=200, cached=300, audio_out=500, text_out=40, thinking=60)
    _run(monkeypatch, live_mode=True, metrics=[m, m])
    r = _rows()[0]
    assert r["mode"] == "live" and r["payer_category"] == "operator"
    assert r["live_in_text_tokens"] == 400
    assert r["live_in_audio_tokens"] == 2000
    assert r["live_in_cached_tokens"] == 600
    assert r["live_out_text_tokens"] == 200      # 2 x (40 Text + 60 Denken)
    assert r["live_out_audio_tokens"] == 1000
    assert r["usd_cost"] == pytest.approx(2 * live.live_cost_usd(m), abs=1e-6)
    assert r["stt_audio_s"] == 0 and r["llm_total_tokens"] == 0
    assert r["human_speech_s"] is None
    assert r["charged_free_ueur"] == r["charged_wallet_ueur"] == 0


# ---- Owner / Operator: genau dort fehlte jede Kostenspur ------------------------

def test_owner_room_is_recorded_without_charge(monkeypatch):
    key = "anon:" + "a" * 64
    monkeypatch.setenv("VH_FREE_EXEMPT_KEYS", key)
    freetier.register_room("r1", "normal", [key])
    stt = _metric("STTMetrics", audio_duration=120.0)
    _run(monkeypatch, metrics=[stt])
    r = _rows()[0]
    assert r["payer_category"] == "owner"
    assert r["usd_cost"] == pytest.approx(120 * live.PRICE_STT_PER_S, abs=1e-6)
    assert r["billed_ueur"] > 0
    assert r["charged_free_ueur"] == r["charged_wallet_ueur"] == 0


def test_operator_room_is_recorded(monkeypatch):
    freetier.register_room("r1", "normal", [], exempt=True)
    _run(monkeypatch, metrics=[_metric("TTSMetrics", characters_count=10)])
    r = _rows()[0]
    assert r["payer_category"] == "operator" and r["tts_chars"] == 10


@pytest.mark.parametrize(("flags", "want"), [
    ({"operator": True, "owner": True, "wallet": True, "free": True}, "operator"),
    ({"operator": False, "owner": True, "wallet": True, "free": True}, "owner"),
    ({"operator": False, "owner": False, "wallet": True, "free": True}, "wallet"),
    ({"operator": False, "owner": False, "wallet": False, "free": True}, "free"),
    ({"operator": False, "owner": False, "wallet": False, "free": False}, "anonymous"),
])
def test_payer_category_order(flags, want):
    assert ledger.payer_category(**flags) == want


# ---- Robustheit -----------------------------------------------------------------

def test_write_error_never_blocks_call_end(monkeypatch, caplog):
    acc = paid_account(1000, session_id="cs_err")[0]
    db.bind_room("r1", acc, "normal")

    def _boom(_rec):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(ledger, "insert", _boom)
    with caplog.at_level("WARNING", logger="voicehook.ledger"):
        ctx = _run(monkeypatch, metrics=[_metric("STTMetrics", audio_duration=1.0)])
    ctx.shutdown.assert_called_once()              # Abbau läuft durch
    assert db.room_binding("r1")[2] == "closed"    # Wallet-Bindung trotzdem zu
    assert any("[ledger] write" in rec.message for rec in caplog.records)
    assert _rows() == []


def test_shutdown_without_call_guard_still_writes_once(monkeypatch):
    freetier.register_room("r1", "normal", [], exempt=True)
    _run(monkeypatch, metrics=[_metric("STTMetrics", audio_duration=2.0)], end=False, shutdown_cb=True)
    rows = _rows()
    assert len(rows) == 1 and rows[0]["end_reason"] == "shutdown:worker_drain"


def test_guard_end_then_shutdown_callback_is_one_row(monkeypatch):
    freetier.register_room("r1", "normal", [], exempt=True)
    _run(monkeypatch, metrics=[_metric("STTMetrics", audio_duration=2.0)], shutdown_cb=True)
    rows = _rows()
    assert len(rows) == 1 and rows[0]["end_reason"] == "session_close:user_initiated"


def test_no_transcripts_or_emails_in_schema():
    db.connect().close()
    conn = db.connect()
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(call_ledger)").fetchall()}
    finally:
        conn.close()
    assert cols == {"id", *ledger.COLUMNS}
    assert not any(x in c for c in cols for x in ("email", "transcript", "summary"))
    assert {c for c in cols if "text" in c} == {"live_in_text_tokens", "live_out_text_tokens"}  # Mengen


# ---- Migration --------------------------------------------------------------------

def test_migration_adds_table_to_existing_file_idempotently(tmp_path, monkeypatch):
    state = tmp_path / "old"
    state.mkdir()
    monkeypatch.setenv("VOICEHOOK_STATE_DIR", str(state))
    c = sqlite3.connect(state / "billing.sqlite")   # Altbestand ohne call_ledger
    c.executescript(
        "CREATE TABLE accounts (id TEXT PRIMARY KEY, email TEXT NOT NULL, balance_ueur INTEGER"
        " NOT NULL DEFAULT 0, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);"
        "INSERT INTO accounts VALUES ('acc_1', 'x@example.com', 5, 't', 't');")
    c.close()
    for _ in range(2):                                # zweimal "Prozessstart"
        db._INITIALIZED_PATHS.discard(str(db.db_path()))
        db.connect().close()
    rec = {c: 0 for c in ledger.COLUMNS} | {"room": "r", "job": "j", "mode": "normal",
                                             "payer_category": "free", "account_id": None,
                                             "started_at": "2026-10-09T00:00:00+00:00",
                                             "ended_at": "2026-10-09T00:01:00+00:00",
                                             "human_speech_s": None, "prices_as_of": "x",
                                             "end_reason": "idle_no_human"}
    ledger.insert(rec)
    ledger.insert(rec)                                # gleicher Job: bleibt eine Zeile
    assert len(_rows()) == 1
    assert db.balance_ueur("acc_1") == 5               # Altdaten unberührt


# ---- Report -------------------------------------------------------------------------

def _load_report():
    spec = importlib.util.spec_from_file_location("ledger_report", REPORT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _rec(job, day, mode, payer, dur, usd, billed=0, free=0, wallet=0, speech=None):
    return {c: 0 for c in ledger.COLUMNS} | {
        "room": "r", "job": job, "mode": mode, "payer_category": payer, "account_id": None,
        "started_at": f"{day}T10:00:00+00:00", "ended_at": f"{day}T10:05:00+00:00",
        "duration_s": dur, "human_speech_s": speech, "usd_cost": usd, "prices_as_of": "x",
        "billed_ueur": billed, "charged_free_ueur": free, "charged_wallet_ueur": wallet,
        "end_reason": "idle_no_human"}


def test_report_sums_per_day_mode_payer(capsys):
    for rec in (
        _rec("1", "2026-10-08", "normal", "owner", 120, 0.02, billed=70_000, speech=30),
        _rec("2", "2026-10-08", "normal", "owner", 60, 0.01, billed=30_000, speech=15),
        _rec("3", "2026-10-08", "live", "wallet", 300, 0.30, billed=500_000, wallet=500_000),
        _rec("4", "2026-10-09", "normal", "free", 60, 0.006, billed=20_000, free=20_000),
    ):
        ledger.insert(rec)
    rep = _load_report()
    conn = sqlite3.connect(f"file:{db.db_path()}?mode=ro", uri=True)
    try:
        rows = rep.report(conn, by=["day", "mode", "payer"])
        by_mode = rep.report(conn, by=["mode"], since="2026-10-08", until="2026-10-08")
    finally:
        conn.close()
    owner = rows[1]
    assert (owner["day"], owner["mode"], owner["payer"]) == ("2026-10-08", "normal", "owner")
    assert owner["calls"] == 2 and owner["min"] == 3.0 and owner["speech_min"] == 0.8
    assert owner["usd"] == 0.03 and owner["usd_min"] == 0.01 and owner["billed_eur"] == 0.1
    total = rows[-1]
    assert total["day"] == "TOTAL" and total["calls"] == 4
    assert total["usd"] == pytest.approx(0.336) and total["wallet_eur"] == 0.5 and total["free_eur"] == 0.02
    assert [(r["mode"], r["calls"]) for r in by_mode] == [("live", 1), ("normal", 2), ("TOTAL", 3)]
    assert by_mode[0]["usd_min"] == 0.06

    assert rep.main(["--db", str(db.db_path()), "--by", "mode"]) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[0].split() == ["mode", "calls", "min", "speech_min", "usd", "usd_min",
                                           "billed_eur", "free_eur", "wallet_eur",
                                           "selfhost_min", "selfhost_chars"]
    assert "TOTAL" in out


def test_report_eigene_stimme_und_gpu_leerlauf():
    from agent import selfhost_cost

    rec = _rec("1", "2026-10-22", "normal", "owner", 600, 0.10, billed=50_000)
    ledger.insert(rec | {"selfhost_tts_s": 300.0, "selfhost_tts_chars": 1200})
    ledger.insert(_rec("2", "2026-10-22", "normal", "free", 60, 0.01))
    rep = _load_report()

    def _report(**kw):
        conn = sqlite3.connect(f"file:{db.db_path()}?mode=ro", uri=True)
        try:
            return rep.report(conn, **kw)
        finally:
            conn.close()

    rows = _report(by=["day"])
    # Positivkontrolle ohne Posten: nur Calls, TOTAL = Calls
    assert [r["day"] for r in rows] == ["2026-10-22", "TOTAL"]
    assert rows[0]["selfhost_min"] == 5.0 and rows[0]["selfhost_chars"] == 1200
    assert rows[-1]["usd"] == pytest.approx(0.11)
    selfhost_cost.book_overhead(day="2026-10-22", server_id="pod1", kind="pod", phase="cold",
                                seconds=240, usd_h=1.5)
    selfhost_cost.book_overhead(day="2026-10-22", server_id="pod1", kind="pod", phase="idle",
                                seconds=600, usd_h=1.5)
    selfhost_cost.book_overhead(day="2026-10-23", server_id="pod2", kind="pod", phase="idle",
                                seconds=60, usd_h=1.5)
    rows = _report(by=["day", "payer"])
    idle = [r for r in rows if r["payer"] == rep.OVERHEAD_LABEL]
    assert [(r["day"], r["calls"], r["selfhost_min"], r["billed_eur"]) for r in idle] == [
        ("2026-10-22", 0, 14.0, 0.0), ("2026-10-23", 0, 1.0, 0.0)]
    assert idle[0]["usd"] == pytest.approx(0.35)          # 840 s x 1,5 USD/h, ohne Kundenpreis
    total = rows[-1]
    assert total["calls"] == 2 and total["billed_eur"] == 0.05
    assert total["usd"] == pytest.approx(0.11 + 0.35 + 0.025)
    one = _report(by=["day"], since="2026-10-23")
    assert [(r["day"], r["usd"]) for r in one] == [("2026-10-23", 0.025), ("TOTAL", 0.025)]
    flat = _report(by=[])
    assert [r.get("all") for r in flat[-2:]] == [rep.OVERHEAD_LABEL, "TOTAL"]


def test_report_missing_table_or_file(tmp_path):
    rep = _load_report()
    assert rep.main(["--db", str(tmp_path / "nope.sqlite")]) == 2
    empty = tmp_path / "e.sqlite"
    sqlite3.connect(empty).close()
    assert rep.main(["--db", str(empty)]) == 3
    with pytest.raises(ValueError):
        rep.report(sqlite3.connect(":memory:"), by=["room"])
