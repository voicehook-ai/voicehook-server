"""Weitere Menschen im Call transkribieren (Produktentscheidung 20.10.2026).

RoomIO der Delta-Session hört genau EINEN Menschen (worker.follow_live_input). Ein zweiter
Mensch (Einladungs-Link an eine andere Person, dasselbe Konto am zweiten Gerät) war im Raum,
wurde aber weder transkribiert noch an die Agenten gegeben. ExtraHumans hält für jeden
weiteren hörbaren Browser-Menschen einen eigenen STT-Strom (gleiche Deepgram-Konfiguration
wie die Session, worker baut die Instanz): Zwischenfassungen an die Menschen, Finals an alle
(Mitschrift mit Sprecher-Label, Agenten bekommen sie in `next`). Delta antwortet weiterhin
dem verknüpften Menschen; die Agenten sehen beide.

Nie transkribiert: der von RoomIO verknüpfte Mensch (läuft über die Session), ein
Telefon-Leg aus call_me (kind SIP, dieselbe Person wie der Browser), Agenten, stumme oder
abwesende Mikros (vh.mic_muted/vh.away). Nur Normal-Modus (Live: Gemini hat einen Eingang).
Abschalten: VOICEHOOK_EXTRA_HUMAN_STT=0. Kosten: die STT-Metriken jeder Instanz gehen als
metrics_collected in die Session (worker), wie die Operator-Stimmen.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import logging
import os
import time
from collections.abc import AsyncIterator, Callable
from typing import Any

from . import lang as call_lang
from .humans import is_human as _is_human

log = logging.getLogger("voicehook.extrahumans")

SIP_KIND = 3          # rtc.ParticipantKind.PARTICIPANT_KIND_SIP
AUDIO_KIND = 1        # rtc.TrackKind.KIND_AUDIO
ATTR_MIC = "vh.mic_muted"
ATTR_AWAY = "vh.away"


def enabled() -> bool:
    return os.environ.get("VOICEHOOK_EXTRA_HUMAN_STT", "").strip().lower() not in ("0", "false", "off", "no")


def _kind(p: Any) -> int | None:
    k = getattr(p, "kind", None)
    try:
        return int(getattr(k, "value", k)) if k is not None else None
    except (TypeError, ValueError):
        return None


def _human(p: Any) -> bool:
    return _is_human(getattr(p, "identity", "") or "", getattr(p, "kind", None),
                     dict(getattr(p, "attributes", None) or {}))


def _mic_track(p: Any) -> Any:
    """Abonnierte, nicht stumme Mikro-Spur, sonst None (auch bei vh.mic_muted/vh.away)."""
    attrs = getattr(p, "attributes", None) or {}
    if str(attrs.get(ATTR_MIC) or "") == "1" or str(attrs.get(ATTR_AWAY) or "") == "1":
        return None
    for pub in (getattr(p, "track_publications", None) or {}).values():
        k = getattr(pub, "kind", None)
        if int(getattr(k, "value", k) or 0) == AUDIO_KIND and not getattr(pub, "muted", False):
            track = getattr(pub, "track", None)
            if track is not None:
                return track
    return None


def targets(room: Any, *, linked: str | None) -> list[str]:
    """Identitäten, die einen eigenen STT-Strom brauchen (Join-Reihenfolge)."""
    out = []
    for p in (getattr(room, "remote_participants", None) or {}).values():
        ident = getattr(p, "identity", "") or ""
        if not ident or ident == linked or not _human(p) or _kind(p) == SIP_KIND:
            continue
        if _mic_track(p) is not None:
            out.append(ident)
    return out


def extra_label(room: Any, identity: str) -> str:
    """Sprecher-Label: eigener Name (Konto oder Einladung `name`), sonst "Gast N"/"Guest N"
    mit N = Platz unter den Menschen im Raum (der erste Mensch ist 1)."""
    p = (getattr(room, "remote_participants", None) or {}).get(identity)
    name = (getattr(p, "name", "") or "").strip() if p is not None else ""
    if name and name != identity:
        return name
    humans = [q for q in (getattr(room, "remote_participants", None) or {}).values()
              if _human(q) and _kind(q) != SIP_KIND]
    n = next((i for i, q in enumerate(humans, 1) if q.identity == identity), len(humans) + 1)
    return f"{'Guest' if call_lang.is_en() else 'Gast'} {max(n, 2)}"


class Segments:
    """Segment-IDs je Sprecher wie TranscriptSegments: stabil von der ersten Zwischenfassung
    bis zum Final, t = Beginn des Segments (Serverzeit, Sekunden)."""

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._open: dict[str, dict] = {}
        self._n = itertools.count(1)

    def next(self, identity: str, *, final: bool) -> dict:
        cur = self._open.get(identity)
        if cur is None:
            cur = {"id": f"x{next(self._n)}-{identity}"[:80], "t": self._clock()}
            self._open[identity] = cur
        if final:
            self._open.pop(identity, None)
        return {"id": cur["id"], "t": cur["t"], "final": final}


async def _lk_frames(track: Any) -> AsyncIterator[Any]:
    from livekit import rtc

    stream = rtc.AudioStream.from_track(track=track, sample_rate=16000, num_channels=1)
    try:
        async for ev in stream:
            yield ev.frame
    finally:
        with contextlib.suppress(Exception):
            await stream.aclose()


class ExtraHumans:
    """Eigene STT-Ströme für weitere Menschen eines Raums (eine Instanz je Worker-Job).

    `stt_factory()` -> STT-Instanz (Worker: voice.build_stt, Metriken in die Session),
    `on_text(identity, text, final)` bekommt jede Zwischenfassung und jedes Final,
    `linked()` -> Identität, an der RoomIO gerade hängt. `audio_frames(track)` nur für Tests."""

    def __init__(self, *, stt_factory: Callable[[], Any], on_text: Callable[[str, str, bool], None],
                 linked: Callable[[], str | None],
                 audio_frames: Callable[[Any], AsyncIterator[Any]] | None = None) -> None:
        self._factory = stt_factory
        self._on_text = on_text
        self._linked = linked
        self._frames = audio_frames or _lk_frames
        self._stt: Any = None
        self._tasks: dict[str, tuple[Any, asyncio.Task]] = {}

    def active(self) -> list[str]:
        return [i for i, (_t, task) in self._tasks.items() if not task.done()]

    def sync(self, room: Any) -> None:
        """Ströme an die anwesenden, hörbaren weiteren Menschen anpassen (idempotent)."""
        want: dict[str, Any] = {}
        if enabled():
            parts = getattr(room, "remote_participants", None) or {}
            for ident in targets(room, linked=self._linked()):
                want[ident] = _mic_track(parts[ident])
        for ident, (track, task) in list(self._tasks.items()):
            if ident not in want or want[ident] is not track or task.done():
                task.cancel()
                self._tasks.pop(ident, None)
                log.info("[extra-human] stt stop %s", ident)
        for ident, track in want.items():
            if ident in self._tasks:
                continue
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                return
            self._tasks[ident] = (track, loop.create_task(self._run(ident, track)))
            log.info("[extra-human] stt start %s", ident)

    def _instance(self) -> Any:
        if self._stt is None:
            self._stt = self._factory()
        return self._stt

    async def _run(self, ident: str, track: Any) -> None:
        try:
            stream = self._instance().stream()
        except Exception as e:  # noqa: BLE001  ohne STT bleibt es wie bisher (nicht transkribiert)
            log.warning("[extra-human] stt %s: %s", ident, type(e).__name__)
            return

        async def _push() -> None:
            async for frame in self._frames(track):
                stream.push_frame(frame)
            with contextlib.suppress(Exception):
                stream.end_input()

        push = asyncio.create_task(_push())
        try:
            from livekit.agents import stt as lk_stt

            async for ev in stream:
                t = getattr(ev, "type", None)
                if t not in (lk_stt.SpeechEventType.INTERIM_TRANSCRIPT, lk_stt.SpeechEventType.FINAL_TRANSCRIPT):
                    continue
                alts = getattr(ev, "alternatives", None) or []
                text = (getattr(alts[0], "text", "") if alts else "").strip()
                if text:
                    with contextlib.suppress(Exception):
                        self._on_text(ident, text, t == lk_stt.SpeechEventType.FINAL_TRANSCRIPT)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            log.warning("[extra-human] stream %s: %s", ident, type(e).__name__)
        finally:
            push.cancel()
            with contextlib.suppress(Exception):
                await stream.aclose()

    async def aclose(self) -> None:
        tasks = [task for _t, task in self._tasks.values()]
        self._tasks.clear()
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
