"""Bezug einer Aussage auf eine Karte oder Entscheidung (Produktentscheidung 28.10.2026): "Jeder sprechende Agent
soll beim Sprechen die passende Karte / das passende Fenster verknüpft einblenden können."

Eine Aussage (operator.say vom Agenten über CLI/MCP/Bridge, auch Helfer, und Deltas eigene Antwort
über das Werkzeug `show_ref`) trägt optional `ref`:

    {"kind": "card", "id": "<Karten-id>"}        eine show-Karte (Text, Code, Link, Bild, Datei)
    {"kind": "decision", "n": 3}                 Entscheidung #3 (auch {"id": "d1a2b3c4"})
    "card:<id>" | "decision:<n>" | "#<n>"        Kurzform, z. B. für die CLI (`say --ref card:<id>`)

Der Code prüft den Bezug (resolve): die Karte bzw. Entscheidung muss im Call existieren, sonst wird
der Bezug still verworfen (die Aussage selbst läuft unverändert). Die Seite bekommt den geprüften
Bezug auf `transcript.live` (phase ref / ref_end), öffnet das Fenster nur, wenn es zu oder
minimiert ist, und hebt die Karte hervor, solange der Satz läuft (web/ref.js). Keine Inhalte im Log.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable

KINDS = ("card", "decision")
_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_NUM = re.compile(r"^#?(\d{1,6})$")


def _num(v: object) -> int | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v if v > 0 else None
    if isinstance(v, str):
        m = _NUM.match(v.strip())
        if m and int(m[1]) > 0:
            return int(m[1])
    return None


def normalize(raw: object) -> dict | None:
    """Rohangabe -> {"kind": "card", "id"} bzw. {"kind": "decision", "n"} oder {"kind": "decision",
    "id"}; ungültig/leer -> None (nie ein Fehler: der Bezug ist nur Zugabe)."""
    if isinstance(raw, str):
        s = raw.strip()
        kind, _sep, rest = s.partition(":")
        kind = kind.strip().lower()
        if kind in KINDS and _sep:
            raw = {"kind": kind, "id": rest.strip()}
        elif _NUM.match(s):
            raw = {"kind": "decision", "n": s}
        else:
            return None
    if not isinstance(raw, dict):
        return None
    kind = str(raw.get("kind") or "").strip().lower()
    if kind == "card":
        cid = raw.get("id")
        return {"kind": "card", "id": cid} if isinstance(cid, str) and _ID.match(cid) else None
    if kind == "decision":
        n = _num(raw.get("n", raw.get("number")))
        if n is None:
            n = _num(raw.get("id"))
        if n is not None:
            return {"kind": "decision", "n": n}
        did = raw.get("id")
        return {"kind": "decision", "id": did} if isinstance(did, str) and _ID.match(did) else None
    return None


def resolve(ref: object, card_known: Callable[[str], bool], decisions: Iterable) -> dict | None:
    """Bezug gegen den Stand des Calls prüfen. Karte: `card_known(id)`. Entscheidung: Item mit
    Nummer bzw. id unter `decisions` (nicht abgelaufen). Ergebnis ist das, was die Seite bekommt:
    {"kind": "card", "id"} oder {"kind": "decision", "id", "n"}; nicht gefunden -> None."""
    r = normalize(ref)
    if r is None:
        return None
    if r["kind"] == "card":
        try:
            return r if card_known(r["id"]) else None
        except Exception:  # noqa: BLE001
            return None
    for it in decisions or ():
        if getattr(it, "state", "open") == "expired":
            continue
        did, num = getattr(it, "id", None), getattr(it, "number", None)
        hit = ("n" in r and num == r["n"]) or ("id" in r and did == r["id"])
        if hit and isinstance(did, str) and _ID.match(did) and isinstance(num, int):
            return {"kind": "decision", "id": did, "n": num}
    return None
