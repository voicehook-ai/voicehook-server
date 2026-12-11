"""Eigene Stimme (experimentell): selbst gehostete TTS als zusätzliche Wahl für Deltas Stimme.

Standard bleibt Google Chirp3-HD (voice.py). Diese Stimmen gibt es nur, wenn der Server sie
kennt: VOICEHOOK_SELFHOST_TTS_URL (Basis-URL des Sprachservers, ohne /v1) UND
VOICEHOOK_SELFHOST_TTS_KEY (Bearer-Key) gesetzt. Ohne beides: keine Auswahl, keine Wirkung,
Verhalten wie bisher (enabled() False, deltavoice.parse lehnt die Namen ab, voice.session_tts
gibt die Google-TTS unverändert zurück).

Server: OpenAI-kompatibles POST <URL>/v1/audio/speech (vLLM-Omni speech_api) mit
{model, input, voice, language, task_type, response_format: "pcm", stream: true,
stream_format: "audio"}: rohes PCM s16le mono 24 kHz, gestreamt. "stream": true ist Pflicht:
ohne liefert vLLM-Omni v0.18 das Audio erst am Satzende (gemessen 1,55 s erstes Byte statt
0,29 s, reißt FIRST_AUDIO_TIMEOUT_S bei langen Sätzen). Ab v0.30 heißt stream: true ohne
stream_format SSE, darum beide Felder: stream + stream_format "audio" = rohes PCM in beiden. Das livekit-openai-Plugin kann `language` nicht
mitschicken (ohne "German" rät das Modell die Sprache), darum ein eigener schlanker Client.
Lautheit je Satz angeglichen (selfhost_loudness.py, nur Qwen, Abschalter
VOICEHOOK_SELFHOST_TTS_LOUDNESS=0). Text wird vorher deutsch normalisiert (normalize_de.py), nur auf diesem Pfad.

Rückfall auf Google, damit nie Stille entsteht:
- Health-Gate: GET <URL>/health (kurzer Timeout, Ergebnis HEALTH_TTL_OK_S / HEALTH_TTL_DOWN_S
  gecacht, im Hintergrund erneuert). Solange der Server nicht gesund ist (Kaltstart ca. 4 Min,
  gestoppt, nicht erreichbar), spricht direkt Google, ohne Wartezeit. Wird er gesund,
  schaltet der nächste Satz automatisch auf die eigene Stimme.
- Je Satz livekit tts.FallbackAdapter([selfhost, google]): Fehler, HTTP-Status oder kein
  erstes Audio binnen FIRST_AUDIO_TIMEOUT_S -> derselbe Satz kommt von Google, das Gate geht
  auf "down". Erster Fehler in Folge: sofort neuer Health-Check im Hintergrund, ist der
  Server gesund, probiert schon der nächste Satz wieder die eigene Stimme (ein einzelner
  Ausreißer hält nicht HEALTH_TTL_DOWN_S lang alles auf Google). Ab dem zweiten Fehler in
  Folge bleibt das Gate HEALTH_TTL_DOWN_S zu (kein Timeout-Aufschlag auf jedem Satz);
  erstes Audio eines Satzes setzt die Fehlerserie zurück.
- Google spricht dabei eine Stimme gleichen Geschlechts (GOOGLE_FALLBACK).

Wirkung im Call: Deltas Session-TTS ist dann RoutedTTS (wrap). update_options(voice_name=...)
mit einem Selfhost-Namen ("de-DE-Selfhost-serena") schaltet auf den Selfhost-Pfad, ein
Chirp3-HD-Name zurück auf Google pur (wie bisher). Operator-Stimmen bleiben Google.
Logs nur Metadaten (Stimme, Status, Dauer in ms, Fehlertyp), nie Text.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from . import selfhost_loudness as loudness

log = logging.getLogger("voicehook.selfhost_tts")

ENV_URL = "VOICEHOOK_SELFHOST_TTS_URL"
ENV_KEY = "VOICEHOOK_SELFHOST_TTS_KEY"
ENV_MODEL = "VOICEHOOK_SELFHOST_TTS_MODEL"
ENV_FIRST_AUDIO = "VOICEHOOK_SELFHOST_TTS_FIRST_AUDIO_S"
# Ungefährer Preis in US-Dollar je Stunde Rechenzeit (z. B. "0.7"); leer/ungültig -> kein Hinweis.
ENV_PRICE_HINT = "VOICEHOOK_SELFHOST_TTS_PRICE_HINT"
DEFAULT_MODEL = "Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice"
QWEN = "qwen"
SAMPLE_RATE = 24000
# Warm gemessen 0,07 s erstes Audio, 8 parallel 0,12 s: 1,5 s ist großzügig und doch kurz
# genug, dass ein hängender Server den Satz nicht spürbar verzögert (danach spricht Google).
FIRST_AUDIO_TIMEOUT_S = 1.5
# Jitter-Puffer (Produktentscheidung 28.10., die eigene Stimme knisterte und brach mitten im Wort ab): der Server liefert
# knapp in Echtzeit, jeder Netzruckler riss die Wiedergabe. Vor dem ersten Push so viel Audio
# sammeln (VOICEHOOK_SELFHOST_TTS_PREBUFFER_MS, Standard 600), danach nur ganze 16-bit-Samples.
ENV_PREBUFFER = "VOICEHOOK_SELFHOST_TTS_PREBUFFER_MS"
PREBUFFER_MS = 600.0   # Research 28.10.: 500-700 ms
HEALTH_TIMEOUT_S = 2.0
HEALTH_TTL_OK_S = 30.0
HEALTH_TTL_DOWN_S = 10.0
# So viele Satz-Fehler in Folge lösen sofort einen neuen Health-Check aus (Gate kann gleich
# wieder auf); danach bleibt es HEALTH_TTL_DOWN_S zu.
RETRY_AFTER_FAILS = 1

SHORT_PREFIX = "self-"      # Kurzname in Seite/Konto: "self-serena"
FULL_TAG = "-Selfhost-"     # voller Name: "de-DE-Selfhost-serena" (Sprache vorn wie Chirp3-HD)


@dataclass(frozen=True)
class Voice:
    id: str        # Sprecher-ID des Modells
    label: str     # Anzeigename
    gender: str    # "f" | "m"
    backend: str = QWEN   # QWEN (GPU-Automatik oder VOICEHOOK_SELFHOST_TTS_URL)
    speaker: str = ""     # Sprechername fürs Modell, leer = id
    langs: tuple[str, ...] = ()   # leer = jede Sprache des Calls
    clip: bool = False    # Hörprobe liegt unter web/audio/voices/<lang>/self-<id>.mp3

    @property
    def model_voice(self) -> str:
        return self.speaker or self.id


# Eingebaute Sprecher des Modells (Apache-2.0), Reihenfolge = Anzeige.
VOICES: tuple[Voice, ...] = (
    Voice("serena", "Serena", "f"), Voice("vivian", "Vivian", "f"),
    Voice("ono_anna", "Ono Anna", "f"), Voice("sohee", "Sohee", "f"),
    Voice("uncle_fu", "Uncle Fu", "m"), Voice("ryan", "Ryan", "m"),
    Voice("aiden", "Aiden", "m"), Voice("eric", "Eric", "m"), Voice("dylan", "Dylan", "m"),
)
_BY_ID = {v.id: v for v in VOICES}


def _voice(vid: str | None) -> Voice | None:
    """Eingebauter Sprecher oder eigene geklonte Stimme (own_voice, Power, G8ZUZRBp)."""
    v = _BY_ID.get(vid or "")
    if v is not None:
        return v
    from . import own_voice  # noqa: PLC0415

    return Voice(vid, own_voice.label(vid), own_voice.gender(vid)) if vid and own_voice.known(vid) else None
# Google-Rückfall je Geschlecht (Kurzname Chirp3-HD). Männlich = Deltas Standard.
GOOGLE_FALLBACK = {"f": "Kore", "m": "Charon"}
_LANG_NAME = {"de": "German", "en": "English"}


def enabled() -> bool:
    """Gibt es überhaupt eine eigene Stimme (Qwen)? Standard: aus."""
    return qwen_enabled()


def _qwen_fixed_url() -> str:
    """Feste Qwen-URL (Handbetrieb); "off" (oder "-") zählt als leer, damit der Wechsel auf die
    GPU-Automatik über den Secret-Store geht (box_env lässt leere Werte stehen)."""
    v = os.environ.get(ENV_URL, "").strip().rstrip("/")
    return "" if v.lower() in ("off", "-", "none") else v


def qwen_enabled() -> bool:
    """Nur mit Key UND (fester URL oder GPU-Automatik, selfhost_gpu.py)."""
    from . import selfhost_gpu

    if not os.environ.get(ENV_KEY, "").strip() or selfhost_gpu.qwen_switched_off():
        return False
    return bool(_qwen_fixed_url()) or selfhost_gpu.enabled()


def available(v: Voice | None) -> bool:
    if v is None:
        return False
    return qwen_enabled()


def speaks(full: str | None) -> bool:
    """Spricht die eigene Stimme die Sprache dieses vollen Namens? Sonst Google (gleiches Geschlecht)."""
    v = voice_of_full(full)
    if v is None:
        return False
    return not v.langs or lang_of_full(full or "").split("-")[0].lower() in v.langs


def _base_url() -> str:
    """Feste URL (Handbetrieb) oder die des laufenden GPU-Servers; "" = keiner läuft."""
    fixed = _qwen_fixed_url()
    if fixed:
        return fixed
    from . import selfhost_gpu

    return (selfhost_gpu.current_url() or "").rstrip("/")


def prebuffer_bytes() -> int:
    """Vorpuffer in Bytes (PCM s16le mono SAMPLE_RATE), gerade Zahl; 0 = aus."""
    try:
        ms = float(os.environ.get(ENV_PREBUFFER, "").strip() or PREBUFFER_MS)
    except ValueError:
        ms = PREBUFFER_MS
    n = int(max(0.0, ms) / 1000.0 * SAMPLE_RATE) * 2
    return n


class SampleAligner:
    """Gibt nur ganze 16-bit-Samples weiter; ein übriges Byte wartet auf das nächste Stück."""

    def __init__(self) -> None:
        self._rest = b""

    def feed(self, chunk: bytes) -> bytes:
        data = self._rest + chunk
        cut = len(data) - (len(data) % 2)
        self._rest = data[cut:]
        return data[:cut]


class StreamStats:
    """Metadaten je Satz (kein Inhalt): Erzeugung gegen Echtzeit und wo die Wiedergabe leerliefe.
    Unterlauf = beim nächsten Stück wäre das bisher Gesendete schon fertig abgespielt."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.clock, self.t_first, self.t_play = clock, clock(), None
        self.recv = self.sent = 0
        self.underruns, self.underrun_s, self.max_gap_s, self._last = 0, 0.0, 0.0, self.t_first

    def received(self, n: int) -> None:
        now = self.clock()
        self.max_gap_s = max(self.max_gap_s, now - self._last)
        self._last, self.recv = now, self.recv + n

    def emitted(self, n: int) -> None:
        now = self.clock()
        if self.t_play is None:
            self.t_play = now
        else:
            dry = (now - self.t_play) - self.sent / (2 * SAMPLE_RATE)
            if dry > 0.02:   # unter einem Opus-Rahmen ist es kein hörbares Loch
                self.underruns += 1
                self.underrun_s += dry
                self.t_play += dry   # die Wiedergabe setzt nach dem Loch neu an
        self.sent += n

    def line(self) -> str:
        audio_s = self.recv / (2 * SAMPLE_RATE)
        wall_s = self._last - self.t_first
        return (f"audio_s={audio_s:.2f} gen_s={wall_s:.2f} rtf={wall_s / audio_s if audio_s else 0:.2f} "
                f"max_gap_ms={self.max_gap_s * 1000:.0f} underruns={self.underruns} "
                f"underrun_ms={self.underrun_s * 1000:.0f}")


