"""Agenda im Call (Produktentscheidung 21.10.2026, live): "Nach Turn von mir, wenn ich vorher was angesagt hab als
Agenda, muss Delta wieder einsteigen und weiter fortfahren."

Schlanke Version (vorgezogen aus dem Call-Gedächtnis, feat/delta-call-memory). Code entscheidet,
kein Modellurteil:

1. Stehende Anweisung (DE/EN, `is_start`): "wir gehen (jetzt) (nacheinander|der Reihe nach) die
   (offenen) Fragen durch", "lass uns die Fragen durchgehen", "go through the questions one by one".
   Zustand: agenda_mode = decisions, aktueller Punkt = kleinste offene Nummer.
2. Delta stellt die aktuelle Frage selbst, fester Satz (`number_sentence`): "Frage <n> von
   <Absender>: <Frage>" plus Optionen, nie Nummernlisten oder IDs.
3. Antwort (Klick oder freies Ja/Nein/Option über decisions.Hub.voice, #545) gilt für die AKTUELLE
   Frage (`current_open`, Hub.voice_cmd); Delta bestätigt "Frage <n>: ja, verstanden.", das Board
   schließt wie bisher. Nach NEXT_S Stille (nie während jemand spricht) stellt Delta die nächste
   offene Frage in Nummernreihenfolge, am Ende "Alle Fragen durch."
4. Nebenthema (Turn, der kein Entscheidungsbefehl ist): nach NUDGE_S Stille einmal je Frage
   "Weiter mit Frage <n>?"; Ja stellt sie erneut, Nein beendet die Agenda.
5. Mehrdeutig ("ja, nein, warte", Optionsfrage ohne Empfehlung): die Rückfrage von voice_apply,
   jetzt immer zur aktuellen Nummer (kein Raten).
Ende: "stopp mit den Fragen", "später weiter", oder keine offene Frage mehr.

Entscheidungsrunde (Produktentscheidung 22.10.2026, dritte Aufforderung): "Delta arbeitet die Entscheidungsliste
nicht in einem Rutsch ab, vergisst das Gesprächsziel und startet nach Turn-Ende nicht von selbst."
6. Der Zustand (Modus, aktuelle Karte, wann welche Karte zuletzt gestellt wurde) steht in
   decisions.Board.round und reist mit dem Board über callstate.py: ein Handover (Deploy,
   Redispatch) setzt die Runde fort (`restore`), statt sie still zu beenden.
7. Delta stellt jede Karte mit Kontext und Empfehlung (`card_sentence`, Punkt 10): "Karte 63 von
   dev-2: Frage? <Hintergrund>. Zur Wahl stehen A, ..., oder B, .... dev-2 empfiehlt B, .... Was nimmst du?" Bestätigung
   konkret: "Karte 63: Option B, vorhandenen Zugang nutzen, gesetzt." (decisions.set_sentence).
8. Leerlauf-Auslöser (auch ohne Runde): IDLE_S Stille, niemand spricht, kein laufendes Thema und
   keine Ansage in der Warteschlange (`busy`, Worker: relay idle_busy), offene Karten -> Delta stellt
   die kleinste offene Karte selbst und die Runde läuft. Inhaltliche Regel statt Zeitfenster (Inhaber
   23.10.): dieselbe Karte mit demselben Inhalt (fingerprint) stellt Delta von sich aus nie zweimal;
   hat sich ihr Inhalt geändert (neue Info), sofort neu. Nach "später weiter" bleiben die bis dahin
   offenen Karten (mit ihrem Inhalt) still, eine neue oder geänderte Karte nicht.
   VOICEHOOK_IDLE_CARDS=0 schaltet den Auslöser ab.
9. Gemeinsame Drossel (#645, conversation.AutoVoice, Worker: relay auto_voice): Leerlauf-Karte,
   erneutes Stellen ohne Antwort, "Weiter mit Karte n?" und jede nächste Karte, die nicht direkt auf
   eine Owner-Antwort folgt, sind automatische Ansagen und laufen durch denselben Deckel wie
   Merkliste/Board-Leerlauf: dieselbe Info nie zweimal, keine Zeit-/Anzahl-Limits. Ausnahme: nach der
   Antwort eines Menschen auf die aktuelle Karte folgt die nächste sofort (Menschen-Satz, keine
   Automatik), in der Runde des Owners wie in der des Leerlauf-Auslösers (Produktentscheidung 29.10.).
10. Per Sprache entscheidbar (Produktentscheidung 29.10.: "Delta liest nur die Frage vor"): `card_sentence`
   spricht Frage, Hintergrund in zwei bis drei Sätzen (höchstens eine Kernzahl), die Optionen und
   was sie bewirken (faq), die Empfehlung mit Grund und am Ende "Was nimmst du?" bzw. "Ja oder nein?". Beantwortete Karten
   (`done`) liest Delta nie wieder vor, außer der Owner nimmt die Antwort zurück.

Logs nur Metadaten (Nummern, Anzahl), nie Inhalte.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import time
from collections.abc import Callable
from typing import Any

from . import lang as call_lang

logger = logging.getLogger("voicehook.agenda")

NEXT_S = 2.0      # Stille nach der Bestätigung, dann die nächste Frage
NUDGE_S = 6.0     # Stille nach einem Nebenthema, dann einmal "Weiter mit Frage n?"
MAX_LEN = 160
IDLE_S = 8.0          # Leerlauf-Auslöser: so lange Stille ohne Thema, dann stellt Delta die nächste Karte
CONTEXT_SPOKEN = 420  # so viel Hintergrund spricht Delta beim Stellen einer Karte höchstens mit (Zeichen)
CONTEXT_SENTENCES = 3  # Produktentscheidung 29.10.: Hintergrund in zwei bis drei Sätzen


def _env_s(name: str, default: float) -> float:
    try:
        v = float(os.environ.get(name) or default)
    except ValueError:
        return default
    return v if v >= 0 else default


def idle_enabled() -> bool:
    """VOICEHOOK_IDLE_CARDS=0 schaltet den Leerlauf-Auslöser ab (Default an, Produktentscheidung 22.10.)."""
    return (os.environ.get("VOICEHOOK_IDLE_CARDS") or "1").strip().lower() not in ("0", "false", "off", "no")

_LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
_Q = r"(?:fragen|entscheidungen|karten|punkte|questions|decisions|cards|items)"
_START = [
    # "wir gehen jetzt nacheinander alle offenen Fragen durch", "gehen wir die Fragen durch"
    re.compile(rf"\b(?:wir gehen|gehen wir|lass uns|lasst uns|lass mal|können wir|koennen wir)\b"
               rf"(?:\s+\w+){{0,7}}?\s+{_Q}(?:\s+\w+){{0,4}}?\s+durch(?:gehen)?\b"),
    # "go through the (open) questions (one by one)", "let's go through all decisions"
    re.compile(rf"\bgo through\s+(?:\w+\s+){{0,3}}{_Q}\b"),
    # "Entscheidungsrunde starten", "machen wir eine Entscheidungsrunde", "decision round"
    re.compile(r"\b(?:start\w*|beginn\w*|mach\w*|los)\b(?:\s+\w+){0,4}?\s+(?:entscheidungsrunde|kartenrunde)\b"
               r"|\b(?:entscheidungsrunde|kartenrunde)\b(?:\s+\w+){0,3}?\s+(?:start\w*|beginn\w*|los)\b"
               r"|\b(?:start|begin|let'?s do)\s+(?:a\s+|the\s+)?decision round\b"),
]
_STOP = re.compile(r"\b(?:stopp?|stop|schluss|genug|aufhören|aufhoeren)\b(?:\s+\w+){0,3}\s+(?:fragen|karten|questions|cards)\b"
                   r"|\b(?:entscheidungsrunde|kartenrunde)\s+(?:\w+\s+)?(?:beenden|stoppen|ende)\b|\bend the decision round\b"
                   r"|\bspäter weiter\b|\bspaeter weiter\b|\bmachen wir später\b|\blater\b.*\bquestions\b"
                   r"|\bquestions\b.*\blater\b|\bcontinue later\b")
_YES = re.compile(r"^(?:ja|jo|jap|klar|genau|gern|gerne|okay|ok|weiter|ja weiter|ja bitte|bitte|los"
                  r"|yes|yeah|sure|go on|continue|ok weiter|okay weiter|ja gerne)$")
_NO = re.compile(r"^(?:nein|nee|nö|noe|no|nope|nicht jetzt|jetzt nicht|not now|später|spaeter|later)$")


def _norm(text: str) -> str:
    t = (text or "").lower()
    t = re.sub(r"[.,;:!?„“”\"'()…]+", " ", t)
    return " ".join(t.split())


def is_start(text: str) -> bool:
    t = _norm(text)
    return bool(t) and len(t) <= MAX_LEN and any(rx.search(t) for rx in _START)


def is_stop(text: str) -> bool:
    t = _norm(text)
    return bool(t) and len(t) <= MAX_LEN and bool(_STOP.search(t))


def _options(opts: list[str], en: bool) -> str:
    if not opts:
        return ""
    parts = [f"{_LETTERS[i]}, {o}" for i, o in enumerate(opts)]
    joined = parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + (", or " if en else ", oder ") + parts[-1]
    return (" The options are " if en else " Zur Wahl stehen ") + joined + "."


def number_sentence(items: list[Any], n: int, *, en: bool) -> str:
    """Fester Satz zu genau einer Frage: "Frage 5 von dev2: Deploy? Optionen: A, x oder B, y."
    Gleiche Signatur wie awareness.number_sentence (Branch fix/delta-decisions-digest); nach dessen
    Merge hierauf umstellen. Nie Nummernlisten, nie IDs."""
    it = next((i for i in items if getattr(i, "number", None) == n), None)
    if it is None:
        return ""
    q = " ".join(str(it.question or "").split())
    if q and q[-1] not in ".?!":
        q += "?"
    head = f"Question {n} from {it.who()}: " if en else f"Frage {n} von {it.who()}: "
    return head + q + _options(list(it.options or []), en)


def _verdict(it: Any, en: bool) -> str:
    if it.verdict == "option" and it.option is not None:
        return f"option {_LETTERS[it.option]}" if en else f"Option {_LETTERS[it.option]}"
    if it.verdict == "other":
        return "your answer" if en else "deine Antwort"
    if it.verdict == "void":   # Anleger hat den Call verlassen (decisions.close_orphans)
        return "obsolete" if en else "gegenstandslos"
    if it.verdict == "yes":
        return "yes" if en else "ja"
    return "no" if en else "nein"


_DIGIT = re.compile(r"\d")
_FAQ_YES = re.compile(r"\b(?:ja|zustimm\w*|freigeb\w*|yes|approve\w*)\b", re.IGNORECASE)
_FAQ_NO = re.compile(r"\b(?:nein|ablehn\w*|nicht|no|not|reject\w*|decline\w*)\b", re.IGNORECASE)
_BECAUSE = re.compile(r"^(?:weil|da|because|since)\b", re.IGNORECASE)
_FAQ_WHY = re.compile(r"\b(?:warum|wieso|weshalb|why)\b", re.IGNORECASE)


def _end(t: str) -> str:
    t = t.strip().rstrip(" ,;:")
    return t if not t or t[-1] in ".!?" else t + "."


def _context_line(ctx: object) -> str:
    """Hintergrund zum Mitsprechen (Produktentscheidung 29.10.: ohne Bildschirm verständlich): die ersten
    CONTEXT_SENTENCES Sätze, höchstens CONTEXT_SPOKEN Zeichen, an Satzende gekürzt. Per Sprache
    höchstens eine Kernzahl: weitere Sätze mit Zahlen fallen weg (sie stehen auf der Karte)."""
    from .numlist import _sentences  # noqa: PLC0415

    t = " ".join(str(ctx or "").split())
    if not t:
        return ""
    out: list[str] = []
    number = False
    for part in _sentences(t):
        if len(out) >= CONTEXT_SENTENCES:
            break
        if _DIGIT.search(part):
            if number:
                continue
            number = True
        if out and len(" ".join(out + [part])) > CONTEXT_SPOKEN:
            break
        out.append(part)
    line = " ".join(out)
    if len(line) <= CONTEXT_SPOKEN:
        return _end(line)
    cut = line[:CONTEXT_SPOKEN]
    sp = cut.rfind(" ")
    return (cut[:sp] if sp > 60 else cut).rstrip(" ,;:") + " ..."


def _first_sentence(text: object) -> str:
    from .numlist import _sentences  # noqa: PLC0415

    t = " ".join(str(text or "").split())
    parts = _sentences(t) if t else []
    return _end(parts[0]) if parts else ""


def _faq(it: Any) -> list[tuple[str, str]]:
    return [(str(f.get("q") or ""), str(f.get("a") or "")) for f in (getattr(it, "faq", None) or [])
            if isinstance(f, dict) and f.get("a")]


def _option_effects(it: Any, opts: list[str], en: bool) -> str:
    """Was jede Option bewirkt, aus den vorbereiteten Antworten (faq): je Option die erste Antwort,
    deren Frage die Option nennt ("Was passiert bei B?", "Was heißt vorhandenen Zugang nutzen?");
    Ja/Nein-Karte: die Antworten zu Ja und Nein. Leer, wenn keine passt (die Option sagt es selbst)."""
    faq = _faq(it)
    if not faq:
        return ""
    out: list[str] = []
    used: set[int] = set()

    def pick(match) -> str:  # noqa: ANN001
        for k, (q, a) in enumerate(faq):
            if k not in used and match(q):
                used.add(k)
                return _first_sentence(a)
        return ""

    if opts:
        for i, o in enumerate(opts):
            low = " ".join(o.lower().split())
            rx = re.compile(rf"\b(?:option|bei|mit|with|for|on)\s+{_LETTERS[i]}\b", re.IGNORECASE)
            a = pick(lambda q, low=low, rx=rx: bool(rx.search(q)) or (len(low) >= 3 and low in q.lower()))
            if a:
                out.append((f"With {_LETTERS[i]}: " if en else f"Bei {_LETTERS[i]}: ") + a)
    else:
        a = pick(lambda q: bool(_FAQ_YES.search(q)) and not _FAQ_NO.search(q))
        if a:
            out.append(("If yes: " if en else "Bei Ja: ") + a)
        a = pick(lambda q: bool(_FAQ_NO.search(q)))
        if a:
            out.append(("If no: " if en else "Bei Nein: ") + a)
    return " ".join(out)


def card_sentence(it: Any, *, en: bool) -> str:
    """Karte zum Vorlesen (Produktentscheidung 22.10. und 29.10.: per Sprache entscheidbar, ohne Bildschirm):
    Frage, Hintergrund in zwei bis drei Sätzen, Optionen und was sie bewirken (faq), Empfehlung
    des Absenders mit Grund (faq "warum"), am Ende die Frage nach der Antwort. Beispiel: "Karte 5
    von dev2: Welchen Zugang nehmen? Es geht um ... Zur Wahl stehen A, neuen Zugang anlegen, oder B,
    vorhandenen Zugang nutzen. Bei B: ... dev2 empfiehlt B, vorhandenen Zugang nutzen. Was nimmst
    du?". Nie Nummernlisten oder IDs; automatisch erkannte Karten ohne Hintergrund (interner Vermerk)."""
    n = getattr(it, "number", None)
    who = it.who()
    q = " ".join(str(getattr(it, "question", "") or "").split())
    if q and q[-1] not in ".?!":
        q += "?"
    head = f"Card {n} from {who}: " if en else f"Karte {n} von {who}: "
    auto = bool(getattr(it, "auto", False))
    parts = [q, "" if auto else _context_line(getattr(it, "context", None))]
    opts = list(getattr(it, "options", None) or [])
    parts.append(_options(opts, en).strip())
    if not auto:
        parts.append(_option_effects(it, opts, en))
    rec = getattr(it, "recommend", None)
    if rec is not None and 0 <= rec < len(opts):
        r = (f"{who} recommends {_LETTERS[rec]}, {opts[rec]}" if en
             else f"{who} empfiehlt {_LETTERS[rec]}, {opts[rec]}")
        why = "" if auto else next((_first_sentence(a) for q2, a in _faq(it) if _FAQ_WHY.search(q2)), "")
        if _BECAUSE.match(why):   # "weil ..." hängt am Satz der Empfehlung
            r += ", " + why[0].lower() + why[1:]
        else:
            r += "." + (" " + why if why else "")
        parts.append(r)
    if opts:
        parts.append("What do you pick?" if en else "Was nimmst du?")
    else:
        parts.append("Yes or no?" if en else "Ja oder nein?")
    # Zahlenlisten, Tabellen und Aufzählungen mit Zahlen aus Frage, Optionen und Hintergrund nie
    # vorlesen (P1 22.10., numlist.speakable): nur die Liste wird "Details auf der Karte.", einmal.
    # Je Teil geprüft, damit ein Hintergrund mit Liste nie die Optionen mitnimmt.
    from .numlist import numlist_line, speakable  # noqa: PLC0415

    line, said, out = numlist_line(), False, []
    for part in parts:
        if not part:
            continue
        sp = speakable(part)
        if sp != part:
            if said:
                sp = " ".join(sp.replace(line, " ").split())
            said = True
        if sp:
            out.append(sp)
    return head + " ".join(out)


