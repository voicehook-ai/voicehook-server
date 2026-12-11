"""Delta 2, Block 3b: Abrechnung (Inhaber: einzige Kostengrenze ist das Guthaben, Ansage bei 0). Echte Billing-DB
(conftest), dieselben Bausteine wie im alten Worker (tests/test_wallet_worker.py)."""

from __future__ import annotations

import asyncio
import inspect
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import agent.worker as w
from agent import freetier
from agent.billing import db, pricing
from agent.delta2 import billing as bl

from .billing_helpers import paid_account
from .test_worker import _metric


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    for k in ("VOICEHOOK_PRICE_FACTOR_NORMAL", "VOICEHOOK_PRICE_FACTOR_LIVE", "VOICEHOOK_VAT_RATE",
              "VOICEHOOK_USD_EUR"):
        monkeypatch.delenv(k, raising=False)


def _ctx(room: str = "d2-r1") -> SimpleNamespace:
    r = SimpleNamespace(name=room, remote_participants={},
                        local_participant=SimpleNamespace(identity="voice-ai", publish_data=AsyncMock()))
    return SimpleNamespace(room=r, job=SimpleNamespace(id="j-d2"), shutdown=MagicMock(), delete_room=AsyncMock())


class _Pub:
    def __init__(self) -> None:
        self.sent: list = []

    async def __call__(self, topic, payload, to=None):  # noqa: ANN001, ANN204
        self.sent.append((topic, payload, to))
        return True


def _acc(cents: int) -> str:
    return paid_account(cents)[0]


def test_bezahlter_raum_bucht_faktor_wie_der_alte_worker_und_zeigt_kosten():
    async def run() -> None:
        acc = _acc(1000)
        db.bind_room("d2-r1", acc, "normal")
        pub = _Pub()
        b = bl.Billing(_ctx(), publish=pub)
        assert b.admit() is None and b.paid is True
        assert b.book(_metric("STTMetrics", audio_duration=60.0)) is None
        await asyncio.sleep(0)
        expected = round(0.0097 * pricing.DEFAULT_USD_EUR * 3 * 1.19 * 1_000_000)
        assert db.balance_ueur(acc) == 10_000_000 - expected
        cost = [p for t, p, _ in pub.sent if t == "cost"]
        assert cost and cost[-1]["eur"] > 0
    asyncio.run(run())


def test_guthaben_leer_endet_mit_ansage_ueber_den_guard():
    async def run() -> None:
        acc = _acc(1000)
        db.bind_room("d2-r1", acc, "normal")
        db.charge(acc, 10_000_000 - 100, room="d2-r1", mode="normal", usd=0)   # 0,0001 EUR übrig
        b = bl.Billing(_ctx(), publish=_Pub())
        assert b.admit() is None
        b.guard = SimpleNamespace(end=AsyncMock(), ended=False, end_reason=None)
        b.on_metrics(SimpleNamespace(metrics=_metric("STTMetrics", audio_duration=10.0)))
        await asyncio.sleep(0)
        assert db.balance_ueur(acc) == 0
        b.guard.end.assert_awaited_once_with("wallet_empty", delete_room=True, announce=w.WALLET_EMPTY_ANNOUNCEMENT)
    asyncio.run(run())


def test_guthaben_positiv_kein_ende():
    async def run() -> None:
        acc = _acc(1000)
        db.bind_room("d2-r1", acc, "normal")
        b = bl.Billing(_ctx(), publish=_Pub())
        assert b.admit() is None
        b.guard = SimpleNamespace(end=AsyncMock(), ended=False, end_reason=None)
        b.on_metrics(SimpleNamespace(metrics=_metric("STTMetrics", audio_duration=10.0)))
        await asyncio.sleep(0)
        b.guard.end.assert_not_awaited()                     # Positivkontrolle zum Test oben
    asyncio.run(run())


def test_leeres_wallet_ohne_gratis_wird_vor_der_session_abgelehnt():
    acc = _acc(1000)
    db.bind_room("d2-r1", acc, "normal")
    db.charge(acc, 10**9, room="d2-r1", mode="normal", usd=0)
    assert bl.Billing(_ctx(), publish=_Pub()).admit() == "wallet_empty"


