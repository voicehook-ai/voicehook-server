"""Sicherheitsnetz gegen versteckte Fragen (Produktentscheidung 20.10.2026, freigegeben).

Agenten schreiben Fragen an den Menschen oft in ihr Status-Board oder ihren Aktivitäts-Feed
("soll ich deployen?", "wartet auf deine Freigabe", "waiting for approval") statt sie per
`decide` aufs Decision Board zu legen. Dort sieht sie niemand als Frage, der Agent wartet ewig.

Ablauf im Worker (er sieht jedes operator.status/operator.activity aller Agenten, auch die
Helfer-Boards mit `sub` und die Helfer-Zeilen "relay: Helfer ..."):
1. Vorfilter (deterministisch, kostenlos): nur Meldungen mit Fragezeichen, Fragewort am Anfang
   oder Wartemuster (DE/EN) gehen weiter. Dieselbe Meldung je Agent/Helfer nur einmal
   (Herzschlag-Wiederholungen nie). Hat der Absender schon eine offene Entscheidung, gilt das
   Warten als erledigt (er nutzt decide bereits).
2. Kleinstes Modell (VOICEHOOK_QC_MODEL bzw. VOICEHOOK_QCHECK_MODEL, Default gemini-2.5-flash-lite,
   ohne Denken (Gemini 3: kleinstes Level), harter
   Timeout, Rate-Limit je Call, Call- und Tagesbudget). Nie im Sprechpfad, Fehler: still nichts.
   Das Modell schlägt nur vor ("Kein Modellurteil als Gate"): es entscheidet nie eine Frage,
   es löst nur eine Rückfrage an den Agenten aus.
3. Treffer: Ereignis TOPIC_CHECK {type: question_check, id, quote, text, wait_s, sender?} an den
   meldenden Agenten (Bridge/MCP: `next`, Helfer: relay/next-Inbox, CLI: Ausgabezeile). Er stellt
   die Frage selbst per decide (erledigt) oder bestätigt "keine Frage" (RPC_CHECK bzw. Paket
   TOPIC_CHECK {id, no_question: true}).
4. Keine Reaktion in WAIT_S (90 s): nichts. Aus Status-/Feed-Text entsteht NIE automatisch eine
   Karte (Produktentscheidung 26.10.2026, Karten 19/27/28 unverständlich): worker._build_qnet liefert als
   draft immer None. Karten gibt es nur per explizitem decide mit Frage und context.

Datenschutz: Meldungstexte gehen nur an das Modell (wie Deltas andere LLM-Aufrufe), nie ins
Log; geloggt werden nur Metadaten (Art, Länge, Ergebnis, Zähler).
"""

from __future__ import annotations

import asyncio
import contextlib
import fcntl
import hashlib
import json
import logging
import os
import re
import secrets
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import lang as call_lang
from .decisions import SIMILAR, TOPIC_SIMILAR, similarity, source_key, words

logger = logging.getLogger("voicehook.qcheck")

TOPIC_CHECK = "operator.question_check"   # Worker -> Agent (Ereignis) und Agent -> Worker (Bestätigung)
RPC_CHECK = "vh.question_check"           # Bridge/MCP/Relay -> Worker: {id, no_question: true, sender?}

