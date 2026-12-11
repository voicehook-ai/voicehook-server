"""Delta 2: weitere Menschen im Call (Block 2, Vergleichskarte track_subscribed/ExtraHumans).

RoomIO hört genau einen Menschen (follow_live_input). Jeder weitere hörbare Browser-Mensch bekommt wie im alten Worker
einen eigenen STT-Strom (extrahumans.ExtraHumans, gleiche Deepgram-Konfiguration): Zwischenfassungen nur an die
Menschen (Mitschrift auf der Seite), Finals an alle als `transcript` mit Sprecher-Label und signiertem Besitzer-Flag,
wie ein Satz des verknüpften Menschen (user_turn_msg: weckt einen Agenten nur, wenn er beim Namen genannt wird).
Delta antwortet weiterhin nur dem verknüpften Menschen. Nie transkribiert: der verknüpfte Mensch, ein Telefon-Bein
(SIP), Agenten, stumme oder abwesende Mikros (extrahumans.targets). Abschalten: VOICEHOOK_EXTRA_HUMAN_STT=0.
Kosten: jede STT-Instanz läuft durch billing.stt_hook (Pflichtparameter), wie im alten Worker über metrics_collected.
Logs ohne Inhalte.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from typing import Any

logger = logging.getLogger("voicehook.delta2")


def extra_message(room: Any, st: Any, seg: Any, ident: str, text: str, final: bool) -> tuple[dict, bool]:
    """Satz eines weiteren Menschen -> (Paket, nur_an_menschen). Final: wie ein Nutzer-Satz an alle Agenten
    (user_turn_msg), Zwischenfassung: nur die Mitschrift für die Seite."""
    from ..extrahumans import extra_label
    from .worker import _attrs, user_turn_msg

    p = (getattr(room, "remote_participants", None) or {}).get(ident)
    owner = p is not None and _attrs(p).get("vh.owner") == "1"
    label = extra_label(room, ident)
    ids = seg.next(ident, final=final)
    if final:
        msg = user_turn_msg(st, text, speaker=label, owner=owner)
        msg.update({"id": ids["id"], "t": ids["t"]})
        return msg, False
    return {"role": "user", "text": text, **ids, "speaker": label, "speaker_owner": owner}, True


def wire_extra_humans(room: Any, session: Any, st: Any, *, publish: Callable[..., Awaitable[bool]], call_tx: Any,
                      stt_hook: Callable[[Any], None], add_shutdown: Callable[[Any], None] | None = None) -> Any:
    """`stt_hook` (billing.Billing.stt_hook) ist Pflicht: jede STT-Instanz eines weiteren Menschen wird abgerechnet
    (Review #994/#996), nie ein Strom ohne Kostenmessung."""
    from .. import voice
    from ..extrahumans import ExtraHumans, Segments
    from .worker import is_human

    seg = Segments()

    def _stt() -> Any:
        stt = voice.build_stt()
        stt_hook(stt)   # Metriken in denselben Kostenpfad wie die Session (Gratis-Topf, Guthaben, Ledger)
        return stt

    def _text(ident: str, text: str, final: bool) -> None:
        try:
            msg, humans_only = extra_message(room, st, seg, ident, text, final)
        except Exception as e:  # noqa: BLE001  nie den Strom stören
            logger.warning("[delta2] weiterer mensch text fehler=%s", type(e).__name__)
            return
        if humans_only:
            to = [p.identity for p in (getattr(room, "remote_participants", None) or {}).values() if is_human(p)]
            if not to:
                return
            asyncio.create_task(publish("transcript", msg, to))
            return
        call_tx.note(msg)
        logger.info("[delta2] weiterer mensch final len=%d", len(text or ""))
        asyncio.create_task(publish("transcript", msg))

    def _linked() -> str | None:
        rio = getattr(session, "_room_io", None)
        return getattr(getattr(rio, "linked_participant", None), "identity", None)

    extra = ExtraHumans(stt_factory=_stt, on_text=_text, linked=_linked)

    def _sync(*_a: Any) -> None:
        with contextlib.suppress(Exception):
            extra.sync(room)

    for ev in ("participant_connected", "participant_disconnected", "track_subscribed", "track_unsubscribed",
               "track_muted", "track_unmuted", "participant_attributes_changed"):
        room.on(ev, _sync)
    if add_shutdown is not None:
        add_shutdown(extra.aclose)
    _sync()
    return extra
