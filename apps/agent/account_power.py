"""Power-Modus je Konto (power.py): Gateway-Adresse, Gateway-Key, Stundensatz, Private Mode, serverseitig.

  GET  /api/account/power   {gateway_url, key_set, private_mode, cost_usd_per_h, enabled}
  POST /api/account/power   {gateway_url?, gateway_key?, private_mode?, cost_usd_per_h?}
       gateway_url: nur https, Port 443, kein Login in der URL, Host muss öffentlich auflösen
       (power_net: Loopback, Link-Local, RFC1918, CGNAT, ULA, Multicast, Box-Adressen gesperrt);
       leer = löschen. gateway_key: nur setzen (leer = löschen), NIE zurückgegeben, Antwort key_set.
       private_mode: bool. cost_usd_per_h: Zahl 0..MAX_COST (0 = eigene Hardware), null = Env.
  GET  /api/account/power/prefs   {voice, thinking, model: {id, file} | null}
  POST /api/account/power/prefs   {voice?, thinking?}  (Teil-Update, fest gespeichert)
  GET  /api/account/power/models?q=&filter=all|uncensored
       {models: [{id, file, label, size_gb, tags, arch, compatible, uncensored, downloads}],
        current: {id, file, label} | null}   (Hugging Face, power_models)
  POST /api/account/power/model   {id, file}  nur kompatible GGUF-Dateien; gilt ab dem nächsten Start
       der Karte (applies: "next_start"), solange die GPU auf Abruf fehlt.
Ist VOICEHOOK_POWER aus, antworten beide Routen 404 und schreiben nichts. Die Tabelle legt
billing/db._migrate trotzdem an: alle Tabellen entstehen dort unbedingt und idempotent (wie
account_abilities, call_prefs), eine leere Tabelle ändert kein Verhalten und hält Rollback/Schalter-
wechsel ohne Migration möglich.
Auth, Ratenlimit, no-store wie die übrigen Konto-Routen (account_routes.require_account).
Der Worker liest beim Wechsel die Einstellung des Konto-Inhabers (load). Logs nie Key oder URL.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from .billing import db

log = logging.getLogger("voicehook.account_power")
router = APIRouter()

MAX_URL = 512
MAX_KEY = 512
MAX_COST = 1000.0
_UNSET = object()


def _now() -> str:
    return datetime.now(UTC).isoformat()


def url_problem(url: str) -> str | None:
    """None = Adresse zulässig (Form + aufgelöste Adressen), sonst Grund."""
    from . import power_net

    if len(url) > MAX_URL:
        return "url_zu_lang"
    return power_net.check_resolved(url)


def load(account_id: str | None) -> dict[str, Any] | None:
    """Rohe Einstellung inkl. Key (nur für den Worker). Keine Zeile -> None."""
    if not account_id:
        return None
    conn = db.connect()
    try:
        row = conn.execute("SELECT * FROM account_power WHERE account_id = ?", (account_id,)).fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    cost = row["cost_usd_per_h"]
    return {"gateway_url": row["gateway_url"] or "", "gateway_key": row["gateway_key"] or "",
            "private_mode": bool(row["private_mode"]), "cost_usd_per_h": None if cost is None else float(cost)}


def view(account_id: str) -> dict[str, Any]:
    from . import power

    s = load(account_id) or {}
    return {"gateway_url": s.get("gateway_url", ""), "key_set": bool(s.get("gateway_key")),
            "private_mode": bool(s.get("private_mode")), "cost_usd_per_h": s.get("cost_usd_per_h"),
            "enabled": power.enabled()}


def save(account_id: str, *, gateway_url: str | None = None, gateway_key: str | None = None,
         private_mode: bool | None = None, cost_usd_per_h: Any = _UNSET) -> None:
    cur = load(account_id) or {"gateway_url": "", "gateway_key": "", "private_mode": False, "cost_usd_per_h": None}
    if gateway_url is not None:
        cur["gateway_url"] = gateway_url.rstrip("/")
    if gateway_key is not None:
        cur["gateway_key"] = gateway_key
    if private_mode is not None:
        cur["private_mode"] = private_mode
    if cost_usd_per_h is not _UNSET:
        cur["cost_usd_per_h"] = cost_usd_per_h
    conn = db.connect()
    try:
        conn.execute(
            "INSERT INTO account_power (account_id, gateway_url, gateway_key, private_mode, cost_usd_per_h,"
            " updated_at) VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(account_id) DO UPDATE SET"
            " gateway_url=excluded.gateway_url, gateway_key=excluded.gateway_key,"
            " private_mode=excluded.private_mode, cost_usd_per_h=excluded.cost_usd_per_h,"
            " updated_at=excluded.updated_at",
            (account_id, cur["gateway_url"], cur["gateway_key"], 1 if cur["private_mode"] else 0,
             cur["cost_usd_per_h"], _now()))
    finally:
        conn.close()


PREF_KEYS = ("voice", "thinking", "model")


def load_prefs(account_id: str | None) -> dict[str, Any]:
    """Gespeicherte Vorlieben; ohne Zeile/kaputtes JSON leer."""
    import json

    if not account_id:
        return {}
    conn = db.connect()
    try:
        row = conn.execute("SELECT prefs FROM account_power WHERE account_id = ?", (account_id,)).fetchone()
    finally:
        conn.close()
    try:
        data = json.loads(row["prefs"] or "{}") if row is not None else {}
    except ValueError:
        return {}
    return {k: data[k] for k in PREF_KEYS if k in data} if isinstance(data, dict) else {}


def save_prefs(account_id: str, **upd: Any) -> dict[str, Any]:
    import json

    cur = {**load_prefs(account_id), **{k: v for k, v in upd.items() if k in PREF_KEYS}}
    conn = db.connect()
    try:
        conn.execute(
            "INSERT INTO account_power (account_id, updated_at, prefs) VALUES (?, ?, ?)"
            " ON CONFLICT(account_id) DO UPDATE SET prefs=excluded.prefs, updated_at=excluded.updated_at",
            (account_id, _now(), json.dumps(cur, ensure_ascii=False)))
    finally:
        conn.close()
    return cur


def prefs_view(account_id: str) -> dict[str, Any]:
    from . import own_voice, selfhost_tts

    p = load_prefs(account_id)
    voice = p.get("voice") or "aiden"
    if voice not in {v.id for v in selfhost_tts.VOICES} and voice not in {v["id"] for v in own_voice.for_account(account_id)}:
        voice = "aiden"   # eigene Stimme nicht mehr freigeschaltet (Schalter aus): sichtbar auf Standard
    return {"voice": voice, "thinking": bool(p.get("thinking")), "model": p.get("model")}


def _require_enabled() -> None:
    from . import power

    if not power.enabled():
        raise HTTPException(status_code=404, detail="not found")


@router.get("/api/account/power/voices")
def api_power_voices(request: Request) -> JSONResponse:
    """Stimmen für Power- und Musik-Modus: nur Qwen3-TTS-Sprecher (eigene GPU), keine Google-Stimmen.
    own: eigene geklonte Stimmen (Qwen3-TTS Base, own_voice), nur für freigeschaltete Konten."""
    from . import own_voice, selfhost_tts
    from .account_routes import _ok, require_account

    _require_enabled()
    acc = require_account(request)
    return _ok({"voices": [{"id": v.id, "label": v.label, "gender": v.gender} for v in selfhost_tts.VOICES],
                "own": own_voice.for_account(acc), "default": "aiden"})


@router.get("/api/account/power/prefs")
def api_power_prefs_get(request: Request) -> JSONResponse:
    from .account_routes import _ok, require_account

    _require_enabled()
    return _ok(prefs_view(require_account(request)))


@router.post("/api/account/power/prefs")
async def api_power_prefs_post(request: Request) -> JSONResponse:
    from . import own_voice, selfhost_tts
    from .account_routes import _body, _ok, require_account

    _require_enabled()
    acc = require_account(request)
    data = await _body(request)
    if not isinstance(data, dict):
        raise HTTPException(status_code=422, detail="object expected")
    upd: dict[str, Any] = {}
    if "voice" in data:
        own = {v["id"] for v in own_voice.for_account(acc)}
        if data["voice"] not in {v.id for v in selfhost_tts.VOICES} | own:
            raise HTTPException(status_code=422, detail="voice unknown")
        upd["voice"] = data["voice"]
    if "thinking" in data:
        if not isinstance(data["thinking"], bool):
            raise HTTPException(status_code=422, detail="thinking must be bool")
        upd["thinking"] = data["thinking"]
    save_prefs(acc, **upd)
    log.info("[account-power] vorlieben gespeichert felder=%s", ",".join(sorted(upd)) or "-")
    return _ok(prefs_view(acc))


def _current_model(acc: str) -> dict[str, Any] | None:
    from . import power, power_models

    m = load_prefs(acc).get("model")
    if isinstance(m, dict) and m.get("id"):
        return {"id": m["id"], "file": m.get("file"), "label": power_models.label_of(m["id"])}
    info = power.model_info()
    return {"id": info["id"], "file": None, "label": info["label"]} if info.get("id") else None


@router.get("/api/account/power/models")
async def api_power_models(request: Request, q: str = "", filter: str = "all") -> JSONResponse:  # noqa: A002
    from . import power_models
    from .account_routes import _ok, require_account

    _require_enabled()
    acc = require_account(request)
    try:
        rows = await power_models.search(q, filter)
    except Exception as e:  # noqa: BLE001
        log.warning("[account-power] modellsuche fehler=%s", type(e).__name__)
        raise HTTPException(status_code=502, detail="model search unavailable") from None
    return _ok({"models": rows, "current": _current_model(acc)})


@router.post("/api/account/power/model")
async def api_power_model_post(request: Request) -> JSONResponse:
    from . import power_models
    from .account_routes import _body, _ok, require_account

    _require_enabled()
    acc = require_account(request)
    data = await _body(request)
    if not isinstance(data, dict):
        raise HTTPException(status_code=422, detail="object expected")
    mid, file = data.get("id"), data.get("file")
    if not power_models.valid_id(mid) or not power_models.valid_file(file):
        raise HTTPException(status_code=422, detail="id/file invalid")
    try:
        files = await power_models.files_of_session(mid)
    except Exception:  # noqa: BLE001
        raise HTTPException(status_code=502, detail="model check unavailable") from None
    f = next((x for x in files if x["path"] == file), None)
    size = (f or {}).get("size") or 0
    if f is None or not 0 < size / 1e9 <= power_models.MAX_FILE_GB:
        raise HTTPException(status_code=422, detail="file not compatible")
    save_prefs(acc, model={"id": mid, "file": file})
    log.info("[account-power] modell gewählt groesse_gb=%.1f", size / 1e9)
    return _ok({"current": _current_model(acc), "applies": "next_start"})


@router.get("/api/account/power")
def api_power_get(request: Request) -> JSONResponse:
    from .account_routes import _ok, require_account

    _require_enabled()
    return _ok(view(require_account(request)))


@router.post("/api/account/power")
async def api_power_post(request: Request) -> JSONResponse:
    from .account_routes import _body, _ok, require_account

    _require_enabled()
    acc = require_account(request)
    data = await _body(request)
    if not isinstance(data, dict):
        raise HTTPException(status_code=422, detail="object expected")
    url, key, priv = data.get("gateway_url"), data.get("gateway_key"), data.get("private_mode")
    if url is not None and not isinstance(url, str):
        raise HTTPException(status_code=422, detail="gateway_url invalid")
    url = url.strip() if isinstance(url, str) else None
    if url:
        why = await asyncio.to_thread(url_problem, url)
        if why:
            raise HTTPException(status_code=422, detail=f"gateway_url: {why}")
    if key is not None and (not isinstance(key, str) or len(key) > MAX_KEY):
        raise HTTPException(status_code=422, detail="gateway_key invalid")
    if priv is not None and not isinstance(priv, bool):
        raise HTTPException(status_code=422, detail="private_mode must be bool")
    cost: Any = _UNSET
    if "cost_usd_per_h" in data:
        c = data["cost_usd_per_h"]
        if c is not None and (isinstance(c, bool) or not isinstance(c, int | float) or not 0 <= c <= MAX_COST):
            raise HTTPException(status_code=422, detail="cost_usd_per_h must be 0..1000 or null")
        cost = None if c is None else float(c)
    save(acc, gateway_url=url, gateway_key=key.strip() if isinstance(key, str) else None,
         private_mode=priv, cost_usd_per_h=cost)
    log.info("[account-power] gespeichert url_set=%s key_set=%s private=%s cost_set=%s",
             bool(url), bool(key), priv, cost is not _UNSET and cost is not None)
    return _ok(view(acc))


# ----- GPU auf Abruf (power_gpu, Knopf "Karte buchen") -----------------------------------------
#   GET  /api/account/power/gpu  {state, eta_s, offer, model, started_at, idle_stop_min, max_h,
#                                 cap_left_usd, allowed, mine, reason}
#   POST /api/account/power/gpu  {action: "start"|"stop", confirm_usd_per_h}
#        start nur, wenn confirm_usd_per_h >= aktueller Gesamtpreis (409 {detail, offer} sonst),
#        nur Konten aus VOICEHOOK_POWER_GPU_ACCOUNTS (403). Schalter VOICEHOOK_POWER_GPU aus -> 404.
def _require_gpu() -> None:
    from . import power_gpu

    _require_enabled()
    if not power_gpu.enabled():
        raise HTTPException(status_code=404, detail="not found")


def _gpu_offer_of(st: dict) -> dict | None:
    """Angebot der laufenden Karte (der Preis, den der Nutzer bestätigt hat)."""
    from . import power_gpu

    g, p = st.get("gpus") or {}, st.get("prices") or {}
    if not g.get("llm") or not g.get("voice"):
        return None
    total = round(float(p.get("llm") or 0) + float(p.get("voice") or 0), 4)
    return {"llm": {"gpu": g["llm"], "usd_per_h": p.get("llm")},
            "voice": {"gpu": g["voice"], "usd_per_h": p.get("voice")}, "total_usd_per_h": total,
            "available": True, **power_gpu.user_prices(total)}


async def gpu_view(acc: str) -> dict[str, Any]:
    from . import power_gpu

    prov = power_gpu.provider()
    st = await asyncio.to_thread(prov.status)
    allowed = power_gpu.account_allowed(acc)
    running = st["state"] in power_gpu.RUNNING
    mine = running and st.get("account_id") == acc
    base = {"idle_stop_min": power_gpu.idle_min(), "max_h": power_gpu.max_h(), "cap_left_usd": st["cap_left_usd"],
            "allowed": allowed, "mine": mine,
            "billing": (st.get("billing") if mine else None) or await asyncio.to_thread(power_gpu.billing_of, acc),
            "billed_eur": st.get("billed_eur") if mine else 0.0}
    if running and not mine:   # Karte eines anderen Kontos: nur "belegt", keine Details
        return {**base, "state": "busy", "eta_s": None, "offer": None, "model": None, "started_at": None,
                "reason": ""}
    offer, reason = None, st.get("reason") or ""
    if mine:
        offer = _gpu_offer_of(st)
    elif allowed:
        try:
            offer = await prov.offer()
        except power_gpu.GpuError as e:
            reason = reason or e.reason
        except Exception as e:  # noqa: BLE001
            log.warning("[account-power] gpu angebot fehler=%s", type(e).__name__)
            reason = reason or "angebot_fehlt"
    model = (st.get("model") if mine else None) or await asyncio.to_thread(power_gpu.model_of, acc)
    return {**base, "state": st["state"], "eta_s": st["eta_s"], "offer": offer, "model": model,
            "started_at": st["started_at"] if mine else None, "reason": reason}


@router.get("/api/account/power/gpu")
async def api_power_gpu_get(request: Request) -> JSONResponse:
    from .account_routes import _ok, require_account

    _require_gpu()
    return _ok(await gpu_view(require_account(request)))


@router.post("/api/account/power/gpu")
async def api_power_gpu_post(request: Request) -> JSONResponse:
    from . import power_gpu
    from .account_routes import NO_STORE, _body, _ok, require_account

    _require_gpu()
    acc = require_account(request)
    if not power_gpu.account_allowed(acc):
        raise HTTPException(status_code=403, detail="gpu not allowed for this account")
    data = await _body(request)
    if not isinstance(data, dict) or data.get("action") not in ("start", "stop"):
        raise HTTPException(status_code=422, detail="action must be start|stop")
    prov = power_gpu.provider()
    try:
        if data["action"] == "start":
            c = data.get("confirm_usd_per_h")
            if isinstance(c, bool) or not isinstance(c, int | float) or not 0 < c <= MAX_COST:
                raise HTTPException(status_code=422, detail="confirm_usd_per_h must be the shown price")
            await prov.start(acc, float(c))
        else:
            st = await asyncio.to_thread(power_gpu.load_state)
            if st["state"] in power_gpu.RUNNING and st.get("account_id") not in (acc, None):
                raise HTTPException(status_code=409, detail="belegt")
            await prov.stop("nutzer")
    except power_gpu.GpuError as e:
        body: dict[str, Any] = {"detail": e.reason}
        if e.offer is not None:
            body["offer"] = e.offer
        return JSONResponse(body, status_code=e.status, headers=NO_STORE)
    log.info("[account-power] gpu aktion=%s", data["action"])
    return _ok(await gpu_view(acc))
