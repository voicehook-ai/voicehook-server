"""CSP-Verletzungsberichte als anonyme Tageszähler (09.10.2026).

POST /api/csp-report nimmt beide Browser-Formate an:
- application/csp-report    (report-uri, Legacy): {"csp-report": {...}}
- application/reports+json  (Reporting API, report-to): [{"type": "csp-violation", "body": {...}}]

Antwort immer 204, auch bei Müll, Übergröße oder Rate-Limit (kein Orakel für Scanner).
Body höchstens 8 KB, höchstens 30 Berichte pro IP und Minute. Die IP lebt nur im Speicher
für das Rate-Limit, wird nie geloggt und nie gespeichert.

Gespeichert wird je Bericht nur ein Zähler auf dem Schlüssel
(directive, blocked, path, disposition):
- directive: effective-directive (sonst violated-directive), nur das erste Wort
- blocked:   "inline", "eval" usw. als Schlüsselwort; sonst nur Schema plus Origin
             (https://host[:port]), "data:" / "blob:"; Pfad, Query und Fragment fallen weg
- path:      document-uri nur als Pfad, ohne Query und Fragment, auf das erste Segment
             gekürzt (/r/<slug> -> /r/*: Einladungs-Slugs bleiben draußen)
- disposition: "enforce" oder "report"
Kein script-sample, keine Zeilen- oder Spaltennummer, kein User-Agent, keine IP.

Ablage: $VOICEHOOK_STATE_DIR/csp/YYYY-MM-DD.json (UTC-Tag, atomar, 0640), höchstens
_MAX_KEYS verschiedene Schlüssel pro Tag (Rest landet auf "other"). Dateien älter als
30 Tage werden gelöscht. admin_funnel liest day_summary() für das Feld csp_reports.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import tempfile
import threading
import time
from collections import deque
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import APIRouter, Request, Response

from .billing_routes import client_ip

logger = logging.getLogger("voicehook.csp")
router = APIRouter()

MAX_BODY = 8 * 1024
RATE_LIMIT = 30          # Berichte (Requests) pro IP ...
RATE_WINDOW = 60.0       # ... und Sekunden
KEEP_DAYS = 30
TOP_N = 20
_MAX_KEYS = 500          # verschiedene Schlüssel pro Tag (Schutz gegen Aufblähen)
_MAX_REPORTS = 20        # Berichte pro Request (Reporting API bündelt)
_MAX_IPS = 10_000        # Rate-Limit-Tabelle im Speicher

_KEYWORDS = {"inline", "eval", "wasm-eval", "self", "trusted-types-policy", "trusted-types-sink"}
_DIRECTIVE_RE = re.compile(r"^[a-z-]{1,40}$")
_SEGMENT_RE = re.compile(r"^[A-Za-z0-9._~-]{1,40}$")
_HOST_RE = re.compile(r"^[a-z0-9.-]{1,253}(:\d{1,5})?$")

_lock = threading.Lock()
_hits: dict[str, deque[float]] = {}
_last_prune: list[str] = [""]


def _state_dir() -> Path:
    return Path(os.environ.get("VOICEHOOK_STATE_DIR", "/opt/voicehook/state"))


def _day_path(day: date) -> Path:
    return _state_dir() / "csp" / f"{day.isoformat()}.json"


# ----- Normierung (nichts Personenbezogenes verlässt diese Funktionen) ----------

def norm_directive(raw: object) -> str:
    d = str(raw or "").strip().lower().split(" ")[0]
    return d if _DIRECTIVE_RE.match(d) else "other"


def norm_blocked(raw: object) -> str:
    v = str(raw or "").strip()
    low = v.lower()
    if not v:
        return "none"
    if low in _KEYWORDS:
        return low
    if low.startswith(("data:", "blob:")) or low in ("data", "blob"):
        return low.split(":")[0] + ":"
    try:
        parts = urlsplit(v)
        host = (parts.hostname or "").lower()
        port = parts.port
    except ValueError:
        return "other"
    scheme = parts.scheme.lower()
    if scheme in ("http", "https", "ws", "wss") and host:
        origin = host + (f":{port}" if port else "")
        if _HOST_RE.match(origin):
            return f"{scheme}://{origin}"
    return "other"


def norm_path(raw: object) -> str:
    v = str(raw or "").strip()
    try:
        path = urlsplit(v).path if "://" in v else v.split("?")[0].split("#")[0]
    except ValueError:
        return "other"
    segs = [s for s in path.split("/") if s]
    if not segs:
        return "/"
    first = segs[0] if _SEGMENT_RE.match(segs[0]) else "other"
    return f"/{first}/*" if len(segs) > 1 else f"/{first}"


def norm_disposition(raw: object) -> str:
    d = str(raw or "").strip().lower()
    return d if d in ("enforce", "report") else "other"


def _key(directive: str, blocked: str, path: str, disposition: str) -> str:
    return "\t".join((directive, blocked, path, disposition))


def parse_reports(content_type: str, body: bytes) -> list[str]:
    """Rohbody -> normierte Zählschlüssel. Ungültiges ergibt eine leere Liste."""
    try:
        data = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        return []
    out: list[str] = []
    if "reports+json" in content_type:
        items = data if isinstance(data, list) else []
        for it in items[:_MAX_REPORTS]:
            if not isinstance(it, dict) or it.get("type") != "csp-violation":
                continue
            b = it.get("body")
            if not isinstance(b, dict):
                continue
            out.append(_key(norm_directive(b.get("effectiveDirective") or b.get("violatedDirective")),
                            norm_blocked(b.get("blockedURL")),
                            norm_path(b.get("documentURL") or it.get("url")),
                            norm_disposition(b.get("disposition"))))
    else:
        r = data.get("csp-report") if isinstance(data, dict) else None
        if isinstance(r, dict):
            out.append(_key(norm_directive(r.get("effective-directive") or r.get("violated-directive")),
                            norm_blocked(r.get("blocked-uri")),
                            norm_path(r.get("document-uri")),
                            norm_disposition(r.get("disposition"))))
    return out


# ----- Rate-Limit (nur im Speicher) ---------------------------------------------

def _rate_ok(ip: str, now: float) -> bool:
    with _lock:
        if len(_hits) > _MAX_IPS:
            for k in [k for k, q in _hits.items() if not q or now - q[-1] >= RATE_WINDOW]:
                del _hits[k]
            if len(_hits) > _MAX_IPS:
                _hits.clear()
        q = _hits.setdefault(ip, deque())
        while q and now - q[0] >= RATE_WINDOW:
            q.popleft()
        if len(q) >= RATE_LIMIT:
            return False
        q.append(now)
        return True


# ----- Ablage -------------------------------------------------------------------

def _read(path: Path) -> dict[str, int]:
    try:
        with path.open(encoding="utf-8") as f:
            data = json.load(f)
        counts = data.get("counts", {})
        return {str(k): int(v) for k, v in counts.items()} if isinstance(counts, dict) else {}
    except (OSError, ValueError, AttributeError, TypeError):
        return {}


def _write_atomic(path: Path, data: dict) -> None:
    path.parent.mkdir(mode=0o750, parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".csp-", suffix=".json", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, sort_keys=True)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o640)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _prune(today: date) -> None:
    if _last_prune[0] == today.isoformat():
        return
    _last_prune[0] = today.isoformat()
    cutoff = (today - timedelta(days=KEEP_DAYS)).isoformat()
    for p in (_state_dir() / "csp").glob("*.json"):
        if p.stem < cutoff:
            with contextlib.suppress(OSError):
                p.unlink()


def record(keys: list[str], now: float | None = None) -> None:
    if not keys:
        return
    now = time.time() if now is None else now
    day = datetime.fromtimestamp(now, UTC).date()
    path = _day_path(day)
    with _lock:
        counts = _read(path)
        for k in keys:
            if k not in counts and len(counts) >= _MAX_KEYS:
                k = _key("other", "other", "other", "other")
            counts[k] = counts.get(k, 0) + 1
        _write_atomic(path, {"day": day.isoformat(), "counts": counts})
        _prune(day)


def day_summary(day: date, top: int = TOP_N) -> dict:
    """Aggregat eines UTC-Tages für admin_funnel: Summe und Top-N nach Anzahl."""
    counts = _read(_day_path(day))
    rows = []
    for k, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:top]:
        parts = (k.split("\t") + ["other"] * 4)[:4]
        rows.append({"directive": parts[0], "blocked": parts[1], "path": parts[2],
                     "disposition": parts[3], "count": n})
    return {"total": sum(counts.values()), "distinct": len(counts), "top": rows}


# ----- Endpoint -------------------------------------------------------------------

@router.post("/api/csp-report")
async def csp_report(request: Request) -> Response:
    """Browser-CSP-Berichte annehmen und anonym zählen. Immer 204."""
    done = Response(status_code=204)
    ct = request.headers.get("content-type", "").lower()
    if "csp-report" not in ct and "reports+json" not in ct:
        return done
    if not _rate_ok(client_ip(request), time.time()):
        return done
    try:
        if int(request.headers.get("content-length") or 0) > MAX_BODY:
            return done
    except ValueError:
        return done
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_BODY:
            return done
    keys = parse_reports(ct, body)
    try:
        record(keys)
    except OSError as e:
        logger.warning("[csp] store failed: %s", type(e).__name__)
        return done
    logger.debug("[csp] stored=%d", len(keys))
    return done
