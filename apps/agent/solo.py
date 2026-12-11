"""Ein-Agent-Modus ("solo", Produktentscheidung 17.10.2026).

Ein Raum mit dem Flag: Delta tritt als der Agent auf. Korrektur Produktentscheidung 20.10.: JEDER Agent, der
beitritt, bekommt seine eigene Stimme und Delta spricht für ihn in der Ich-Form; weitere Agenten
(z. B. OpenCode/DeepSeek neben Claude Code) dürfen beitreten (früher 409, das war ein Bug).
- Stimme: der erste Agent (opvoice.OperatorVoices.lead) spricht über Deltas Session-TTS mit seiner
  Stimme (ohne Wunsch Deltas eigene, eine Stimme ab dem ersten Wort); jeder weitere Agent hat
  seine eigene (opvoice.tts_for), auch für seine Beitritts-Ansage.
- Identität: Delta heißt wie der Agent (Label) und spricht durchgehend in der Ich-Form.
- Status/Log: was Delta aus Board und Aktivitäts-Log schon vorgelesen hat, liest er nicht
  noch einmal vor (ReadOnce, je Raum = je Worker-Job).
- Mehrere Agenten im Raum: gleiche Kapazität wie ohne Solo (bridge.MAX_SESSIONS_PER_ROOM).

Default AN (Produktentscheidung 18.10., 20:15: "IMMER! ist die antwort"). Abschalten je Raum bei der Anlage:
MCP create_call(solo=false) bzw. POST /api/host-call oder /api/invite-room mit "solo": false
(dann spricht Delta als er selbst über die Agenten); "solo": true schaltet ausdrücklich an.
Das landet als {"vh.solo": 1|0} in den LiveKit-Raum-Metadaten, geschrieben beim CreateRoom wie
vh.ac und vh.lang (server._create_room_body); bestand der Raum schon (Reload, früh geöffnet),
trägt server._sync_room_solo den Schlüssel nach, der Worker zieht ihn im Call nach.
Raum ohne Schlüssel (auch vor dem Deploy angelegt): es gilt default_on(), Env VOICEHOOK_SOLO_DEFAULT (leer/ungesetzt/"1" = an, "0" = aus), damit
der Betrieb den Standard ohne Code-Änderung umstellen kann.

Zustand je Prozess wie lang.py (ein Worker-Job = ein Prozess): `set_current` beim Job-Start,
`set_present` bei Agent-Kommen/-Gehen. Die Textfunktionen (core, guide, board, activity,
statustakt, stalestand, alive, relay) fragen `first_person()`: nur dann gilt die Ich-Form.
Ohne Flag ist alles wie bisher. Gilt auch im Live-Modus (Befund 20.10.): Kern, Join-Turn und
Kontext-Turns in live.py fragen first_person() genauso.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable

META_KEY = "vh.solo"

_current = False
_present = False


def default_on() -> bool:
    """VOICEHOOK_SOLO_DEFAULT: "0" = aus (auch "false", "off", "no"), sonst an (auch leer/ungesetzt)."""
    raw = os.environ.get("VOICEHOOK_SOLO_DEFAULT", "").strip().lower()
    return raw not in ("0", "false", "off", "no")


def resolve(flag: object) -> bool:
    """Flag des Raums (True/False/1/0) oder None (nicht gesetzt) -> wirksamer Modus."""
    if flag is None:
        return default_on()
    return bool(flag)


def flag_from_metadata(metadata: object) -> bool | None:
    """vh.solo aus den Raum-Metadaten (True/False); Schlüssel fehlt/ungültig -> None."""
    if isinstance(metadata, str) and metadata.strip():
        try:
            data = json.loads(metadata)
        except ValueError:
            data = None
        if isinstance(data, dict) and data.get(META_KEY) is not None:
            return bool(data.get(META_KEY))
    return None


def from_room_metadata(metadata: object) -> bool:
    """vh.solo aus den Raum-Metadaten (1 an, 0 aus); fehlt er: default_on()."""
    return resolve(flag_from_metadata(metadata))


def set_current(on: object) -> bool:
    """Ein-Agent-Modus dieses Prozesses (Worker-Job)."""
    global _current, _present
    _current = bool(on)
    if not _current:
        _present = False
    return _current


def is_solo() -> bool:
    return _current


def set_present(present: bool) -> None:
    """Agent im Raum (relay.on_agent_presence): erst dann spricht Delta als er."""
    global _present
    _present = bool(present) and _current


def first_person() -> bool:
    """Delta spricht als der Agent in der Ich-Form (Solo-Raum UND Agent im Raum)."""
    return _current and _present


def reset() -> None:
    set_current(False)


# ----- Nur einmal vorlesen (Status-Board und Aktivitäts-Log) ---------------------------

def _key(text: str) -> str:
    return " ".join((text or "").lower().split()).rstrip(".!?")


class ReadOnce:
    """Was Delta aus Board und Log schon vorgelesen hat (Texte, normalisiert). Board-Einträge
    und Log-Zeilen, die hier stehen, kommen nicht mehr in Deltas Status-Schicht."""

    def __init__(self) -> None:
        self.read: set[tuple[str, str]] = set()

    def _seen(self, kind: str, text: str) -> bool:
        return (kind, _key(text)) in self.read

    def mark(self, kind: str, texts: list[str] | tuple[str, ...]) -> None:
        for t in texts:
            if t and _key(t):
                self.read.add((kind, _key(t)))

    def mark_board(self, board: dict | None, who: str = "") -> None:
        if not board:
            return
        p = f"{who}:" if who else ""
        self.mark(p + "doing", [board.get("doing") or ""])
        self.mark(p + "open", list(board.get("open") or []))
        self.mark(p + "done", list(board.get("done") or []))

    def mark_lines(self, lines: list[str] | None) -> None:
        self.mark("activity", list(lines or []))

    def board(self, board: dict | None, who: str = "") -> dict | None:
        """Board ohne schon vorgelesene Einträge; faq bleibt (Antworten auf Fragen, kein
        Vorlesen). Nichts Neues -> None (Block fällt weg). `who`: Absender (Boards weiterer
        Agenten/Helfer, eigener Schlüsselraum; Live 28.10.: fremder Eintrag ~7x vorgelesen)."""
        if not board:
            return board
        p = f"{who}:" if who else ""
        out = {
            "doing": "" if self._seen(p + "doing", board.get("doing") or "") else (board.get("doing") or ""),
            "open": [x for x in board.get("open") or [] if not self._seen(p + "open", x)],
            "done": [x for x in board.get("done") or [] if not self._seen(p + "done", x)],
        }
        if board.get("faq"):
            out["faq"] = board["faq"]
        if board.get("meta"):  # Kontext und Folgefragen je Eintrag (entrymeta.py): wie faq
            out["meta"] = board["meta"]
        return out if (out["doing"] or out["open"] or out["done"] or out.get("faq")
                       or out.get("meta")) else None

    def lines(self, lines: list[str] | None) -> list[str] | None:
        """Log-Zeilen ohne schon vorgelesene; keine neue -> None."""
        if not lines:
            return lines
        out = [x for x in lines if not self._seen("activity", x)]
        return out or None

    def is_read(self, kind: str, text: str) -> bool:
        return self._seen(kind, text)


# ----- Stimme: Deltas Session-TTS = Stimme des Agenten ---------------------------------

def call_voice(agent_voice: str | None, current: str | None, own: str,
               pick: str | None = None) -> str:
    """Solo: Stimme von Deltas Session-TTS (Bug 19.10.: Gruß Männerstimme, danach Frauenstimme).
    Mensch hat im Burger-Menü gewählt (`pick`, deltavoice.py): die gilt für den Rest des Calls,
    auch gegen den Wunsch des Agenten. Lead-Agent im Raum: seine (opvoice.pick_voice solo: ohne
    Wunsch Deltas eigene, also kein Wechsel beim Beitritt). Ohne Agent: die zuletzt
    gesprochene bleibt (Agent gegangen, kein Rückfall auf Deltas), vor dem ersten Agenten
    Deltas eigene `own`."""
    from .opvoice import own_voices_enabled  # noqa: PLC0415  (opvoice importiert solo)

    if pick:
        return pick
    if agent_voice and own_voices_enabled():
        return agent_voice
    if not own_voices_enabled():   # Produktentscheidung 28.10.: Wunschstimme des Agenten (--voice) zählt nicht
        return own
    return current or own


def delta_speaker(voice: str | None, by_op: dict[str, str], name_of: Callable[[str], str],
                  delta: str = "Delta") -> str:
    """Sprechername für Deltas eigene Transkriptzeilen (Produktentscheidung 28.10.): spricht Delta in der
    Stimme eines Agenten (Solo: Session-TTS = Stimme des Lead-Agenten), heißt die Zeile
    "<Agent> (Delta)", damit klar ist, dass nicht der Agent selbst gesprochen hat. `by_op` =
    {identity: Stimme} der anwesenden Agenten, der Lead zuerst. Keine Übereinstimmung -> `delta`."""
    if voice:
        for ident, v in by_op.items():
            if v == voice:
                name = name_of(ident)
                if name:
                    return f"{name} ({delta})"
    return delta


def apply_voice(tts: object, voice: str, current: str | None) -> str | None:
    """Deltas TTS auf `voice` stellen (wie voice.switch_voice: Stimme UND Sprache aus dem
    Namen). Gibt die nun gesetzte Stimme zurück; unverändert/ohne TTS -> `current`."""
    if not voice or voice == current:
        return current
    upd = getattr(tts, "update_options", None)
    if not callable(upd):
        return current
    upd(voice_name=voice, language="-".join(voice.split("-")[:2]) if "-" in voice else "en-US")
    return voice
