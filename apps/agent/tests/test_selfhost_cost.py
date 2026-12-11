"""Kosten der eigenen Stimme (selfhost_cost.py, live.metric_cost_usd, RoutedTTS-Metriken).

Sätze vom eigenen Server buchen keine Google-Zeichen; Google-Rückfälle schon (je Satz genau
EINE Metrik, keine Doppelzählung). Pod-Zeit: Preis je Stunde aus der Env, anteilig je Call
mit aktiver eigener Stimme, durch denselben Buchungspfad (CostMeter, Ledger-Spalten).
Jeder Test hat eine Positivkontrolle.
"""

from __future__ import annotations

import asyncio
import logging

import pytest
from livekit.agents.metrics import TTSMetrics
from livekit.agents.metrics.base import Metadata

from agent import live, selfhost_cost
from agent.billing import db, ledger
from agent.selfhost_cost import SelfhostClock, SelfhostTTSMetrics

from .test_selfhost_tts import G_PCM, SH_PCM, _routed, _say, server  # noqa: F401  Fixture


def _tts(chars: int, provider: str) -> TTSMetrics:
    return TTSMetrics(label="t", request_id="r", timestamp=0.0, ttfb=0.1, duration=0.2,
                      audio_duration=1.0, cancelled=False, characters_count=chars, streamed=False,
                      metadata=Metadata(model_name="m", model_provider=provider))


@pytest.fixture(autouse=True)
def _rate(monkeypatch, tmp_path):
    monkeypatch.setenv("VOICEHOOK_STATE_DIR", str(tmp_path))
    monkeypatch.delenv(selfhost_cost.ENV_RATE, raising=False)
    monkeypatch.setattr(selfhost_cost, "_warned_rate", False)


# ----- Preis je Metrik ------------------------------------------------------------------------
def test_selfhost_satz_bucht_keine_google_zeichen():
    m = live.CostMeter("pipeline")
    assert m.add(_tts(100, "selfhost")) == 0.0
    assert m.basis == {"selfhost_tts_chars": 100} and m.usd == 0.0
    # Positivkontrolle: Google-Rückfall (Provider der Google-TTS) kostet Google-Preis je Zeichen
    usd = m.add(_tts(100, "Google Cloud Platform"))
    assert usd == pytest.approx(100 * live.PRICE_TTS_PER_CHAR) and usd > 0
    assert m.basis == {"selfhost_tts_chars": 100, "tts_chars": 100}
    # alte Metrik ohne Metadaten: wie bisher Google
    m2 = live.CostMeter("pipeline")
    old = TTSMetrics(label="t", request_id="r", timestamp=0.0, ttfb=0.1, duration=0.2,
                     audio_duration=1.0, cancelled=False, characters_count=10, streamed=False)
    assert m2.add(old) == pytest.approx(10 * live.PRICE_TTS_PER_CHAR)


def test_pod_zeit_metrik_im_meter_und_ledger():
    m = live.CostMeter("pipeline")
    m.add(SelfhostTTSMetrics(seconds=60.0, calls=2, share_s=30.0, usd=0.00575))
    assert m.usd == pytest.approx(0.00575)
    assert m.payload()["basis"] == {"selfhost_tts_s": 30.0}
    row = ledger.CallLedger("r", "normal", job="j").row(
        meter=m, payer="owner", account_id=None, human_speech_s=None, charged_free_ueur=0,
        charged_wallet_ueur=0, billed_ueur=0, end_reason="hangup")
    assert row["selfhost_tts_s"] == 30.0 and row["tts_chars"] == 0
    assert row["usd_cost"] == pytest.approx(0.00575, abs=1e-6)
    ledger.insert(row)  # Spalten existieren (Migration)
    conn = db.connect()
    try:
        got = conn.execute("SELECT selfhost_tts_s, selfhost_tts_chars, usd_cost FROM call_ledger"
                           " WHERE room='r'").fetchone()
    finally:
        conn.close()
    assert tuple(got) == (30.0, 0, pytest.approx(0.00575, abs=1e-6))


# ----- Env -------------------------------------------------------------------------------------
def test_preis_aus_env_default_null_mit_einmaligem_hinweis(monkeypatch, caplog):
    caplog.set_level(logging.WARNING, logger="voicehook.selfhost_cost")
    assert selfhost_cost.rate_usd_per_h() == 0.0
    assert selfhost_cost.rate_usd_per_h() == 0.0
    assert sum(selfhost_cost.ENV_RATE in r.getMessage() for r in caplog.records) == 1
    for bad in ("abc", "-1", "nan"):
        monkeypatch.setenv(selfhost_cost.ENV_RATE, bad)
        assert selfhost_cost.rate_usd_per_h() == 0.0
    # Positivkontrolle: gesetzt (auch mit Komma)
    monkeypatch.setenv(selfhost_cost.ENV_RATE, "0,69")
    assert selfhost_cost.rate_usd_per_h() == pytest.approx(0.69)