def _first_audio_timeout() -> float:
    try:
        return float(os.environ.get(ENV_FIRST_AUDIO, "").strip() or FIRST_AUDIO_TIMEOUT_S)
    except ValueError:
        return FIRST_AUDIO_TIMEOUT_S


# ----- Namen ------------------------------------------------------------------------------
def short_name(vid: str) -> str:
    return SHORT_PREFIX + vid


def voice_of_short(short: str | None) -> Voice | None:
    s = (short or "").strip().lower()
    return _voice(s[len(SHORT_PREFIX):]) if s.startswith(SHORT_PREFIX) else None


def is_short(short: str | None) -> bool:
    return voice_of_short(short) is not None


def is_builtin_short(short: str | None) -> bool:
    """Kurzname eines eingebauten Sprechers (keine eigene geklonte Stimme)."""
    v = voice_of_short(short)
    return v is not None and v.id in _BY_ID


def is_available_short(short: str | None) -> bool:
    """Kurzname einer eigenen Stimme, deren Server konfiguriert ist."""
    return available(voice_of_short(short))


def full_name(short: str, lang_code: str) -> str:
    """"self-serena" + "de-DE" -> "de-DE-Selfhost-serena"."""
    v = voice_of_short(short)
    if v is None:
        raise ValueError("no selfhost voice")
    return f"{lang_code}{FULL_TAG}{v.id}"


