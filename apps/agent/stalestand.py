"""Sichtbar veralteter Stand (Produktentscheidung 08.10.2026, Stufe 3 A).

Meldet sich ein aktiver Operator-Agent länger als stale_visible_s() (Default 180 s, Env
VOICEHOOK_STALE_VISIBLE_S, 0 = aus) weder mit Board (operator.status) noch mit Log
(operator.activity), gilt sein Stand als veraltet:

- Browser (web/voice.html): Zusatz "Stand veraltet seit N Min" am Agenten-Chip.
- Delta: fragt der Nutzer nach dem Stand, sagt Delta in einem Satz ehrlich, dass der
  Agent seit N Minuten keinen Stand gemeldet hat, plus den letzten bekannten Stand.
  Code entscheidet (relay.RelayAgent.llm_node / on_user_text), kein Modellurteil.

Aktiv-Regel wie bridge.Session.working (stale_error, #198): Board mit doing/open, ein
say in den letzten ACTIVE_SAY_S oder seit Join länger als JOIN_GRACE_S noch kein Board.
Status-Takt-Frische (#196, 60 s) und stale_error (#198, 60 s) bleiben unberührt.
"""

from __future__ import annotations

import math
import os

from . import lang as call_lang
from .guide import agent_refs

STALE_VISIBLE_S = 180.0
ACTIVE_SAY_S = 300.0     # wie bridge.ACTIVE_SAY_S
JOIN_GRACE_S = 60.0      # wie bridge.STALE_ERROR_S (Join-Teil der Aktiv-Regel)


def stale_visible_s() -> float:
    """VOICEHOOK_STALE_VISIBLE_S (Sekunden, Default 180); 0 = aus, ungültig/negativ -> Default."""
    raw = os.environ.get("VOICEHOOK_STALE_VISIBLE_S", "").strip()
    if not raw:
        return STALE_VISIBLE_S
    try:
        v = float(raw)
    except ValueError:
        return STALE_VISIBLE_S
    return v if math.isfinite(v) and v >= 0 else STALE_VISIBLE_S


def stale_minutes(now: float, *, board: dict | None, board_at: float | None,
                  activity_at: float | None, said_at: float | None, joined_at: float | None,
                  threshold: float | None = None) -> int | None:
    """Minuten seit dem letzten Board-/Log-Update, wenn der Agent aktiv ist und das länger
    als die Schwelle her ist; sonst None. Ohne je ein Update zählt die Zeit seit dem Join."""
    threshold = stale_visible_s() if threshold is None else threshold
    if threshold <= 0 or joined_at is None:
        return None
    stamps = [t for t in (board_at, activity_at) if t is not None]
    last = max(stamps) if stamps else joined_at
    working = bool(board and (board.get("doing") or board.get("open")))
    said = said_at is not None and now - said_at <= ACTIVE_SAY_S
    never = board_at is None and now - joined_at > JOIN_GRACE_S
    if not (working or said or never):
        return None
    age = now - last
    return int(age // 60) if age > threshold else None


def _who(name: str | None) -> str:
    nom = agent_refs(name)["nom"]
    return nom[:1].upper() + nom[1:]


def _minutes(n: int) -> str:
    if call_lang.is_en():
        return "a minute" if n == 1 else f"{n} minutes"
    return "einer Minute" if n == 1 else f"{n} Minuten"


def _head(name: str | None, minutes: int) -> str:
    from . import solo as solo_mode  # noqa: PLC0415

    if solo_mode.first_person():  # Solo: Delta ist der Agent, Ich-Form
        if call_lang.is_en():
            return f"I have not updated my status for {_minutes(minutes)}"
        return f"Ich habe seit {_minutes(minutes)} keinen neuen Stand"
    if call_lang.is_en():
        return f"{_who(name)} has not reported a status for {_minutes(minutes)}"
    return f"{_who(name)} hat seit {_minutes(minutes)} keinen Stand gemeldet"


def stale_sentence(name: str | None, minutes: int, last: str | None = None) -> str:
    """Fester Satz: "Claude hat seit 4 Minuten keinen Stand gemeldet, zuletzt hieß es:
    Claude baut den Login." (`last` = status_sentence des letzten Boards oder None)."""
    head = _head(name, minutes)
    if not last:
        return head + "."
    if call_lang.is_en():
        return f"{head}, the last update was: {last.strip().rstrip('.')}."
    return f"{head}, zuletzt hieß es: {last.strip().rstrip('.')}."


def stale_instruction(name: str | None, minutes: int, desc: str) -> str:
    """Letzter bekannter Stand nur als Feed-Zeile (oft englische Tool-Beschreibung, nie roh
    vorlesen, 08.10.): Delta formuliert genau einen Satz mit festem Anfang."""
    from .statustakt import TAKT_MARK

    head = _head(name, minutes)
    if call_lang.is_en():
        return (f"{TAKT_MARK} Say exactly one sentence now in the user's language. It starts "
                f"verbatim with \"{head}\" and then states the last known status in your own "
                f"words and concisely, based only on this line from the activity log: \"{desc}\". "
                "Never read it out verbatim, no tool names, no times, invent nothing, no "
                "question, no holding line.")
    return (f"{TAKT_MARK} Sag jetzt genau einen Satz in der Sprache des Nutzers. Er beginnt "
            f"wörtlich mit \"{head}\" und nennt danach sinngemäß und bündig den letzten "
            f"bekannten Stand, Grundlage ist nur diese Zeile aus dem Aktivitätslog: \"{desc}\". "
            "Lies sie nie wörtlich vor, keine Tool-Namen, keine Uhrzeit, nichts dazuerfinden, "
            "keine Frage, kein Wartesatz.")
