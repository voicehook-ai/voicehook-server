"""STT + TTS factories — Deepgram Nova-3 + Google Chirp3-HD.

Provider choices are baked in (no fallback chain — every additional path is a
silent failure mode, voicehook-v3#62/#61). Defaults match what the v3 box
actually called in the last 7d window per the inventory: Deepgram Nova-3 for
STT, Google Chirp3-HD-Charon for TTS. Both honor language + voice env overrides.
"""

from __future__ import annotations

import asyncio
import logging
import os
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from livekit.plugins.deepgram import STT as DeepgramSTT
    from livekit.plugins.google import TTS as GoogleTTS

log = logging.getLogger("voicehook.voice")

# Defaults from voicehook-v3 inventory (2026-05-29, 7d log evidence).
DEFAULT_STT_MODEL = "nova-3"
DEFAULT_LANGUAGE = "de"
DEFAULT_TTS_VOICE = "de-DE-Chirp3-HD-Charon"


def session_voice() -> str:
    """Deltas Session-Stimme: VOICEHOOK_TTS_VOICE (Default Charon), in der Call-Sprache
    (lang.py; Englisch: en-US-Chirp3-HD-<gleicher Sprecher>, Delta bleibt männlich).
    Hat der Mensch im Burger-Menü eine Stimme gewählt (deltavoice.py), gilt deren Sprecher."""
    from . import deltavoice, selfhost_tts
    from . import lang as call_lang

    base = os.environ.get("VOICEHOOK_TTS_VOICE", DEFAULT_TTS_VOICE)
    pick = deltavoice.chosen()  # Wahl im Burger-Menü (deltavoice.py), gleicher Sprecher je Sprache
    if pick and selfhost_tts.is_short(pick):  # eigene Stimme (experimentell): Sprache des Calls
        return selfhost_tts.full_name(pick, call_lang.TTS_LOCALE.get(call_lang.current(), "de-DE"))
    if pick:
        base = deltavoice.full_for(pick, "-".join(base.split("-")[:2]) if "-" in base else "de-DE")
    return call_lang.tts_voice_for(base)


def build_stt(
    *,
    model: str | None = None,
    language: str | None = None,
    diarize: bool | None = None,
    keyterm: list[str] | None = None,
) -> DeepgramSTT:
    """Deepgram Nova-3 STT. Requires DEEPGRAM_API_KEY in the env.

    `diarize` (Default: Schalter VOICEHOOK_STT_DIARIZE, an) setzt im Plugin
    `enable_diarization` -> Deepgram-Live-Parameter `diarize=true`; finale
    Transkripte tragen dann `speaker_id` ("S0", "S1", ...) für den
    Hauptsprecher-Filter (agent/speaker.py).

    `keyterm`: Vokabular des Kontos (vocab.deepgram_keyterms, schon in Deepgram-Grenzen).
    Nur nova-3 kann Keyterm Prompting (Plugin wirft sonst ValueError), anderes Modell: weg.
    """
    from livekit.plugins.deepgram import STT

    from . import lang as call_lang
    from .speaker import diarize_enabled

    if language is None and call_lang.is_en():  # Raum-Sprache Englisch (lang.py)
        language = call_lang.stt_language()
    model = model or os.environ.get("VOICEHOOK_STT_MODEL", DEFAULT_STT_MODEL)
    extra: dict[str, Any] = {}
    if keyterm and model.startswith("nova-3"):
        extra["keyterm"] = list(keyterm)
    return STT(
        model=model,
        language=language or os.environ.get("VOICEHOOK_LANGUAGE", DEFAULT_LANGUAGE),
        enable_diarization=diarize_enabled() if diarize is None else diarize,
        # Zahlen als Ziffern (Live 27.10. drift-swift-ivory-9B93: "a einhundert Chip"; live gegen
        # nova-3 de geprüft: smart_format macht "dreiundzwanzig Prozent" -> "23 Prozent", "vierzehn
        # Uhr dreißig" -> "14 Uhr 30"). VOICEHOOK_STT_SMART_FORMAT=0 schaltet ab.
        smart_format=smart_format_enabled(),
        # Datenschutz (privacy.html §14, Prüfung 10.11.): Audio nie für Deepgrams Modellverbesserung.
        # Plugin-Standard ist False (= Teilnahme); ohne diese Zeile widerspricht der Betrieb der Erklärung.
        mip_opt_out=True,
        **extra,
    )


