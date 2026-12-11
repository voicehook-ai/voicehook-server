"""Konto-Kanban: EINE Quelle fuer "welchem Konto gehoert der Raum" und das signierte Konto-Merkmal
(Inhaber Karte 39: Kanban nur fuer EIGENE Agenten und den Konto-Inhaber, nie fuer Gaeste oder
andere Konten).

`account_for_room(room)` = Ersteller-Konto des Raums (Produktentscheidung 26.10.: Inhaber ist IMMER der
Ersteller, auch wenn ein Gast mit eigenem Guthaben zahlt; das Wallet bestimmt weder Inhaber noch
Kanban-Konto). Anonym erstellte Raeume haben kein Konto (fail-closed). Worker (KanbanLive),
Token-Ausstellung (server) und Agenten-Schluessel (K3) nutzen dieselbe Funktion. Wer "eigener
Agent" bzw. "Owner-Mensch" ist, belegt der Server im signierten
Token: `vh.owner_agent=1` bzw. `vh.owner=1` PLUS `vh.owner_acct=<tag(Konto)>`. Der Worker
vergleicht den Tag mit dem aktuellen Raumkonto; ein Token, das fuer ein anderes Konto ausgestellt
wurde, zaehlt nicht. Fehlt der Tag: fremd (fail-closed)."""

from __future__ import annotations

import hashlib
import logging

log = logging.getLogger("agent.kanban.account")

ATTR_OWNER_AGENT = "vh.owner_agent"
ATTR_OWNER_ACCT = "vh.owner_acct"
# Signiert, nur wenn der CLI-Join selbst den Agenten-Schlüssel vhak_ des Raum-Kontos vorwies (nicht
# bei ow-Einladung, Login oder Bridge): Bedingung für Inhaber-Aktionen (Inhaber, Entscheidung 28).
ATTR_OWNER_KEY = "vh.owner_key"   # Wert: Konto-Tag (tag(Konto)) des Schlüssels
ATTR_OWNER_KID = "vh.owner_kid"   # Kennung des Schlüssels: je Inhaber-Aktion geprüft (Widerruf sofort)
OWNER_KEY_TTL_S = 3600            # Höchstlaufzeit eines LiveKit-Tokens mit vh.owner_key


def tag(account: str) -> str:
    """Kurzer, nicht umkehrbarer Konto-Tag fuer das Token-Attribut (Attribute sind im Raum sichtbar)."""
    return hashlib.sha256(("vh-kanban:" + account).encode("utf-8")).hexdigest()[:16]


def account_for_room(room: str) -> str | None:
    """Ersteller-Konto des Raums (billing.db.room_creator), nie der Zahler. Lesefehler -> None."""
    try:
        from .billing import db  # noqa: PLC0415

        return db.room_creator(room) or None
    except Exception as e:  # noqa: BLE001
        log.warning("kanban account lookup: %s", type(e).__name__)
        return None


def owner_attrs(account: str) -> dict[str, str]:
    """Token-Attribute eines eigenen Agenten dieses Kontos."""
    return {ATTR_OWNER_AGENT: "1", ATTR_OWNER_ACCT: tag(account)}


def acct_matches(attrs: object, account: str | None) -> bool:
    return bool(account) and isinstance(attrs, dict) and attrs.get(ATTR_OWNER_ACCT) == tag(account or "")


def helper_key(sender: str) -> str:
    """Schluessel eines Helfers (seine Session, nie das Relay-Label): die EINE Form fuer Worker
    (K2) und API (K3)."""
    from . import decisions  # noqa: PLC0415

    return decisions.source_key(None, sender)
