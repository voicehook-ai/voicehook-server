"""Delta 2: Zuständigkeits-Roster des Kontos im Lageblock (Karte XXXXXXXX, Produktentscheidung 10.11.: Delta weiß in JEDEM Call,
wer für was zuständig ist, „Permanent natürlich für jeden“).

Derselbe Speicher wie im alten Worker (agent/roster.py, account_roster in kanban.sqlite): beim Start das ganze Roster
des Kontos laden; jeder signierte eigene Agent des Kontos, der beitritt, landet darin (kanban_live.is_owner_agent,
Gäste nie). Der Lageblock nennt alle, die fehlen, mit „nicht im Call (zuletzt gesehen …)“, damit Delta nie so tut,
als habe es an einen Abwesenden weitergegeben. Hört ein Gast-Mensch zu, nur die Anzahl (wie Sessions, Review #987).
Inhalte nie loggen, nur Anzahlen.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable
from typing import Any

from .. import roster as store

logger = logging.getLogger("voicehook.delta2")


class Roster:
    def __init__(self, room: Any, *, account: Callable[[], str | None] | None = None) -> None:
        self.room = room
        self._account = account
        self.acc: str | None = None
        self.rows: list[dict] = []
        self._tasks: set[asyncio.Task] = set()   # starke Referenz, sonst kann der GC laufende Tasks einsammeln

    def _acc(self) -> str | None:
        if self._account is not None:
            return self._account()
        from ..kanban_account import account_for_room  # noqa: PLC0415

        return account_for_room(self.room.name)

    def load(self) -> int:
        """Konto bestimmen und Roster lesen (blockierend, im Worker per to_thread). -> Anzahl Zeilen."""
        try:
            self.acc = self._acc()
            self.rows = store.rows(self.acc) if self.acc else []
        except Exception as e:  # noqa: BLE001  ohne Roster läuft der Call, aber laut
            logger.warning("[delta2] roster laden fehler=%s", type(e).__name__)
            return 0
        logger.info("[delta2] roster geladen eintraege=%d", len(self.rows))
        return len(self.rows)

    async def seen(self, p: Any) -> bool:
        """Eigener signierter Agent im Call: Zeile anlegen bzw. last_seen nachziehen, dann neu lesen."""
        from ..kanban_live import is_owner_agent  # noqa: PLC0415

        if not self.acc or not is_owner_agent(p, self.acc):
            return False
        attrs = getattr(p, "attributes", None) or {}
        label = attrs.get("vh.name") or getattr(p, "name", "") or ""
        try:
            if await asyncio.to_thread(store.note_seen, self.acc, label):
                self.rows = await asyncio.to_thread(store.rows, self.acc)
                return True
        except Exception as e:  # noqa: BLE001
            logger.warning("[delta2] roster eintragen fehler=%s", type(e).__name__)
        return False

    def on_join(self, p: Any) -> None:
        with contextlib.suppress(RuntimeError):
            t = asyncio.get_running_loop().create_task(self.seen(p))
            self._tasks.add(t)
            t.add_done_callback(self._tasks.discard)

    def absent(self, present_labels: list[str], *, en: bool = False) -> list[str]:
        """Zeilen für die, die im Roster stehen, aber nicht im Call sind (gleiche Form wie im alten Delta)."""
        present = {store.split_label(n)[0] for n in present_labels if n}
        return store.absent_rows(self.rows, present, en)
