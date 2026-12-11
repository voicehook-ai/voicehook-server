"""Eigene Styles am Konto ("Meine Styles" auf allen Geräten) und geteilte Styles.

Produktentscheidung 08.10.2026: eigene Styles lagen nur im localStorage des Browsers (web/voice.html,
'vh-my-styles-v1'), Laptop-Styles kamen nie auf dem Handy an. Jetzt:

  GET /api/me/styles   nur angemeldet (billing_routes.logged_in_account), eigenes Konto.
                       -> {items, version, owner}; ohne Eintrag {items: [], version: 0}.
  PUT /api/me/styles   {items, base_version} ersetzt die Liste des Kontos, aber nur, wenn
                       base_version noch der gespeicherte Stand ist (sonst 409 mit dem
                       aktuellen Stand; der Browser führt neu zusammen). Gleicher Inhalt
                       noch einmal = 200 ohne neue Version (idempotent).
  POST /api/styles/share         nur angemeldet: unveränderlicher Schnappschuss eines
                                 Styles -> {id, url}.
  GET  /api/styles/share/<id>    öffentlich, je IP begrenzt: nur Style-Daten + Name, nie
                                 Konto, Mail oder Zeitstempel des Absenders.

Zusammenführen (Vereinigung nach ID, Tombstones, Konflikte als Kopie) macht der Browser
(web/style-sync.js); der Server prüft nur Form und Größe und schützt vor Überschreiben
eines Standes, den der Browser nicht gesehen hat (base_version).

Eintrag: lebend = Felder aus STYLE_FIELDS (unbekannte fallen weg), Tombstone =
{id, del: true, u}. Höchstens MAX_LIVE lebende Styles (= VH_MY_MAX im Browser) und
MAX_TOMBS Tombstones, Name auf NAME_MAX Zeichen gekappt, Vorschaubild nur als
data:image/(webp|png|jpeg), Body höchstens MAX_BODY Bytes.

Speicher: $VOICEHOOK_STATE_DIR/billing.sqlite (dieselbe Datei wie das Konto), Tabellen
user_styles(account_id PK, items JSON, version, updated_at) und
style_shares(id PK, account_id, style JSON, created_at). CREATE TABLE IF NOT EXISTS:
idempotent, beim ersten Zugriff angelegt, keine Änderung an bestehenden Tabellen.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import secrets
import sqlite3
import threading
import time
from collections import OrderedDict
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from . import billing_routes, freetier
from .billing import db

logger = logging.getLogger("voicehook.styles")

router = APIRouter()

MAX_LIVE = 100          # = VH_MY_MAX in web/voice.html (Produktentscheidung 08.10.: 30 -> 100)
MAX_TOMBS = 200
NAME_MAX = 24           # = Namensfeld im Browser (slice(0, 24))
MAX_IMG = 48_000        # Zeichen; 120-px-Vorschau WebP ~8 kB, PNG (Safari) bis ~40 kB
MAX_PALETTE = 8_192     # Bytes JSON
MAX_BODY = 3_000_000    # Bytes: 100 Styles mit Vorschau passen, mehr nicht
MAX_SHARE_BODY = 80_000
MAX_SHARES_PER_ACCOUNT = 1_000
_U_MAX = 2**53

STYLE_FIELDS = ("id", "name", "t", "u", "pal", "palette", "vals", "n", "zoom", "hd", "akku",
                "akkuCustom", "img")
SHARE_FIELDS = ("name", "pal", "palette", "vals", "n", "zoom", "hd", "akku", "akkuCustom", "img")

_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
_PAL_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
_VAL_KEY_RE = re.compile(r"^[a-z][a-z-]{0,31}$")
_IMG_RE = re.compile(r"^data:image/(webp|png|jpeg);base64,[A-Za-z0-9+/]*={0,2}$")
_SHARE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{6,16}$")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS user_styles (
    account_id TEXT PRIMARY KEY,
    items TEXT NOT NULL,
    version INTEGER NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS style_shares (
    id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    style TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_style_shares_account ON style_shares(account_id);
"""
_INIT_LOCK = threading.Lock()
_INIT_PATHS: set[str] = set()


def _connect():  # noqa: ANN202
    conn = db.connect()
    key = str(db.db_path())
    if key not in _INIT_PATHS:
        with _INIT_LOCK:
            if key not in _INIT_PATHS:
                conn.executescript(_SCHEMA)
                _INIT_PATHS.add(key)
    return conn


# ----- Prüfen ---------------------------------------------------------------------
class StyleError(ValueError):
    """Eintrag/Liste hat die falsche Form (-> 422)."""