def smart_format_enabled() -> bool:
    return os.environ.get("VOICEHOOK_STT_SMART_FORMAT", "1").strip().lower() not in ("0", "false", "off", "no")


def stt_language_for(lang: str) -> str:
    """Deepgram-Sprache für die Call-Sprache, wie build_stt (Deutsch: VOICEHOOK_LANGUAGE)."""
    from . import lang as call_lang

    if lang == call_lang.EN:
        return call_lang.stt_language(lang)
    return os.environ.get("VOICEHOOK_LANGUAGE", DEFAULT_LANGUAGE)


def switch_voice(stt: object, tts: object, lang: str) -> None:
    """Call-Sprache im Call gewechselt (langswitch.py, lang.current() ist schon neu): STT und
    Deltas TTS umstellen. Deepgram baut den Strom mit der neuen Sprache neu auf; Google
    ersetzt die ganze Stimmauswahl, darum Stimme UND Sprache (aus dem Stimmnamen, sonst
    400 "code to match"). Der Satz, der gerade läuft, endet noch in der alten Stimme."""
    v = session_voice()
    if stt is not None and callable(getattr(stt, "update_options", None)):
        stt.update_options(language=stt_language_for(lang))
    if tts is not None and callable(getattr(tts, "update_options", None)):
        tts.update_options(voice_name=v, language="-".join(v.split("-")[:2]) if "-" in v else "en-US")



async def apply_keyterms(stt_obj: Any, keyterm: list[str], *, wait_s: float = 20.0,
                         poll_s: float = 0.25) -> bool:
    """Neue Keyterms in die laufende Deepgram-Erkennung (vocab.py, Operator im Call). Das
    Plugin verbindet den Stream dafür neu (update_options -> Reconnect); damit kein Satz
    abreißt, erst in einer Sprechpause (kein Stream _speaking, höchstens wait_s warten).
    False: kein nova-3 / kein Deepgram / Liste unverändert."""
    if stt_obj is None or not callable(getattr(stt_obj, "update_options", None)):
        return False
    if not str(getattr(stt_obj, "model", "") or "").startswith("nova-3"):
        return False
    new = list(keyterm)
    if list(getattr(getattr(stt_obj, "_opts", None), "keyterm", None) or []) == new:
        return False
    loop = asyncio.get_running_loop()
    deadline = loop.time() + wait_s
    while loop.time() < deadline and any(
            getattr(st, "_speaking", False) for st in list(getattr(stt_obj, "_streams", None) or ())):
        await asyncio.sleep(poll_s)
    stt_obj.update_options(keyterm=new)
    return True

def build_tts(*, voice: str | None = None, language: str | None = None) -> GoogleTTS:
    """Google Chirp3-HD TTS. Requires GOOGLE_APPLICATION_CREDENTIALS (GCP SA JSON path).

    `language` must match the voice's language prefix (Google rejects e.g.
    voice=de-DE-Chirp3-HD-Charon with language=en-US → 400 "code to match"). We
    auto-derive the BCP-47 lang from the voice name's prefix when not given.
    """
    from livekit.plugins.google import TTS

    from . import selfhost_tts

    v = voice or session_voice()
    if selfhost_tts.is_full(v):  # Google kann die eigene Stimme nicht: Rückfall gleichen Geschlechts
        v = selfhost_tts.google_fallback_full(v)
    # voice name is "de-DE-Chirp3-HD-Charon" — first two dash-segments = lang code
    auto_lang = "-".join(v.split("-")[:2]) if "-" in v else "en-US"
    lang = language or os.environ.get("VOICEHOOK_TTS_LANGUAGE", auto_lang)
    from . import ttsflush

    if not ttsflush.enabled():
        return TTS(voice_name=v, language=lang)
    # Satz frei, sobald Leerraum folgt (ttsflush.py): der Plugin-Default (retain_format=False)
    # hält den ersten Satz bis der nächste beginnt bzw. die LLM-Antwort endet.
    from livekit.agents import tokenize

    return TTS(voice_name=v, language=lang, tokenizer=tokenize.blingfire.SentenceTokenizer(retain_format=True))


