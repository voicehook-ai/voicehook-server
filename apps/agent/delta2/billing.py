"""Delta 2: Abrechnung (Block 3b, Karte XXXXXXXX; Inhaber: einzige Kostengrenze ist das Guthaben, „Mit Ansage vorher.
Dass es leer ist.“). Harte Vorbedingung für VOICEHOOK_DELTA2_ACCOUNTS.

Dieselben Bausteine wie im alten Worker (worker.WalletCharger, FreeBudget, settle_cost, LowBalanceWatch,
live.CostMeter, billing.ledger.CallLedger), dieselbe Reihenfolge:
- Zulassung beim Start (admit): beendete/abgelaufene Wallet-Bindung, leeres Wallet ohne Gratis-Teil und ein Raum ohne
  Wallet und ohne Gratis-Eintrag werden abgelehnt (fail-closed), nie läuft ein Call auf Kosten eines Kontos weiter.
- Jedes Kostenereignis (metrics_collected der Session, auch STT weiterer Menschen): erst Gratis-Topf, Überhang ans
  Wallet (nur echte Kosten, nie Zeit). Gratis-Topf leer -> free_limit, Guthaben leer -> wallet_empty: der CallGuard
  beendet den Call mit fester Ansage („Dein Guthaben ist aufgebraucht. Ich beende den Call.“).
- Vorwarnung einmal je Call, wenn Gratis-Rest + Guthaben beim aktuellen Verbrauch höchstens noch warn_s reichen
  (Hinweis an die Seite + gesprochen), nie für Owner/Ausnahme-Konten.
- Kosten an die Seite (Topic cost), Gratis-Stand (free.state), Zahler wechselt im Call (vh.payer, nur Menschen).
- Ledger: Zwischenstand ab Sekunde 0 und je Takt (nach einem SIGKILL fehlen höchstens 30 s), Endzeile beim Call-Ende
  (CallGuard on_end) bzw. beim Shutdown ohne Guard.
Nicht übernommen (Delta 2 kennt sie nicht): Live-Monatsdeckel (nur Live), Review-Demo-Topf (Review-Räume werden wie
unbekannte Räume abgelehnt, fail-closed), Power, eigene Stimme, Verlaufs-Zusammenfasser. Logs ohne Inhalte.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

logger = logging.getLogger("voicehook.delta2")

MODE = "normal"   # Delta 2 läuft nur im Normalmodus (Faktor wie Normal)


class Billing:
    def __init__(self, ctx: Any, *, publish: Callable[..., Awaitable[bool]],
                 clock: Callable[[], float] = time.monotonic) -> None:
        from .. import worker as w
        from ..billing.ledger import CallLedger
        from ..live import CostMeter

        self.ctx = ctx
        self.room = ctx.room.name
        self._publish = publish
        self._w = w
        self.t0 = clock()
        self.wallet = w.WalletCharger(self.room, MODE)
        self.paid = False
        self.free = w.FreeBudget(self.room, MODE, wallet=self.wallet)
        self.counted = False
        self.meter = CostMeter("pipeline")
        self.ledger = CallLedger(self.room, MODE, job=str(getattr(getattr(ctx, "job", None), "id", "") or ""),
                                 t0=self.t0, clock=clock)
        self.watch: Any = None
        self.billed_ueur = 0
        self.guard: Any = None
        self.session: Any = None
        self._ticker: asyncio.Task | None = None
        self._thanked = False

    # ---- Zulassung ----
    def admit(self) -> str | None:
        """Vor der Session: None = Call darf laufen, sonst der Ablehnungsgrund (Worker: ctx.shutdown)."""
        from .. import freetier

        self.paid = self.wallet.lookup() is not None
        if self.wallet.refused:
            return "wallet_binding_closed"
        self.free.lookup()
        if self.free.exempt or self.free.owner:
            self.wallet.exempt = True   # Owner/Operator: nie abbuchen, auch wenn ein Wallet am Raum hängt
        self.counted = self.free.load()
        if not self.counted and self.wallet.is_empty():
            return "wallet_empty"
        if not self.paid and freetier.enabled(MODE) and not self.free.known:
            return "free_room_unknown"
        self.watch = self._w.LowBalanceWatch(self.free if self.counted else None, self.wallet,
                                             warn_s=self._w.low_balance_warn_seconds())
        return None

    # ---- Kostenereignis ----
    def book(self, m: Any) -> str | None:
        """Ein Kostenereignis (LLM/STT/TTS-Metriken). -> "free_limit" | "wallet_empty" | None."""
        from ..billing import pricing

        usd = self.meter.add(m)
        self.ledger.note_metric(m)
        if usd <= 0:
            return None
        if self.watch is not None:
            self.watch.add_cost(usd)
        if self.free.unlimited or self.free.owner or self.free.exempt:
            self.wallet.exempt = True   # Ausnahme (auch erst im Call still gebunden): nie abbuchen
        end = self._w.settle_cost(self.free if self.counted else None, self.wallet, usd)
        if end:   # sofort, wie der alte Worker: das Ende kommt nur EINMAL, ein Fehler danach darf es nie verlieren
            logger.warning("[delta2] abrechnung ende=%s room=%s", end, self.room)
            self.end_call(end)
        self.billed_ueur += pricing.charge_ueur(usd, self.wallet.price_mode)
        update = self.meter.take_update()
        if update is not None:
            out = {"eur": round(self.billed_ueur / pricing.UEUR_PER_EUR, 4), "mode": update["mode"],
                   "secs": round(time.monotonic() - self.t0)}
            if self.free.exempt:
                out.update(usd=update["usd"], basis=update["basis"], prices_as_of=update["prices_as_of"])
            with contextlib.suppress(RuntimeError):
                asyncio.get_running_loop().create_task(self._publish("cost", out))
        return end

    def end_call(self, reason: str) -> None:
        """free_limit/wallet_empty: der CallGuard beendet mit fester Ansage, Raum weg (wie der alte Worker)."""
        w = self._w
        text = w.FREE_LIMIT_ANNOUNCEMENT if reason == "free_limit" else w.WALLET_EMPTY_ANNOUNCEMENT
        if self.guard is None:   # noch kein Guard (heute nicht erreichbar): merken, start() löst aus, nie verwerfen
            logger.warning("[delta2] abrechnung ende=%s vor dem guard, gemerkt", reason)
            self._pending_end = reason
            return
        asyncio.create_task(self.guard.end(reason, delete_room=True, announce=text))

    def on_metrics(self, ev: Any) -> None:
        try:
            self.book(getattr(ev, "metrics", None))   # ein Ende löst book selbst sofort aus
        except Exception as e:  # noqa: BLE001  Buchungsfehler: laut, nie still
            logger.error("[delta2] abrechnung fehler=%s room=%s", type(e).__name__, self.room)

    def stt_hook(self, stt: Any) -> None:
        """Weitere STT-Instanz (ExtraHumans): ihre Metriken in denselben Pfad wie die Session (Review #994).
        Scheitert das Anhängen: Fehler im Log und Ausnahme, die Instanz wird nicht benutzt (fail-closed)."""
        from livekit.agents import MetricsCollectedEvent

        def _metrics(m: Any) -> None:
            try:
                self.session.emit("metrics_collected", MetricsCollectedEvent(metrics=m))
            except Exception as e:  # noqa: BLE001  nie still: ein ungebuchtes Kostenereignis steht im Log
                logger.error("[delta2] abrechnung extra-stt fehler=%s room=%s", type(e).__name__, self.room)

        try:
            stt.on("metrics_collected", _metrics)
        except Exception as e:
            # fail-closed (Review #996): ohne Kostenmessung keine STT für den weiteren Menschen. ExtraHumans._run
            # fängt das ab, der Mensch wird dann nicht transkribiert, nie ein ungebuchter Strom.
            logger.error("[delta2] abrechnung extra-stt haken fehler=%s room=%s, keine stt", type(e).__name__, self.room)
            raise RuntimeError("extra-stt ohne kostenmessung") from e

    # ---- Ledger ----
    def _row(self, reason: str, *, wallet_db: bool = True) -> dict:
        from ..billing.ledger import payer_category, wallet_charged_ueur

        rec = self.ledger.row(
            meter=self.meter,
            payer=payer_category(operator=self.free.exempt, owner=self.free.owner or self.wallet.exempt,
                                 wallet=self.paid, free=self.free.known and not self.free.exempt),
            account_id=self.wallet.account or self.free.account,
            human_speech_s=None,
            charged_free_ueur=self.free.charged_ueur,
            charged_wallet_ueur=self.wallet.charged_ueur,
            billed_ueur=self.billed_ueur,
            end_reason=reason,
        )
        if wallet_db:
            rec["charged_wallet_ueur"] = min(rec["charged_wallet_ueur"],
                                             wallet_charged_ueur(self.room, self.wallet.account, self.ledger.started_at))
        return rec

    def on_end(self) -> None:
        """CallGuard on_end: nach session.aclose, vor shutdown (kurzer SQLite-Zugriff, wirft nie)."""
        if self.paid:
            self.wallet.close()
        self.ledger.write(lambda: self._row(self.guard.end_reason if self.guard else "unknown"))

    async def on_shutdown(self, reason: str) -> None:
        """Ende ohne CallGuard (Drain, Absturz): Endzeile mit dem Grund."""
        if self._ticker is not None:
            self._ticker.cancel()
        end = getattr(self.guard, "end_reason", None)
        self.ledger.write(lambda: self._row(end or f"shutdown:{reason}"))

    async def checkpoint(self, why: str) -> None:
        if self.ledger.written:
            return
        try:
            snap = self._row("running", wallet_db=False)
        except Exception as e:  # noqa: BLE001
            logger.warning("[delta2] ledger zwischenstand fehler=%s", type(e).__name__)
            return
        from ..billing.ledger import wallet_charged_ueur

        acc = self.wallet.account

        def _build() -> dict:
            snap["charged_wallet_ueur"] = min(snap["charged_wallet_ueur"],
                                              wallet_charged_ueur(self.room, acc, self.ledger.started_at))
            return snap

        await asyncio.to_thread(self.ledger.checkpoint, _build)

    async def _tick(self) -> None:
        from ..billing import ledger as ledger_mod

        every = ledger_mod.checkpoint_seconds()
        while self.guard is not None and not self.guard.ended and not self.ledger.written:
            await asyncio.sleep(every)
            if self.guard.ended or self.ledger.written:
                return
            await self.checkpoint("tick")
            await asyncio.to_thread(ledger_mod.close_stale_throttled)

    # ---- Start im Call ----
    def start(self, guard: Any, session: Any, *, is_human: Callable[[Any], bool]) -> None:
        from ..relay import publish_notice, speak_notice

        self.guard, self.session = guard, session
        if self._pending_end:   # Ende vor dem Guard (Zweitreview 3b Befund 3): jetzt auslösen
            self.end_call(self._pending_end)
        asyncio.create_task(self.checkpoint("start"))   # Zeile ab Sekunde 0 (SIGKILL 20.10.)
        self._ticker = asyncio.create_task(self._tick())
        self._is_human = is_human
        if self.counted:
            loop = asyncio.get_running_loop()

            def _state(obj: dict) -> None:   # kommt auch aus dem Thread (freetier liest SQLite im Thread)
                loop.call_soon_threadsafe(lambda: asyncio.ensure_future(self._publish(self._w.TOPIC_FREE_STATE, obj)))

            self.free.on_state = _state
            self.free.start(guard)
        if (self.counted or self.paid) and not self.free.owner and not self.wallet.exempt and self.watch is not None:
            async def _warn(p: dict) -> None:
                await publish_notice(self.ctx.room, p)
                from ..relay import low_balance_announcement

                speak_notice(session, p.get("text") or low_balance_announcement(), live=False)

            self.watch.start(guard, _warn)

    _is_human: Callable[[Any], bool] | None = None
    _pending_end: str | None = None

    def on_packet(self, pkt: Any) -> bool:
        """vh.payer (Browser: Raum ist jetzt an mein Konto gebunden). Nur Menschen; die Bindung kommt aus der DB."""
        if getattr(pkt, "topic", "") != self._w.TOPIC_PAYER:
            return False
        p = getattr(pkt, "participant", None)
        if p is None or self._is_human is None or not self._is_human(p):
            return True
        asyncio.create_task(self._payer_changed())
        return True

    async def _payer_changed(self) -> None:
        from ..relay import payer_thanks, speak_notice

        had = self.wallet.account
        await asyncio.to_thread(self.wallet.refresh)
        if self.counted:
            await asyncio.to_thread(self.free.refresh_account)
        if self.wallet.account is not None and had is None:
            logger.info("[delta2] raum jetzt bezahlt von einem Menschen im Call room=%s", self.room)
            if not self._thanked and self.session is not None:
                self._thanked = True
                speak_notice(self.session, payer_thanks(), live=False)

