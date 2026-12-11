"""HTTP-Wege zum Wissen je Konto (wissen.py).

- POST   /api/wissen/import   Agenten-Schlüssel (vhak_ / Rechner vhdv_) des Kontos; Quelle = Schlüssel-Kennung,
                              vom Server gesetzt. Body {"items": [{kennung, typ, thema, text, herkunft}]}.
- GET    /api/wissen          Anzahl je Quelle (Inhaber-Sitzung oder Agenten-Schlüssel des Kontos).
- DELETE /api/wissen          Inhaber: quelle_key=<id> [seit=<unix>], kennung=<id> oder all=1.
                              Agenten-Schlüssel: nur die eigene Quelle (quelle_key wird ignoriert).
- GET    /api/wissen/luecken  Wissenslücken des Kontos (Fragen, die Delta ohne Agent nicht aus dem Wissen beantworten
                              konnte; Karte XXXXXXXX). Nur Inhaber-Sitzung oder Agenten-Schlüssel DIESES Kontos; alles
                              andere 403. Liest nie über Konten hinweg (Konto kommt aus Sitzung bzw. Schlüssel).
- DELETE /api/wissen/luecken  Dieselben Rechte: id=<id> (mehrfach) oder all=1; gefüllte Lücken wegräumen.
Keine Drossel (Inhaber #645); Größe je Anfrage begrenzt (wissen.IMPORT_MAX, MAX_BODY).
Logs nur Anzahlen, nie Inhalte.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from . import wissen

log = logging.getLogger("voicehook.wissen")
router = APIRouter()
NO_STORE = {"Cache-Control": "no-store"}
MAX_BODY = 4 * 1024 * 1024


def _err(code: int, error: str, detail: str = "") -> JSONResponse:
    return JSONResponse({"ok": False, "code": code, "error": error, "detail": detail}, status_code=code,
                        headers=NO_STORE)


def _ok(data: dict, status: int = 200) -> JSONResponse:
    return JSONResponse({"ok": True, **data}, status_code=status, headers=NO_STORE)


def _key(request: Request) -> tuple[str, str, str] | None:
    """Agenten-Schlüssel -> (Konto, Schlüssel-Kennung, Label); kein Schlüssel -> None; ungültig -> 403."""
    from . import agent_keys, bridge_routes  # noqa: PLC0415

    tok = bridge_routes._bearer(request)
    if not tok:
        return None
    if not agent_keys.is_key(tok):
        raise wissen.WissenError(403, "not_owner", "agent key of this account required")
    hit = agent_keys.lookup(tok)
    if hit is None:
        raise wissen.WissenError(403, "not_owner", "agent key of this account required")
    acc, label = hit
    kid = agent_keys.key_id(tok, acc) if not tok.startswith("vhdv_") else None
    # Rechner-Schlüssel: kein Teil des Tokens in DB oder Antwort, nur ein Hash (Review, Auflage 2).
    # x-vh-agent ist nur Anzeige-Label, nie Grundlage einer Rechteprüfung.
    label = " ".join((request.headers.get("x-vh-agent") or label or "").split())[:80] or label
    return acc, str(kid or "dev:" + hashlib.sha256(tok.encode()).hexdigest()[:12]), label


def _owner(request: Request) -> str:
    from .account_routes import require_account  # noqa: PLC0415

    try:
        return require_account(request)
    except HTTPException as e:
        raise wissen.WissenError(e.status_code if e.status_code in (401, 403) else 401, "auth_missing") from e


async def _body(request: Request) -> dict:
    raw = await request.body()
    if len(raw) > MAX_BODY:
        raise wissen.WissenError(413, "too_large", f"at most {MAX_BODY} bytes, send portions")
    try:
        data = json.loads(raw or b"{}")
    except ValueError as e:
        raise wissen.WissenError(422, "bad_json") from e
    if not isinstance(data, dict):
        raise wissen.WissenError(422, "bad_request", "object with items")
    return data


@router.post("/api/wissen/import")
async def api_import(request: Request) -> JSONResponse:
    try:
        who = _key(request)
        if who is None:
            raise wissen.WissenError(401, "auth_missing", "agent key of this account required")
        acc, kid, label = who
        data = await _body(request)
        res = await asyncio.to_thread(wissen.importieren, acc, data.get("items"), quelle_key=kid, quelle_label=label)
        return _ok({**res, "quelle_key": kid})
    except wissen.WissenError as e:
        return _err(e.code, e.error, e.detail)


@router.get("/api/wissen")
async def api_stats(request: Request) -> JSONResponse:
    try:
        who = _key(request)
        acc = who[0] if who is not None else _owner(request)
        return _ok(await asyncio.to_thread(wissen.stats, acc))
    except wissen.WissenError as e:
        return _err(e.code, e.error, e.detail)


@router.delete("/api/wissen")
async def api_delete(request: Request, quelle_key: str | None = None, seit: float | None = None,
                     kennung: str | None = None, all: str | None = None) -> JSONResponse:  # noqa: A002
    try:
        who = _key(request)
        if who is not None:   # Agent: nur die eigene Quelle, nie alles
            acc, kid, _label = who
            if all is not None:
                raise wissen.WissenError(403, "owner_only", "all=1 only for the owner")
            n = await asyncio.to_thread(wissen.loeschen, acc, quelle_key=kid, seit=seit, kennung=kennung)
        else:
            acc = _owner(request)
            n = await asyncio.to_thread(wissen.loeschen, acc, quelle_key=quelle_key, seit=seit, kennung=kennung,
                                        alles=all == "1" and not (quelle_key or kennung))
        log.info("[wissen] delete via=%s count=%d", "key" if who is not None else "owner", n)
        return _ok({"deleted": n})
    except wissen.WissenError as e:
        return _err(e.code, e.error, e.detail)


def _luecken_konto(request: Request) -> str:
    """Konto für die Lücken-Wege: Agenten-Schlüssel des Kontos oder angemeldeter Inhaber. Sonst 403 (auch ohne
    Anmeldung und für Gäste ohne bestätigtes Konto: die Fragen sind privat, Auflage 1)."""
    who = _key(request)
    if who is not None:
        return who[0]
    try:
        return _owner(request)
    except wissen.WissenError as e:
        raise wissen.WissenError(403, "owner_only", "owner session or agent key of this account required") from e


@router.get("/api/wissen/luecken")
async def api_luecken(request: Request) -> JSONResponse:
    try:
        acc = _luecken_konto(request)
        rows = await asyncio.to_thread(wissen.luecken, acc)
        log.info("[wissen] luecken gelesen=%d", len(rows))
        return _ok({"luecken": rows, "tage": wissen.LUECKE_TAGE})
    except wissen.WissenError as e:
        return _err(e.code, e.error, e.detail)


@router.delete("/api/wissen/luecken")
async def api_luecken_delete(request: Request, all: str | None = None) -> JSONResponse:  # noqa: A002
    try:
        acc = _luecken_konto(request)
        try:
            ids = [int(x) for x in request.query_params.getlist("id")]
        except ValueError as e:
            raise wissen.WissenError(422, "bad_request", "id must be an integer") from e
        n = await asyncio.to_thread(wissen.luecken_loeschen, acc, ids=ids, alles=all == "1" and not ids)
        return _ok({"deleted": n})
    except wissen.WissenError as e:
        return _err(e.code, e.error, e.detail)
