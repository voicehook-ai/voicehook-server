"""GPU-Lebenszyklus für die eigene Stimme (selfhost_tts.py): startet die GPU bei Bedarf, fährt
sie im Leerlauf herunter und hält einen harten Kostendeckel je UTC-Tag.

Aktiv nur mit VOICEHOOK_RUNPOD_API_KEY UND VOICEHOOK_SELFHOST_TTS_KEY. Fehlt einer: aus, die
eigenen Stimmen gibt es dann nur mit fester VOICEHOOK_SELFHOST_TTS_URL (Handbetrieb, wie #628),
sonst gar nicht; Google Chirp3-HD spricht wie bisher.

Ablauf (ein GPU-Server für alle Calls, nie einer je Call):
- Worker (Deltas Session-TTS, selfhost_tts.RoutedTTS) melden Bedarf: touch(room) beim Wählen
  einer eigenen Stimme und danach jede KEEPALIVE_S, release(room) beim Abwählen/Call-Ende.
- Der HTTP-Dienst (ein Prozess, voicehook-http) läuft `loop()`: alle TICK_S ein `tick()`.
  Bedarf und kein Server -> starten (Serverless bevorzugt, wenn ein Endpunkt konfiguriert ist,
  sonst On-Demand-Pod; Regionen EU, Ausweich-Regionen per Env). Bis /health 200 sagt, spricht
  Google (gleiches Geschlecht), danach schalten die Worker ab dem nächsten Satz selbst um.
  Kein Bedarf seit IDLE_MIN Minuten -> Server aus (Pod wird gelöscht, Serverless auf 0).
- Deckel: GPU-Stunden und USD je UTC-Tag (VOICEHOOK_SELFHOST_GPU_MAX_H_DAY,
  VOICEHOOK_SELFHOST_GPU_MAX_USD_DAY). Erreicht -> sofort aus, bis Tagesende kein Neustart.
  Gezählt wird konservativ: jede Sekunde, in der ein Server läuft, auch wenn der HTTP-Dienst
  zwischendurch weg war (Abstand seit dem letzten Tick).
- Zustand (Server-ID, URL, Stundenpreis, Tageszähler, Bedarf) in
  $VOICEHOOK_STATE_DIR/selfhost-gpu.json mit Dateisperre (wie budget.py): überlebt jeden
  Neustart. Beim ersten Tick nach dem Start werden verwaiste Pods (Name beginnt mit POD_PREFIX,
  aber nicht der gemerkte) gelöscht.

Kosten (selfhost_cost.py): der Stundenpreis des gestarteten Servers (Pod: costPerHr aus der
RunPod-API, bei jeder Statusabfrage nachgezogen) ist der Preis, den die Calls anteilig buchen.
Server-Zeit ohne Call mit aktiver eigener Stimme (Kaltstart bis /health 200, Leerlauf bis zum
Stop) bucht der Tick als eigenen Posten "GPU Leerlauf/Kaltstart" (Tabelle
selfhost_gpu_overhead): unsere Kosten, kein Kundenpreis, keinem Call zugeordnet. Calls plus
dieser Posten = RunPod-Rechnung.

Die beiden Grenzen hier sind Kostenschutz, kein Komfort-Limit: IDLE_MIN beendet einen Server,
den kein Call mehr braucht (sonst läuft er bis zum Tagesdeckel weiter), der Tagesdeckel fängt
einen hängenden Bedarf oder einen nicht stoppbaren Server ab. Beide per Env einstellbar.

Logs nur Metadaten ([selfhost-gpu] Start/Stop/Grund/Kosten, [tts-backend] Kaltstart), nie
Inhalte, nie Schlüssel.
"""

from __future__ import annotations

import asyncio
import calendar
import contextlib
import fcntl
import json
import logging
import math
import os
import secrets
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

log = logging.getLogger("voicehook.selfhost_gpu")