DEFAULT_MODEL = "gemini-2.5-flash-lite"
WAIT_S = 90.0             # so lange hat der Agent Zeit, bevor der Server einen Entwurf anlegt
TIMEOUT_S = 4.0           # harter Timeout je Modellaufruf
MIN_GAP_S = 3.0           # Rate-Limit: höchstens ein Modellaufruf je MIN_GAP_S und Call
PER_CALL = 40             # Modellaufrufe je Call
PER_DAY = 2000            # Modellaufrufe je Tag (UTC) über alle Calls der Box
TEXT_MAX = 400            # so viel einer Meldung geht ans Modell
QUOTE_MAX = 80            # Zitat im Ereignis an den Agenten
PENDING_PER_SOURCE = 3    # offene Rückfragen je Agent/Helfer
SEEN_MAX = 2000           # geprüfte Meldungen (Dedupe) je Call
# Live-Fund 21.10.2026 (Board voll, 30 offen): Helfer setzen ihr Board mit alten Zeilen neu, leicht
# umformuliert oder unter einem anderen Relay-Label. Geprüft werden nur neue Zeilen: eine Zeile,
# die einer schon geprüften derselben Quelle (Session, nicht Label) zu RECENT_SIMILAR ähnelt,
# geht in RECENT_S nicht noch einmal ans Modell; Feed-Zeilen, die LINE_MAX_AGE_S älter als die
# neueste Zeile desselben Pakets sind, nie.
RECENT_S = 600.0
RECENT_SIMILAR = 0.8
LINE_MAX_AGE_S = 600.0
# Entwurf erst, wenn die Zeile so lange unverändert steht (Board: noch da; Live 21.10. "doppelt
# gefragt"): ein Board im Umbau erzeugt keine Frage. VOICEHOOK_QCHECK_STABLE_S
STABLE_S = 120.0
QUESTION_MAX = 160        # wie decisions.QUESTION_MAX
CONTEXT_MAX = 1500        # wie decisions.CONTEXT_MAX

# ---- Vorfilter (deterministisch, DE/EN) -------------------------------------------------- #
_TS = re.compile(r"^\d{1,2}:\d{2}(?::\d{2})?\s+")
_QWORD = re.compile(
    r"(?:^|[.!:;]\s+)(?:soll|sollen|sollte|darf|dürfen|kann|könnte|magst|möchtest|willst|wollen|"
    r"brauchst|ist\s+das|passt|okay|ok|einverstanden|welche[rsmn]?|was|wie|wann|wo|wer|"
    r"shall|should|may|can|could|would|do\s+you|are\s+you|is\s+(?:it|this|that)|which|what|"
    r"how|when|where|who)\b", re.IGNORECASE)
_WAIT = re.compile(
    r"\b(?:wart\w*\s+(?:auf\s+)?(?:\w+\s+){0,3}(?:freigabe|antwort|entscheidung|okay|ok|bestätigung|"
    r"input|eingabe|rückmeldung|go|zustimmung|dich|inhaber|den\s+menschen|nutzer)|"
    r"brauche?\s+(?:\w+\s+){0,3}(?:ok|okay|freigabe|entscheidung|antwort|bestätigung|zustimmung|input)|"
    r"(?:bitte\s+)?(?:um\s+)?freigabe|freigeben\?|bitte\s+(?:bestätig|entscheid|antwort|freigeb)\w*|"
    r"(?:deine|eure|ihre)\s+(?:entscheidung|freigabe|antwort|bestätigung|zustimmung)|"
    r"(?:entscheidung|freigabe|antwort|bestätigung)\s+(?:nötig|noetig|erforderlich|ausstehend|offen)|"
    r"blockiert\s+(?:durch|bis)|"
    r"waiting\s+(?:for|on)\s+(?:\w+\s+){0,3}(?:approval|answer|decision|confirmation|input|go|ok|"
    r"you|reply|response|review)|"
    r"(?:need|needs|needed)\s+(?:\w+\s+){0,3}(?:approval|decision|confirmation|answer|ok|go-?ahead|input)|"
    r"awaiting\s+\w+|pending\s+(?:approval|decision|confirmation|review)|"
    r"please\s+(?:confirm|approve|decide|advise)|let\s+me\s+know|your\s+(?:call|decision|approval)|"
    r"blocked\s+(?:on|by|until))", re.IGNORECASE)


def line_seconds(line: object) -> int | None:
    """Uhrzeit vorn an einer Feed-Zeile ("HH:MM" oder "HH:MM:SS") in Sekunden, sonst None.
    Nur relativ zu anderen Zeilen desselben Pakets genutzt (gleiche Uhr, Zeitzone egal)."""
    m = re.match(r"^\s*(\d{1,2}):(\d{2})(?::(\d{2}))?\s", str(line or ""))
    if not m:
        return None
    h, mi, se = int(m[1]), int(m[2]), int(m[3] or 0)
    return h * 3600 + mi * 60 + se if h < 24 and mi < 60 and se < 60 else None


def clean(text: object) -> str:
    """Eine Zeile, ohne Zeitstempel vorn ("HH:MM:SS ")."""
    t = " ".join(str(text or "").split())
    return _TS.sub("", t)