# ----- Takt und Anteil -------------------------------------------------------------------------
class _Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


def _clock(active: list[bool], booked: list, n: list[int] | None = None, **kw):
    c = _Clock()
    counter = (lambda _r, _j: n[0]) if n is not None else selfhost_cost.heartbeat
    left: list[str] = []
    sc = SelfhostClock(kw.pop("room", "room-a"), "job-1", is_active=lambda: active[0],
                       book=booked.append, clock=c, counter=counter,
                       leaver=lambda r, j: left.append(r), **kw)
    return sc, c, left


def test_allein_voller_pod_preis_je_minute(monkeypatch):
    monkeypatch.setenv(selfhost_cost.ENV_RATE, "0.69")
    booked: list = []
    sc, c, _ = _clock([True], booked, n=[1])
    c.t = 60.0
    m = sc.step()
    assert m.calls == 1 and m.share_s == 60.0
    assert m.usd == pytest.approx(0.69 / 60)            # eine Minute volle Pod-Kosten
    assert booked == [m]


def test_zwei_calls_zahlen_je_die_ganze_karte(monkeypatch):
    """Produktentscheidung 28.10.: pro Nutzer die ganze Karte, Teilen ist Puffer, kein Rabatt."""
    monkeypatch.setenv(selfhost_cost.ENV_RATE, "0.69")
    booked_a: list = []
    booked_b: list = []
    a, ca, _ = _clock([True], booked_a, room="room-a")
    b, cb, _ = _clock([True], booked_b, room="room-b")
    ca.t = cb.t = 60.0
    b.price(*b.measure())           # b schreibt seinen Herzschlag zuerst (im echten Betrieb: Takt)
    ma = a.step()
    assert ma.calls == 2 and ma.usd == pytest.approx(0.69 / 60) and ma.share_s == 60.0
    # Positivkontrolle: b weg (leave) -> a trägt wieder allein
    selfhost_cost.leave("room-b", "job-1")
    ca.t = 120.0
    assert a.step().calls == 1


def test_inaktiv_bucht_nichts_und_verlaesst(monkeypatch):
    monkeypatch.setenv(selfhost_cost.ENV_RATE, "0.69")
    booked: list = []
    active = [False]
    sc, c, left = _clock(active, booked, n=[1])
    c.t = 30.0
    assert sc.step() is None and booked == []
    # Positivkontrolle: aktiv -> bucht; wieder aus -> Herzschlag weg, keine Buchung
    active[0] = True
    c.t = 60.0
    assert sc.step().seconds == 30.0
    active[0] = False
    c.t = 90.0
    assert sc.step() is None and left == ["room-a"] and len(booked) == 1


def test_stop_bucht_rest_einmal(monkeypatch):
    monkeypatch.setenv(selfhost_cost.ENV_RATE, "3.6")  # 0,001 USD je Sekunde
    booked: list = []
    sc, c, left = _clock([True], booked, n=[1])
    c.t = 12.0
    sc.stop()
    sc.stop()
    assert len(booked) == 1 and booked[0].usd == pytest.approx(0.012)
    assert left == ["room-a"] and sc.step() is None


def test_ohne_preis_null_usd_aber_sekunden(monkeypatch):
    booked: list = []
    sc, c, _ = _clock([True], booked, n=[1])
    c.t = 30.0
    m = sc.step()
    assert m.usd == 0.0 and m.share_s == 30.0


async def test_run_takt_bucht_im_hintergrund(monkeypatch):
    monkeypatch.setenv(selfhost_cost.ENV_RATE, "0.69")
    booked: list = []
    sc = SelfhostClock("room-r", "j", is_active=lambda: True, book=booked.append, tick_s=0.05)
    task = asyncio.create_task(sc.run())
    for _ in range(100):  # erster Takt legt die DB an (Migration), danach schnell
        if len(booked) >= 2:
            break
        await asyncio.sleep(0.05)
    sc.stop()
    await asyncio.wait_for(task, 1)
    assert len(booked) >= 2 and all(m.usd > 0 for m in booked)


# ----- RoutedTTS: genau eine Metrik je Satz, richtiger Provider ---------------------------------
def _collect(r) -> list:
    got: list = []
    r.on("metrics_collected", got.append)
    return got


async def test_routed_selfhost_satz_meldet_selfhost_einmal(server):  # noqa: F811
    r, g, sh = await _routed()
    got = _collect(r)
    assert (await _say(r, "Ein Satz.")).startswith(SH_PCM[:100])
    await asyncio.sleep(0.05)
    assert [m.metadata.model_provider for m in got] == ["selfhost"]
    assert r.selfhost_active()
    meter = live.CostMeter("pipeline")
    for m in got:
        meter.add(m)
    assert meter.usd == 0.0 and "tts_chars" not in meter.basis
    await r.aclose()


