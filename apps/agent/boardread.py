"""Delta liest das Board vor (Produktentscheidung 20.10.2026, Live-Call flux-ember-tide-NETK: "Delta könnte
die Sachen auf dem Live-Board vorlesen, warum macht er das nicht?").

Befund: Der Nutzer-Turn ging per Folge-Kontext an den Agenten (address by=context), das
Delta-Gate (relay.RelayAgent._operator_gate) sah einen aktiven Operator (say_vor_7s) und ließ
Delta nur den Wartesatz; die Ausnahme galt nur für die enge Stand-Frage (board.is_status_question).
Im Leerlauf schwieg Delta ganz: Stufe "Auf Nachfrage" (Modus aus) spricht nie von sich aus,
auch nicht über Board-Einträge, die noch niemand vorgelesen hat.

Zwei Teile, beides Code, kein Modellurteil:
  1. asks_board: Fragen bzw. Bitten nach Board-Inhalten ("was steht auf dem Board", "lies vor",
     "was ist offen", "was macht Claude Code") beantwortet Delta immer selbst aus seinen Quellen
     (Board mit context/faq je Eintrag in den Instructions), auch wenn ein Operator aktiv ist.
     Echte Aufträge ("bau das Board neu") bleiben beim Agenten (conversation._ACTION).
  2. BoardRead: im Leerlauf (Stufe "Auf Nachfrage", niemand hat seit idle_s() gesprochen, keine
     Operator-Aussage, Mensch hört zu) liest Delta EINEN neuen, noch nicht vorgelesenen Board-
     Eintrag mit seinem Kontext vor. Nie zweimal derselbe Eintrag, nie während der Mensch
     spricht, nie bei Ton aus (relay.status_takt_tick prüft human["silent"] vorher). Die Stufe
     "Aus" schaltet auch das ab; die Takt-Stufen (1 Min, Laufend, ...) haben ihren eigenen Takt.
Logs nur Metadaten, nie Inhalte.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable
from dataclasses import dataclass

from . import lang as call_lang
from .activity import is_noise_activity

IDLE_S = 3.0      # Gesprächsregel "nicht ins Wort fallen": so lange niemand spricht (Mensch, Delta,
                  # Operator), dann ist die Pause echt und Delta sagt den neuen Eintrag. Kein Abstand
                  # zwischen zwei Infos, nur Turn-Ende-Erkennung (VOICEHOOK_BOARDREAD_IDLE_S).
QUEUE_MAX = 40    # wartende Einträge höchstens, älteste fallen zuerst
CONTEXT_CHARS = 400
# Weniger Wakes (Kosten-Hebel 2b, Produktentscheidung 22.10.): Helfer-Einträge wecken Delta nur, wenn sie neu
# sind. Umformulierungen (Wortmenge, Jaccard >= SIMILAR, ab SIMILAR_MIN_WORDS Wörtern) desselben
# Absenders fallen weg (dieselbe Info nie zweimal). Keine Zeit-/Anzahl-Limits (Produktentscheidung 23.10.):
# kein Mindestabstand, kein Verfallen nach Wartezeit. Der Kontext (Schnappschuss) trägt alles.
SIMILAR = 0.7
SIMILAR_MIN_WORDS = 4


def idle_s() -> float:
    """VOICEHOOK_BOARDREAD_IDLE_S (Default 25 s); <= 0 = Vorlesen im Leerlauf aus."""
    try:
        return float(os.environ.get("VOICEHOOK_BOARDREAD_IDLE_S", IDLE_S))
    except (TypeError, ValueError):
        return IDLE_S


def _words(text: str) -> frozenset[str]:
    return frozenset(re.findall(r"\w+", (text or "").casefold()))


def similar(a: str, b: str) -> bool:
    """Fast gleich (Umformulierung): Jaccard der Wortmengen >= SIMILAR, beide ab
    SIMILAR_MIN_WORDS Wörtern und gleiche Zahlen; kürzere nur wortgleich (Modul A / Modul B)."""
    wa, wb = _words(a), _words(b)
    if wa == wb:
        return bool(wa)
    if min(len(wa), len(wb)) < SIMILAR_MIN_WORDS:
        return False
    if {w for w in wa if w.isdigit()} != {w for w in wb if w.isdigit()}:
        return False   # andere Nummer (PR 540 / PR 541, Schritt 2 / 3) ist ein anderer Eintrag
    return len(wa & wb) / len(wa | wb) >= SIMILAR


# ----- 1. Nachfrage nach Board-Inhalten -------------------------------------------------
_BOARD = re.compile(
    r"\bboard\w*\b|\b\w+-board\w*\b"
    r"|\b(?:lies|lese|les)\s+(?:(?:mal|mir|uns|doch|bitte|jetzt|kurz)\s+){0,3}vor\b"   # ohne Objekt
    r"|\bwas\s+(?:ist|sind)\s+(?:(?:noch|gerade|denn|jetzt|alles|so)\s+){0,2}(?:offen|drauf)\b"
    r"|\bwas\s+(?:liegt|steht|stehen)\s+(?:(?:noch|gerade|denn|jetzt|alles|so)\s+){0,2}(?:offen|an|drauf)\b"
    r"|\bwas\s+(?:(?:noch|gerade|denn|jetzt|alles)\s+){0,2}offen\s+ist\b"
    r"|\bwas\s+(?:macht|tut)\s+(?:\w+\s+){0,1}(?:claude|codex|copilot|cursor|opencode|code|agent)\b"
    r"|\bread\s+(?:(?:it|them|me|us)\s+)?out\b|\bread\s+(?:me\s+)?(?:the\s+)?(?:entries|list|items)\b"
    r"|\bwhat(?:'s|\s+is|\s+are)\s+(?:still\s+)?(?:open|pending|left)(?:\s+to\s+do)?\s*[?.!]*\s*$"
    r"|\bwhat\s+(?:is|'s)\s+(?:claude|codex|copilot|cursor|opencode)\b",
    re.IGNORECASE)

# Vorlesen bzw. "read ... out" mit Objekt nur, wenn das Objekt Board-Inhalt ist ("lies mir die
# Mail vor" ist ein Auftrag an den Agenten, Review 20.10.)
_READ = re.compile(r"\b(?:vorlesen|vorgelesen)\b|\b(?:lies|lese|les)\s+(?:\w+\s+){1,6}?vor\b"
                   r"|\bread\s+(?:\w+\s+){1,4}?out\b", re.IGNORECASE)
_READ_WHAT = re.compile(r"\b(?:board\w*|liste\w*|eintr(?:ä|ae)g\w*|eintrag\w*|status|stand|punkte|sachen"
                        r"|aufgaben|offen\w*|feed|entries|items|list)\b", re.IGNORECASE)


# Agentennamen mit Verb-Wort ("Claude Code") sind kein Auftrag ("code" steht in _ACTION)
_AGENT_NAME = re.compile(r"\b(?:claude|cursor|vs)\s+code\b", re.IGNORECASE)


def asks_board(text: str | None) -> bool:
    """Fragt bzw. bittet der Mensch um Board-Inhalte (vorlesen, was offen ist, was ein Agent
    macht)? Ein echter Bau-/Änder-Auftrag ist es nie (der geht an den Agenten)."""
    from .conversation import _ACTION  # noqa: PLC0415

    t = text or ""
    hit = _BOARD.search(t) or (_READ.search(t) and _READ_WHAT.search(t))
    return bool(hit) and not _ACTION.search(_AGENT_NAME.sub(" ", t))


# ----- 2. Leerlauf: einen neuen Eintrag vorlesen ----------------------------------------
@dataclass
class Entry:
    kind: str                 # "doing" | "open" | "done" | "helper"
    text: str
    who: str | None = None    # Label (Agent bzw. Helfer)
    op: str | None = None     # Identität des Operators
    context: str | None = None
    src: str | None = None    # Art im Board (doing/open/done), auch bei Helfern
    at: float | None = None   # Uhr beim Eintreffen (Helfer-Höchstalter)

    @property
    def done(self) -> bool:
        return (self.src or self.kind) == "done"

    def same_as(self, other: Entry) -> bool:
        """Umformulierung desselben Absenders mit derselben Fertig-Art."""
        return (self.op == other.op and self.who == other.who and self.done == other.done
                and similar(self.text, other.text))

    @property
    def key(self) -> tuple[str, str | None, str]:
        return (self.kind, self.op, " ".join(self.text.split()).casefold())


def _meta_context(board: dict) -> dict[tuple[str, str], str]:
    out: dict[tuple[str, str], str] = {}
    for m in board.get("meta") or []:
        if isinstance(m, dict) and m.get("context") and m.get("item"):
            out[(str(m.get("kind")), str(m["item"]))] = str(m["context"])[:CONTEXT_CHARS]
    return out


class BoardRead:
    """Wartende, noch nicht vorgelesene Board-Einträge eines Raums (je Worker-Job)."""

    def __init__(self, clock: Callable[[], float]) -> None:
        self._clock = clock
        self._q: list[Entry] = []
        self._read: set = set()
        self._said: list[Entry] = []   # gelesene Helfer-Einträge (Umformulierungen erkennen)

    def note_board(self, board: dict | None, op: str | None = None, who: str | None = None,
                   *, helper: bool = False) -> None:
        """Board eines Agenten bzw. Helfers (normalisiert, board.normalize_board): neue Einträge
        (doing, offen, erledigt) hinten an; ein neues doing ersetzt ein ungelesenes altes."""
        if not board:
            return
        ctx = _meta_context(board)
        items = ([("doing", board["doing"])] if board.get("doing") else []) + \
            [("open", t) for t in board.get("open") or []] + [("done", t) for t in board.get("done") or []]
        for kind, text in items:
            if not text or is_noise_activity(text):
                continue
            e = Entry("helper" if helper else kind, text, who, op, ctx.get((kind, text)), kind, self._clock())
            if e.key in self._read or any(x.key == e.key for x in self._q):
                continue
            if helper and any(e.same_as(x) for x in (*self._said, *self._q)):
                continue
            if kind == "doing" and not helper:
                self._q = [x for x in self._q if not (x.kind == "doing" and x.op == op)]
            self._q.append(e)
        del self._q[:-QUEUE_MAX]

    def mark_read(self, kind: str, text: str, op: str | None = None) -> None:
        """Schon gesagt (Takt, Solo-Stream, Operator): nie mehr im Leerlauf."""
        k = (kind, op, " ".join((text or "").split()).casefold())
        self._read.add(k)
        self._q = [x for x in self._q if x.key != k and not (x.kind == kind and x.key[2] == k[2])]

    def drop(self, covered: Callable[[str], bool]) -> None:
        """Einträge, die ein Operator schon selbst gesagt hat (covered(text)), fallen weg."""
        keep = []
        for x in self._q:
            if covered(x.text):
                self._read.add(x.key)
            else:
                keep.append(x)
        self._q = keep

    def pending(self) -> list[Entry]:
        return list(self._q)

    def pick(self, quiet_since: float | None) -> Entry | None:
        """Leerlauf lang genug (seit quiet_since niemand gesprochen, >= idle_s()): den ältesten
        wartenden Eintrag nehmen und als gelesen merken; sonst None."""
        lim = idle_s()
        if lim <= 0 or not self._q or quiet_since is None or self._clock() - quiet_since < lim:
            return None
        e = self._q[0]
        self._q.remove(e)
        self._read.add(e.key)
        if e.kind == "helper":
            self._said = [*self._said[-(QUEUE_MAX - 1):], e]
        return e


_KIND = {"doing": "macht gerade", "open": "offen", "done": "erledigt", "helper": "Helfer-Board"}
_KIND_EN = {"doing": "doing now", "open": "open", "done": "done", "helper": "helper board"}


def instruction(e: Entry, name: str | None) -> str:
    """Turn-Instruktion (statustakt.TAKT_MARK2, höchstens zwei Sätze): genau dieser eine
    Eintrag, mit seinem Kontext in eigenen Worten; Solo Ich-Form, sonst dritte Person mit Label."""
    from . import solo as solo_mode  # noqa: PLC0415
    from .guide import agent_refs  # noqa: PLC0415
    from .statustakt import _RULES, _RULES_EN, TAKT_MARK2, _helper_ref  # noqa: PLC0415

    en = call_lang.is_en()
    kind = (_KIND_EN if en else _KIND).get(e.kind, e.kind)
    if e.kind == "helper":
        whose = _helper_ref(e.who, en)
        person = "third person" if en else "dritte Person"
    elif solo_mode.first_person():
        whose = "your board" if en else "deinem Board"
        person = "first person (I)" if en else "Ich-Form"
    else:
        whose = agent_refs(e.who or name)["nom"]
        person = "third person" if en else "dritte Person"
    if en:
        ctx = (f" Background to it (only to understand it, say it in your own words): \"{e.context}\"."
               if e.context else "")
        return (f"{TAKT_MARK2} It is quiet. On your own, tell the user now, in their language and in "
                f"the {person}, at most two short sentences about exactly this one entry from the "
                f"board ({whose}, {kind}): \"{e.text}\".{ctx} {_RULES_EN}")
    ctx = (f" Hintergrund dazu (nur zum Verstehen, sag es in eigenen Worten): \"{e.context}\"."
           if e.context else "")
    return (f"{TAKT_MARK2} Es ist gerade still. Erzähl dem Nutzer jetzt von dir aus, in seiner Sprache "
            f"und in der {person}, in höchstens zwei kurzen Sätzen genau diesen einen Eintrag vom "
            f"Board ({whose}, {kind}): \"{e.text}\".{ctx} {_RULES}")