def test_unbekannter_raum_ohne_wallet_und_ohne_gratis_eintrag_fail_closed(monkeypatch):
    monkeypatch.setattr(freetier, "enabled", lambda mode=None: True)
    assert bl.Billing(_ctx("d2-fremd"), publish=_Pub()).admit() == "free_room_unknown"


def test_ausnahme_raum_bucht_nie(monkeypatch):
    acc = _acc(1000)
    db.bind_room("anderer-raum", acc, "normal")
    freetier.register_room("d2-r1", "normal", [], exempt=True)   # bekannt, nicht gezählt
    b = bl.Billing(_ctx(), publish=_Pub())
    assert b.admit() is None
    b.book(_metric("STTMetrics", audio_duration=600.0))
    assert db.balance_ueur(acc) == 10_000_000


def test_call_ende_schreibt_ledger_und_schliesst_bindung():
    async def run() -> None:
        acc = _acc(1000)
        db.bind_room("d2-r1", acc, "normal")
        b = bl.Billing(_ctx(), publish=_Pub())
        assert b.admit() is None
        b.book(_metric("STTMetrics", audio_duration=60.0))
        b.guard = SimpleNamespace(end_reason="idle_no_human", ended=True)
        b.on_end()
        assert b.ledger.written is True
        assert w.WalletCharger("d2-r1", "normal").lookup() is None   # Bindung beendet: nie wieder auf dieses Konto
    asyncio.run(run())


def test_zahler_paket_nur_von_menschen():
    async def run() -> None:
        b = bl.Billing(_ctx(), publish=_Pub())
        b._is_human = lambda p: p.identity.startswith("gast-")
        b._payer_changed = AsyncMock()
        agent = SimpleNamespace(identity="claude-1")
        assert b.on_packet(SimpleNamespace(topic=w.TOPIC_PAYER, participant=agent, data=b"{}")) is True
        await asyncio.sleep(0)
        b._payer_changed.assert_not_awaited()
        assert b.on_packet(SimpleNamespace(topic=w.TOPIC_PAYER, participant=SimpleNamespace(identity="gast-1"),
                                           data=b"{}")) is True
        await asyncio.sleep(0)
        b._payer_changed.assert_awaited_once()
        assert b.on_packet(SimpleNamespace(topic="delta.lang", participant=agent, data=b"{}")) is False
    asyncio.run(run())


def test_stt_weiterer_menschen_geht_in_denselben_kostenpfad():
    """Review #994: die STT-Ströme weiterer Menschen werden abgerechnet."""
    b = bl.Billing(_ctx(), publish=_Pub())
    b.session = MagicMock()
    handlers = {}
    stt = SimpleNamespace(on=lambda ev, fn: handlers.__setitem__(ev, fn))
    b.stt_hook(stt)
    from livekit.agents.metrics import STTMetrics

    m = STTMetrics(label="deepgram", request_id="r", timestamp=0.0, duration=0.0, audio_duration=5.0, streamed=True)
    handlers["metrics_collected"](m)
    ev = b.session.emit.call_args[0]
    assert ev[0] == "metrics_collected" and ev[1].metrics is m


def test_worker_verdrahtung():
    from agent.delta2 import worker

    src = inspect.getsource(worker.entrypoint)
    assert src.index("refused = await asyncio.to_thread(billing.admit)") < src.index("session = AgentSession(")
    assert "ctx.shutdown(reason=refused)" in src
    assert 'session.on("metrics_collected", billing.on_metrics)' in src
    assert "on_end=billing.on_end" in src and "billing.start(guard, session, is_human=is_human)" in src
    assert src.index("billing.on_packet(pkt)") < src.index("sender not in st.agents")
    assert "ctx.add_shutdown_callback(billing.on_shutdown)" in src


def test_stt_hook_fehler_wird_laut_geloggt(caplog):
    import logging

    caplog.set_level(logging.ERROR, logger="voicehook.delta2")
    b = bl.Billing(_ctx(), publish=_Pub())
    b.session = MagicMock()
    handlers = {}
    b.stt_hook(SimpleNamespace(on=lambda ev, fn: handlers.__setitem__(ev, fn)))
    handlers["metrics_collected"](object())               # kein Metrik-Objekt: Event-Bau scheitert
    assert any("extra-stt fehler" in r.getMessage() for r in caplog.records)


