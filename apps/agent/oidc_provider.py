"""voicehook.ai als OpenID-Connect-Anbieter für eigene Produkte (Produktentscheidung 05.11.2026).

Ein Konto für alle Produkte: Ein Produkt wie agents.voicehook.ai leitet zur Anmeldung nach
/oauth/authorize. Die Seite liest das Wallet-Token des Browsers, der angemeldete Inhaber erlaubt
mit einem Klick, das Produkt tauscht den Code serverseitig gegen ein id_token.

Standard: Authorization Code Flow mit Pflicht-PKCE (S256), id_token HS256 mit dem Client-Secret
(OIDC Core 10.1). Nur vertrauliche, fest eingetragene Clients, exakter Abgleich der redirect_uri.
Clients stehen in VH_OIDC_CLIENTS: {"<id>": {"name", "secret", "old_secrets": [...], "redirect_uris": [...]}}; leer oder
kaputt heißt: kein Client, alle Routen antworten 404.

Herausgegeben werden nur Konto-ID (sub) und bestätigte E-Mail; das Produkt bekommt weder
Wallet-Token noch Zugriff auf Guthaben oder Agenten-Schlüssel. Codes liegen nur als SHA-256 in
kanban.sqlite (wie device_store), gelten 60 Sekunden und genau einmal.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import time
import urllib.parse
from typing import Any

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

log = logging.getLogger("agent.oidc")
CODE_TTL_S = 60
ID_TOKEN_TTL_S = 300
PARAM_RE = re.compile(r"[A-Za-z0-9._~-]{16,64}")  # state, nonce: nicht erratbar, passen in next=
CHALLENGE_RE = re.compile(r"[A-Za-z0-9_-]{43}")    # BASE64URL(SHA-256)
VERIFIER_RE = re.compile(r"[A-Za-z0-9._~-]{43,128}")  # RFC 7636
AUTHORIZE_LIMIT, AUTHORIZE_WINDOW = 30, 60.0
TOKEN_LIMIT, TOKEN_WINDOW = 30, 60.0

_SCHEMA = """
CREATE TABLE IF NOT EXISTS oidc_code (
  code_hash TEXT PRIMARY KEY, client_id TEXT NOT NULL, redirect_uri TEXT NOT NULL,
  account TEXT NOT NULL, nonce TEXT NOT NULL, challenge TEXT NOT NULL, scope TEXT NOT NULL, expires_at REAL NOT NULL);
