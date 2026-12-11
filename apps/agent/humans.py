"""Wer gilt als Mensch? Eine Quelle für Worker (CallGuard) und HTTP-Dienst (Janitor,
Operator-Gate). Ohne livekit-Import, damit der HTTP-Dienst leicht bleibt.

Nicht menschlich: LiveKit kind AGENT (Delta-Worker), Attribut vh.role=agent (Operator-
Token aus /api/token?invite=1) und bekannte Bot-Identitäten (voice-ai, agent-AJ_*,
claude-*, hermes-*, ...; spiegelt vhPresenceSlotFor() in web/voice.html) und der
versteckte Mitschnitt (Identität rec-*, hidden: Browser sehen ihn nie, ListParticipants
schon). Unbekannte Identitäten zählen als Mensch (nie einen echten Menschen rauswerfen).
"""

from __future__ import annotations

import os
import re
from typing import Any

NON_HUMAN_IDENTITY = re.compile(
    r"^(voice-ai|agent-AJ_)"
    r"|^(claude|hermes|cursor|openclaw|zeroclaw|codex|gemini|gpt|grok|llama|qwen|deepseek|senior|agent-cli)-",
    re.IGNORECASE,
)
RECORDER_PREFIX = "rec-"  # Mitschnitt (devbox ~/voicehook-recorder): kein Mensch, kein Agent
_AGENT_KINDS = {4, "4", "AGENT", "PARTICIPANT_KIND_AGENT"}
DEFAULT_NO_HUMAN_SECONDS = 120.0  # Reconnect-Frist (Produktentscheidung 05.10.: 120 s, Handy war 62 s weg)
# Längere Frist, wenn Agenten (Operatoren/Bridge) im Raum warten und der letzte Mensch
# unerwartet weg ist (Vorfall 07.10. bold-drift-brisk-5V3H: Laptop-Schlaf, Raum nach
# 120 s gelöscht, Claude flog raus). Bewusstes Auflegen und Räume ohne Agenten: 120 s.
DEFAULT_AGENT_NO_HUMAN_SECONDS = 300.0


def is_recorder(identity: str) -> bool:
    return (identity or "").startswith(RECORDER_PREFIX)


def is_system_kind(kind: Any) -> bool:
    """LiveKit ParticipantKind AGENT: entsteht nur per Agent-Dispatch des Servers (Worker-Schluessel),
    nie aus einem Token, das /api/token ausstellt. Einziges Merkmal "Systemteilnehmer", das ein
    Gast nicht selbst waehlen kann (anders als die Identitaet)."""
    return kind in _AGENT_KINDS or getattr(kind, "value", None) == 4


def human_identity_ok(identity: str) -> bool:
    """Darf ein MENSCHEN-Token (Einladung, host-call, invite-room, live-room) diese Identitaet tragen?
    Nein fuer Bot-/Mitschnitt-Identitaeten (NON_HUMAN_IDENTITY, RECORDER_PREFIX): sonst zaehlte ein
    Gast weder als Mensch noch als Agent und hoerte Kanban-Inhalte mit (Gegenpruefung 26.10.). Der
    Browser sendet host-*/gast-*, der Mitschnitt mintet selbst, Agenten kommen ueber invite=1."""
    return not is_recorder(identity) and not NON_HUMAN_IDENTITY.search(identity or "")


def is_human(identity: str, kind: Any = None, attributes: dict | None = None) -> bool:
    if is_recorder(identity):
        return False
    if is_system_kind(kind):
        return False
    if (attributes or {}).get("vh.role") == "agent":
        return False
    return not NON_HUMAN_IDENTITY.search(identity or "")


def no_human_seconds() -> float:
    """VH_IDLE_NO_HUMAN_SECONDS (Default 120): Worker-Deckel und Server-Janitor gleich."""
    try:
        v = float(os.environ.get("VH_IDLE_NO_HUMAN_SECONDS", ""))
    except ValueError:
        return DEFAULT_NO_HUMAN_SECONDS
    return v if v > 0 else DEFAULT_NO_HUMAN_SECONDS


def agent_no_human_seconds() -> float:
    """VH_IDLE_NO_HUMAN_AGENT_SECONDS (Default 300): Frist mit wartenden Agenten nach
    unerwartetem Verbindungsabbruch des letzten Menschen. Nie kürzer als die Grundfrist."""
    try:
        v = float(os.environ.get("VH_IDLE_NO_HUMAN_AGENT_SECONDS", ""))
    except ValueError:
        v = DEFAULT_AGENT_NO_HUMAN_SECONDS
    if not v > 0:
        v = DEFAULT_AGENT_NO_HUMAN_SECONDS
    return max(v, no_human_seconds())


def grace_seconds(*, agents: bool, deliberate: bool,
                  base: float | None = None, with_agents: float | None = None) -> float:
    """Frist ohne Menschen. Lang, sobald der letzte Mensch NICHT selbst aufgelegt hat (unerwarteter
    Abbruch, z. B. Handy im Hintergrund, Produktentscheidung 15.11.: „Ich will, dass es auch mit Hintergrund
    funktioniert“), auch ohne wartende Agenten; bewusstes Auflegen: Grundfrist (Produktentscheidung 04.10.:
    Sessions ohne Mensch immer beenden). `agents` bleibt für Aufrufer und Log, entscheidet nicht mehr."""
    del agents
    b = no_human_seconds() if base is None else base
    if not deliberate:
        return max(b, agent_no_human_seconds() if with_agents is None else with_agents)
    return b


_NO_HUMAN_REASONS = {"idle_no_human", "no_human"}


def ended_message(reason: str | None, grace_s: float | None = None) -> str:
    """Klartext für Agenten (Bridge), damit sie dem Menschen erklären können, was passiert ist."""
    r = (reason or "").strip()
    if r in _NO_HUMAN_REASONS:
        if grace_s:
            return (f"Der Raum wurde beendet, weil seit {int(round(grace_s))} s kein Mensch "
                    "mehr verbunden war.")
        return (f"Der Raum wurde beendet, weil kein Mensch mehr verbunden war (Frist "
                f"{int(no_human_seconds())} s, mit wartendem Agenten "
                f"{int(agent_no_human_seconds())} s).")
    if not r:
        return "Der Raum wurde beendet."
    return f"Der Raum wurde beendet (Grund: {r})."
