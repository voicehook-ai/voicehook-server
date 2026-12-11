"""Ein Schreiber für die Raum-Metadaten je Raum (Karte XXXXXXXX, Nachprüfung Ilka/Bodo #1139).

Der Worker schreibt zwei Schlüssel in die LiveKit-Raum-Metadaten: vh.lang (Sprachumschalter, auch die Kundin
darf ihn bedienen) und vh.listen_only ("Delta hört nur zu", nur der Inhaber). LiveKit ersetzt die Metadaten
immer ganz. Lasen beide Schreiber die lokale Kopie `room.metadata`, bevor das Ereignis des anderen ankam,
überschrieb der zweite Schreibvorgang den ersten. Ging dabei vh.listen_only verloren, redete Delta im
Kundentermin wieder (fail-open).

Darum hier:
  - ein asyncio.Lock je Raum für beide Schreiber (Lesen, Ändern, Schreiben am Stück);
  - der Worker merkt sich je Schlüssel den Soll-Wert, den er zuletzt geschrieben hat, und legt ihn bei jedem
    Schreiben über die lokale Kopie. Ein veralteter Stand bringt deshalb weder eine alte Sprache noch ein
    ausgeschaltetes "hört nur zu" zurück;
  - "aus" steht ausdrücklich drin (vh.listen_only:"0"), "an" als 1. So ist "Schlüssel fehlt" (ein fremder
    Schreiber wie server.py vh.solo hat ihn verloren) von "jemand hat ausgeschaltet" zu unterscheiden;
  - room_metadata_changed: FEHLT der Schlüssel, wird der Soll-Wert neu gesetzt (höchstens ein Versuch
    gleichzeitig). Steht dort ein ausdrücklicher Wert ("0" oder 1), den ein anderer geschrieben hat (zweiter
    Worker-Job bei Übergabe oder ein hängender alter Job), wird er als neuer Soll übernommen, nicht
    zurückgedreht. Zwei Jobs mit verschiedenem Soll konvergieren so nach höchstens einem Schreiben, statt
    sich gegenseitig endlos zu reparieren (Auflage #1140).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import Awaitable, Callable

from . import lang as call_lang
from .humanstate import ATTR_LISTEN, listen_from_meta

logger = logging.getLogger("agent.roommeta")
OFF = "0"   # "aus" ausdrücklich (humanstate._on, Web-Chip und relay lesen "0" als aus)


def _parse(meta: object) -> dict:
    if isinstance(meta, str) and meta.strip():
        with contextlib.suppress(ValueError):
            data = json.loads(meta)
            if isinstance(data, dict):
                return data
    return {}


class RoomMeta:
    """`write(metadata)` schreibt die ganzen Raum-Metadaten (Worker: ctx.api.room.update_room_metadata)."""

    def __init__(self, room, write: Callable[[str], Awaitable[object]]) -> None:  # noqa: ANN001
        self.room = room
        self._write = write
        self._lock = asyncio.Lock()
        # Soll-Werte. None = unbekannt (nie geschaltet, nichts in den Metadaten): der Worker fasst den Schlüssel nicht an.
        self.listen_soll: bool | None = None
        self.lang_soll: str | None = None
        self._repairing = False
        self.repairs = 0          # sichtbar gezählt (Log), keine stille Grenze
        self.adopt()              # Worker-Neustart: ausdrücklicher Wert in den Metadaten gilt als Soll

    def _room_meta(self) -> str:
        return getattr(self.room, "metadata", "") or ""

    def compose(self) -> str:
        """Lokale Kopie plus die eigenen Soll-Werte; andere Schlüssel (vh.solo, vh.ac, ...) bleiben."""
        data = _parse(self._room_meta())
        # Hinweis (ein Agent #1140, kein Blocker): lang_soll wird immer übergelegt. Hat ein anderer Schreiber die
        # Sprache inzwischen geändert und die lokale Kopie trägt sie schon, dreht das hier sie zurück.
        if self.lang_soll:
            data[call_lang.META_KEY] = self.lang_soll
        if self.listen_soll is True:
            data[ATTR_LISTEN] = 1
        elif self.listen_soll is False:
            data[ATTR_LISTEN] = OFF
        return json.dumps(data, separators=(",", ":"))

    async def _put(self) -> str:
        meta = self.compose()
        await self._write(meta)
        return meta

    async def set_lang(self, lang: object) -> str:
        """Neue Call-Sprache schreiben (LangSwitch). Wirft wie `write`."""
        async with self._lock:
            self.lang_soll = call_lang.normalize(lang) or call_lang.DEFAULT
            return await self._put()

    async def set_listen(self, on: bool) -> str:
        """"Delta hört nur zu" an/aus schreiben (nur auf Wunsch des Inhabers, Prüfung im Worker). Wirft wie `write`."""
        async with self._lock:
            self.listen_soll = bool(on)
            return await self._put()

    def listen_missing(self) -> bool:
        """Soll bekannt, aber vh.listen_only fehlt in den aktuellen Metadaten (Merge verloren)?"""
        return self.listen_soll is not None and ATTR_LISTEN not in _parse(self._room_meta())

    def adopt(self) -> bool:
        """Ausdrücklichen Wert eines anderen Schreibers als neuen Soll übernehmen. True = Soll geändert."""
        data = _parse(self._room_meta())
        if ATTR_LISTEN not in data:
            return False
        seen = listen_from_meta(self._room_meta())
        if seen == self.listen_soll:
            return False
        if self.listen_soll is not None:
            logger.info("[listen-only] fremder Wert %s übernommen (Soll war %s)", "an" if seen else "aus",
                        "an" if self.listen_soll else "aus")
        self.listen_soll = seen
        return True

    async def repair(self) -> bool:
        """Soll-Wert von vh.listen_only neu setzen, wenn der Schlüssel FEHLT. True = geschrieben."""
        if self._repairing or not self.listen_missing():
            return False
        self._repairing = True
        try:
            async with self._lock:
                if not self.listen_missing():   # inzwischen eingetroffen
                    return False
                self.repairs += 1
                logger.warning("[listen-only] Soll %s fehlte in den Raum-Metadaten, neu gesetzt (Nr. %d)",
                               "an" if self.listen_soll else "aus", self.repairs)
                try:
                    await self._put()
                except Exception as e:  # noqa: BLE001
                    logger.warning("[listen-only] Soll neu setzen: %s", type(e).__name__)
                    return False
                return True
        finally:
            self._repairing = False

    def on_metadata(self, *_args: object) -> None:
        """room_metadata_changed-Handler (synchron): ausdrücklichen Wert übernehmen, fehlenden als Task neu setzen."""
        self.adopt()
        if not self.listen_missing():
            return
        with contextlib.suppress(RuntimeError):
            asyncio.get_running_loop().create_task(self.repair())
