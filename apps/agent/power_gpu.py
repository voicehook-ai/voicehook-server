"""GPU auf Abruf für den Power-Modus (Produktentscheidung 06.11.: "nur wenn ich auf den knopf klicke").

Erst der Klick auf "Karte buchen" (POST /api/account/power/gpu {action: "start"}) mietet zwei Karten bei
RunPod, vorher sieht der Nutzer Preis und Laufzeit. Aufbau 1:1 aus den Learnings vom 05.11.:
  * Denk-Karte: SECURE, NVIDIA A40 (günstigste aus LLM_GPUS), ghcr.io/ggml-org/llama.cpp:server-cuda,
    dockerEntrypoint [] und Start NUR als Argumentliste mit /app/llama-server (bash -c crasht im Loop),
    Env LLAMA_API_KEY = derive_key(RunPod-Key), Port 8000/http.
  * Sprach-Karte: Eco-Kette (Parakeet + Qwen3-TTS), NUR EU-RO-1 mit Netzwerk-Volume (VOICEHOOK_VOICE_VOLUME),
    RTX 4000 Ada (günstigste aus VOICE_GPUS), Start-Befehl und App-Archiv aus der Env (ECO_*), V5_LLM=none,
    V5_GATEWAY_KEY = derive_gateway_key(RunPod-Key). Blackwell-Karten nie (blieben am 05.11. hängen).

Schalter VOICEHOOK_POWER_GPU=1 (Standard aus). Key VOICEHOOK_RUNPOD_API_KEY nur zur Laufzeit aus der Env,
abgeleitete Keys werden nie gespeichert, nie geloggt. Zustand: Tabelle power_gpu (billing/db), damit ein
Neustart laufende Karten nicht vergisst und der Worker (eigener Prozess) die fertige Karte sieht
(current()). Der Watcher (asyncio-Task im HTTP-Prozess, start_watcher) schaltet ab: Leerlauf ohne
Power-Call (IDLE_MIN), Höchstlaufzeit (MAX_H), Tagesdeckel für unberechnete Kosten (DAY_CAP_USD), Start
hängt (START_TIMEOUT_S). Er löscht nur Pods mit dem Namenspräfix POD_PREFIX.
Abrechnung (Produktentscheidung 06.11.: "ab sekunde 1 abgerechnet ... genaue kosten danach x3"): das buchende Konto
zahlt die ganze Kartenzeit vom ersten angelegten Pod bis zum Löschen, sekundengenau, als laufende
Belastung (bill(): jede Minute anteilig, beim Löschen der Rest; billed_until in der DB, ein Absturz
verliert nichts). Betrag = pricing.charge_ueur(Kartenpreis $/h beider Pods zum Start x Sekunden / 3600,
"power_gpu") = USD x Kurs x VOICEHOOK_POWER_GPU_PRICE_FACTOR (3) x (1 + MwSt), Kategorie usage.mode
"power_gpu". Der Power-Call bucht für die Karte nichts (power.merged_settings: Stundensatz 0). Start nur
mit Guthaben für MIN_BALANCE_MIN Minuten, Guthaben leer -> Karte stoppt. Konten in
VH_FREE_EXEMPT_ACCOUNTS zahlen nie (wie im Call); deren Kartenzeit ist unberechnet und zählt gegen den
Tagesdeckel.
Logs: Zustände, Gründe, Pod-Ids, GPU-Namen; nie Key, nie Archiv-Adresse.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import re
import shlex
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

log = logging.getLogger("voicehook.power_gpu")

ENV_ON = "VOICEHOOK_POWER_GPU"
ENV_KEY = "VOICEHOOK_RUNPOD_API_KEY"
ENV_ACCOUNTS = "VOICEHOOK_POWER_GPU_ACCOUNTS"
ENV_IDLE_MIN = "VOICEHOOK_POWER_GPU_IDLE_MIN"
ENV_MAX_H = "VOICEHOOK_POWER_GPU_MAX_H"
ENV_DAY_CAP = "VOICEHOOK_POWER_GPU_DAY_CAP_USD"
ENV_ECO_START_CMD = "VOICEHOOK_POWER_ECO_START_CMD"
ENV_ECO_APP_TGZ = "VOICEHOOK_POWER_ECO_APP_TGZ"
ENV_ECO_PORT = "VOICEHOOK_POWER_ECO_PORT"

REST = "https://rest.runpod.io/v1"
GRAPHQL = "https://api.runpod.io/graphql"
USER_AGENT = "voicehook-power/1.0"   # RunPod-Proxy blockt "Python-urllib"
POD_PREFIX = "vh-power-"

LLM_IMAGE = "ghcr.io/ggml-org/llama.cpp:server-cuda"
LLM_BIN = "/app/llama-server"
LLM_PORT = 8000
LLM_DISK_GB = 80          # Modell (bis 40 GB, power_models.MAX_FILE_GB) lädt in den Container
LLM_MIN_VRAM_GB = 48
LLM_GPUS = ("NVIDIA A40",)   # nur live geprüft (05.11.); weitere erst nach eigenem Test
DEFAULT_MODEL_ID = "huihui-ai/Huihui-Qwen3.6-35B-A3B-abliterated-MTP-GGUF"
DEFAULT_QUANT = "Q4_K"
CONTEXT = "32768"

VOICE_IMAGE = "runpod/pytorch:2.8.0-py3.11-cuda12.8.1-cudnn-devel-ubuntu22.04"
VOICE_DC = "EU-RO-1"
ENV_VOICE_VOLUME = "VOICEHOOK_VOICE_VOLUME"  # RunPod-Network-Volume-ID der Stimm-Karte, kein Standard
VOICE_DISK_GB = 30
VOICE_MIN_VRAM_GB = 16
VOICE_GPUS = ("NVIDIA RTX 4000 Ada Generation",)   # nur live geprüft; Blackwell hängt
DEFAULT_ECO_PORT = 8000

OFF, STARTING, READY, STOPPING, ERROR = "off", "starting", "ready", "stopping", "error"
RUNNING = (STARTING, READY, STOPPING)
ETA_VOICE_S, ETA_LLM_S = 240, 600
START_TIMEOUT_S = 1800.0
TICK_S = 30.0
USE_FRESH_S = 180.0      # Herzschlag des Workers älter -> Call gilt als beendet
OFFER_TTL_S = 60.0
SWEEP_S = 600.0
HTTP_TIMEOUT_S = 20.0
BILL_S = 60.0            # Kartenzeit wird jede Minute anteilig vom Guthaben gebucht, beim Löschen der Rest
MIN_BALANCE_MIN = 10.0   # Start nur mit Guthaben für so viele Minuten Kartenzeit
BILL_ROOM, BILL_MODE = "power-gpu", "power_gpu"   # usage.room / usage.mode (eigene Kategorie)
WALLET, EXEMPT = "wallet", "exempt"
HEALTH_TIMEOUT_S = 5.0
DEFAULT_IDLE_MIN, DEFAULT_MAX_H, DEFAULT_DAY_CAP_USD = 10.0, 2.0, 5.0

_POD_ID = re.compile(r"^[a-z0-9]{6,32}$")
_BLACKWELL = re.compile(r"blackwell|rtx pro|rtx 50\d0|\bb100\b|\bb200\b|\bgb200\b|\bb300\b", re.I)


class GpuError(Exception):
    """Fachlicher Fehler mit HTTP-Status für die Route (reason ist kurz und ohne Geheimnisse)."""

    def __init__(self, reason: str, status: int = 409, offer: dict | None = None) -> None:
        super().__init__(reason)
        self.reason, self.status, self.offer = reason, status, offer


# ----- Konfiguration ---------------------------------------------------------------------------
def _env(name: str) -> str:
    return os.environ.get(name, "").strip()


def _env_float(name: str, default: float) -> float:
    try:
        v = float(_env(name) or default)
    except ValueError:
        return default
    return v if v > 0 else default


def enabled() -> bool:
    return _env(ENV_ON).lower() in ("1", "true", "on", "yes", "an")


def api_key() -> str:
    return _env(ENV_KEY)


def derive_key(runpod_key: str) -> str:
    """Key der Denk-Karte (LLAMA_API_KEY): sha256(RunPod-Key), 40 Hex. Nie loggen."""
    return hashlib.sha256(runpod_key.encode()).hexdigest()[:40]


def derive_gateway_key(runpod_key: str) -> str:
    """Key der Sprach-Karte (V5_GATEWAY_KEY): sha256("gw-" + RunPod-Key), 40 Hex. Nie loggen."""
    return hashlib.sha256(("gw-" + runpod_key).encode()).hexdigest()[:40]


def idle_min() -> float:
    return _env_float(ENV_IDLE_MIN, DEFAULT_IDLE_MIN)


def max_h() -> float:
    return _env_float(ENV_MAX_H, DEFAULT_MAX_H)


def day_cap_usd() -> float:
    return _env_float(ENV_DAY_CAP, DEFAULT_DAY_CAP_USD)


def eco_port() -> int:
    try:
        p = int(_env(ENV_ECO_PORT) or DEFAULT_ECO_PORT)
    except ValueError:
        return DEFAULT_ECO_PORT
    return p if 0 < p < 65536 else DEFAULT_ECO_PORT


def account_allowed(account_id: str | None) -> bool:
    """VOICEHOOK_POWER_GPU_ACCOUNTS: Komma-Liste von account_ids, "*" = alle, leer = niemand."""
    if not account_id:
        return False
    allow = {a.strip() for a in _env(ENV_ACCOUNTS).split(",") if a.strip()}
    return "*" in allow or account_id in allow


def is_blackwell(name: str) -> bool:
    return bool(_BLACKWELL.search(name or ""))


def proxy_url(pod_id: str, port: int) -> str:
    return f"https://{pod_id}-{port}.proxy.runpod.net"


def _today(ts: float) -> str:
    return datetime.fromtimestamp(ts, UTC).date().isoformat()


def _iso(ts: float | None) -> str | None:
    return datetime.fromtimestamp(ts, UTC).isoformat() if ts else None


# ----- Pods ------------------------------------------------------------------------------------
def model_of(account_id: str | None) -> dict:
    """Gewähltes Modell (account_power.load_prefs model {id, file}) oder der Standard (Q4_K)."""
    from . import account_power, power_models

    m = account_power.load_prefs(account_id).get("model") if account_id else None
    if isinstance(m, dict) and power_models.valid_id(m.get("id")):
        f = m.get("file") if power_models.valid_file(m.get("file")) else None
        return {"id": m["id"], "file": f, "label": power_models.label_of(m["id"])}
    return {"id": DEFAULT_MODEL_ID, "file": None, "label": power_models.label_of(DEFAULT_MODEL_ID)}


def llm_args(model: dict) -> list[str]:
    """dockerStartCmd der Denk-Karte (Argumentliste, kein Shell). MTP nur bei einem -MTP-Modell."""
    mid, file = model["id"], model.get("file")
    args = [LLM_BIN, "-hf", mid, "-hff", file] if file else [LLM_BIN, "-hf", f"{mid}:{DEFAULT_QUANT}"]
    args += ["-c", CONTEXT, "-np", "1", "-fa", "on", "--jinja",
             "--chat-template-kwargs", '{"enable_thinking":false}']
    if "-MTP" in (mid + " " + (file or "")).upper():
        args += ["--spec-type", "draft-mtp", "--spec-draft-n-max", "6"]
    args += ["--temp", "0.7", "--top-p", "0.8", "--top-k", "20", "--min-p", "0", "--presence-penalty", "1.5",
             "--host", "0.0.0.0", "--port", str(LLM_PORT)]
    return args


def llm_pod_body(gpu: str, model: dict, runpod_key: str) -> dict:
    return {"name": f"{POD_PREFIX}llm-{int(time.time())}", "imageName": LLM_IMAGE, "cloudType": "SECURE", "computeType": "GPU",
            "gpuTypeIds": [gpu], "gpuCount": 1, "interruptible": False, "containerDiskInGb": LLM_DISK_GB,
            "volumeInGb": 0, "ports": [f"{LLM_PORT}/http"], "dockerEntrypoint": [],
            "dockerStartCmd": llm_args(model), "env": {"LLAMA_API_KEY": derive_key(runpod_key)}}


def eco_start_cmd() -> list[str]:
    """VOICEHOOK_POWER_ECO_START_CMD: JSON-Liste oder ein Befehl (shlex-zerlegt). Leer -> []."""
    raw = _env(ENV_ECO_START_CMD)
    if not raw:
        return []
    if raw.startswith("["):
        try:
            v = json.loads(raw)
        except ValueError:
            return []
        return [str(x) for x in v] if isinstance(v, list) else []
    return shlex.split(raw)


def voice_pod_body(gpu: str, runpod_key: str, account_id: str | None = None) -> dict:
    cmd, tgz, volume = eco_start_cmd(), _env(ENV_ECO_APP_TGZ), _env(ENV_VOICE_VOLUME)
    if not cmd or not tgz or not volume:
        raise GpuError("eco_nicht_konfiguriert", 503)
    port = eco_port()
    return {"name": f"{POD_PREFIX}voice-{int(time.time())}", "imageName": VOICE_IMAGE, "cloudType": "SECURE", "computeType": "GPU",
            "gpuTypeIds": [gpu], "gpuCount": 1, "interruptible": False, "dataCenterIds": [VOICE_DC],
            "networkVolumeId": volume, "volumeMountPath": "/workspace", "containerDiskInGb": VOICE_DISK_GB,
            "ports": [f"{port}/http"], "dockerEntrypoint": [], "dockerStartCmd": cmd,
            # V5_TTS_UTIL 0.3: GPU-Anteil der TTS neben Parakeet auf 20 GB (Aufbau 05.11., ecobody)
            "env": {"V5_LLM": "none", "V5_GATEWAY_KEY": derive_gateway_key(runpod_key), "V5_APP_TGZ": tgz,
                    "V5_TTS_UTIL": _env("VOICEHOOK_POWER_ECO_TTS_UTIL") or "0.3", "V5_BOOT": "1",
                    # eigene geklonte Stimmen (own_voice): Base-Modell nur, wenn das buchende Konto welche hat
                    **({"V5_OWN_VOICE": "1"} if _own_voices(account_id) else {})}}


def _own_voices(account_id: str | None) -> bool:
    from . import own_voice  # noqa: PLC0415

    return bool(own_voice.for_account(account_id))


# ----- HTTP ------------------------------------------------------------------------------------
class Http:
    """Dünner aiohttp-Client (eigener User-Agent). Tests geben einen Fake mit derselben request()."""

    async def request(self, method: str, url: str, *, headers: dict | None = None, json_body: Any = None,
                      timeout: float = HTTP_TIMEOUT_S) -> tuple[int, Any]:
        import aiohttp

        from . import abnahme_role  # noqa: PLC0415

        # Abnahme läuft auf einer Kopie des Zustands: kein Pod mieten, keinen löschen (der Aufräumlauf sähe den
        # Pod des echten Betriebs als Waise), auch nicht lesen. Fail-closed an der einzigen Sende-Stelle.
        abnahme_role.block("runpod " + str(method).upper())

        h = {"User-Agent": USER_AGENT, "Accept": "application/json", **(headers or {})}
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as http, \
                http.request(method, url, headers=h, json=json_body, allow_redirects=False) as r:
            try:
                data = await r.json(content_type=None)
            except Exception:  # noqa: BLE001
                data = None
            return r.status, data


# ----- Zustand (DB, geteilt zwischen HTTP und Worker) -------------------------------------------
def _blank() -> dict:
    return {"state": OFF, "account_id": None, "pods": {}, "gpus": {}, "prices": {}, "model": None,
            "gw_port": None, "started_at": None, "ready_at": None, "reason": "", "parts": {},
            "day": None, "day_cost_usd": 0.0, "day_unbilled_usd": 0.0, "last_tick": None,
            "billing": None, "total_usd_per_h": 0.0, "billed_until": None, "billed_ueur": 0}


def load_state() -> dict:
    from .billing import db

    conn = db.connect()
    try:
        row = conn.execute("SELECT data FROM power_gpu WHERE id = 1").fetchone()
    finally:
        conn.close()
    st = _blank()
    if row is not None:
        with contextlib.suppress(ValueError, TypeError):
            data = json.loads(row["data"] or "{}")
            if isinstance(data, dict):
                st.update(data)
    return st


def _update(fn: Callable[[dict], dict | None]) -> dict:
    """Lesen-Ändern-Schreiben in EINER Transaktion (BEGIN IMMEDIATE). fn gibt None = nichts schreiben."""
    from .billing import db

    with db._Tx() as conn:
        row = conn.execute("SELECT data FROM power_gpu WHERE id = 1").fetchone()
        st = _blank()
        if row is not None:
            with contextlib.suppress(ValueError, TypeError):
                st.update(json.loads(row["data"] or "{}"))
        new = fn(st)
        if new is None:
            return st
        conn.execute("INSERT INTO power_gpu (id, data, updated_at) VALUES (1, ?, ?) ON CONFLICT(id) DO UPDATE"
                     " SET data=excluded.data, updated_at=excluded.updated_at",
                     (json.dumps(new), datetime.now(UTC).isoformat()))
        return new


def _patch(**upd: Any) -> dict:
    return _update(lambda st: {**st, **upd})


def mark_use(room: str, active: bool, *, now: float | None = None) -> None:
    """Herzschlag des Workers: ein Power-Call nutzt die gebuchte Karte (active) bzw. nicht mehr."""
    from .billing import db

    conn = db.connect()
    try:
        conn.execute("INSERT INTO power_gpu_use (room, active, last_seen) VALUES (?, ?, ?) ON CONFLICT(room)"
                     " DO UPDATE SET active=excluded.active, last_seen=excluded.last_seen",
                     (room, 1 if active else 0, time.time() if now is None else now))
    finally:
        conn.close()


def use_state(now: float) -> tuple[bool, float]:
    """(ein Power-Call ist aktiv, letzter Herzschlag). Alte Zeilen (> 1 Tag) fallen weg."""
    from .billing import db

    conn = db.connect()
    try:
        conn.execute("DELETE FROM power_gpu_use WHERE last_seen < ?", (now - 86400,))
        rows = conn.execute("SELECT active, last_seen FROM power_gpu_use").fetchall()
    finally:
        conn.close()
    active = any(r["active"] and now - r["last_seen"] <= USE_FRESH_S for r in rows)
    return active, max((r["last_seen"] for r in rows), default=0.0)


def current(account_id: str | None = None) -> dict | None:
    """Fertige Karte für den Power-Modus (Worker, power.merged_settings) oder None. Mit account_id nur die
    Karte DIESES Kontos. Keys werden aus der Env abgeleitet, nie aus der DB gelesen. Nie werfend."""
    if not enabled():
        return None
    key = api_key()
    if not key:
        return None
    try:
        st = load_state()
    except Exception:  # noqa: BLE001
        return None
    pods = st.get("pods") or {}
    if st.get("state") != READY or not pods.get("llm") or not pods.get("voice"):
        return None
    if account_id is not None and st.get("account_id") != account_id:
        return None
    llm, gw = proxy_url(pods["llm"], LLM_PORT), proxy_url(pods["voice"], int(st.get("gw_port") or eco_port()))
    prices = st.get("prices") or {}
    return {"llm_url": llm, "llm_key": derive_key(key), "gateway_url": gw, "gateway_key": derive_gateway_key(key),
            "hosts": {f"{pods['llm']}-{LLM_PORT}.proxy.runpod.net",
                      f"{pods['voice']}-{int(st.get('gw_port') or eco_port())}.proxy.runpod.net"},
            "usd_per_h": round(sum(float(v or 0) for v in prices.values()), 4),
            "account_id": st.get("account_id"), "model": st.get("model")}


# ----- Anbieter ------------------------------------------------------------------------------
_OFFER_QUERY = (
    "query { gpuTypes { id displayName memoryInGb "
    "secure: lowestPrice(input: {gpuCount: 1, secureCloud: true}) { uninterruptablePrice stockStatus } "
    f"eu: lowestPrice(input: {{gpuCount: 1, secureCloud: true, dataCenterId: \"{VOICE_DC}\"}}) "
    "{ uninterruptablePrice stockStatus } } }")
# Rückfall, falls die API dataCenterId im Preis-Filter ablehnt: Sprach-Karte dann mit dem SECURE-Preis
# (Bestand in EU-RO-1 ungeprüft; fehlt er, scheitert das Anlegen und start() räumt auf).
_OFFER_QUERY_BASIC = (
    "query { gpuTypes { id displayName memoryInGb "
    "secure: lowestPrice(input: {gpuCount: 1, secureCloud: true}) { uninterruptablePrice stockStatus } } }")


def _cheapest(types: list[dict], allow: tuple[str, ...], min_vram: int, field: str) -> dict | None:
    best: dict | None = None
    for t in types:
        gid = str(t.get("id") or "")
        if gid not in allow or is_blackwell(gid) or is_blackwell(str(t.get("displayName") or "")):
            continue
        if (t.get("memoryInGb") or 0) < min_vram:
            continue
        lp = t.get(field) or {}
        try:
            price = float(lp.get("uninterruptablePrice") or 0)
        except (TypeError, ValueError):
            continue
        if price <= 0 or not lp.get("stockStatus"):
            continue
        if best is None or price < best["usd_per_h"]:
            best = {"gpu": gid, "usd_per_h": round(price, 4)}
    return best


def price_factor() -> float:
    """VOICEHOOK_POWER_GPU_PRICE_FACTOR (Standard 3.0, billing/pricing.factor("power_gpu"))."""
    from .billing import pricing

    return pricing.factor(BILL_MODE)


def user_eur_per_h(card_usd_per_h: float) -> float:
    """Kundenpreis je Stunde in EUR inkl. MwSt, dieselbe Formel wie die Abbuchung (pricing.charge_ueur)."""
    from .billing import pricing

    return card_usd_per_h * pricing.usd_eur() * price_factor() * (1 + pricing.vat_rate())


def charge_ueur(card_usd_per_h: float, seconds: float) -> int:
    from .billing import pricing

    return pricing.charge_ueur(card_usd_per_h * max(0.0, seconds) / 3600.0, BILL_MODE)


def user_prices(total_usd_per_h: float) -> dict:
    """Anzeige wie die übrigen Kundenpreise (billing_routes.approx_eur_per_hour): EUR inkl. MwSt."""
    eur_h = user_eur_per_h(total_usd_per_h)
    return {"price_user_per_min": round(eur_h / 60, 4), "price_user_per_h": round(eur_h, 2),
            "currency": "EUR", "price_factor": price_factor()}


def billing_of(account_id: str) -> str:
    """Wer zahlt die Kartenzeit: Konten in VH_FREE_EXEMPT_ACCOUNTS nie (wie worker.WalletCharger.exempt),
    deren Zeit ist unberechnet und zählt gegen den Tagesdeckel. Alle anderen: das Guthaben."""
    from . import freetier

    try:
        return EXEMPT if freetier.account_exempt(account_id) else WALLET
    except Exception:  # noqa: BLE001
        return WALLET   # im Zweifel abrechnen (fail-closed: Start braucht dann Guthaben)


def pick_offer(types: list[dict], *, eu_known: bool = True) -> dict:
    """Günstigste passende Karte je Rolle. Sprach-Karte mit Preis/Bestand in EU-RO-1 (Netzwerk-Volume)."""
    llm = _cheapest(types, LLM_GPUS, LLM_MIN_VRAM_GB, "secure")
    voice = _cheapest(types, VOICE_GPUS, VOICE_MIN_VRAM_GB, "eu" if eu_known else "secure")
    total = round((llm or {}).get("usd_per_h", 0) + (voice or {}).get("usd_per_h", 0), 4)
    ok = bool(llm and voice)
    prices = user_prices(total) if ok else {"price_user_per_min": None, "price_user_per_h": None,
                                            "currency": "EUR", "price_factor": price_factor()}
    return {"llm": llm, "voice": voice, "total_usd_per_h": total if ok else None, "available": ok, **prices}


class Provider:
    """RunPod-Anbieter. http und clock injizierbar (Tests: Fakes, kein Netz, keine Kosten)."""

    def __init__(self, http: Any = None, *, clock: Callable[[], float] = time.time) -> None:
        self.http = http or Http()
        self.clock = clock
        self._offer: tuple[float, dict] | None = None
        self._lock = asyncio.Lock()
        self._last_sweep = 0.0

    def _auth(self) -> dict:
        key = api_key()
        if not key:
            raise GpuError("kein_key", 503)
        return {"Authorization": f"Bearer {key}"}

    # -- Angebot --
    async def offer(self, *, force: bool = False) -> dict:
        hit = self._offer
        if hit and not force and self.clock() - hit[0] < OFFER_TTL_S:
            return hit[1]
        types, eu_known = await self._types(_OFFER_QUERY), True
        if types is None:
            types, eu_known = await self._types(_OFFER_QUERY_BASIC), False
        if types is None:
            raise GpuError("angebot_fehlt", 502)
        out = pick_offer([t for t in types if isinstance(t, dict)], eu_known=eu_known)
        self._offer = (self.clock(), out)
        log.info("[power-gpu] angebot llm=%s voice=%s usd_h=%s", (out["llm"] or {}).get("gpu"),
                 (out["voice"] or {}).get("gpu"), out["total_usd_per_h"])
        return out

    async def _types(self, query: str) -> list | None:
        status, data = await self.http.request("POST", GRAPHQL, headers=self._auth(), json_body={"query": query})
        types = ((data or {}).get("data") or {}).get("gpuTypes") if isinstance(data, dict) else None
        if status != 200 or not isinstance(types, list):
            log.warning("[power-gpu] angebot fehler status=%s", status)
            return None
        return types

    # -- Start/Stopp --
    async def start(self, account_id: str, confirm_usd_per_h: float) -> dict:
        async with self._lock:
            return await self._start(account_id, confirm_usd_per_h)

    async def _start(self, account_id: str, confirm: float) -> dict:
        key = api_key()
        if not key:
            raise GpuError("kein_key", 503)
        st = load_state()
        if st["state"] in (STARTING, READY):
            if st.get("account_id") == account_id:
                return self.status()   # läuft schon für dieses Konto: nichts doppelt mieten
            raise GpuError("belegt", 409)
        if st["state"] == STOPPING:
            raise GpuError("stoppt_noch", 409)
        billing = await asyncio.to_thread(billing_of, account_id)
        if billing == EXEMPT and self.cap_left(st) <= 0:
            raise GpuError("tagesdeckel", 409)
        offer = await self.offer(force=True)
        if not offer["available"]:
            raise GpuError("keine_karte", 503, offer)
        if confirm + 1e-9 < offer["total_usd_per_h"]:
            raise GpuError("preis_geaendert", 409, offer)
        if billing == WALLET:
            from .billing import db

            need = charge_ueur(offer["total_usd_per_h"], MIN_BALANCE_MIN * 60)
            if await asyncio.to_thread(db.balance_ueur, account_id) < need:
                raise GpuError("guthaben_zu_klein", 402, offer)
        model = model_of(account_id)
        llm_body = llm_pod_body(offer["llm"]["gpu"], model, key)
        voice_body = voice_pod_body(offer["voice"]["gpu"], key, account_id)   # Eco fehlt -> vor jeder Miete abbrechen
        now = self.clock()
        claimed = {"ok": False}

        def _claim(cur: dict) -> dict | None:
            if cur["state"] in RUNNING:   # anderer Start war schneller (Prozess/Request)
                return None
            claimed["ok"] = True
            return {**cur, "state": STARTING, "account_id": account_id, "pods": {}, "parts": {},
                    "gpus": {"llm": offer["llm"]["gpu"], "voice": offer["voice"]["gpu"]},
                    "prices": {"llm": offer["llm"]["usd_per_h"], "voice": offer["voice"]["usd_per_h"]},
                    "model": model, "gw_port": eco_port(), "started_at": now, "ready_at": None,
                    "reason": "", "last_tick": now, "billing": billing,
                    "total_usd_per_h": offer["total_usd_per_h"], "billed_until": None, "billed_ueur": 0}

        _update(_claim)
        if not claimed["ok"]:
            raise GpuError("belegt", 409)
        log.info("[power-gpu] start llm=%s voice=%s usd_h=%s", offer["llm"]["gpu"], offer["voice"]["gpu"],
                 offer["total_usd_per_h"])
        try:
            for role, body in (("llm", llm_body), ("voice", voice_body)):
                pid = await self._create(body)
                # Abrechnung ab dem ersten angelegten Pod (ab da kostet RunPod), sekundengenau
                _update(lambda cur, r=role, p=pid: {**cur, "pods": {**(cur.get("pods") or {}), r: p},
                                                     "billed_until": cur.get("billed_until") or self.clock()})
                log.info("[power-gpu] pod angelegt rolle=%s id=%s", role, pid)
        except Exception as e:  # noqa: BLE001
            reason = e.reason if isinstance(e, GpuError) else "anlegen_fehler"
            log.warning("[power-gpu] start fehlgeschlagen grund=%s", reason)
            await self._delete_all(final=ERROR, reason=reason)
            raise GpuError(reason, 502) from None
        ensure_watcher(self)
        return self.status()

    async def _create(self, body: dict) -> str:
        status, data = await self.http.request("POST", f"{REST}/pods", headers=self._auth(), json_body=body)
        pid = (data or {}).get("id") if isinstance(data, dict) else None
        if status not in (200, 201) or not isinstance(pid, str) or not _POD_ID.match(pid):
            log.warning("[power-gpu] pod anlegen status=%s", status)
            raise GpuError("anlegen_fehler", 502)
        return pid

    async def stop(self, reason: str = "nutzer", *, final: str = OFF) -> dict:
        async with self._lock:
            await self._delete_all(final=final, reason=reason)
        return self.status()

    async def _delete_all(self, *, final: str, reason: str) -> None:
        """Beide Pods löschen. Klappt ein DELETE nicht, bleibt "stopping" und der Watcher versucht es
        wieder (Kosten laufen sonst weiter)."""
        st = _patch(state=STOPPING, reason=reason)
        left: dict = {}
        for role, pid in (st.get("pods") or {}).items():
            if pid and not await self._delete(pid):
                left[role] = pid
        if left:
            _patch(state=STOPPING, pods=left, reason=reason, final=final)
            log.warning("[power-gpu] löschen offen pods=%s grund=%s", ",".join(left.values()), reason)
            await asyncio.to_thread(self.bill, force=False)   # Pods laufen noch: weiter abrechnen
            return
        await asyncio.to_thread(self.bill, force=True)   # Rest bis zum Löschen
        _patch(state=final, pods={}, parts={}, ready_at=None, reason=reason, final=None, billed_until=None)
        log.info("[power-gpu] gestoppt grund=%s zustand=%s", reason, final)

    async def _delete(self, pid: str) -> bool:
        try:
            status, _ = await self.http.request("DELETE", f"{REST}/pods/{pid}", headers=self._auth())
        except Exception as e:  # noqa: BLE001
            log.warning("[power-gpu] löschen id=%s fehler=%s", pid, type(e).__name__)
            return False
        return status in (200, 202, 204, 404)

    # -- Abrechnung --
    def bill(self, *, force: bool = False) -> bool:
        """Kartenzeit seit billed_until vom Guthaben des buchenden Kontos buchen (usage mode power_gpu):
        Kartenpreis (Summe beider Pods zum Start) x Faktor x Kurs x MwSt, sekundengenau. Ohne force erst ab
        BILL_S. False = Guthaben reichte nicht (der Rest wurde genommen) -> Aufrufer stoppt die Karte."""
        from .billing import db

        st = load_state()
        acc, since = st.get("account_id"), st.get("billed_until")
        if st.get("billing") != WALLET or not acc or not since:
            return True
        now = self.clock()
        secs = now - float(since)
        if secs <= 0 or (not force and secs < BILL_S):
            return True
        price = float(st.get("total_usd_per_h") or 0)
        usd = price * secs / 3600.0
        ueur = charge_ueur(price, secs)
        ok = True
        if ueur > 0:
            try:
                db.charge_wallet_only(acc, ueur, room=BILL_ROOM, mode=BILL_MODE, usd=usd)
            except db.InsufficientWalletError:
                db.charge(acc, ueur, room=BILL_ROOM, mode=BILL_MODE, usd=usd)   # Rest nehmen, nie unter 0
                ok = False
        _update(lambda cur: {**cur, "billed_until": now,
                             "billed_ueur": int(cur.get("billed_ueur") or 0) + ueur})
        if not ok:
            log.warning("[power-gpu] guthaben leer, karte wird gestoppt")
        return ok

    # -- Stand --
    def cap_left(self, st: dict | None = None) -> float:
        st = st or load_state()
        spent = float(st.get("day_unbilled_usd") or 0) if st.get("day") == _today(self.clock()) else 0.0
        return round(max(0.0, day_cap_usd() - spent), 4)

    def status(self) -> dict:
        st = load_state()
        now = self.clock()
        pods = st.get("pods") or {}
        eta: int | None = None
        if st["state"] == STARTING:
            eta = max(5, int(max(ETA_LLM_S, ETA_VOICE_S) - (now - float(st.get("started_at") or now))))
        elif st["state"] == READY:
            eta = 0
        urls = {}
        if pods.get("llm"):
            urls["llm"] = proxy_url(pods["llm"], LLM_PORT)
        if pods.get("voice"):
            urls["gateway"] = proxy_url(pods["voice"], int(st.get("gw_port") or eco_port()))
        return {"state": st["state"], "eta_s": eta, "pods": dict(pods), "urls": urls, "reason": st.get("reason") or "",
                "account_id": st.get("account_id"), "gpus": st.get("gpus") or {}, "prices": st.get("prices") or {},
                "model": st.get("model"), "started_at": _iso(st.get("started_at")), "parts": st.get("parts") or {},
                "cap_left_usd": self.cap_left(st), "billing": st.get("billing"),
                "billed_eur": round(int(st.get("billed_ueur") or 0) / 1e6, 4),
                "total_usd_per_h": st.get("total_usd_per_h")}

    # -- Watcher --
    async def _ensure_own_voices(self, st: dict) -> None:
        """Bereite Karte: das Gateway hält Referenzen nur im RAM, nach seinem Neustart sind sie weg (Review
        #914). Fehlt eine eigene Stimme des Kontos in GET /v1/voices, wird sie neu hochgeladen."""
        from . import own_voice  # noqa: PLC0415

        key, pods, acc = api_key(), st.get("pods") or {}, st.get("account_id")
        want = {v["id"] for v in own_voice.for_account(acc)}
        if not key or not pods.get("voice") or not want:
            return
        url = proxy_url(pods["voice"], int(st.get("gw_port") or eco_port()))
        try:
            status, data = await self.http.request("GET", f"{url}/v1/voices",
                                                   headers={"Authorization": f"Bearer {derive_gateway_key(key)}"},
                                                   timeout=HEALTH_TIMEOUT_S)
        except Exception:  # noqa: BLE001
            return
        if status != 200:
            # Altes Gateway ohne /v1/voices (404) o. ä.: nie bei jedem Tick neu hochladen (Review #914),
            # einmal sichtbar im Zustand melden und stehen lassen.
            if (st.get("parts") or {}).get("own_voices") != f"gateway {status}":
                log.warning("[power-gpu] gateway kennt /v1/voices nicht (status %s), kein upload", status)
                _patch(parts={**(st.get("parts") or {}), "own_voices": f"gateway {status}"})
            return
        have = set((data or {}).get("voices") or []) if isinstance(data, dict) else set()
        if not want - have:
            return
        log.info("[power-gpu] eigene stimmen fehlen im gateway (%d), neu hochladen", len(want - have))
        res = await self._upload_own_voices(url, derive_gateway_key(key), acc)
        _patch(parts={**(st.get("parts") or {}), "own_voices": res})

    async def _upload_own_voices(self, url: str, key: str, account: str | None) -> dict:
        """Eigene Stimmen des buchenden Kontos einmal ans Gateway (nur RAM dort, own_voice.py). Ergebnis je
        Stimme sichtbar im Zustand (parts.own_voices: ok | fehler), nie Referenzdaten im Log."""
        from . import own_voice  # noqa: PLC0415

        out: dict = {}
        for v in own_voice.for_account(account):
            body = own_voice.ref_payload(v["id"], account)
            if body is None:
                out[v["id"]] = "keine_referenz"
                continue
            try:
                status, _ = await self.http.request("POST", f"{url}/v1/voices/{v['id']}",
                                                    headers={"Authorization": f"Bearer {key}"}, json_body=body,
                                                    timeout=HTTP_TIMEOUT_S)
            except Exception as e:  # noqa: BLE001
                status = type(e).__name__
            out[v["id"]] = "ok" if isinstance(status, int) and 200 <= status < 300 else f"fehler {status}"
            log.info("[power-gpu] eigene stimme %s hochgeladen: %s", v["id"], out[v["id"]])
        return out

    async def _healthy(self, url: str, key: str) -> bool:
        try:
            status, _ = await self.http.request("GET", f"{url}/health", headers={"Authorization": f"Bearer {key}"},
                                                timeout=HEALTH_TIMEOUT_S)
        except Exception:  # noqa: BLE001
            return False
        return 200 <= status < 300

    def _book(self, now: float, active: bool) -> dict:
        """Laufzeit seit dem letzten Tick als Eigenkosten zählen. Unberechnet = Karte eines Kontos, das nicht
        zahlt (EXEMPT); nur das zählt gegen den Tagesdeckel. Zahlende Konten bucht bill()."""
        def fn(st: dict) -> dict:
            day = _today(now)
            if st.get("day") != day:
                st = {**st, "day": day, "day_cost_usd": 0.0, "day_unbilled_usd": 0.0}
            last = st.get("last_tick")
            pods = st.get("pods") or {}
            if st["state"] in RUNNING and last and pods:
                price = sum(float((st.get("prices") or {}).get(r) or 0) for r in pods)
                usd = price * max(0.0, now - float(last)) / 3600.0
                st["day_cost_usd"] = round(float(st.get("day_cost_usd") or 0) + usd, 6)
                if st.get("billing") != WALLET:
                    st["day_unbilled_usd"] = round(float(st.get("day_unbilled_usd") or 0) + usd, 6)
            st["last_tick"] = now
            return st
        return _update(fn)

    async def tick(self) -> dict:
        """Ein Watcher-Schritt: Kosten buchen, Bereitschaft prüfen, Sicherheitsnetz, Waisen löschen."""
        now = self.clock()
        active, last_seen = await asyncio.to_thread(use_state, now)
        st = await asyncio.to_thread(self._book, now, active)
        state = st["state"]
        if state in (STARTING, READY) and not await asyncio.to_thread(self.bill):
            await self.stop("guthaben_leer")
        elif state == STOPPING:
            await self.stop(st.get("reason") or "nachholen", final=st.get("final") or OFF)
        elif state in (STARTING, READY):
            started = float(st.get("started_at") or now)
            if now - started > max_h() * 3600:
                await self.stop("hoechstlaufzeit")
            elif st.get("billing") != WALLET and self.cap_left(st) <= 0:
                await self.stop("tagesdeckel")
            elif state == STARTING:
                await self._check_ready(st, now, started)
            elif not active and now - max(float(st.get("ready_at") or started), last_seen) > idle_min() * 60:
                await self.stop("leerlauf")
            else:
                await self._ensure_own_voices(st)
        if api_key() and now - self._last_sweep >= SWEEP_S:
            self._last_sweep = now
            async with self._lock:   # nie während start() anlegt (frischer Pod stünde noch nicht im Zustand)
                await self.sweep()
        return self.status()

    async def _check_ready(self, st: dict, now: float, started: float) -> None:
        key = api_key()
        pods = st.get("pods") or {}
        if not key or not pods.get("llm") or not pods.get("voice"):
            return
        parts = {"llm": await self._healthy(proxy_url(pods["llm"], LLM_PORT), derive_key(key)),
                 "voice": await self._healthy(proxy_url(pods["voice"], int(st.get("gw_port") or eco_port())),
                                              derive_gateway_key(key))}
        if all(parts.values()):
            parts["own_voices"] = await self._upload_own_voices(
                proxy_url(pods["voice"], int(st.get("gw_port") or eco_port())), derive_gateway_key(key),
                st.get("account_id"))
            _patch(state=READY, ready_at=now, parts=parts)
            log.info("[power-gpu] bereit nach s=%d", int(now - started))
        elif now - started > START_TIMEOUT_S:
            await self.stop("start_timeout", final=ERROR)
        else:
            _patch(parts=parts)

    async def sweep(self) -> int:
        """Eigene Waisen (Präfix vh-power-, nicht im Zustand) löschen, z. B. nach Absturz beim Anlegen."""
        try:
            status, data = await self.http.request("GET", f"{REST}/pods", headers=self._auth())
        except Exception as e:  # noqa: BLE001
            log.warning("[power-gpu] liste fehler=%s", type(e).__name__)
            return 0
        if status != 200 or not isinstance(data, list):
            return 0
        own = set((load_state().get("pods") or {}).values())
        n = 0
        for p in data:
            pid, name = (p or {}).get("id"), str((p or {}).get("name") or "")
            if isinstance(pid, str) and name.startswith(POD_PREFIX) and pid not in own and await self._delete(pid):
                n += 1
                log.warning("[power-gpu] waise gelöscht id=%s", pid)
        return n


# ----- Prozess-Instanz und Watcher (nur HTTP-Prozess) --------------------------------------------
_P: dict[str, Any] = {"provider": None, "task": None}


def provider() -> Provider:
    if _P["provider"] is None:
        _P["provider"] = Provider()
    return _P["provider"]


def set_provider(p: Provider | None) -> None:
    """Tests: Fake-Anbieter einsetzen."""
    _P["provider"] = p


async def watch_forever(p: Provider, tick_s: float = TICK_S) -> None:
    while True:
        try:
            await p.tick()
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            log.warning("[power-gpu] watcher fehler=%s", type(e).__name__)
        await asyncio.sleep(tick_s)


def ensure_watcher(p: Provider | None = None) -> None:
    t = _P.get("task")
    if t is not None and not t.done():
        return
    with contextlib.suppress(RuntimeError):
        _P["task"] = asyncio.get_running_loop().create_task(watch_forever(p or provider()))


async def start_watcher() -> None:
    """lifespan/on_startup: Watcher läuft auch nach Neustart aus dem gespeicherten Zustand weiter."""
    if enabled():
        ensure_watcher()
        log.info("[power-gpu] watcher an")