def voice_of_full(full: str | None) -> Voice | None:
    s = full or ""
    return _voice(s.split(FULL_TAG, 1)[1]) if FULL_TAG in s else None


def is_full(full: str | None) -> bool:
    return voice_of_full(full) is not None


def short_of_full(full: str) -> str:
    v = voice_of_full(full)
    return short_name(v.id) if v else full


def lang_of_full(full: str) -> str:
    return full.split(FULL_TAG, 1)[0] or "de-DE"


def google_fallback_full(full: str) -> str:
    """Chirp3-HD-Stimme gleichen Geschlechts in derselben Sprache (Rückfall)."""
    v = voice_of_full(full)
    return f"{lang_of_full(full)}-Chirp3-HD-{GOOGLE_FALLBACK[v.gender if v else 'm']}"


def choices() -> list[dict]:
    """Für die Seite (GET /api/voice/experimental): leer ohne Env."""
    out: list[dict] = []
    if qwen_enabled():
        out += [{"voice": short_name(v.id), "label": v.label, "gender": v.gender} for v in VOICES]
    return out


def price_hint() -> float | None:
    """Preishinweis für die Seite (USD je Stunde Rechenzeit) oder None (dann zeigt sie nichts)."""
    if not qwen_enabled():
        return None
    raw = os.environ.get(ENV_PRICE_HINT, "").strip().replace(",", ".")
    try:
        val = float(raw)
    except ValueError:
        return None
    return val if 0 < val < 1000 else None