# Werkzeugzeilen der CLI ("Bash: curl ...?x=1", "Grep: a?b") und URLs/Code tragen Fragezeichen,
# die keine Frage an den Menschen sind: nie ein Modellaufruf dafür (Review #548)
_TOOL_LINE = re.compile(r"^(?:Read|Edit|Write|MultiEdit|NotebookRead|NotebookEdit|Grep|Glob|LS|Bash"
                        r"|BashOutput|KillShell|WebFetch|WebSearch|TodoWrite|Task|Agent|ToolSearch|Skill"
                        r"|Monitor|mcp__[\w-]+)\s*:")
_NOISE = re.compile(r"\bhttps?://\S+|`[^`]*`")


def prefilter(text: object) -> bool:
    """Klingt die Meldung überhaupt nach Frage/Warten? Nur dann kostet sie einen Modellaufruf."""
    t = clean(text)
    if len(t) < 6 or _TOOL_LINE.match(t):
        return False
    t = _NOISE.sub(" ", t).strip()
    if "?" in t:
        return True
    return bool(_QWORD.match(t) and len(t.split()) >= 3) or bool(_WAIT.search(t))


def quote(text: object, limit: int = QUOTE_MAX) -> str:
    t = clean(text)
    if len(t) <= limit:
        return t
    cut = t[:limit].rsplit(" ", 1)[0] or t[:limit]
    return cut.rstrip(" ,;:.") + " ..."


def question_from(text: object) -> str:
    """Frage für den Entwurf aus der Meldung: alles bis zum ersten Fragezeichen (passt es nicht,
    nur der Fragesatz), ohne Fragezeichen die Meldung; höchstens QUESTION_MAX Zeichen (der Server
    kürzt hier selbst, mit " ...")."""
    t = clean(text)
    head = re.match(r"^.*?\?", t)          # Meldung bis einschließlich zur ersten Frage
    if head and len(head.group(0)) <= QUESTION_MAX:
        return head.group(0).strip()
    m = re.search(r"[^.!?]*\?", t)          # sonst nur der Fragesatz
    q = (m.group(0).strip() if m else t) or t
    return quote(q, QUESTION_MAX - 4) if len(q) > QUESTION_MAX else q


# ---- Modell -------------------------------------------------------------------------------- #
PROMPT = (
    "You check one status message that an AI coding agent showed to the human it works for. "
    "Answer YES if the message contains an open question to the human or says the agent is "
    "waiting for the human (an answer, approval, decision, confirmation or input). Answer NO "
    "if it only reports progress, plans, results, or questions the agent answers itself, or "
    "if it waits for a machine (build, tests, deploy, CI). Reply with exactly one word: YES or NO.\n"
    "Message:\n<<<{text}>>>"
)

Classify = Callable[[str], Awaitable[bool | None]]


def parse_answer(raw: object) -> bool | None:
    t = str(raw or "").strip().upper().lstrip("*\"' ")
    if t.startswith(("YES", "JA")):
        return True
    if t.startswith(("NO", "NEIN")):
        return False
    return None


def env_float(name: str, default: float) -> float:
    try:
        v = float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default
    return v if v >= 0 else default


def enabled() -> bool:
    return os.environ.get("VOICEHOOK_QCHECK", "on").strip().lower() not in ("0", "off", "false", "no")


def model_name() -> str:
    """VOICEHOOK_QC_MODEL, sonst das ältere VOICEHOOK_QCHECK_MODEL, sonst DEFAULT_MODEL."""
    return (os.environ.get("VOICEHOOK_QC_MODEL") or os.environ.get("VOICEHOOK_QCHECK_MODEL")
            or DEFAULT_MODEL).strip()


# Ausgabe-Tokens je Aufruf. Gemini 3 zählt das (minimale) Denken in max_output_tokens: mit 4
# kam bei gemini-3.5-flash-lite (thinking_level minimal) 3 von 3 Mal leerer Text, mit 16 2 von 2
# Mal YES/NO (gemessen 23.10.2026). Gemini 2.5 ohne Denken bleibt bei 4.
MAX_OUT = 4
MAX_OUT_GEMINI3 = 16


