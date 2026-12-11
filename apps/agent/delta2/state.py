"""Delta 2: was im Call los ist, als kleiner, ehrlicher Zustand (Produktentscheidung 11.11.: „reiß es ab und bau es von
scratch“). Nur Daten, keine Filter, kein Modell. Der Prompt-Aufbau (prompt.py) liest daraus.

Quellen (CLI-Protokoll, unverändert): Teilnehmer-Attribute (vh.name, vh.role, vh.owner, vh.owner_agent),
operator.status (Board), operator.activity (Feed), operator.say (Ansage eines Agenten), Nutzer-Finals."""

from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..alive import OperatorAlive

ACTIVITY_KEEP = 3        # je Agent die letzten Feed-Zeilen im Prompt (alle Zeilen bleiben im Zustand gezählt)
SAID_KEEP = 6            # letzte Agenten-Ansagen im Prompt
HANDOFF_KEEP = 6         # offene Weitergaben im Prompt (mit Zähler, nie still gekürzt)
TEXT_MAX = 240           # je Zeile im Prompt; längere Zeilen bekommen „…“ (sichtbar, nie still)


def _cut(text: object, n: int = TEXT_MAX) -> str:
    t = " ".join(str(text or "").split())
    return t if len(t) <= n else t[: n - 1].rstrip() + "…"


INTERRUPT_MIN_S = 2.0   # Drossel operator.interrupt (Review #978)
FAQ_STORE = 30   # FAQ-Einträge je Agent im Speicher; Gesamtzahl in Agent.faq_total


@dataclass
class Agent:
    identity: str
    name: str
    owner_agent: bool = False
    doing: str = ""
    open: list[str] = field(default_factory=list)
    done: list[str] = field(default_factory=list)
    board_at: float | None = None
    activity: deque = field(default_factory=lambda: deque(maxlen=50))
    activity_total: int = 0
    alive: OperatorAlive | None = None   # Lebenszeichen operator.alive (Abgleich #971)
    context: str = ""      # Hintergrund zum doing (meta.doing.context, CLI status --context)
    faq: list = field(default_factory=list)       # [(frage, antwort)] aus meta (CLI status --faq)
    helpers: dict = field(default_factory=dict)   # sub -> {doing, open, done} Helfer-Boards (board.board_sub)
    faq_total: int = 0     # alle gültigen FAQ-Einträge vor der Kappung FAQ_STORE (sichtbar gezählt, Review #979)


@dataclass
class Human:
    identity: str
    name: str
    owner: bool = False


SESSIONS_STORE = 200   # Sessions im Call, darüber nur gezählt (Lageblock nennt die Anzahl)