async def test_routed_rueckfall_meldet_google_genau_einmal(server):  # noqa: F811
    server.mode = "500"
    r, g, sh = await _routed()
    got = _collect(r)
    assert (await _say(r, "Ein Satz.")).startswith(G_PCM[:100])
    await asyncio.sleep(0.05)
    providers = [m.metadata.model_provider for m in got]
    assert len(got) == 1 and providers != ["selfhost"]     # Rückfall: Google, nicht doppelt
    meter = live.CostMeter("pipeline")
    meter.add(got[0])
    assert meter.basis == {"tts_chars": len("Ein Satz.")} and meter.usd > 0
    # Positivkontrolle: zurück auf Google pur, Fallback existiert -> trotzdem genau eine Metrik
    r.update_options(voice_name="de-DE-Chirp3-HD-Leda", language="de-DE")
    got.clear()
    await _say(r, "Hallo")
    await asyncio.sleep(0.05)
    assert len(got) == 1
    await r.aclose()


# ----- Worker: Takt bucht durch denselben Pfad (Anzeige, Wallet, Ledger) -------------------------
def test_worker_bucht_pod_zeit_und_zeigt_posten(monkeypatch):
    import json
    from types import SimpleNamespace

    from .test_ledger_settlement import _Call, _drive, _rows, _until, _wallet_room

    monkeypatch.setenv(selfhost_cost.ENV_RATE, "36")           # 0,01 USD je Sekunde
    monkeypatch.setattr(selfhost_cost, "TICK_S", 0.05)
    _wallet_room("sh-r", "normal")
    call = _Call(monkeypatch, room="sh-r", live_mode=False)
    active = [True]
    call.session.tts = SimpleNamespace(selfhost_active=lambda: active[0])

    def costs() -> list[dict]:
        return [json.loads(c.kwargs["payload"]) for c in call.room.local_participant.publish_data.call_args_list
                if c.kwargs.get("topic") == "cost"]

    async def go(c: _Call):
        await c.advance(10.0)
        await _until(lambda: any(x.get("selfvoice") for x in costs()))
        await c.shutdown_callbacks()

    _drive(call, go)
    sent = costs()
    assert sent[-1]["selfvoice"] is True and sent[-1]["eur"] > 0
    row = _rows()[-1]
    assert row["selfhost_tts_s"] > 0 and row["tts_chars"] == 0 and row["usd_cost"] > 0
    # Ledger rundet selfhost_tts_s auf 0,1 s (ledger.py), usd_cost nicht: Toleranz = halbe
    # Rundungsstufe x Preis, unabhängig davon, wie lange der Takt unter Last tatsächlich lief
    assert row["usd_cost"] == pytest.approx(row["selfhost_tts_s"] * 0.01, abs=0.05 * 0.01 + 1e-9)


def test_worker_ohne_eigene_stimme_kein_posten(monkeypatch):
    """Positivkontrolle: Google-TTS (kein selfhost_active) -> kein Takt, kein Zusatz."""
    import json

    from .test_ledger_settlement import _Call, _drive, _rows, _stt, _until, _wallet_room

    monkeypatch.setenv(selfhost_cost.ENV_RATE, "36")
    monkeypatch.setattr(selfhost_cost, "TICK_S", 0.05)
    _wallet_room("g-r", "normal")
    call = _Call(monkeypatch, room="g-r", live_mode=False)

    async def go(c: _Call):
        await c.advance(10.0)
        await c.emit(_stt(30.0))
        await _until(lambda: call.room.local_participant.publish_data.call_args_list)
        await c.shutdown_callbacks()

    _drive(call, go)
    sent = [json.loads(c.kwargs["payload"]) for c in call.room.local_participant.publish_data.call_args_list
            if c.kwargs.get("topic") == "cost"]
    assert sent and not any(x.get("selfvoice") for x in sent)
    assert _rows()[-1]["selfhost_tts_s"] == 0


def test_qwen_bucht_ganze_karte_je_call(monkeypatch):
    """Qwen: voller Stundenpreis je Call, auch wenn sich mehrere Calls die Karte teilen."""
    monkeypatch.setenv(selfhost_cost.ENV_RATE, "0.69")
    q, cq, _ = _clock([True], [], n=[3], room="room-q", backend=lambda: "qwen")
    cq.t = 60.0
    assert q.step().usd == pytest.approx(0.69 / 60)
    # Positivkontrolle: anderer Preis in der Env -> andere Buchung
    monkeypatch.setenv(selfhost_cost.ENV_RATE, "1.38")
    q2, c2, _ = _clock([True], [], n=[1], room="room-q2", backend=lambda: "qwen")
    c2.t = 60.0
    assert q2.step().usd == pytest.approx(1.38 / 60)
