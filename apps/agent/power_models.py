"""GGUF-Modelle für Power von Hugging Face (Produktentscheidung 05.11.2026: "auswahl / filter / suche für verschiedene
huggingface modelle anbieten ... nur die kompatiblen modelle").

search(q, filter) -> Liste für GET /api/account/power/models:
  {id, file, label, size_gb, tags, compatible, uncensored, downloads}
Kompatibel = Architektur, die llama.cpp-Server mit der offiziellen Chat-Vorlage sauber kann (ARCHS), und
eine Q4-Datei, die mit Kontext auf eine 48-GB-Karte passt (MAX_FILE_GB). Hermes-/"Genesis"-Vorlagen
brechen den Werkzeug-Parser beim Streamen (Learnings 05.11.) -> nicht kompatibel.
Quelle ist die öffentliche HF-API ohne Token; Antworten 10 min im Speicher (je Prozess), Dateilisten 1 h.
Logs nie die Suchanfrage.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Any

log = logging.getLogger("voicehook.power_models")

HF = "https://huggingface.co/api/models"
ARCHS = {"qwen3", "qwen3moe", "qwen35", "qwen35moe", "gemma3", "gemma4", "llama", "mistral3"}
BROKEN_NAMES = ("hermes", "genesis")
UNCENSORED = ("abliterated", "uncensored", "heretic")
MAX_FILE_GB = 40.0
LIMIT = 20
QUANT_ORDER = ("Q4_K_M", "Q4_K_S", "Q4_K", "IQ4_XS", "Q4_0", "Q5_K_M", "Q3_K_M")
SEARCH_TTL_S, FILES_TTL_S = 600.0, 3600.0
TIMEOUT_S = 6.0
MAX_Q = 80
_SEARCH: dict[tuple[str, str], tuple[float, list[dict]]] = {}
_FILES: dict[str, tuple[float, list[dict]]] = {}
_ID_RE = re.compile(r"^[A-Za-z0-9][\w.-]{0,95}/[\w.-]{1,96}$")
_FILE_RE = re.compile(r"^[\w./-]{1,200}\.gguf$")


def valid_id(mid: Any) -> bool:
    return isinstance(mid, str) and bool(_ID_RE.match(mid)) and ".." not in mid


def valid_file(f: Any) -> bool:
    return isinstance(f, str) and bool(_FILE_RE.match(f)) and ".." not in f and not f.startswith("/")


def is_uncensored(mid: str, tags: list[str]) -> bool:
    s = (mid + " " + " ".join(tags)).lower()
    return any(w in s for w in UNCENSORED)


def pick_file(files: list[dict]) -> dict | None:
    """Beste Q4-Datei (eine Datei, kein Split, kein mmproj/MTP-Kopf), sonst None."""
    cands = [f for f in files if f["path"].lower().endswith(".gguf") and "mmproj" not in f["path"].lower()
             and not f["path"].rsplit("/", 1)[-1].lower().startswith("mtp")
             and not re.search(r"-\d{5}-of-\d{5}\.gguf$", f["path"])]
    for q in QUANT_ORDER:
        hit = [f for f in cands if q.lower() in f["path"].lower().replace("-", "_")]
        if hit:
            return min(hit, key=lambda f: f.get("size") or 0)
    return None


def label_of(mid: str) -> str:
    return mid.split("/")[-1].removesuffix("-GGUF").removesuffix("-gguf").replace("-", " ")


def row(m: dict, f: dict | None) -> dict:
    mid, tags = m.get("id", ""), [t for t in (m.get("tags") or []) if isinstance(t, str)]
    arch = ((m.get("gguf") or {}).get("architecture") or "").lower()
    size = round((f.get("size") or 0) / 1e9, 1) if f else None
    broken = any(b in mid.lower() for b in BROKEN_NAMES)
    ok = bool(f) and arch in ARCHS and not broken and size is not None and 0 < size <= MAX_FILE_GB
    return {"id": mid, "file": f["path"] if f else None, "label": label_of(mid), "size_gb": size,
            "tags": [t for t in tags if t.lower() in ("abliterated", "uncensored", "mtp", "moe")][:4],
            "arch": arch, "compatible": ok, "uncensored": is_uncensored(mid, tags),
            "downloads": int(m.get("downloads") or 0)}


async def _get(http: Any, url: str, params: Any = None) -> Any:
    async with http.get(url, params=params, headers={"Accept": "application/json"}) as r:
        r.raise_for_status()
        return await r.json()


async def files_of(http: Any, mid: str) -> list[dict]:
    hit = _FILES.get(mid)
    if hit and time.monotonic() - hit[0] < FILES_TTL_S:
        return hit[1]
    data = await _get(http, f"{HF}/{mid}/tree/main")
    out = [{"path": d.get("path", ""), "size": d.get("size") or (d.get("lfs") or {}).get("size") or 0}
           for d in data if isinstance(d, dict) and d.get("type") == "file"]
    _FILES[mid] = (time.monotonic(), out)
    return out


async def files_of_session(mid: str) -> list[dict]:
    import aiohttp

    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=TIMEOUT_S)) as http:
        return await files_of(http, mid)


async def search(q: str = "", flt: str = "all", *, http: Any = None) -> list[dict]:
    """Kompatible zuerst, dann nach Downloads. flt: all | uncensored."""
    import aiohttp

    q = " ".join(str(q or "").split())[:MAX_Q]
    flt = flt if flt in ("all", "uncensored") else "all"
    key = (q.lower(), flt)
    hit = _SEARCH.get(key)
    if hit and time.monotonic() - hit[0] < SEARCH_TTL_S:
        return hit[1]
    own = http is None
    http = http or aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=TIMEOUT_S))
    t0 = time.monotonic()
    try:
        query = (q + " abliterated").strip() if flt == "uncensored" and not is_uncensored(q, []) else q
        params = [("filter", "gguf"), ("sort", "downloads"), ("limit", str(LIMIT)),
                  ("expand[]", "gguf"), ("expand[]", "tags"), ("expand[]", "downloads")]
        if query:
            params.append(("search", query))
        models = [m for m in await _get(http, HF, params) if isinstance(m, dict) and valid_id(m.get("id"))]

        async def one(m: dict) -> dict:
            try:
                return row(m, pick_file(await files_of(http, m["id"])))
            except Exception:  # noqa: BLE001
                return row(m, None)

        rows = await asyncio.gather(*(one(m) for m in models))
        if flt == "uncensored":
            rows = [r for r in rows if r["uncensored"]]
        rows.sort(key=lambda r: (not r["compatible"], -r["downloads"]))
        _SEARCH[key] = (time.monotonic(), rows)
        log.info("[power-models] treffer=%d kompatibel=%d ms=%d", len(rows),
                 sum(r["compatible"] for r in rows), int((time.monotonic() - t0) * 1000))
        return rows
    finally:
        if own:
            await http.close()
