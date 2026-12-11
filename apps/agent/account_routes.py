"""Kontoseite /konto (Agent ruft mich an, Teil 1 von 5, Produktentscheidung 18.10.2026).

  GET /api/account/costs?limit=&offset=   nur angemeldet (X-Wallet-Token eines bestätigten
      Kontos, billing_routes.logged_in_account), sonst 401. Liefert call_ledger-Zeilen
      (Agent- und Telefonkosten in einer Zeile) und phone_calls-Zeilen NUR dieses Kontos,
      neueste zuerst, seitenweise (billing/phone.cost_log). Nur Metadaten.

  GET  /api/account/phone                 {phone_masked, has_phone, verified, verify_available, ...}
  PUT  /api/account/phone {phone}         nur +49, keine 0900/0137/118xx; speichert unbestätigt
  POST /api/account/phone/verify/send {channel: sms|call}
                                          Stub: ohne angeschlossenen Versand 503 not_available
                                          (billing/phone_verify.py, Versand kommt mit der Telefonie)
  POST /api/account/phone/verify/check {code}
  GET/PUT /api/account/call-prefs         Anrufregeln (immer / Tagesbudget, Anrufe pro Tag 1..10,
                                          Anlässe, Ruhezeiten, Zeitzone)
  GET/POST /api/account/scheduled-calls, DELETE /api/account/scheduled-calls/{id}
                                          Termine nur speichern (gewählt wird später)
  GET  /api/me/email                      volle Adresse erst auf Klick "Anzeigen"

Alle nur angemeldet (401), Eingaben geprüft (422), Ratenlimit wie die übrigen Konto-Routen (style_routes._rate_ok, gleitendes Fenster je Konto).
Antworten mit Cache-Control: no-store (Konto-Daten nie in Zwischenspeichern).
"""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from . import billing_routes, style_routes
from .billing import db, phone, phone_verify

router = APIRouter()

ACCOUNT_LIMIT, ACCOUNT_WINDOW = 120, 600   # wie /api/me/styles (ME_LIMIT/ME_WINDOW)
NO_STORE = {"Cache-Control": "no-store"}


def require_account(request: Request) -> str:
    acc = billing_routes.logged_in_account(request)
    if acc is None:
        raise HTTPException(status_code=401, detail="login required")
    if not style_routes._rate_ok("acct:" + acc, ACCOUNT_LIMIT, ACCOUNT_WINDOW):
        raise HTTPException(status_code=429, detail="rate_limited")
    return acc


@router.get("/api/account/costs")
def api_account_costs(
    request: Request,
    limit: int = Query(phone.COST_LOG_DEFAULT_LIMIT, ge=1, le=phone.COST_LOG_MAX_LIMIT),
    offset: int = Query(0, ge=0, le=1_000_000),
) -> JSONResponse:
    acc = require_account(request)
    out = phone.cost_log(acc, limit=limit, offset=offset)
    if offset == 0:   # Summen nur mit der ersten Seite (Produktentscheidung 19.10.: "hätte gekostet" vs bezahlt)
        out["summary"] = phone.cost_summary(acc, tz=phone.get_prefs(acc).get("tz") or "Europe/Berlin")
    return JSONResponse(out, headers=NO_STORE)


MAX_BODY = 4_096
_VERIFY_STATUS = {"no_phone": 409, "already_verified": 409, "not_available": 503, "daily_limit": 429,
                  "too_early": 425, "send_failed": 502, "no_code": 409, "expired": 410,
                  "too_many_attempts": 429, "wrong_code": 422, "bad_channel": 422}


async def _body(request: Request) -> Any:
    raw = await request.body()
    if len(raw) > MAX_BODY:
        raise HTTPException(status_code=413, detail="payload too large")
    try:
        return json.loads(raw or b"null")
    except ValueError:
        raise HTTPException(status_code=422, detail="invalid json") from None


def _ok(data: dict) -> JSONResponse:
    return JSONResponse(data, headers=NO_STORE)


def _phone_view(acc: str) -> dict:
    return {**phone.phone_state(acc), **phone_verify.state(acc)}


@router.get("/api/account/phone")
def api_account_phone(request: Request) -> JSONResponse:
    return _ok(_phone_view(require_account(request)))


@router.put("/api/account/phone")
async def api_account_phone_put(request: Request) -> JSONResponse:
    acc = require_account(request)
    data = await _body(request)
    if not isinstance(data, dict) or not isinstance(data.get("phone"), str) or len(data["phone"]) > 32:
        raise HTTPException(status_code=422, detail="phone expected")
    phone.set_lang(acc, data.get("lang"))   # SMS-Sprache = Sprache der Kontoseite (19.10.)
    try:
        phone.set_phone(acc, data["phone"])
    except phone.PhoneError as e:
        raise HTTPException(status_code=422, detail=str(e)) from None
    return _ok(_phone_view(acc))