ENV_RUNPOD_KEY = "VOICEHOOK_RUNPOD_API_KEY"
ENV_TTS_KEY = "VOICEHOOK_SELFHOST_TTS_KEY"
ENV_ENDPOINT = "VOICEHOOK_RUNPOD_ENDPOINT_ID"          # Serverless-Endpunkt (LB), optional
ENV_SERVERLESS_USD_H = "VOICEHOOK_RUNPOD_SERVERLESS_USD_H"
ENV_SERVERLESS_WAIT_S = "VOICEHOOK_RUNPOD_SERVERLESS_WAIT_S"
ENV_GPU_TYPES = "VOICEHOOK_RUNPOD_GPU_TYPES"
ENV_DATACENTERS = "VOICEHOOK_RUNPOD_DATACENTERS"
ENV_FALLBACK_DCS = "VOICEHOOK_RUNPOD_FALLBACK_DATACENTERS"
ENV_CUDA = "VOICEHOOK_RUNPOD_CUDA"
ENV_IMAGE = "VOICEHOOK_SELFHOST_TTS_IMAGE"
ENV_MODEL = "VOICEHOOK_SELFHOST_TTS_MODEL"
ENV_IDLE_MIN = "VOICEHOOK_SELFHOST_GPU_IDLE_MIN"
ENV_MAX_H = "VOICEHOOK_SELFHOST_GPU_MAX_H_DAY"
ENV_MAX_USD = "VOICEHOOK_SELFHOST_GPU_MAX_USD_DAY"

DEFAULT_GPU_TYPES = "NVIDIA GeForce RTX 4090,NVIDIA RTX A6000,NVIDIA L4,NVIDIA GeForce RTX 5090"
DEFAULT_DATACENTERS = "EU-RO-1,EU-SE-1,EU-CZ-1,EU-NL-1,EU-FR-1,EUR-IS-1,EUR-IS-2,EUR-IS-3,EUR-NO-1"
DEFAULT_CUDA = "13.0"   # vllm-omni v0.30.0 braucht CUDA 13 (Selfhost-Test 22.10.)
DEFAULT_IMAGE = "vllm/vllm-omni:v0.30.0-x86_64"
# Ausweich-Image ohne CUDA-13-Pflicht (Live 28.10.: kein einziger RunPod-Host mit CUDA 13 frei, jede
# Anlage "no instances currently available"; der Qwen-Pod vom 22.10. lief mit v0.18.0).
ENV_IMAGE_FALLBACK = "VOICEHOOK_SELFHOST_TTS_IMAGE_FALLBACK"
ENV_QWEN_SWITCH = "VOICEHOOK_QWEN_TTS"   # "off" = Qwen ganz aus (Produktentscheidung 28.10.: verzerrt)
DEFAULT_IMAGE_FALLBACK = "vllm/vllm-omni:v0.18.0"
DEFAULT_MODEL = "Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice"
DEFAULT_IDLE_MIN = 10.0
DEFAULT_MAX_H = 4.0
DEFAULT_MAX_USD = 5.0
DEFAULT_SERVERLESS_USD_H = 1.5     # konservativ, Abrechnung echt nach Sekunden bei RunPod
DEFAULT_SERVERLESS_WAIT_S = 360.0  # so lange darf Serverless kalt sein, dann Pod (auto)
POD_PREFIX = "voicehook-tts"
POD_PORT = 8091
TICK_S = 10.0
KEEPALIVE_S = 60.0
START_BACKOFF_S = 60.0
READY_TIMEOUT_S = 900.0  # 15 Min ohne /health 200: Server weg, neu versuchen


def _f(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "").strip() or default)
    except ValueError:
        return 0.0 if name in (ENV_MAX_H, ENV_MAX_USD) else default  # kaputter Deckel: zu


def _list(name: str, default: str) -> list[str]:
    raw = os.environ.get(name)
    raw = default if raw is None else raw
    return [x.strip() for x in raw.split(",") if x.strip()]


