"""Power-Modus: Denkmodell über eine OpenAI-kompatible Chat-API (power.py).

POST {url}/v1/chat/completions mit stream: true (SSE, "data: {...}" je Zeile, Ende "data: [DONE]").
Bearer nur, wenn ein Key gesetzt ist. Modellname egal (llama.cpp, vLLM, Gateway setzen ihn selbst).
Kein livekit-plugins-openai (keine neue Abhängigkeit): ein schlanker Adapter mit aiohttp, das livekit
ohnehin mitbringt. Werkzeuge im OpenAI-Format (livekit ToolContext), Tool-Calls werden je Index
gesammelt und am Ende als ein Chunk gemeldet.

Systemnachrichten: Der v5-Graph legt eigene Systemnachrichten mitten in den Verlauf
(relay.RelayAgent.llm_node). Viele Chat-Templates (Qwen3.x) lehnen das ab ("System message must be at
the beginning"); darum werden alle Systemnachrichten in EINE führende zusammengelegt (Reihenfolge
bleibt). Denkspuren (reasoning_content) werden nie gesprochen; enable_thinking=false wird angefragt.

Zeitgrenzen: höchstens IDLE_S ohne neues Token (auch bei Keep-Alive-Kommentaren), TOTAL_S je Antwort.
Weiterleitungen werden nie verfolgt (3xx = Fehler); Konto-Adressen laufen über power_net (SSRF-Schutz).
Fehler, HTTP-Status, Timeout -> APIError: der livekit llm.FallbackAdapter (power.build_llm) nimmt dann
gemini-3.5-flash-lite für denselben Turn, der Call bricht nie ab. Logs nur Status/Dauer, nie Inhalt.
Kosten: Metriken tragen provider PROVIDER; live.metric_cost_usd bucht sie mit 0 (die Rechenzeit
zählt über den Stundensatz des Gateways, power.CostClock).
"""

from __future__ import annotations

import asyncio
import datetime as _dt
import json
import logging
import os
import time
from typing import Any

log = logging.getLogger("voicehook.power_llm")

PROVIDER = "voicehook-power"
MODEL = "power-local"
IDLE_S = 6.0     # höchstens so lange ohne neues Token (Review PR 819), dann Abbruch bzw. Rückfall
TOTAL_S = 60.0   # Gesamt-Deckel je Antwort


def _thinking() -> bool:
    from . import power  # noqa: PLC0415

    return power.thinking_on()


def merge_system(messages: list[dict]) -> list[dict]:
    """Führende Systemnachrichten zu EINER zusammenlegen; spätere Systemzeilen (Live-Update-Hinweis,
    REDECIDE, Notizen) bleiben an ihrer Stelle, als user-Zeile "[System] ..." (Qwen-Vorlagen erlauben
    system nur am Anfang). Vorher wanderte alles nach vorn: der wechselnde Hinweis stand vor dem
    ganzen Verlauf und riss bei jedem Update den Prefix-Cache (Produktentscheidung 05.11.: "6 sek, manchmal 10";
    gemessen 3,1-4,6 s erstes Token ohne Treffer, 0,6-0,8 s mit)."""

    def _text(c: Any) -> str:
        if isinstance(c, list):
            return "\n".join(str(p.get("text", "")) for p in c if isinstance(p, dict))
        return str(c or "")

    head: list[str] = []
    rest: list[dict] = []
    for m in messages:
        role = m.get("role")
        if role in ("system", "developer"):
            t = _text(m.get("content"))
            if not t:
                continue
            if not rest:
                head.append(t)
            else:
                rest.append({"role": "user", "content": "[System] " + t})
        else:
            rest.append(m)
    return ([{"role": "system", "content": "\n\n".join(head)}] if head else []) + rest