# ----- Health-Gate --------------------------------------------------------------------------
class Health:
    """Ist der Server gesund? Gecacht, erneuert im Hintergrund; nie blockierend."""

    def __init__(self, url: str | Callable[[], str], key: str, *, ttl_ok: float = HEALTH_TTL_OK_S,
                 ttl_down: float = HEALTH_TTL_DOWN_S, timeout: float = HEALTH_TIMEOUT_S) -> None:
        self._url, self._key = url, key
        self.ttl_ok, self.ttl_down, self.timeout = ttl_ok, ttl_down, timeout
        self.ok = False
        self.checked_at = 0.0  # monotonic, 0 = nie
        self.fails = 0         # Sätze in Folge mit Fehler (erstes Audio setzt zurück)
        self.attempt = 0       # je geroutetem Satz +1 (begin); Probe desselben Satzes zählt nicht doppelt
        self._failed_attempt = -1
        self._task: asyncio.Task | None = None

    def fresh(self) -> bool:
        if not self.checked_at:
            return False
        return time.monotonic() - self.checked_at < (self.ttl_ok if self.ok else self.ttl_down)

    def healthy(self) -> bool:
        """Letzter bekannter Stand; ist er alt, wird im Hintergrund neu geprüft."""
        if not self.fresh():
            self.refresh()
        return self.ok

    @property
    def url(self) -> str:
        return (self._url() if callable(self._url) else self._url) or ""

    def mark_down(self) -> None:
        """Satz fehlgeschlagen. Erster Fehler in Folge: gleich neu prüfen (nächster Satz darf
        wieder, wenn gesund). Ab dem zweiten: HEALTH_TTL_DOWN_S zu."""
        if self._failed_attempt != self.attempt:
            self.fails += 1
            self._failed_attempt = self.attempt
        if self.ok:
            log.info("[selfhost-tts] down fails=%d", self.fails)
        self.ok, self.checked_at = False, time.monotonic()
        if self.fails <= RETRY_AFTER_FAILS:
            self.refresh()

    def mark_ok(self) -> None:
        self.fails = 0

    def begin(self) -> None:
        """Ein neuer Satz (bzw. Turn) geht an die eigene Stimme. Die Recovery-Probe des
        FallbackAdapters wiederholt denselben Satz; ihr Fehler zählt nicht als zweiter."""
        self.attempt += 1

    def refresh(self) -> asyncio.Task | None:
        if self._task is not None and not self._task.done():
            return self._task
        try:
            self._task = asyncio.get_running_loop().create_task(self.check())
        except RuntimeError:  # keine laufende Loop
            return None
        return self._task

    async def check(self) -> bool:
        import aiohttp

        t0 = time.monotonic()
        ok = False
        url = self.url
        if not url:  # GPU-Automatik: noch kein Server gestartet
            self.ok, self.checked_at = False, time.monotonic()
            return False
        try:
            async with aiohttp.ClientSession() as http, http.get(
                    f"{url}/health", headers={"Authorization": f"Bearer {self._key}"},
                    timeout=aiohttp.ClientTimeout(total=self.timeout)) as r:
                ok = r.status == 200
        except Exception as e:  # noqa: BLE001
            log.debug("[selfhost-tts] health: %s", type(e).__name__)
        if ok != self.ok:
            log.info("[selfhost-tts] health %s in %.0f ms", "up" if ok else "down",
                     (time.monotonic() - t0) * 1000)
        self.ok, self.checked_at = ok, time.monotonic()
        return ok


# ----- TTS ----------------------------------------------------------------------------------
def _tts_mod():
    from livekit.agents import tts

    return tts


def build_selfhost(voice_full: str, health: Health | None = None) -> Any:
    """SelfhostTTS für den vollen Namen (Env muss gesetzt sein)."""
    return SelfhostTTS(url=_base_url, key=os.environ.get(ENV_KEY, "").strip(),
                       model=os.environ.get(ENV_MODEL, "").strip() or DEFAULT_MODEL,
                       voice_full=voice_full, health=health)


def _leveler(voice_full: str | None) -> Any:
    """Lautheits-Angleich (selfhost_loudness) nur für die Qwen-Stimme; None = aus."""
    v = voice_of_full(voice_full)
    if (v is not None and v.backend != QWEN) or not loudness.enabled():
        return None
    try:
        return loudness.Leveler()
    except ImportError:
        return None


