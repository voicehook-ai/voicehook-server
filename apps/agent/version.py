"""Versions-Hinweis (Produktentscheidung 18.10., Call): welcher Stand läuft und ob ein Update nötig ist.

- Server: Version (FastAPI-App) + Commit. Commit-Quelle der Reihe nach:
  Env VOICEHOOK_COMMIT, Release-Ordner des laufenden Codes (/opt/voicehook/releases/<sha12>-<ts>,
  deploy.sh), /var/www/voicehook/.deployed-sha (auch Web-only-Deploys), sonst "unknown".
  Kein git-Aufruf zur Laufzeit.
- Client: CLI-Version aus X-VH-CLI (cliversion.client_version), verglichen mit cli_min/cli_latest:
  "required" (unter cli_min, der Join scheitert mit 426), "recommended" (unter cli_latest),
  "current", "unknown" (kein CLI-Header: curl, Browser, MCP).

Ausgeliefert in GET /api/version (öffentlich, keine Geheimnisse), der Join-Antwort
(/api/token, /api/bridge/join, MCP join) und GET /api/bridge/info. Der Browser (Decision
Board, web/decisions.js) zeigt daraus "Stand <sha7> · aktuell" bzw. "Update verfügbar".
"""

from __future__ import annotations

import functools
import os
import re
from pathlib import Path

from . import cliversion

SERVER_VERSION = "4.0.0-dev"
DEPLOYED_SHA_FILE = "/var/www/voicehook/.deployed-sha"

_SHA = re.compile(r"^[0-9a-f]{7,40}$")
_RELEASE = re.compile(r"^([0-9a-f]{12})-\d{14}$")

CURRENT, RECOMMENDED, REQUIRED, UNKNOWN = "current", "recommended", "required", "unknown"


def _clean(raw: str | None) -> str | None:
    """'fa816db…+webonly\\n' -> 'fa816db…'; kein Hex-SHA -> None."""
    v = (raw or "").strip().split("+", 1)[0].lower()
    return v if _SHA.match(v) else None


def _from_release_dir(path: Path) -> str | None:
    for part in path.parts:
        m = _RELEASE.match(part)
        if m:
            return m.group(1)
    return None


def _from_file(path: str) -> str | None:
    try:
        return _clean(Path(path).read_text(encoding="utf-8")[:100])
    except OSError:
        return None


@functools.cache
def commit() -> str:
    """Commit des laufenden Servers (12 bis 40 Hex-Zeichen) oder "unknown"."""
    return (_clean(os.environ.get("VOICEHOOK_COMMIT"))
            or _from_release_dir(Path(__file__).resolve())
            or _from_file(os.environ.get("VOICEHOOK_DEPLOYED_SHA_FILE") or DEPLOYED_SHA_FILE)
            or UNKNOWN)


def update_state(client: str | None) -> str:
    v = cliversion.parse_version(client)
    if v is None:
        return UNKNOWN
    if v < cliversion.parse_version(cliversion.cli_min()):
        return REQUIRED
    if v < cliversion.parse_version(cliversion.cli_latest()):
        return RECOMMENDED
    return CURRENT


def info(client: str | None = None) -> dict:
    """Versionsfelder für Join-Antworten und /api/bridge/info (flach, neben cli_min/cli_latest)."""
    out = {"server_version": SERVER_VERSION, "server_commit": commit(), **cliversion.info(),
           "cli_update": update_state(client)}
    if client:
        out["cli_version"] = client
        if out["cli_update"] in (RECOMMENDED, REQUIRED):
            out["cli_upgrade"] = cliversion.UPGRADE_UV
    return out