def qwen_switched_off() -> bool:
    return os.environ.get(ENV_QWEN_SWITCH, "").strip().lower() in ("off", "-", "none", "0")


def enabled() -> bool:
    """Automatik an: RunPod-Key UND TTS-Key gesetzt und Qwen nicht abgeschaltet."""
    if qwen_switched_off():
        return False
    return bool(os.environ.get(ENV_RUNPOD_KEY, "").strip() and os.environ.get(ENV_TTS_KEY, "").strip())


def idle_s() -> float:
    return _f(ENV_IDLE_MIN, DEFAULT_IDLE_MIN) * 60.0


def max_gpu_s() -> float:
    return _f(ENV_MAX_H, DEFAULT_MAX_H) * 3600.0


def max_usd() -> float:
    return _f(ENV_MAX_USD, DEFAULT_MAX_USD)


def day_key(now: float) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(now))


# ----- Zustand (Datei mit Sperre) -----------------------------------------------------------
def state_path() -> Path:
    return Path(os.environ.get("VOICEHOOK_STATE_DIR", "/opt/voicehook/state")) / "selfhost-gpu.json"


def _empty() -> dict:
    return {"server": None, "demand": {}, "last_active": 0.0, "day": "", "gpu_s": 0.0, "usd": 0.0,
            "last_tick": 0.0, "capped_day": "", "next_start": 0.0}


@contextlib.contextmanager
def _locked(path: Path | None = None):  # noqa: ANN202
    """Zustand lesen und am Ende atomar zurückschreiben (exklusive Sperre)."""
    path = path or state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    with os.fdopen(fd, "r+") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        fh.seek(0)
        raw = fh.read()
        st = _empty()
        if raw.strip():
            try:
                st.update(json.loads(raw))
            except ValueError:
                log.error("[selfhost-gpu] state unreadable, starting empty")
        yield st
        fh.seek(0)
        fh.truncate()
        fh.write(json.dumps(st))
        fh.flush()


def read_state(path: Path | None = None) -> dict:
    path = path or state_path()
    try:
        st = _empty()
        st.update(json.loads(path.read_text() or "{}"))
        return st
    except (OSError, ValueError):
        return _empty()


# ----- Worker-Seite -------------------------------------------------------------------------
def touch(room: str, now: float | None = None, path: Path | None = None) -> None:
    """Bedarf melden (Raum nutzt gerade eine eigene Stimme). Wirft nie."""
    if not enabled():
        return
    _touch(room, now, path)


def _touch(room: str, now: float | None, path: Path | None) -> None:
    now = time.time() if now is None else now
    try:
        with _locked(path) as st:
            st["demand"][room or "?"] = now
            st["last_active"] = max(float(st.get("last_active") or 0.0), now)
    except OSError as e:
        log.warning("[selfhost-gpu] touch failed: %s", type(e).__name__)


def release(room: str, path: Path | None = None) -> None:
    """Raum braucht die eigene Stimme nicht mehr (Leerlauf zählt ab dem letzten Bedarf)."""
    if not enabled():
        return
    _release(room, path)


def _release(room: str, path: Path | None) -> None:
    try:
        with _locked(path) as st:
            st["demand"].pop(room or "?", None)
    except OSError as e:
        log.warning("[selfhost-gpu] release failed: %s", type(e).__name__)


_URL_CACHE: dict[str, Any] = {"at": 0.0, "url": None, "server": None}
URL_CACHE_S = 3.0


def current_server(path: Path | None = None) -> dict | None:
    """Gemerkter GPU-Server ({id, url, usd_h, kind, ...}) oder None. Kurz gecacht."""
    now = time.monotonic()
    if path is None and now - _URL_CACHE["at"] < URL_CACHE_S:
        return _URL_CACHE.get("server")
    srv = read_state(path).get("server") or None
    srv = srv if isinstance(srv, dict) else None
    if path is None:
        _URL_CACHE.update(at=now, url=srv.get("url") if srv else None, server=srv)
    return srv