"""


def _conn():
    from . import kanban_store as ks  # noqa: PLC0415

    c = ks.connect()
    c.executescript(_SCHEMA)
    if "scope" not in [r[1] for r in c.execute("PRAGMA table_info(oidc_code)")]:  # table from before the scope column
        c.execute("ALTER TABLE oidc_code ADD COLUMN scope TEXT NOT NULL DEFAULT 'openid'")
    return c


SECRET_MIN = 32  # HS256 signs with this secret


def _valid_redirect(uri: Any) -> bool:
    return isinstance(uri, str) and uri.startswith("https://") and "#" not in uri


def _clients() -> dict[str, dict[str, Any]]:
    """Only correct entries count. A wrong one is dropped and reported, never guessed at:
    redirect_uris as a plain string would turn the exact match into a substring match."""
    try:
        raw = json.loads(os.environ.get("VH_OIDC_CLIENTS") or "{}")
    except ValueError:
        log.error("[oidc] VH_OIDC_CLIENTS ist kein JSON")
        return {}
    if not isinstance(raw, dict):
        log.error("[oidc] VH_OIDC_CLIENTS ist kein Objekt")
        return {}
    good = {}
    for cid, c in raw.items():
        uris = c.get("redirect_uris") if isinstance(c, dict) else None
        secret = c.get("secret") if isinstance(c, dict) else None
        old = c.get("old_secrets", []) if isinstance(c, dict) else []
        if (not isinstance(uris, list) or not uris or not all(_valid_redirect(u) for u in uris)
                or not isinstance(secret, str) or len(secret) < SECRET_MIN
                or not isinstance(old, list) or not all(isinstance(o, str) and len(o) >= SECRET_MIN for o in old)):
            log.error("[oidc] Client %s verworfen: redirect_uris oder secret ungültig", cid)
            continue
        good[cid] = c
    return good


def _enabled() -> None:
    """Without a client the whole provider does not exist, discovery included."""
    if not _clients():
        raise HTTPException(status_code=404, detail="not_found")


router = APIRouter(dependencies=[Depends(_enabled)])


def _client(client_id: str, redirect_uri: str) -> dict[str, Any] | None:
    """Client nur, wenn die redirect_uri exakt eingetragen ist."""
    c = _clients().get(client_id)
    return c if c is not None and redirect_uri in c["redirect_uris"] else None


def _issuer() -> str:
    return os.environ.get("VOICEHOOK_PUBLIC_URL", "https://voicehook.ai").rstrip("/")


def _rate(key: str, limit: int, window: float) -> None:
    from . import style_routes  # noqa: PLC0415

    if not style_routes._rate_ok(key, limit, window):
        raise HTTPException(status_code=429, detail="rate_limited")


def _sha(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def id_token(secret: str, claims: dict[str, Any]) -> str:
    head = _b64(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode())
    body = _b64(json.dumps(claims, separators=(",", ":")).encode())
    sig = hmac.new(secret.encode(), f"{head}.{body}".encode(), hashlib.sha256).digest()
    return f"{head}.{body}.{_b64(sig)}"


def _redirect(uri: str, **params: str) -> str:
    return uri + ("&" if "?" in uri else "?") + urllib.parse.urlencode(params)


@router.get("/.well-known/openid-configuration")
def discovery() -> dict[str, Any]:
    i = _issuer()
    return {
        "issuer": i,
        "authorization_endpoint": f"{i}/oauth/authorize",
        "token_endpoint": f"{i}/api/oauth/token",
        "jwks_uri": f"{i}/api/oauth/jwks",
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code"],
        "subject_types_supported": ["public"],
        "id_token_signing_alg_values_supported": ["HS256"],
        "token_endpoint_auth_methods_supported": ["client_secret_post"],
        "code_challenge_methods_supported": ["S256"],
        "scopes_supported": ["openid", "email"],
        "claims_supported": ["sub", "email", "email_verified"],
    }


@router.get("/api/oauth/jwks")
def jwks() -> dict[str, list]:
    return {"keys": []}  # nur HS256, Pflichtfeld der Discovery


@router.get("/api/oauth/client")
def client_info(request: Request, client_id: str = "", redirect_uri: str = "") -> dict[str, str]:
    """Name für die Erlauben-Seite. Unbekannt -> 404, die Seite leitet dann nirgends hin."""
    from . import billing_routes  # noqa: PLC0415

    _rate("oidc-info:" + billing_routes.client_ip(request), AUTHORIZE_LIMIT, AUTHORIZE_WINDOW)
    c = _client(client_id, redirect_uri)
    if c is None:
        raise HTTPException(status_code=404, detail="unknown_client")
    return {"name": str(c.get("name") or client_id)}


class AuthorizeRequest(BaseModel):
    client_id: str = Field(..., max_length=100)
    redirect_uri: str = Field(..., max_length=300)
    response_type: str = Field(..., max_length=20)
    scope: str = Field(..., max_length=100)
    state: str = Field(..., max_length=64)
    nonce: str = Field(..., max_length=64)
    code_challenge: str = Field(..., max_length=64)
    code_challenge_method: str = Field(..., max_length=10)
    allow: bool


@router.post("/api/oauth/authorize")
def authorize(req: AuthorizeRequest, request: Request) -> dict[str, str]:
    """Antwortet mit der Zieladresse; erst danach folgt die Seite. Die redirect_uri wird vor allem
    anderen geprüft, an eine fremde Adresse geht nie etwas, auch keine Fehlermeldung."""
    from . import account_routes  # noqa: PLC0415

    acc = account_routes.require_account(request)  # 401 ohne bestätigtes Konto
    _rate("oidc-auth:" + acc, AUTHORIZE_LIMIT, AUTHORIZE_WINDOW)
    if _client(req.client_id, req.redirect_uri) is None:
        raise HTTPException(status_code=400, detail="unknown_client")
    if not PARAM_RE.fullmatch(req.state):
        raise HTTPException(status_code=400, detail="invalid_state")
    if not req.allow:
        return {"redirect": _redirect(req.redirect_uri, error="access_denied", state=req.state)}
    bad = (req.response_type != "code" or "openid" not in req.scope.split()
           or not PARAM_RE.fullmatch(req.nonce) or req.code_challenge_method != "S256"
           or not CHALLENGE_RE.fullmatch(req.code_challenge))
    if bad:
        return {"redirect": _redirect(req.redirect_uri, error="invalid_request", state=req.state)}
    code = secrets.token_urlsafe(32)
    now = time.time()
    c = _conn()
    try:
        c.execute("DELETE FROM oidc_code WHERE expires_at < ?", (now,))
        c.execute("INSERT INTO oidc_code(code_hash,client_id,redirect_uri,account,nonce,challenge,scope,expires_at) VALUES(?,?,?,?,?,?,?,?)",
                  (_sha(code), req.client_id, req.redirect_uri, acc, req.nonce, req.code_challenge, _scope(req.scope), now + CODE_TTL_S))
    finally:
        c.close()
    log.info("[oidc] code issued client=%s", req.client_id)
    return {"redirect": _redirect(req.redirect_uri, code=code, state=req.state)}


def _scope(raw: str) -> str:
    """Only what the discovery document offers is kept."""
    return " ".join(k for k in ("openid", "email") if k in raw.split())


def _token_error(error: str, status: int = 400, client_id: str = "") -> JSONResponse:
    log.warning("[oidc] token refused error=%s client=%s", error, re.sub(r"[^A-Za-z0-9._-]", "?", client_id)[:40])  # metadata only, one line
    return JSONResponse({"error": error}, status_code=status, headers={"Cache-Control": "no-store"})


@router.post("/api/oauth/token")
def token(request: Request, grant_type: str = Form(""), code: str = Form(""), redirect_uri: str = Form(""),
          client_id: str = Form(""), client_secret: str = Form(""), code_verifier: str = Form("")) -> JSONResponse:
    from . import billing_routes  # noqa: PLC0415
    from .billing import db  # noqa: PLC0415

    _rate("oidc-token:" + billing_routes.client_ip(request), TOKEN_LIMIT, TOKEN_WINDOW)
    if grant_type != "authorization_code":
        return _token_error("unsupported_grant_type")
    cl = _client(client_id, redirect_uri)
    # While a rotation runs, the old secret still logs in. An unknown client costs the same comparison.
    accepted = [cl["secret"], *cl.get("old_secrets", [])] if cl else ["x" * SECRET_MIN]
    matches = [hmac.compare_digest(str(k).encode(), client_secret.encode()) for k in accepted]
    if cl is None or not any(matches):
        return _token_error("invalid_client", 401, client_id)
    c = _conn()
    try:  # DELETE ... RETURNING: auch ein falscher Versuch verbraucht den Code, zwei parallele bekommen ihn nie beide
        row = c.execute("DELETE FROM oidc_code WHERE code_hash=? AND expires_at>? RETURNING *",
                        (_sha(code), time.time())).fetchone()
    finally:
        c.close()
    if row is None or row["client_id"] != client_id or row["redirect_uri"] != redirect_uri:
        return _token_error("invalid_grant", 400, client_id)
    if not VERIFIER_RE.fullmatch(code_verifier):
        return _token_error("invalid_grant", 400, client_id)
    if not hmac.compare_digest(_b64(hashlib.sha256(code_verifier.encode()).digest()), row["challenge"]):
        return _token_error("invalid_grant", 400, client_id)
    acct = db.account(row["account"])
    if acct is None or not acct["email_verified_at"]:  # Konto seit dem Klick verschwunden
        return _token_error("invalid_grant", 400, client_id)
    now = int(time.time())
    claims = {"iss": _issuer(), "sub": row["account"], "aud": client_id, "iat": now, "exp": now + ID_TOKEN_TTL_S,
              "nonce": row["nonce"]}
    if "email" in row["scope"].split():  # only what the product asked for
        claims.update(email=acct["email"], email_verified=True)
    log.info("[oidc] id_token issued client=%s", client_id)
    return JSONResponse({"access_token": secrets.token_urlsafe(32), "token_type": "Bearer", "expires_in": ID_TOKEN_TTL_S,
                         "id_token": id_token(str(cl["secret"]), claims)}, headers={"Cache-Control": "no-store"})
