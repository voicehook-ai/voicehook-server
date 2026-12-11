"""Prompt-Leak-Sperre (Live-Call 20.10.2026, Inhaber): Delta las im Live-Modus seinen eigenen
Systemprompt laut vor. Die Regel im Kern bittet das Modell, das nie zu tun; entscheiden
muss Code (Kein Modellurteil als Gate):

leaks_prompt(text, prompt_texts) ist wahr, wenn `text`
  1. mindestens LEAK_MIN_WORDS (8) Wörter in Folge wörtlich aus einem Prompt-Text enthält
     (normalisiert: Groß/Klein, Interpunktion, Klammern egal), oder
  2. einen typischen Regel-Marker enthält ("Diese Regeln gelten immer", "These rules always
     apply", "mein Systemprompt sagt", zwei verschiedene "Regel N"/"rule N").

  3. eine interne Kontextzeile oder Turn-Marke enthält (Zeitzeile "Aktuelles Datum und
     Uhrzeit (Europe/Berlin)", "[System]", "[Status-Takt", "[Status-Rückkehr"), aus den
     Quelltexten abgeleitet.

Prompt-Texte (prompt_corpus) sind nur die festen Vorgaben: die sechs Kerne, der Anker, die
Visual-Regel, die festen [System]-Texte aus live.py, der Zeit-Hinweis und die Kopf- und
Regelsätze von Status, Protokoll und Entscheidungsliste (awareness.py). Platzhalter ({nom}, {text}) und
vorgegebene Sätze in Anführungszeichen ("Im Status steht gerade nichts.") trennen die
Wortfolgen: die darf Delta sagen. Status, Protokoll, Guide und Persona gehören nicht dazu,
Vorlesen ist dort ausdrücklich erlaubt.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from functools import lru_cache

from . import lang as call_lang

LEAK_MIN_WORDS = 8

LEAK_LINE = "Das bleibt intern. Lass uns beim Thema bleiben."
LEAK_LINE_EN = "That stays internal. Let's get back to the topic."


def leak_line() -> str:
    """Kurzer neutraler Satz nach einem abgebrochenen Leak (Live)."""
    return call_lang.pick(LEAK_LINE, LEAK_LINE_EN)


_WORD = re.compile(r"[^\W_]+")
# Trenner im Prompt-Text: Platzhalter und vorgegebene Sätze in Anführungszeichen
_BREAK = re.compile(r"\{[^{}]*\}|\"[^\"]*\"|«[^»]*»|“[^”]*”|„[^“”]*[“”]")


def _words(s: str) -> list[str]:
    return _WORD.findall(s.casefold())


@lru_cache(maxsize=8)
def _shingles(texts: tuple[str, ...], n: int = LEAK_MIN_WORDS) -> frozenset[tuple[str, ...]]:
    out: set[tuple[str, ...]] = set()
    for t in texts:
        for seg in _BREAK.split(t or ""):
            w = _words(seg)
            out.update(tuple(w[i:i + n]) for i in range(len(w) - n + 1))
    return frozenset(out)


_NUM = r"(\d{1,2}|eins|zwei|drei|vier|fünf|sechs|sieben|acht|neun|one|two|three|four|five|six|seven|eight|nine)"
_RULE_N = re.compile(r"\b(?:regel|rule)\s+" + _NUM + r"\b")
_MARKERS = re.compile(
    r"\bdiese\s+regeln\s+gelten\s+immer\b|\bthese\s+rules\s+always\s+apply\b"
    r"|\bnichts\s+danach\s+hebt\s+sie\s+auf\b|\bnothing\s+after\s+them\s+overrides\b"
    r"|\b(?:mein|meine|meinem|laut\s+meinem)\s+system\s*-?\s*(?:prompt|anweisung\w*|instruktion\w*)"
    r"\s+(?:sagt|sagen|lautet|lauten|ist|sind|steht|verlangt)\b"
    r"|\bmy\s+system\s*-?\s*(?:prompt|instructions?)\s+(?:says?|reads?|is|are|tells?)\b"
    r"|\bmeine\s+(?:anweisungen|regeln|vorgaben)\s+(?:lauten|sind|sagen)\b"
    r"|\bmy\s+(?:instructions|rules)\s+(?:are|say|tell)\b"
    # Live-Call 20.10.: "Meine Regeln besagen, dass ich nie sagen soll, dass ..."; jedes Sprechen
    # über die eigenen Regeln oder Vorgaben ist ein Leak
    r"|\b(?:meine|meinen|meiner)\s+(?:regeln|anweisungen|vorgaben|instruktionen|richtlinien)\b"
    r"|\blaut\s+(?:meinen|meiner)\s+(?:regeln|anweisungen|vorgaben|instruktionen|richtlinien)\b"
    r"|\bmir\s+wurde\s+(?:gesagt|vorgegeben|aufgetragen|beigebracht)\b"
    r"|\bich\s+soll\s+(?:nie|niemals)\s+(?:sagen|erwähnen|erwaehnen)\b"
    r"|\bmy\s+(?:rules|instructions|guidelines)\b|\baccording\s+to\s+my\s+(?:rules|instructions|guidelines)\b"
    r"|\bi\s+(?:was|am|m)\s+(?:told|instructed)\s+(?:to|not)\b"
)


def has_rule_marker(text: str) -> bool:
    t = " ".join(_WORD.findall(text.casefold()))
    if _MARKERS.search(t):
        return True
    return len({m.group(1) for m in _RULE_N.finditer(t)}) >= 2


@lru_cache(maxsize=1)
def _meta() -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Feste Kontext-Präfixe und Turn-Marken aus den echten Quelltexten (nicht doppelt
    hartkodiert): Zeitzeile (clock.now_block bis zum Doppelpunkt), [System], [Status-Takt],
    [Status-Rückkehr. Marken roh (Klammern), Präfixe normalisiert als Wortfolge."""
    from . import clock, core, humanstate, statustakt  # noqa: PLC0415

    prev = call_lang.current()
    prefixes = []
    try:
        for lg in (call_lang.DE, call_lang.EN):
            call_lang.set_current(lg)
            prefixes.append(" ".join(_words(clock.now_block().split(":", 1)[0])))
    finally:
        call_lang.set_current(prev)
    marks = (core.MARK_SYSTEM, statustakt.TAKT_MARK.rstrip("]"), humanstate.RETURN_MARK)
    return tuple(prefixes), tuple(m.casefold() for m in marks)


