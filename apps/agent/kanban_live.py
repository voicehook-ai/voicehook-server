"""Konto-Kanban im laufenden Call (K2, Worker-Spiegel).

Plan: docs/design/kanban-konto.md Abschnitt 12 (Haken), 14 (Invariante), 15 (verwaist), 16 (Konto
erst später gebunden); Format: docs/design/kanban-schnittstellen.md Abschnitt 3 (RPC `vh.tasks`),
4 (done-Einträge mit `proof`/`card`), 6 (Ereignis `operator.task`), 9 (Topic `delta.kanban`).

Der Worker ruft nur dünne Haken; alles Kanban-Spezifische steht hier:
  * `on_packet`   operator.status / operator.activity / operator.alive eines Agenten: Spiegel jeder
                  Board-Zeile (`kanban_store.mirror`) bzw. Lebenszeichen (`kanban_store.seen`); jede
                  neue Aktivitätszeile wird Verlaufseintrag "activity" an der Karte in Arbeit der
                  Session (`kanban_store.append_activity`, ohne Zustandswechsel).
  * `on_decision` Entscheidung angelegt / beantwortet / widerrufen / gegenstandslos / verfallen
                  (decisions.Hub.on_kanban_mirror) -> `kanban_store.on_decision`.
  * `on_join` / `on_leave`  Agent kommt bzw. geht: Lebenszeichen, Prüfung verwaist, Invariante
                  "wartet braucht offene Entscheidung", nachgehaltene operator.task-Ereignisse.
                  Mensch (Owner) kommt: Replay `delta.kanban` {op: reset}.
  * `bind`        Konto bekannt (Call-Start bzw. vh.payer): Abo der Store-Ereignisse, Stand einmal
                  nachziehen (Boards und Entscheidungen, die vor der Bindung kamen), Invariante.
  * `rpc`         Datenkanal-RPC `vh.tasks` {op: list|pick|update|done|release}.

Nur eigene Agenten (Inhaber, Karte 39; kanban-schnittstellen.md 10d): Zugriff auf das Kanban
des Kontos haben nur Agenten des Konto-Inhabers. Erkennungsmerkmal ist allein das signierte
Token-Attribut ATTR_OWNER_AGENT ("vh.owner_agent" = "1"), das nur der Server beim Ausstellen
setzt (server.operator_attrs; der Token erlaubt kein canUpdateOwnMetadata, der Agent kann es
nicht ändern). Helfer-Boards und Helfer-Fragen kommen über die Session ihres Haupt-Agenten und
erben dessen Merkmal. Agenten ohne Merkmal (Gast-Einladungen anderer Teilnehmer): RPC 403
`not_owner_agent`, keine Spiegelung ihrer Boards und Entscheidungen, keine operator.task bzw.
helper_task an sie, keine Lebenszeichen im Konto. Ohne Merkmal gilt immer "fremd" (fail-closed).

Regeln:
  * Code entscheidet, nie ein Modell; jeder Wechsel läuft durch kanban_store.transition.
  * Kein Gesprächsinhalt im Log: nur Kartennummer, Ergebnis-Code, Weg, Anzahl.
  * `delta.kanban` geht nur per destination_identities an Menschen mit signiertem vh.owner=1 DIESES
    Kontos (Konto-Tag, kanban_account), nie Rundsendung, nie an Gäste: Karten tragen Inhabers Wortlaut.
  * SQLite nie im Event-Loop: alle Store-Aufrufe seriell über asyncio.to_thread (Reihenfolge
    bleibt erhalten: angelegt vor beantwortet).
  * Keine neuen Grenzen: Texte wie board.ITEM_MAX/DOING_MAX, Listen wie board.LIST_MAX.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import logging
import os
import time
from collections.abc import Awaitable, Callable
from typing import Any

from . import activity as activity_mod
from . import board, decisions, goals, voiceauth
from . import helpers as helpers_mod
from . import kanban_account as ka
from . import kanban_store as ks
from . import lang as call_lang

logger = logging.getLogger("agent.kanban_live")

RPC_TASKS = "vh.tasks"
TOPIC_KANBAN = "delta.kanban"       # Worker -> Owner-Browser: reset | upsert | delete
TOPIC_TASK = "operator.task"        # Worker -> Agent: Ereignis an den Zuständigen
TOPIC_GOALS = goals.TOPIC           # delta.goals: Worker -> Owner-Browser reset | upsert | delete | ack; Owner-Browser -> Worker create | update | delete | assign
GOAL_CMDS = ("create", "update", "delete", "assign")
TOPIC_GOAL_OP = "operator.goal"      # eigener Agent -> Worker: {op: propose|close, title?, done_when?, nr?, state?, req?}
TOPIC_GOAL_STATUS = "operator.goal_status"   # Worker -> Agent: {req?, ok, number?, error?}
TOPIC_LEIT = goals.LEIT_TOPIC        # Worker -> Menschen: {goals}; Gäste nur Nr und Titel
TOPIC_GOALS_PING = goals.PING_TOPIC  # Leitsterne geändert (ohne Inhalt): Bridge, CLI und Worker lesen selbst
ATTR_OWNER_AGENT = ka.ATTR_OWNER_AGENT  # signiertes Token-Attribut "1": Agent des Konto-Inhabers (10d)
FLAG = "VOICEHOOK_KANBAN"           # Not-Aus: 0/off/aus schaltet den Spiegel im Worker ab
TASK_OPS = ("list", "pick", "update", "done", "release")
_FIELDS = {"pick": ("eta", "note"), "update": ("note", "eta", "point", "point_done", "version"),
           "done": ("proof", "note", "point"), "release": ("note",)}
_SECTIONS = ("open", "doing", "done")
# Obergrenze je delta.kanban-Paket: LiveKit-Datenpakete (reliable) enden bei etwa 15 KiB, gleiche Grenze wie
# bridge.MAX_PAYLOAD_BYTES. Deshalb geht das Replay als leeres reset plus je Karte ein upsert, und der Verlauf
# (Panel K4) verliert notfalls seine ältesten Zeilen (history_more zählt sie), nie die Karte selbst.
PACKET_MAX = 15_000
# Feed-Gedächtnis (_act_seen) für höchstens so viele Agenten-Identitäten im Raum; die am längsten
# stille fällt zuerst (sie nimmt beim nächsten Paket wieder nur die neueste Zeile).
ACT_IDENTS_MAX = 64


def enabled() -> bool:
    return os.environ.get(FLAG, "1").strip().lower() not in ("0", "off", "false", "aus", "no")


def is_owner_agent(p: Any, account: str | None) -> bool:
    """Agent des Konto-Inhabers DIESES Kontos? Nur die vom Server signierten Attribute zählen
    (10d): vh.owner_agent=1 und der Konto-Tag passt zum aktuellen Raumkonto; nie Name, Label oder
    Paketinhalt; fehlt etwas, ist der Agent fremd."""
    attrs = getattr(p, "attributes", None) or {}
    if attrs.get("vh.role") != "agent" or attrs.get(ATTR_OWNER_AGENT) != "1":
        return False
    # Raum ohne Konto: nie eigener Agent (fail-closed); vormerken geht über claims_owner_agent
    return False if account is None else ka.acct_matches(attrs, account)


def claims_owner_agent(p: Any) -> bool:
    """Nur das Attribut (ohne Konto): reicht allein zum Vormerken eines Boards, nie für eine Wirkung."""
    attrs = getattr(p, "attributes", None) or {}
    return attrs.get("vh.role") == "agent" and attrs.get(ATTR_OWNER_AGENT) == "1"


_ACTOR_HAS_OWNER = "owner_agent" in {f.name for f in dataclasses.fields(ks.Actor)}


def make_actor(kind: str, key: str = "", label: str = "", via: str = "api", *, owner_agent: bool) -> ks.Actor:
    """ks.Actor mit `owner_agent`, gesetzt nur hier aus dem Token-Attribut (nie aus dem Request);
    ältere Store-Stände ohne das Feld bekommen dieselbe Prüfung vorher in KanbanLive."""
    if _ACTOR_HAS_OWNER:
        return ks.Actor(kind, key, label, via, owner_agent=owner_agent)   # type: ignore[call-arg]
    return ks.Actor(kind, key, label, via)


def _err(code: int, error: str, detail: str = "") -> dict:
    return ks.KanbanError(code, error, detail).payload()


def _int(v: object) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def _item_dict(it: Any) -> dict:
    """Momentaufnahme eines decisions.Item (Haken laufen später im Thread, das Item lebt weiter)."""
    if isinstance(it, dict):
        return dict(it)
    if dataclasses.is_dataclass(it):
        d = dataclasses.asdict(it)
    else:
        d = {k: getattr(it, k) for k in dir(it) if not k.startswith("_") and not callable(getattr(it, k))}
    return d


def _line_text(v: object, cap: int = board.ITEM_MAX) -> str:
    """Text eines Listeneintrags wie board.entry_text, aber sichtbar gekürzt: über `cap` Zeichen an
    der Wortgrenze mit "…" (textfix.cut_words), nie still mitten im Satz abgeschnitten."""
    from .textfix import cut_words  # noqa: PLC0415

    if isinstance(v, dict):
        v = v.get("text")
    return cut_words(board._clean(v, 1 << 20), cap) if isinstance(v, str) else ""


def _as_list(raw: object) -> list:
    if isinstance(raw, (str, dict)):
        return [raw]
    return raw if isinstance(raw, list) else []


def done_entries(payload: dict, over: dict | None = None) -> list[dict]:
    """done-Einträge eines operator.status (Schnittstelle 4): Strings und {text, proof?, card?}
    gemischt; ein String ist {text}. Text gesäubert, über ITEM_MAX sichtbar gekürzt ("…"), höchstens
    LIST_MAX (Paket- und Flutdeckel); was darüber liegt, zählt `over["done"]`."""
    raw = _as_list(payload.get("done"))
    if over is not None and len(raw) > board.LIST_MAX:
        over["done"] = len(raw) - board.LIST_MAX
    out = []
    for x in raw[:board.LIST_MAX]:
        text = _line_text(x)
        if not text:
            continue
        e: dict = {"text": text}
        if isinstance(x, dict):
            if isinstance(x.get("proof"), str) and x["proof"].strip():
                e["proof"] = x["proof"].strip()
            if _int(x.get("card")) is not None:
                e["card"] = x["card"]
        out.append(e)
    return out


def board_lines(payload: dict, over: dict | None = None) -> list[tuple[str, dict]]:
    """(Abschnitt, Zeile) eines operator.status in der Reihenfolge open, doing, done.

    Nicht über board.normalize_board: dessen Zeichenbudget (board_budget, 2000) schützt Deltas
    Instruktionen und warf hier früher still offene Punkte weg, die so nie Karten wurden (Audit
    "Stille Caps" 10.11.). Fürs Kanban gelten nur LIST_MAX je Liste (Deckel, sichtbar über `over`
    {open|done: Anzahl darüber}) und ITEM_MAX/DOING_MAX je Zeile (gekürzt mit "…")."""
    raw_open = _as_list(payload.get("open"))
    if over is not None and len(raw_open) > board.LIST_MAX:
        over["open"] = len(raw_open) - board.LIST_MAX
    lines: list[tuple[str, dict]] = [("open", {"text": t}) for t in
                                     (_line_text(x) for x in raw_open[:board.LIST_MAX]) if t]
    doing = _line_text(payload.get("doing", payload.get("text", "")), board.DOING_MAX)
    if doing and doing.lower().rstrip(".!") not in board._DONE_WORDS:
        lines.append(("doing", {"text": doing}))
    lines += [("done", e) for e in done_entries(payload, over)]
    return lines


class KanbanLive:
    """Kanban-Spiegel eines Calls. `room` = rtc.Room (Tests: Attrappe), `hub` = decisions.Hub,
    `account()` = Konto des Raums oder None (Raum ohne Konto spiegelt nichts)."""

    def __init__(self, room: Any, hub: Any, *, account: Callable[[], str | None],
                 is_human: Callable[[Any], bool], is_operator: Callable[[Any], bool],
                 agent_label: Callable[[Any], str], store: Any = ks,
                 clock: Callable[[], float] = time.time) -> None:
        self.room = room
        self.hub = hub
        self.account = account
        self._is_human = is_human
        self._is_operator = is_operator
        self._agent_label = agent_label
        self.store = store
        self.clock = clock
        self._lock = asyncio.Lock()
        self._tasks: set[asyncio.Task] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._bound: str | None = None
        self._unsub: Callable[[], None] | None = None
        # (Identität, sub) -> (Inhalt, letzte Änderung, Paket): nur Änderungen spiegeln, nach der
        # Bindung einmal nachziehen; liegt nur im Speicher (Board-Texte, keine Gesprächsinhalte)
        self._boards: dict[tuple[str, str], tuple[str, float, dict]] = {}
        self._helpers: dict[str, tuple[str, str]] = {}    # Helfer-Schlüssel -> (Identität, sub)
        self._sent: set[int] = set()                      # operator.task je Verlaufszeile höchstens einmal
        self._waiting: dict[str, list[dict]] = {}         # Zuständiger nicht im Raum: nachschicken
        self._restoring = False
        # Identität -> Merkmal "eigener Agent" (10d), gemerkt beim Join bzw. Paket, damit
        # Antworten auf Fragen eines gegangenen Agenten richtig eingeordnet werden
        self._owner_ids: dict[str, tuple[str, bool]] = {}   # Identität -> (Konto, Merkmal)
        # Session-Ziel (Neue Oberfläche, goals.py): (Identität, sub) -> Ziel-Nr des letzten status mit `goal`;
        # neue Zeilen, Fragen und Karten dieser Session erben es. Nur im Speicher.
        self._sgoal: dict[tuple[str, str], int] = {}
        # Identität -> schon gesehene Feed-Zeilen (Reihenfolge = Alter, begrenzt auf helpers.SEEN_MAX)
        self._act_seen: dict[str, dict[str, None]] = {}
        # Leitsterne (goals.for_room) dieses Calls: zuletzt verteilter Stand; Worker hängt den Delta-Block daran
        self._leit: list[dict] | None = None
        self.on_leitsterne: Callable[[list[dict]], Any] | None = None
        # Aussortiertes je Grund (Audit "Stille Caps" 10.11.): "skipped:<reason>", "over_list",
        # "activity:<reason>"; jede Zählung steht zusätzlich als Log-Zeile (ohne Text) im Worker-Log
        self.skipped: dict[str, int] = {}

    # ---- Hilfen ------------------------------------------------------------ #
    @property
    def room_name(self) -> str:
        return str(getattr(self.room, "name", "") or "")

    def _peers(self) -> dict:
        rp = getattr(self.room, "remote_participants", None)
        return rp if rp is not None else {}

    def _spawn(self, aw: Awaitable[Any]) -> None:
        with contextlib.suppress(RuntimeError):
            t = asyncio.get_running_loop().create_task(aw)
            self._tasks.add(t)
            t.add_done_callback(self._tasks.discard)

    async def _run(self, fn: Callable[..., Any], *a: Any, **kw: Any) -> Any:
        """Store-Aufruf seriell im Thread (asyncio.Lock ist FIFO: Reihenfolge der Haken bleibt)."""
        async with self._lock:
            return await asyncio.to_thread(fn, *a, **kw)

    def _later(self, fn: Callable[..., Any], *a: Any, what: str = "", **kw: Any) -> None:
        async def go() -> None:
            try:
                await self._run(fn, *a, **kw)
            except ks.KanbanError as e:
                logger.info("[kanban] %s code=%d %s", what, e.code, e.error)
            except Exception as e:  # noqa: BLE001  nie den Call stören
                logger.warning("[kanban] %s: %s", what, type(e).__name__)
        self._spawn(go())

    async def drain(self) -> None:
        """Wartende Store-Aufrufe abschließen (Call-Ende, Drain): die Karten liegen dann im Konto."""
        pending = [t for t in self._tasks if not t.done()]
        if pending:
            await asyncio.wait(pending, timeout=10.0)

    def owner_agent(self, p: Any) -> bool:
        """Eigener Agent des Konto-Inhabers (10d); merkt das Ergebnis je Identität."""
        acc = self.account()
        ok = bool(acc and p is not None and self._is_operator(p) and is_owner_agent(p, acc))
        ident = str(getattr(p, "identity", "") or "")
        if ident and acc:
            self._owner_ids[ident] = (acc, ok)
        return ok

    def owner_ident(self, ident: str | None) -> bool:
        """Wie owner_agent für eine Identität: im Raum nach Attribut, sonst der gemerkte Stand,
        unbekannt = fremd."""
        if not ident:
            return False
        p = self._peers().get(ident)
        if p is not None:
            return self.owner_agent(p)
        acc = self.account()
        cached = self._owner_ids.get(ident)
        return bool(acc and cached is not None and cached[0] == acc and cached[1])

    def agent_actor(self, p: Any, via: str = "cli") -> ks.Actor:
        label = self._agent_label(p)
        return make_actor("agent", decisions.label_key(label), label, via, owner_agent=self.owner_agent(p))

    def helper_actor(self, op: str, sub: str) -> ks.Actor:
        return make_actor("helper", ka.helper_key(sub), sub, "relay", owner_agent=self.owner_ident(op))

    def owners(self, account: str | None = None) -> list[str]:
        """Menschen, die das Konto-Kanban sehen dürfen: NUR mit vom Server signiertem vh.owner=1
        dieses Kontos (Konto-Tag); kein Rückfall "einziger Mensch", nie Rundsendung.
        `account`: anderes Konto als das aktuelle (Kontowechsel: Owner des alten Kontos)."""
        acc = account or self.account()
        out = []
        for p in self._peers().values():
            attrs = dict(getattr(p, "attributes", None) or {})
            ident = getattr(p, "identity", "") or ""
            if ident and self._is_human(p) and voiceauth.is_owner_attr(attrs) and ka.acct_matches(attrs, acc):
                out.append(ident)
        return out

    async def _send(self, topic: str, obj: dict, dest: list[str]) -> bool:
        if not dest:
            return False
        try:
            await self.room.local_participant.publish_data(
                payload=json.dumps(obj, ensure_ascii=False).encode("utf-8"), topic=topic,
                reliable=True, destination_identities=dest)
        except Exception as e:  # noqa: BLE001
            logger.warning("[kanban] publish %s: %s", topic, type(e).__name__)
            return False
        return True

    # ---- Konto ------------------------------------------------------------- #
    def bind(self) -> bool:
        """Konto (neu) gebunden: Abo, Stand nachziehen, Invariante. Idempotent je Konto.
        Auch für dev-1 (#664 kb_bind): beide Bindungen hängen am selben Ereignis (TOPIC_PAYER)."""
        acc = self.account()
        if not acc or acc == self._bound:
            return False
        with contextlib.suppress(RuntimeError):
            self._loop = asyncio.get_running_loop()
        if self._unsub is not None:
            self._unsub()
        old = self._bound
        self._bound = acc
        self._owner_ids.clear()   # Merkmale gelten je Konto (anderes Konto gebunden: neu bestimmen)
        if old and old != acc:
            # Kontowechsel (Gast bindet Wallet): offene Kanban-Fragen des alten Kontos gegenstandslos,
            # Löschung nur an dessen Owner; der neue Inhaber sieht sie nie (Item.account)
            void = getattr(self.hub, "void_other_accounts", None)
            if callable(void):
                try:
                    void(self.owners(old))
                except Exception as e:  # noqa: BLE001
                    logger.warning("[kanban] void old account: %s", type(e).__name__)
        self._unsub = self.store.subscribe(acc, self._on_store_event)
        logger.info("[kanban] bound room=%s", self.room_name)
        self._spawn(self._catch_up(acc))
        self._spawn(self.leitsterne(force=True))
        return True

    def close(self) -> None:
        if self._unsub is not None:
            with contextlib.suppress(Exception):
                self._unsub()
        self._unsub, self._bound = None, None

    async def _catch_up(self, acc: str) -> None:
        """Nach der Bindung: Entscheidungen und Boards, die vorher kamen, einmal einspielen."""
        try:
            for it in list(self.hub.board.ordered()):
                if getattr(it, "kanban", False):
                    continue   # Kanban-Rückfragen kennt der Store schon (link_pending, Invariante)
                if not self.owner_ident(getattr(it, "op", None)):
                    continue   # Frage eines fremden Agenten (10d)
                if await self._run(self.store.get_decision, acc, it.id) is not None:
                    continue   # schon im Konto (Worker-Neustart im laufenden Call)
                d = _item_dict(it)
                await self._run(self._decision_sync, acc, d, "created")
                if it.state == "decided":
                    await self._run(self._decision_sync, acc, d, "decided")
            for (ident, sub), (_c, chg, payload) in list(self._boards.items()):
                await self._run(self._mirror_sync, acc, ident, sub, payload, chg)
        except Exception as e:  # noqa: BLE001
            logger.warning("[kanban] catch_up: %s", type(e).__name__)
        await self.ensure_wartet()
        await self.replay_to(self.owners())

    # ---- Statusboard, Lebenszeichen --------------------------------------- #
    def on_packet(self, topic: str, participant: Any, data: bytes) -> None:
        """Paket eines Agenten im Raum (Worker _on_data, nach board_cache.note)."""
        if participant is None or not self._is_operator(participant):
            return
        if topic not in ("operator.status", "operator.activity", "operator.alive"):
            return
        if not (self.owner_agent(participant) if self.account() else claims_owner_agent(participant)):
            return   # fremder Agent (10d): kein Spiegel, kein Lebenszeichen im Konto
        try:
            obj = json.loads(data)
        except (ValueError, TypeError):
            return
        if not isinstance(obj, dict):
            return
        ident = str(getattr(participant, "identity", "") or "")
        acc = self.account()
        if topic == "operator.alive":
            if obj.get("alive") is True and acc:
                a = self.agent_actor(participant)
                self._later(self.store.seen, acc, a.label, a.label, "agent", self.room_name, what="seen",
                            owner_agent=True)
            return
        sub = board.board_sub(obj) if topic == "operator.status" else None
        if sub is False:
            return
        if topic == "operator.activity":
            if acc:
                a = self.agent_actor(participant)
                self._later(self.store.seen, acc, a.label, a.label, "agent", self.room_name, what="seen",
                            owner_agent=True)
                items = self._activity_items(ident, obj)
                if items:
                    self._later(self._activity_sync, acc, ident, items, participant=participant, what="activity")
            return
        key = (ident, sub or "")
        content = json.dumps({k: obj.get(k) for k in ("doing", "text", "open", "done", "goal")},
                             sort_keys=True, ensure_ascii=False, default=str)
        prev = self._boards.get(key)
        changed = prev is None or prev[0] != content
        chg = self.clock() if changed else prev[1]
        self._boards[key] = (content, chg, obj)
        a = self.helper_actor(ident, sub) if sub else self.agent_actor(participant, "board")
        if sub:
            self._helpers[a.key] = (ident, sub)
        if not acc:
            return
        if not changed:   # Wiederholung (CLI alle 10 Min.): nur Lebenszeichen
            kind = "helper" if sub else "agent"
            self._later(self.store.seen, acc, a.key if sub else a.label, a.label, kind, self.room_name,
                        what="seen", owner_agent=True)
            return
        self._later(self._mirror_sync, acc, ident, sub or "", obj, chg, participant=participant, what="mirror")

    def _activity_items(self, ident: str, payload: dict) -> list[tuple[str, str]]:
        """Neue Zeilen eines operator.activity (jedes Paket trägt die letzten 15 Zeilen, Schnappschüsse
        überlappen) -> [(sub, Text)]: sub = Helfer-Absender einer relay-Zeile, "" = der Agent selbst.
        Erstes Paket einer Identität (Join, Worker-Neustart): nur die neueste Zeile, nie den alten
        Feed nachträglich an die aktuelle Karte. Zeilen ohne Aussage (is_noise_activity) fallen weg."""
        lines = activity_mod.normalize_activity(payload) or []
        seen = self._act_seen.pop(ident, None)      # neu einsortiert: zuletzt aktive Identität zuletzt
        first = seen is None
        if seen is None:
            seen = {}
        self._act_seen[ident] = seen
        while len(self._act_seen) > ACT_IDENTS_MAX:
            self._act_seen.pop(next(iter(self._act_seen)))
        new = [x for x in lines if x not in seen]
        for x in new:
            seen[x] = None
        while len(seen) > helpers_mod.SEEN_MAX:
            seen.pop(next(iter(seen)))
        keep = new[-1:] if first else new[-ks.ACTIVITY_PER_MIN:]   # mehr nimmt der Speicher je Minute nicht
        if len(keep) < len(new):
            # erstes Paket: alter Feed gehört nicht an die aktuelle Karte; sonst Flutdeckel ACTIVITY_PER_MIN
            self._act_skip("first_packet" if first else "per_min", len(new) - len(keep))
        out = []
        noise = 0
        for x in keep:
            rel = helpers_mod.parse_relay(x)
            sub, text = rel if rel else ("", activity_mod.activity_desc(x) or "")
            if text and not activity_mod.is_noise_activity(text):
                out.append((sub, text))
            else:
                noise += 1
        if noise:
            self._act_skip("ohne_aussage", noise)
        return out

    def _act_skip(self, why: str, n: int) -> None:
        """Feed-Zeilen, die nicht an die Karte gehen: Zähler + Log mit Grund und Anzahl, nie der Text."""
        self._count("activity:" + why, n)
        logger.info("[kanban] activity skipped reason=%s n=%d", why, n)

    def _activity_sync(self, acc: str, ident: str, items: list[tuple[str, str]], participant: Any = None) -> dict:
        """Aktivitätszeilen an die Karte in Arbeit der jeweiligen Session (Agent bzw. Helfer über sub).
        Log nur Kartennummer, action und Anzahl, nie den Text."""
        added: dict[int, int] = {}
        trimmed: dict[int, int] = {}
        skipped: dict[str, int] = {}
        for sub, text in items:
            if sub:
                if not self.owner_ident(ident):
                    continue
                a = self.helper_actor(ident, sub)
            else:
                p = participant if participant is not None else self._peers().get(ident)
                if p is None or not self.owner_agent(p):
                    continue
                a = self.agent_actor(p, "board")
            try:
                r = self.store.append_activity(acc, a, text)
            except ks.KanbanError as e:
                logger.info("[kanban] activity code=%d %s", e.code, e.error)
                continue
            res = r.get("result")
            if res == "added":
                added[r["nr"]] = added.get(r["nr"], 0) + 1
                if r.get("trimmed"):
                    trimmed[r["nr"]] = trimmed.get(r["nr"], 0) + int(r["trimmed"])
            elif res in ("throttled", "blank"):
                why = res if res == "throttled" else "blank:" + str(r.get("reason") or "")
                skipped[why] = skipped.get(why, 0) + 1
        for nr, n in added.items():
            logger.info("[kanban] activity nr=%s action=activity n=%d", nr, n)
        for nr, n in trimmed.items():   # Speicherdeckel ks.ACTIVITY_KEEP, sichtbar statt still gelöscht
            self._count("activity:trimmed", n)
            logger.info("[kanban] activity nr=%s trimmed keep=%d n=%d", nr, ks.ACTIVITY_KEEP, n)
        for why, n in skipped.items():
            self._act_skip(why, n)
        return added

    def _mirror_sync(self, acc: str, ident: str, sub: str, payload: dict, changed_at: float,
                     participant: Any = None) -> list[dict]:
        if sub:
            if not self.owner_ident(ident):
                return []
            a = self.helper_actor(ident, sub)
        else:
            p = participant if participant is not None else self._peers().get(ident)
            if p is None or not self.owner_agent(p):
                return []
            a = self.agent_actor(p, "board")
        out = []
        goal, by = self._status_goal(acc, (ident, sub), payload)
        over: dict = {}
        skipped: dict[tuple[str, str], int] = {}
        for section, line in board_lines(payload, over):
            try:
                r = self.store.mirror(acc, a, section, line["text"], proof=line.get("proof"),
                                      card=line.get("card"), changed_at=changed_at, goal=goal, goal_by=by)
            except ks.KanbanError as e:
                logger.info("[kanban] mirror %s code=%d %s", section, e.code, e.error)
                continue
            out.append(r)
            if r.get("result") in ("notice", "blank"):
                k = (section, str(r.get("reason") or r.get("result")))
                skipped[k] = skipped.get(k, 0) + 1
            elif r.get("result") not in ("same", "unassigned"):
                logger.info("[kanban] mirror %s result=%s nr=%s", section, r.get("result"), r.get("nr"))
        # Aussortiertes sichtbar (Produktentscheidung 10.11.): Grund, Abschnitt, Anzahl; nie der Text
        for (section, why), n in skipped.items():
            self._count("skipped:" + why, n)
            logger.info("[kanban] mirror %s skipped reason=%s n=%d", section, why, n)
        for section, n in over.items():
            self._count("over_list", n)
            logger.info("[kanban] mirror %s over_list max=%d n=%d", section, board.LIST_MAX, n)
        return out

    def _count(self, key: str, n: int = 1) -> None:
        """Zähler des Aussortierten je Grund (`skipped`, für /health-artige Abfragen und Tests)."""
        self.skipped[key] = self.skipped.get(key, 0) + n

    # ---- Ziele ------------------------------------------------------------- #
    def _status_goal(self, acc: str, key: tuple[str, str], payload: dict) -> tuple[int | None, str]:
        """Ziel der Zeilen eines status: nennt er `goal` (Nr oder Titel eines Ziels im Konto), gilt es und wird
        das Session-Ziel (Weg agent); `goal` 0 oder leer nimmt es weg; sonst erbt die Session ihr letztes
        (Weg inherit). Ein unbekanntes Ziel ordnet nichts zu und ändert das Session-Ziel nicht."""
        if "goal" in payload:
            try:
                ref = goals.check_ref(payload["goal"])
            except ValueError:
                ref, bad = None, True
            else:
                bad = False
            if not bad:
                if ref is None:
                    self._sgoal.pop(key, None)
                    return None, "agent"
                nr = goals.resolve(acc, ref)
                if nr:
                    self._sgoal[key] = nr
                    return nr, "agent"
        nr = self._sgoal.get(key)
        return (nr, "inherit") if nr else (None, "agent")

    def goal_for(self, op: str, sender: str | None, raw: object, created: bool) -> tuple[int, str] | None:
        """Resolver des Decision Boards (Hub.goal_for): Ziel einer Frage des Agenten `op`. Nur eigene Agenten
        (fremde bekommen nie ein Ziel: owner_ident); `goal` aus dem Aufruf, sonst bei neuen Fragen das
        Session-Ziel. (0, agent) = ausdrücklich kein Ziel. Läuft im Thread."""
        acc = self.account()
        if not acc or not self.owner_ident(op):
            return None
        try:
            ref = goals.check_ref(raw) if raw is not None else None
        except ValueError:
            return None
        if raw is not None and ref is None:
            return 0, "agent"
        if ref is not None:
            nr = goals.resolve(acc, ref)
            if nr:
                return nr, "agent"
        nr = self._sgoal.get((op, sender or "")) if created else None
        return (nr, "inherit") if nr else None

    def _min_numbers(self) -> dict[int, int]:
        """Ziel-Nr -> kleinste Entscheidungsnummer dieses Calls (beantwortete zählen mit, ausgeblendete nicht)."""
        out: dict[int, int] = {}
        board_ = getattr(self.hub, "board", None)
        for it in (board_.ordered() if board_ is not None else []):
            g = getattr(it, "goal", None)
            if g and not getattr(it, "hidden", False) and not getattr(it, "kanban", False):
                out[g] = min(out.get(g, it.number), it.number)
        return out

    async def push_goals(self, acc: str, nr: int | None = None, *, deleted: int | None = None,
                         dest: list[str] | None = None) -> None:
        """delta.goals an die Owner: ein Ziel (upsert), ein gelöschtes (delete) oder alle (reset)."""
        dest = self.owners() if dest is None else dest
        if not dest:
            return
        if deleted is not None:
            await self._send(TOPIC_GOALS, goals.package_delete(deleted), dest)
            return
        rows = await self._run(goals.list_goals, acc)
        mn = self._min_numbers()
        if nr is not None:
            row = next((g for g in rows if g["nr"] == nr), None)
            if row is not None:
                await self._send(TOPIC_GOALS, goals.package_upsert(row, mn.get(nr)), dest)
            return
        full = goals.package_reset(rows, mn)
        if len(json.dumps(full, ensure_ascii=False).encode("utf-8")) <= PACKET_MAX:
            await self._send(TOPIC_GOALS, full, dest)
            return
        await self._send(TOPIC_GOALS, {"op": "reset", "goals": []}, dest)   # wie delta.kanban: je Ziel ein Paket
        for g in goals.order_goals(rows, mn):
            await self._send(TOPIC_GOALS, goals.package_upsert(g, mn.get(g["nr"])), dest)

    def on_goals_packet(self, p: Any, data: bytes) -> None:
        """delta.goals vom Browser: nur Menschen mit signiertem vh.owner=1 dieses Kontos (der Inhaber);
        Gäste und Agenten werden still verworfen, nie eine Antwort an sie."""
        ident = str(getattr(p, "identity", "") or "")
        if not ident or not self.account() or ident not in self.owners():
            return
        try:
            obj = json.loads(data)
        except (ValueError, TypeError):
            return
        if isinstance(obj, dict) and obj.get("op") in GOAL_CMDS:
            self._spawn(self._goal_cmd(ident, str(getattr(p, "name", "") or ""), obj))

    async def _goal_cmd(self, ident: str, label: str, obj: dict) -> None:
        acc = self.account()
        if not acc:
            return
        op = obj["op"]
        a = ks.Actor("owner", "owner", label or "owner", "click")
        ack: dict = {"op": "ack", "cmd": op, "ok": True}
        if isinstance(obj.get("req"), (str, int)) and not isinstance(obj.get("req"), bool):
            ack["req"] = obj["req"]
        try:
            if op == "create":
                r = await self._run(goals.create_goal, acc, obj.get("title"), actor=a,
                                    done_when=obj.get("done_when"), project=obj.get("project"))
                ack.update(nr=r["goal"]["nr"], result=r["result"])
                await self.push_goals(acc, r["goal"]["nr"])
            elif op == "update":
                nr = _int(obj.get("nr"))
                await self._run(goals.update_goal, acc, nr, {k: obj[k] for k in goals.FIELDS if k in obj}, actor=a)
                await self.push_goals(acc, nr)
            elif op == "delete":
                nr = _int(obj.get("nr"))
                gone = await self._run(goals.delete_goal, acc, nr, actor=a)
                await self.push_goals(acc, deleted=nr)
                for cnr in gone["cards"]:
                    await self._push_card(acc, cnr)
                drop = getattr(self.hub, "drop_goal", None)
                if callable(drop):
                    await drop(nr)
            else:
                kind, ref, goal = obj.get("kind"), obj.get("ref"), obj.get("goal")
                goal = _int(goal) if goal is not None else None
                on_board = False
                if kind == "decision":   # Frage dieses Calls: das Board ändert sie sofort (Seite bekommt upsert)
                    on_board = await self.hub.assign_goal(str(ref), goal, "owner")
                try:
                    r = await self._run(goals.assign, acc, str(kind), ref, goal, actor=a)
                except ks.KanbanError as e:
                    if not (on_board and e.error == "unknown_decision"):   # fremde Frage: nur auf dem Board
                        raise
                    r = {"changed": True, "ref": ref}
                ack.update(changed=r["changed"])
                if kind == "card":
                    await self._push_card(acc, r["ref"])
            self._spawn(self.leitsterne())
        except ks.KanbanError as e:
            ack.update(ok=False, code=e.code, error=e.error)
            logger.info("[kanban] goals %s code=%d %s", op, e.code, e.error)
        except Exception as e:  # noqa: BLE001  nie den Call stören
            ack.update(ok=False, code=500, error="internal")
            logger.warning("[kanban] goals %s: %s", op, type(e).__name__)
        await self._send(TOPIC_GOALS, ack, [ident])

    # ---- Leitsterne (goals.for_room) --------------------------------------- #
    def leitsterne_rows(self) -> list[dict]:
        """Zuletzt verteilter Stand (Delta-Block), ohne Datenbank im Event-Loop."""
        return list(self._leit or [])

    def _guests(self) -> list[str]:
        owners = set(self.owners())
        return [str(p.identity) for p in self._peers().values()
                if getattr(p, "identity", None) and self._is_human(p) and p.identity not in owners]

    async def _send_leit(self, rows: list[dict], dest: list[str] | None = None) -> None:
        """Owner bekommen Titel und Fertig-Kriterium, Gäste nur die Titel (nie Rundsendung mit Inhalt)."""
        owners = self.owners()
        guests = self._guests()
        if dest is not None:
            owners = [d for d in dest if d in owners]
            guests = [d for d in dest if d in guests]
        await self._send(TOPIC_LEIT, {"goals": [dict(g) for g in rows]}, owners)
        await self._send(TOPIC_LEIT, {"goals": goals.titles_only(rows)}, guests)

    async def leitsterne(self, *, force: bool = False, dest: list[str] | None = None) -> list[dict]:
        """Leitsterne neu lesen; bei Änderung (oder force) an die Menschen, Ping an alle (Agenten lesen selbst
        nach, eigene Agenten bekommen sie, fremde nicht) und Delta-Block neu (on_leitsterne).
        `dest`: nur diesen Menschen den Stand schicken (Beitritt)."""
        acc = self.account()
        if not acc:
            return []
        try:
            rows = await self._run(goals.for_room, acc, self.room_name)
        except Exception as e:  # noqa: BLE001
            logger.warning("[kanban] leitsterne: %s", type(e).__name__)
            return self.leitsterne_rows()
        if dest is not None and rows:
            await self._send_leit(rows, dest)
        changed = rows != self._leit
        if not changed and not force:
            return rows
        self._leit = rows
        if changed or dest is None:
            await self._send_leit(rows)
        await self._ping()
        cb = self.on_leitsterne
        if callable(cb):
            try:
                res = cb(rows)
                if asyncio.iscoroutine(res):
                    await res
            except Exception as e:  # noqa: BLE001
                logger.warning("[kanban] leitsterne hook: %s", type(e).__name__)
        logger.info("[kanban] leitsterne n=%d", len(rows))
        return rows

    async def _ping(self) -> None:
        try:
            await self.room.local_participant.publish_data(
                payload=json.dumps({"v": 1}).encode("utf-8"), topic=TOPIC_GOALS_PING, reliable=True)
        except Exception as e:  # noqa: BLE001
            logger.warning("[kanban] goals ping: %s", type(e).__name__)

    def on_goals_ping(self, p: Any) -> None:
        """vh.goals vom Server (HTTP: PATCH pinned, PUT /api/bridge/goals) bzw. einem Teilnehmer: nur neu lesen
        (kein Inhalt im Paket, also auch nichts zu fälschen)."""
        self._spawn(self.leitsterne())

    def on_goal_packet(self, p: Any, data: bytes) -> None:
        """operator.goal eines Agenten: Leitstern vorschlagen bzw. erreicht/verworfen vorschlagen. Nur eigene
        Agenten des Inhabers (10d); fremde bekommen not_owner_agent und nichts entsteht."""
        ident = str(getattr(p, "identity", "") or "")
        try:
            obj = json.loads(data)
        except (ValueError, TypeError):
            return
        if not ident or not isinstance(obj, dict) or obj.get("op") not in ("propose", "close"):
            return
        self._spawn(self._goal_op(p, ident, obj))

    async def _goal_op(self, p: Any, ident: str, obj: dict) -> None:
        ack: dict = {"op": obj["op"], "ok": False}
        if isinstance(obj.get("req"), (str, int)) and not isinstance(obj.get("req"), bool):
            ack["req"] = obj["req"]
        if not self.account() or not self.owner_agent(p):
            ack["error"] = "not_owner_agent"
            logger.info("[kanban] goal %s skip=not_owner_agent", obj["op"])
        else:
            a = self.agent_actor(p)
            if obj["op"] == "propose":
                r = await self.propose_goal(a, title=obj.get("title"), done_when=obj.get("done_when"))
            elif _int(obj.get("nr")) is None:
                r = {"ok": False, "code": 422, "error": "invalid_value"}
            else:
                r = await self.propose_goal(a, nr=_int(obj.get("nr")), state=obj.get("state"))
            ack.update({k: v for k, v in r.items() if k in ("ok", "number", "error", "code")})
        await self._send(TOPIC_GOAL_STATUS, ack, [ident])

    async def propose_goal(self, actor: ks.Actor, *, title: object = None, done_when: object = None,
                           nr: object = None, state: object = None) -> dict:
        """Vorschlag (Agent bzw. Delta) -> decide-Karte nur per Klick (Hub.create_kanban click_only) ->
        {ok, number, sentence} bzw. {ok: False, code, error}. Wirkung erst mit dem Klick des Inhabers."""
        acc = self.account()
        create = getattr(self.hub, "create_kanban", None)
        if not acc or not callable(create):
            return {"ok": False, "code": 404, "error": "no_account"}
        try:
            res = await self._run(goals.propose, acc, self.room_name, actor=actor, title=title, done_when=done_when,
                                  nr=nr, state=state, en=call_lang.is_en())
        except ks.KanbanError as e:
            logger.info("[kanban] goal propose code=%d %s", e.code, e.error)
            return {"ok": False, "code": e.code, "error": e.error}
        ask = res["ask"]
        it = create(ask["question"], ask["options"], ask.get("context"), click_only=True)
        if it is None:
            return {"ok": False, "code": 503, "error": "no_board"}
        try:
            linked = await self._run(self.store.link_pending, acc, res["pending_id"], it.id, number=it.number,
                                     room=self.room_name)
        except ks.KanbanError as e:
            logger.info("[kanban] goal link code=%d %s", e.code, e.error)
            return {"ok": False, "code": e.code, "error": e.error}
        return {"ok": True, "number": it.number, "sentence": linked.get("sentence") or ""}

    # ---- Entscheidungen ---------------------------------------------------- #
    def on_decision(self, it: Any, change: str, origin: dict | None = None) -> None:
        """decisions.Hub.on_kanban_mirror: created | decided | revoked | void | expired.
        `origin` (nur der Hub, bei decided: owner/click bzw. delta_voice/voice) geht unverändert an den Store."""
        acc = self.account()
        if not acc:
            return
        d = _item_dict(it)
        if change == "decided" and self._is_ask(d):
            # Rückfrage des Kanbans (ask_*): dev-1 löst über Hub.on_kanban -> resolve_pending auf;
            # nur die vom Spiegel nachgepflegten Fragen (Invariante) gehen hier an die Karte
            self._later(self._kanban_answer_sync, acc, d, origin, what="decision")
            return
        if change == "created":
            if not self.owner_ident(d.get("op")):
                logger.info("[kanban] decision created n=%s skip=not_owner_agent", d.get("number"))
                return
            self._later(self._decision_sync, acc, d, change, what="decision")
            return
        # Antwort, Widerruf, VOID, Verfall: nur Fragen, die als eigene ins Konto kamen
        self._later(self._decision_change_sync, acc, d, change, self.owner_ident(d.get("op")), origin,
                    what="decision")

    def _who_key(self, d: dict) -> str:
        if d.get("sender"):
            return ka.helper_key(d["sender"])
        return decisions.label_key(d.get("agent"))

    def _decision_sync(self, acc: str, d: dict, change: str, owner_agent: bool = True,
                       origin: dict | None = None) -> list[dict]:
        """Nur für Fragen eigener Agenten bzw. Kanban-Rückfragen aufgerufen (10d: der Aufrufer
        hat geprüft, der Store prüft `owner_agent` noch einmal)."""
        evs = self.store.on_decision(acc, self.room_name, d, change, who_key=self._who_key(d),
                                     owner_agent=owner_agent, kanban_ask=self._is_ask(d), origin=origin)
        logger.info("[kanban] decision %s n=%s events=%d", change, d.get("number"), len(evs or []))
        return evs

    @staticmethod
    def _is_ask(d: dict) -> bool:
        """Kanban-Rückfrage: allein `Item.kanban` (#664), das nur Board.create_kanban serverseitig
        setzt, nie ein Paket; op/sender zählen nicht (die Identität "kanban" ist zusätzlich reserviert)."""
        return bool(d.get("kanban"))

    def _decision_change_sync(self, acc: str, d: dict, change: str, owner: bool,
                              origin: dict | None = None) -> list[dict]:
        if not owner and self.store.get_decision(acc, d.get("id") or "") is None:
            return []    # fremde Frage (10d): nie gespiegelt, also auch keine Antwort
        return self._decision_sync(acc, d, change, origin=origin)

    def _kanban_answer_sync(self, acc: str, d: dict, origin: dict | None = None) -> list[dict]:
        row = self.store.get_decision(acc, d.get("id") or "")
        if row is None or row.get("kanban_kind"):
            return []        # unbekannt bzw. echte Rückfrage (resolve_pending, dev-1)
        return self._decision_sync(acc, d, "decided", origin=origin)

    # ---- Invariante "wartet braucht offene Entscheidung" ------------------- #
    async def ensure_wartet(self) -> int:
        """Karten in `wartet` (nicht verworfen, nicht abgehakt), deren offene Entscheidung nicht auf
        dem Board dieses Calls liegt (Call-Ende, neuer Call, Worker ohne Stand): Frage über
        Board.create_kanban neu stellen, alte offene Links gegenstandslos, neue ID verlinken.
        -> Anzahl neu gestellter Fragen."""
        acc = self.account()
        create = getattr(self.hub, "create_kanban", None)
        if not acc or not callable(create) or self._restoring:
            return 0
        self._restoring = True
        n = 0
        try:
            cards = await self._run(self.store.list_cards, acc, ks.Actor("owner", "owner", "", "api"), "all")
            live = {i.id for i in self.hub.board.items.values() if i.state == "open"}
            for c in cards:
                if c["state"] != "wartet" or "verworfen" in c["marks"] or c.get("closed"):
                    continue
                refs = [r for r in c.get("decisions") or [] if r.get("card_type", "decision") == "decision"]
                opened = [r for r in refs if r.get("state") == "open"]
                if any(r["id"] in live for r in opened):
                    continue
                src = opened[-1] if opened else (refs[-1] if refs else None)
                full = await self._run(self.store.get_decision, acc, src["id"]) if src else None
                question = (full or {}).get("question") or (src or {}).get("question") or c["title"]
                options = list((full or {}).get("options") or [])
                context = (full or {}).get("context")
                it = create(question, options, context)
                if it is None:
                    logger.info("[kanban] wartet restore nr=%d refused", c["nr"])
                    continue
                for r in opened:   # Systemweg: die alte Frage lag schon im Konto (eigener Agent)
                    await self._run(self.store.on_decision, acc, self.room_name, {"id": r["id"]}, "void",
                                    owner_agent=True)
                await self._run(self._link_sync, acc, c["nr"], _item_dict(it))
                n += 1
                logger.info("[kanban] wartet restore nr=%d n=%d", c["nr"], it.number)
        except Exception as e:  # noqa: BLE001
            logger.warning("[kanban] ensure_wartet: %s", type(e).__name__)
        finally:
            self._restoring = False
        return n

    def _link_sync(self, acc: str, nr: int, d: dict) -> None:
        if not callable(getattr(self.hub, "on_kanban_decision", None)):
            # Zeile im Konto (Absender Kanban); mit #664 meldet Hub.create_kanban das schon selbst
            self.store.on_decision(acc, self.room_name, d, "created", kanban_ask=True)
        self.store.transition(acc, nr, {"type": "link_decision", "decision_id": d["id"],
                                        "number": d["number"]}, ks.Actor("system"), room=self.room_name)

    # ---- Teilnehmer -------------------------------------------------------- #
    def on_join(self, p: Any) -> None:
        acc = self.account()
        if self._is_operator(p):
            if not self.owner_agent(p) or not acc:
                return   # fremder Agent (10d): weder Lebenszeichen noch Ereignisse
            a = self.agent_actor(p)
            active = [self._agent_label(x) for x in self._peers().values() if self.owner_agent(x)]

            async def go() -> None:
                try:
                    await self._run(self.store.seen, acc, a.label, a.label, "agent", self.room_name,
                                    owner_agent=True)
                    await self._run(self.store.orphan_check, acc, active=active)
                except Exception as e:  # noqa: BLE001
                    logger.warning("[kanban] join: %s", type(e).__name__)
                await self.ensure_wartet()
                await self._flush_waiting()
            self._spawn(go())
            return
        if self._is_human(p) and acc and getattr(p, "identity", None) in self.owners():
            self._spawn(self.replay_to([p.identity]))
        if self._is_human(p) and acc and getattr(p, "identity", None):
            self._spawn(self.leitsterne(dest=[p.identity]))

    def on_leave(self, p: Any) -> None:
        """Agent geht: letzter Zeitpunkt zählt als Lebenszeichen (verwaist erst nach stale_s())."""
        self._act_seen.pop(str(getattr(p, "identity", "") or ""), None)
        acc = self.account()
        if not acc or p is None or not self.owner_agent(p):
            return
        a = self.agent_actor(p)
        self._later(self.store.seen, acc, a.label, a.label, "agent", self.room_name, what="leave",
                    owner_agent=True)

    # ---- Browser: delta.kanban -------------------------------------------- #
    async def replay_to(self, dest: list[str]) -> int:
        acc = self.account()
        if not acc or not dest:
            return 0
        try:
            cards = await self._run(self.store.list_cards, acc, ks.Actor("owner", "owner", "", "api"), "all")
        except Exception as e:  # noqa: BLE001
            logger.warning("[kanban] replay: %s", type(e).__name__)
            return 0
        # reset ohne Karten, dann je Karte ein Paket (Grenze PACKET_MAX gilt je Paket, nicht je Konto)
        await self.push_goals(acc, dest=dest)
        await self._send(TOPIC_KANBAN, {"op": "reset", "cards": [], "states": self._states()}, dest)
        for card in cards:
            await self._send(TOPIC_KANBAN, {"op": "upsert", "card": await self._browser_card(acc, card)}, dest)
        return len(cards)

    async def _browser_card(self, acc: str, card: dict) -> dict:
        """Karte fürs Panel (K4): plus Verlauf `history` (wer hat wann was gemeldet), älteste Zeilen
        fallen nur weg, wenn das Paket sonst über PACKET_MAX käme (`history_more` = Anzahl)."""
        try:
            evs = await self._run(self.store.events, acc, int(card["nr"]))
        except Exception as e:  # noqa: BLE001
            logger.warning("[kanban] history: %s", type(e).__name__)
            evs = []
        hist = [{"at": e.get("at"), "by": e.get("actor_label") or e.get("actor_key") or "", "kind": e.get("actor_kind") or "",
                 "action": e.get("action") or "", "from": e.get("from_state"), "to": e.get("to_state"),
                 "note": e.get("note") or ""} for e in evs]
        out = dict(card, history=hist, history_more=0)
        size = lambda: len(json.dumps({"op": "upsert", "card": out}, ensure_ascii=False).encode("utf-8"))  # noqa: E731
        while out["history"] and size() > PACKET_MAX:
            cut = max(1, len(out["history"]) // 4)
            out["history"] = out["history"][cut:]
            out["history_more"] += cut
        return out

    def _states(self) -> list[dict]:
        en = call_lang.is_en()
        try:
            rows = self.store.states()
        except Exception:  # noqa: BLE001
            return []
        return [{"key": s["key"], "label": s["label_en"] if en else s["label"], "group": s["group"]}
                for s in rows]

    async def _push_card(self, acc: str, nr: int) -> dict | None:
        try:
            card = await self._run(self.store.get_card, acc, nr)
        except ks.KanbanError as e:
            if e.code == 404:
                await self._send(TOPIC_KANBAN, {"op": "delete", "nr": nr}, self.owners())
            return None
        dest = self.owners()
        if dest:
            await self._send(TOPIC_KANBAN, {"op": "upsert", "card": await self._browser_card(acc, card)}, dest)
        return card

    # ---- Store-Ereignisse -------------------------------------------------- #
    def _on_store_event(self, ev: dict) -> None:
        """subscribe-Hörer: läuft im Thread des Schreibers; zurück in den Event-Loop."""
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        loop.call_soon_threadsafe(self._spawn, self._handle_event(dict(ev)))

    async def _handle_event(self, ev: dict) -> None:
        acc, nr = ev.get("account"), ev.get("nr")
        if not acc or acc != self._bound or not isinstance(nr, int):
            return
        card = await self._push_card(acc, nr)
        if card is None:
            return
        if ev.get("void_decision"):
            self._void_live(str(ev["void_decision"]))
        if ev.get("task_event"):
            key = ((card.get("picked") or {}).get("by_key") or (card.get("assignee") or {}).get("key") or "")
            kind = "helper" if key in self._helpers else "agent"
            rcpt = make_actor(kind, key, key, "cli", owner_agent=True)   # Ziel prüft _targets (10d)
            try:
                ok = await self._run(self.store.task_events_for, acc, rcpt, [ev])
            except Exception as e:  # noqa: BLE001
                logger.warning("[kanban] task filter: %s", type(e).__name__)
                return
            if ok:
                await self._deliver(self.task_event(ev, card), card, ev)

    def _void_live(self, did: str) -> None:
        fn = getattr(self.hub, "void_item", None)
        if callable(fn):
            with contextlib.suppress(Exception):
                fn(did)

    @staticmethod
    def task_event(ev: dict, card: dict) -> dict:
        """operator.task (Schnittstelle 6) aus einer Verlaufszeile."""
        by = ev.get("actor_label") or ("Inhaber" if ev.get("actor_kind") in ks.OWNER_KINDS else "System")
        out: dict = {"type": "task", "event": ev["task_event"], "nr": card["nr"], "title": card["title"],
                     "state": card["state"], "by": by}
        if ev.get("origin"):
            out["origin"] = ev["origin"]
        if ev.get("decision"):
            out["decision"] = ev["decision"]
        if ev.get("reply"):
            out["reply"] = ev["reply"]
        out["text"] = f"task #{card['nr']} {ev['task_event']} by {by}"   # eine Zeile für die CLI
        return out

    def _targets(self, key: str) -> tuple[list[str], str | None]:
        """Identitäten im Raum für einen Zuständigen-Schlüssel; Helfer: (Identität, sub)."""
        if key in self._helpers:
            ident, sub = self._helpers[key]
            ok = ident in self._peers() and self.owner_ident(ident)
            return ([ident] if ok else []), sub
        return [i for i, p in self._peers().items()
                if self.owner_agent(p) and decisions.label_key(self._agent_label(p)) == key], None

    async def _deliver(self, payload: dict, card: dict, ev: dict) -> None:
        eid = ev.get("id")
        if isinstance(eid, int) and eid in self._sent:
            return
        key = ((card.get("picked") or {}).get("by_key") or (card.get("assignee") or {}).get("key") or "")
        if not key:
            return
        dest, sub = self._targets(key)
        msg = dict(payload)
        if sub:
            msg.update(type="helper_task", sender=sub)
        if dest and await self._send(TOPIC_TASK, msg, dest):
            if isinstance(eid, int):
                self._sent.add(eid)
            logger.info("[kanban] task event=%s nr=%d", payload["event"], card["nr"])
            return
        self._waiting.setdefault(key, []).append({"msg": msg, "id": eid})

    async def _flush_waiting(self) -> None:
        for key in list(self._waiting):
            dest, _sub = self._targets(key)
            if not dest:
                continue
            for w in self._waiting.pop(key, []):
                if isinstance(w["id"], int) and w["id"] in self._sent:
                    continue
                if await self._send(TOPIC_TASK, w["msg"], dest) and isinstance(w["id"], int):
                    self._sent.add(w["id"])

    # ---- RPC vh.tasks ------------------------------------------------------ #
    def register(self) -> bool:
        lp = getattr(self.room, "local_participant", None)
        reg = getattr(lp, "register_rpc_method", None)
        if not callable(reg):
            return False
        reg(RPC_TASKS, self.rpc)
        return True

    async def rpc(self, data: Any) -> str:
        caller = str(getattr(data, "caller_identity", "") or "")
        try:
            req = json.loads(getattr(data, "payload", "") or "{}")
        except (ValueError, TypeError):
            req = None
        out = await self.handle(caller, req)
        return json.dumps(out, ensure_ascii=False)

    async def handle(self, caller: str, req: object) -> dict:
        """{op, ...} eines Agenten im Raum (Schnittstelle 3). Antwort {ok:true, ...} bzw. Fehler 2."""
        if not isinstance(req, dict) or req.get("op") not in TASK_OPS:
            return _err(400, "bad_request", "op")
        peer = self._peers().get(caller)
        if peer is None:
            # RPC vor participant_connected (wie vh.decide): ohne Wirkung, die CLI fragt neu
            return {"ok": False, "code": 425, "error": "not_ready", "detail": "retry"}
        if not self._is_operator(peer):
            return _err(401, "auth_missing", "agents only")
        acc = self.account()
        if not acc:
            return _err(404, "no_account") if claims_owner_agent(peer) else _err(403, "not_owner_agent", "only the account owner's agents")
        if not self.owner_agent(peer):
            logger.info("[kanban] rpc %s code=403 not_owner_agent", req["op"])
            return _err(403, "not_owner_agent", "only the account owner's agents")
        a = self.agent_actor(peer, "cli")
        op = req["op"]
        try:
            if op == "list":
                scope = req.get("scope") or "mine"
                cards = await self._run(self.store.list_cards, acc, a, scope)
                await self._run(self.store.seen, acc, a.label, a.label, "agent", self.room_name,
                                    owner_agent=True)
                logger.info("[kanban] rpc list scope=%s n=%d", scope, len(cards))
                return {"ok": True, "states": self._states(), "cards": cards}
            nr = _int(req.get("nr"))
            if nr is None:
                return _err(400, "bad_request", "nr")
            ev = {"type": op, **{k: req[k] for k in _FIELDS[op] if k in req}}
            card, evs = await self._run(self.store.transition, acc, nr, ev, a, room=self.room_name)
            logger.info("[kanban] rpc %s nr=%d events=%d", op, nr, len(evs))
            return {"ok": True, "card": card}
        except ks.KanbanError as e:
            logger.info("[kanban] rpc %s code=%d %s", op, e.code, e.error)
            return e.payload()
        except Exception as e:  # noqa: BLE001
            logger.warning("[kanban] rpc %s: %s", op, type(e).__name__)
            return _err(500, "internal")
