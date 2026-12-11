"""Helfer-Zugang unabhängig vom Transport des Haupt-Agenten (Produktentscheidung 19.10.2026).

(Nicht helpers.py: das ist die Helfer-Übersicht für Delta im Worker, #458.)

Helfer-Sessions (andere Rechner, Hintergrund-Agenten) füttern einen Call ohne Join: eigenes
Status-Board, eigene Entscheidungsfragen mit eigener Inbox, Feed-Zeilen. Berechtigung ist
immer ein Relay-Token (tokens.mint_relay_token, Routen /api/activity/relay*, bridge_routes):
nur Daten, nie say/join, kein Chip, zählt nie für das Solo-Tor (keine Bridge-Session, kein
LiveKit-Teilnehmer).

Bridge- und MCP-Sessions hält der Server selbst (bridge.Session): er publiziert die Helfer-
Pakete direkt im Raum. Ein Haupt-Agent, der sich selbst per WebRTC verbindet (CLI), hat
keine Server-Session. Für ihn hält der Server diesen Hub: Token, Rate-Limit, Inboxen je
Helfer und eine Warteschlange. Die CLI holt die Warteschlange per Long-Poll ab (Pump-Token,
GET /api/helper/pump) und publiziert die Pakete als sie selbst mit denselben Feldern wie die
Bridge (operator.status mit sub, vh.decide mit sender, Feed-Zeile `relay: Helfer ...`); die
Antwort des Workers auf eine Helfer-Frage schickt sie zurück (POST /api/helper/pump/answer).
Seite und Worker bleiben unverändert.

Lebensdauer: der Hub endet mit dem Call (freetier.room_ended), wenn die CLI ihn beendet
(leave, POST /api/helper/pump/end) oder wenn sie PUMP_GONE_S lang nicht mehr abholt;
danach antworten alle Helfer-Tokens 410. Neustart von voicehook-http: der Hub wird beim
nächsten Abholen aus dem Pump-Token neu angelegt und holt Inboxen, Fragen-Notizen und
widerrufene Kennungen aus callstate.py ("hub:<identity>", Vorfall 19.10.).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import secrets
import time
from collections import deque

from . import activity as activity_mod
from .bridge import NOTE_MAX, RelayInbox, relay_line

logger = logging.getLogger("voicehook.helpers")

OUTBOX_MAX = 200          # wartende Pakete je Hub (älteste fallen)
PUMP_WAIT_MAX_S = 25.0    # Long-Poll der CLI
PUMP_STALE_S = 45.0       # so lange nach dem letzten Abholen gilt die CLI als erreichbar
PUMP_GONE_S = 300.0       # danach endet der Hub (CLI abgestürzt, Rechner schläft)
FIRST_PUMP_S = 120.0      # nie abgeholt: Hub endet nach dieser Frist
DECIDE_WAIT_S = 20.0      # Antwort der CLI auf eine weitergereichte Entscheidungsfrage
CARD_WAIT_S = 30.0        # Helfer-Karte: CLI publiziert und wartet auf die Call-Seiten (cards.ACK_WAIT_S)
ENDED_KEEP_S = 600.0      # beendete Hubs so lange merken (410 statt 403)
MAX_HUBS = 500

# Terminale Ende-Gründe: der Operator ist wirklich weg oder der Call ist vorbei. Nur bei
# diesen Gründen bekommt ein wieder beitretender Operator einen Hub mit frischer Kennung, so
# dass alte Helfer-Credentials tot bleiben. Jeder andere Grund (transienter Verlust, reexec/
# rejoin = "main_gone") gilt als Verbindungsabbruch: die Kennung wird an den neuen Hub vererbt,
# damit die Helfer-Credentials an Raum + Operator-Identität hängen, nicht an der Join-Session.
TERMINAL_END_REASONS = frozenset({"left", "call_ended"})


class Hub(RelayInbox):
    """Helfer-Seite eines direkt verbundenen Haupt-Agenten (CLI WebRTC) in einem Raum."""

    surface = "cli"

    def __init__(self, room_name: str, identity: str, sid: str | None = None) -> None:
        self.room_name = room_name
        self.identity = identity
        self.created = time.monotonic()
        self.ended = False
        self.ended_at: float | None = None
        self.end_reason: str | None = None
        self.end_message: str | None = None
        self.relay_inbox: dict[str, deque[dict]] = {}
        self.relay_cond: asyncio.Condition | None = None
        self.relay_posts: dict[str, deque[float]] = {}
        self.relay_ids: set[str] | None = {sid or secrets.token_hex(16)}
        self.restored = sid is not None   # nach Neustart aus dem Pump-Token wieder aufgebaut
        self.last_pump_at: float | None = None
        self.pumping = 0
        self.outbox: deque[dict] = deque(maxlen=OUTBOX_MAX)
        self.out_cond: asyncio.Condition | None = None
        self.pending: dict[str, asyncio.Future] = {}
        self.senders: set[str] = set()

    def relay_part(self) -> str:
        return f"hub:{self.identity}"

    def relay_inherit(self, old: Hub) -> None:
        """Rejoin desselben Operators (gleicher Raum + Identität): die Relay-Kennung(en) und die
        bereits widerrufenen Kennungen des transient beendeten Vorgänger-Hubs übernehmen, damit
        die zuvor ausgestellten Helfer-Credentials gültig bleiben (Produktentscheidung 22.10.). Inboxen und
        Fragen-Notizen reisen über den gesicherten Stand mit (relay_snapshot), nichts geht
        verloren. Nur für nicht-terminale Enden (siehe Hubs.open / TERMINAL_END_REASONS)."""
        if old.relay_ids:
            self.relay_ids = set(old.relay_ids)
        revoked = getattr(old, "relay_revoked", None)
        if revoked:
            self.relay_revoked = set(revoked)
        self.relay_restore(old.relay_snapshot(), ids=False)

    # ---- Pump (CLI) --------------------------------------------------------- #
    def pump_token(self, ttl: int) -> str:
        """Pump-Token der CLI (HMAC, tokens.mint_pump_token) mit der aktuellen Kennung."""
        from .tokens import mint_pump_token  # noqa: PLC0415

        return mint_pump_token(self.room_name, int(time.time()) + ttl, self.identity, self.relay_current_id())

    def _cond(self) -> asyncio.Condition:
        if self.out_cond is None:
            self.out_cond = asyncio.Condition()
        return self.out_cond

    async def _notify(self) -> None:
        cond = self._cond()
        async with cond:
            cond.notify_all()

    async def _put(self, item: dict) -> None:
        self.outbox.append(item)
        await self._notify()

    async def take(self, timeout: float) -> list[dict]:
        """Alle wartenden Pakete; wartet bis `timeout` s, falls keins da ist."""
        self.pumping += 1
        self.last_pump_at = time.monotonic()
        try:
            if timeout > 0 and not self.outbox and not self.ended:
                cond = self._cond()

                async def _wait() -> None:
                    async with cond:
                        await cond.wait_for(lambda: bool(self.outbox) or self.ended)
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(_wait(), timeout=timeout)
            out = list(self.outbox)
            self.outbox.clear()
            return out
        finally:
            self.pumping -= 1
            self.last_pump_at = time.monotonic()

    def resolve(self, rid: str, result: dict) -> bool:
        fut = self.pending.pop(rid, None)
        if fut is None or fut.done():
            return False
        fut.set_result(result)
        return True

    def pump_reachable(self, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        return self.pumping > 0 or (self.last_pump_at is not None and now - self.last_pump_at <= PUMP_STALE_S)

    # ---- dieselbe Schnittstelle wie bridge.Session für die Relay-Routen ---- #
    def touch(self) -> None:
        return None

    def send_allowed(self) -> bool:
        return True

    async def add_relay_activity(self, label: str, text: str, meta: dict | None = None,
                                 goal: int | None = None) -> str | None:
        """Gleiche Zeile wie bridge.Session.add_relay_activity; die CLI hängt sie an ihr
        activity.log und publiziert sie mit ihrem eigenen Feed. `meta` {context?, faq?}
        (entrymeta.py) reist im Paket mit; eine CLI ohne Unterstützung ignoriert es."""
        desc = activity_mod._clean(text)[:NOTE_MAX].strip()
        if not desc:
            return None
        body = relay_line(label, desc, _room_lang(self.room_name))
        line = activity_mod._clean(f"{time.strftime('%H:%M:%S')} relay: {body}")
        from .helpers import parse_relay  # noqa: PLC0415

        p = parse_relay(line)
        if p:   # question_check.py prüft auch Helfer-Zeilen: Rückfrage an diesen Absender
            self.note_sender(p[0])
        await self._put({"kind": "activity", "line": line, **({"meta": dict(meta)} if meta else {}),
                         **({"goal": goal} if goal else {})})   # Ziel-Nr (goals.py); die CLI ordnet die Zeile ein
        return line

    async def publish(self, topic: str, payload: dict, *, own: bool = True) -> None:
        if topic == "operator.leave" and "sub" in payload:
            # Helfer-Zugang abgelaufen (Board-Hygiene): die CLI publiziert operator.leave {sub} als
            # sie selbst; ein leeres Helfer-Board gleich dazu, damit auch eine ältere CLI das Board räumt
            await self._put({"kind": "leave", "payload": {"sub": payload["sub"]}})
            await self._put({"kind": "status", "payload": {"sub": payload["sub"], "doing": "", "open": [],
                                                           "done": []}})
            return
        if topic != "operator.status" or "sub" not in payload:
            raise ValueError("hub publishes only helper boards")
        self.note_sender(payload["sub"])   # Board-Zeilen prüft question_check.py ebenso
        await self._put({"kind": "status", "payload": dict(payload)})

    async def relay_ack(self, sender: str, ids: list[str]) -> None:
        """Zustell-Quittung (Inhaber Karte 9) hinter CLI WebRTC: in den Pump legen, die CLI
        publiziert operator.decision_ack als sie selbst an den Worker. Nie Inhalt loggen."""
        from .decisions import ACK_IDS_MAX  # noqa: PLC0415

        ids = [str(i) for i in (ids or []) if isinstance(i, str)][:ACK_IDS_MAX]
        if ids and isinstance(sender, str) and sender:
            await self._put({"kind": "decision_ack", "sender": sender, "ids": ids})

    async def liveness_emit(self, ch) -> None:  # noqa: ANN001
        """Helfer-Liveness (helper_liveness.py) hinter CLI WebRTC: in den Pump. Die CLI publiziert
        `page` auf operator.status und legt `event` (falls vorhanden) in ihr eigenes `next`."""
        await self._put({"kind": "helper_liveness", "page": ch.page(), "event": ch.router()})

    async def card(self, card: dict) -> dict:
        """Helfer-Karte (show, Produktentscheidung 21.10.) an die CLI weiterreichen: sie publiziert operator.card
        als sie selbst, wartet bei Bildern auf vh.card_ack der Call-Seiten und meldet das Ergebnis
        über pump/result -> {ok, shown?} | {ok: false, status, detail}. Eine CLI ohne
        Unterstützung antwortet nie: 503 nach CARD_WAIT_S, nie ein falsches ok."""
        rid = secrets.token_hex(8)
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self.pending[rid] = fut
        await self._put({"kind": "card", "id": rid, "card": dict(card)})
        try:
            out = await asyncio.wait_for(fut, timeout=CARD_WAIT_S)
        except TimeoutError:
            return {"ok": False, "status": 503, "detail": "main agent did not confirm the card "
                                                          "(CLI too old or busy), try again"}
        finally:
            self.pending.pop(rid, None)
        return out if isinstance(out, dict) else {"ok": False, "status": 502, "detail": "bad answer"}

    def note_sender(self, sender: object) -> None:
        """Helfer, an den die CLI Ereignisse zurückgeben darf (pump/answer): decide, Board,
        Feed-Zeile. Live-Bug 21.10.: question_check zu einem Board-Helfer endete mit 404."""
        if isinstance(sender, str) and sender:
            self.senders.add(sender)
            if len(self.senders) > 200:
                self.senders = set(list(self.senders)[-100:])

    async def decide(self, req: dict) -> dict:
        """Entscheidungsfrage an die CLI weiterreichen (sie macht den vh.decide-RPC mit
        sender) und auf ihr Ergebnis warten -> {ok, id, number} | {ok: false, status, detail}."""
        rid = secrets.token_hex(8)
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self.pending[rid] = fut
        self.note_sender(req.get("sender"))
        await self._put({"kind": "decide", "id": rid, "body": dict(req)})
        try:
            out = await asyncio.wait_for(fut, timeout=DECIDE_WAIT_S)
        except TimeoutError:
            return {"ok": False, "status": 503, "detail": "main agent did not answer, try again"}
        finally:
            self.pending.pop(rid, None)
        return out if isinstance(out, dict) else {"ok": False, "status": 502, "detail": "bad answer"}

    # ---- Ende --------------------------------------------------------------- #
    def refresh(self, now: float | None = None) -> None:
        """Ende erkennen: Call vorbei, CLI zu lange still."""
        if self.ended:
            return
        now = time.monotonic() if now is None else now
        ended = _room_ended(self.room_name)
        if ended:
            self.end_now("call_ended", "the call has ended")
        elif self.last_pump_at is None and now - self.created > FIRST_PUMP_S:
            self.end_now("main_gone", "the main agent never fetched helper requests")
        elif self.pumping == 0 and self.last_pump_at is not None and now - self.last_pump_at > PUMP_GONE_S:
            self.end_now("main_gone", "the main agent stopped fetching helper requests")

    def end_now(self, reason: str, message: str | None = None) -> None:
        if self.ended:
            return
        self.ended = True
        self.ended_at = time.monotonic()
        self.end_reason = reason
        self.end_message = message
        logger.info("[helpers] hub end room=%s reason=%s", self.room_name, reason)
        for fut in list(self.pending.values()):
            if not fut.done():
                fut.set_result({"ok": False, "status": 410, "detail": f"session ended ({reason})"})
        self.pending.clear()
        self.relay_drop_state()
        with contextlib.suppress(RuntimeError):
            loop = asyncio.get_running_loop()
            loop.create_task(self._notify())
            loop.create_task(self._relay_notify())


def _room_lang(room: str) -> str:
    from . import server as srv  # noqa: PLC0415

    return "en" if srv._ROOM_LANG.get(room) == "en" else "de"


def _room_ended(room: str) -> str | None:
    from . import freetier  # noqa: PLC0415

    try:
        return freetier.room_ended(room)
    except Exception as e:  # noqa: BLE001  DB nicht lesbar: nicht beenden
        logger.warning("[helpers] room_ended %s: %s", room, type(e).__name__)
        return None


class Hubs:
    """In-Prozess-Speicher (die API läuft als ein uvicorn-Prozess), wie bridge.Registry."""

    def __init__(self) -> None:
        self.hubs: dict[str, Hub] = {}

    def purge(self) -> None:
        now = time.monotonic()
        for k, h in list(self.hubs.items()):
            h.refresh(now)
            if h.ended and h.ended_at is not None and now - h.ended_at > ENDED_KEEP_S:
                self.hubs.pop(k, None)

    def open(self, room: str, identity: str) -> Hub:
        """Hub des Agenten (room, identity); ein beendeter wird durch einen neuen ersetzt.

        Rejoin desselben Operators (Produktentscheidung 22.10.): die Gültigkeit eines Helfer-Credentials
        hängt an RAUM + IDENTITÄT, nicht an der einzelnen Join-Session. Verlor der Operator nur
        transient die Verbindung (Hub lief ins main_gone-Zeitfenster) und tritt mit derselben
        Identität in denselben Raum wieder bei, erbt der neue Hub die Relay-Kennung(en) des
        alten (REKEY_REASONS), damit die zuvor ausgestellten Helfer-Credentials gültig bleiben.
        Ein echtes leave (POST /api/helper/pump/end -> "left") oder ein Call-Ende ("call_ended")
        ist dagegen terminal: der neue Hub bekommt eine frische Kennung, alte Credentials sind
        weiterhin tot (403 revoked / 410)."""
        self.purge()
        key = f"{room}\n{identity}"
        h = self.hubs.get(key)
        if h is None or h.ended:
            if len(self.hubs) >= MAX_HUBS:
                raise OverflowError("too many helper hubs")
            fresh = Hub(room, identity)
            if h is not None and h.ended and h.end_reason not in TERMINAL_END_REASONS:
                fresh.relay_inherit(h)   # Rejoin: Helfer-Credentials überleben Raum+Identität
            h = fresh
            self.hubs[key] = h
        return h

    def by_pump(self, tok: str) -> Hub | None:
        """Hub zum Pump-Token; fehlt er (Neustart von voicehook-http), wird er mit der
        Kennung aus dem Token neu angelegt, solange der Call läuft."""
        from .tokens import verify_pump_token  # noqa: PLC0415

        if not tok:
            return None
        v = verify_pump_token(tok)
        if not v.valid:
            return None
        self.purge()
        key = f"{v.room}\n{v.identity}"
        h = self.hubs.get(key)
        if h is None:
            if _room_ended(v.room) or len(self.hubs) >= MAX_HUBS:
                return None
            h = Hub(v.room, v.identity, sid=v.sid)
            self.hubs[key] = h
            from . import callstate  # noqa: PLC0415

            n = h.relay_restore(callstate.load(v.room, h.relay_part()), ids=False)
            logger.info("[helpers] hub restored room=%s items=%d", v.room, n)
        h.refresh()
        return h

    def by_sid(self, sid: str) -> Hub | None:
        for h in list(self.hubs.values()):
            if h.relay_owns(sid):
                h.refresh()
                return h
        return None

    def revoked(self, sid: str) -> bool:
        return any(h.relay_was(sid) for h in self.hubs.values())

    def active(self) -> list[Hub]:
        return [h for h in self.hubs.values() if not h.ended]


HUBS = Hubs()
