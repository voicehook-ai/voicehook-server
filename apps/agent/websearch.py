"""Websuche für Deltas Modell im Power-Modus (Produktentscheidung 05.11.2026: "kann er auch websearch bekommen?").

Werkzeug `web_search` wird nur gebunden, solange Power an ist (worker._install_power, _on_mode ->
Agent.update_tools); im Live-Modus ändert sich nichts. Anbieter nach vorhandenem Key:
  VOICEHOOK_TAVILY_KEY        -> Tavily (kurze, bereinigte Inhalte; bevorzugt)
  VOICEHOOK_BRAVE_SEARCH_KEY  -> Brave Web Search
Kein Key: kein Werkzeug. Keine Arbeits-Keys (Produktentscheidung 05.11.: "nicht die keys von der arbeit").
Antwort an das Modell: höchstens MAX_HITS Treffer, je Treffer Titel, Quelle und SNIPPET_CHARS Zeichen,
damit ein kleines Modell wenig lesen muss. Timeout TIMEOUT_S, Fehler -> kurzer Satz, nie werfend.
Logs nur Anbieter, Trefferzahl und Dauer, nie die Suchanfrage oder Inhalte.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from typing import Annotated, Any
from urllib.parse import urlparse

from pydantic import Field

log = logging.getLogger("voicehook.websearch")

ENV_TAVILY = "VOICEHOOK_TAVILY_KEY"
ENV_BRAVE = "VOICEHOOK_BRAVE_SEARCH_KEY"
TAVILY_URL = "https://api.tavily.com/search"
BRAVE_URL = "https://api.search.brave.com/res/v1/web/search"
MAX_HITS = 3
SNIPPET_CHARS = 300
TIMEOUT_S = 4.0
MIN_GAP_S = 1.05          # Brave: 1 Anfrage/Sekunde (x-ratelimit-policy 1;w=1), bei 429 ein Retry
_LAST = {"at": 0.0}
_LOCK: asyncio.Lock | None = None
NO_RESULT = "Keine Treffer gefunden."
FAILED = "Die Suche hat gerade nicht geklappt."


def provider() -> str | None:
    if os.environ.get(ENV_TAVILY, "").strip():
        return "tavily"
    if os.environ.get(ENV_BRAVE, "").strip():
        return "brave"
    return None


def _clip(text: Any, n: int = SNIPPET_CHARS) -> str:
    t = " ".join(str(text or "").split())
    return t if len(t) <= n else t[: n - 1].rstrip() + "…"


def _host(url: str) -> str:
    try:
        return (urlparse(url).hostname or "").removeprefix("www.")
    except ValueError:
        return ""


def parse_tavily(data: Any) -> list[dict]:
    rows = (data or {}).get("results") or [] if isinstance(data, dict) else []
    return [{"title": r.get("title"), "url": r.get("url"), "text": r.get("content")}
            for r in rows if isinstance(r, dict)]


def parse_brave(data: Any) -> list[dict]:
    web = (data or {}).get("web") or {} if isinstance(data, dict) else {}
    rows = web.get("results") or [] if isinstance(web, dict) else []
    return [{"title": r.get("title"), "url": r.get("url"), "text": r.get("description")}
            for r in rows if isinstance(r, dict)]


def format_hits(hits: list[dict]) -> str:
    out = []
    for i, h in enumerate(hits[:MAX_HITS], 1):
        title, text = _clip(h.get("title"), 120), _clip(h.get("text"))
        if not (title or text):
            continue
        out.append(f"{i}. {title} ({_host(str(h.get('url') or ''))}): {text}")
    return "\n".join(out) if out else NO_RESULT


async def search(query: str, *, http: Any = None) -> str:
    """Suche, formatiert für das Modell. `http`: aiohttp.ClientSession (Tests: Fake)."""
    import aiohttp

    which = provider()
    q = _clip(query, 300)
    if not which or not q:
        return FAILED
    global _LOCK
    _LOCK = _LOCK or asyncio.Lock()
    t0 = time.monotonic()
    own = http is None
    http = http or aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=TIMEOUT_S))
    try:
        if which == "tavily":
            async with http.post(TAVILY_URL, json={"query": q, "max_results": MAX_HITS, "search_depth": "basic"},
                                 headers={"Authorization": "Bearer " + os.environ[ENV_TAVILY].strip()}) as r:
                r.raise_for_status()
                hits = parse_tavily(await r.json())
        else:
            hits = []
            for attempt in range(2):
                async with _LOCK:
                    wait = MIN_GAP_S - (time.monotonic() - _LAST["at"])
                    if wait > 0:
                        await asyncio.sleep(wait)
                    _LAST["at"] = time.monotonic()
                    async with http.get(BRAVE_URL, params={"q": q, "count": str(MAX_HITS)},
                                        headers={"X-Subscription-Token": os.environ[ENV_BRAVE].strip(),
                                                 "Accept": "application/json"}) as r:
                        if r.status == 429 and attempt == 0:
                            continue
                        r.raise_for_status()
                        hits = parse_brave(await r.json())
                        break
        log.info("[websearch] provider=%s hits=%d ms=%d", which, len(hits), int((time.monotonic() - t0) * 1000))
        return format_hits(hits)
    except Exception as e:  # noqa: BLE001
        log.warning("[websearch] provider=%s fehler=%s", which, type(e).__name__)
        return FAILED
    finally:
        if own:
            await http.close()


def make_tool() -> Any | None:
    """Werkzeug web_search oder None ohne Key."""
    if provider() is None:
        return None
    from livekit.agents import function_tool

    @function_tool(name="web_search", description=(
        "You HAVE live web access through this tool. ALWAYS call it first for anything current or "
        "outside your own knowledge: news, today's headlines, weather, sports results, prices, "
        "opening hours, events, people, companies, anything after your training. Never say you have "
        "no access to current information or the internet; search instead. Not for the user's own "
        "data (mails, files, boards): those go to the agent with ask_agent. Afterwards answer in one "
        "or two short spoken sentences and name the source site; never read out URLs."))
    async def web_search(
        query: Annotated[str, Field(description="short search query, in the language that fits best", max_length=300)],
    ) -> str:
        return await search(query)

    return web_search