def max_output_tokens(model: str) -> int:
    from .llm import is_gemini3

    return MAX_OUT_GEMINI3 if is_gemini3(model) else MAX_OUT


def gemini_classifier(model: str | None = None) -> Classify:
    """Kleinstes Modell über das livekit-Google-Plugin (wie history.gemini_summarizer), ohne
    Denken, höchstens max_output_tokens() Ausgabe-Tokens. -> True/False, None = unklar."""
    from livekit.agents import llm as lk_llm
    from livekit.plugins.google import LLM

    from .llm import thinking_off_kwargs

    name = model or model_name()
    g = LLM(model=name, temperature=0.0, max_output_tokens=max_output_tokens(name),
            **thinking_off_kwargs(name))

    async def run(text: str) -> bool | None:
        ctx = lk_llm.ChatContext.empty()
        ctx.add_message(role="user", content=PROMPT.format(text=text[:TEXT_MAX]))
        out: list[str] = []
        async with g.chat(chat_ctx=ctx) as stream:
            async for chunk in stream:
                if chunk.delta and chunk.delta.content:
                    out.append(chunk.delta.content)
        return parse_answer("".join(out))

    run.llm = g  # type: ignore[attr-defined]
    return run


# ---- Budget -------------------------------------------------------------------------------- #
def ledger_path() -> Path:
    base = os.environ.get("VOICEHOOK_STATE_DIR", "/opt/voicehook/state")
    return Path(base) / "question-check-budget.json"


class DayBudget:
    """Modellaufrufe je Tag (UTC) über alle Calls der Box: JSON-Datei mit Dateisperre (wie
    budget.py). Fail-closed: unlesbar/kaputt -> kein Aufruf."""

    def __init__(self, limit: int, path: Path | None = None,
                 now: Callable[[], float] = time.time) -> None:
        self.limit = limit
        self.path = path
        self.now = now

    def take(self) -> bool:
        if self.limit <= 0:
            return False
        path = self.path or ledger_path()
        key = time.strftime("%Y-%m-%d", time.gmtime(self.now()))
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "a+") as fh:
                fcntl.flock(fh, fcntl.LOCK_EX)
                fh.seek(0)
                raw = fh.read()
                data = json.loads(raw) if raw.strip() else {}
                n = int(data.get(key, 0))
                if n >= self.limit:
                    return False
                data = {key: n + 1}   # nur der laufende Tag bleibt stehen
                fh.seek(0)
                fh.truncate()
                json.dump(data, fh)
                fh.flush()
            return True
        except Exception as e:  # noqa: BLE001
            logger.warning("[qcheck] day budget unreadable: %s", type(e).__name__)
            return False


# ---- Zustand eines Calls ------------------------------------------------------------------- #
@dataclass
class Pending:
    id: str
    op: str
    sender: str | None
    kind: str           # status | activity
    text: str
    agent: str
    created: float      # Monotonuhr
    deadline: float
    state: str = "open"  # open | asked | confirmed | drafted | dropped
    key: str = ""        # Zeile (Net._key): Board-Zeile noch da?
    first: float = 0.0   # Monotonuhr, seit wann die Zeile unverändert steht


