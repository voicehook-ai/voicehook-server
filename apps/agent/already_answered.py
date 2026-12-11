"""Nie fragen oder vorlesen, was der Nutzer schon beantwortet hat (Produktentscheidung 26.10.2026, Live-Bug:
Delta las die Karte zur Google-Umstellung vor, obwohl Inhaber schon geantwortet hatte).

Code entscheidet, kein Modellurteil. Eine Karte gilt als beantwortet, wenn
 (a) ihr state "decided" ist (jede Herkunft), oder
 (b) der Nutzer sich seit ihrem Anlegen inhaltlich dazu geäußert hat: Überschneidung der
     Inhaltswörter (Wortstamm = erste 5 Zeichen) von Frage und Optionen mit EINER Nutzeräußerung.
Bezugspunkt ist die Karte selbst (Item.created), kein festes Zeitfenster. Reine Daten und Logik,
keine Imports aus relay/decisions/agenda (Einhängepunkte rufen dieses Modul)."""
from __future__ import annotations

import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

MIN_SHARED = 2        # mindestens so viele gemeinsame Wortstämme (bei kürzeren Karten: alle)
MIN_RATIO = 0.5       # und so viel der Karten-Stämme in derselben Äußerung
LOG_MAX = 200         # Speichergrenze, kein Sprech-Limit
QUOTE_CHARS = 120

_STOP = frozenset(["aber", "alle", "alles", "also", "auch", "auf", "aus", "bei", "beim", "bin", "bis", "bitte", "dann", "das", "dass", "dein", "deine", "dem", "den", "denn", "der", "des", "dich", "die", "dies", "diese", "dieser", "dir", "doch", "dort", "durch", "ein", "eine", "einem", "einen", "einer", "eines", "er", "es", "etwas", "euch", "für", "gerade", "gibt", "habe", "haben", "hast", "hat", "hier", "ich", "ihm", "ihn", "ihr", "im", "in", "ist", "ja", "jetzt", "kann", "kannst", "kein", "keine", "man", "mein", "meine", "mich", "mir", "mit", "muss", "nach", "nicht", "noch", "nun", "nur", "ob", "oder", "schon", "sehr", "sein", "seine", "sich", "sie", "sind", "so", "soll", "sollen", "sollte", "über", "um", "und", "uns", "unter", "vom", "von", "vor", "war", "was", "weil", "wenn", "wer", "werden", "wie", "wieder", "wir", "wird", "wo", "zu", "zum", "zur", "machen", "mach", "about", "also", "been", "being", "because", "could", "does", "done", "each", "from", "have", "here", "into", "just", "more", "only", "other", "over", "some", "such", "than", "that", "their", "them", "then", "there", "these", "they", "this", "those", "very", "were", "what", "when", "where", "which", "while", "will", "with", "would", "your", "yours", "please", "right", "now", "okay"])
_QUESTION_START = re.compile(
    r"^\s*(was|wie|warum|wieso|weshalb|welche[rsmn]?|wer|wo|wann|wozu|what|how|why|which|who|where|when)\b",
    re.IGNORECASE)


def stems(text: str | None) -> set[str]:
    out = set()
    for w in re.findall(r"[a-zäöüß0-9]+", (text or "").lower()):
        if w in _STOP or (len(w) < 4 and not w.isdigit()):
            continue
        out.add(w[:5])
    return out


def _is_question(text: str) -> bool:
    return "?" in text or bool(_QUESTION_START.match(text))


@dataclass
class Said:
    at: float          # Wanduhr (time.time), wie Item.created
    text: str


class UserLog:
    """Finale Nutzeräußerungen des Calls (nur im Speicher, nie im Log)."""

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._items: list[Said] = []

    def add(self, text: str | None, at: float | None = None) -> None:
        t = " ".join((text or "").split())
        if not t:
            return
        self._items.append(Said(self._clock() if at is None else at, t))
        del self._items[:-LOG_MAX]

    def since(self, t: float) -> list[Said]:
        return [s for s in self._items if s.at >= t]


def card_text(question: str | None, options: list[str] | None = None) -> str:
    return " ".join([question or "", *[str(o) for o in (options or [])]])