def _verify_error(e: phone_verify.VerifyError) -> JSONResponse:
    return JSONResponse(status_code=_VERIFY_STATUS.get(e.code, 400),
                        content={"detail": e.code, **e.extra}, headers=NO_STORE)


@router.post("/api/account/phone/verify/send")
async def api_account_phone_verify_send(request: Request) -> JSONResponse:
    acc = require_account(request)
    data = await _body(request)
    channel = data.get("channel", "sms") if isinstance(data, dict) else None
    if isinstance(data, dict):
        phone.set_lang(acc, data.get("lang"))
    try:
        return _ok(phone_verify.send_code(acc, channel))
    except phone_verify.VerifyError as e:
        return _verify_error(e)


@router.post("/api/account/phone/verify/check")
async def api_account_phone_verify_check(request: Request) -> JSONResponse:
    acc = require_account(request)
    data = await _body(request)
    code = data.get("code") if isinstance(data, dict) else None
    if not isinstance(code, str) or len(code) > 16:
        raise HTTPException(status_code=422, detail="code expected")
    try:
        return _ok({**phone_verify.check_code(acc, code), **_phone_view(acc)})
    except phone_verify.VerifyError as e:
        return _verify_error(e)


@router.get("/api/account/call-prefs")
def api_call_prefs(request: Request) -> JSONResponse:
    return _ok(phone.get_prefs(require_account(request)))


@router.put("/api/account/call-prefs")
async def api_call_prefs_put(request: Request) -> JSONResponse:
    acc = require_account(request)
    data = await _body(request)
    if isinstance(data, dict):
        phone.set_lang(acc, data.pop("lang", None))
    try:
        return _ok(phone.save_prefs(acc, data))
    except phone.PhoneError as e:
        raise HTTPException(status_code=422, detail=str(e)) from None


@router.get("/api/account/scheduled-calls")
def api_scheduled(request: Request) -> JSONResponse:
    return _ok({"items": phone.list_scheduled(require_account(request)),
                "max_pending": phone.MAX_PENDING_SCHEDULED})


@router.post("/api/account/scheduled-calls")
async def api_scheduled_post(request: Request) -> JSONResponse:
    acc = require_account(request)
    data = await _body(request)
    try:
        item = phone.add_scheduled(acc, data.get("at") if isinstance(data, dict) else None)
    except phone.PhoneError as e:
        status = 409 if "too many" in str(e) else 422
        raise HTTPException(status_code=status, detail=str(e)) from None
    return JSONResponse(item, status_code=201, headers=NO_STORE)


@router.delete("/api/account/scheduled-calls/{sid}")
def api_scheduled_delete(sid: int, request: Request) -> JSONResponse:
    acc = require_account(request)
    if not phone.cancel_scheduled(acc, sid):
        raise HTTPException(status_code=404, detail="not found")
    return _ok({"ok": True})


@router.get("/api/me/email")
def api_me_email(request: Request) -> JSONResponse:
    """Volle Konto-Adresse, nur auf ausdrücklichen Klick (Kontoseite "Anzeigen")."""
    acc = require_account(request)
    row = db.account(acc)
    return _ok({"email": row["email"] if row else None})


# ----- Einmal-Link aus der SMS (notify_me, Produktentscheidung 19.10.2026) -------------------------
LINK_LIMIT, LINK_WINDOW = 20, 600   # je IP, gegen PIN-Raten über viele Links
_LINK_STATUS = {"expired": 410, "call_ended": 410, "wrong_pin": 403, "pin_required": 401}


@router.post("/api/account/call-link")
async def api_call_link(request: Request) -> JSONResponse:
    """{token, pin?} -> {url} zum laufenden Call. Angemeldet als Konto des Links: ohne PIN.
    Nur POST (Link-Vorschauen lösen nichts ein), einmalig, 10 min."""
    from .billing import notify_me  # noqa: PLC0415

    if not style_routes._rate_ok("link:" + billing_routes.client_ip(request), LINK_LIMIT, LINK_WINDOW):
        raise HTTPException(status_code=429, detail="rate_limited")
    data = await _body(request)
    if not isinstance(data, dict):
        raise HTTPException(status_code=422, detail="object expected")
    pin = data.get("pin")
    if pin is not None and (not isinstance(pin, str) or len(pin) > 8):
        raise HTTPException(status_code=422, detail="pin")
    try:
        url = notify_me.redeem(str(data.get("token") or ""), account_id=billing_routes.logged_in_account(request),
                               pin=pin or None)
    except notify_me.LinkError as e:
        raise HTTPException(status_code=_LINK_STATUS.get(str(e), 410), detail=str(e)) from None
    return _ok({"url": url})
