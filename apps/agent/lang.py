"""Call-Sprache (Produktentscheidung 09.10.2026): Normal-Modus auf Deutsch ODER Englisch.

Der Raum trägt die Sprache: der HTTP-Server legt sie beim CreateRoom als LiveKit-Raum-
Metadaten an ({"vh.lang": "en"}, room_metadata). Jeder, der den Raum betritt (Browser-
Gast, CLI, Bridge, Delta-Worker), liest dieselbe Quelle; nach einem Neustart des HTTP-
Servers oder einem Re-Dispatch bleibt sie erhalten (LiveKit hält die Metadaten).

Der Worker setzt die Sprache beim Job-Start (set_current). Ein Job läuft in einem
eigenen Prozess (livekit-agents Prozess-Pool), darum ist der Prozess-Zustand hier sicher;
die Text-Funktionen (core, guide, relay, statustakt, ...) lesen current() zur Laufzeit.
Default und alles Unbekannte: Deutsch, also verhält sich jeder Raum ohne Metadaten wie
bisher. Seit 17.10. kann ein laufender Call umschalten (langswitch.py): der Worker schreibt
vh.lang in die Raum-Metadaten und setzt current() neu; der HTTP-Prozess nutzt current()
nie für Raumlogik (er läuft immer als Deutsch), sondern liest die Metadaten.
"""

from __future__ import annotations

import json

DE = "de"
EN = "en"
SUPPORTED: tuple[str, ...] = (DE, EN)
DEFAULT = DE
META_KEY = "vh.lang"

_current = DEFAULT


def normalize(raw: object) -> str | None:
    """"en", "en-US", "EN_gb" -> "en"; "de-AT" -> "de"; sonst None."""
    if not isinstance(raw, str):
        return None
    s = raw.strip().lower().replace("_", "-")
    head = s.split("-", 1)[0]
    return head if head in SUPPORTED else None


def current() -> str:
    return _current


def set_current(lang: object) -> str:
    """Sprache dieses Prozesses (Worker-Job) setzen; ungültig -> DEFAULT."""
    global _current
    _current = normalize(lang) or DEFAULT
    return _current


def is_en() -> bool:
    return _current == EN


def pick(de: str, en: str) -> str:
    """Text der aktuellen Sprache."""
    return en if _current == EN else de


def room_metadata(lang: object) -> str:
    """Raum-Metadaten für CreateRoom: '' für Deutsch (unverändert wie bisher)."""
    v = normalize(lang)
    if not v or v == DEFAULT:
        return ""
    return json.dumps({META_KEY: v}, separators=(",", ":"))


def from_room_metadata(metadata: object) -> str:
    """Sprache aus LiveKit-Raum-Metadaten; fehlt/ungültig -> DEFAULT."""
    if not isinstance(metadata, str) or not metadata.strip():
        return DEFAULT
    try:
        data = json.loads(metadata)
    except ValueError:
        return DEFAULT
    if not isinstance(data, dict):
        return DEFAULT
    return normalize(data.get(META_KEY)) or DEFAULT


# ----- Stimme / STT je Sprache -------------------------------------------------------
STT_LANGUAGE = {DE: "de", EN: "en"}          # Deepgram nova-3
TTS_LOCALE = {DE: "de-DE", EN: "en-US"}       # Google Chirp3-HD


def stt_language(lang: str | None = None) -> str:
    return STT_LANGUAGE.get(lang or _current, STT_LANGUAGE[DEFAULT])


def tts_voice_for(voice: str, lang: str | None = None) -> str:
    """Deltas Session-Stimme in die Sprache des Calls übertragen (gleicher Sprecher):
    "de-DE-Chirp3-HD-Charon" + en -> "en-US-Chirp3-HD-Charon". Andere Formen unverändert."""
    lang = lang or _current
    if lang == DEFAULT:  # Deutsch: Stimme wie konfiguriert (unverändert wie bisher)
        return voice
    loc = TTS_LOCALE.get(lang)
    parts = voice.split("-")
    if not loc or len(parts) < 3 or "-".join(parts[2:4]) != "Chirp3-HD":
        return voice
    return f"{loc}-{'-'.join(parts[2:])}"