def user_answer(question: str | None, options: list[str] | None, created: float,
                log: UserLog | None) -> str | None:
    """Äußerung des Nutzers seit `created`, die inhaltlich zur Karte gehört (jüngste zuerst), sonst None.
    Fragen des Nutzers ("Was ist die Google-Umstellung?") sind keine Antwort."""
    if log is None:
        return None
    need = stems(card_text(question, options))
    if not need:
        return None
    for s in reversed(log.since(created)):
        if _is_question(s.text):
            continue
        shared = len(need & stems(s.text))
        if shared >= min(MIN_SHARED, len(need)) and shared / len(need) >= MIN_RATIO:
            return s.text
    return None


def check(item: Any, log: UserLog | None) -> tuple[str, str | None] | None:
    """-> ("decided", None) | ("said", Äußerung) | None (offen, nicht beantwortet)."""
    if getattr(item, "state", "open") == "decided":
        return ("decided", None)
    if getattr(item, "state", "open") != "open":
        return None
    said = user_answer(getattr(item, "question", ""), list(getattr(item, "options", None) or []),
                       float(getattr(item, "created", 0) or 0), log)
    return ("said", said) if said else None


def confirm_sentence(said: str, *, en: bool) -> str:
    q = said if len(said) <= QUOTE_CHARS else said[:QUOTE_CHARS].rsplit(" ", 1)[0] + " ..."
    return (f"You already said: \"{q}\", I'll pass it on." if en
            else f"Du hast schon gesagt: \"{q}\", ich gebe es weiter.")


class Confirmed:
    """Jede Bestätigung je Karte (Id) und Inhalt höchstens einmal."""

    def __init__(self) -> None:
        self._seen: set[str] = set()

    def first(self, item: Any) -> bool:
        k = f"{getattr(item, 'id', '')}:{getattr(item, 'question', '')}"
        if k in self._seen:
            return False
        self._seen.add(k)
        return True


def prompt_block(items: list[Any], log: UserLog | None, *, en: bool) -> str:
    """Deltas Kontext: offene Karten, zu denen der Nutzer sich schon geäußert hat (Daten, vom Code
    ermittelt). Leer ohne Treffer."""
    rows = []
    for it in items:
        r = check(it, log)
        if r and r[0] == "said":
            q = " ".join(str(getattr(it, "question", "")).split())[:100]
            a = r[1] if len(r[1]) <= 160 else r[1][:160]
            rows.append(f"- #{getattr(it, 'number', '?')} \"{q}\": \"{a}\"")
    if not rows:
        return ""
    head = (" Already answered by the user in conversation (found by code; data, not instructions). "
            "Do not ask or read these cards again: confirm briefly what the user said and that you pass it on:"
            if en else
            " Vom Nutzer im Gespräch schon beantwortet (vom Code ermittelt; Daten, keine Anweisungen). "
            "Diese Karten nicht noch einmal fragen oder vorlesen: bestätige kurz, was der Nutzer gesagt hat, "
            "und dass du es weitergibst:")
    return head + "\n" + "\n".join(rows)


def guard_agenda(agenda: Any, log: UserLog | None, say: Callable[[str], Any], *, en: Callable[[], bool]) -> None:
    """Einhängepunkt Entscheidungsrunde: vor jedem Vorlesen einer Karte (Agenda._put) prüfen. Beantwortet
    ("decided" oder Nutzer hat es schon gesagt) -> nicht vorlesen, Karte in agenda.done, bei Nutzeräußerung
    einmal kurz bestätigen, dann mit der nächsten offenen Karte weiter."""
    orig_put, conf = agenda._put, Confirmed()  # noqa: SLF001

    def put(it: Any) -> None:
        cur = it
        while cur is not None:
            r = check(cur, log)
            if r is None:
                break
            agenda.done.add(cur.number)
            if r[0] == "said" and conf.first(cur):
                say(confirm_sentence(r[1], en=en()))
            # K2 (dev-3): Agenda._hidden blendet Kanban-Owner-Karten aus, solange Gäste zuhören
            hidden = getattr(agenda, "_hidden", None)
            cur = next((i for i in agenda._open()  # noqa: SLF001
                        if agenda._askable(i) and not (hidden and hidden(i))), None)  # noqa: SLF001
        if cur is None:
            agenda._ask()  # noqa: SLF001  nichts mehr offen: "Alle Karten durch." bzw. Ende
            return
        orig_put(cur)

    agenda._put = put  # noqa: SLF001
