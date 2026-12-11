"""Helfer-Liveness (Produktentscheidung 26.10.2026, Vorschlag dev-2): reagiert ein Helfer noch?

Je Haupt-Agent (bridge.Session oder helper_hub.Hub) merkt ein Tracker pro Helfer
  * last_seen: jede Relay-Anfrage des Helfers (status, activity, decide, show, state, ack) und
    jeder Long-Poll (GET relay/next, bis 25 s). Der Long-Poll ist das eigentliche Lebenszeichen.
  * unacked: zugestellte, noch nicht quittierte Antworten (POST relay/ack, #685) mit Zustellzeit.
Ein Helfer gilt als stale, wenn
  * no_poll: er pollt (hat relay/next mindestens einmal benutzt) und last_seen ist älter als
    T_seen, ODER
  * no_ack: eine zugestellte Antwort länger als T_ack ungeackt bleibt.
Ein Helfer, der nie pollt (nur Board/Feed schreibt), wird nicht erwartet zu pollen: für ihn gilt
nur no_ack. Sobald er wieder reagiert (jede Anfrage bzw. der ack), ist er sofort wieder fresh.

Schwellen, begründet aus dem Poll-Takt (PUMP_WAIT_MAX_S = 25 s je Long-Poll, danach sofort
der nächste):
  * T_seen = 90 s: drei volle Long-Poll-Zyklen (75 s) plus 15 s für Reconnect/Netz. Ein
    einzelner verlorener oder langsamer Zyklus (~25-50 s) löst nichts aus.
  * T_ack = 60 s: der ack folgt dem Konsumieren im selben Schleifendurchlauf, also spätestens
    mit dem nächsten Poll (<= 25 s). Zwei Zyklen plus Verarbeitungsspielraum.
Einstellbar per Env VOICEHOOK_HELPER_STALE_S und VOICEHOOK_HELPER_ACK_STALE_S (Sekunden > 0).

Die Uhr ist injizierbar (Tests warten nie echt). Nur Metadaten: Helfername, Zeiten, Grund,
nie Inhalte oder Antwort-Ids im Log.
"""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Callable
from dataclasses import dataclass, field

logger = logging.getLogger("voicehook.helper_liveness")

PUMP_CYCLE_S = 25.0
STALE_S_DEFAULT = 90.0       # 3 Poll-Zyklen + 15 s Netz-Spielraum
ACK_STALE_S_DEFAULT = 60.0   # 2 Poll-Zyklen + Verarbeitung
REPEAT_S = 60.0              # stale-Stand erneut an die Seite (Reload/Spätbeitritt verliert sonst die Warnung)
TICK_S = 5.0                 # Takt des Detektors (Server-Schleife)
MAX_HELPERS = 200            # Speicherbegrenzung je Haupt-Agent (älteste fallen)
GRUENDE = ("no_poll", "no_ack")


def _env_s(name: str, default: float) -> float:
    try:
        v = float(os.environ.get(name, "") or default)
    except ValueError:
        return default
    return v if v > 0 else default


def stale_s() -> float:
    return _env_s("VOICEHOOK_HELPER_STALE_S", STALE_S_DEFAULT)


def ack_stale_s() -> float:
    return _env_s("VOICEHOOK_HELPER_ACK_STALE_S", ACK_STALE_S_DEFAULT)


@dataclass
class _H:
    name: str
    ident: str
    last_seen: float
    polls: bool = False
    unacked: dict[str, float] = field(default_factory=dict)   # Antwort-Id -> Zustellzeit
    grund: str | None = None            # None = fresh
    since: float = 0.0                  # Unix-Zeit des Beginns der Störung
    repeated_at: float = 0.0


@dataclass
class Change:
    """Zustandswechsel eines Helfers (state stale|alive) oder Wiederholung (repeat)."""
    state: str
    helper: str
    ident: str
    since: float
    grund: str | None
    repeat: bool = False

    def page(self) -> dict:
        """Paket an die Seite (Topic operator.status): dev-3 rendert daraus die Warnung."""
        return {"op": "helper_liveness", "helper": self.helper, "id": self.ident,
                "state": self.state, "since": self.since,
                **({"grund": self.grund} if self.grund else {})}

    def router(self) -> dict | None:
        """Ereignis an den Haupt-/Router-Agenten (`next`); nur beim Wechsel, nie bei Wiederholung."""
        if self.repeat:
            return None
        if self.state == "stale":
            return {"type": "helper_stale", "topic": "operator.helper_stale", "helper": self.helper,
                    "since": self.since, "grund": self.grund}
        return {"type": "helper_fresh", "topic": "operator.helper_fresh", "helper": self.helper}


class Tracker:
    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self.clock = clock          # liefert Unix-Sekunden; in Tests ein Zähler
        self.helpers: dict[str, _H] = {}

    def _get(self, sender: str) -> _H:
        from .helpers import helper_ident, helper_name  # noqa: PLC0415

        ident = helper_ident(sender)
        h = self.helpers.pop(ident, None)
        if h is None:
            h = _H(name=helper_name(sender), ident=ident, last_seen=self.clock())
        h.name = helper_name(sender) or h.name
        self.helpers[ident] = h
        while len(self.helpers) > MAX_HELPERS:
            self.helpers.pop(next(iter(self.helpers)))
        return h

    def seen(self, sender: str, *, poll: bool = False) -> None:
        h = self._get(sender)
        h.last_seen = self.clock()
        h.polls = h.polls or poll

    def delivered(self, sender: str, ids: list[str]) -> None:
        h = self._get(sender)
        now = self.clock()
        for i in ids:
            h.unacked.setdefault(str(i), now)

    def acked(self, sender: str, ids: list[str]) -> None:
        h = self._get(sender)
        for i in ids:
            h.unacked.pop(str(i), None)
        h.last_seen = self.clock()

    def check(self) -> list[Change]:
        now = self.clock()
        t_seen, t_ack = stale_s(), ack_stale_s()
        out: list[Change] = []
        for h in self.helpers.values():
            grund: str | None = None
            since = 0.0
            if h.unacked and now - min(h.unacked.values()) > t_ack:
                grund, since = "no_ack", min(h.unacked.values())
            elif h.polls and now - h.last_seen > t_seen:
                grund, since = "no_poll", h.last_seen
            if grund and h.grund is None:
                h.grund, h.since, h.repeated_at = grund, since, now
                out.append(Change("stale", h.name, h.ident, since, grund))
                logger.info("[helper_liveness] stale grund=%s", grund)
            elif grund and now - h.repeated_at >= REPEAT_S:
                h.repeated_at = now
                out.append(Change("stale", h.name, h.ident, h.since, h.grund, repeat=True))
            elif not grund and h.grund is not None:
                h.grund, h.since = None, 0.0
                out.append(Change("alive", h.name, h.ident, now, None))
                logger.info("[helper_liveness] fresh")
        return out


async def tick_all() -> None:
    """Alle laufenden Haupt-Agenten (Bridge-/MCP-Sessions und CLI-Hubs) einmal prüfen."""
    from . import bridge, helper_hub  # noqa: PLC0415

    owners = [*bridge.REGISTRY.sessions.values(), *helper_hub.HUBS.active()]
    for o in owners:
        if not getattr(o, "ended", False):
            await o.liveness_tick()


async def loop() -> None:
    import asyncio  # noqa: PLC0415

    while True:
        await asyncio.sleep(TICK_S)
        try:
            await tick_all()
        except Exception as e:  # noqa: BLE001  der Wächter fällt nie aus
            logger.warning("[helper_liveness] tick: %s", type(e).__name__)
