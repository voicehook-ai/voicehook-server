"""Annahme-Probe nach dem Umschalten (Sicherheitsblick Team 07.12.).

Der Deploy-Healthcheck prüfte nur HTTP 200 und aktive Units. Ob ein Worker wirklich einen Raum annimmt, sah er
nicht. Die Probe (infra/systemd/annahme_probe.py) legt mit dem Server-Zugang einen Raum mit dem Präfix PROBE_PREFIX
an, dispatcht den Worker und wartet, bis er als Teilnehmer im Raum steht. Dann löscht sie den Raum.

Dieses Modul ist die Worker-Seite. Ein Raum mit dem Präfix wird angenommen und sofort wieder verlassen:
  - keine Abrechnung, keine Kontozuordnung, kein Eintrag in irgendeinem Zustand (der Ausstieg sitzt direkt
    nach dem Beitritt, vor allem, was Ledger, Gratis-Topf, Kanban oder Bridge anfasst)
  - kein STT, kein Modell, kein TTS: es wird keine Session gebaut, niemand spricht
  - der Worker bleibt PROBE_STAY_S im Raum, damit die Probe ihn sicher sieht, und geht dann

Das Präfix ist reserviert: echte Räume dürfen nie so heißen (Server-Seite, wie das Abnahme-Präfix).
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from .abnahme_role import PROBE_ROOM_PREFIX

logger = logging.getLogger("voicehook.probe")

# EINE Quelle für das Präfix (Review #1076): abnahme_role.PROBE_ROOM_PREFIX. Dort sperrt der Server auch
# jedes Teilnehmer-Token für solche Räume. Das Deploy-Skript läuft ohne das Paket und trägt eine Kopie, die
# der Test gegen diese Konstante prüft.
PROBE_PREFIX = PROBE_ROOM_PREFIX
PROBE_STAY_S = 6.0


def is_probe_room(room: str | None) -> bool:
    return str(room or "").startswith(PROBE_PREFIX)


async def serve(ctx: Any, *, stay_s: float | None = None) -> None:
    """Im Probe-Raum warten und gehen. Der Aufrufer hat schon ctx.connect() gemacht und kehrt danach zurück."""
    logger.info("[probe] worker im probe-raum, bleibt %.0f s, keine session", PROBE_STAY_S if stay_s is None else stay_s)
    try:
        await asyncio.sleep(PROBE_STAY_S if stay_s is None else stay_s)
    finally:
        ctx.shutdown(reason="probe")


__all__ = ["PROBE_PREFIX", "PROBE_STAY_S", "is_probe_room", "serve"]
