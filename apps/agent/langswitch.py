"""Call-Sprache im laufenden Call umschalten (Bug 17.10.2026, Raum orbit-solid-quartz-J4PQ).

Vorher schaltete ein laufender Call nie um: der Worker las vh.lang einmal beim Job-Start
(STT, TTS, Prompt), der Umschalter im Browser galt erst ab dem nächsten Call, und auf
"sprich Deutsch" antwortete Delta frei ("call language switched to German"), während
Deepgram weiter Englisch hörte und Bridge-Agenten weiter "Speak English" bekamen.

Jetzt gibt es EINEN Besitzer, den Worker des Raums:
- Auslöser: Umschalter im Browser (Datenpaket TOPIC_LANG {lang}, nur von Menschen) oder
  ein kurzer Sprachbefehl ("sprich Deutsch", "switch to English"; parse_lang, der CODE
  erkennt die Phrase, kein Modellurteil).
- request(): schreibt vh.lang in die Raum-Metadaten (UpdateRoomMetadata, andere Schlüssel
  wie vh.ac bleiben), Deutsch ausdrücklich ({"vh.lang":"de"}). Angewendet wird hier nichts.
- on_metadata(): reagiert auf room_metadata_changed (auch auf den eigenen Schreibvorgang)
  und ruft apply(lang) genau einmal je echtem Wechsel, serialisiert, der letzte Stand
  gewinnt. apply stellt im Worker STT, TTS, Prompt, Operator-Stimmen und den
  Operator-Kontext um (worker.py).
LiveKit hält die Metadaten: Browser, Bridge/MCP (bridge_routes.wire_context), ein
Re-Dispatch und ein Rejoin lesen dieselbe Quelle. Logs ohne Inhalte, nur Sprache und Weg.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
from collections.abc import Awaitable, Callable

from . import lang as call_lang

logger = logging.getLogger("voicehook.langswitch")

TOPIC_LANG = "delta.lang"   # Browser -> Worker {lang} | {get: true}; Worker -> Menschen {lang, via}
SHORT_MAX = 8

_DE = re.compile(r"\b(?:deutsch|german)\b")
_EN = re.compile(r"\b(?:englisch|english)\b")
# Umschalt-Absicht: ein Verb ("sprich", "switch", "stell um", "mach weiter") oder das Wort
# Sprache/language. Ein nacktes "auf Englisch bitte" reicht nicht: das ist meist die Antwort
# auf eine Rückfrage ("In welcher Sprache soll die Mail sein?") und gehört dem Agenten.
_CUE = re.compile(
    r"\b(?:sprich|sprecht|sprechen|rede|reden|red|umstellen|umschalten|stell|stelle"
    r"|schalte|schalt|wechsel|wechsle|wechseln|weiter|weitermachen|switch|speak|talk|change"
    r"|continue|go|use|sprache|language)\b")
# Höfliche Bitte als Frage ("Kannst du bitte Englisch sprechen?", "Could we switch to
# German?"): Modalverb + Umschalt-Verb. "Sprichst du Deutsch?" bleibt eine Frage.
_MODAL = re.compile(
    r"\b(?:kannst|können|koennen|könntest|koenntest|könnten|koennten|sollen|wollen|würdest"
    r"|wuerdest|can|could|would|will|shall)\b")
_ALLOWED = frozenset([
    "bitte", "mal", "doch", "jetzt", "ab", "nun", "wieder", "lieber", "einfach", "gut", "also",
    "delta", "hey", "ok", "okay", "du", "wir", "uns", "mit", "lass", "lasst", "mach", "mache",
    "mir", "die", "den", "der", "call", "anruf", "gespräch", "gespraech", "um", "auf",
    "in", "zu", "nach", "ich", "möchte", "moechte", "gerne", "gern", "danke", "ja",
    "sofort", "nur", "noch", "dann",
    "please", "now", "from", "on", "the", "this", "call", "conversation", "to", "in", "into",
    "you", "we", "us", "with", "me", "i", "want", "like", "just", "let's", "lets", "let",
    "again", "instead", "s", "thanks", "yes", "back", "only", "then", "alright", "ahead",
])
_WORD = re.compile(r"[\wäöüß']+", re.UNICODE)


def parse_lang(text: str | None) -> str | None:
    """Kurzer Umschaltbefehl -> "de" | "en", sonst None.

    Eng gefasst wie uivoice.parse_ui: höchstens SHORT_MAX Wörter, genau eine Zielsprache,
    ein Umschalt-Verb, sonst nur Füllwörter; als Frage nur mit Modalverb (Bitte). "Kannst du
    Deutsch?", "Sprichst du Englisch?", "Wie heißt das auf Englisch?", "Auf Englisch bitte"
    (Antwort an einen Agenten) oder "Englisch ist schwer" lösen nichts aus."""
    if not isinstance(text, str):
        return None
    t = " ".join(text.lower().replace("’", "'").split())
    question = "?" in t
    t = " ".join(re.sub(r"[.!?,;:]+", " ", t).split())
    words = _WORD.findall(t)
    if not words or len(words) > SHORT_MAX:
        return None
    de, en = bool(_DE.search(t)), bool(_EN.search(t))
    if de == en:
        return None
    if not _CUE.search(t):
        return None
    if question and not _MODAL.search(t):  # Frage nur als Bitte mit Modalverb
        return None
    rest = t
    for pat in (_CUE, _MODAL, _DE, _EN):
        rest = pat.sub(" ", rest)
    if any(w not in _ALLOWED for w in _WORD.findall(rest)):
        return None
    return call_lang.DE if de else call_lang.EN


def confirm_sentence(lang: str) -> str:
    """Fester Satz in der NEUEN Sprache (gesprochen mit der neuen Stimme)."""
    return "Okay, from now on we speak English." if lang == call_lang.EN else "Okay, ab jetzt sprechen wir Deutsch."


def merge_metadata(old: object, lang: object) -> str:
    """Raum-Metadaten mit neuer Sprache; andere Schlüssel (vh.ac, ...) bleiben. vh.lang
    steht immer drin, auch für Deutsch: der Browser schaltet nur bei gesetztem Schlüssel."""
    data: dict = {}
    if isinstance(old, str) and old.strip():
        with contextlib.suppress(ValueError):
            parsed = json.loads(old)
            if isinstance(parsed, dict):
                data = parsed
    data[call_lang.META_KEY] = call_lang.normalize(lang) or call_lang.DEFAULT
    return json.dumps(data, separators=(",", ":"))


class LangSwitch:
    """Ein Raum, ein Worker-Job. `write(metadata)` schreibt die Raum-Metadaten (Worker:
    ctx.api.room.update_room_metadata), `apply(lang)` stellt die Pipeline um."""

    def __init__(self, room, *, write: Callable[[str], Awaitable[object]],  # noqa: ANN001
                 apply: Callable[[str], Awaitable[None]], current: str | None = None) -> None:
        self.room = room
        self._write = write
        self._apply = apply
        self.applied = call_lang.normalize(current) or call_lang.from_room_metadata(
            getattr(room, "metadata", "") or "")
        self._lock = asyncio.Lock()
        self.last_via = ""   # Weg des letzten eigenen Wechsels (ui | voice)

    def room_lang(self) -> str:
        return call_lang.from_room_metadata(getattr(self.room, "metadata", "") or "")

    async def request(self, lang: object, via: str) -> bool:
        """Wechsel anstoßen (Metadaten schreiben). True = geschrieben oder schon so."""
        new = call_lang.normalize(lang)
        if not new:
            return False
        if new == self.room_lang() and new == self.applied:
            logger.info("[lang-switch] %s schon aktiv (via=%s)", new, via)
            return True
        meta = merge_metadata(getattr(self.room, "metadata", "") or "", new)
        self.last_via = via
        try:
            await self._write(meta)
        except Exception as e:  # noqa: BLE001
            logger.warning("[lang-switch] metadata %s via=%s: %s", new, via, type(e).__name__)
            return False
        logger.info("[lang-switch] request %s via=%s", new, via)
        # Ereignis kommt über room_metadata_changed; ist die lokale Kopie schon neu (Fake,
        # schnelle Rückmeldung), sofort anwenden. sync() ist idempotent.
        await self.sync()
        return True

    async def sync(self) -> None:
        """Sprache aus den Metadaten anwenden, wenn sie sich geändert hat (letzter Stand)."""
        async with self._lock:
            new = self.room_lang()
            if new == self.applied:
                return
            old, self.applied = self.applied, new
            logger.info("[lang-switch] apply %s -> %s", old, new)
            try:
                await self._apply(new)
            except Exception as e:  # noqa: BLE001
                logger.warning("[lang-switch] apply %s: %s", new, type(e).__name__)

    def on_metadata(self, *_args: object) -> None:
        """room_metadata_changed-Handler (synchron, startet sync als Task)."""
        with contextlib.suppress(RuntimeError):
            asyncio.get_running_loop().create_task(self.sync())