def current_url(path: Path | None = None) -> str | None:
    """URL des laufenden GPU-Servers (ohne /v1) oder None. Kurz gecacht."""
    srv = current_server(path)
    return srv.get("url") if srv else None


def current_usd_h(path: Path | None = None) -> float:
    """Stundenpreis des laufenden GPU-Servers (Pod: costPerHr aus der RunPod-API), 0 = keiner
    oder unbekannt. selfhost_cost.rate_usd_per_h nimmt dann die Env."""
    srv = current_server(path)
    try:
        v = float((srv or {}).get("usd_h") or 0.0)
    except (TypeError, ValueError):
        return 0.0
    return v if math.isfinite(v) and v > 0 else 0.0


# ----- Anbieter-Schnittstelle ---------------------------------------------------------------
class Backend(Protocol):
    """Ein GPU-Server hinter einer Schnittstelle (Pod oder Serverless)."""

    kind: str

    async def start(self) -> dict: ...                       # {id, url, usd_h}
    async def alive(self, server: dict) -> bool: ...         # existiert er noch?
    async def stop(self, server: dict) -> None: ...
    async def orphans(self, keep_id: str | None) -> list[str]: ...  # eigene, nicht gemerkte


class RunPodAPI:
    """Schlanker REST-Client (https://rest.runpod.io/v1). Key nur im Header, nie im Log."""

    BASE = "https://rest.runpod.io/v1"

    def __init__(self, key: str, base: str | None = None, timeout: float = 20.0) -> None:
        self._key, self.base, self.timeout = key, (base or self.BASE).rstrip("/"), timeout

    async def call(self, method: str, path: str, body: dict | None = None) -> tuple[int, Any]:
        import aiohttp

        async with aiohttp.ClientSession() as http, http.request(
                method, f"{self.base}{path}", json=body,
                headers={"Authorization": f"Bearer {self._key}"},
                timeout=aiohttp.ClientTimeout(total=self.timeout)) as r:
            txt = await r.text()
            try:
                data = json.loads(txt) if txt.strip() else None
            except ValueError:
                data = None
            return r.status, data


class ApiError(RuntimeError):
    pass


def _start_cmd(model: str) -> str:
    return f"exec vllm serve {model} --omni --host 0.0.0.0 --port {POD_PORT} --trust-remote-code"