def _make_classes() -> tuple[type, type, type]:
    from livekit.agents import APIConnectionError, APIStatusError, APITimeoutError, utils
    from livekit.agents.types import DEFAULT_API_CONNECT_OPTIONS

    tts = _tts_mod()

    class _SelfhostTTS(tts.TTS):
        """Ein Satz je Request, PCM gestreamt (nicht-streamend im livekit-Sinn)."""

        def __init__(self, *, url: str | Callable[[], str], key: str, model: str, voice_full: str,
                     health: Health | None = None, first_audio_timeout: float | None = None) -> None:
            super().__init__(capabilities=tts.TTSCapabilities(streaming=False),
                             sample_rate=SAMPLE_RATE, num_channels=1)
            self._url_src, self._key, self._model = url, key, model
            self.voice_full = voice_full
            self.health = health or Health(lambda: self._url, key)
            self.first_audio_timeout = first_audio_timeout or _first_audio_timeout()
            self._http: Any = None
            self.room = ""  # nur für Metadaten-Logs, setzt RoutedTTS
            # Power-Modus (power.py): eigene HTTP-Sitzung (SSRF-Schutz) und keine Weiterleitungen.
            # Standard wie bisher: normale Sitzung, Weiterleitungen wie aiohttp-Standard.
            self.session_factory: Callable[[], Any] | None = None
            self.follow_redirects = True

        def http(self) -> Any:
            """Eine aiohttp-Session je Instanz (Keep-Alive: kein TLS-Handshake je Satz)."""
            import aiohttp

            if self._http is None or self._http.closed:
                self._http = self.session_factory() if self.session_factory else aiohttp.ClientSession()
            return self._http

        async def aclose(self) -> None:
            if self._http is not None and not self._http.closed:
                await self._http.close()

        @property
        def _url(self) -> str:
            u = self._url_src() if callable(self._url_src) else self._url_src
            return (u or "").rstrip("/")

        @property
        def model(self) -> str:
            return self._model

        @property
        def provider(self) -> str:
            return "selfhost"

        def set_voice(self, voice_full: str) -> None:
            self.voice_full = voice_full

        def payload(self, text: str) -> dict:
            from .normalize_de import normalize

            v = voice_of_full(self.voice_full)
            lang = lang_of_full(self.voice_full).split("-")[0].lower()
            body = {"model": self._model, "voice": v.model_voice if v else "ryan",
                    "input": normalize(text) if lang == "de" else text,
                    "language": _LANG_NAME.get(lang, "Auto"), "task_type": "CustomVoice",
                    "response_format": "pcm", "stream": True, "stream_format": "audio"}
            return body

        def synthesize(self, text: str, *, conn_options=DEFAULT_API_CONNECT_OPTIONS):  # noqa: ANN001, ANN201
            return _SelfhostStream(tts=self, input_text=text, conn_options=conn_options)

    class _SelfhostStream(tts.ChunkedStream):
        async def _run(self, output_emitter) -> None:  # noqa: ANN001
            import aiohttp

            t: _SelfhostTTS = self._tts  # type: ignore[assignment]
            body = t.payload(self.input_text)
            t0 = time.monotonic()
            r = None
            try:
                # Bis zum ersten Audio (Verbindung, Kopfzeilen, erste Bytes) höchstens
                # first_audio_timeout, danach darf der Satz normal zu Ende streamen.
                async with asyncio.timeout(t.first_audio_timeout) as first_cm:
                    r = await t.http().post(f"{t._url}/v1/audio/speech", json=body,
                                            headers={"Authorization": f"Bearer {t._key}"},
                                            timeout=aiohttp.ClientTimeout(total=60),
                                            allow_redirects=t.follow_redirects)
                    if r.status != 200:
                        raise APIStatusError("selfhost tts", status_code=r.status, retryable=False)
                    first = await r.content.readany()
                    if not first:
                        raise APIConnectionError("selfhost tts: empty body", retryable=False)
                    first_cm.reschedule(None)
                t.health.mark_ok()
                log.info("[tts-backend] room=%s voice=%s backend=runpod ttfb_ms=%.0f",
                         t.room, body["voice"], (time.monotonic() - t0) * 1000)
                output_emitter.initialize(request_id=utils.shortuuid(), sample_rate=SAMPLE_RATE,
                                          num_channels=1, mime_type="audio/pcm")
                lv = _leveler(t.voice_full)   # nur Qwen, abschaltbar; Streaming bleibt
                align, pre, held = SampleAligner(), prebuffer_bytes(), bytearray()
                stats = StreamStats()

                def emit(b: bytes) -> None:
                    stats.emitted(len(b))
                    output_emitter.push(b)

                def push(b: bytes, level: bool = True) -> None:
                    nonlocal held
                    b = lv.process(b) if lv and b and level else b
                    if held is not None:
                        held += b
                        if len(held) < pre:
                            return
                        b, held = bytes(held), None   # Puffer voll: ab jetzt durchreichen
                    if b:
                        emit(b)

                stats.received(len(first))
                push(align.feed(first))
                async for chunk in r.content.iter_any():
                    stats.received(len(chunk))
                    push(align.feed(chunk))
                if lv:
                    push(lv.flush(), level=False)   # Rest des Pegelreglers, schon geregelt
                if held:
                    emit(bytes(held))   # kurzer Satz: alles auf einmal
                output_emitter.flush()
                log.info("[tts-stream] room=%s voice=%s rate=%d pre_ms=%.0f %s", t.room, body["voice"],
                         SAMPLE_RATE, pre / (2 * SAMPLE_RATE) * 1000, stats.line())
            except TimeoutError as e:
                t.last_fail = ("slow", time.monotonic())
                t.health.mark_down()
                log.warning("[selfhost-tts] timeout voice=%s", body["voice"])
                _log_fallback(t.room, body["voice"], "timeout")
                raise APITimeoutError("selfhost tts: no first audio", retryable=False) from e
            except APIStatusError as e:
                t.last_fail = ("busy" if e.status_code == 503 else "error", time.monotonic())
                t.health.mark_down()
                log.warning("[selfhost-tts] status %s voice=%s", e.status_code, body["voice"])
                _log_fallback(t.room, body["voice"], f"status_{e.status_code}")
                raise
            except APIConnectionError:
                t.last_fail = ("error", time.monotonic())
                t.health.mark_down()
                log.warning("[selfhost-tts] empty body voice=%s", body["voice"])
                _log_fallback(t.room, body["voice"], "empty")
                raise
            except aiohttp.ClientError as e:
                t.last_fail = ("unreachable", time.monotonic())
                t.health.mark_down()
                log.warning("[selfhost-tts] %s voice=%s", type(e).__name__, body["voice"])
                _log_fallback(t.room, body["voice"], "unreachable")
                raise APIConnectionError("selfhost tts unreachable", retryable=False) from e
            finally:
                if r is not None:
                    r.release()

    class _RoutedTTS(tts.TTS):
        """Deltas Session-TTS mit Selfhost-Wahl. Google-Modus: alles geht an die Google-TTS
        (wie ohne Feature). Selfhost-Modus + gesund: FallbackAdapter([selfhost, google]);
        nicht gesund: Google direkt. Unbekannte Attribute (warm_tts: _ensure_client, _opts)
        gehen an die Google-TTS."""

        def __init__(self, google: Any, *, selfhost: Any | None = None) -> None:
            super().__init__(capabilities=google.capabilities, sample_rate=google.sample_rate,
                             num_channels=google.num_channels)
            self.google = google
            self._selfhost = selfhost
            self._fallback: Any = None
            self._hosts: dict[str, tuple[Any, Any]] = {}   # Server je Backend
            self.selfhost_voice: str | None = None   # voller Name, None = Google-Modus
            self.room = ""                            # Metadaten-Logs + GPU-Bedarf je Raum
            self._keep: asyncio.Task | None = None    # meldet Bedarf, solange gewählt
            self._on_at: float | None = None          # Wahl seit (monotonic), für cold_start_s
            self._backend = ""                        # zuletzt geloggter Pfad
            google.on("metrics_collected", self._fwd_metrics)

        def __getattr__(self, name: str) -> Any:
            if name.startswith("__") or name in ("google", "_selfhost", "_fallback", "_keep",
                                                 "_on_at", "_backend", "room", "selfhost_voice",
                                                 "_hosts"):
                raise AttributeError(name)
            return getattr(self.google, name)

        def _fwd_metrics(self, *a: Any, **kw: Any) -> None:
            self.emit("metrics_collected", *a, **kw)

        @property
        def model(self) -> str:
            return self.google.model

        @property
        def provider(self) -> str:
            return self.google.provider

        def selfhost_active(self) -> bool:
            """Eigene Stimme gewählt und Server gesund (Pod-Zeit buchen, selfhost_cost.py).
            Letzter bekannter Stand, ohne Health-Check auszulösen."""
            return bool(self.selfhost_voice and self._selfhost is not None and self._selfhost.health.ok)

        def _ensure_selfhost(self, voice_full: str) -> Any:
            v = voice_of_full(voice_full)
            backend = v.backend if v else QWEN
            cur = getattr(self._selfhost, "backend", QWEN) if self._selfhost is not None else None
            if cur is not None and cur != backend:   # anderer Server: aktuellen merken, anderen holen
                self._hosts[cur] = (self._selfhost, self._fallback)
                self._selfhost, self._fallback = self._hosts.pop(backend, (None, None))
            if self._selfhost is None:
                self._selfhost = build_selfhost(voice_full)
                self._selfhost.backend = backend
            self._selfhost.set_voice(voice_full)
            if self._fallback is None:
                self._fallback = tts.FallbackAdapter([self._selfhost, self.google], max_retry_per_tts=0,
                                                     sample_rate=self.google.sample_rate)
                # Kosten: Metriken direkt von der eigenen Stimme, NICHT vom FallbackAdapter. Der
                # reicht auch die Google-Metriken weiter, die Google schon direkt meldet: jeder
                # Google-Satz zählte sonst doppelt (Rückfall und Google pur nach dem ersten Wechsel).
                self._selfhost.on("metrics_collected", self._fwd_metrics)
            return self._selfhost

        def update_options(self, **kw: Any) -> None:
            v = kw.get("voice_name")
            if isinstance(v, str) and is_full(v) and not speaks(v):
                kw = {**kw, "voice_name": google_fallback_full(v)}   # Stimme spricht die Sprache des Calls nicht
                v = kw["voice_name"]
            if isinstance(v, str) and is_full(v):
                old = voice_of_full(self.selfhost_voice)
                if old is not None and old.backend != voice_of_full(v).backend:
                    self._demand_off()   # Wechsel des Servers: GPU-Bedarf des alten Servers weg
                sh = self._ensure_selfhost(v)
                fb = google_fallback_full(v)
                self.google.update_options(voice_name=fb, language=lang_of_full(v))
                if self.selfhost_voice is None:
                    log.info("[selfhost-tts] on voice=%s", short_of_full(v))
                    self._on_at, self._backend = time.monotonic(), ""
                self.selfhost_voice = v
                sh.room = self.room
                if self.room:  # sonst meldet set_room den Bedarf, sobald der Raum bekannt ist
                    self._demand_on()
                sh.health.refresh()  # gleich prüfen, damit der nächste Satz schon passt
                return
            if self.selfhost_voice is not None:
                log.info("[selfhost-tts] off")
                self._demand_off()
            self.selfhost_voice = None
            self.google.update_options(**kw)

        def set_room(self, room: str) -> None:
            self.room = room or ""
            if self._selfhost is not None:
                self._selfhost.room = self.room
            if self.selfhost_voice:
                self._demand_on()

        def _demand_on(self) -> None:
            """GPU-Bedarf melden (selfhost_gpu), danach alle KEEPALIVE_S erneut, damit der
            Server auch in langen Pausen nicht in den Leerlauf geht."""
            from . import selfhost_gpu

            if voice_of_full(self.selfhost_voice) is None or voice_of_full(self.selfhost_voice).backend != QWEN:
                return   # nur Qwen hat die GPU-Automatik
            selfhost_gpu.touch(self.room)
            if self._keep is not None and not self._keep.done():
                return
            try:
                self._keep = asyncio.get_running_loop().create_task(self._keepalive())
            except RuntimeError:
                self._keep = None

        async def _keepalive(self) -> None:
            from . import selfhost_gpu

            while self.selfhost_voice:
                await asyncio.sleep(selfhost_gpu.KEEPALIVE_S)
                if self.selfhost_voice:
                    await asyncio.to_thread(selfhost_gpu.touch, self.room)

        def _demand_off(self) -> None:
            from . import selfhost_gpu

            if self._keep is not None:
                self._keep.cancel()
                self._keep = None
            self._on_at = None
            selfhost_gpu.release(self.room)   # ohne Bedarf dieses Raums: nichts

        def _route(self) -> Any:
            if not self.selfhost_voice or self._selfhost is None:
                return self.google
            if self._selfhost.health.healthy():
                self._selfhost.health.begin()
                # Unser Health-Gate ist die einzige Quelle: der FallbackAdapter sperrt die eigene
                # Stimme nach einem Fehler sonst selbst, bis eine Hintergrund-Probe (derselbe
                # Satz noch einmal) glückt, und schickt bis dahin jeden Satz an Google.
                with contextlib.suppress(AttributeError, IndexError):
                    self._fallback._status[0].available = True
                self._note_backend("runpod")
                return self._fallback
            self._note_backend("google-fallback")
            return self.google

        def engine_info(self) -> dict:
            """Welche Engine spricht gerade wirklich (Produktentscheidung 28.10.: je Satz sichtbar)?
            {engine: qwen|google, voice: Anzeigename, instead?: gewählte eigene Engine,
            reason?: starting|off|capped|unreachable|slow|busy|error}."""
            gv = google_voice_short(self.google)
            v = voice_of_full(self.selfhost_voice)
            if v is None:
                return {"engine": "google", "voice": gv}
            eng = QWEN
            fail = getattr(self._selfhost, "last_fail", None) if self._selfhost is not None else None
            if fail and time.monotonic() - fail[1] < FAIL_SHOW_S:
                return {"engine": "google", "voice": gv, "instead": eng, "reason": fail[0]}
            if self._backend == "runpod":
                return {"engine": eng, "voice": v.label}
            return {"engine": "google", "voice": gv, "instead": eng, "reason": gpu_reason(eng)}

        def _note_backend(self, backend: str) -> None:
            """Pfadwechsel einmal loggen (nicht je Satz); beim ersten Umschalten auf die eigene
            Stimme mit cold_start_s seit der Wahl."""
            if backend == self._backend:
                return
            v = voice_of_full(self.selfhost_voice)
            vid = v.id if v else "?"
            if backend == "runpod" and self._on_at is not None:
                log.info("[tts-backend] room=%s voice=%s backend=runpod cold_start_s=%.1f",
                         self.room, vid, time.monotonic() - self._on_at)
                self._on_at = None
            else:
                log.info("[tts-backend] room=%s voice=%s backend=%s reason=%s", self.room, vid,
                         backend, "not_ready" if backend != "runpod" else "ready")
            self._backend = backend

        def synthesize(self, text: str, *, conn_options=DEFAULT_API_CONNECT_OPTIONS):  # noqa: ANN001, ANN201
            r = self._route()
            return r.synthesize(text, conn_options=conn_options) if r is self.google else r.synthesize(text)

        def stream(self, *, conn_options=DEFAULT_API_CONNECT_OPTIONS):  # noqa: ANN001, ANN201
            r = self._route()
            return r.stream(conn_options=conn_options) if r is self.google else r.stream()

        def prewarm(self) -> None:
            self.google.prewarm()

        async def aclose(self) -> None:
            if self.selfhost_voice:
                with contextlib.suppress(Exception):
                    self._demand_off()
            if self._fallback is not None:
                with contextlib.suppress(Exception):
                    await self._fallback.aclose()
            if self._selfhost is not None:
                with contextlib.suppress(Exception):
                    await self._selfhost.aclose()
            for sh, fb in self._hosts.values():
                for x in (fb, sh):
                    if x is not None:
                        with contextlib.suppress(Exception):
                            await x.aclose()
            await self.google.aclose()

    return _SelfhostTTS, _SelfhostStream, _RoutedTTS


