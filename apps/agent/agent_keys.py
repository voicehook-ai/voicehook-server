"""Agenten-Schlüssel je Konto (Kanban F2 = A, Inhaber Karte 39) und die Prüfung "eigener Agent
des Konto-Inhabers" (kanban-schnittstellen.md Abschnitt 10d).

Schlüssel: Präfix `vhak_`, auf der Kontoseite erzeugt und löschbar, gespeichert nur der
SHA-256-Hash plus die letzten vier Zeichen als Hinweis; der Klartext steht genau einmal in der
Antwort beim Erzeugen. Gebunden an Konto und Agent-Herkunft (`label`: für welchen Agenten der
Inhaber ihn ausgestellt hat).

Eigener Agent (owner_agent) ist NUR, wer das serverseitig belegt:
  (a) Join mit einem Agenten-Schlüssel des Kontos, dem der Raum gehört: der Server setzt dann im
      signierten LiveKit-Token das Attribut `vh.owner_agent=1` (der Client kann Attribute nicht
      ändern, kein canUpdateOwnMetadata); Bridge-Sessions tragen es als `owner_agent`.
  (b) Helfer-Credentials, die ein solcher Haupt-Agent ausgestellt hat (Relay-Besitzer prüfen).
  (c) Aufrufe mit einem `vhak_`-Schlüssel dieses Kontos.
  (d) Join mit der owner-delegierten Einladung "ow" (tokens.mint_owner_invite), die der Server
      nur dem angemeldeten Raum-Inhaber ausstellt (Call-Seite des Inhabers); gesetzt wird wie
      bei (a) das signierte Attribut, Helfer erben es über (b). Kein Schlüssel nötig.
Alles andere (Agenten von Gästen über die Raum-Einladung) ist kein eigener Agent. Nie aus dem
Request-Body, nie geraten: Lesefehler -> False.
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import secrets
import time
from typing import Any

from . import kanban_account as ka

log = logging.getLogger("agent.kanban.keys")

KEY_PREFIX = "vhak_"
OWNER_ATTR = ka.ATTR_OWNER_AGENT

_SCHEMA = """
CREATE TABLE IF NOT EXISTS kanban_agent_key (
  id TEXT PRIMARY KEY, account TEXT NOT NULL, label TEXT NOT NULL, hash TEXT NOT NULL UNIQUE,
  hint TEXT NOT NULL, created_at REAL NOT NULL, last_used REAL);