@dataclass
class Net:
    """Sicherheitsnetz eines Calls. Alle Abhängigkeiten injiziert (Tests: Fake-Modell, Fake-Uhr).

    send(op, payload) -> bool        Ereignis an den Agenten (Worker: publish_data an op)
    draft(pending) -> Any | None     Entwurf anlegen (Worker: decisions.Hub.create_auto)
    has_open(op, sender) -> bool     hat der Absender schon eine offene Entscheidung?
                                     (Worker: Board.has_open_from, Helfer über Labelwechsel)
    known(op, sender) -> [str]       Fragen der Quelle auf dem Board in jedem Zustand
                                     (Worker: Board.questions_from; Dedupe auch nach Neustart)
    topics(op, sender) -> [str]      echte Fragen der Quelle, offen oder kürzlich beantwortet,
                                     mit Kontext (Worker: Board.topics_from)
    label(op) -> str                 Anzeigename des Agenten
    """

    classify: Classify | None
    send: Callable[[str, dict], Awaitable[bool]]
    draft: Callable[[Pending], Awaitable[Any]]
    has_open: Callable[[str, str | None], bool] = lambda _op, _s: False
    known: Callable[[str, str | None], list[str]] = lambda _op, _s: []
    topics: Callable[[str, str | None], list[str]] = lambda _op, _s: []
    label: Callable[[str], str] = lambda op: op
    clock: Callable[[], float] = time.monotonic
    day: DayBudget | None = None
    wait_s: float = WAIT_S
    stable_s: float = STABLE_S
    first: OrderedDict = field(default_factory=OrderedDict)  # Zeile -> erstmals gesehen (Monotonuhr)
    current: dict[str, dict] = field(default_factory=dict)   # Quelle -> {Zeile: Text} ihres letzten Boards
    timeout_s: float = TIMEOUT_S
    min_gap_s: float = MIN_GAP_S
    per_call: int = PER_CALL
    seen: OrderedDict = field(default_factory=OrderedDict)
    recent: dict[str, list[tuple[float, str]]] = field(default_factory=dict)  # Quelle -> geprüfte Zeilen
    pending: dict[str, Pending] = field(default_factory=dict)
    calls: int = 0
    last_call: float | None = None
    _tasks: set = field(default_factory=set)
    _busy: bool = False

    # ---- Eingang ---------------------------------------------------------------------- #
    @staticmethod
    def status_texts(raw: object) -> tuple[str | None, list[str]]:
        """operator.status -> (sub, Meldungen: doing + open). Helfer-Board: sub = Absender."""
        if not isinstance(raw, dict):
            return None, []
        sub = raw.get("sub") if isinstance(raw.get("sub"), str) and raw.get("sub") else None
        out = []
        doing = raw.get("doing")
        if isinstance(doing, str) and doing.strip():
            out.append(doing)
        opn = raw.get("open")
        if isinstance(opn, list):
            out.extend(x for x in opn[:20] if isinstance(x, str) and x.strip())
        return sub, out

    @staticmethod
    def activity_texts(raw: object) -> list[tuple[str | None, str]]:
        """operator.activity -> [(Helfer oder None, Zeile)], Helfer-Zeilen mit ihrem Absender."""
        from .helpers import parse_relay  # noqa: PLC0415

        lines = raw.get("lines") if isinstance(raw, dict) else raw
        if isinstance(lines, str):
            lines = lines.splitlines()
        if not isinstance(lines, list):
            return []
        rows = [x for x in lines[-15:] if isinstance(x, str) and x.strip()]
        stamps = [line_seconds(x) for x in rows]
        newest = max((t for t in stamps if t is not None), default=None)
        out: list[tuple[str | None, str]] = []
        for x, t in zip(rows, stamps, strict=True):
            if newest is not None and t is not None and (newest - t) % 86400 > LINE_MAX_AGE_S:
                continue   # alte Zeile (Feed wiederholt die letzten 15): nie eine neue Prüfung
            p = parse_relay(x)
            out.append((p[0], p[1]) if p else (None, x))
        return out

    def on_packet(self, topic: str, op: str | None, data: bytes | str | dict) -> int:
        """Paket eines Agenten (Worker: _on_data). -> Anzahl neu gestarteter Prüfungen."""
        if not op or topic not in ("operator.status", "operator.activity", TOPIC_CHECK):
            return 0
        try:
            raw = data if isinstance(data, dict) else json.loads(
                bytes(data).decode("utf-8") if not isinstance(data, str) else data)
        except (ValueError, TypeError, UnicodeDecodeError):
            return 0
        if topic == TOPIC_CHECK:
            if isinstance(raw, dict) and raw.get("no_question") is True:
                self.confirm(op, raw.get("id"), raw.get("sender"), via="packet")
            return 0
        items: list[tuple[str | None, str, str]] = []
        if topic == "operator.status":
            sub, texts = self.status_texts(raw)
            items = [(sub, t, "status") for t in texts]
        else:
            items = [(s, t, "activity") for s, t in self.activity_texts(raw)]
        if topic == "operator.status":
            self.current[self._src(op, sub)] = {self._key(op, sub, t): clean(t) for _s, t, _k in items}
        n = 0
        for sender, text, kind in items:
            if self.offer(op, sender, kind, text):
                n += 1
        return n

    @staticmethod
    def _src(op: str, sender: str | None) -> str:
        """Quelle einer Meldung: ein Helfer ist seine Session (decisions.source_key, über
        Labelwechsel hinweg), nie die Identität des Haupt-Agenten, der sein Board weiterreicht
        (Live-Bug 21.10.: Router wechselte von Bridge auf CLI WebRTC, dieselbe Board-Zeile von
        "devbox: Steuern" wurde als #21 zum zweiten Mal angelegt)."""
        return source_key(op, sender)

    def _known(self, op: str, sender: str | None, text: str) -> bool:
        """Steht diese Frage der Quelle schon auf dem Board (offen, beantwortet, verfallen)?"""
        q = question_from(text)
        try:
            old = self.known(op, sender)
        except Exception:  # noqa: BLE001
            return False
        if any(similarity(q, o) >= SIMILAR or similarity(text, o) >= SIMILAR for o in old):
            return True
        try:
            topics = self.topics(op, sender)
        except Exception:  # noqa: BLE001
            return False
        return any(similarity(text, t) >= TOPIC_SIMILAR for t in topics)

    def _recent_like(self, src: str, text: str) -> bool:
        """Wurde eine sehr ähnliche Zeile derselben Quelle eben schon geprüft?"""
        now = self.clock()
        rows = [(t, w) for t, w in self.recent.get(src, []) if now - t <= RECENT_S]
        self.recent[src] = rows
        return any(similarity(text, w) >= RECENT_SIMILAR for _t, w in rows)

    def _remember(self, src: str, text: str) -> None:
        rows = self.recent.setdefault(src, [])
        rows.append((self.clock(), " ".join(sorted(words(text))) or clean(text).lower()))
        del rows[:-50]

    def _open(self, op: str, sender: str | None) -> bool:
        """Offene Entscheidung der Quelle; Helfer über alle Identitäten des Haupt-Agenten."""
        return self.has_open(None if sender else op, sender)  # type: ignore[arg-type]

    def _key(self, op: str, sender: str | None, text: str) -> str:
        norm = " ".join(re.sub(r"[^\w]+", " ", clean(text).lower()).split())
        return hashlib.sha256(f"{self._src(op, sender)}\n{norm}".encode()).hexdigest()[:24]

    def offer(self, op: str, sender: str | None, kind: str, text: str) -> bool:
        """Meldung annehmen: Dedupe + Vorfilter + Budget, dann Modellaufruf im Hintergrund.
        -> True, wenn eine Prüfung gestartet wurde."""
        if self.classify is None:
            return False
        key = self._key(op, sender, text)
        if key not in self.first:
            self.first[key] = self.clock()
            while len(self.first) > SEEN_MAX:
                self.first.popitem(last=False)
        if key in self.seen:
            return False
        if not prefilter(text):
            self._mark(key)
            return False
        if self._open(op, sender):
            self._mark(key)   # der Absender nutzt decide schon: sein Warten gilt der offenen Frage
            return False
        src = self._src(op, sender)
        if self._recent_like(src, text) or self._known(op, sender, text):
            self._mark(key)   # alte Zeile neu gesetzt/umformuliert/anderes Label: nie zweimal
            return False
        if sum(1 for p in self.pending.values() if self._src(p.op, p.sender) == src
               and p.state in ("open", "asked")) >= PENDING_PER_SOURCE:
            return False
        now = self.clock()
        if self._busy or (self.last_call is not None and now - self.last_call < self.min_gap_s):
            return False   # Rate-Limit: nicht gemerkt, die nächste Wiederholung darf es erneut versuchen
        if self.calls >= self.per_call:
            self._mark(key)
            return False
        if self.day is not None and not self.day.take():
            self._mark(key)
            return False
        self._mark(key)
        self._remember(src, text)
        self.calls += 1
        self.last_call = now
        self._busy = True
        self._spawn(self._check(op, sender, kind, clean(text), key))
        return True

    def _mark(self, key: str) -> None:
        self.seen[key] = None
        while len(self.seen) > SEEN_MAX:
            self.seen.popitem(last=False)

    def _spawn(self, aw: Awaitable[Any]) -> None:
        with contextlib.suppress(RuntimeError):
            t = asyncio.get_running_loop().create_task(aw)
            self._tasks.add(t)
            t.add_done_callback(self._tasks.discard)

    async def drain(self) -> None:
        """Tests: laufende Hintergrund-Aufgaben abwarten."""
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)

    async def _check(self, op: str, sender: str | None, kind: str, text: str,
                     key: str = "") -> Pending | None:
        t0 = time.monotonic()
        try:
            hit = await asyncio.wait_for(self.classify(text[:TEXT_MAX]), timeout=self.timeout_s)
        except Exception as e:  # noqa: BLE001  Modellfehler/Timeout: still nichts tun
            logger.info("[qcheck] model error kind=%s err=%s", kind, type(e).__name__)
            return None
        finally:
            self._busy = False
        logger.info("[qcheck] checked kind=%s helper=%s len=%d hit=%s ms=%d calls=%d", kind,
                    sender is not None, len(text), hit, int((time.monotonic() - t0) * 1000), self.calls)
        if hit is not True:
            return None
        if self._open(op, sender):
            return None   # decide kam während des Modellaufrufs: nichts nachfragen (Review #548)
        return await self.ask(op, sender, kind, text, key)

    async def ask(self, op: str, sender: str | None, kind: str, text: str, key: str = "") -> Pending:
        now = self.clock()
        key = key or self._key(op, sender, text)
        first = self.first.get(key, now)
        p = Pending(id="q" + secrets.token_hex(4), op=op, sender=sender, kind=kind, text=text,
                    agent=self.label(op), created=now,
                    deadline=max(now + self.wait_s, first + self.stable_s), key=key, first=first)
        self.pending[p.id] = p
        while len(self.pending) > 200:
            self.pending.pop(next(iter(self.pending)))
        ok = await self.send(op, self.event(p))
        p.state = "asked" if ok else "open"
        logger.info("[qcheck] asked id=%s helper=%s delivered=%s", p.id, sender is not None, ok)
        return p

    def event(self, p: Pending) -> dict:
        q = quote(p.text)
        wait = int(self.wait_s)
        text = call_lang.pick(
            f"Deine Meldung \"{q}\" klingt nach einer Frage an den Menschen. Stelle sie per decide "
            f"oder bestätige: keine Frage (question_check id {p.id}, no_question). Sonst legt der "
            f"Server sie in {wait} s selbst als Entscheidung an.",
            f"Your message \"{q}\" sounds like a question to the human. Ask it with decide or "
            f"confirm: no question (question_check id {p.id}, no_question). Otherwise the server "
            f"puts it on the Decision Board itself in {wait} s.")
        ev = {"type": "question_check", "id": p.id, "quote": q, "kind": p.kind, "wait_s": wait,
              "text": text}
        if p.sender:
            ev["sender"] = p.sender
        return ev

    # ---- Reaktion des Agenten ---------------------------------------------------------- #
    def confirm(self, op: str, pid: object, sender: object = None, *, via: str = "rpc") -> int:
        """"Keine Frage" des Agenten: 200 erledigt, 404 unbekannt, 403 fremde Rückfrage,
        409 schon als Entwurf angelegt."""
        p = self.pending.get(pid) if isinstance(pid, str) else None
        if p is None:
            return 404
        snd = sender if isinstance(sender, str) and sender else None
        if (p.sender != snd) if snd is not None else p.op != op:
            return 403   # Helfer: sein sender, auch nach Neuverbindung des Haupt-Agenten
        if p.state == "drafted":
            return 409
        if p.state in ("open", "asked"):
            p.state = "confirmed"
            logger.info("[qcheck] no_question id=%s via=%s", p.id, via)
        return 200

    def on_decide(self, op: str, sender: str | None) -> int:
        """Ein decide desselben Agenten (bzw. Helfers) innerhalb der Frist erledigt dessen
        offene Rückfragen. -> Anzahl."""
        n = 0
        src = self._src(op, sender)
        for p in self.pending.values():
            if self._src(p.op, p.sender) == src and p.state in ("open", "asked"):
                p.state = "confirmed"
                n += 1
        if n:
            logger.info("[qcheck] resolved by decide n=%d", n)
        return n

    def rpc_answer(self, caller: str, req: object) -> dict:
        """RPC_CHECK: {id, no_question: true, sender?} -> {ok} | {ok: false, status, detail}."""
        if not isinstance(req, dict) or req.get("no_question") is not True:
            return {"ok": False, "status": 422, "detail": "pass id and no_question: true"}
        st = self.confirm(caller, req.get("id"), req.get("sender"))
        if st == 200:
            return {"ok": True, "id": req.get("id"), "no_question": True}
        detail = {404: "unknown question_check id", 403: "this question_check belongs to another agent",
                  409: "already on the Decision Board as an automatically detected decision"}[st]
        return {"ok": False, "status": st, "detail": detail}

    # ---- Frist --------------------------------------------------------------------------- #
    def due(self) -> list[Pending]:
        now = self.clock()
        return [p for p in self.pending.values() if p.state in ("open", "asked") and now >= p.deadline]

    async def sweep(self) -> int:
        """Fristen prüfen (Worker: jede Sekunde). Keine Reaktion: Entwurf anlegen. -> Anzahl."""
        n = 0
        for p in self.due():
            if self._open(p.op, p.sender) or self._known(p.op, p.sender, p.text):
                p.state = "dropped"   # inzwischen gefragt bzw. schon als Entwurf da (Live #13/#24)
                continue
            if p.kind == "status" and not self._on_board(p):
                p.state = "dropped"   # Zeile nicht mehr auf dem Board: nicht stabil, keine Frage
                continue
            p.state = "drafted"
            try:
                it = await self.draft(p)
            except Exception as e:  # noqa: BLE001
                logger.warning("[qcheck] draft: %s", type(e).__name__)
                it = None
            if it is None:
                p.state = "dropped"
                continue
            n += 1
            logger.info("[qcheck] drafted id=%s helper=%s", p.id, p.sender is not None)
        return n

    def _on_board(self, p: Pending) -> bool:
        """Steht die Zeile (oder eine nur leicht umformulierte) noch auf dem Board der Quelle?"""
        cur = self.current.get(self._src(p.op, p.sender))
        if cur is None or not p.key or p.key in cur:
            return True
        return any(similarity(p.text, t) >= RECENT_SIMILAR for t in cur.values())

    def tick(self) -> None:
        if self.due():
            self._spawn(self.sweep())


