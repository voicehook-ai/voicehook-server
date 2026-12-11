"""Web-Gutschrift abgeschaltet (Produktentscheidung 20.10.2026: keine Browser-Admin-Seite).

Gutschriften laufen nur noch über die Server-CLI `vh-admin credit` auf der Box (agent/admin_cli.py,
per SSH, gemeinsamer Kern agent/billing/admin_credit.py). Die früheren Pfade antworten 410 Gone,
egal wer fragt und was im Body steht: kein Login-, Admin- oder Konto-Orakel, kein Body wird gelesen.

  GET  /api/admin/credit/csrf   -> 410 {"detail": "gone"}
  POST /api/admin/credit        -> 410 {"detail": "gone"}
"""

from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import JSONResponse

router = APIRouter()
NO_STORE = {"Cache-Control": "no-store"}


def _gone() -> JSONResponse:
    return JSONResponse({"detail": "gone", "hint": "admin credit is server-side only"}, status_code=410,
                        headers=NO_STORE)


@router.get("/api/admin/credit/csrf")
def api_admin_credit_csrf() -> JSONResponse:
    return _gone()


@router.post("/api/admin/credit")
def api_admin_credit() -> JSONResponse:
    return _gone()
