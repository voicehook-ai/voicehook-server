"""Delta 2: Buchhaltung je Agent (Karte XXXXXXXX/h6CSKAWu, Produktentscheidung 10.11.: „wie eine Buchhaltung“, erinnert an Lücken
statt sie zu übersehen). Dieselbe Logik wie im alten Worker (agent/ledger.py, #957): je Agent im Call board_stale,
unanswered_turn, question_not_decide und waiting_without_card, als vollständiger Stand (topic operator.ledger, v1)
nur an diesen Agenten. Senden bei Änderung der id-Menge, höchstens alle LEDGER_MIN_GAP_S, leer sofort, erstes Paket
je Agent immer. Das Tool handelt nie selbst, es erinnert nur. Nie Inhalte loggen, nur Anzahlen und Arten.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable
from typing import Any

from .. import ledger as lg

logger = logging.getLogger("voicehook.delta2")

TICK_S = 15.0   # Buchhaltung prüfen, sofort bei say/tell/decide/Board-Ende (on_change)


class Books:
    def __init__(self, room: Any, *, publish: Callable, is_agent: Callable[[Any], bool], hub: Any,
                 qnet: Callable[[], Any], clock: Callable[[], float] = time.time) -> None:
        self.room, self.publish, self.is_agent, self.hub, self.qnet = room, publish, is_agent, hub, qnet
        self.led = lg.Ledger(clock=clock)
        self.wake = asyncio.Event()
        self.led.on_change = self.wake.set
        self.open_seen: dict[str, int] = {}   # offene Entscheidungen je Agent beim letzten Takt
        self.task: asyncio.Task | None = None

    # ---- Ereignisse aus dem Worker ----
    def on_board(self, sender: str, data: object) -> None:
        if isinstance(data, dict):   # nur ein ausdrückliches wait_state des Agenten (Review #957 F3)
            self.led.board(sender, data.get("wait_state") == "waiting")

    def on_answered(self, sender: str) -> None:
        self.led.answered(sender)

    def on_routed(self, identity: str, payload: object) -> None:
        if isinstance(payload, dict):
            self.led.routed(identity, str(payload.get("id") or ""))

    def on_connected(self, p: Any) -> None:
        """Besitzer (neu) verbunden, auch nach Reload: Zahlen neu schicken (Review #1000 B1)."""
        lg.on_owner_connected(self.led, p)

    # ---- Takt ----
    def _questions(self, op: str) -> list[tuple[str, float]]:
        """Offene question_check-Rückfragen an diesen Agenten selbst (nicht an Helfer), unbeantwortet."""
        qnet = self.qnet()
        if qnet is None:
            return []
        mono, wall = time.monotonic(), time.time()
        return [(p.id, wall - (mono - p.created)) for p in list(qnet.pending.values())
                if p.op == op and p.sender is None and p.state == "asked"]

    async def tick(self) -> int:
        """Einmal rechnen und fällige Stände senden. -> Anzahl gesendeter Pakete."""
        present = {p.identity for p in (self.room.remote_participants or {}).values() if self.is_agent(p)}
        for op in list(self.led.books):
            if op not in present:
                self.led.left(op)
                self.open_seen.pop(op, None)
        sent = 0
        for op in present:
            self.led.joined(op)
            qs = self._questions(op)
            n_open = len(self.hub.board.open_items(op=op))
            if n_open > self.open_seen.get(op, 0):   # neue Entscheidung dieses Agenten (F1/F7)
                self.led.decided(op, [q for q, _t in qs if q not in self.led.books[op].closed])
            self.open_seen[op] = n_open
            pkt = self.led.packet(op, n_open, qs)
            if self.led.due(op, pkt):
                if await self.publish(lg.TOPIC, pkt, [op]):
                    sent += 1
                logger.info("[delta2] ledger an=agent luecken=%d arten=%s", len(pkt["items"]),
                            ",".join(sorted({i["kind"] for i in pkt["items"]})) or "-")
            to = lg.owner_humans((self.room.remote_participants or {}).values())
            counts = lg.counts_due(self.led, op, pkt, to)
            if counts is not None:   # Anzahl offener Posten an die Seite, nur an den Besitzer (Vertrag Team 19.11.)
                await self.publish(lg.COUNTS_TOPIC, counts, to)
                logger.info("[delta2] ledger zahlen an=besitzer n=%d empfaenger=%d", counts["n"], len(to))
        return sent

    async def _loop(self) -> None:
        while True:
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self.wake.wait(), timeout=TICK_S)
            self.wake.clear()
            try:
                await self.tick()
            except Exception as e:  # noqa: BLE001  nie den Call stören, aber laut
                logger.warning("[delta2] ledger tick fehler=%s", type(e).__name__)

    def start(self) -> None:
        self.task = asyncio.get_running_loop().create_task(self._loop())

    def stop(self) -> None:
        if self.task is not None:
            self.task.cancel()