def draft_fields(p: Pending) -> dict:
    """Felder des Entwurfs: Frage aus der Meldung, Originaltext als context (für Delta)."""
    who = p.agent
    if p.sender:
        from .helpers import helper_name  # noqa: PLC0415

        who = call_lang.pick(f"Helfer {helper_name(p.sender)}", f"helper {helper_name(p.sender)}")
    where = call_lang.pick("Status-Board" if p.kind == "status" else "Aktivitäts-Feed",
                           "status board" if p.kind == "status" else "activity feed")
    ctx = call_lang.pick(
        f"Automatisch erkannt: {who} schrieb im {where} \"{p.text}\" und hat in "
        f"{int(WAIT_S)} s weder per decide gefragt noch \"keine Frage\" bestätigt. Ja und Nein "
        f"gehen als Antwort an {who}.",
        f"Detected automatically: {who} wrote in its {where} \"{p.text}\" and within "
        f"{int(WAIT_S)} s neither asked with decide nor confirmed \"no question\". Yes and No go "
        f"to {who} as the answer.")
    if len(ctx) > CONTEXT_MAX:
        ctx = ctx[:CONTEXT_MAX - 4].rstrip() + " ..."
    return {"question": question_from(p.text), "context": ctx}


def announce_sentence(who: str, number: int) -> str:
    """Deltas Satz zum Entwurf (fester Text, kein Modell)."""
    return call_lang.pick(
        f"{who} wartet vielleicht auf dich. Ich habe die Frage als Nummer {number} aufs Board "
        "gelegt, automatisch erkannt.",
        f"{who} may be waiting for you. I put the question on the board as number {number}, "
        "detected automatically.")
