"""Fragen zum Gesprächsverlauf: Delta antwortet aus dem Transkript, nie aus Status oder Erinnerung
(Live-Bugs 27.10.2026, Call drift-swift-ivory-9B93).

1. Inhaber: "Kannst du wiederholen, was ich machen soll?" und danach "Sag's doch einfach noch mal".
   Delta antwortete mit Helfer-Status ("Mein Helfer dev-3 prüft ..."), nicht mit der Ansage.
2. Inhaber: "Was hab ich als Allererstes in diesem Call gesagt?" Delta: "Als Allererstes hast du
   heute gefragt, was gestern gearbeitet wurde" (erfunden; erster Satz war "Ja, jetzt hör ich
   dich."). Über dem Token-Budget fasst history.py die ältesten Einträge zusammen, der erste
   Satz steht dann nicht mehr wörtlich im Kontext.

Code entscheidet, kein Modellurteil (wie updateask.py): erkennt die Frage und baut den festen
Antwortsatz aus dem vollständigen Verlauf (chat_ctx.items behält jeden Eintrag, nur Deltas Sicht
wird zusammengefasst) bzw. aus den operator.say-Sätzen. Kein Treffer: ehrlich "weiß ich nicht".
  asks_first        "was hab ich als (aller)erstes gesagt", "what did I say first"
  asks_instruction  "was soll ich machen/tun/testen" (Ende der Äußerung), "wiederhol, was ich machen soll"
  answer            fester Satz oder None (keine Verlaufsfrage)
Logs nur Metadaten, nie Inhalte.
"""

from __future__ import annotations

import re

from . import lang as call_lang

QUOTE_MAX = 400   # Zeichen je zitiertem Satz; längere Ansagen enden am letzten Satzende davor

_I = re.IGNORECASE
_FIRST = re.compile(
    r"\bwas\s+(?:hab|habe)\s+ich\s+(?:\w+\s+){0,4}(?:als\s+)?(?:aller)?erst(?:es|en)?\b[^?]{0,40}\b(?:gesagt|gefragt)"
    r"|\bwas\s+war\s+(?:mein|das)\s+(?:aller)?erste[rs]?\s+(?:satz|wort|frage)"
    r"|\bwomit\s+(?:hab|habe)\s+ich\s+(?:\w+\s+){0,3}(?:angefangen|begonnen)"
    r"|\bwhat\s+(?:did|was)\s+(?:i|the\s+first\s+thing\s+i)\s+(?:\w+\s+){0,3}(?:say|said|ask|asked)\s+(?:\w+\s+){0,3}first\b"
    r"|\bwhat\s+was\s+the\s+(?:very\s+)?first\s+thing\s+i\s+(?:said|asked)",
    _I)
_INSTR = re.compile(
    r"\bwas\s+(?:soll|sollte|muss)\s+ich\s+(?:\w+\s+){0,2}(?:machen|tun|testen|prüfen|pruefen)\s*\W*$"
    r"|\bwas\s+ich\s+(?:\w+\s+){0,2}(?:machen|tun|testen|prüfen|pruefen)\s+(?:soll|sollte|muss)\b"
    r"|\bwhat\s+(?:should|do)\s+i\s+(?:\w+\s+){0,2}(?:do|test|check)\s*\W*$"
    r"|\bwhat\s+i\s+(?:should|need\s+to|have\s+to)\s+(?:\w+\s+){0,2}(?:do|test|check)\b",
    _I)
_EITHER = re.compile(r"\b(?:oder|or)\b", _I)   # "was soll ich machen, A oder B?" ist eine Rat-Frage


def asks_first(text: str | None) -> bool:
    return bool(_FIRST.search(text or ""))


def asks_instruction(text: str | None) -> bool:
    t = text or ""
    return bool(_INSTR.search(t)) and not _EITHER.search(t)


def _role(i: object) -> str | None:
    return getattr(i, "role", None)


def _text(i: object) -> str:
    return " ".join(str(getattr(i, "text_content", None) or "").split())


def _user_texts(items: list) -> list[str]:
    return [t for i in items if getattr(i, "type", "message") == "message" and _role(i) == "user"
            and (t := _text(i)) and not t.startswith("[")]   # "[Claude] ..." = markierter Agentensatz


def _quote(text: str) -> str:
    t = text.strip()
    if len(t) <= QUOTE_MAX:
        return t
    cut = t[:QUOTE_MAX]
    end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    return cut[:end + 1] if end > 0 else cut.rstrip() + " ..."


def last_instruction(said: list[str], owners: dict[str, str] | None) -> tuple[str, str | None] | None:
    """Jüngste Ansage eines Agenten/Routers an den Menschen (operator.say), mit Sprecher."""
    for t in reversed(said or []):
        if t and t.strip():
            return t, (owners or {}).get(t)
    return None


def answer(items: list, said: list[str], owners: dict[str, str] | None = None) -> str | None:
    """Fester Antwortsatz auf eine Verlaufsfrage im letzten Nutzer-Turn, sonst None."""
    users = _user_texts(items)
    if not users:
        return None
    text, prev = users[-1], (users[-2] if len(users) > 1 else "")
    from .outfilter import asks_repeat  # noqa: PLC0415  (outfilter importiert relay-nahe Module)

    if asks_first(text):
        first = users[0] if len(users) > 1 else None
        if first is None:
            return call_lang.pick("Das ist dein erster Satz in diesem Call.",
                                  "That is the first thing you said in this call.")
        return call_lang.pick(f"Als Erstes hast du gesagt: „{_quote(first)}“",
                              f"The first thing you said was: “{_quote(first)}”")
    # "Was soll ich machen?" oder "Sag's noch mal" direkt nach so einer Frage: die Ansage wiederholen
    if asks_instruction(text) or (asks_repeat(text) and asks_instruction(prev)):
        last = last_instruction(said, owners)
        if last is None:
            return call_lang.pick("Dazu hat dir in diesem Call noch niemand etwas gesagt. Ich frage nach.",
                                  "Nobody has told you anything about that in this call yet. I'll ask.")
        line, who = last
        if who:
            return call_lang.pick(f"Noch mal, {who} sagt: {_quote(line)}", f"Again, {who} says: {_quote(line)}")
        return call_lang.pick(f"Noch mal: {_quote(line)}", f"Again: {_quote(line)}")
    return None
