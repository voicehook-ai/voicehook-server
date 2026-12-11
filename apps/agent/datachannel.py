"""Datenkanal zwischen Agenten im Call (Produktentscheidung 17.10.2026): JSON, Text und Dateien.

Topic operator.data, nur Operator -> Operator: nie gesprochen, nie an Delta (Worker,
LiveKit kind 4), nie an Menschen oder Browser. Der Server publiziert es ausschließlich mit
destination_identities = die aufgelösten Operator-Identitäten (nie Broadcast).

Paket (Wire): {id, from, from_identity, to, to_identities, kind: json|text|file, name?,
mime?, payload | (url, file_id, size), ts}. to_identities = die vom Server aufgelösten Ziele;
der Empfänger prüft nur seine Identity dagegen (Label nie neu auflösen, Chip-Label und
Join-Label weichen ab: ohne Label, Klammern, Modell-Umbenennung). Inline höchstens bridge.MAX_PAYLOAD_BYTES (ganzes
JSON-Paket), sonst 413 mit Hinweis auf den Upload.

Größere Dateien: POST /api/bridge/upload (roher Body) legt sie im Speicher dieses Prozesses
ab (FILES), gebunden an den Raum; GET /api/bridge/file/<id> liefert sie nur mit dem Bearer
einer Session im selben Raum (sonst 404, ohne Hinweis, ob es die Datei gibt). Ablauf nach
FILE_TTL_S oder mit dem Call-Ende (letzte Bridge-Session des Raums endet, Raum gelöscht).
Deckel je Datei, je Raum und gesamt; laufende Uploads reservieren ihren Platz vorab gegen
Raum- und Gesamtdeckel (Speicher im Flug zählt mit), höchstens UPLOADS_PER_SESSION
gleichzeitig je Session (sonst 429). Abgelaufenes räumt der Guard-Takt weg; nie auf Platte.

Logs: nur Metadaten (kind, Größe, Anzahl Ziele), nie Inhalt, Dateiname oder Payload.
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import re
import secrets
import time
from dataclasses import dataclass, field
from typing import Any

TOPIC = "operator.data"
KINDS = ("json", "text", "file")
FILE_PATH = "/api/bridge/file/"
NAME_MAX = 200
MIME_MAX = 100
ID_MAX = 64

FILE_MAX_BYTES = 10 * 1024 * 1024        # je Datei (Env VOICEHOOK_BRIDGE_FILE_MAX_BYTES)
ROOM_MAX_BYTES = 25 * 1024 * 1024        # je Raum (Env VOICEHOOK_BRIDGE_ROOM_FILES_MAX_BYTES)
TOTAL_MAX_BYTES = 250 * 1024 * 1024      # gesamt, >= 10 volle Räume (Env VOICEHOOK_BRIDGE_FILES_MAX_BYTES)
UPLOADS_PER_SESSION = 2                  # gleichzeitige Uploads je Session
ROOM_MAX_FILES = 50
FILE_TTL_S = 3600.0                      # Env VOICEHOOK_BRIDGE_FILE_TTL_S

_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_FILE_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_MIME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]{0,62}/[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]{0,62}$")


class DataError(Exception):
    """Fehler mit HTTP-Status (Routen machen daraus HTTPException)."""

    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail


def _env_num(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    try:
        v = float(raw) if raw else default
    except ValueError:
        return default
    return v if v > 0 else default


def file_max() -> int:
    return int(_env_num("VOICEHOOK_BRIDGE_FILE_MAX_BYTES", FILE_MAX_BYTES))


def room_max() -> int:
    return int(_env_num("VOICEHOOK_BRIDGE_ROOM_FILES_MAX_BYTES", ROOM_MAX_BYTES))


def total_max() -> int:
    return int(_env_num("VOICEHOOK_BRIDGE_FILES_MAX_BYTES", TOTAL_MAX_BYTES))


def file_ttl() -> float:
    return _env_num("VOICEHOOK_BRIDGE_FILE_TTL_S", FILE_TTL_S)


def human_size(n: int, lang: str = "de") -> str:
    """1234 -> "1,2 KB" (DE) / "1.2 KB" (EN)."""
    if n < 1024:
        out = f"{n} B"
    elif n < 1024 * 1024:
        out = f"{n / 1024:.1f} KB"
    else:
        out = f"{n / (1024 * 1024):.1f} MB"
    return out.replace(".", ",") if lang != "en" else out


def clean_name(name: object) -> str:
    """Dateiname: nur der letzte Pfadteil, ohne Steuerzeichen, max NAME_MAX."""
    s = "".join(ch for ch in str(name or "") if ch.isprintable())
    s = re.split(r"[\\/]", s)[-1].strip()
    if len(s) > NAME_MAX:
        raise DataError(422, f"name max {NAME_MAX} characters")
    return s


def clean_mime(mime: object) -> str:
    s = str(mime or "").strip().lower()
    if not s:
        return ""
    s = s.split(";", 1)[0].strip()
    if len(s) > MIME_MAX or not _MIME_RE.match(s):
        raise DataError(422, "mime must look like type/subtype")
    return s


# ----- Dateien im Speicher, raumgebunden ------------------------------------------------

@dataclass
class StoredFile:
    room: str
    data: bytes
    name: str
    mime: str
    owner: str
    created: float = field(default_factory=time.monotonic)

    @property
    def size(self) -> int:
        return len(self.data)


class FileStore:
    """In-memory, ein Prozess (wie bridge.REGISTRY). Läuft in der Event-Loop, kein Lock."""

    def __init__(self) -> None:
        self._items: dict[str, StoredFile] = {}
        self._inflight: dict[str, int] = {}   # Raum -> reservierte Bytes laufender Uploads
        self._uploads: dict[str, int] = {}    # Session-Identity -> laufende Uploads

    def __len__(self) -> int:
        return len(self._items)

    def purge(self, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        ttl = file_ttl()
        for fid in [k for k, v in self._items.items() if now - v.created > ttl]:
            del self._items[fid]

    def room_bytes(self, room: str) -> int:
        return sum(v.size for v in self._items.values() if v.room == room)

    def reserve(self, room: str, owner: str, n: int) -> None:
        """Vor dem Lesen des Bodys: n Bytes gegen Raum- und Gesamtdeckel reservieren (zählt
        gespeicherte plus laufende Uploads) und einen Upload-Platz der Session belegen."""
        self.purge()
        if self._uploads.get(owner, 0) >= UPLOADS_PER_SESSION:
            raise DataError(429, f"too many uploads at once (max {UPLOADS_PER_SESSION} per session)")
        if self.room_bytes(room) + self._inflight.get(room, 0) + n > room_max():
            raise DataError(413, f"file storage of this call is full (max {room_max()} bytes)")
        if sum(v.size for v in self._items.values()) + sum(self._inflight.values()) + n > total_max():
            raise DataError(413, "file storage is full, try again later")
        self._inflight[room] = self._inflight.get(room, 0) + n
        self._uploads[owner] = self._uploads.get(owner, 0) + 1

    def release(self, room: str, owner: str, n: int) -> None:
        left = self._inflight.get(room, 0) - n
        if left > 0:
            self._inflight[room] = left
        else:
            self._inflight.pop(room, None)
        cnt = self._uploads.get(owner, 0) - 1
        if cnt > 0:
            self._uploads[owner] = cnt
        else:
            self._uploads.pop(owner, None)

    def put(self, room: str, data: bytes, *, name: str, mime: str, owner: str) -> str:
        self.purge()
        if len(data) > file_max():
            raise DataError(413, f"file too large (max {file_max()} bytes)")
        mine = [v for v in self._items.values() if v.room == room]
        if len(mine) >= ROOM_MAX_FILES:
            raise DataError(413, f"too many files in this call (max {ROOM_MAX_FILES})")
        if sum(v.size for v in mine) + len(data) > room_max():
            raise DataError(413, f"file storage of this call is full (max {room_max()} bytes)")
        if sum(v.size for v in self._items.values()) + len(data) > total_max():
            raise DataError(413, "file storage is full, try again later")
        fid = secrets.token_hex(16)
        self._items[fid] = StoredFile(room=room, data=data, name=name, mime=mime, owner=owner)
        return fid

    def get(self, room: str, fid: str) -> StoredFile | None:
        """Nur im eigenen Raum; fremder Raum = unbekannt (kein Info-Leak)."""
        self.purge()
        it = self._items.get(fid) if _FILE_ID_RE.match(fid or "") else None
        return it if it is not None and it.room == room else None

    def expires_in(self, fid: str) -> int:
        it = self._items.get(fid)
        if it is None:
            return 0
        return max(0, int(file_ttl() - (time.monotonic() - it.created)))

    def drop_room(self, room: str) -> int:
        gone = [k for k, v in self._items.items() if v.room == room]
        for k in gone:
            del self._items[k]
        return len(gone)


FILES = FileStore()


def file_url(fid: str) -> str:
    return f"{FILE_PATH}{fid}"


def file_id_from(url: str | None, file_id: str | None) -> str | None:
    """file_id direkt oder aus einer eigenen Download-URL (/api/bridge/file/<id>, auch
    absolut). Fremde URLs: 422 (nie Links auf beliebige Seiten weiterreichen)."""
    if file_id:
        return file_id.strip()
    if not url:
        return None
    path = url.strip()
    m = re.search(r"/api/bridge/file/([0-9a-f]{32})$", path.split("?", 1)[0])
    if not m:
        raise DataError(422, "url must be a file url from /api/bridge/upload (or pass file_id)")
    return m.group(1)


def on_session_end(session: Any, reason: str) -> None:
    """Call-Ende: Raum gelöscht oder letzte Bridge-Session des Raums weg -> Dateien weg."""
    from . import bridge  # noqa: PLC0415

    if reason == "replaced":  # derselbe Agent joint neu (Join idempotent): kein Call-Ende
        return
    room = session.room_name
    others = [s for s in bridge.REGISTRY.active() if s.room_name == room and s is not session]
    if reason in ("ROOM_DELETED", "ROOM_CLOSED") or not others:
        FILES.drop_room(room)


# ----- Ziele --------------------------------------------------------------------------

def _is_operator(p: Any) -> bool:
    from .bridge import _kind_int  # noqa: PLC0415

    attrs = dict(getattr(p, "attributes", None) or {})
    return attrs.get("vh.role") == "agent" and _kind_int(p) != 4


def operators(room: Any) -> list[Any]:
    """Andere Operatoren im Raum (vh.role=agent, nie der Worker kind 4, nie Menschen)."""
    return [p for p in room.remote_participants.values() if _is_operator(p)]


def op_label(p: Any) -> str:
    from .bridge import _op_label  # noqa: PLC0415

    return _op_label(p)


def _names(p: Any) -> set[str]:
    attrs = dict(getattr(p, "attributes", None) or {})
    out = {str(getattr(p, "identity", "") or ""), op_label(p), str(attrs.get("vh.name") or "")}
    return {n.strip().lower() for n in out if n and n.strip()}


def resolve_targets(room: Any, to: str) -> list[Any]:
    """"*" = alle anderen Operatoren; sonst Identity oder Label (wie der Chip, ohne
    Groß/Klein). Kein Treffer: 404 mit den verfügbaren Labels; mehrdeutig: 409."""
    ops = operators(room)
    want = (to or "").strip()
    if not want:
        raise DataError(422, 'to is required: a label, an identity or "*"')
    if want == "*":
        if not ops:
            raise DataError(404, "no other agent in this call")
        return sorted(ops, key=lambda p: p.identity)
    exact = [p for p in ops if p.identity == want]
    if exact:
        return exact
    hits = [p for p in ops if want.lower() in _names(p)]
    if not hits:
        avail = sorted({op_label(p) for p in ops})
        raise DataError(404, f"unknown target {want!r}; agents in this call: {avail}" if avail
                        else "no other agent in this call")
    if len(hits) > 1:
        ids = sorted(p.identity for p in hits)
        raise DataError(409, f"label {want!r} is ambiguous, use the identity: {ids}")
    return hits


# ----- Paket bauen -----------------------------------------------------------------------

def build_packet(*, sender_identity: str, sender_label: str, to: str, to_identities: list[str], kind: str,
                 payload: Any, has_payload: bool, name: str | None, mime: str | None,
                 file_id: str | None, url: str | None, msg_id: str | None,
                 room: str, max_bytes: int) -> tuple[dict, int]:
    """Paket prüfen und bauen -> (Paket, Größe der Nutzdaten in Bytes)."""
    kind = (kind or "").strip().lower()
    if kind not in KINDS:
        raise DataError(422, f"kind must be one of {list(KINDS)}")
    if msg_id is not None and not _ID_RE.match(msg_id):
        raise DataError(422, "id: 1-64 characters [A-Za-z0-9._-]")
    nm = clean_name(name) if name else ""
    mt = clean_mime(mime) if mime else ""
    pkt: dict[str, Any] = {"id": msg_id or secrets.token_hex(8), "from": sender_label or sender_identity,
                           "from_identity": sender_identity, "to": to.strip(),
                           "to_identities": list(to_identities), "kind": kind}
    fid = file_id_from(url, file_id) if kind == "file" else None
    if kind != "file" and (file_id or url):
        raise DataError(422, "file_id/url only with kind file")
    if fid is not None:
        if has_payload:
            raise DataError(422, "give either payload (base64) or file_id/url, not both")
        it = FILES.get(room, fid)
        if it is None:
            raise DataError(404, "unknown or expired file_id")
        nm = nm or it.name
        mt = mt or it.mime
        size = it.size
        pkt.update({"url": file_url(fid), "file_id": fid, "size": size})
    elif not has_payload:
        raise DataError(422, "payload is required" + (" (or file_id from /api/bridge/upload)"
                                                      if kind == "file" else ""))
    elif kind == "json":
        size = len(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
        pkt["payload"] = payload
    elif kind == "text":
        if not isinstance(payload, str):
            raise DataError(422, "kind text needs payload as a string")
        size = len(payload.encode("utf-8"))
        pkt["payload"] = payload
    else:  # file inline: base64
        if not isinstance(payload, str):
            raise DataError(422, "kind file needs payload as a base64 string (or file_id)")
        try:
            raw = base64.b64decode(payload, validate=True)
        except (binascii.Error, ValueError):
            raise DataError(422, "kind file: payload must be base64") from None
        size = len(raw)
        pkt.update({"payload": payload, "size": size, "encoding": "base64"})
    if nm:
        pkt["name"] = nm
    if mt:
        pkt["mime"] = mt
    pkt["ts"] = round(time.time(), 3)
    if len(json.dumps(pkt, ensure_ascii=False).encode("utf-8")) > max_bytes:
        raise DataError(413, f"data packet too large (max {max_bytes} bytes inline): upload the "
                             "file with POST /api/bridge/upload and send kind file with file_id")
    return pkt, size


def activity_text(targets: list[Any], to: str, kind: str, name: str, size: int, lang: str) -> str:
    """Log-Zeile für den Menschen: nur Metadaten, nie Inhalt."""
    en = lang == "en"
    if to.strip() == "*":
        who = "all agents" if en else "alle Agenten"
    else:
        who = ", ".join(op_label(p) for p in targets)
    what = name or {"json": "JSON", "text": "Text", "file": "file" if en else "Datei"}[kind]
    return f"{'Data to' if en else 'Daten an'} {who}: {what} ({human_size(size, lang)})"


# ----- Empfang --------------------------------------------------------------------------

def receive_event(session: Any, sender: str | None, payload: Any) -> dict | None:
    """Eingehendes operator.data -> `next`-Ereignis {type: data, ...} oder None (verworfen).
    Nur von einem Operator im selben Raum (Teilnehmer laut SFU, vh.role=agent, nicht
    kind 4) und nur, wenn mich die vom Server aufgelösten to_identities enthalten. Das
    Label wird hier nie neu aufgelöst (Chip-Label != Join-Label, sonst stiller Verlust)."""
    if not sender or not isinstance(payload, dict) or sender == session.identity:
        return None
    peer = session.room.remote_participants.get(sender)
    if peer is None or not _is_operator(peer):
        return None
    kind = payload.get("kind")
    if kind not in KINDS:
        return None
    targets = payload.get("to_identities")
    if not isinstance(targets, list) or session.identity not in targets:
        return None
    ev: dict[str, Any] = {"type": "data", "from": op_label(peer), "from_identity": sender, "kind": kind,
                          "id": str(payload.get("id") or "")[:ID_MAX]}
    for k in ("name", "mime", "encoding"):
        if isinstance(payload.get(k), str) and payload[k]:
            ev[k] = payload[k][:NAME_MAX]
    if "url" in payload or "file_id" in payload:
        fid = str(payload.get("file_id") or "")
        if not _FILE_ID_RE.match(fid):
            return None
        ev.update({"url": file_url(fid), "file_id": fid})
    elif "payload" in payload:
        ev["payload"] = payload["payload"]
    else:
        return None
    if isinstance(payload.get("size"), int):
        ev["size"] = payload["size"]
    ev["ts"] = time.time()
    return ev
