"""Sprechanweisung des eigenen Haupt-Agenten an Delta (Produktentscheidung 09.11., Call ember-orbit-pulse-BBJ6,
Karte XXXXXXXX): „… dass Timo direkte Sprechanweisungen an Delta geben kann, aber so, dass Delta halt
diese Aussage macht und nicht Timo via say … dass Delta die Aussagen gebündelt bearbeitet und dann
selber entscheidet, in welcher Reihenfolge er was sagt.“

Transport (abgestimmt mit Ilka, CLI voicehook-agent#180 `tell-delta`):
* Agent -> Worker, Topic `delta.tell`: {"id", "text", "verbatim": bool, "priority": "normal"|"vorrang"}.
* Worker -> Absender, Topic `delta.tell_status`: {"id", "state": queued|spoken|covered|rejected, "reason"?}.
  spoken erst, wenn Delta es gesagt hat; covered = der Inhalt war im Call schon gesagt.
Nur signierte eigene Agenten des Raum-Kontos (kanban_live.is_owner_agent), Gäste: rejected.
Die Anweisung kommt in Deltas Ansage-Liste (relay._announce_add): gesprochen in der nächsten echten
Pause, vorrang vorne, nie über laufende Rede. Reine Logik, ohne livekit. Nie Inhalte loggen.
"""
from __future__ import annotations

import json
from typing import Any

from . import lang as call_lang

TOPIC_TELL = "delta.tell"
TOPIC_TELL_STATUS = "delta.tell_status"
KEY_PREFIX = "tell "
PRIORITIES = ("normal", "vorrang")
TEXT_MAX = 1500   # bestehende Grenze für Agenten-Kontext (decide --context), keine neue Zahl
ID_MAX = 80


def parse(data: bytes | str | dict) -> tuple[dict | None, str | None]:
    """-> (Anweisung, None) oder (None, Fehlergrund). Felder geprüft, Text gekürzt nie, abgelehnt."""
    try:
        d = data if isinstance(data, dict) else json.loads(data.decode() if isinstance(data, bytes) else data)
    except (ValueError, UnicodeDecodeError, AttributeError):
        return None, "invalid_json"
    if not isinstance(d, dict):
        return None, "invalid_json"
    tid = str(d.get("id") or "").strip()
    text = " ".join(str(d.get("text") or "").split())
    prio = str(d.get("priority") or "normal").strip().lower()
    if not tid or len(tid) > ID_MAX:
        return None, "invalid_id"
    if not text:
        return None, "empty_text"
    if len(text) > TEXT_MAX:
        return None, "text_too_long"
    if prio not in PRIORITIES:
        return None, "invalid_priority"
    return {"id": tid, "text": text, "verbatim": d.get("verbatim") is True, "priority": prio}, None


def raw_id(data: bytes | str | dict) -> str:
    """id eines (auch ungültigen) Pakets für die Ablehnung, sonst ""."""
    try:
        d = data if isinstance(data, dict) else json.loads(data.decode() if isinstance(data, bytes) else data)
    except (ValueError, UnicodeDecodeError, AttributeError):
        return ""
    return str(d.get("id") or "")[:ID_MAX] if isinstance(d, dict) else ""


def key(sender: str, tid: str) -> str:
    return f"{KEY_PREFIX}{sender}:{tid}"[:240]


def instruction(text: str, who: str | None) -> str:
    """Anweisung an Delta (kein Wortlaut verlangt): inhaltstreu in eigenen Worten."""
    from .statustakt import TAKT_MARK2  # noqa: PLC0415  Takt-Marke: llm_node wertet nie die alte Nutzerfrage aus

    name = who or call_lang.pick("Der Agent", "The agent")
    return TAKT_MARK2 + " " + call_lang.pick(
        f"{name} bittet dich, das jetzt dem Nutzer zu sagen: «{text}» Sag es selbst, kurz und natürlich, "
        "in ein bis zwei Sätzen. Inhalt vollständig: Zahlen, Namen, Befehle und Entscheidungen exakt, "
        "nichts hinzufügen, keine eigenen Behauptungen. Keine Einleitung wie „{name} sagt“.",
        f"{name} asks you to tell the user this now: «{text}» Say it yourself, short and natural, in one "
        "or two sentences. Keep the content complete: numbers, names, commands and decisions exactly, add "
        "nothing, no claims of your own. No intro like \"{name} says\".",
    ).replace("{name}", name)


def status(tid: str, state: str, reason: str | None = None) -> bytes:
    out: dict[str, Any] = {"id": tid, "state": state}
    if reason:
        out["reason"] = reason
    return json.dumps(out).encode()
