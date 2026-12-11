"""Kosten der eigenen Stimme (experimentell, selfhost_tts.py): Pod-Zeit statt Google-Zeichen.

Sätze, die wirklich vom eigenen Sprachserver kamen, kosten je Zeichen nichts (live.metric_cost_usd,
provider "selfhost"); Google-Rückfälle bleiben zum Google-Preis. Bezahlt wird beim eigenen Server
die Laufzeit des Pods: VOICEHOOK_SELFHOST_TTS_COST_USD_PER_H (USD je Stunde, z. B. 0.69). Leer
oder ungültig = 0 (einmal je Prozess ein Hinweis im Log).

Verteilung (Produktentscheidung 28.10.2026, Preismodell eigene Stimmen): pro Nutzer gilt, er bucht die ganze
Karte stundenweise allein. Jeder Call mit aktiver eigener Stimme (Stimme gewählt UND Server gesund)
schreibt je Takt (TICK_S) einen Herzschlag in billing.sqlite (selfhost_tts_active) und bucht für
die Zeit seit dem letzten Takt den vollen Preis/h / 3600 x Sekunden. Teilen sich mehrere Calls
eine Karte, ist das Puffer, kein Rabatt (vorher: geteilt durch die Anzahl Calls). Der
Herzschlag bleibt für den Posten "GPU Leerlauf/Kaltstart" (Karte läuft ohne Call).
Pod-Zeit ohne aktiven Call (Leerlauf, Kaltstart)
trägt kein Call: der GPU-Tick (selfhost_gpu.Controller) bucht sie als eigenen Posten
"GPU Leerlauf/Kaltstart" (book_overhead, Tabelle selfhost_gpu_overhead), unsere Kosten ohne
Kundenpreis, damit Calls plus Posten die RunPod-Rechnung ergeben.
Preis: mit GPU-Automatik der Stundenpreis des gestarteten Servers (costPerHr aus der
RunPod-API), mit fester URL die Env. Die Buchung läuft als SelfhostTTSMetrics durch denselben Pfad wie alle anderen
Kosten (worker._book_metric: Anzeige, Gratis-Topf/Wallet, Ledger), keine zweite Rechenlogik.

Unschärfe: ein Takt wird nach dem Zustand am Taktende gebucht (Wechsel mitten im Takt: höchstens
TICK_S zu viel oder zu wenig); Calls, die in diesem Takt ihren Herzschlag noch nicht geschrieben
haben, zählen ab ihrem ersten Herzschlag mit.
Logs nur Metadaten (Raum, Anzahl, Sekunden, USD).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

log = logging.getLogger("voicehook.selfhost_cost")

ENV_RATE = "VOICEHOOK_SELFHOST_TTS_COST_USD_PER_H"
TICK_S = 30.0
ACTIVE_TTL_S = 3 * TICK_S  # Herzschlag älter -> Call zählt nicht mehr mit (SIGKILL, Ende)

_warned_rate = False


def rate_usd_per_h() -> float:
    """Pod-Preis in USD je Stunde.

    GPU-Automatik (selfhost_gpu.py, keine feste VOICEHOOK_SELFHOST_TTS_URL): Preis des
    gestarteten Servers (Pod: costPerHr aus der RunPod-API). Sonst und solange der Preis dort
    unbekannt ist: Env (fester Endpunkt); leer/ungültig/negativ -> 0 (Hinweis einmal)."""
    global _warned_rate
    auto = _auto_rate()
    if auto > 0:
        return auto
    raw = os.environ.get(ENV_RATE, "").strip().replace(",", ".")
    try:
        v = float(raw) if raw else 0.0
    except ValueError:
        v = 0.0
    if not math.isfinite(v) or v < 0:
        v = 0.0
    if v == 0.0 and not _warned_rate:
        _warned_rate = True
        log.warning("[selfhost-cost] %s nicht gesetzt: eigene Stimme bucht 0 USD Pod-Zeit", ENV_RATE)
    return v


def backend_of(tts: Any) -> str:
    """Backend der gerade gewählten eigenen Stimme ("qwen")."""
    from . import selfhost_tts

    v = selfhost_tts.voice_of_full(getattr(tts, "selfhost_voice", None))
    return v.backend if v is not None else selfhost_tts.QWEN


def _auto_rate() -> float:
    from . import selfhost_gpu, selfhost_tts

    try:
        if selfhost_tts._qwen_fixed_url() or not selfhost_gpu.enabled():
            return 0.0  # fester Endpunkt: Env-Preis
        return selfhost_gpu.current_usd_h()
    except Exception:  # noqa: BLE001
        return 0.0


def active_calls(now: float | None = None) -> int:
    """Calls mit frischem Herzschlag (aktive eigene Stimme), 0 = keiner (HTTP-Dienst)."""
    from .billing import db

    t = time.time() if now is None else now
    conn = db.connect()
    try:
        n = conn.execute("SELECT COUNT(*) FROM selfhost_tts_active WHERE seen_at >= ?",
                         (t - ACTIVE_TTL_S,)).fetchone()[0]
    finally:
        conn.close()
    return int(n or 0)


OVERHEAD_LABEL = "GPU Leerlauf/Kaltstart"


def book_overhead(*, day: str, server_id: str, kind: str, phase: str, seconds: float,
                  usd_h: float) -> float:
    """Server-Zeit ohne aktiven Call als eigenen Posten buchen (selfhost_gpu.Controller):
    unsere Kosten, kein Kundenpreis, kein Call. Je (UTC-Tag, Server) eine Zeile, addierend.
    phase "cold" = vor /health 200, "idle" = danach. Liefert die gebuchten USD."""
    from datetime import UTC, datetime

    from .billing import db

    s = max(0.0, float(seconds))
    usd = s * max(0.0, float(usd_h)) / 3600.0
    cold, idle = (s, 0.0) if phase == "cold" else (0.0, s)
    with db._Tx() as conn:
        conn.execute(
            "INSERT INTO selfhost_gpu_overhead (day, server_id, kind, usd_h, cold_s, idle_s, usd,"
            " updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(day, server_id) DO UPDATE SET"
            " kind = excluded.kind, usd_h = excluded.usd_h, cold_s = cold_s + excluded.cold_s,"
            " idle_s = idle_s + excluded.idle_s, usd = usd + excluded.usd,"
            " updated_at = excluded.updated_at",
            (day, server_id, kind, float(usd_h), cold, idle, usd, datetime.now(UTC).isoformat()))
    log.debug("[selfhost-cost] overhead kind=%s phase=%s s=%.1f usd=%.5f", kind, phase, s, usd)
    return usd


@dataclass(frozen=True)
class SelfhostTTSMetrics:
    """Ein gebuchter Takt Pod-Zeit (live.metric_cost_usd/metric_basis erkennen den Typnamen)."""

    seconds: float   # Wanduhr-Sekunden dieses Takts
    calls: int       # Calls mit aktiver eigener Stimme (inkl. diesem)
    share_s: float   # seconds / calls: Anteil dieses Calls
    usd: float       # share_s x Preis je Sekunde


def heartbeat(room: str, job: str, now: float | None = None) -> int:
    """Herzschlag dieses Calls schreiben, alte löschen; Anzahl aktiver Calls (mind. 1)."""
    from .billing import db

    t = time.time() if now is None else now
    with db._Tx() as conn:
        conn.execute("DELETE FROM selfhost_tts_active WHERE seen_at < ?", (t - ACTIVE_TTL_S,))
        conn.execute("INSERT INTO selfhost_tts_active (room, job, seen_at) VALUES (?, ?, ?)"
                     " ON CONFLICT(room, job) DO UPDATE SET seen_at = excluded.seen_at",
                     (room, job or "", t))
        n = conn.execute("SELECT COUNT(*) FROM selfhost_tts_active").fetchone()[0]
    return max(1, int(n or 0))


def leave(room: str, job: str) -> None:
    """Herzschlag entfernen (eigene Stimme aus oder Call-Ende). Wirft nie."""
    from .billing import db

    try:
        with db._Tx() as conn:
            conn.execute("DELETE FROM selfhost_tts_active WHERE room = ? AND job = ?", (room, job or ""))
    except Exception as e:  # noqa: BLE001
        log.debug("[selfhost-cost] leave failed: %r", e)


def selfhost_active(tts: Any) -> bool:
    """Spricht Deltas Session-TTS gerade mit der eigenen Stimme (gewählt und Server gesund)?"""
    fn = getattr(tts, "selfhost_active", None)
    if not callable(fn):
        return False
    try:
        return bool(fn())
    except Exception:  # noqa: BLE001
        return False


class SelfhostClock:
    """Bucht je Takt die Pod-Zeit-Anteile eines Calls über `book` (worker._book_metric)."""

    def __init__(self, room: str, job: str, *, is_active: Callable[[], bool],
                 book: Callable[[Any], None], clock: Callable[[], float] | None = None,
                 counter: Callable[[str, str], int] = heartbeat,
                 leaver: Callable[[str, str], None] = leave, tick_s: float | None = None,
                 backend: Callable[[], str] | None = None) -> None:
        self.room, self.job = room, job or ""
        self._is_active, self._book = is_active, book
        self._clock = clock or (lambda: time.monotonic())
        self._counter, self._leaver = counter, leaver
        self._backend = backend or (lambda: "qwen")
        self._kind = "qwen"
        self.tick_s = TICK_S if tick_s is None else tick_s
        self._last = self._clock()
        self._was_active = False
        self.stopped = False
        self.booked_usd = 0.0
        self.booked_s = 0.0

    def measure(self) -> tuple[float, bool]:
        """Sekunden seit dem letzten Takt und ob die eigene Stimme gerade aktiv ist (Event-Loop)."""
        now = self._clock()
        dt, self._last = max(0.0, now - self._last), now
        active = bool(self._is_active())
        if active:
            with contextlib.suppress(Exception):
                self._kind = str(self._backend() or "qwen")
        return dt, active

    def price(self, dt: float, active: bool) -> SelfhostTTSMetrics | None:
        """Herzschlag + Anteil (SQLite: im Thread aufrufbar). None = nichts zu buchen."""
        if not active:
            if self._was_active:
                self._was_active = False
                self._leaver(self.room, self.job)
                log.info("[selfhost-cost] room=%s off", self.room)
            return None
        if not self._was_active:
            self._was_active = True
            log.info("[selfhost-cost] room=%s on kind=%s rate_usd_h=%.4f", self.room, self._kind,
                     rate_usd_per_h())
        try:
            n = self._counter(self.room, self.job)
        except Exception as e:  # noqa: BLE001  DB belegt: diesen Takt allein tragen (Obergrenze)
            log.warning("[selfhost-cost] room=%s heartbeat failed: %r", self.room, e)
            n = 1
        if dt <= 0:
            return None
        rate = rate_usd_per_h()
        # Qwen: ganze Karte je Call. Kein Teilen durch n.
        return SelfhostTTSMetrics(seconds=dt, calls=n, share_s=dt, usd=dt * rate / 3600.0)

    def book(self, m: SelfhostTTSMetrics | None) -> None:
        if m is None:
            return
        self.booked_usd += m.usd
        self.booked_s += m.share_s
        log.debug("[selfhost-cost] room=%s calls=%d s=%.1f share_s=%.1f usd=%.5f",
                  self.room, m.calls, m.seconds, m.share_s, m.usd)
        self._book(m)

    def step(self) -> SelfhostTTSMetrics | None:
        """Ein Takt synchron (Tests, Call-Ende)."""
        if self.stopped:
            return None
        m = self.price(*self.measure())
        self.book(m)
        return m

    async def run(self) -> None:
        """Takt-Schleife: messen im Event-Loop, SQLite im Thread, buchen im Event-Loop."""
        while not self.stopped:
            await asyncio.sleep(self.tick_s)
            if self.stopped:
                return
            dt, active = self.measure()
            try:
                m = await asyncio.to_thread(self.price, dt, active)
            except Exception as e:  # noqa: BLE001
                log.warning("[selfhost-cost] room=%s tick failed: %r", self.room, e)
                continue
            if not self.stopped:
                self.book(m)

    def stop(self) -> None:
        """Rest seit dem letzten Takt buchen, Herzschlag entfernen. Wirft nie, nur einmal."""
        if self.stopped:
            return
        with contextlib.suppress(Exception):
            self.step()
        self.stopped = True
        if self._was_active:
            self._leaver(self.room, self.job)
            log.info("[selfhost-cost] room=%s end booked_s=%.1f usd=%.5f",
                     self.room, self.booked_s, self.booked_usd)