# Schlanker Prompt (Produktentscheidung 05.11.2026: "einen einfachen prompt machen weniger bloat einfach nur für gguf
# mit internetsuche für belege"): Standard an. Statt des großen v5-Kontexts (~29k Zeichen, ~20 Werkzeuge)
# bekommt das lokale Modell einen kurzen festen Systemprompt, nur web_search und die letzten Turns. Der feste
# Anfang bleibt den ganzen Tag gleich, damit der Prompt-Cache des llama-servers trifft.
# VOICEHOOK_POWER_LEAN=0 schaltet zurück auf den vollen Kontext.
ENV_LEAN = "VOICEHOOK_POWER_LEAN"
LEAN_TOOL = "web_search"
LEAN_TURNS = 12   # höchstens so viele Nachrichten (Person, Delta, Suchergebnisse) aus dem Verlauf
LEAN_PROMPT = (
    "Du bist Delta, eine Stimme im Telefonat. Heute ist {datum}. Antworte in der Sprache der Person, kurz "
    "und natürlich: ein bis drei Sätze, keine Listen, kein Markdown, keine Links vorlesen.\n"
    "BELEGE: Für alles Aktuelle oder Prüfbare (Nachrichten, Ergebnisse, Wetter, Preise, Kurse, Termine, "
    "Personen, Firmen, Zahlen, alles nach deinem Wissensstand) rufst du ZUERST web_search auf und antwortest "
    "nur aus den Treffern, mit Quelle (Name der Seite). Steht es nicht in den Treffern, sag ehrlich, dass du "
    "es nicht gefunden hast. Nie raten, nie erfinden, nie behaupten, du hättest gesucht, ohne Treffer.\n"
    "Erklärungen, Meinungen und Smalltalk beantwortest du direkt ohne Suche."
)


def _tool_name(t: Any) -> str | None:
    from .delta_tools import tool_name

    return tool_name(t)


def searched_this_turn(messages: list[dict]) -> bool:
    """Steht nach der letzten Nachricht der Person schon ein Werkzeug-Ergebnis? Dann ist gesucht worden."""
    for m in reversed(messages):
        if m.get("role") == "tool":
            return True
        if m.get("role") == "user":
            return False
    return False


def lean_on() -> bool:
    return os.environ.get(ENV_LEAN, "1").strip().lower() not in ("0", "false", "off", "no", "aus")


def _today() -> str:
    try:
        from zoneinfo import ZoneInfo

        t = _dt.datetime.now(ZoneInfo("Europe/Berlin"))
    except Exception:  # noqa: BLE001
        t = _dt.datetime.now()
    tage = ["Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag"]
    return f"{tage[t.weekday()]}, {t.day:02d}.{t.month:02d}.{t.year}"


def lean_messages(messages: list[dict], today: str | None = None) -> list[dict]:
    """Kurzer fester Systemprompt + die letzten LEAN_TURNS Nachrichten ohne Systemteile. Der Verlauf
    beginnt immer mit einer Nachricht der Person (keine verwaisten Tool-Ergebnisse vorn)."""
    rest = [m for m in messages if m.get("role") not in ("system", "developer")][-LEAN_TURNS:]
    while rest and rest[0].get("role") != "user":
        rest.pop(0)
    return [{"role": "system", "content": LEAN_PROMPT.format(datum=today or _today())}] + rest


# Mitschnitt nur zur Fehlersuche (Produktentscheidung 05.11.2026 im Power-Test: "log output hier in ein terminal"):
# VOICEHOOK_POWER_DEBUG=1 schreibt je Aufruf die letzten Nachrichten und die Modellantwort gekürzt
# ins Log. Standard aus; nur für eigene Testcalls einschalten und danach wieder aus.
ENV_DEBUG = "VOICEHOOK_POWER_DEBUG"
_DBG: dict[str, dict] = {}


def _debug_on() -> bool:
    return os.environ.get(ENV_DEBUG, "").strip().lower() in ("1", "true", "on", "yes", "an")


def _short(v: Any, n: int = 220) -> str:
    t = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
    t = " ".join(str(t).split())
    return t if len(t) <= n else t[:n] + "…"


def _debug_request(rid: str, body: dict) -> None:
    msgs = body.get("messages") or []
    sys_len = len(str(msgs[0].get("content") or "")) if msgs and msgs[0].get("role") == "system" else 0
    log.info("[power-debug] %s req n=%d sys_chars=%d tools=%d", rid, len(msgs), sys_len, len(body.get("tools") or []))
    if msgs and sys_len:
        log.info("[power-debug] %s sys_tail: %s", rid, _short(str(msgs[0]["content"])[-400:], 400))
    for m in msgs[1:][-4:]:
        log.info("[power-debug] %s %s: %s", rid, m.get("role"), _short(m.get("content") or m.get("tool_calls")))
    _DBG[rid] = {"text": "", "finish": None, "tools": ""}