# ---- Zweitreview 3b ----
def test_quota_drop_verstummt_und_meldet_offene_ansagen_als_dropped():
    from agent.delta2 import worker

    async def run() -> None:
        pub = _Pub()
        h1, h2 = MagicMock(), MagicMock()
        open_says = {id(h1): (h1, 4, "claude-1", "operator.say_status"), id(h2): (h2, "t9", "claude-2", "delta.tell_status")}
        dropped: set = set()
        session = MagicMock()
        n = worker.make_quota_drop(open_says, dropped, pub, lambda: session)("wallet_empty")
        await asyncio.sleep(0)
        assert n == 2 and open_says == {} and dropped == {id(h1), id(h2)}
        h1.interrupt.assert_called_once_with(force=True)
        session.interrupt.assert_called_once_with(force=True)
        got = {(p["seq"], p["state"], p["reason"], p["spoken"], to[0]) for _t, p, to in pub.sent}
        assert got == {(4, "dropped", "quota", False, "claude-1"), ("t9", "dropped", "quota", False, "claude-2")}
    asyncio.run(run())


def test_guard_bekommt_on_quota():
    from agent.delta2 import worker

    src = inspect.getsource(worker.entrypoint)
    assert "on_end=billing.on_end, on_quota=quota_drop)" in src
    assert src.index("quota_drop = make_quota_drop(") < src.index("guard = CallGuard(")
    assert "if id(h) in quota_dropped:" in src


def test_fehler_nach_der_buchung_verliert_das_ende_nie(monkeypatch):
    async def run() -> None:
        acc = _acc(1000)
        db.bind_room("d2-r1", acc, "normal")
        db.charge(acc, 10_000_000 - 100, room="d2-r1", mode="normal", usd=0)
        b = bl.Billing(_ctx(), publish=_Pub())
        assert b.admit() is None
        b.guard = SimpleNamespace(end=AsyncMock(), ended=False, end_reason=None)
        monkeypatch.setattr(b.meter, "take_update", lambda: (_ for _ in ()).throw(RuntimeError("x")))
        b.on_metrics(SimpleNamespace(metrics=_metric("STTMetrics", audio_duration=10.0)))   # wirft nach settle
        await asyncio.sleep(0)
        b.guard.end.assert_awaited_once_with("wallet_empty", delete_room=True, announce=w.WALLET_EMPTY_ANNOUNCEMENT)
    asyncio.run(run())


def test_ende_vor_dem_guard_wird_gemerkt_und_beim_start_ausgeloest():
    async def run() -> None:
        b = bl.Billing(_ctx(), publish=_Pub())
        b.end_call("wallet_empty")                       # noch kein Guard
        assert b._pending_end == "wallet_empty"
        guard = SimpleNamespace(end=AsyncMock(), ended=False, end_reason=None)
        b.ledger.written = True                          # kein Ledger-Takt in diesem Test
        b.start(guard, MagicMock(), is_human=lambda p: False)
        await asyncio.sleep(0)
        guard.end.assert_awaited_once_with("wallet_empty", delete_room=True, announce=w.WALLET_EMPTY_ANNOUNCEMENT)
    asyncio.run(run())


def test_stt_hook_anhaengen_scheitert_laut_und_fail_closed(caplog):
    """Review #996: scheitert stt.on, nie still: Fehler im Log und Ausnahme (keine STT ohne Kostenmessung)."""
    import logging

    caplog.set_level(logging.ERROR, logger="voicehook.delta2")
    b = bl.Billing(_ctx(), publish=_Pub())
    b.session = MagicMock()

    def boom(*_a, **_k):  # noqa: ANN002, ANN003, ANN202
        raise TypeError("x")

    with pytest.raises(RuntimeError):
        b.stt_hook(SimpleNamespace(on=boom))
    assert any("haken fehler=TypeError" in r.getMessage() for r in caplog.records)