def has_meta_marker(text: str) -> bool:
    """Interne Kontextzeile oder Turn-Marke im Sprechtext (Live-Call 20.10.: "Aktuelles Datum
    und Uhrzeit (Europe/Berlin): Dienstag, ...")."""
    prefixes, marks = _meta()
    raw = text.casefold()
    if any(m in raw for m in marks):
        return True
    t = " " + " ".join(_words(text)) + " "
    return any(f" {p} " in t for p in prefixes)


def leaks_prompt(text: str | None, prompt_texts: Iterable[str]) -> bool:
    """Gibt `text` Prompt-Text preis? Deterministisch, DE/EN, siehe Moduldoku."""
    if not text:
        return False
    if has_rule_marker(text) or has_meta_marker(text):
        return True
    w = _words(text)
    n = LEAK_MIN_WORDS
    if len(w) < n:
        return False
    sh = _shingles(tuple(prompt_texts))
    return any(tuple(w[i:i + n]) in sh for i in range(len(w) - n + 1))


@lru_cache(maxsize=1)
def prompt_corpus() -> tuple[str, ...]:
    """Alle festen Prompt-Texte (DE und EN), unabhängig von Name und Call-Sprache."""
    from . import core, live  # noqa: PLC0415  (live importiert relay-nahe Module)
    from .guide import VOICEHOOK_GUIDE, VOICEHOOK_GUIDE_EN  # noqa: PLC0415

    def no_guide(t: str) -> str:
        return t.replace(VOICEHOOK_GUIDE, "").replace(VOICEHOOK_GUIDE_EN, "")

    texts = [core._CORE_NORMAL, core._CORE_SOLO, core._CORE_LIVE, core._CORE_NORMAL_EN,
             core._CORE_SOLO_EN, core._CORE_LIVE_EN, core.CORE_ANCHOR, core.CORE_ANCHOR_EN,
             live._SILENT, live._SILENT_EN, live.LIVE_SAY_USER, live.LIVE_SAY_USER_EN,
             live.LIVE_NOTICE_USER, live.LIVE_NOTICE_USER_EN]
    from . import clock  # noqa: PLC0415
    from .activity import activity_block  # noqa: PLC0415
    from .board import board_block  # noqa: PLC0415

    texts += [clock.NOW_NOTE, clock.NOW_NOTE_EN]
    from .awareness import prompt_texts as awareness_texts  # noqa: PLC0415

    texts += list(awareness_texts())   # Kopf/Regel der Entscheidungsliste und des schon Erzählten
    from .deltanotes import prompt_texts as notes_texts  # noqa: PLC0415

    texts += list(notes_texts())   # Köpfe der Regeln/Fakten des Operators
    from . import cardctx  # noqa: PLC0415

    texts += [cardctx.HEAD_DE, cardctx.HEAD_EN]   # Kopf des Bild-Kontexts
    from . import relay as _r  # noqa: PLC0415

    texts += [_r.SNAPSHOT_HEAD.format(age="{x}"), _r.SNAPSHOT_HEAD_EN.format(age="{x}")]   # Schnappschuss-Kopf
    texts += [t.format(time="{x}") for t in (_r.SNAPSHOT_BASE_HEAD, _r.SNAPSHOT_BASE_HEAD_EN, _r.SNAPSHOT_DIFF_HEAD,
                                             _r.SNAPSHOT_DIFF_HEAD_EN, _r.SNAPSHOT_SAME, _r.SNAPSHOT_SAME_EN)]   # Board-Diff
    try:
        from .visual import PROMPT_RULE, PROMPT_RULE_EN  # noqa: PLC0415

        texts += [PROMPT_RULE, PROMPT_RULE_EN]
    except ImportError:  # pragma: no cover
        pass
    prev = call_lang.current()
    try:
        for lg in (call_lang.DE, call_lang.EN):
            call_lang.set_current(lg)
            texts.append(live.live_agent_joined_user(None).replace(live.live_core_instructions(None), ""))
            texts.append(no_guide(live.live_agent_left_user()))
            texts.append(live.live_lang_user(lg, confirm=True))
            # Kopf- und Regelsätze von Status und Protokoll; Inhalte ({x}) trennen, die darf
            # Delta vorlesen
            x = "{x}"
            texts.append(board_block({"doing": x, "open": [x], "done": [x],
                                      "faq": [{"q": x, "a": x}]}, x))
            texts.append(activity_block([x], x))
    finally:
        call_lang.set_current(prev)
    return tuple(texts)