def _int(v: Any, what: str, lo: float = 0, hi: float = _U_MAX) -> int:
    if isinstance(v, bool) or not isinstance(v, int | float) or not math.isfinite(v):
        raise StyleError(f"{what}: number expected")
    if v < lo or v > hi:
        raise StyleError(f"{what}: out of range")
    return int(v)


def _num(v: Any, what: str, lo: float, hi: float) -> float:
    if isinstance(v, bool) or not isinstance(v, int | float) or not math.isfinite(v):
        raise StyleError(f"{what}: number expected")
    if v < lo or v > hi:
        raise StyleError(f"{what}: out of range")
    return v


def _json_only(v: Any, depth: int = 0) -> None:
    """Palette: nur JSON-Grundtypen, endliche Zahlen, begrenzte Tiefe."""
    if depth > 6:
        raise StyleError("palette: too deep")
    if v is None or isinstance(v, bool | str):
        return
    if isinstance(v, int | float):
        if not math.isfinite(v):
            raise StyleError("palette: number expected")
        return
    if isinstance(v, list):
        for x in v:
            _json_only(x, depth + 1)
        return
    if isinstance(v, dict):
        for k, x in v.items():
            if not isinstance(k, str) or len(k) > 40:
                raise StyleError("palette: bad key")
            _json_only(x, depth + 1)
        return
    raise StyleError("palette: bad value")


def clean_style(raw: Any, *, with_id: bool = True) -> dict:
    """Lebender Style -> Kopie nur mit erlaubten Feldern. StyleError bei falscher Form."""
    if not isinstance(raw, dict):
        raise StyleError("style: object expected")
    out: dict[str, Any] = {}
    if with_id:
        sid = raw.get("id")
        if not isinstance(sid, str) or not _ID_RE.match(sid):
            raise StyleError("id: invalid")
        out["id"] = sid
    name = raw.get("name")
    if not isinstance(name, str) or not name.strip():
        raise StyleError("name: text expected")
    out["name"] = name.strip()[:NAME_MAX]
    for k in ("t", "u"):
        if with_id and raw.get(k) is not None:
            out[k] = _int(raw[k], k)
    pal = raw.get("pal")
    if pal is not None and (not isinstance(pal, str) or not _PAL_RE.match(pal)):
        raise StyleError("pal: invalid")
    out["pal"] = pal
    palette = raw.get("palette")
    if palette is not None:
        if not isinstance(palette, dict):
            raise StyleError("palette: object expected")
        _json_only(palette)
        if len(json.dumps(palette, separators=(",", ":"))) > MAX_PALETTE:
            raise StyleError("palette: too large")
    out["palette"] = palette
    vals = raw.get("vals")
    if not isinstance(vals, dict) or len(vals) > 16:
        raise StyleError("vals: object expected")
    cv: dict[str, Any] = {}
    for k, v in vals.items():
        if not isinstance(k, str) or not _VAL_KEY_RE.match(k):
            raise StyleError("vals: bad key")
        if isinstance(v, str):
            if len(v) > 16:
                raise StyleError("vals: value too long")
        else:
            _num(v, "vals", -1e6, 1e6)
        cv[k] = v
    out["vals"] = cv
    if raw.get("n") is not None:
        out["n"] = _num(raw["n"], "n", 0, 1e7)
    if raw.get("zoom") is not None:
        out["zoom"] = _num(raw["zoom"], "zoom", 0, 50)
    for k in ("hd", "akkuCustom"):
        if k in raw and raw[k] is not None:
            if not isinstance(raw[k], bool):
                raise StyleError(f"{k}: bool expected")
            out[k] = raw[k]
    akku = raw.get("akku")
    if akku is not None:
        if not isinstance(akku, str) or not _PAL_RE.match(akku) or len(akku) > 16:
            raise StyleError("akku: invalid")
        out["akku"] = akku
    img = raw.get("img")
    if img not in (None, "") and (
            not isinstance(img, str) or len(img) > MAX_IMG or not _IMG_RE.match(img)):
        raise StyleError("img: invalid")
    if isinstance(img, str):
        out["img"] = img
    return out