def fingerprint(it: Any) -> str:
    """Inhalt einer Karte (neue Info = anderer Abdruck), nur als Hash im Speicher/callstate."""
    faq = " ".join(f"{f.get('q', '')}{f.get('a', '')}" for f in (getattr(it, "faq", None) or []) if isinstance(f, dict))
    raw = "|".join([str(getattr(it, "question", "")), "/".join(getattr(it, "options", None) or []),
                    str(getattr(it, "recommend", "")), str(getattr(it, "context", "") or ""), faq])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def card_key(it: Any) -> str:
    """Schlüssel einer Karte für die Wiederholungssperre der gemeinsamen Drossel: gleiche Karte mit
    gleichem Inhalt = dieselbe Info, andere Karte oder neue Info = Neues. Kein Vorlesetext: Karten mit
    gleicher Vorlage ("Punkt eins/zwei freigeben?") sähen sonst für die Wortüberlappung gleich aus."""
    return f"agendakarte nummer{getattr(it, 'number', 0)}x {fingerprint(it)}"


class Agenda:
    """Zustand der Entscheidungsrunde eines Calls. `hub` = decisions.Hub, `say(text)` spricht einen
    festen Satz (Worker: session.say bzw. Live speak_notice). Uhren injiziert (Tests); `wall` für die
    Drossel (überlebt einen Handover), `busy()` = laufendes Thema oder Ansage in der Warteschlange."""

    def __init__(self, hub: Any, say: Callable[[str], Any], *, mono: Callable[[], float] = time.monotonic,
                 wall: Callable[[], float] | None = None, next_s: float = NEXT_S, nudge_s: float = NUDGE_S,
                 idle_s: float | None = None, busy: Callable[..., bool] | None = None,
                 gate: Any = None) -> None:
        self.hub = hub
        self.say = say
        self.mono = mono
        self.wall = wall or time.time
        self.next_s, self.nudge_s = next_s, nudge_s
        self.idle_s = _env_s("VOICEHOOK_IDLE_CARD_S", IDLE_S) if idle_s is None else idle_s
        self.busy = busy
        self.gate = gate                      # AutoVoice-artig: allow(key) -> (ok, grund), said(key)
        self.answered = False                 # Owner-Runde: Mensch hat gerade die aktuelle Karte beantwortet
        self.done: set[int] = set()           # beantwortete Karten: nie wieder vorlesen
        self._gated: str | None = None        # letzter Drossel-Grund (Log nur bei Wechsel)
        self.mode: str | None = None          # "decisions" | None
        self.origin: str | None = None        # "owner" (Satz/Werkzeug) | "idle" (Leerlauf-Auslöser)
        self.current: int | None = None
        self.pending_next = False             # beantwortet, nächste Frage nach NEXT_S Stille
        self.interrupted = False              # Nebenthema seit der letzten Frage
        self.awaiting = False                 # "Weiter mit Karte n?" gestellt
        self.nudged: set[int] = set()
        self.asked: dict[int, tuple[float, str]] = {}   # Karte -> (Wanduhr, Inhalts-Abdruck)
        self.user_speaking = False
        self.agent_speaking = False
        self.last = mono()
        self.snooze: dict[int, str] = {}      # "später weiter": Karte -> Inhalt, still bis neu/geändert

    # ---- Zustand -------------------------------------------------------- #
    @property
    def active(self) -> bool:
        return self.mode == "decisions"

    def _en(self) -> bool:
        return call_lang.current() == "en"

    def _open(self) -> list[Any]:
        return self.hub.voice_board().open_items()

    def _hidden(self, it: Any) -> bool:
        """Kanban-Karte (audience owner), waehrend ein Fremder zuhoert (Hub.guest_present): nie
        vorlesen, nie nachfragen, kein Bezug fuer ein Ja/Nein ohne Nummer (Gegenpruefung 26.10.)."""
        if it is None or getattr(it, "audience", None) != "owner":
            return False
        gp = getattr(self.hub, "guest_present", None)
        try:
            return bool(gp()) if callable(gp) else True   # ohne Pruefung: fail-closed
        except Exception as e:  # noqa: BLE001
            logger.warning("[agenda] guest_present: %s", type(e).__name__)
            return True

    def current_open(self) -> int | None:
        """Nummer, auf die ein Ja/Nein ohne Nummer gilt (Hub.voice_cmd), sonst None."""
        if not self.active or self.current is None:
            return None
        it = self.hub.board.by_number(self.current)
        if self._hidden(it):
            return None
        return self.current if it is not None and it.state == "open" else None

    def state(self) -> dict:
        return {"mode": self.mode, "origin": self.origin, "current": self.current, "snooze": {str(k): v for k, v in self.snooze.items()},
                "nudged": sorted(self.nudged), "done": sorted(self.done), "asked": {str(k): [round(v[0], 3), v[1]] for k, v in self.asked.items()}}

    def _save(self) -> None:
        """Zustand ins Board (callstate über Hub._persist): überlebt Handover/Deploy."""
        board = getattr(self.hub, "board", None)
        if board is None:
            return
        board.round = self.state()
        persist = getattr(self.hub, "_persist", None)
        if callable(persist):
            try:
                persist()
            except Exception as e:  # noqa: BLE001
                logger.warning("[agenda] persist: %s", type(e).__name__)

    def restore(self) -> bool:
        """Runde aus decisions.Board.round fortsetzen (neuer Worker im laufenden Call). Die
        nächste offene Karte stellt tick() nach NEXT_S Stille. -> True, wenn eine Runde lief."""
        st = getattr(getattr(self.hub, "board", None), "round", None) or {}
        asked: dict[int, tuple[float, str]] = {}
        for k, v in (st.get("asked") or {}).items():
            try:
                asked[int(k)] = (float(v[0]), str(v[1]))
            except (TypeError, ValueError, IndexError):
                continue
        self.asked = asked
        sz = st.get("snooze")
        self.snooze = {}
        if isinstance(sz, dict):
            for k, v in sz.items():
                try:
                    self.snooze[int(k)] = str(v)
                except (TypeError, ValueError):
                    continue
        self.done = {n for n in (st.get("done") or []) if isinstance(n, int)}
        if st.get("mode") != "decisions":
            return False
        self.mode = "decisions"
        self.origin = st.get("origin") if st.get("origin") in ("owner", "idle") else "owner"
        cur = st.get("current")
        self.current = cur if isinstance(cur, int) else None
        self.nudged = {n for n in (st.get("nudged") or []) if isinstance(n, int)}
        self.pending_next = self.current_open() is None
        self.last = self.mono()
        logger.info("[agenda] restored current=%s open=%d", self.current, len(self._open()))
        return True

    def activity(self, *, user: bool | None = None, agent: bool | None = None) -> None:
        """Sprechzustand (Worker: user_state_changed / agent_state_changed)."""
        if user is not None:
            self.user_speaking = user
        if agent is not None:
            self.agent_speaking = agent
        self.last = self.mono()

    def _speak(self, text: str, key: str | None = None) -> None:
        """`key`: Inhalt für die Wiederholungssperre der gemeinsamen Drossel (Karte: card_key)."""
        if not text:
            return
        self.last = self.mono()
        if self.gate is not None:   # jede Ansage der Runde zählt für den gemeinsamen Deckel
            try:
                self.gate.said(key)
            except Exception as e:  # noqa: BLE001
                logger.warning("[agenda] gate said: %s", type(e).__name__)
        try:
            self.say(text)
        except Exception as e:  # noqa: BLE001  nie den Call stören
            logger.warning("[agenda] say: %s", type(e).__name__)

    def _auto_ok(self, src: str, key: str) -> bool:
        """Automatische Ansage: gemeinsame Drossel (#645) fragen. Ohne gate immer erlaubt."""
        if self.gate is None:
            return True
        try:
            ok, why = self.gate.allow(key)
        except Exception as e:  # noqa: BLE001  im Zweifel schweigen
            logger.warning("[agenda] gate: %s", type(e).__name__)
            return False
        if not ok and why != self._gated:
            logger.info("[auto-say] gedrosselt quelle=agenda-%s grund=%s", src, why)
        self._gated = None if ok else why
        return bool(ok)

    def _askable(self, it: Any) -> bool:
        return it is not None and it.state == "open" and it.number not in self.done

    def _throttled(self, it: Any) -> bool:
        prev = self.asked.get(it.number)
        if prev is None:
            return False
        return prev[1] == fingerprint(it)   # gleicher Inhalt schon gestellt: nie wieder von selbst

    def _put(self, it: Any) -> None:
        if not self._askable(it) or self._hidden(it):   # beantwortet bzw. Kanban-Karte mit Gast
            return
        self.current = it.number
        self.interrupted = self.awaiting = False
        bind = getattr(self.hub, "note_card_read", None)
        if callable(bind):
            bind(it.number)   # Bezug eines Ja/Nein ohne Nummer (decisions.Hub, P1 23.10.)
        self.asked[it.number] = (self.wall(), fingerprint(it))
        self._save()
        self._speak(card_sentence(it, en=self._en()), card_key(it))

    def _ask(self, auto: str | None = None) -> bool:
        """Kleinste offene Karte stellen; keine mehr -> "Alle Karten durch.", Ende. `auto`: Quelle
        einer automatischen Ansage (gemeinsame Drossel); None = vom Owner ausgelöst."""
        opn = [i for i in self._open() if self._askable(i)]
        if not opn:
            self._end("done")
            done = "All cards done." if self._en() else "Alle Karten durch."
            self._speak(done)   # einmal je Runde (_end), kein Inhalt für die Dedup
            return False
        if auto is not None and not self._auto_ok(auto, card_key(opn[0])):
            return False
        logger.info("[agenda] ask n=%d open=%d", opn[0].number, len(opn))
        self._put(opn[0])
        return True

    def _end(self, why: str) -> None:
        logger.info("[agenda] end why=%s", why)
        self.mode = self.current = self.origin = None
        self.pending_next = self.interrupted = self.awaiting = self.answered = False
        self.nudged.clear()
        self._save()

    def start(self, origin: str = "owner") -> str:
        """Runde starten (Satz des Owners oder Werkzeug decide_round). -> "started" | "empty"."""
        if not self._open():
            self._speak("No cards are open." if self._en() else "Es sind keine Karten offen.")
            return "empty"
        self.mode, self.origin = "decisions", origin
        self.snooze = {}
        self.pending_next = self.answered = False
        self.nudged.clear()
        logger.info("[agenda] start open=%d origin=%s", len(self._open()), origin)
        self._ask()
        return "started"

    def stop(self) -> None:
        """Owner beendet die Runde ("später weiter"): die offenen Karten (mit ihrem Inhalt) stellt
        der Leerlauf nicht mehr von selbst; eine neue oder geänderte Karte schon."""
        self.snooze = {i.number: fingerprint(i) for i in self._open()}
        self._end("stop")
        self._speak("Okay, we'll continue later." if self._en() else "Okay, wir machen später weiter.")

    # ---- Nutzer-Turn ---------------------------------------------------- #
    def is_command(self, text: str) -> bool:
        """Turn gehört der Agenda (ohne Wirkung): nicht an die Agenten weiterreichen."""
        if not isinstance(text, str):
            return False
        if is_start(text):
            return True
        if not self.active:
            return False
        t = _norm(text)
        return is_stop(text) or (self.awaiting and bool(_YES.match(t) or _NO.match(t)))

    def handle(self, text: str) -> bool:
        """Nutzer-Turn. True = die Agenda hat geantwortet (fester Satz, keine LLM-Antwort)."""
        if not isinstance(text, str) or not text.strip():
            return False
        self.last = self.mono()
        if is_start(text):
            self.start("owner")
            return True
        if not self.active:
            return False
        if is_stop(text):
            self.stop()
            return True
        t = _norm(text)
        if self.awaiting:
            self.awaiting = False
            if _YES.match(t):
                self._ask()
                return True
            if _NO.match(t):
                self.stop()
                return True
        if not self.hub.is_voice_command(text):
            self.interrupted = True   # Nebenthema: Delta/Agent antworten normal, danach einmal nachfragen
        return False

    # ---- Entscheidung --------------------------------------------------- #
    def confirm(self, it: Any) -> str | None:
        """Konkrete Bestätigung einer Antwort zur aktuellen Karte: "Karte 5: Option B, x, gesetzt."."""
        if not self.active or it is None or it.number != self.current:
            return None
        from .decisions import set_sentence  # noqa: PLC0415

        terse = getattr(self.hub, "_terse", None)
        return set_sentence(it, en=self._en(), terse=bool(callable(terse) and terse(it)))

    def on_decided(self, it: Any, *, speak: bool) -> None:
        """Eine Karte wurde entschieden (Hub._after_decide). Klick: Delta bestätigt hier selbst
        (Sprache: Hub.voice nimmt confirm). Danach nach NEXT_S Stille die nächste Karte."""
        if it is None:
            return
        if it.number in self.done:   # schon über tick() erkannt (Hub spawnt _after_decide): nie doppelt
            return
        self.done.add(it.number)   # auch ohne Runde: der Leerlauf-Auslöser stellt sie nie wieder
        if not self.active:
            self._save()
            return
        if speak:
            s = self.confirm(it)
            if s:
                self._speak(s)
        self.last = self.mono()
        self.pending_next = True
        # Hub._after_decide kommt nur von Menschen (Klick) bzw. dem Owner (Stimme, voiceauth): die
        # nächste Karte folgt ohne Drossel, auch in der Runde des Leerlauf-Auslösers (Produktentscheidung 29.10.:
        # eine Karte zur Zeit, nach der Antwort die nächste)
        self.answered = True
        self._save()

    def on_revoked(self, it: Any) -> None:
        """Owner hat eine Stimm-Antwort zurückgenommen: die Karte ist wieder die aktuelle."""
        if it is None:
            return
        self.done.discard(it.number)   # wieder offen: darf wieder gestellt werden
        if not self.active:
            self._save()
            return
        self.current = it.number
        self.pending_next = False
        self.last = self.mono()
        self._save()

    # ---- Takt (Worker, je Sekunde) --------------------------------------- #
    def _is_busy(self, topic: bool = True) -> bool:
        """topic=False (Owner hat gerade geantwortet): nur echte Rede/Halt zählt, nicht das laufende
        Thema bzw. eine wartende Merkliste."""
        if not callable(self.busy):
            return False
        try:
            if not topic:
                try:
                    return bool(self.busy(topic=False))
                except TypeError:
                    pass
            return bool(self.busy())
        except Exception as e:  # noqa: BLE001  im Zweifel nicht dazwischenreden
            logger.warning("[agenda] busy: %s", type(e).__name__)
            return True

    def _idle(self, quiet: float) -> None:
        """Leerlauf-Auslöser ohne laufende Runde: kleinste offene, nicht gedrosselte Karte."""
        if not idle_enabled() or self.idle_s <= 0 or quiet < self.idle_s:
            return
        opn = self._open()
        if not opn:
            return
        humans = getattr(self.hub, "human_ids", None)
        if callable(humans) and not humans():
            return   # niemand im Call, der zuhört
        it = next((i for i in opn if self._askable(i) and not self._throttled(i)
                   and self.snooze.get(i.number) != fingerprint(i)), None)
        if it is None or self._is_busy():
            return
        if not self._auto_ok("leerlauf", card_key(it)):
            return
        self.mode, self.origin = "decisions", "idle"
        self.pending_next = False
        self.nudged.clear()
        logger.info("[agenda] idle ask n=%d open=%d", it.number, len(opn))
        self._put(it)

    def tick(self) -> None:
        if self.user_speaking or self.agent_speaking:
            return
        quiet = self.mono() - self.last
        from . import v5mode  # noqa: PLC0415

        # v5: keine Runde von selbst (Leerlauf), keine Nachfrage, kein Nochmal, kein automatisches
        # Weiter; nur eine vom Menschen begonnene Runde geht nach seiner Antwort weiter
        v5 = v5mode.active()
        if not self.active:
            if not v5:
                self._idle(quiet)
            return
        held = self.hub.board.by_number(self.current) if self.current is not None else None
        if held is not None and held.state == "open" and self._hidden(held):
            return   # Gast hoert zu: Kanban-Karte ruht (kein reask, keine Nachfrage, kein Weiter)
        if self.current_open() is None and not self.pending_next:
            self.pending_next = True   # aktuelle Karte anders geschlossen (Agent gelöscht, Board)
            cur = self.hub.board.by_number(self.current) if self.current is not None else None
            if (cur is not None and cur.state == "decided" and getattr(cur, "by_id", None)
                    and cur.number not in self.done):
                # Mensch hat schon geantwortet, Hub._after_decide läuft erst gleich (gespawnt)
                self.done.add(cur.number)
                self.answered = True
                self._save()
        if self.pending_next:
            owner = self.answered
            if quiet >= self.next_s and not self._is_busy(topic=not owner):
                if owner and v5:
                    # v5 (Inhaber: "nicht jede Entscheidung"): nach der Antwort keine nächste Karte
                    # vorlesen; die offenen stehen auf der Seite, die Runde endet still
                    self.pending_next = self.answered = False
                    self._end("v5_nur_anzeige")
                    self._save()
                elif owner:
                    self.pending_next = self.answered = False
                    self._ask()   # Owner hat geantwortet: nächste Karte sofort, keine Automatik
                elif v5:
                    pass   # v5: ohne Antwort des Menschen kein Weiter
                elif self._ask("weiter") or not self.active:   # gedrosselt: bleibt anstehend
                    self.pending_next = False
            return
        if v5:
            return
        n = self.current
        if self.interrupted and not self.awaiting and n is not None and n not in self.nudged \
                and quiet >= self.nudge_s:
            nudge = f"Continue with card {n}?" if self._en() else f"Weiter mit Karte {n}?"
            cur = self.hub.board.by_number(n)
            nkey = "nachfrage " + (card_key(cur) if cur is not None else str(n))
            if not self._auto_ok("nachfrage", nkey):
                return
            self.nudged.add(n)
            self.awaiting = True
            self.interrupted = False
            logger.info("[agenda] nudge n=%d", n)
            self._save()
            self._speak(nudge, nkey)
            return
        # Karte gestellt, keine Antwort, Stille: nach der Drossel noch einmal (neue Info sofort)
        it = self.hub.board.by_number(n) if n is not None else None
        if (self._askable(it) and not self._hidden(it) and not self.interrupted and not self.awaiting
                and quiet >= max(self.idle_s, self.nudge_s) and not self._throttled(it) and not self._is_busy()
                and self._auto_ok("nochmal", card_key(it))):
            logger.info("[agenda] reask n=%d", n)
            self._put(it)
