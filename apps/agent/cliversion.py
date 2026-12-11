"""Versions-Tor für die voicehook-agent CLI (Operator-Join).

Nur Aufrufer, die sich mit `X-VH-CLI: x.y.z` als CLI ausweisen (CLI ab 0.12.0), unterliegen
dem Tor. curl-Bridge-Joins (Quickstart A), Browser und der Remote-MCP (/mcp) senden den
Header nicht und werden nie abgewiesen.

- CLI kleiner als cli_min: 426 Upgrade Required, `detail` nennt min, latest und den
  Update-Befehl. `detail.message` steht vorn und ist auch ohne neue CLI lesbar
  (ältere CLIs zeigen höchstens die ersten 200 Zeichen des Bodys).
- Jede erfolgreiche Join-Antwort (`GET /api/token`, `POST /api/bridge/join`) trägt
  `cli_min` + `cli_latest`; die CLI warnt bzw. aktualisiert sich damit selbst.

Werte: Default im Code, überschreibbar per VOICEHOOK_CLI_MIN / VOICEHOOK_CLI_LATEST.
cli_min ist nur für echte Protokollbrüche gedacht; cli_latest nach jedem CLI-Release auf
die Version setzen, die schon auf PyPI liegt.
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Mapping

from fastapi import HTTPException

logger = logging.getLogger("voicehook.cliversion")

DEFAULT_CLI_MIN = "0.14.1"
DEFAULT_CLI_LATEST = "0.36.3"
HEADER = "x-vh-cli"

UPGRADE_UV = "uv tool install --upgrade voicehook-agent"
UPGRADE_PIP = "pip install -U voicehook-agent"
UPGRADE_UVX = "uvx voicehook-agent@latest"

_VER_RX = re.compile(r"^\s*v?(\d+)\.(\d+)(?:\.(\d+))?")


def parse_version(v: str | None) -> tuple[int, int, int] | None:
    """'0.14.1' -> (0, 14, 1); '0.15' -> (0, 15, 0); Suffixe (.dev1, rc1) zählen nicht.
    Unlesbar -> None."""
    m = _VER_RX.match(v or "")
    if not m:
        return None
    return int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)


def _env_version(name: str, default: str) -> str:
    v = (os.environ.get(name) or "").strip()
    if v and parse_version(v) is None:
        logger.warning("%s=%r ist keine Version, nehme %s", name, v, default)
        return default
    return v or default


def cli_min() -> str:
    return _env_version("VOICEHOOK_CLI_MIN", DEFAULT_CLI_MIN)


def cli_latest() -> str:
    latest = _env_version("VOICEHOOK_CLI_LATEST", DEFAULT_CLI_LATEST)
    lo = cli_min()  # latest nie unter min: sonst rät der Server zu einer Version, die er ablehnt
    return lo if parse_version(latest) < parse_version(lo) else latest


def info() -> dict[str, str]:
    return {"cli_min": cli_min(), "cli_latest": cli_latest()}


def client_version(headers: Mapping[str, str] | None) -> str | None:
    """CLI-Version aus X-VH-CLI. None = keine CLI (curl, Browser, MCP) oder unlesbar."""
    v = ((headers or {}).get(HEADER) or "").strip()
    return v if parse_version(v) is not None else None


def upgrade_detail(version: str) -> dict:
    lo, hi = cli_min(), cli_latest()
    return {
        "message": (f"voicehook-agent {version} is too old for this server (min {lo}). "
                    f"Update: {UPGRADE_UV}  or: {UPGRADE_PIP}  or: {UPGRADE_UVX}"),
        "error": "cli_outdated",
        "cli_version": version,
        "cli_min": lo,
        "cli_latest": hi,
        "upgrade": UPGRADE_UV,
        "upgrade_alternatives": [UPGRADE_PIP, UPGRADE_UVX],
    }


def require_supported(headers: Mapping[str, str] | None) -> None:
    """426 Upgrade Required, wenn X-VH-CLI kleiner als cli_min ist."""
    v = client_version(headers)
    if v is not None and parse_version(v) < parse_version(cli_min()):
        logger.warning("[cli] veraltete CLI %s abgewiesen (min %s)", v, cli_min())
        raise HTTPException(status_code=426, detail=upgrade_detail(v))