def clean_items(raw: Any) -> list[dict]:
    """Ganze Liste (lebend + Tombstones) prüfen -> bereinigte Kopie."""
    if not isinstance(raw, list):
        raise StyleError("items: list expected")
    out: list[dict] = []
    ids: set[str] = set()
    live = tombs = 0
    for it in raw:
        if isinstance(it, dict) and it.get("del") is True:
            sid = it.get("id")
            if not isinstance(sid, str) or not _ID_RE.match(sid):
                raise StyleError("id: invalid")
            entry: dict[str, Any] = {"id": sid, "del": True, "u": _int(it.get("u", 0), "u")}
            tombs += 1
        else:
            entry = clean_style(it)
            live += 1
        if entry["id"] in ids:
            raise StyleError("id: duplicate")
        ids.add(entry["id"])
        out.append(entry)
    if live > MAX_LIVE:
        raise StyleError(f"too many styles (max {MAX_LIVE})")
    if tombs > MAX_TOMBS:
        raise StyleError(f"too many deletions (max {MAX_TOMBS})")
    return out


# ----- Speicher -------------------------------------------------------------------
def load(account_id: str) -> tuple[list[dict], int]:
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT items, version FROM user_styles WHERE account_id = ?", (account_id,)
        ).fetchone()
    finally:
        conn.close()
    if not row:
        return [], 0
    return json.loads(row["items"]), int(row["version"])


class VersionConflictError(Exception):
    def __init__(self, items: list[dict], version: int) -> None:
        super().__init__("version conflict")
        self.items, self.version = items, version


def save(account_id: str, items: list[dict], base_version: int) -> int:
    """Liste ersetzen, wenn base_version der gespeicherte Stand ist -> neue Version.
    Gleicher Inhalt -> gespeicherte Version (kein Schreiben). Sonst VersionConflictError."""
    blob = json.dumps(items, separators=(",", ":"), ensure_ascii=False)
    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            row = conn.execute(
                "SELECT items, version FROM user_styles WHERE account_id = ?", (account_id,)
            ).fetchone()
            cur_items = json.loads(row["items"]) if row else []
            cur_v = int(row["version"]) if row else 0
            if cur_items == items:
                conn.execute("COMMIT")
                return cur_v
            if base_version != cur_v:
                conn.execute("COMMIT")
                raise VersionConflictError(cur_items, cur_v)
            new_v = cur_v + 1
            conn.execute(
                "INSERT INTO user_styles (account_id, items, version, updated_at) VALUES (?, ?, ?, ?)"
                " ON CONFLICT(account_id) DO UPDATE SET items = excluded.items,"
                " version = excluded.version, updated_at = excluded.updated_at",
                (account_id, blob, new_v, db._now()),
            )
            conn.execute("COMMIT")
            return new_v
        except VersionConflictError:
            raise
        except Exception:
            conn.execute("ROLLBACK")
            raise
    finally:
        conn.close()


def create_share(account_id: str, style: dict) -> str:
    blob = json.dumps(style, separators=(",", ":"), ensure_ascii=False)
    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            n = conn.execute(
                "SELECT COUNT(*) FROM style_shares WHERE account_id = ?", (account_id,)
            ).fetchone()[0]
            if n >= MAX_SHARES_PER_ACCOUNT:
                raise HTTPException(status_code=429, detail="too many shared styles")
            for _ in range(5):
                sid = secrets.token_urlsafe(6)  # 8 Zeichen, ~48 bit
                try:
                    conn.execute(
                        "INSERT INTO style_shares (id, account_id, style, created_at) VALUES (?, ?, ?, ?)",
                        (sid, account_id, blob, db._now()),
                    )
                    break
                except sqlite3.IntegrityError:  # Kollision: neue ID
                    continue
            else:
                raise RuntimeError("share id collision")
            conn.execute("COMMIT")
            return sid
        except BaseException:
            conn.execute("ROLLBACK")
            raise
    finally:
        conn.close()


def get_share(share_id: str) -> dict | None:
    conn = _connect()
    try:
        row = conn.execute("SELECT style FROM style_shares WHERE id = ?", (share_id,)).fetchone()
    finally:
        conn.close()
    return json.loads(row["style"]) if row else None


# ----- Ratenlimit -----------------------------------------------------------------
# Wie die Login-Limits (billing_routes): gleitendes Fenster, LRU-begrenzt.
ME_LIMIT, ME_WINDOW = 120, 600          # GET+PUT je Konto
SHARE_LIMIT, SHARE_WINDOW = 30, 600     # POST share je Konto
SHARE_GET_LIMIT, SHARE_GET_WINDOW = 60, 600   # GET share je IP-Bucket
_HITS: OrderedDict[str, list[float]] = OrderedDict()
_HITS_MAX = 10_000
_LOCK = threading.Lock()


def _rate_ok(key: str, limit: int, window: float) -> bool:
    now = time.time()
    with _LOCK:
        hits = [t for t in _HITS.get(key, []) if now - t < window]
        ok = len(hits) < limit
        if ok:
            hits.append(now)
        _HITS[key] = hits
        _HITS.move_to_end(key)
        while len(_HITS) > _HITS_MAX:
            _HITS.popitem(last=False)
        return ok