CREATE INDEX IF NOT EXISTS kanban_agent_key_acct ON kanban_agent_key(account);
"""


def _conn():
    from . import kanban_store as ks  # noqa: PLC0415  (gleiche Datei kanban.sqlite, 0600)

    c = ks.connect()
    c.executescript(_SCHEMA)
    return c


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _view(r: Any) -> dict:
    return {"id": r["id"], "label": r["label"], "hint": r["hint"], "created_at": r["created_at"],
            "last_used": r["last_used"]}


def create(account: str, label: str, *, now: float | None = None) -> tuple[dict, str]:
    """Neuer Schlüssel: (Ansicht ohne Klartext, Klartext genau einmal)."""
    now = time.time() if now is None else now
    token = KEY_PREFIX + secrets.token_urlsafe(32)
    kid = secrets.token_hex(8)
    c = _conn()
    try:
        c.execute("INSERT INTO kanban_agent_key(id, account, label, hash, hint, created_at) VALUES (?,?,?,?,?,?)",
                  (kid, account, label, _hash(token), token[-4:], now))
        row = c.execute("SELECT * FROM kanban_agent_key WHERE id = ?", (kid,)).fetchone()
    finally:
        c.close()
    log.info("kanban agent key created id=%s", kid)
    return _view(row), token


def list_keys(account: str) -> list[dict]:
    c = _conn()
    try:
        return [_view(r) for r in c.execute(
            "SELECT * FROM kanban_agent_key WHERE account = ? ORDER BY created_at", (account,))]
    finally:
        c.close()


def delete(account: str, kid: str) -> bool:
    c = _conn()
    try:
        return c.execute("DELETE FROM kanban_agent_key WHERE account = ? AND id = ?", (account, kid)).rowcount == 1
    finally:
        c.close()


def delete_account(account: str) -> int:
    """Konto gelöscht: alle Schlüssel des Kontos weg."""
    c = _conn()
    try:
        return c.execute("DELETE FROM kanban_agent_key WHERE account = ?", (account,)).rowcount
    finally:
        c.close()


# Geräte-Login (Produktentscheidung 09.11., Entscheidung Nr. 1 "Ja, beides", Karte XXXXXXXX (b)): der Rechner-
# Schlüssel vhdv_ aus `voicehook-agent connect`/`login` (device_store, Bestätigung im Browser,
# Trennen = sofort tot) gilt wie ein Agenten-Schlüssel dieses Kontos. Kunden kopieren nie einen
# Schlüssel. Kennung im signierten vh.owner_kid: "dev:<id>" (Widerruf je Aktion über key_alive).
DEVICE_KID = "dev:"


def is_key(token: object) -> bool:
    """Agenten-Schlüssel (vhak_) oder Rechner-Schlüssel (vhdv_)?"""
    from . import device_store  # noqa: PLC0415

    return isinstance(token, str) and token.startswith((KEY_PREFIX, device_store.TOKEN_PREFIX))


def _device(token: str) -> dict | None:
    from . import device_store  # noqa: PLC0415

    if not isinstance(token, str) or not token.startswith(device_store.TOKEN_PREFIX):
        return None
    return device_store.lookup(token)


def lookup(token: str, *, now: float | None = None) -> tuple[str, str] | None:
    """(Konto, Label) zum Klartext-Schlüssel, sonst None; setzt last_used. Ein Schlüssel eines
    gelöschten Kontos gilt nicht. Rechner-Schlüssel vhdv_: Label = Rechnername."""
    from .billing import db  # noqa: PLC0415

    dev = _device(token)
    if dev is not None:
        return dev["account"], dev["name"]
    if not token or not token.startswith(KEY_PREFIX):
        return None
    c = _conn()
    try:
        r = c.execute("SELECT * FROM kanban_agent_key WHERE hash = ?", (_hash(token),)).fetchone()
        if r is None:
            return None
        c.execute("UPDATE kanban_agent_key SET last_used = ? WHERE id = ?",
                  (time.time() if now is None else now, r["id"]))
    finally:
        c.close()
    if db.account(r["account"]) is None:
        return None
    return r["account"], r["label"]


def key_id(token: str, account: str) -> str | None:
    """Kennung (id) des Klartext-Schlüssels, wenn er GENAU zu `account` gehört, sonst None. Für das
    signierte Attribut vh.owner_kid der CLI (Inhaber-Aktionen, Entscheidung 28)."""
    if not account:
        return None
    dev = _device(token)
    if dev is not None:
        return DEVICE_KID + dev["id"] if dev["account"] == account else None
    if not token or not token.startswith(KEY_PREFIX):
        return None
    hit = lookup(token)
    if hit is None or hit[0] != account:
        return None
    c = _conn()
    try:
        r = c.execute("SELECT id FROM kanban_agent_key WHERE hash = ?", (_hash(token),)).fetchone()
    finally:
        c.close()
    return r["id"] if r else None


def key_alive(kid: str, account: str) -> bool:
    """Gibt es den Schlüssel `kid` dieses Kontos noch? (Widerruf wirkt je Inhaber-Aktion sofort.)"""
    if not kid or not account:
        return False
    if kid.startswith(DEVICE_KID):   # Rechner: getrennt = sofort tot
        from . import device_store  # noqa: PLC0415

        return device_store.alive(kid[len(DEVICE_KID):], account)
    c = _conn()
    try:
        return c.execute("SELECT 1 FROM kanban_agent_key WHERE id = ? AND account = ?",
                         (kid, account)).fetchone() is not None
    finally:
        c.close()


def owner_account(token: str, room: str) -> str | None:
    """Konto, wenn `token` ein Agenten-Schlüssel GENAU des Kontos ist, das den Raum angelegt hat
    (kanban_account.account_for_room, eine Quelle: Ersteller, nie der Zahler), sonst None."""
    hit = lookup(token) if is_key(token) else None
    acc = ka.account_for_room(room) if hit else None
    return acc if acc and hit and hit[0] == acc else None


def owns_room(token: str, room: str) -> bool:
    """Ist `token` ein Agenten-Schlüssel des Kontos, dem `room` gehört? (Join-Prüfung (a))."""
    return owner_account(token, room) is not None


def attrs_owner(attrs: object, account: str | None) -> bool:
    """Signiertes vh.owner_agent=1 UND Konto-Tag des aktuellen Raumkontos (nie ohne Konto)."""
    return (isinstance(attrs, dict) and attrs.get(OWNER_ATTR) == "1" and bool(account)
            and ka.acct_matches(attrs, account))


def _participants(room: str) -> list[dict]:
    from . import server as srv  # noqa: PLC0415

    return srv._lk_participants(room) or []


def participant_owner(room: str, identity: str) -> bool:
    """Trägt der Teilnehmer `identity` im Raum das signierte Attribut vh.owner_agent=1 mit dem Tag
    des aktuellen Raumkontos? (LiveKit-Teilnehmerliste, serverseitig.) Nicht lesbar -> False."""
    acc = ka.account_for_room(room)
    with contextlib.suppress(Exception):
        for p in _participants(room):
            if p.get("identity") == identity:
                return attrs_owner(p.get("attributes"), acc)
    return False


def session_owner(s: Any) -> bool:
    """Relay-Besitzer (Bridge-/MCP-Session oder Helfer-Hub einer CLI): stammt er von einem
    eigenen Agenten des Inhabers DIESES Kontos? Bridge/Hub: Flag plus Konto-Tag aus dem Join,
    verglichen mit dem aktuellen Raumkonto; sonst (nach Neustart) die Teilnehmerliste."""
    room, ident = getattr(s, "room_name", ""), getattr(s, "identity", "")
    flag = getattr(s, "owner_agent", None)
    if flag is not None:
        acc = ka.account_for_room(room) if room else None
        return bool(flag) and bool(acc) and getattr(s, "owner_acct", None) == ka.tag(acc)
    return bool(room and ident) and participant_owner(room, ident)