def session_tts(google: Any) -> Any:
    """Deltas Session-TTS: ohne Selfhost-Env die Google-TTS unverändert; mit Env umhüllt
    (selfhost_tts.RoutedTTS), damit die experimentelle eigene Stimme wählbar ist."""
    from . import selfhost_tts

    if not selfhost_tts.enabled():
        return google
    v = session_voice()
    return selfhost_tts.wrap(google, v if selfhost_tts.is_full(v) else None)


# ---------------------------------------------------------------------------
# Vorwärmen (Prod-Log 02.10.: erster operator.say verzerrt, genau dort
# "event loop blocked for 107ms in grpc/aio/_channel.py __init__"; beim Start
# blockierte der Import von google.genai.types 1440 ms).
#
# Das Plugin (livekit-plugins-google 1.8.3, tts.py `_ensure_client`) baut den
# TextToSpeechAsyncClient samt gRPC-aio-Kanal erst beim ersten synthesize/stream,
# also synchron in der Event-Loop mitten im ersten Satz; danach wird er pro
# TTS-Instanz wiederverwendet. Ein `prewarm()` überschreibt es nicht (Basis = no-op).
# Darum: Kanal beim Job-Start selbst anlegen (gleiche Loop, gleiche Instanz) und
# ihn mit ListVoices verbinden. ListVoices synthetisiert nichts, ist nicht
# abrechenbar (Cloud TTS rechnet nur synthetisierte Zeichen) und ist unhörbar.
# ---------------------------------------------------------------------------

TTS_WARM_TIMEOUT_S = 5.0
_warm_tasks: set[asyncio.Task] = set()  # starke Referenz, sonst kann der GC den Task einsammeln


def preload_modules() -> None:
    """prewarm_fnc des Job-Prozesses: schwere Google-Importe vor dem ersten Job laden.

    Läuft im Leerlauf-Prozess (num_idle_processes), nicht in der Event-Loop eines Calls.
    """
    import google.genai.types  # noqa: F401  (Gemini-LLM/Live, Zusammenfassung)
    import livekit.plugins.google  # noqa: F401  (zieht google.cloud.texttospeech + grpc)


def warm_tts(tts: Any) -> asyncio.Task | None:
    """Google-TTS-Client + gRPC-Kanal jetzt anlegen und im Hintergrund verbinden.

    Aufruf beim Job-Start in der Job-Event-Loop, bevor jemand etwas hört. Der
    Kanalaufbau (~100 ms synchron) fällt damit nicht mehr in den ersten Satz. Der
    zurückgegebene Task verbindet per ListVoices (TLS, HTTP/2, OAuth-Token), kostenlos
    und ohne Ton. Fehler sind nie fatal: dann baut das Plugin wie bisher beim ersten Satz.
    """
    ensure = getattr(tts, "_ensure_client", None)
    if ensure is None:
        return None
    try:
        client = ensure()
    except Exception as e:  # noqa: BLE001
        log.warning("[tts-warm] client: %s", e)
        return None
    lang = getattr(getattr(getattr(tts, "_opts", None), "voice", None), "language_code", None)

    async def _connect() -> bool:
        t0 = asyncio.get_running_loop().time()
        try:
            await asyncio.wait_for(
                client.list_voices(language_code=lang or DEFAULT_LANGUAGE, timeout=TTS_WARM_TIMEOUT_S),
                TTS_WARM_TIMEOUT_S + 1,
            )
        except Exception as e:  # noqa: BLE001
            log.warning("[tts-warm] connect: %s", e)
            return False
        log.info("[tts-warm] channel ready in %.0f ms", (asyncio.get_running_loop().time() - t0) * 1000)
        return True

    try:
        task = asyncio.get_running_loop().create_task(_connect())
    except RuntimeError:  # keine laufende Loop (Tests)
        return None
    _warm_tasks.add(task)
    task.add_done_callback(_warm_tasks.discard)
    return task