class PodBackend:
    """On-Demand-Pod (Secure Cloud, nicht unterbrechbar). Stop = löschen (kein Volume, der
    Kaltstart lädt ohnehin Image und Modell neu; ein gestoppter Pod kostet weiter Platte)."""

    kind = "pod"

    def __init__(self, api: RunPodAPI, tts_key: str) -> None:
        self.api, self._tts_key = api, tts_key

    def body(self, dcs: list[str], fallback: bool = False) -> dict:
        cuda = [] if fallback else _list(ENV_CUDA, DEFAULT_CUDA)
        return {"name": f"{POD_PREFIX}-{secrets.token_hex(3)}", "cloudType": "SECURE",
                "computeType": "GPU", "gpuTypeIds": _list(ENV_GPU_TYPES, DEFAULT_GPU_TYPES),
                "gpuCount": 1, "dataCenterIds": dcs, "interruptible": False,
                "imageName": (os.environ.get(ENV_IMAGE_FALLBACK, "").strip() or DEFAULT_IMAGE_FALLBACK) if fallback
                else (os.environ.get(ENV_IMAGE, "").strip() or DEFAULT_IMAGE),
                **({"allowedCudaVersions": cuda} if cuda else {}),
                "containerDiskInGb": 60, "volumeInGb": 0, "ports": [f"{POD_PORT}/http"],
                "env": {"VLLM_API_KEY": self._tts_key},
                "dockerEntrypoint": ["bash", "-c"],
                "dockerStartCmd": [_start_cmd(os.environ.get(ENV_MODEL, "").strip() or DEFAULT_MODEL)]}

    async def start(self) -> dict:
        regions = [_list(ENV_DATACENTERS, DEFAULT_DATACENTERS)]
        fb = _list(ENV_FALLBACK_DCS, "")
        if fb:
            regions.append(fb)
        last = ""
        # zuerst das neue Image (CUDA 13), sonst dasselbe mit dem Ausweich-Image ohne CUDA-Pflicht
        tries = [(dcs, False) for dcs in regions] + [(dcs, True) for dcs in regions]
        for dcs, fallback in tries:
            status, d = await self.api.call("POST", "/pods", self.body(dcs, fallback))
            if status in (200, 201) and isinstance(d, dict) and d.get("id"):
                pid = str(d["id"])
                if fallback:
                    log.warning("[selfhost-gpu] pod mit Ausweich-Image (kein CUDA-13-Host frei)")
                return {"id": pid, "url": f"https://{pid}-{POD_PORT}.proxy.runpod.net",
                        "usd_h": float(d.get("costPerHr") or d.get("adjustedCostPerHr") or 0.0),
                        "region": "eu" if dcs is regions[0] else "fallback",
                        "image": "fallback" if fallback else "main"}
            last = f"status {status}"
            log.warning("[selfhost-gpu] pod start failed (%s) regions=%s", last,
                        "eu" if dcs is regions[0] else "fallback")
        raise ApiError(last or "no capacity")

    async def alive(self, server: dict) -> bool:
        status, d = await self.api.call("GET", f"/pods/{server['id']}")
        if status == 404:
            return False
        if status != 200 or not isinstance(d, dict):
            return True  # API-Fehler: lieber weiter zählen als vergessen
        # Preis nachziehen: die Anlage-Antwort kann costPerHr noch ohne Wert liefern.
        with contextlib.suppress(TypeError, ValueError):
            usd_h = float(d.get("costPerHr") or d.get("adjustedCostPerHr") or 0.0)
            if usd_h > 0:
                server["usd_h"] = usd_h
        return str(d.get("desiredStatus") or "").upper() not in ("TERMINATED", "EXITED")

    async def stop(self, server: dict) -> None:
        status, _ = await self.api.call("DELETE", f"/pods/{server['id']}")
        if status not in (200, 202, 204, 404):
            raise ApiError(f"status {status}")

    async def orphans(self, keep_id: str | None) -> list[str]:
        status, d = await self.api.call("GET", "/pods")
        if status != 200 or not isinstance(d, list):
            return []
        return [str(p["id"]) for p in d if isinstance(p, dict) and p.get("id")
                and str(p.get("name") or "").startswith(POD_PREFIX) and str(p["id"]) != keep_id]


class ServerlessBackend:
    """Vorhandener Serverless-Endpunkt (Load-Balancer-Typ, Image wie beim Pod, von Hand
    angelegt): Start = workersMin 1, Stop = workersMin 0. RunPod fährt den Worker hoch."""

    kind = "serverless"

    def __init__(self, api: RunPodAPI, endpoint_id: str, usd_h_env: str = ENV_SERVERLESS_USD_H) -> None:
        self.api, self.endpoint_id, self.usd_h_env = api, endpoint_id, usd_h_env

    async def _workers(self, n: int) -> None:
        status, _ = await self.api.call("PATCH", f"/endpoints/{self.endpoint_id}", {"workersMin": n})
        if status not in (200, 201, 204):
            raise ApiError(f"status {status}")

    async def start(self) -> dict:
        await self._workers(1)
        return {"id": self.endpoint_id, "url": f"https://{self.endpoint_id}.api.runpod.ai",
                "usd_h": _f(self.usd_h_env, DEFAULT_SERVERLESS_USD_H), "region": "eu"}

    async def alive(self, server: dict) -> bool:
        return True

    async def stop(self, server: dict) -> None:
        await self._workers(0)

    async def orphans(self, keep_id: str | None) -> list[str]:
        return []