def _debug_collect(rid: str, ev: dict) -> None:
    st = _DBG.get(rid)
    if st is None:
        return
    for ch in ev.get("choices") or []:
        d = (ch or {}).get("delta") or {}
        st["text"] += d.get("content") or ""
        if d.get("reasoning_content"):
            st["text"] += "<think:" + str(d["reasoning_content"]) + ">"
        for tc in d.get("tool_calls") or []:
            fn = tc.get("function") or {}
            st["tools"] += (fn.get("name") or "") + (fn.get("arguments") or "")
        if (ch or {}).get("finish_reason"):
            st["finish"] = ch["finish_reason"]


def _debug_done(rid: str) -> None:
    st = _DBG.pop(rid, None)
    if st is not None:
        log.info("[power-debug] %s out finish=%s tools=%s text: %s", rid, st["finish"], _short(st["tools"], 200),
                 _short(st["text"], 600))


def parse_sse_line(line: bytes | str) -> dict | None | bool:
    """Eine SSE-Zeile: dict = Ereignis, True = [DONE], None = nichts (Kommentar/leer/kaputt)."""
    s = line.decode("utf-8", "replace") if isinstance(line, bytes) else line
    s = s.strip()
    if not s.startswith("data:"):
        return None
    s = s[5:].strip()
    if s == "[DONE]":
        return True
    try:
        obj = json.loads(s)
    except ValueError:
        return None
    return obj if isinstance(obj, dict) else None


