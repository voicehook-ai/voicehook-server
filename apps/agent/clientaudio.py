"""Client-Telemetrie der Audio-Wiedergabe (Produktentscheidung 28.10.2026: Stimme klingt manchmal gedehnt).

Die Call-Seite liest alle 5 s die WebRTC-Statistik (inbound-rtp, kind=audio) der Remote-Tracks und
schickt die DELTAS seit dem letzten Intervall als Daten-Topic TOPIC an den Worker. Der Worker
schreibt je Paket EINE Logzeile `[client-audio] ...`. Nur Zahlen, nie Gesprächsinhalte.

Dehnung im Log: decel_ms (insertedSamplesForDeceleration) = Browser dehnt Audio, weil der
Jitter-Puffer leerläuft; accel_ms = Browser rafft. concealed_ms = erfundene Samples (Paketverlust
/ Lücke). Ohne Dehnung bleiben decel_ms, concealed_ms nahe 0 bei jb_ms im Normalbereich.
"""

from __future__ import annotations

import json
import math
import re
from typing import Any

TOPIC = "client.audio.stats"   # Seite -> Worker, ein Paket je Remote-Audio-Track und Intervall
MAX_BYTES = 2048
DEFAULT_RATE = 48000
_COUNTERS = ("recv", "concealed", "silent_concealed", "events", "insert", "remove", "pkts", "lost")
_OWNER_BAD = re.compile(r"[^A-Za-z0-9._:@-]")
_BLOCKED = ("autoplay",)   # Grund, warum der Browser nicht abspielt


def _num(v: Any, hi: float = 1e12) -> float | None:
    """Endliche Zahl >= 0 (bool zählt nicht), sonst None."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    f = float(v)
    return f if math.isfinite(f) and 0 <= f <= hi else None


def parse(raw: bytes) -> dict | None:
    """Paket -> geprüfte Zahlen oder None (zu groß, kein JSON, keine Bewegung, Unsinn)."""
    if not isinstance(raw, (bytes, bytearray)) or len(raw) > MAX_BYTES:
        return None
    try:
        d = json.loads(bytes(raw).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(d, dict):
        return None
    out: dict[str, Any] = {}
    for k in _COUNTERS:
        v = _num(d.get(k), 1e10)
        out[k] = 0.0 if v is None and d.get(k) is None else v
        if out[k] is None:
            return None
    rate = _num(d.get("rate"), 192000) if d.get("rate") is not None else float(DEFAULT_RATE)
    if rate is None or rate < 8000:
        return None
    out["rate"] = rate
    for k in ("jb_ms", "jitter_ms"):
        v = _num(d.get(k), 1e7) if d.get(k) is not None else 0.0
        if v is None:
            return None
        out[k] = v
    if out["recv"] <= 0:
        return None
    owner = d.get("owner")
    out["owner"] = _OWNER_BAD.sub("", owner)[:40] if isinstance(owner, str) else ""
    # Hört der Mensch es? (Gast 10.11.: recv_s=5.0 lost=0, aber Autoplay gesperrt.) Fehlt bei
    # alten Seiten -> None; nur bool zählt, blocked nur aus der festen Liste, sonst verworfen.
    playing = d.get("playing")
    out["playing"] = playing if isinstance(playing, bool) else None
    blocked = d.get("blocked")
    out["blocked"] = blocked if blocked in _BLOCKED else None
    return out


def log_line(room: str, identity: str, s: dict) -> str:
    """Eine Zeile, nur Metadaten. s kommt aus parse()."""
    rate = s["rate"]

    def ms(samples: float) -> int:
        return round(samples * 1000.0 / rate)

    return (f"[client-audio] room={room} from={_OWNER_BAD.sub('', identity or '')[:12]} "
            f"track={s['owner'] or '-'} recv_s={s['recv'] / rate:.1f} concealed_ms={ms(s['concealed'])} "
            f"decel_ms={ms(s['insert'])} accel_ms={ms(s['remove'])} jb_ms={s['jb_ms']:.0f} "
            f"jitter_ms={s['jitter_ms']:.0f} lost={int(s['lost'])}"
            + ("" if s.get("playing") is None else f" playing={int(s['playing'])}")
            + (f" blocked={s['blocked']}" if s.get("blocked") else ""))
