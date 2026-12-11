"""Stimmen für den Live-Modus (Gemini Live, Worker voice-ai-live).

Bewusst ohne livekit/google-Import: der HTTP-Server validiert hier die Wahl aus der
Oberfläche, der Live-Worker liest sie aus den Job-Metadaten.

Quelle der Liste (geprüft 07.10.2026):
- livekit-plugins-google 1.8.3, realtime/api_proto.py `Voice` (30 Namen), das ist
  genau, was RealtimeModel(voice=...) als PrebuiltVoiceConfig an Gemini schickt.
- Google Live API Guide: "Native audio output models support any of the voices
  available for our Text-to-Speech (TTS) models"; die TTS-Liste
  (ai.google.dev/gemini-api/docs/speech-generation) hat dieselben 30 Namen.
"""

from __future__ import annotations

import json
import os

DEFAULT_LIVE_VOICE = "Charon"

LIVE_VOICES: tuple[str, ...] = (
    "Achernar", "Achird", "Algenib", "Algieba", "Alnilam", "Aoede", "Autonoe",
    "Callirrhoe", "Charon", "Despina", "Enceladus", "Erinome", "Fenrir", "Gacrux",
    "Iapetus", "Kore", "Laomedeia", "Leda", "Orus", "Pulcherrima", "Puck",
    "Rasalgethi", "Sadachbia", "Sadaltager", "Schedar", "Sulafat", "Umbriel",
    "Vindemiatrix", "Zephyr", "Zubenelgenubi",
)
_BY_LOWER = {v.lower(): v for v in LIVE_VOICES}

# Schlüssel in den Job-Metadaten (JSON) des Live-Dispatches
META_KEY = "live_voice"


def valid_live_voice(name: object) -> str | None:
    """Kanonischer Stimmenname oder None (unbekannt, leer, kein String)."""
    if not isinstance(name, str):
        return None
    return _BY_LOWER.get(name.strip().lower())


def default_live_voice() -> str:
    """Heutige Server-Stimme: VOICEHOOK_LIVE_VOICE, sonst Charon."""
    env = os.environ.get("VOICEHOOK_LIVE_VOICE", "")
    return valid_live_voice(env) or (env.strip() or DEFAULT_LIVE_VOICE)


def job_metadata(voice: str | None) -> str:
    """Job-Metadaten für den Live-Dispatch ('' ohne gültige Wahl -> Server-Stimme)."""
    v = valid_live_voice(voice)
    return json.dumps({META_KEY: v}, separators=(",", ":")) if v else ""


def voice_from_job_metadata(metadata: object) -> str | None:
    """Gewählte Stimme aus den Job-Metadaten, None wenn keine oder ungültig."""
    if not isinstance(metadata, str) or not metadata.strip():
        return None
    try:
        data = json.loads(metadata)
    except ValueError:
        return None
    return valid_live_voice(data.get(META_KEY)) if isinstance(data, dict) else None
