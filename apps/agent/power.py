"""Power-Modus (Produktentscheidung 05.11.: "Nee, lasst es hier einbinden. Lokale."; "Ich will, dass wir in den Live
Modus den Powermode jetzt einbauen"): die lokale v5-Kette läuft im voicehook.ai-Call.

Schalter VOICEHOOK_POWER=1 (Standard aus). Aus: der Worker hört nicht auf delta.mode, nichts ändert sich.

Im Power-Modus tauscht der Worker die Modelle der LAUFENDEN Session (livekit 1.8.3
Agent.update_options -> AgentActivity._update_models, der nächste Turn nutzt sie; kein neuer Agent,
Verlauf, Werkzeuge und v5-Graph bleiben):
  * Denken: OpenAI-kompatible Chat-API (power_llm.PowerLLM, URL VOICEHOOK_POWER_LLM_URL, Key optional
    VOICEHOOK_POWER_LLM_KEY), livekit llm.FallbackAdapter -> gemini-3.5-flash-lite bei Fehler/Timeout.
  * Hören: Gateway POST /v1/audio/transcriptions (power_stt.GatewaySTT, VAD-segmentiert),
    stt.FallbackAdapter -> Deepgram.
  * Sprechen: Gateway POST /v1/audio/speech (Qwen3-TTS, selfhost_tts.SelfhostTTS), tts.FallbackAdapter
    -> Chirp3-HD. STT/TTS nur, wenn eine Gateway-Adresse da ist (VOICEHOOK_POWER_GATEWAY_URL bzw. Konto),
    sonst bleiben Deepgram und Chirp3 (Teilbetrieb).
Realtime (Gemini Live ohne v5-Kette) lässt sich nicht tauschen: Power geht dort nicht (state fehler).

Datenkanal: Seite -> Worker TOPIC_MODE {"mode": "power"|"live"} (nur Konto-Inhaber), Worker -> Seite
TOPIC_STATE {"mode", "power": {"state", "progress", "eta_s", ...}, "private"} bei jeder Änderung und
beim Beitritt. Bereit: genau EINMAL ANNOUNCE. Fehler: zurück auf live, keine Ansage, state "fehler".

GPU auf Abruf: power_gpu (Knopf "Karte buchen" im Power-Fenster, Zustand in der DB). Ist die Karte des
Konto-Inhabers fertig, nimmt merged_settings deren Adressen/Keys/Stundensatz, private_hosts deren Hosts.
Private Mode: nur Gateways, deren Host in VOICEHOOK_POWER_PRIVATE_HOSTS steht (Standard leer = kein
Power im Private Mode). Abrechnung: CostClock (Gateway-Stundensatz) + gemessene LLM-Kosten, Faktor
billing/pricing.factor("power") (Standard 3). Logs nur Zustände und Gründe, nie Inhalt oder Keys.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Protocol
from urllib.parse import urlparse

log = logging.getLogger("voicehook.power")

ENV_ON = "VOICEHOOK_POWER"
ENV_LLM_URL = "VOICEHOOK_POWER_LLM_URL"
ENV_LLM_KEY = "VOICEHOOK_POWER_LLM_KEY"
ENV_GW_URL = "VOICEHOOK_POWER_GATEWAY_URL"
ENV_GW_KEY = "VOICEHOOK_POWER_GATEWAY_KEY"
ENV_COST = "VOICEHOOK_POWER_COST_USD_PER_H"
ENV_LLM_TIMEOUT = "VOICEHOOK_POWER_LLM_TIMEOUT_S"
ENV_STT_TIMEOUT = "VOICEHOOK_POWER_STT_TIMEOUT_S"
ENV_PRIVATE_HOSTS = "VOICEHOOK_POWER_PRIVATE_HOSTS"
ENV_TTS_VOICE = "VOICEHOOK_POWER_TTS_VOICE"

TOPIC_MODE = "delta.mode"
TOPIC_STATE = "delta.mode_state"
MODE_POWER, MODE_LIVE = "power", "live"
AUS, STARTET, BEREIT, FEHLER = "aus", "startet", "bereit", "fehler"
ANNOUNCE = "Deine eigene Grafikkarte ist bereit, ich wechsle in den Power-Modus."

DEFAULT_LLM_TIMEOUT_S = 6.0
DEFAULT_STT_TIMEOUT_S = 8.0
HEALTH_TIMEOUT_S = 3.0
GPU_START_TIMEOUT_S = 600.0
GPU_POLL_S = 5.0
COST_TICK_S = 30.0
DEFAULT_TTS_VOICE = "aiden"   # Qwen3-TTS, männlich wie Delta (Charon)


_PRIVATE = {"on": False}
# Power mit eigener Spracherkennung (Gateway/Parakeet) aktiv: keine Deepgram-Interims, an denen
# Delta "Satz läuft weiter" erkennt; deshalb länger auf Stille warten (deltastream.min_silence_s).
# Produktentscheidung 05.11.: "der verschluckt immer meine sätze" (v5 wartete nur 0,3 s).
_GW_STT = {"on": False}
ENV_MIN_SILENCE = "VOICEHOOK_POWER_MIN_SILENCE_S"
DEFAULT_MIN_SILENCE_S = 0.8


def set_gateway_stt(on: bool) -> None:
    _GW_STT["on"] = bool(on)


def gateway_stt_active() -> bool:
    return _GW_STT["on"]


def min_silence_s() -> float:
    try:
        v = float(os.environ.get(ENV_MIN_SILENCE, "").strip() or DEFAULT_MIN_SILENCE_S)
    except ValueError:
        return DEFAULT_MIN_SILENCE_S
    return max(0.0, v)


def set_private(on: bool) -> None:
    """Private Mode im Power-Modus aktiv (je Job-Prozess, wie v5mode). Solange an, rufen Neben-Modelle
    (v5-Graph-Pflege, Verlaufs-Zusammenfassung, Bild-Abschrift) keine Cloud auf."""
    _PRIVATE["on"] = bool(on)


def private_active() -> bool:
    return _PRIVATE["on"]


def enabled() -> bool:
    return os.environ.get(ENV_ON, "").strip().lower() in ("1", "true", "on", "yes", "an")


def _env(name: str) -> str:
    return os.environ.get(name, "").strip()


def _env_float(name: str, default: float, *, allow_zero: bool = True) -> float:
    try:
        v = float(_env(name) or default)
    except ValueError:
        return default
    return v if (v > 0 or (allow_zero and v == 0)) else default


def llm_timeout_s() -> float:
    return _env_float(ENV_LLM_TIMEOUT, DEFAULT_LLM_TIMEOUT_S, allow_zero=False)


def stt_timeout_s() -> float:
    return _env_float(ENV_STT_TIMEOUT, DEFAULT_STT_TIMEOUT_S, allow_zero=False)


# Laufzeit-Wahl im Call (delta.mode {"thinking", "voice"}, Produktentscheidung 05.11.): ein Job-Prozess = ein Call.
OPTS: dict[str, Any] = {"thinking": False, "voice": ""}
ENV_MODEL_LABEL = "VOICEHOOK_POWER_MODEL_LABEL"
ENV_MODEL_ID = "VOICEHOOK_POWER_MODEL_ID"


def tts_voice() -> str:
    from . import (
        own_voice,  # noqa: PLC0415
        selfhost_tts,  # noqa: PLC0415
    )

    v = OPTS.get("voice") or ""
    if v and (v in {x.id for x in selfhost_tts.VOICES} or own_voice.known(v)):
        return v
    return _env(ENV_TTS_VOICE) or DEFAULT_TTS_VOICE


def voice_label(v: str | None = None) -> str:
    from . import selfhost_tts  # noqa: PLC0415

    vid = v or tts_voice()
    name = next((x.label for x in selfhost_tts.VOICES if x.id == vid), vid.capitalize())
    return f"{name} · eigene GPU"


def thinking_on() -> bool:
    return bool(OPTS.get("thinking"))


def gpu_card(account_id: str | None = None) -> dict | None:
    """Fertige gebuchte Karte (power_gpu, Zustand in der DB, auch für den Worker-Prozess) oder None."""
    from . import power_gpu  # noqa: PLC0415

    try:
        return power_gpu.current(account_id)
    except Exception:  # noqa: BLE001
        return None


def model_info() -> dict:
    card = gpu_card()
    m = (card or {}).get("model") or {}
    if m.get("id"):
        return {"id": m["id"], "label": m.get("label") or m["id"].split("/")[-1]}
    mid = _env(ENV_MODEL_ID)
    return {"id": mid, "label": _env(ENV_MODEL_LABEL) or (mid.split("/")[-1] if mid else "")}


def private_hosts() -> set[str]:
    """Env-Allowlist plus die Proxy-Hosts der gebuchten Karte (eigene Pods, power_gpu)."""
    hosts = {h.strip().lower() for h in _env(ENV_PRIVATE_HOSTS).split(",") if h.strip()}
    return hosts | {h.lower() for h in (gpu_card() or {}).get("hosts", ())}


@dataclass
class Settings:
    """Was der Power-Modus braucht. Quelle: Konto des Inhabers (account_power), Lücken aus der Env.
    *_guard: Adresse stammt aus dem Konto (fremde Eingabe) -> SSRF-Schutz (power_net) vor und bei jeder
    Verbindung. cost_usd_per_h None = kein Stundensatz bekannt -> Power wird abgelehnt."""
    gateway_url: str = ""
    gateway_key: str = ""
    llm_url: str = ""
    llm_key: str = ""
    private_mode: bool = False
    cost_usd_per_h: float | None = None
    gateway_guard: bool = False
    llm_guard: bool = False
    gpu_card: bool = False   # Werte stammen von der gebuchten Karte (power_gpu)

    @property
    def has_gateway(self) -> bool:
        return bool(self.gateway_url)

    @property
    def has_llm(self) -> bool:
        return bool(self.llm_url)

    def targets(self) -> list[tuple[str, str, bool]]:
        """(url, key, guard) je verschiedener Adresse."""
        out: dict[str, tuple[str, str, bool]] = {}
        for u, k, g in ((self.gateway_url, self.gateway_key, self.gateway_guard),
                        (self.llm_url, self.llm_key, self.llm_guard)):
            if u:
                prev = out.get(u)
                out[u] = (u, k, g or bool(prev and prev[2]))
        return list(out.values())


def env_cost() -> float | None:
    """VOICEHOOK_POWER_COST_USD_PER_H; leer/ungültig/negativ -> None (0 = eigene Hardware, gültig)."""
    raw = _env(ENV_COST)
    if not raw:
        return None
    try:
        v = float(raw)
    except ValueError:
        return None
    return v if v >= 0 else None


def env_settings() -> Settings:
    return Settings(gateway_url=_env(ENV_GW_URL).rstrip("/"), gateway_key=_env(ENV_GW_KEY),
                    llm_url=_env(ENV_LLM_URL).rstrip("/"), llm_key=_env(ENV_LLM_KEY),
                    cost_usd_per_h=env_cost())


def merged_settings(account: dict | None, account_id: str | None = None) -> Settings:
    """Konto-Einstellung (account_power.load: gateway_url, gateway_key, private_mode, cost_usd_per_h)
    vor Env. Hat das Konto ein Gateway, gilt dessen Key; das LLM läuft dann über dasselbe Gateway,
    wenn VOICEHOOK_POWER_LLM_URL leer ist. Stundensatz: Konto, sonst Env, sonst None.
    Hat DIESES Konto (account_id) eine fertige gebuchte Karte (power_gpu), gelten deren Adressen und Keys
    vor Konto und Env (der Klick auf "Karte buchen" ist die ausdrückliche Wahl), Stundensatz 0: die
    Kartenzeit bucht power_gpu selbst ab dem Start."""
    s = env_settings()
    if not account:
        return _with_card(s, account_id)
    gw = str(account.get("gateway_url") or "").rstrip("/")
    if gw:
        s.gateway_url, s.gateway_key, s.gateway_guard = gw, str(account.get("gateway_key") or ""), True
        if not s.llm_url:
            s.llm_url, s.llm_key, s.llm_guard = gw, s.gateway_key, True
    s.private_mode = bool(account.get("private_mode"))
    if account.get("cost_usd_per_h") is not None:
        with contextlib.suppress(TypeError, ValueError):
            v = float(account["cost_usd_per_h"])
            if v >= 0:
                s.cost_usd_per_h = v
    return _with_card(s, account_id)


def _with_card(s: Settings, account_id: str | None) -> Settings:
    card = gpu_card(account_id) if account_id else None
    if card:
        s.gateway_url, s.gateway_key, s.gateway_guard = card["gateway_url"], card["gateway_key"], False
        s.llm_url, s.llm_key, s.llm_guard = card["llm_url"], card["llm_key"], False
        # Stundensatz 0: die Kartenzeit bucht power_gpu.bill() ab dem Start vom Guthaben (keine
        # Doppelbelastung über CostClock im Call)
        s.cost_usd_per_h, s.gpu_card = 0.0, True
    return s


def endpoints(gateway_url: str) -> dict[str, str]:
    """Alle Gateway-Pfade aus EINER Adresse (gateway.py, v5-delta f55814e3)."""
    base = (gateway_url or "").rstrip("/")
    if base.endswith("/v1"):
        base = base[:-3]
    return {"base": base, "health": f"{base}/health", "stt": f"{base}/v1/audio/transcriptions",
            "tts": f"{base}/v1/audio/speech", "chat": f"{base}/v1/chat/completions"}


def host_of(url: str) -> str:
    with contextlib.suppress(ValueError):
        return (urlparse(url).hostname or "").lower()
    return ""


def private_check(s: Settings, hosts: set[str] | None = None) -> str | None:
    """Private Mode: None = erlaubt, sonst Grund. Ohne Allowlist ist Power im Private Mode zu. Im Private
    Mode müssen Denken, Hören und Sprechen lokal laufen (Gateway UND LLM), sonst ginge ein Teil in die Cloud."""
    if not s.private_mode:
        return None
    allow = private_hosts() if hosts is None else hosts
    if not allow:
        return "private_keine_anbieter"
    if not (s.has_gateway and s.has_llm):
        return "private_unvollstaendig"
    for url in (s.gateway_url, s.llm_url):
        if host_of(url) not in allow:
            return "private_host_nicht_erlaubt"
    return None


# ----- GPU auf Abruf (nur Schnittstelle) ----------------------------------------------------
class GpuProvider(Protocol):
    """Abruf-GPU. status() -> {"state": "aus"|"startet"|"bereit"|"fehler", "progress": 0..1, "eta_s"}."""

    async def start(self) -> None: ...
    async def stop(self) -> None: ...
    async def status(self) -> dict: ...


# ----- Gesundheit ------------------------------------------------------------------------------
async def check_health(url: str, key: str = "", *, guard: bool = False, timeout: float = HEALTH_TIMEOUT_S) -> bool:
    """GET {url}/health, 2xx = gesund (Weiterleitung = nicht gesund). Nie werfend."""
    import aiohttp

    from . import power_net

    h = {"Authorization": f"Bearer {key}"} if key else {}
    try:
        async with power_net.session(guard) as http, http.get(
                endpoints(url)["health"], headers=h, timeout=aiohttp.ClientTimeout(total=timeout),
                allow_redirects=False) as r:
            return 200 <= r.status < 300
    except Exception as e:  # noqa: BLE001
        log.info("[power] health fehlgeschlagen host=%s error=%s", host_of(url), type(e).__name__)
        return False


# ----- Satzteile für die eigene Stimme ------------------------------------------------------
CLAUSE_MIN_WORDS = 4      # an , ; : – erst ab so vielen Wörtern schneiden (kein "Ja, ..."-Stummel)
CLAUSE_MAX_WORDS = 14     # ohne Satzzeichen spätestens hier


def split_clauses(text: str) -> list[tuple[str, int, int]]:
    """Text in sprechbare Stücke: Satzende immer, Komma/Semikolon/Doppelpunkt/Gedankenstrich ab
    CLAUSE_MIN_WORDS Wörtern, sonst nach CLAUSE_MAX_WORDS Wörtern. (Stück, Start, Ende) wie livekit."""
    out: list[tuple[str, int, int]] = []
    start, words, i, n = 0, 0, 0, len(text)
    while i < n:
        ch = text[i]
        if ch.isspace() and i > start and not text[i - 1].isspace():
            words += 1
        cut = ch in ".!?" or (ch in ",;:\u2013" and words + 1 >= CLAUSE_MIN_WORDS) \
            or (ch.isspace() and words >= CLAUSE_MAX_WORDS)
        if cut:
            piece = text[start:i + 1].strip()
            if piece:
                out.append((piece, start, i + 1))
            start, words = i + 1, 0
        i += 1
    rest = text[start:].strip()
    if rest:
        out.append((rest, start, n))
    return out


def ClauseTokenizer() -> Any:  # noqa: N802  livekit erst bei Bedarf laden
    from livekit.agents import tokenize

    class _Clause(tokenize.SentenceTokenizer):
        def tokenize(self, text: str, *, language: str | None = None) -> list[str]:
            return [c[0] for c in split_clauses(text)]

        def stream(self, *, language: str | None = None) -> Any:
            from livekit.agents.tokenize.token_stream import BufferedSentenceStream

            return BufferedSentenceStream(tokenizer=split_clauses, min_token_len=8, min_ctx_len=4)

    return _Clause()


# ----- Modelle bauen -------------------------------------------------------------------------
def build_models(s: Settings, *, fallback_llm: Any, fallback_stt: Any, fallback_tts: Any,
                 vad: Any, on_error: Callable[[str], None] | None = None) -> dict[str, Any]:
    """Modelle für Agent.update_options. LLM nur mit llm_url, STT/TTS nur mit Gateway (Teilbetrieb).

    Normal: Rückfall jeweils der Standard (frische Instanzen vom Aufrufer, nicht die der Session: sonst
    zählten ihre Metriken doppelt). Private Mode: KEIN Cloud-Rückfall, die nackten Power-Modelle; ein
    Fehler meldet on_error(teil) (PowerSwitch.runtime_failure), nichts geht still in die Cloud."""
    from . import power_net, selfhost_tts

    out: dict[str, Any] = {}
    private = s.private_mode

    def _watch(part: str, m: Any) -> Any:
        if on_error is not None and private:
            m.on("error", lambda ev: on_error(part) if not getattr(ev, "recoverable", False) else None)
        return m

    if s.has_llm:
        from livekit.agents import llm

        from .power_llm import PowerLLM

        p = _watch("llm", PowerLLM(url=endpoints(s.llm_url)["base"], key=s.llm_key, guard=s.llm_guard))
        out["llm"] = p if private else llm.FallbackAdapter([p, fallback_llm], attempt_timeout=llm_timeout_s(),
                                                           max_retry_per_llm=0)
    if s.has_gateway:
        from livekit.agents import stt, tts

        from .power_stt import GatewaySTT

        gw = endpoints(s.gateway_url)
        g = _watch("stt", GatewaySTT(url=gw["base"], key=s.gateway_key, timeout=stt_timeout_s(),
                                     guard=s.gateway_guard))
        from .power_stt import InterimAdapter

        interim = os.environ.get("VOICEHOOK_POWER_STT_INTERIM", "1").strip().lower() not in ("0", "off", "false", "no")
        out["stt"] = ((InterimAdapter(stt=g, vad=vad) if interim else stt.StreamAdapter(stt=g, vad=vad)) if private else
                      stt.FallbackAdapter([g, fallback_stt], vad=vad, max_retry_per_stt=0))
        voice_full = selfhost_tts.full_name(selfhost_tts.short_name(tts_voice()), "de-DE")
        sh = selfhost_tts.SelfhostTTS(url=gw["base"], key=s.gateway_key, model=selfhost_tts.DEFAULT_MODEL,
                                      voice_full=voice_full)
        guard = s.gateway_guard
        sh.session_factory = lambda: power_net.session(guard)
        sh.follow_redirects = False
        _watch("tts", sh)
        # eigene Stimme spricht je Request einen ganzen Text: am Satzzeichen und schon am Komma schneiden,
        # sonst wartet der erste Ton auf den ganzen (oft langen) ersten Satz (Produktentscheidung 05.11.: "lahm",
        # gemessen llm1->tts 6,1-6,4 s nach einer Suche)
        sh_cut = tts.StreamAdapter(tts=sh, sentence_tokenizer=ClauseTokenizer())
        out["tts"] = sh_cut if private else tts.FallbackAdapter([sh_cut, fallback_tts], max_retry_per_tts=0,
                                                                sample_rate=fallback_tts.sample_rate)
    return out


# ----- Moduswechsel ------------------------------------------------------------------------
@dataclass
class PowerState:
    mode: str = MODE_LIVE
    state: str = AUS
    progress: float = 0.0
    eta_s: int | None = None
    reason: str = ""
    private: bool = False
    parts: dict = field(default_factory=dict)   # {"llm": bool, "stt": bool, "tts": bool}

    def payload(self) -> dict:
        p: dict[str, Any] = {"state": self.state, "progress": round(self.progress, 2), "eta_s": self.eta_s}
        if self.reason:
            p["reason"] = self.reason
        if self.parts:
            p.update(self.parts)
        p.update({"voice": tts_voice(), "voice_label": voice_label(), "thinking": thinking_on(),
                  "model": model_info(), "wait": bool(OPTS.get("wait"))})
        return {"mode": self.mode, "power": p, "private": self.private}


class PowerSwitch:
    """Ein Call, ein Schalter. Alle Abhängigkeiten als Callables (Tests: Fakes, kein Netz).

    Start läuft als eigener Task (GPU-Wartezeit bis GPU_START_TIMEOUT_S). "live" wartet nie darauf: es
    bricht einen laufenden Start ab (danach keine Ansage, nichts bleibt getauscht) und schaltet zurück.
    Im Private Mode fällt zur Laufzeit nichts still in die Cloud: runtime_failure meldet state "fehler"
    (mode bleibt "power", die Power-Modelle bleiben), erst ein "live" der Seite (Zustimmung) schaltet um."""

    def __init__(self, *, settings: Callable[[], Awaitable[Settings]],
                 build: Callable[[Settings], dict], apply: Callable[[dict | None], None],
                 say: Callable[[str], None], publish: Callable[[dict], Awaitable[None] | None],
                 on_mode: Callable[[str, Settings | None], None] = lambda m, s: None,
                 health: Callable[..., Awaitable[bool]] | None = None,
                 url_check: Callable[[str], Awaitable[str | None]] | None = None,
                 provider: GpuProvider | None = None, can_swap: bool = True,
                 clock: Callable[[], float] = time.monotonic,
                 gpu_timeout_s: float = GPU_START_TIMEOUT_S, gpu_poll_s: float = GPU_POLL_S) -> None:
        from . import power_net

        self._settings, self._build, self._apply, self._say = settings, build, apply, say
        self._publish, self._on_mode = publish, on_mode
        self._health = health or check_health
        self._url_check = url_check or power_net.check_url
        self._provider, self._can_swap, self._clock = provider, can_swap, clock
        self._gpu_timeout, self._gpu_poll = gpu_timeout_s, gpu_poll_s
        self.st = PowerState()
        self._lock = asyncio.Lock()
        self._applied = False
        self._start: asyncio.Task | None = None
        self.announced = 0

    def snapshot(self) -> dict:
        return self.st.payload()

    async def _emit(self) -> None:
        with contextlib.suppress(Exception):
            r = self._publish(self.snapshot())
            if asyncio.iscoroutine(r):
                await r

    def _on(self) -> bool:
        return self.st.mode == MODE_POWER and self.st.state == BEREIT

    async def request(self, mode: Any) -> None:
        if mode == MODE_LIVE:
            await self._cancel_start()
            async with self._lock:
                await self._to_live(AUS, "")
            return
        if mode != MODE_POWER:
            return
        if self._start is not None and not self._start.done():
            await self._emit()   # Start läuft schon: nur Stand melden
            return
        async with self._lock:
            if self._on():    # im Lock erneut: nie zweimal tauschen oder ansagen
                await self._emit()
                return
            self._start = asyncio.get_running_loop().create_task(self._to_power())
            task = self._start
        with contextlib.suppress(asyncio.CancelledError):
            await task

    async def set_options(self, opts: dict) -> None:
        """thinking/voice/wait übernehmen; neue Stimme im laufenden Power-Modus sofort tauschen."""
        voice_new = "voice" in opts and opts["voice"] != OPTS.get("voice")
        for k in ("thinking", "voice", "wait"):
            if k in opts:
                OPTS[k] = opts[k]
        if voice_new and self._on():
            async with self._lock:
                try:
                    s = await self._settings()
                    models = self._build(s)
                    if models and "tts" in models:
                        self._apply({"tts": models["tts"]})
                        log.info("[power] stimme=%s", tts_voice())
                except Exception as e:  # noqa: BLE001
                    log.warning("[power] stimme tauschen: %s", type(e).__name__)
        await self._emit()

    async def _cancel_start(self) -> None:
        t = self._start
        if t is not None and not t.done():
            t.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await t
            log.info("[power] start abgebrochen (live)")

    def runtime_failure(self, part: str) -> None:
        """Private Mode: ein Power-Teil fiel im Betrieb aus. Kein Rückfall, keine Ansage; Seite entscheidet."""
        if self.st.mode != MODE_POWER or self.st.state == FEHLER:
            return
        self.st.state, self.st.reason = FEHLER, f"{part}_ausgefallen"
        log.warning("[power] private: %s ausgefallen, kein Cloud-Rückfall, warte auf live", part)
        with contextlib.suppress(RuntimeError):
            asyncio.get_running_loop().create_task(self._emit())

    async def _to_live(self, state: str, reason: str) -> None:
        if self._applied:
            with contextlib.suppress(Exception):
                self._apply(None)
            self._applied = False
        was_power = self.st.mode == MODE_POWER
        self.st.mode, self.st.state, self.st.reason = MODE_LIVE, state, reason
        self.st.progress, self.st.eta_s, self.st.parts = 0.0, None, {}
        if was_power:
            with contextlib.suppress(Exception):
                self._on_mode(MODE_LIVE, None)
        if self._provider is not None and state in (AUS, FEHLER):
            with contextlib.suppress(Exception):
                await self._provider.stop()
        log.info("[power] mode=live state=%s reason=%s", state, reason or "-")
        await self._emit()

    async def _fail(self, reason: str) -> None:
        log.warning("[power] fehler reason=%s (zurück auf live, keine Ansage)", reason)
        await self._to_live(FEHLER, reason)

    async def _to_power(self) -> None:
        try:
            await self._to_power_inner()
        except asyncio.CancelledError:
            # "live" kam dazwischen: nichts darf getauscht bleiben (request("live") stellt danach um)
            if self._applied:
                with contextlib.suppress(Exception):
                    self._apply(None)
                self._applied = False
                with contextlib.suppress(Exception):
                    self._on_mode(MODE_LIVE, None)
            self.st.mode = MODE_LIVE
            raise

    async def _to_power_inner(self) -> None:
        if not self._can_swap:
            await self._fail("realtime")
            return
        self.st.state, self.st.reason, self.st.progress, self.st.eta_s = STARTET, "", 0.0, None
        await self._emit()
        try:
            s = await self._settings()
        except Exception as e:  # noqa: BLE001
            log.warning("[power] einstellung lesen: %s", type(e).__name__)
            await self._fail("einstellung")
            return
        self.st.private = bool(s.private_mode)
        if not s.has_gateway and not s.has_llm:
            await self._fail("keine_adresse")
            return
        if s.cost_usd_per_h is None:
            await self._fail("kein_stundensatz")
            return
        why = private_check(s)
        if why:
            await self._fail(why)
            return
        for url, _key, guard in s.targets():
            if guard and await self._url_check(url):
                await self._fail("adresse_gesperrt")
                return
        if self._provider is not None and not await self._gpu_up():
            return
        for url, key, guard in s.targets():
            if not await self._health(url, key, guard=guard):
                await self._fail("nicht_erreichbar")
                return
        try:
            models = self._build(s)
            if not models:
                raise ValueError("keine Modelle")
            self._apply(models)
            self._applied = True
        except Exception as e:  # noqa: BLE001
            log.warning("[power] umstellen: %s", type(e).__name__)
            await self._fail("umstellen")
            return
        self.st.mode, self.st.state, self.st.progress, self.st.eta_s = MODE_POWER, BEREIT, 1.0, 0
        self.st.parts = {k: k in models for k in ("llm", "stt", "tts")}
        with contextlib.suppress(Exception):
            self._on_mode(MODE_POWER, s)
        log.info("[power] mode=power parts=%s private=%s",
                 ",".join(k for k, v in self.st.parts.items() if v), s.private_mode)
        await self._emit()
        self.announced += 1
        with contextlib.suppress(Exception):
            self._say(ANNOUNCE)

    async def _gpu_up(self) -> bool:
        assert self._provider is not None
        try:
            await self._provider.start()
            deadline = self._clock() + self._gpu_timeout
            while True:
                st = await self._provider.status() or {}
                state = st.get("state")
                if state == BEREIT:
                    return True
                if state == FEHLER:
                    await self._fail("gpu_fehler")
                    return False
                self.st.progress = float(st.get("progress") or 0.0)
                self.st.eta_s = st.get("eta_s")
                await self._emit()
                if self._clock() >= deadline:
                    await self._fail("gpu_timeout")
                    return False
                await asyncio.sleep(self._gpu_poll)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            log.warning("[power] gpu: %s", type(e).__name__)
            await self._fail("gpu_fehler")
            return False


# ----- Abrechnung ------------------------------------------------------------------------------
@dataclass
class PowerGatewayMetrics:
    """Anteil Gateway-Rechenzeit (live.metric_cost_usd bucht usd, Basis power_gateway_s)."""
    usd: float
    seconds: float


class CostClock:
    """Gateway-Kosten je Stunde, solange Power an ist. tick() bucht die Zeit seit dem letzten Tick."""

    def __init__(self, book: Callable[[Any], None], *, clock: Callable[[], float] = time.monotonic,
                 tick_s: float = COST_TICK_S) -> None:
        self._book, self._clock, self._tick_s = book, clock, tick_s
        self.usd_per_h = 0.0
        self._since: float | None = None
        self._task: asyncio.Task | None = None

    @property
    def running(self) -> bool:
        return self._since is not None

    def start(self, usd_per_h: float) -> None:
        self.tick()
        self.usd_per_h = max(0.0, float(usd_per_h or 0.0))
        self._since = self._clock()
        if self._task is None or self._task.done():
            with contextlib.suppress(RuntimeError):
                self._task = asyncio.get_running_loop().create_task(self._run())

    def stop(self) -> None:
        self.tick()
        self._since = None
        if self._task is not None:
            self._task.cancel()
            self._task = None

    def tick(self) -> float:
        if self._since is None:
            return 0.0
        now = self._clock()
        secs, self._since = max(0.0, now - self._since), now
        usd = self.usd_per_h * secs / 3600.0
        if usd > 0:
            with contextlib.suppress(Exception):
                self._book(PowerGatewayMetrics(usd=usd, seconds=secs))
        return usd

    async def _run(self) -> None:
        while self._since is not None:
            await asyncio.sleep(self._tick_s)
            self.tick()


# ----- Worker-Anbindung ----------------------------------------------------------------------
def is_owner(p: Any, account: str | None, is_human: Callable[[Any], bool]) -> bool:
    """Wie kanban_live.owners: nur ein Mensch mit vom Server signiertem vh.owner=1 DIESES Kontos."""
    from . import kanban_account, voiceauth  # noqa: PLC0415

    if p is None or not account or not is_human(p):
        return False
    attrs = dict(getattr(p, "attributes", None) or {})
    return voiceauth.is_owner_attr(attrs) and kanban_account.acct_matches(attrs, account)


def parse_packet(data: bytes) -> dict:
    """delta.mode als dict: mode (power|live), thinking (bool), voice (Qwen-Sprecher), wait (bool).
    Unbekanntes fällt weg; kaputtes Paket -> {}."""
    import json  # noqa: PLC0415

    from . import selfhost_tts  # noqa: PLC0415

    try:
        obj = json.loads(bytes(data).decode("utf-8") or "{}")
    except (ValueError, UnicodeDecodeError, TypeError):
        return {}
    if not isinstance(obj, dict):
        return {}
    out: dict[str, Any] = {}
    if obj.get("mode") in (MODE_POWER, MODE_LIVE):
        out["mode"] = obj["mode"]
    for k in ("thinking", "wait"):
        if isinstance(obj.get(k), bool):
            out[k] = obj[k]
    from . import own_voice  # noqa: PLC0415

    v = obj.get("voice")
    if isinstance(v, str) and (v in {x.id for x in selfhost_tts.VOICES} or own_voice.known(v)):
        out["voice"] = v   # eigene Stimme: Konto-Freigabe prüft der Worker (own_voice.allowed)
    return out


def parse_mode(data: bytes) -> str | None:
    import json  # noqa: PLC0415

    try:
        obj = json.loads(bytes(data).decode("utf-8") or "{}")
    except (ValueError, UnicodeDecodeError, TypeError):
        return None
    m = obj.get("mode") if isinstance(obj, dict) else None
    return m if m in (MODE_POWER, MODE_LIVE) else None


CLOSE_DELAY_S = 5.0   # nach dem Rücktausch: laufender Satz/Turn darf noch zu Ende gehen


async def close_models(models: dict, delay: float = 0.0) -> None:
    """Getauschte Adapter samt Kindern schließen (HTTP-Sitzungen). livekits FallbackAdapter schließt
    seine Kinder nicht selbst. Die Rückfall-Kinder sind eigene Instanzen (build_models), nie die der
    Session. Nie werfend."""
    if delay:
        await asyncio.sleep(delay)
    for m in models.values():
        kids = [*getattr(m, "_llm_instances", ()), *getattr(m, "_stt_instances", ()),
                *getattr(m, "_tts_instances", ())]
        for x in (m, *kids):
            with contextlib.suppress(Exception):
                await x.aclose()


class ModelSwap:
    """Tauscht Modelle des laufenden Agents (Agent.update_options) und stellt nur die getauschten zurück."""

    def __init__(self, agent: Any, session: Any, *, close_delay: float = CLOSE_DELAY_S) -> None:
        self._agent, self._session = agent, session
        self._models: dict = {}
        self._close_delay = close_delay
        self._tasks: set[asyncio.Task] = set()

    def __call__(self, models: dict | None) -> None:
        if models:
            self._agent.update_options(**models)
            self._models = {**self._models, **models}
            return
        if self._models:
            old, self._models = self._models, {}
            self._agent.update_options(**{k: getattr(self._session, k, None) for k in old})
            with contextlib.suppress(RuntimeError):
                t = asyncio.get_running_loop().create_task(close_models(old, self._close_delay))
                self._tasks.add(t)
                t.add_done_callback(self._tasks.discard)
