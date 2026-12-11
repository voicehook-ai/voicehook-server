"""Eigene Stimme pro Operator (Normal-Modus), Produktentscheidung 06.10.2026.

Im Call mit Delta plus mehreren Agenten (Claude, DeepSeek, ...) spricht jeder Sprecher
mit eigener Stimme. Delta behält die Session-TTS (VOICEHOOK_TTS_VOICE, Default Charon);
jeder Operator bekommt eine Google-Chirp3-HD-Stimme derselben Sprache:

- Wunschstimme per Teilnehmer-Attribut `vh.voice` (CLI `--voice`, Bridge-Join `voice`),
  Kurzname ("Puck") oder voller Name ("de-DE-Chirp3-HD-Puck"). Ungültig oder gleich
  Deltas Stimme oder schon von einem anderen Operator im Raum belegt: Fallback.
- Sonst automatisch nach Rangfolge (Produktentscheidung 07.10.2026, Chirp3-HD-Bewertung im Call):
  erst die Favoriten FAVORITE_VOICES (Leda, Zephyr, Orus), dann die erlaubte Restliste;
  die erste freie gewinnt (nie Deltas, nie eine von einem anderen Operator im Raum belegte).
  Der erste Agent im Raum bekommt also Leda, der zweite Zephyr, der dritte Orus.
  BLOCKED_VOICES (Fenrir, Aoede, Despina, Sulafat) werden nie automatisch vergeben, als
  Wunschstimme bleiben sie erlaubt.
  Kompromiss: Bis 07.10. kam die Stimme aus sha256(identity), gedacht als "gleiche Stimme
  pro Agent über Calls". Die Bridge-Identität trägt aber ein Zufallssuffix je Beitritt
  (claude-devbox-9044, -5f6e, ...), stabil war das also nie. Jetzt zählt die Rangfolge im
  Raum; wer über Calls gleich klingen will, setzt `--voice` (vh.voice).

Beitrittsgruß (Bug 07.10.2026): Die Bridge schickt `--greet` als operator.say direkt nach
dem Connect. Das Datenpaket kam beim Worker bis zu 3 s VOR dem participant_connected an,
livekit lieferte es mit participant=None, der Gruß lief ohne Besitzer über Deltas
Session-TTS (Charon, Männerstimme), die Operator-Stimme wurde erst danach vergeben.
SenderGate hält Pakete eines noch nicht angekündigten Absenders zurück, bis er im Raum ist
(höchstens UNKNOWN_SENDER_WAIT_S), und reicht sie dann mit dem echten Teilnehmer weiter.

Gesprochen wird über `session.say(text, audio=...)`: livekit-agents 1.8.3 spielt dann die
übergebenen Frames statt `tts_node` (agent_activity._tts_task_impl, `audio is None`-Zweig),
Transkript und Unterbrechung laufen unverändert über den Text. Kosten: nur die
synthetisierten Zeichen wie bei Deltas eigener TTS; eine TTS-Instanz je Stimme, Kanal beim
Beitritt vorgewärmt (ListVoices, nicht abrechenbar). TTS-Metriken jeder Instanz gehen als
`metrics_collected` in die Session, damit Kostenanzeige und Wallet sie zählen.

Solo (solo.py, Produktentscheidung 20.10.2026): JEDER Agent im Call hat seine eigene Stimme, Delta spricht
für ihn in der Ich-Form. Der erste Agent (`lead`) spricht über Deltas Session-TTS (Wunsch oder
Deltas eigene: kein Wechsel beim Beitritt, Bug 19.10.); worker._solo_voice stellt sie auf ihn.
Jeder weitere Agent bekommt wie im Normal-Modus eine eigene, freie Stimme (nie Deltas, nie
belegt) und spricht über seine eigene TTS. Geht der Lead, wird der nächste Agent Lead und
behält seine Stimme (die Session-TTS folgt ihm). Rejoin desselben Agenten (Bridge-Identität
mit neuem Zufallssuffix, `agent_key`) bekommt im Call seine Stimme zurück, wenn sie frei ist.

Live-Modus (Gemini Live): eine Stimme je Session (speech_config beim Session-Start), der
Operator-Text wird von Gemini selbst gesprochen. Siehe docs/OPERATOR-PROTOCOL.md.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import logging
import re
from collections.abc import AsyncIterator, Callable
from typing import Any

from . import solo as solo_mode

log = logging.getLogger("voicehook.opvoice")

# Höchstens so lange wartet ein Paket eines noch unbekannten Absenders auf dessen
# participant_connected (live 07.10.: bis 2,9 s Abstand), danach wie bisher ohne Besitzer.
UNKNOWN_SENDER_WAIT_S = 5.0

# Google Cloud TTS Chirp3-HD, Stimmnamen (für alle Chirp3-HD-Sprachen gleich, de-DE inkl.)
CHIRP3_HD_VOICES: tuple[str, ...] = (
    "Achernar", "Achird", "Algenib", "Algieba", "Alnilam", "Aoede", "Autonoe", "Callirrhoe",
    "Charon", "Despina", "Enceladus", "Erinome", "Fenrir", "Gacrux", "Iapetus", "Kore",
    "Laomedeia", "Leda", "Orus", "Puck", "Pulcherrima", "Rasalgethi", "Sadachbia",
    "Sadaltager", "Schedar", "Sulafat", "Umbriel", "Vindemiatrix", "Zephyr", "Zubenelgenubi",
)
# Automatische Vergabe (Produktentscheidung 07.10.2026): Favoriten in dieser Reihenfolge, dann "mittel"
# (Kore 6/10, Puck), dann die übrigen, noch unbewerteten. Gesperrt: Fenrir 4/10, Aoede 4/10
# ("lispelt"), Despina ("metallisch, roboterartig"), Sulafat ("nicht die Stimme").
FAVORITE_VOICES: tuple[str, ...] = ("Leda", "Zephyr", "Orus")
MEDIUM_VOICES: tuple[str, ...] = ("Kore", "Puck")
BLOCKED_VOICES: frozenset[str] = frozenset({"Fenrir", "Aoede", "Despina", "Sulafat"})
AUTO_VOICES: tuple[str, ...] = FAVORITE_VOICES + MEDIUM_VOICES + tuple(
    v for v in CHIRP3_HD_VOICES
    if v not in FAVORITE_VOICES and v not in MEDIUM_VOICES and v not in BLOCKED_VOICES
)
_BY_LOWER = {v.lower(): v for v in CHIRP3_HD_VOICES}
# Geschlecht der Chirp3-HD-Stimmen, Quelle: https://docs.cloud.google.com/text-to-speech/docs/chirp3-hd
# (Tabelle "Voice options", Name/Gender, live geprüft 22.10.2026: 14 Female, 16 Male, 0 Abweichungen),
# nur für die Stimmenauswahl, nie für die Anrede (Produktentscheidung 05.11.2026: Anrede neutral).
FEMALE_VOICES: frozenset[str] = frozenset({
    "Achernar", "Aoede", "Autonoe", "Callirrhoe", "Despina", "Erinome", "Gacrux", "Kore",
    "Laomedeia", "Leda", "Pulcherrima", "Sulafat", "Vindemiatrix", "Zephyr",
})
MALE_VOICES: frozenset[str] = frozenset(CHIRP3_HD_VOICES) - FEMALE_VOICES


ENV_OWN_VOICES = "VOICEHOOK_OPERATOR_OWN_VOICES"


def own_voices_enabled() -> bool:
    """Eigene Stimme je Agent nur noch bewusst (Produktentscheidung 28.10.: "ich wähle eine Stimme, aber Delta
    und Router sprechen verschieden"). Standard: die Stimmenwahl des Menschen bzw. Deltas Stimme
    gilt für ALLE Sprecher im Call; Agenten laufen über Deltas Session-TTS. Wer spricht, zeigt das
    Transkript. VOICEHOOK_OPERATOR_OWN_VOICES=1 = alter Weg (eigene Stimme je Agent)."""
    import os

    return os.environ.get(ENV_OWN_VOICES, "").strip().lower() in ("1", "on", "true", "ja")


def voice_gender(voice: str | None) -> str | None:
    """"f" | "m" für eine Chirp3-HD- oder eigene Stimme (Kurz- oder Vollname, jede Sprache),
    sonst None."""
    s = (voice or "").strip()
    from . import selfhost_tts  # noqa: PLC0415  eigene Stimme: Geschlecht der Stimme

    own = selfhost_tts.voice_of_full(s) or selfhost_tts.voice_of_short(s)
    if own is not None:
        return own.gender
    name = _BY_LOWER.get(s.rsplit("-", 1)[-1].lower()) if "-Chirp3-HD-" in s else _BY_LOWER.get(s.lower())
    if name is None:
        return None
    return "f" if name in FEMALE_VOICES else "m"


_BRIDGE_SUFFIX = re.compile(r"-bridge-[0-9a-f]{4,}$")


def agent_key(identity: str) -> str:
    """Stabiler Schlüssel eines Agenten über Rejoins: Bridge-Identität ohne Zufallssuffix
    ("claude-bridge-9044" -> "claude"), sonst die Identität selbst (CLI, explizite identity)."""
    return _BRIDGE_SUFFIX.sub("", identity or "") or (identity or "")
_FULL = re.compile(r"^([a-z]{2}-[A-Z]{2})-Chirp3-HD-([A-Za-z]+)$")


def delta_voice() -> str:
    """Deltas Session-Stimme in der Call-Sprache (voice.session_voice, lang.py)."""
    from .voice import session_voice

    return session_voice()


def voice_lang(full: str) -> str:
    return "-".join(full.split("-")[:2]) if "-" in full else "de-DE"


def normalize_voice(raw: str | None, lang: str | None = None) -> str | None:
    """Kurz- oder Vollname -> "de-DE-Chirp3-HD-<Name>", sonst None (ungültig/leer).

    `lang` Default: Sprache von Deltas Stimme (gleiche Sprache wie die Session)."""
    s = (raw or "").strip()
    if not s:
        return None
    lang = lang or voice_lang(delta_voice())
    m = _FULL.match(s)
    if m:
        name = _BY_LOWER.get(m.group(2).lower())
        return f"{m.group(1)}-Chirp3-HD-{name}" if name and m.group(1) == lang else None
    name = _BY_LOWER.get(s.lower())
    return f"{lang}-Chirp3-HD-{name}" if name else None


def voice_short(full: str | None) -> str | None:
    """Kurzname einer Stimme ("de-DE-Chirp3-HD-Charon" -> "Charon") fürs join-Ergebnis;
    schon ein Kurzname bleibt, Unbekanntes -> None."""
    s = (full or "").strip()
    if not s:
        return None
    m = _FULL.match(s)
    name = _BY_LOWER.get(m.group(2).lower()) if m else _BY_LOWER.get(s.lower())
    return name


def pick_voice(identity: str, taken: set[str], *, wish: str | None = None,
               delta: str | None = None, solo: bool = False) -> str:
    """Stimme für `identity`: Wunsch, wenn gültig, nicht Deltas und frei; sonst die erste
    freie in AUTO_VOICES (Favoriten zuerst, nie Deltas, nie eine belegte, nie gesperrt).

    solo (Lead-Agent im Solo-Raum, solo.py): Delta spricht als dieser Agent über die
    Session-TTS (Bug 19.10.: Gruß Männerstimme, danach Frauenstimme). Gültiger Wunsch gilt
    (auch Deltas), sonst Deltas eigene Stimme: kein Wechsel beim Beitritt, auch nicht
    gegenüber dem, was Delta vorher allein gesagt hat. Weitere Agenten im Solo-Raum wählen
    mit solo=False (eigene Stimme, OperatorVoices.assign).

    `identity` bestimmt die Wahl nicht mehr (Rangfolge statt sha256, siehe Moduldoku)."""
    delta = delta or delta_voice()
    lang = voice_lang(delta)
    want = normalize_voice(wish, lang)
    if solo:
        return want or delta
    if want and want != delta and want not in taken:
        return want
    ranked = [f"{lang}-Chirp3-HD-{v}" for v in AUTO_VOICES]
    allowed = [v for v in ranked if v != delta]
    for full in allowed:
        if full not in taken:
            return full
    # mehr Operatoren als erlaubte Stimmen: reihum teilen (nie Deltas, nie gesperrt)
    return allowed[len(taken) % len(allowed)]


def plan_voice(existing: list[tuple[str, str | None]], identity: str,
               wish: str | None = None, *, delta: str | None = None,
               solo: bool = False) -> tuple[str, str | None, bool]:
    """Welche Stimme der Worker dem beitretenden `identity` gäbe, OHNE den Call anzufassen.

    Reine Vorhersage fürs join-Ergebnis (bridge/MCP/CLI): dieselbe SSOT wie der Worker
    (OperatorVoices.sync + assign), nachgespielt über pick_voice, aber ohne Nebenwirkung und
    ohne den Prozess-Solo-Schalter anzufassen. `existing` sind die schon anwesenden Operatoren
    in Beitrittsreihenfolge als (identity, vh.voice-Wunsch), `identity`/`wish` der neue (am
    Ende). Delta-Stimme wie im Call (session_voice, Default Charon). `solo`: der erste Operator
    im Raum ist der Lead (spricht über Deltas Session-TTS, Wunsch oder Deltas eigene).

    Rückgabe (voice, wish, reassigned): die zugewiesene Chirp3-HD-Stimme (voller Name), der
    normalisierte Wunsch (oder None) und ob sie vom Wunsch abweicht (Wunsch belegt oder =
    Delta-Stimme im Nicht-Lead). Der Worker bleibt die letzte Instanz; bei gleichen Eingaben
    deckt sich die Vorhersage mit seiner Vergabe (pick_voice ist deterministisch)."""
    delta = delta or delta_voice()
    order = [(i, w) for i, w in existing if i != identity] + [(identity, wish)]
    lead = order[0][0] if order else identity
    taken: set[str] = set()
    assigned = delta
    for ident, w in order:
        v = pick_voice(ident, taken, wish=w, delta=delta, solo=solo and ident == lead)
        taken.add(v)
        if ident == identity:
            assigned = v
    want = normalize_voice(wish, voice_lang(delta))
    reassigned = bool(want) and want != assigned
    return assigned, want, reassigned


async def _transformed(text: str, transforms: Any) -> str:
    """Die Text-Transforms der Session (Markdown/Emoji raus), wie im tts_node-Pfad."""
    if not transforms:
        return text
    try:
        from livekit.agents.voice.transcription.text_transforms import _apply_text_transforms
    except Exception:  # noqa: BLE001
        return text

    async def _one():  # noqa: ANN202
        yield text
    return "".join([c async for c in _apply_text_transforms(_one(), transforms)])


async def tts_frames(tts: Any, text: str, transforms: Any = None) -> AsyncIterator[Any]:
    """Text über `tts` (Streaming-API) synthetisieren und die AudioFrames liefern."""
    text = await _transformed(text, transforms)
    stream = tts.stream()
    try:
        stream.push_text(text)
        stream.end_input()
        async for ev in stream:
            frame = getattr(ev, "frame", None)
            if frame is not None:
                yield frame
    finally:
        aclose = getattr(stream, "aclose", None)
        if aclose is not None:
            try:
                await aclose()
            except Exception as e:  # noqa: BLE001
                log.debug("[opvoice] stream close: %s", e)


# Satzgrenze: . ! ? … oder Zeilenumbruch, danach Leerraum. Kürzere Stücke als
# SENTENCE_MIN_CHARS hängen am nächsten ("z. B.", "Ja. Fertig."): weniger TTS-Anfragen,
# keine Mini-Sätze mit eigener Satzmelodie.
_SENT_END = re.compile(r"(?<=[.!?\u2026])\s+|\n+")
SENTENCE_MIN_CHARS = 20


def split_sentences(text: str) -> list[str]:
    """Aussage in Sätze für die satzweise Synthese; VOICEHOOK_TTS_LAZY=0: ein Stück."""
    from .ttscache import lazy_enabled

    t = (text or "").strip()
    if not t:
        return []
    if not lazy_enabled():
        return [t]
    out: list[str] = []
    buf = ""
    for part in _SENT_END.split(t):
        part = part.strip()
        if not part:
            continue
        buf = f"{buf} {part}" if buf else part
        if len(buf) >= SENTENCE_MIN_CHARS:
            out.append(buf)
            buf = ""
    if buf:
        if out:
            out[-1] = f"{out[-1]} {buf}"
        else:
            out.append(buf)
    return out


class _Sentence:
    """Ein Satz: aus dem Cache oder per eigenem TTS-Stream; Frames gepuffert, `frames_iter`
    liefert erst den Puffer, dann live weiter. Fertig ohne Fehler -> in den Cache."""

    def __init__(self, tts: Any, text: str, *, cache: Any = None, meter: Any = None) -> None:
        from .ttscache import tts_key

        self.text = text
        self.frames: list = []
        self.done = False
        self._ev = asyncio.Event()
        self._key = (*tts_key(tts), text)
        self._cache = cache
        self.task: asyncio.Task | None = None
        hit = cache.get(self._key) if cache is not None else None
        if hit is not None:
            self.frames, self.done = list(hit), True
            if meter is not None:
                meter.cached += len(text)
            return
        if meter is not None:  # Google rechnet die gesendeten Zeichen ab, auch bei Abbruch
            meter.synth += len(text)
        self.task = asyncio.get_running_loop().create_task(self._run(tts))

    async def _run(self, tts: Any) -> None:
        ok = False
        try:
            async for f in tts_frames(tts, self.text):
                self.frames.append(f)
                self._ev.set()
            ok = True
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            log.warning("[opvoice] tts: %s", e)
        finally:
            self.done = True
            self._ev.set()
            if ok and self._cache is not None:
                self._cache.put(self._key, self.frames)

    def cancel(self) -> None:
        if self.task is not None and not self.task.done():
            self.task.cancel()

    async def frames_iter(self) -> AsyncIterator[Any]:
        i = 0
        while True:
            if i < len(self.frames):
                yield self.frames[i]
                i += 1
                continue
            if self.done:
                return
            self._ev.clear()
            if i < len(self.frames) or self.done:
                continue
            await self._ev.wait()


class SpeechAudio:
    """Audio einer Aussage, satzweise und spät synthetisiert (Kosten-Hebel 3, 22.10.2026).

    Vorher ging die ganze Aussage beim Abspielen bzw. schon beim Vorab-Synthetisieren auf
    einmal an die TTS: verworfene, ersetzte oder nach Satz 1 unterbrochene Aussagen kosteten
    alle Zeichen. Jetzt: Satz i wird synthetisiert, wenn er dran ist; Satz i+1 startet, sobald
    der erste Frame von Satz i abgeholt ist (Vorab-Synthese nur des nächsten Satzes, keine
    Lücke zwischen den Sätzen). Bricht livekit die Wiedergabe ab (Generator zu), werden
    laufende Synthesen gestoppt; Sätze danach kosten nichts.

    `first=True` (Vorab-Synthese der nächsten Aussage in der Queue): nur Satz 1 sofort.
    `tail`: Wiedergabe ist beim letzten Satz (OperatorVoices.tail_reached, relay
    _prefetch_next startet dann erst die Vorab-Synthese der nächsten Aussage)."""

    def __init__(self, tts: Any, text: str, transforms: Any = None, *, cache: Any = None,
                 meter: Any = None, first: bool = False,
                 on_play: Callable[[SpeechAudio], None] | None = None,
                 on_tail: Callable[[SpeechAudio], None] | None = None) -> None:
        self.text = text
        self._tts, self._transforms = tts, transforms
        self._cache, self._meter = cache, meter
        self._on_play, self._on_tail = on_play, on_tail
        self._sents: list[str] | None = None
        self._parts: list[_Sentence | None] = []
        self._closed = False
        self.tail = False
        self.finished = False
        self._prep: asyncio.Task | None = None
        if first:
            self._prep = asyncio.get_running_loop().create_task(self._start_first())

    async def _sentences(self) -> list[str]:
        if self._sents is None:
            sents = split_sentences(await _transformed(self.text, self._transforms))
            if self._sents is None:
                self._sents = sents
                self._parts = [None] * len(sents)
                if self._meter is not None:
                    self._meter.requested += sum(len(s) for s in sents)
        return self._sents

    def _part(self, i: int) -> _Sentence | None:
        if self._closed or i >= len(self._parts):
            return None
        if self._parts[i] is None:
            self._parts[i] = _Sentence(self._tts, self._sents[i], cache=self._cache, meter=self._meter)
        return self._parts[i]

    async def _start_first(self) -> None:
        if await self._sentences():
            self._part(0)

    def audio(self) -> AsyncIterator[Any]:
        """Frames für session.say(audio=...); meldet den Wiedergabestart (on_play)."""
        if self._on_play is not None:
            self._on_play(self)
        return self._gen()

    async def _gen(self) -> AsyncIterator[Any]:
        cur: tuple[int, int] | None = None
        try:
            sents = await self._sentences()
            n = len(sents)
            for i in range(n):
                part = self._part(i)
                if part is None:
                    return
                if i == n - 1:
                    self._mark_tail()
                cur, ahead = (i, 0), False
                async for f in part.frames_iter():
                    if not ahead and i + 1 < n:
                        self._part(i + 1)   # Lookahead: nächster Satz, sobald dieser klingt
                        ahead = True
                    cur = (i, cur[1] + 1)   # an die Wiedergabe übergeben
                    yield f
                if not ahead and i + 1 < n:
                    self._part(i + 1)
                if self._meter is not None:
                    self._meter.heard += len(sents[i])
                cur = None
        finally:
            if cur is not None and self._meter is not None and self._sents:
                part = self._parts[cur[0]] if cur[0] < len(self._parts) else None
                total = len(part.frames) if part is not None else 0
                if total:
                    self._meter.heard += len(self._sents[cur[0]]) * min(cur[1], total) // total
            self.finished = True    # Abbruch: kein on_tail, die Queue entscheidet neu (_on_done)
            self.cancel()

    def _mark_tail(self) -> None:
        if self.tail:
            return
        self.tail = True
        if self._on_tail is not None:
            try:
                self._on_tail(self)
            except Exception as e:  # noqa: BLE001
                log.debug("[opvoice] on_tail: %s", e)

    def cancel(self) -> None:
        self._closed = True
        if self._prep is not None and not self._prep.done():
            self._prep.cancel()
        for p in self._parts:
            if p is not None:
                p.cancel()


Prefetch = SpeechAudio  # alter Name (Vorab-Synthese der nächsten Aussage)


class OperatorVoices:
    """Stimmen der Operatoren eines Raums (eine Instanz je Worker-Job, Normal-Modus).

    `tts_factory(voice)` baut die TTS (Default voice.build_tts), `on_metrics(ev)` bekommt
    die TTS-Metriken (Worker: an die Session weiterreichen, sonst fehlen sie in den Kosten)."""

    def __init__(self, *, tts_factory: Callable[[str], Any] | None = None,
                 on_metrics: Callable[[Any], None] | None = None, warm: bool = True,
                 delta: str | None = None) -> None:
        self._factory = tts_factory
        self._on_metrics = on_metrics
        self._warm = warm
        self.delta = delta or delta_voice()
        self.by_identity: dict[str, str] = {}
        self._tts: dict[str, Any] = {}
        # Solo (Moduldoku): Agent, für den Deltas Session-TTS spricht, und die zuletzt
        # vergebene Stimme je Agent (agent_key) für den Rejoin im selben Call.
        self.lead: str | None = None
        self._sticky: dict[str, str] = {}
        # Deltas Session-TTS (Worker setzt sie): Operatoren ohne eigene Stimme (Absender
        # unbekannt) laufen darüber, damit auch sie vorab synthetisiert werden können.
        self.default_tts: Any = None
        self.transforms: Any = None  # session.options.tts_text_transforms
        # Wunschstimme (vh.voice) einer Identität (Worker: aus den Teilnehmer-Attributen).
        # Für Absender, die sprechen, bevor sie als Operator vergeben sind (tts_for).
        self.wish_of: Callable[[str], str | None] | None = None
        # Kosten-Hebel 3 (ttscache.py): Satz-Cache nur dieses Calls (Speicher, nie Platte),
        # Zeichenzähler, die gerade spielende Aussage und der Rückruf "letzter Satz klingt"
        # (relay: Vorab-Synthese der nächsten Aussage erst dann).
        from .ttscache import AudioCache, TtsMeter, cache_enabled

        self.cache: AudioCache | None = AudioCache() if cache_enabled() else None
        self.meter = TtsMeter()
        self.on_tail: Callable[[], None] | None = None
        self._playing: SpeechAudio | None = None

    def _build(self, voice: str) -> Any:
        if self._factory is not None:
            return self._factory(voice)
        from .voice import build_tts

        return build_tts(voice=voice)

    def assign(self, identity: str, wish: str | None = None) -> str:
        """Stimme vergeben (idempotent; ein geänderter gültiger Wunsch wird übernommen)."""
        cur = self.by_identity.get(identity)
        taken = {v for i, v in self.by_identity.items() if i != identity}
        want = normalize_voice(wish, voice_lang(self.delta))
        if cur is not None and (want is None or want == cur):
            return cur
        solo = solo_mode.is_solo()
        if solo and (self.lead is None or self.lead not in self.by_identity):
            self.lead = identity
        prev = self._sticky.get(agent_key(identity)) if solo else None
        if solo and identity != self.lead and prev and prev not in taken and want in (None, prev):
            voice = prev  # Rejoin desselben Agenten: seine Stimme von vorhin
        else:
            voice = pick_voice(identity, taken, wish=wish, delta=self.delta,
                               solo=solo and identity == self.lead)
        self.by_identity[identity] = voice
        if solo:
            self._sticky[agent_key(identity)] = voice
        log.info("[opvoice] %s -> %s%s", identity, voice, " (Wunsch)" if want == voice else "")
        self._ensure_tts(voice)
        return voice

    def release(self, identity: str) -> None:
        self.by_identity.pop(identity, None)
        if identity == self.lead:  # Solo: der nächste anwesende Agent spricht über die Session-TTS
            self.lead = next(iter(self.by_identity), None)

    def sync(self, operators: dict[str, str | None]) -> None:
        """Anwesende Operatoren {identity: vh.voice}: neue vergeben, gegangene freigeben."""
        for ident in list(self.by_identity):
            if ident not in operators:
                self.release(ident)
        for ident, wish in operators.items():
            self.assign(ident, wish)

    def relang(self, delta: str | None = None) -> None:
        """Call-Sprache gewechselt (langswitch.py): Deltas Stimme neu, jeder Operator behält
        seinen Sprecher in der neuen Sprache ("de-DE-Chirp3-HD-Leda" -> "en-US-...-Leda")."""
        self.delta = delta or delta_voice()
        loc = voice_lang(self.delta)
        for ident, v in list(self.by_identity.items()):
            m = _FULL.match(v)
            if not m or m.group(1) == loc:
                continue
            nv = f"{loc}-Chirp3-HD-{m.group(2)}"
            self.by_identity[ident] = nv
            self._ensure_tts(nv)
        for key, v in list(self._sticky.items()):
            m = _FULL.match(v)
            if m and m.group(1) != loc:
                self._sticky[key] = f"{loc}-Chirp3-HD-{m.group(2)}"

    def set_delta(self, delta: str) -> list[str]:
        """Deltas Stimme im Call gewählt (Burger-Menü, deltavoice.py): Operatoren mit genau
        dieser Stimme bekommen neu eine freie (nie Deltas). -> umgestellte Identitäten."""
        self.delta = delta
        moved = [ident for ident, v in self.by_identity.items() if v == delta]
        for ident in moved:
            self.by_identity.pop(ident, None)
            self.assign(ident, self.wish_of(ident) if self.wish_of is not None else None)
        return moved

    def voice_for(self, identity: str | None) -> str | None:
        return self.by_identity.get(identity) if identity else None

    def _ensure_tts(self, voice: str) -> Any:
        tts = self._tts.get(voice)
        if tts is not None:
            return tts
        try:
            tts = self._build(voice)
        except Exception as e:  # noqa: BLE001 — ohne TTS spricht Deltas Stimme (Fallback)
            log.warning("[opvoice] TTS %s: %s", voice, e)
            return None
        self._tts[voice] = tts
        if self._on_metrics is not None:
            on = getattr(tts, "on", None)
            if callable(on):
                try:
                    on("metrics_collected", self._on_metrics)
                except Exception as e:  # noqa: BLE001
                    log.debug("[opvoice] metrics hook: %s", e)
        if self._warm:
            from .voice import warm_tts

            warm_tts(tts)
        return tts

    def tts_for(self, identity: str | None) -> Any:
        """TTS des Operators; ohne eigene Stimme Deltas Session-TTS (falls gesetzt).

        Eine Stimme je Sprecher ab dem ersten Wort (Bug 19.10.):
        - Solo, Lead-Agent oder Absender unbekannt: Deltas Session-TTS. Delta spricht als
          der Agent (worker._solo_voice stellt sie auf dessen Stimme), Gruß, says,
          Füllsätze und Ansagen laufen damit über DIESELBE TTS.
        - Solo, jeder weitere Agent: seine eigene Stimme (Produktentscheidung 20.10.), wie im Normal-Modus.
        - Absender bekannt, aber noch ohne Stimme (Gruß vor der Vergabe in sync, z. B.
          Attribute später als das Paket): jetzt vergeben statt Deltas Stimme."""
        voice = self.voice_for(identity)
        if voice is None and identity:
            voice = self.assign(identity, self.wish_of(identity) if self.wish_of is not None else None)
        if self.default_tts is not None and not own_voices_enabled():
            return self.default_tts   # eine Stimme für alle Sprecher (Produktentscheidung 28.10.)
        if solo_mode.is_solo() and self.default_tts is not None and (not identity or identity == self.lead):
            return self.default_tts
        tts = self._ensure_tts(voice) if voice is not None else None
        return tts if tts is not None else self.default_tts

    def _speech(self, tts: Any, text: str, *, first: bool = False) -> SpeechAudio:
        return SpeechAudio(tts, text, self.transforms, cache=self.cache, meter=self.meter,
                           first=first, on_play=self._play, on_tail=self._tail)

    def _play(self, sa: SpeechAudio) -> None:
        self._playing = sa

    def _tail(self, sa: SpeechAudio) -> None:
        if sa is self._playing and self.on_tail is not None:
            self.on_tail()

    def tail_reached(self) -> bool:
        """Darf die nächste Aussage vorab synthetisiert werden? Erst wenn die spielende beim
        letzten Satz ist (oder vorbei); VOICEHOOK_TTS_LAZY=0: immer (alter Pfad)."""
        from .ttscache import lazy_enabled

        p = self._playing
        return not lazy_enabled() or p is None or p.tail or p.finished

    def audio_for(self, identity: str | None, text: str) -> AsyncIterator[Any] | None:
        """Frames für `text` in der Stimme des Operators, None = livekit-Pfad (tts_node)."""
        tts = self.tts_for(identity)
        return self._speech(tts, text).audio() if tts is not None else None

    def prefetch(self, identity: str | None, text: str) -> SpeechAudio | None:
        """Vorab-Synthese der nächsten Aussage: nur ihr erster Satz (SpeechAudio first)."""
        tts = self.tts_for(identity)
        if tts is None:
            return None
        with contextlib.suppress(RuntimeError):  # keine laufende Loop
            return self._speech(tts, text, first=True)
        return None


class SenderGate:
    """Datenpakete eines Absenders, den der Raum noch nicht kennt, zurückhalten.

    livekit (rtc Room._on_room_event, data_packet_received) sucht den Absender in
    remote_participants; fehlt er (Paket vor participant_connected), kommt das Paket mit
    participant=None und die Identität geht verloren. Der Gate umhüllt _on_room_event der
    Raum-Instanz, merkt sich für genau dieses Paket die Identität und hält es, bis der
    Teilnehmer da ist (dann echter Teilnehmer, Stimmen sind vergeben) oder bis `max_wait`
    um ist (dann unverändert, wie bisher). Spätere Pakete desselben Absenders überholen ein
    gehaltenes nie. Ohne _on_room_event (andere livekit-Version): alles wie bisher."""

    def __init__(self, room: Any, *, max_wait: float = UNKNOWN_SENDER_WAIT_S) -> None:
        self._room = room
        self.max_wait = max_wait
        self._unknown: str | None = None  # Identität des Pakets, das gerade verteilt wird
        self._held: dict[str, asyncio.Task] = {}
        self._joined: dict[str, asyncio.Event] = {}
        orig = getattr(room, "_on_room_event", None)
        if not callable(orig):
            return

        def _on_room_event(event: Any) -> None:
            ident = None
            with contextlib.suppress(Exception):
                if event.WhichOneof("message") == "data_packet_received":
                    ident = event.data_packet_received.participant_identity or None
            if ident is None or ident in (getattr(room, "remote_participants", None) or {}):
                orig(event)
                return
            self._unknown = ident
            try:
                orig(event)
            finally:
                self._unknown = None

        room._on_room_event = _on_room_event

    def _participant(self, identity: str) -> Any:
        parts = getattr(self._room, "remote_participants", None) or {}
        return parts.get(identity)

    def on_connected(self, participant: Any) -> None:
        """participant_connected: wartende Pakete dieses Absenders freigeben."""
        ev = self._joined.get(getattr(participant, "identity", None) or "")
        if ev is not None:
            ev.set()

    def dispatch(self, handler: Callable[[Any], Any], packet: Any) -> asyncio.Task:
        """Statt create_task(handler(packet)): Paket ggf. halten (synchron aus data_received
        aufrufen, dort ist die Identität eines unbekannten Absenders gemerkt)."""
        p = getattr(packet, "participant", None)
        ident = getattr(p, "identity", None) if p is not None else self._unknown
        prev = self._held.get(ident) if ident else None
        if p is not None and (prev is None or prev.done()):
            return asyncio.create_task(handler(packet))
        if not ident:  # Server-SDK-Paket, kein Absender: wie bisher
            return asyncio.create_task(handler(packet))
        task = asyncio.create_task(self._run(handler, packet, ident, prev, p is None))
        self._held[ident] = task
        task.add_done_callback(lambda t: self._held.pop(ident, None)
                               if self._held.get(ident) is t else None)
        return task

    async def _run(self, handler: Callable[[Any], Any], packet: Any, ident: str,
                   prev: asyncio.Task | None, unknown: bool) -> None:
        if prev is not None and not prev.done():
            with contextlib.suppress(Exception, asyncio.CancelledError):
                await asyncio.shield(prev)
        if unknown:
            p = self._participant(ident)
            if p is None:
                ev = self._joined.setdefault(ident, asyncio.Event())
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(ev.wait(), self.max_wait)
                self._joined.pop(ident, None)
                p = self._participant(ident)
            if p is not None:
                with contextlib.suppress(Exception):
                    packet = dataclasses.replace(packet, participant=p)
                log.info("[opvoice] Paket von %s gehalten bis zum Beitritt", ident)
            else:
                log.warning("[opvoice] Absender %s nach %.1f s unbekannt, Paket ohne Besitzer",
                            ident, self.max_wait)
        await handler(packet)
