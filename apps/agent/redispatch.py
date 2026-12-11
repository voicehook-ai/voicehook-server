"""Delta nach Worker-Neustart zurück in laufende Räume (Produktentscheidung 02.10.2026).

Vorfall 02.10. 09:26 UTC: Deploy startete voicehook-agent + voice-ai-live neu, der
Delta-Job im Raum drift-calm-signal-A83G endete (exit 255), niemand dispatchte neu,
Inhaber saß allein im Raum. Ein Dispatch passiert sonst nur bei Token-Ausgabe.

Wächter im HTTP-Hauptdienst: alle REDISPATCH_INTERVAL_S Sekunden ListRooms +
ListParticipants (Box-lokal, twirp). Raum mit Mensch und ohne Delta (kind AGENT) ->
server._dispatch_now() mit dem richtigen Worker (normal/live). Die Zuordnung
Raum -> Worker liegt im Prozessspeicher (_ROOM_AGENT) und ist nach einem Neustart
weg, deshalb zählt die gespeicherte Raum-Art (room_wallets.mode bzw.
free_rooms.mode). Unbekannte Räume (weder Wallet noch Gratis-Eintrag) und beendete
Bindungen werden nie neu besetzt (der Worker lehnt sie ohnehin ab, Kosten).
Höchstens MAX_ATTEMPTS Versuche je Raum im Fenster, dann gibt der Wächter auf und das
Frontend beendet den Call (PR #126: Agent > Karenz weg).

Geister-Wächter (Vorfall 04.10. drift-quartz-ember-3DL3): Mensch im Raum, kein Delta,
und der Call ist beendet (Bindung geschlossen/abgelaufen oder freetier.ended_rooms)
-> Raum löschen. Alle fliegen raus (auch ein Claude), der Browser zeigt "Call beendet",
mit room.auto_create: false legt ihn auch ein alter Token nie wieder an.

Janitor (Produktentscheidung 04.10.: "Sessions ohne Mensch immer beenden"): Raum seit mehr als der
Reconnect-Frist (VH_IDLE_NO_HUMAN_SECONDS, 120 s) ohne Menschen -> als beendet merken und
löschen, egal ob Delta, Claude oder andere Operatoren drin sind. Greift auch ohne Worker
(abgestürzt, nie dispatcht). Mensch = humans.is_human, dieselbe Logik wie im Worker.
Warten Agenten (Operatoren/Bridge) im Raum und war eben noch ein Mensch da (Abbruch
während der Wächter zusah), gilt die längere Frist VH_IDLE_NO_HUMAN_AGENT_SECONDS (300 s,
Vorfall 07.10. bold-drift-brisk-5V3H). Bewusstes Auflegen erkennt nur der Worker
(disconnect_reason) und beendet dort nach 120 s; der Janitor sieht keinen Grund.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import hmac
import json
import logging
import os
import threading
import time
import urllib.request
from collections.abc import Callable

logger = logging.getLogger("voicehook.redispatch")

REDISPATCH_INTERVAL_S = 3.0
GRACE_S = 4.0               # so lange muss Delta fehlen (Call-Start: Delta tritt gerade bei)
MIN_SPACING_S = 20.0        # Abstand zwischen zwei Versuchen je Raum
MAX_ATTEMPTS = 3            # je Raum im Fenster ATTEMPT_WINDOW_S, danach aufgeben
ATTEMPT_WINDOW_S = 600.0


def is_worker(p: dict) -> bool:
    """voice-ai/voice-ai-live Worker (LiveKit kind AGENT)."""
    return p.get("kind") in (4, "AGENT")


def is_operator(p: dict) -> bool:
    return (p.get("attributes") or {}).get("vh.role") == "agent"


def is_human(p: dict) -> bool:
    from .humans import is_human as _h
    return _h(p.get("identity") or "", p.get("kind"), p.get("attributes") or {})


def _recorder(p: dict) -> bool:
    from .humans import is_recorder
    return is_recorder(p.get("identity") or "")


def needs_delta(participants: list[dict]) -> bool:
    """Mensch im Raum, aber kein Delta-Worker."""
    return any(is_human(p) for p in participants) and not any(is_worker(p) for p in participants)


def room_mode(room: str) -> str | None:
    """'live' | 'normal' aus dem gespeicherten Raum, None = unbekannt/beendet (nie besetzen)."""
    from . import freetier
    from .billing import db as billing_db

    try:
        b = billing_db.room_binding(room)
    except Exception as e:  # noqa: BLE001
        logger.warning("[redispatch] binding %s: %s", room, e)
        b = None
    if b is not None:
        return b[1] if b[2] == "active" else None
    try:
        rk = freetier.room_keys(room)
    except Exception as e:  # noqa: BLE001
        logger.warning("[redispatch] free_rooms %s: %s", room, e)
        rk = None
    return rk[0] if rk is not None else None


def room_is_ended(room: str) -> bool:
    """Call beendet: Wallet-Bindung geschlossen/abgelaufen oder vom Worker als beendet
    gemerkt. Lesefehler -> False (nie aus Versehen einen laufenden Call löschen)."""
    from . import freetier
    from .billing import db as billing_db

    try:
        b = billing_db.room_binding(room)
        if b is not None and b[2] != "active":
            return True
        return freetier.room_ended(room) is not None
    except Exception as e:  # noqa: BLE001
        logger.warning("[redispatch] ended %s: %s", room, e)
        return False


def agent_for_mode(mode: str, live_agent: str) -> str:
    return live_agent if mode == "live" else os.environ.get("VOICEHOOK_DISPATCH_AGENT", "voice-ai")


class Redispatcher:
    """Ein Durchlauf = scan(); Abhängigkeiten injizierbar (Tests)."""

    def __init__(self, *, list_rooms: Callable[[], list[str]],
                 list_participants: Callable[[str], list[dict]],
                 dispatch: Callable[[str, str], str | None],
                 mode_of: Callable[[str], str | None] = room_mode,
                 live_agent: str = "voice-ai-live",
                 clock: Callable[[], float] = time.monotonic,
                 ended_of: Callable[[str], bool] = lambda room: False,
                 delete_room: Callable[[str], None] | None = None,
                 mark_ended: Callable[[str, str], None] | None = None,
                 no_human_s: float | None = None,
                 agent_no_human_s: float | None = None,
                 agent_for: Callable[[str], str] | None = None) -> None:
        self.list_rooms, self.list_participants = list_rooms, list_participants
        self.dispatch, self.mode_of, self.live_agent, self.clock = dispatch, mode_of, live_agent, clock
        self.ended_of, self.delete_room, self.mark_ended = ended_of, delete_room, mark_ended
        # Worker je Raum wie beim ersten Dispatch (server._agent_for): ein Delta-2-Raum bekommt wieder voice-ai-d2,
        # nie voice-ai dazu (Review #963 F1). Bewusst kein Rückfall bei toter d2-Unit: zwei Stimmen sind schlimmer.
        self.agent_for = agent_for
        from .humans import agent_no_human_seconds, no_human_seconds
        self.no_human_s = no_human_s if no_human_s is not None else no_human_seconds()
        self.agent_no_human_s = max(self.no_human_s, agent_no_human_s if agent_no_human_s is not None
                                    else agent_no_human_seconds())
        self.no_human_since: dict[str, float] = {}
        self.had_human: set[str] = set()  # Mensch in diesem Prozess gesehen (Abbruch vs. nie da)
        self.deleted: list[str] = []
        self.attempts: dict[str, list[float]] = {}
        self.missing_since: dict[str, float] = {}

    def _end_room(self, room: str, why: str) -> None:
        if self.mark_ended is not None:
            try:
                self.mark_ended(room, why)  # vor dem Löschen: danach 410 statt neuem Token
            except Exception as e:  # noqa: BLE001
                logger.warning("[janitor] mark %s: %s", room, e)
        try:
            self.delete_room(room)
            self.deleted.append(room)
            logger.warning("[janitor] room=%s %s -> Raum gelöscht", room, why)
        except Exception as e:  # noqa: BLE001
            logger.warning("[janitor] delete %s: %s", room, e)

    def scan(self) -> list[tuple[str, str]]:
        done: list[tuple[str, str]] = []
        now = self.clock()
        rooms = self.list_rooms()
        for k in [r for r in (*self.attempts, *self.missing_since, *self.no_human_since, *self.had_human)
                  if r not in rooms]:
            self.attempts.pop(k, None)  # Raum weg: Zähler weg
            self.missing_since.pop(k, None)
            self.no_human_since.pop(k, None)
            self.had_human.discard(k)
        for room in rooms:
            try:
                parts = self.list_participants(room)
            except Exception as e:  # noqa: BLE001
                logger.warning("[redispatch] participants %s: %s", room, e)
                continue
            if not any(is_human(p) for p in parts):
                # Janitor: ohne Menschen länger als die Reconnect-Frist -> Ende für alle.
                gone = self.no_human_since.setdefault(room, now)
                # Produktentscheidung 15.11. (Handy im Hintergrund): ist Delta (Worker) im Raum und war ein Mensch da, gehört das Ende
                # dem Worker (CallGuard kennt bewusst/unerwartet: 120 s bzw. 300 s); der Janitor greift erst danach
                # (+30 s, wie departure_timeout). Ohne Worker unverändert: Agenten nach Abbruch lang, sonst Grundfrist.
                agents = room in self.had_human and any(not is_worker(p) and not _recorder(p) for p in parts)
                worker = room in self.had_human and any(is_worker(p) for p in parts)
                limit = (self.agent_no_human_s + 30 if worker else
                         self.agent_no_human_s if agents else self.no_human_s)
                if self.delete_room is not None and now - gone >= limit:
                    self._end_room(room, "no_human")
                    self.no_human_since.pop(room, None)
                    self.had_human.discard(room)
                self.missing_since.pop(room, None)
                continue
            self.no_human_since.pop(room, None)
            self.had_human.add(room)
            if not needs_delta(parts):
                self.missing_since.pop(room, None)
                if any(is_worker(p) for p in parts):
                    self.attempts.pop(room, None)  # Delta ist (wieder) da: Zähler zurück
                continue
            since = self.missing_since.setdefault(room, now)
            if now - since < GRACE_S:
                continue
            if self.delete_room is not None and self.ended_of(room):
                self._end_room(room, "ended_human_without_delta")
                continue
            mode = self.mode_of(room)
            if mode is None:
                continue
            tries = [t for t in self.attempts.get(room, []) if now - t < ATTEMPT_WINDOW_S]
            if len(tries) >= MAX_ATTEMPTS or (tries and now - tries[-1] < MIN_SPACING_S):
                self.attempts[room] = tries
                continue
            agent = agent_for_mode(mode, self.live_agent)
            if mode != "live" and self.agent_for is not None:
                with contextlib.suppress(Exception):
                    agent = self.agent_for(room) or agent
            res: str | None = None
            try:
                res = self.dispatch(room, agent)
            except Exception as e:  # noqa: BLE001
                res = "failed"
                logger.warning("[redispatch] dispatch %s: %s", room, e)
            tries.append(now)
            self.attempts[room] = tries
            # Ergebnis ins Log (19.10.: "-> voice-ai" stand da, obwohl nie ein CreateDispatch lief)
            logger.info("[redispatch] room=%s mensch ohne Delta -> %s (Versuch %d): %s",
                        room, agent, len(tries), res or "sent")
            done.append((room, agent))
        return done


# ----- Box-lokale LiveKit-Anbindung ---------------------------------------------------
def _jwt(key: str, secret: str, video: dict) -> str:
    def b64(b: bytes) -> str:
        return base64.urlsafe_b64encode(b).rstrip(b"=").decode()
    n = int(time.time())
    h = b64(b'{"alg":"HS256","typ":"JWT"}')
    p = b64(json.dumps({"iss": key, "nbf": n - 5, "exp": n + 60, "video": video}).encode())
    return f"{h}.{p}." + b64(hmac.new(secret.encode(), f"{h}.{p}".encode(), hashlib.sha256).digest())


def _twirp(method: str, body: dict, video: dict, service: str = "RoomService") -> dict:
    from . import abnahme_role  # noqa: PLC0415

    if not (video.get("roomList") and len(video) == 1 and not body.get("room")):   # reines Auflisten bleibt frei
        # Abnahme: nur abn-Räume. Der Raum steht im Zugang oder, bei DeleteRoom, nur im Aufruf selbst.
        abnahme_role.room_guard(video.get("room") or body.get("room"), "livekit-twirp " + method)
    key, secret = os.environ.get("LIVEKIT_API_KEY", ""), os.environ.get("LIVEKIT_API_SECRET", "")
    base = os.environ.get("VOICEHOOK_LK_TWIRP", "http://127.0.0.1:7880")  # e2e: eigener Testserver
    req = urllib.request.Request(
        f"{base}/twirp/livekit.{service}/{method}", data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + _jwt(key, secret, video)})
    with urllib.request.urlopen(req, timeout=5) as f:
        return json.loads(f.read() or b"{}")


def _lk_rooms() -> list[str]:
    from . import abnahme_role  # noqa: PLC0415

    # Wächter über ALLE Räume: der echte sieht nie einen Abnahme-Raum (Präfix abn-), sonst dispatchte er den
    # echten Worker hinein oder löschte ihn mitten im Prüf-Gespräch; die Abnahme sähe nie einen echten.
    return abnahme_role.own_rooms([r["name"] for r in (_twirp("ListRooms", {}, {"roomList": True}).get("rooms") or [])])


def _lk_participants(room: str) -> list[dict]:
    return _twirp("ListParticipants", {"room": room},
                  {"roomAdmin": True, "room": room}).get("participants") or []


def _mark_ended(room: str, why: str) -> None:
    from . import callstate, freetier
    from .billing import db as billing_db
    freetier.mark_room_ended(room, why)
    billing_db.close_room(room)  # Call vorbei: Wallet-Bindung zu (lebt nur mit dem Raum)
    callstate.delete(room)       # Call vorbei: Entscheidungen, Boards, Inboxen weg


def _lk_delete(room: str) -> None:
    _twirp("DeleteRoom", {"room": room}, {"roomCreate": True})


def start_background() -> threading.Thread | None:
    """Im HTTP-Hauptdienst starten (__main__). Aus mit VOICEHOOK_REDISPATCH=0."""
    if os.environ.get("VOICEHOOK_REDISPATCH", "1") == "0":
        return None
    if not (os.environ.get("LIVEKIT_API_KEY") and os.environ.get("LIVEKIT_API_SECRET")):
        return None
    from . import server

    rd = Redispatcher(list_rooms=_lk_rooms, list_participants=_lk_participants,
                      dispatch=server._dispatch_now, live_agent=server.LIVE_AGENT_NAME, agent_for=server._agent_for,
                      ended_of=room_is_ended, delete_room=_lk_delete, mark_ended=_mark_ended)

    def _loop() -> None:
        while True:
            try:
                rd.scan()
            except Exception as e:  # noqa: BLE001
                logger.warning("[redispatch] scan: %s", e)
            time.sleep(REDISPATCH_INTERVAL_S)

    t = threading.Thread(target=_loop, daemon=True, name="vh-redispatch")
    t.start()
    return t