_CLASSES: tuple[type, type, type] | None = None


def _classes() -> tuple[type, type, type]:
    global _CLASSES
    if _CLASSES is None:
        _CLASSES = _make_classes()
    return _CLASSES


def SelfhostTTS(**kw: Any) -> Any:  # noqa: N802  Fabrik, livekit erst bei Bedarf laden
    return _classes()[0](**kw)


def RoutedTTS(google: Any, **kw: Any) -> Any:  # noqa: N802
    return _classes()[2](google, **kw)


FAIL_SHOW_S = 15.0   # so lange nach einem Fehlschlag gilt "Ersatz Google" für die Anzeige


def google_voice_short(google: Any) -> str:
    """Kurzname der Google-Stimme ("de-DE-Chirp3-HD-Charon" -> "Charon"), "" unbekannt."""
    name = str(getattr(getattr(getattr(google, "_opts", None), "voice", None), "name", "") or "")
    return name.rsplit("-", 1)[-1] if name else ""


def gpu_reason(engine: str) -> str:
    """Warum spricht (noch) Google statt der eigenen Stimme? starting|off|capped|unreachable."""
    from . import selfhost_gpu  # noqa: PLC0415

    try:
        fixed = os.environ.get(ENV_URL, "").strip().lower()
        if engine == QWEN and fixed in ("", "off", "-", "none") and selfhost_gpu.enabled():
            st = selfhost_gpu.read_state()
            if st.get("capped_day") == selfhost_gpu.day_key(time.time()):
                return "capped"
            srv = st.get("server")
            if not isinstance(srv, dict):
                return "off"
            return "unreachable" if srv.get("ready_at") else "starting"
    except Exception:  # noqa: BLE001
        pass
    return "unreachable"