def _require_account(request: Request) -> str:
    acc = billing_routes.logged_in_account(request)
    if acc is None:
        raise HTTPException(status_code=401, detail="login required")
    return acc


def _owner_tag(acc: str) -> str:
    """Kennung des Kontos für den Browser (Wechsel erkennen), keine Konto-ID im Klartext."""
    return hashlib.sha256(("vh-styles|" + acc).encode()).hexdigest()[:16]


async def _json_body(request: Request, limit: int) -> Any:
    body = await request.body()
    if len(body) > limit:
        raise HTTPException(status_code=413, detail="payload too large")
    try:
        return json.loads(body or b"null")
    except ValueError:
        raise HTTPException(status_code=422, detail="invalid json") from None


# ----- Routen ---------------------------------------------------------------------
@router.get("/api/me/styles")
def api_my_styles(request: Request) -> dict:
    """Eigene Styles des angemeldeten Kontos. Gast: 401."""
    acc = _require_account(request)
    if not _rate_ok("me:" + acc, ME_LIMIT, ME_WINDOW):
        raise HTTPException(status_code=429, detail="rate_limited")
    items, version = load(acc)
    return {"items": items, "version": version, "owner": _owner_tag(acc)}


@router.put("/api/me/styles")
async def api_put_my_styles(request: Request):  # noqa: ANN201
    """Liste ersetzen (optimistisch: base_version muss stimmen, sonst 409 + Stand)."""
    acc = _require_account(request)
    if not _rate_ok("me:" + acc, ME_LIMIT, ME_WINDOW):
        raise HTTPException(status_code=429, detail="rate_limited")
    data = await _json_body(request, MAX_BODY)
    if not isinstance(data, dict):
        raise HTTPException(status_code=422, detail="object expected")
    base = data.get("base_version")
    if isinstance(base, bool) or not isinstance(base, int) or base < 0:
        raise HTTPException(status_code=422, detail="base_version expected")
    try:
        items = clean_items(data.get("items"))
    except StyleError as e:
        raise HTTPException(status_code=422, detail=str(e)) from None
    try:
        version = save(acc, items, base)
    except VersionConflictError as e:
        return JSONResponse(status_code=409, content={
            "detail": "version conflict", "items": e.items, "version": e.version,
            "owner": _owner_tag(acc)})
    return {"items": items, "version": version, "owner": _owner_tag(acc)}


def _public_base() -> str:
    return os.environ.get("VOICEHOOK_PUBLIC_URL", "https://voicehook.ai").rstrip("/")


@router.post("/api/styles/share")
async def api_share_style(request: Request) -> dict:
    """Unveränderlichen Schnappschuss eines Styles anlegen (nur angemeldet).
    Body: {style: {...}} -> {id, url}. Gespeichert werden nur Style-Felder (SHARE_FIELDS)."""
    acc = _require_account(request)
    if not _rate_ok("share:" + acc, SHARE_LIMIT, SHARE_WINDOW):
        raise HTTPException(status_code=429, detail="rate_limited")
    data = await _json_body(request, MAX_SHARE_BODY)
    if not isinstance(data, dict):
        raise HTTPException(status_code=422, detail="object expected")
    try:
        style = clean_style(data.get("style"), with_id=False)
    except StyleError as e:
        raise HTTPException(status_code=422, detail=str(e)) from None
    snap = {k: style[k] for k in SHARE_FIELDS if k in style}
    sid = create_share(acc, snap)
    logger.info("[styles] share created id=%s", sid)
    return {"id": sid, "url": f"{_public_base()}/?style={sid}"}


@router.get("/api/styles/share/{share_id}")
def api_get_shared_style(share_id: str, request: Request) -> dict:
    """Geteilter Style, öffentlich (auch Gast). Nur Style-Daten + Name."""
    ip = billing_routes.client_ip(request)  # Bucket wie beim Login-Limit (IPv6 /64)
    if not _rate_ok("shareget:" + freetier.ip_bucket(ip), SHARE_GET_LIMIT, SHARE_GET_WINDOW):
        raise HTTPException(status_code=429, detail="rate_limited")
    if not _SHARE_ID_RE.match(share_id or ""):
        raise HTTPException(status_code=404, detail="not found")
    st = get_share(share_id)
    if st is None:
        raise HTTPException(status_code=404, detail="not found")
    return {"id": share_id, "style": {k: st[k] for k in SHARE_FIELDS if k in st}}