class CallState:
    def __init__(self, clock=time.time) -> None:  # noqa: ANN001
        self.clock = clock
        self.agents: dict[str, Agent] = {}
        self.humans: dict[str, Human] = {}
        self.said: deque = deque(maxlen=50)      # (Zeit, Agent-Name, Text) gesprochene Agenten-Ansagen
        self.cards: list[dict] = []              # offene Entscheidungen/Karten: {n, question, who, state}
        self.last_user_owner = False             # letzter finaler Nutzer-Satz vom signierten Owner (vh.owner=1)
        self.last_woken: set[str] = set()        # Agenten, die der letzte Nutzer-Satz per Namen geweckt hat
        self.dropped: dict[str, int] = {}        # verworfene Pakete je Grund (sichtbar im Log, nie still)
        # Weitergaben (Befund 12.11. keen-solid-onyx-EBT5: Delta erfand „ein Agent hat eingetragen“): jede bleibt
        # offen, bis der Agent danach selbst etwas meldet (say, Board, Aktivität). [{t, id, name, q, answered_at}]
        self.handoffs: list[dict] = []
        self.notes = None   # deltanotes.Store (Regeln/Fakten eigener Agenten), setzt der Worker
        self.interrupt_at: float | None = None   # letzte angenommene Unterbrechung durch einen eigenen Agenten
        # Mikro/Ton aus, weg (humanstate.state_of über alle Menschen, Seite -> delta.human -> Attribute)
        self.human_state: dict = {"mic_muted": False, "speaker_muted": False, "away": False}
        self.missed: list[str] = []   # Absender von Ansagen, die Delta in der Stille nicht gesprochen hat
        self.cards_hidden = 0   # Kanban-Fragen (audience owner), ausgeblendet solange ein Gast-Mensch zuhört
        self.shown: deque = deque(maxlen=20)   # gezeigte Karten (operator.card): {key, who, title, kind, context}
        self.sessions: list[tuple[str, str]] = []   # Sessions im Call (delta.sessions vom Server): (Name, Thema)
        self.sessions_total = 0                     # gemeldete Anzahl, auch über SESSIONS_STORE hinaus
        self.roster = None   # delta2.roster.Roster (Zuständigkeit je Konto, auch Abwesende), setzt der Worker

    # ---- Teilnehmer ----
    def join(self, identity: str, attrs: dict, *, is_agent: bool, name: str = "") -> None:
        a = dict(attrs or {})
        label = name or a.get("vh.name") or identity
        if is_agent:
            ag = self.agents.get(identity) or Agent(identity=identity, name=label)
            ag.name, ag.owner_agent = label, a.get("vh.owner_agent") == "1"
            self.agents[identity] = ag
        else:
            self.humans[identity] = Human(identity=identity, name=label, owner=a.get("vh.owner") == "1")

    def leave(self, identity: str) -> None:
        # bleibt offen, aber sichtbar: der Agent ist weg, die Frage ist nie angekommen bzw. unbeantwortet
        for h in self.handoffs:
            if h["id"] == identity and h["answered_at"] is None:
                h["left"] = True
        self.agents.pop(identity, None)
        self.humans.pop(identity, None)

    # ---- Weitergaben ----
    def handoff(self, identity: str, name: str, question: str) -> None:
        self.handoffs.append({"t": self.clock(), "id": identity, "name": name, "q": _cut(question),
                              "answered_at": None})
        del self.handoffs[:-50]

    def _reply_from(self, identity: str) -> None:
        """Der Agent meldet sich: seine offenen Weitergaben gelten als beantwortet (Inhalt steht im Lageblock)."""
        now = self.clock()
        for h in self._mine(identity, self._own_name(identity)):
            if now >= h["t"]:
                h["answered_at"] = now

    def _working_from(self, identity: str) -> None:
        """Board/Aktivität nach der Frage: arbeitet daran, die Weitergabe bleibt offen."""
        now = self.clock()
        for h in self._mine(identity, self._own_name(identity)):
            if now >= h["t"]:
                h["working_at"] = now

    def _own_name(self, identity: str) -> str | None:
        """Name nur bei eigenen Agenten: derselbe Agent nach Neu-Beitritt (Fall Team 12.11.). Ein Gast mit gleichem
        vh.name schließt nie eine Weitergabe an den eigenen Agenten."""
        ag = self.agents.get(identity)
        return ag.name if ag is not None and ag.owner_agent else None

    def _mine(self, identity: str, name: str | None) -> list[dict]:
        """Offene Weitergaben an diese Identität; über den Namen nur, wenn die ursprüngliche Identität nicht mehr im
        Raum ist (Neu-Beitritt). Zwei gleichnamige Sessions schließen sich so nicht gegenseitig (Zweitreview #969 B3)."""
        return [h for h in self.handoffs if h["answered_at"] is None and (
            h["id"] == identity or (name and h["name"] == name and h["id"] not in self.agents))]

    def open_handoffs(self) -> list[dict]:
        return [h for h in self.handoffs if h["answered_at"] is None]

    # ---- Pakete der Agenten ----
    def board(self, identity: str, payload: dict, *, reply: bool = True) -> None:
        ag = self.agents.get(identity)
        if ag is None or not isinstance(payload, dict):
            return
        from ..board import board_sub

        sub = board_sub(payload)
        if sub is False:
            self.dropped["bad_sub"] = self.dropped.get("bad_sub", 0) + 1
            return
        if sub and not ag.owner_agent:   # Gast: keine Helfer-Boards im Lageblock (Review #979 B2), gezählt
            self.dropped["guest_helper"] = self.dropped.get("guest_helper", 0) + 1
            return
        if sub:   # Helfer-Board: eigener Platz je sub, Haupt-Board bleibt (Abgleich #971, wie relay._apply_helper_status)
            hb = {"doing": _cut(payload.get("doing")),
                  "open": [_cut(x) for x in (payload.get("open") or []) if str(x).strip()],
                  "done": [_cut(x) for x in (payload.get("done") or []) if str(x).strip()]}
            if any(hb.values()):
                ag.helpers[sub] = hb
            else:
                ag.helpers.pop(sub, None)
            if reply:
                self._working_from(identity)
            return
        # Hintergrund und FAQ nur von eigenen Agenten: als „vorbereitete Antworten“ gibt Delta sie als Tatsache
        # weiter, von einem Gast wäre das Injektion (Review #979 B2, Muster #963 F6). Gäste: doing/open/done.
        self._meta(ag, payload.get("meta") if ag.owner_agent else None)
        if not ag.owner_agent and payload.get("meta"):
            self.dropped["guest_meta"] = self.dropped.get("guest_meta", 0) + 1
        done = [_cut(x) for x in (payload.get("done") or []) if str(x).strip()]
        first = ag.board_at is None   # erstes Board dieser Identität (Neu-Beitritt): alte done-Einträge sind nicht neu
        if reply:
            # Antwort nur ein NEUER done-Eintrag; doing/open allein heißt „arbeitet daran“ (Review #969 F1:
            # Hooks und Auto-Status schicken fast bei jedem Werkzeug-Aufruf ein Board)
            if not first and set(done) - set(ag.done):
                self._reply_from(identity)
            else:
                self._working_from(identity)
        ag.doing = _cut(payload.get("doing"))
        ag.open = [_cut(x) for x in (payload.get("open") or []) if str(x).strip()]
        ag.done = done
        ag.board_at = self.clock()

    @staticmethod
    def _meta(ag: Agent, meta: object) -> None:
        """Hintergrund und FAQ (CLI 0.21.4: meta {doing: {context, faq}, open: [{context, faq}|None]}) für Delta."""
        ag.context, ag.faq, ag.faq_total = "", [], 0
        if not isinstance(meta, dict):
            return
        items = [meta.get("doing")] + (list(meta.get("open") or []) if isinstance(meta.get("open"), list) else [])
        d = meta.get("doing")
        if isinstance(d, dict) and d.get("context"):
            ag.context = _cut(d["context"], 400)
        for it in items:
            if isinstance(it, dict):
                for f in it.get("faq") or []:
                    if isinstance(f, dict) and str(f.get("q") or "").strip() and str(f.get("a") or "").strip():
                        ag.faq.append((_cut(f["q"], 160), _cut(f["a"], 240)))
        ag.faq_total = len(ag.faq)   # Gesamtzahl bleibt sichtbar („dazu N weitere“ im Lageblock zählt ab hier)
        del ag.faq[FAQ_STORE:]

    def activity(self, identity: str, payload: dict) -> None:
        ag = self.agents.get(identity)
        lines = payload.get("lines") if isinstance(payload, dict) else None
        if ag is None or not isinstance(lines, list):
            return
        self._working_from(identity)   # Aktivität ist keine Antwort (Review #969 F1)
        for ln in lines:
            t = _cut(ln)
            if t and (not ag.activity or ag.activity[-1] != t):
                ag.activity.append(t)
                ag.activity_total += 1

    def agent_said(self, identity: str, text: str) -> None:
        self._reply_from(identity)
        ag = self.agents.get(identity)
        self.said.append((self.clock(), ag.name if ag else identity, _cut(text, 400)))

    def alive_packet(self, identity: str, payload: dict) -> None:
        ag = self.agents.get(identity)
        if ag is None or not isinstance(payload, dict):
            return
        from ..alive import OperatorAlive

        if ag.alive is None:
            ag.alive = OperatorAlive()
        ag.alive.on_packet(payload, self.clock())

    def reachable(self, identity: str) -> bool:
        """Erreichbar wie im alten Worker (alive.OperatorAlive): ohne je ein Lebenszeichen (alte CLI) ja, sonst nur
        mit frischem alive:true (höchstens 20 s alt)."""
        ag = self.agents.get(identity)
        if ag is None:
            return False
        return True if ag.alive is None else ag.alive.reachable(True, self.clock())

    def card_shown(self, identity: str, payload: dict) -> dict | None:
        """show-Karte eines Agenten (operator.card). -> neue Karte (für die Ansage) | None (alt, entfernt, ungültig).
        Inhalt wird nie vorgelesen; context (Bild-Text, CLI) nur für Deltas Antworten."""
        if not isinstance(payload, dict) or payload.get("remove") or payload.get("op") in ("rm", "remove", "clear"):
            if isinstance(payload, dict) and payload.get("op") == "clear":
                self.shown.clear()
            elif isinstance(payload, dict) and payload.get("id") is not None:
                key = f"{identity}:{payload['id']}"
                for c in list(self.shown):
                    if c["key"] == key:
                        self.shown.remove(c)
            return None
        cid = payload.get("id") or payload.get("seq")
        if cid is None:
            return None
        key = f"{identity}:{cid}"
        if any(c["key"] == key for c in self.shown):
            return None
        ag = self.agents.get(identity)
        own = bool(ag and ag.owner_agent)
        card = {"key": key, "who": self.name_of(identity), "title": _cut(payload.get("title") or payload.get("name"), 80),
                "kind": str(payload.get("kind") or "text"), "context": _cut(payload.get("context"), 400), "guest": not own}
        self.shown.append(card)
        # angesagt werden nur Karten eigener Agenten: der Titel ginge per session.say raus, ein Gast könnte Delta
        # sonst frei gewählte Worte sprechen lassen (Review #979 B1, Muster #963 F6)
        return card if own else None

    def still_shown(self, card: dict) -> bool:
        """Liegt die Karte noch auf der Seite? (entfernte nicht mehr ansagen, Review #979)"""
        return any(c["key"] == card["key"] for c in self.shown)

    def name_of(self, identity: str) -> str:
        if identity in self.agents:
            return self.agents[identity].name
        if identity in self.humans:
            return self.humans[identity].name
        return identity

    def find_agent(self, to: str, *, owner: bool) -> Agent | None:
        """Agent, den `to` meint (voller Name, Vorname oder Namensteil), nur eigene (owner=True, signiertes
        vh.owner_agent=1) oder nur Gäste (owner=False). -> Agent | None."""
        from ..deltaroute import names_target

        want = (to or "").strip().casefold()
        if not want:
            return None
        # jüngste Session gewinnt (Review #969 F2: alte ein Agent-Session hing noch im Raum, Weitergabe ging ins Leere)
        return next((a for a in reversed(list(self.agents.values())) if a.owner_agent is owner
                     and (a.name.casefold() == want or names_target(to, a.name) or want in a.name.casefold())), None)

    def silent(self) -> bool:
        """Niemand hört zu (Ton aus oder weg): Delta beginnt keine Ansage (humanstate.silent)."""
        from ..humanstate import silent

        return silent(self.human_state)

    def set_human_state(self, state: dict) -> list[str] | None:
        """Neuer Zustand. -> Absender der verpassten Ansagen, wenn die Stille gerade endet (für den einen Rück-Satz),
        sonst None."""
        was = self.silent()
        self.human_state = dict(state)
        if was and not self.silent():
            missed, self.missed = self.missed, []
            return missed
        return None

    def interrupt_ok(self) -> bool:
        """Drossel für operator.interrupt (Review #978): höchstens eine Unterbrechung je INTERRUPT_MIN_S, damit
        ein eigener Agent in einer Schleife Delta nicht jeden Satz abschneidet. Gedrosselte zählen sichtbar in
        dropped["operator.interrupt:gedrosselt"], nie still."""
        now = self.clock()
        if self.interrupt_at is not None and now - self.interrupt_at < INTERRUPT_MIN_S:
            key = "operator.interrupt:gedrosselt"
            self.dropped[key] = self.dropped.get(key, 0) + 1
            return False
        self.interrupt_at = now
        return True

    def owner_name(self) -> str:
        return next((h.name for h in self.humans.values() if h.owner), "")

    def set_sessions(self, rows: object) -> bool:
        """delta.sessions {sessions: [{name, topic}]} vom Server (watch_sessions.publish_in_call): ersetzt die Liste.
        Ungültige Zeilen gezählt, nie still; mehr als SESSIONS_STORE: gezählt, im Lageblock als Anzahl. -> geändert?"""
        if not isinstance(rows, list):
            self.dropped["delta.sessions:bad"] = self.dropped.get("delta.sessions:bad", 0) + 1
            return False
        good = [(" ".join(str(r["name"]).split())[:40], " ".join(str(r.get("topic") or "").split())[:80])
                for r in rows if isinstance(r, dict) and isinstance(r.get("name"), str) and r["name"].strip()]
        bad = len(rows) - len(good)
        if bad:
            self.dropped["delta.sessions:zeile"] = self.dropped.get("delta.sessions:zeile", 0) + bad
        new = good[:SESSIONS_STORE]
        changed = new != self.sessions or len(good) != self.sessions_total
        self.sessions, self.sessions_total = new, len(good)
        return changed