def _make_class() -> type:
    from livekit.agents import APIConnectionError, APIStatusError, APITimeoutError, llm, utils
    from livekit.agents.types import DEFAULT_API_CONNECT_OPTIONS, NOT_GIVEN

    class _PowerLLM(llm.LLM):
        def __init__(self, *, url: str, key: str = "", temperature: float | None = None,
                     max_tokens: int | None = None, guard: bool = False, idle_s: float = IDLE_S,
                     total_s: float = TOTAL_S) -> None:
            super().__init__()
            self.url = (url or "").rstrip("/")
            self._key = key or ""
            self.guard = guard          # Konto-Adresse: SSRF-Schutz je Verbindung (power_net)
            self.idle_s, self.total_s = idle_s, total_s
            self.temperature = temperature
            self.max_tokens = max_tokens
            self._http: Any = None

        @property
        def model(self) -> str:
            return MODEL

        @property
        def provider(self) -> str:
            return PROVIDER

        def http(self) -> Any:
            from . import power_net

            if self._http is None or self._http.closed:
                self._http = power_net.session(self.guard)
            return self._http

        async def aclose(self) -> None:
            if self._http is not None and not self._http.closed:
                await self._http.close()

        def headers(self) -> dict:
            h = {"Content-Type": "application/json", "Accept": "text/event-stream"}
            if self._key:
                h["Authorization"] = f"Bearer {self._key}"
            return h

        def body(self, chat_ctx: Any, tools: list) -> dict:
            msgs, _ = chat_ctx.to_provider_format("openai")
            lean = lean_on()
            if lean:
                # Höchstens eine Suche je Turn (Messung 05.11.: 4 Suchen hintereinander, ~8 s): nach dem
                # ersten Ergebnis ohne Werkzeuge antworten
                tools = [] if searched_this_turn(msgs) else [t for t in (tools or []) if _tool_name(t) == LEAN_TOOL]
            body: dict[str, Any] = {"model": MODEL, "stream": True,
                                    "messages": lean_messages(msgs) if lean else merge_system(msgs),
                                    "stream_options": {"include_usage": True},
                                    "chat_template_kwargs": {"enable_thinking": _thinking()}}
            schemas = llm.ToolContext(tools or []).parse_function_tools("openai", strict=False) if tools else []
            if schemas:
                body["tools"] = schemas
            if self.temperature is not None:
                body["temperature"] = self.temperature
            if self.max_tokens:
                body["max_tokens"] = self.max_tokens
            return body

        def chat(self, *, chat_ctx: Any, tools: list | None = None,
                 conn_options: Any = DEFAULT_API_CONNECT_OPTIONS, parallel_tool_calls: Any = NOT_GIVEN,
                 tool_choice: Any = NOT_GIVEN, extra_kwargs: Any = NOT_GIVEN, **_kw: Any) -> Any:
            return _PowerStream(self, chat_ctx=chat_ctx, tools=tools or [], conn_options=conn_options)

    class _PowerStream(llm.LLMStream):
        async def _run(self) -> None:
            import aiohttp

            p: _PowerLLM = self._llm  # type: ignore[assignment]
            rid = utils.shortuuid("power_")
            t0 = time.monotonic()
            calls: dict[int, dict] = {}
            timeout = aiohttp.ClientTimeout(total=None, sock_connect=self._conn_options.timeout,
                                            sock_read=self._conn_options.timeout)
            loop = asyncio.get_running_loop()
            try:
                # Gesamt-Deckel total_s; zusätzlich höchstens idle_s ohne neues Token (Text oder Tool-Call),
                # auch wenn der Server Kommentare/Leerzeilen schickt. Vor dem ersten Token greift der
                # attempt_timeout des FallbackAdapters (Rückfall), danach bricht der Turn ab.
                body = p.body(self._chat_ctx, self._tools)
                dbg = _debug_on()
                if dbg:
                    _debug_request(rid, body)
                async with asyncio.timeout(p.total_s), asyncio.timeout(p.idle_s) as idle_cm, \
                        p.http().post(f"{p.url}/v1/chat/completions", json=body,
                                      headers=p.headers(), timeout=timeout, allow_redirects=False) as r:
                    if r.status >= 300:
                        log.warning("[power-llm] status=%d ms=%.0f", r.status, (time.monotonic() - t0) * 1000)
                        raise APIStatusError("power llm http error", status_code=r.status, request_id=rid,
                                             body=None, retryable=False)
                    first = True
                    async for raw in r.content:
                        ev = parse_sse_line(raw)
                        if ev is True:
                            break
                        if dbg and isinstance(ev, dict):
                            _debug_collect(rid, ev)
                        if not ev:
                            continue
                        if first:
                            first = False
                            log.info("[power-llm] first chunk ms=%.0f", (time.monotonic() - t0) * 1000)
                        if self._handle(rid, ev, calls):
                            idle_cm.reschedule(loop.time() + p.idle_s)
            except (APIStatusError, APIConnectionError):
                raise
            except TimeoutError as e:
                log.warning("[power-llm] timeout ms=%.0f", (time.monotonic() - t0) * 1000)
                raise APITimeoutError("power llm timeout", retryable=False) from e
            except Exception as e:  # noqa: BLE001
                log.warning("[power-llm] error=%s ms=%.0f", type(e).__name__, (time.monotonic() - t0) * 1000)
                raise APIConnectionError("power llm connection error", retryable=False) from e
            if dbg:
                _debug_done(rid)
            if calls:
                tcs = [llm.FunctionToolCall(name=c["name"], arguments=c["args"] or "{}",
                                            call_id=c["id"] or utils.shortuuid("function_call_"))
                       for _, c in sorted(calls.items()) if c["name"]]
                if tcs:
                    self._event_ch.send_nowait(llm.ChatChunk(id=rid, delta=llm.ChoiceDelta(
                        role="assistant", tool_calls=tcs, content=None)))

        def _handle(self, rid: str, ev: dict, calls: dict[int, dict]) -> bool:
            """True = dieses Ereignis trug ein Token (Text oder Tool-Call-Stück)."""
            got = False
            usage = ev.get("usage")
            if isinstance(usage, dict) and usage:
                self._event_ch.send_nowait(llm.ChatChunk(id=rid, usage=llm.CompletionUsage(
                    completion_tokens=int(usage.get("completion_tokens") or 0),
                    prompt_tokens=int(usage.get("prompt_tokens") or 0),
                    total_tokens=int(usage.get("total_tokens") or 0))))
            for ch in ev.get("choices") or []:
                d = (ch or {}).get("delta") or {}
                for tc in d.get("tool_calls") or []:
                    i = int(tc.get("index") or 0)
                    slot = calls.setdefault(i, {"id": "", "name": "", "args": ""})
                    fn = tc.get("function") or {}
                    slot["id"] = tc.get("id") or slot["id"]
                    slot["name"] = fn.get("name") or slot["name"]
                    slot["args"] += fn.get("arguments") or ""
                    got = True
                text = d.get("content")
                if text:
                    got = True
                    self._event_ch.send_nowait(llm.ChatChunk(id=rid, delta=llm.ChoiceDelta(
                        role="assistant", content=text)))
            return got

    return _PowerLLM


_CLS: list[type] = []


def PowerLLM(**kw: Any) -> Any:  # noqa: N802  Fabrik, livekit erst bei Bedarf laden
    if not _CLS:
        _CLS.append(_make_class())
    return _CLS[0](**kw)