# ----- Steuerung (HTTP-Dienst) --------------------------------------------------------------
Probe = Callable[[str], Any]  # async (url) -> bool: /health 200?


async def probe_health(url: str, key: str | None = None) -> bool:
    import aiohttp

    key = os.environ.get(ENV_TTS_KEY, "").strip() if key is None else key
    try:
        async with aiohttp.ClientSession() as http, http.get(
                f"{url}/health", headers={"Authorization": f"Bearer {key}"},
                timeout=aiohttp.ClientTimeout(total=3.0)) as r:
            return r.status == 200
    except Exception:  # noqa: BLE001
        return False


class Controller:
    """Ein Tick = Zustand lesen, Kosten zählen, Deckel/Leerlauf prüfen, starten/stoppen."""

    def __init__(self, backends: list[Any], probe: Probe = probe_health, *,
                 path: Path | None = None, clock: Callable[[], float] = time.time,
                 active_calls: Callable[[float], int] | None = None,
                 book_overhead: Callable[..., None] | None = None) -> None:
        self.backends = {b.kind: b for b in backends}
        self.order = [b.kind for b in backends]  # bevorzugt zuerst
        self.probe, self.path, self.clock = probe, path, clock
        self._cleaned = False
        self._seen_tick = False   # erster Tick dieses Prozesses: Lücke davor nicht zählen
        # GPU Leerlauf/Kaltstart (selfhost_cost.py): Server-Zeit ohne aktiven Call
        self._active_calls, self._book_overhead = active_calls, book_overhead

    async def _overhead(self, srv: dict, day: str, dt: float, now: float) -> None:
        """Server-Zeit dieses Ticks ohne Call mit aktiver eigener Stimme als eigener Posten
        "GPU Leerlauf/Kaltstart" (unsere Kosten, kein Kundenpreis, kein Call). Wirft nie."""
        from . import selfhost_cost

        count = self._active_calls or selfhost_cost.active_calls
        book = self._book_overhead or selfhost_cost.book_overhead
        try:
            if await asyncio.to_thread(count, now) > 0:
                return  # die Calls tragen diese Zeit anteilig (SelfhostClock)
            phase = "idle" if srv.get("ready_at") else "cold"
            await asyncio.to_thread(book, day=day, server_id=str(srv.get("id") or "?"),
                                    kind=str(srv.get("kind") or "?"), phase=phase, seconds=dt,
                                    usd_h=float(srv.get("usd_h") or 0.0))
        except Exception as e:  # noqa: BLE001
            log.warning("[selfhost-gpu] overhead booking failed: %s", type(e).__name__)

    def _backend(self, kind: str) -> Any:
        return self.backends.get(kind) or self.backends[self.order[-1]]

    async def tick(self) -> dict:
        now = self.clock()
        with _locked(self.path) as st:
            snap = json.loads(json.dumps(st))
        actions = await self._decide(snap, now)
        with _locked(self.path) as st:
            # Bedarf kann sich zwischendurch geändert haben: nur unsere Felder zurückschreiben.
            for k in ("server", "day", "gpu_s", "usd", "last_tick", "capped_day", "next_start"):
                st[k] = snap.get(k)
            for k in ("start_failed_at", "last_cold_s"):
                if k in snap:
                    st[k] = snap[k]
                else:
                    st.pop(k, None)
            if snap.get("skip_kind"):
                st["skip_kind"] = snap["skip_kind"]
            else:
                st.pop("skip_kind", None)
            st["demand"] = {r: t for r, t in st["demand"].items() if now - float(t) < idle_s()}
        return actions

    async def _decide(self, st: dict, now: float) -> dict:  # noqa: C901, PLR0912
        out: dict = {}
        day = day_key(now)
        srv = st.get("server")
        # Lief diese Steuerung vorher nicht (Neustart, Schalter aus), ist die Zeit seit dem
        # letzten Tick nicht beobachtet: nicht als GPU-Zeit zählen (Bug 29.10.: 17 h Lücke von
        # gestern landeten im Tageszähler, Deckel sprang, die eigene Stimme war den ganzen Tag gesperrt).
        first, self._seen_tick = not self._seen_tick, True
        if first and st.get("last_tick"):
            st["last_tick"] = now
        # Mehr GPU-Sekunden als der Tag bisher hat, ist unmöglich (ein Server je Profil):
        # alter Fehlzähler, Tag neu zählen statt den Deckel weiter zu halten.
        since_midnight = now - calendar.timegm(time.strptime(day, "%Y-%m-%d"))
        if st.get("day") == day and float(st.get("gpu_s") or 0.0) > since_midnight + 1.0:
            log.warning("[selfhost-gpu] Tageszähler unmöglich (gpu_s=%.0f > %.0f s seit Mitternacht), neu",
                        float(st.get("gpu_s") or 0.0), since_midnight)
            st["gpu_s"], st["usd"] = 0.0, 0.0
            if st.get("capped_day") == day:
                st.pop("capped_day", None)
        # Kosten zählen (seit letztem Tick, auch über einen Tageswechsel konservativ).
        if srv and st.get("last_tick"):
            dt = max(0.0, now - float(st["last_tick"]))
            if st.get("day") != day:
                st["day"], st["gpu_s"], st["usd"] = day, 0.0, 0.0
            st["gpu_s"] = float(st.get("gpu_s") or 0.0) + dt
            st["usd"] = float(st.get("usd") or 0.0) + dt / 3600.0 * float(srv.get("usd_h") or 0.0)
            if dt > 0:
                await self._overhead(srv, day, dt, now)
        elif st.get("day") != day:
            st["day"], st["gpu_s"], st["usd"] = day, 0.0, 0.0
        st["last_tick"] = now

        # Verwaiste Pods einmal nach dem Start aufräumen.
        if not self._cleaned:
            self._cleaned = True
            for b in self.backends.values():
                keep = srv["id"] if srv and srv.get("kind") == b.kind else None
                try:
                    for oid in await b.orphans(keep):
                        await b.stop({"id": oid})
                        log.warning("[selfhost-gpu] orphan removed kind=%s", b.kind)
                        out.setdefault("orphans", []).append(oid)
                except Exception as e:  # noqa: BLE001
                    log.warning("[selfhost-gpu] orphan scan failed: %s", type(e).__name__)

        active = any(now - float(t) < idle_s() for t in (st.get("demand") or {}).values())
        capped = st.get("capped_day") == day or (
            float(st["gpu_s"]) >= max_gpu_s() or float(st["usd"]) >= max_usd())

        if srv:
            reason = None
            if capped:
                reason = "cap"
                st["capped_day"] = day
            elif not active and now - float(st.get("last_active") or 0.0) >= idle_s():
                reason = "idle"
            elif not srv.get("ready_at") and now - float(srv.get("started_at") or now) > self._ready_limit(srv):
                reason = "not_ready"
            if reason is None:
                try:
                    if not await self._backend(srv["kind"]).alive(srv):
                        log.warning("[selfhost-gpu] server gone kind=%s", srv["kind"])
                        st["server"], out["gone"] = None, True
                        srv = None
                except Exception as e:  # noqa: BLE001
                    log.warning("[selfhost-gpu] status check failed: %s", type(e).__name__)
            if reason is not None:
                await self._stop(st, reason, out)
                srv = None
            elif srv and not srv.get("ready_at") and await self.probe(srv["url"]):
                srv["ready_at"] = now
                cold = now - float(srv.get("started_at") or now)
                st["last_cold_s"] = round(cold, 1)   # Seite: "ca. X Min" beim nächsten Start
                log.info("[tts-backend] gpu ready kind=%s cold_start_s=%.0f usd_h=%.2f",
                         srv["kind"], cold, float(srv.get("usd_h") or 0.0))
                out["ready"] = round(cold, 1)
        if srv is None and active and not capped and now >= float(st.get("next_start") or 0.0):
            await self._start(st, now, out)
        out["capped"] = capped
        return out

    def _ready_limit(self, srv: dict) -> float:
        if srv.get("kind") == "serverless" and len(self.order) > 1:
            return _f(ENV_SERVERLESS_WAIT_S, DEFAULT_SERVERLESS_WAIT_S)
        return READY_TIMEOUT_S

    async def _start(self, st: dict, now: float, out: dict) -> None:
        skip = st.pop("skip_kind", None)
        for kind in self.order:
            if kind == skip and len(self.order) > 1:
                continue
            try:
                srv = await self.backends[kind].start()
            except Exception as e:  # noqa: BLE001
                log.warning("[selfhost-gpu] start failed kind=%s: %s %s", kind, type(e).__name__,
                            str(e)[:100] if isinstance(e, ApiError) else "")
                st["start_failed_at"] = now   # Seite: "konnte nicht starten" statt ewig "fährt hoch"
                continue
            srv.update(kind=kind, started_at=now, ready_at=None)
            st["server"] = srv
            st.pop("start_failed_at", None)
            log.info("[selfhost-gpu] start kind=%s region=%s usd_h=%.2f", kind, srv.get("region"),
                     float(srv.get("usd_h") or 0.0))
            out["started"] = kind
            return
        st["next_start"] = now + START_BACKOFF_S
        out["start_failed"] = True

    async def _stop(self, st: dict, reason: str, out: dict) -> None:
        srv = st["server"]
        try:
            await self._backend(srv["kind"]).stop(srv)
        except Exception as e:  # noqa: BLE001
            # Server bleibt gemerkt: der nächste Tick versucht es wieder (und zählt weiter).
            log.error("[selfhost-gpu] stop failed kind=%s reason=%s: %s", srv["kind"], reason,
                      type(e).__name__)
            out["stop_failed"] = reason
            return
        log.info("[selfhost-gpu] stop kind=%s reason=%s day_gpu_h=%.2f day_usd=%.2f",
                 srv["kind"], reason, float(st["gpu_s"]) / 3600.0, float(st["usd"]))
        if reason == "not_ready" and srv["kind"] == "serverless":
            st["skip_kind"] = "serverless"  # Serverless kalt geblieben: nächster Start als Pod
        st["server"] = None
        out["stopped"] = reason


def build_controller() -> Controller | None:
    """Aus der Env; None, wenn die Automatik aus ist."""
    if not enabled():
        return None
    api = RunPodAPI(os.environ[ENV_RUNPOD_KEY].strip())
    backends: list[Any] = []
    ep = os.environ.get(ENV_ENDPOINT, "").strip()
    if ep:
        backends.append(ServerlessBackend(api, ep))
    backends.append(PodBackend(api, os.environ[ENV_TTS_KEY].strip()))
    return Controller(backends)


async def loop(controller: Controller | None = None, tick_s: float = TICK_S) -> None:
    """Dauerschleife im HTTP-Dienst; ein Fehler im Tick beendet sie nie."""
    c = controller or build_controller()
    if c is None:
        return
    log.info("[selfhost-gpu] lifecycle on backends=%s idle_min=%.0f max_h=%.1f max_usd=%.2f",
             ",".join(c.order), idle_s() / 60, max_gpu_s() / 3600, max_usd())
    while True:
        try:
            await c.tick()
        except Exception as e:  # noqa: BLE001
            log.error("[selfhost-gpu] tick failed: %s", type(e).__name__)
        await asyncio.sleep(tick_s)