def engine_of(session_tts: Any) -> dict:
    """engine_info der Session-TTS; reine Google-TTS: {engine: google, voice}."""
    fn = getattr(type(session_tts), "engine_info", None)
    if fn is not None:
        try:
            return fn(session_tts)
        except Exception:  # noqa: BLE001
            pass
    return {"engine": "google", "voice": google_voice_short(session_tts)}


def _log_fallback(room: str, voice: str, reason: str) -> None:
    log.info("[tts-backend] room=%s voice=%s backend=google-fallback reason=%s", room, voice, reason)


def set_room(session_tts: Any, room: str) -> None:
    """Raumname an Deltas Session-TTS (nur RoutedTTS; sonst nichts)."""
    fn = getattr(type(session_tts), "set_room", None)
    if fn is not None:
        fn(session_tts, room)


def wrap(google: Any, initial_voice: str | None = None) -> Any:
    """Deltas Session-TTS mit Selfhost-Wahl umhüllen; `initial_voice` (voller Selfhost-Name)
    schaltet gleich um. Ohne Env (oder ohne echte livekit-TTS, Tests): unverändert zurück."""
    tts = _tts_mod()
    if not enabled() or not isinstance(google, tts.TTS):
        return google
    r = RoutedTTS(google)
    if initial_voice and is_full(initial_voice):
        r.update_options(voice_name=initial_voice)
    return r
