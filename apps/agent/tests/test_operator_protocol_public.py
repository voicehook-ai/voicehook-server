"""Öffentliche Agenten-Doku (06.10.2026): voicehook-v4 ist privat und proprietär.

web/agent/ wird statisch ausgeliefert (deploy.sh rsync web/ -> Caddy file_server), also ist
alles dort öffentlich: https://voicehook.ai/agent/SKILL.md und /agent/OPERATOR-PROTOCOL.md.
SSOT: das Protokoll steht NUR in web/agent/OPERATOR-PROTOCOL.md, docs/ verweist darauf und
hält die nicht öffentlichen Interna. Keine öffentliche Datei schickt Agenten zu voicehook-v4.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
PUBLIC_PROTOCOL = ROOT / "web" / "agent" / "OPERATOR-PROTOCOL.md"
DOCS_PROTOCOL = ROOT / "docs" / "OPERATOR-PROTOCOL.md"
SKILL = ROOT / "skills" / "voicehook-join" / "SKILL.md"
SERVED_SKILL = ROOT / "web" / "agent" / "SKILL.md"
PUBLIC_URL = "https://voicehook.ai/agent/OPERATOR-PROTOCOL.md"

# Interna, die nicht öffentlich werden dürfen. Erlaubt: CLI-Variablen VOICEHOOK_AGENT_HOME,
# VOICEHOOK_SESSION (gehören zur öffentlichen CLI voicehook-agent).
FORBIDDEN = [
    r"apps/agent", r"\b\w+\.py\b", r"\bVH_[A-Z_]+", r"VOICEHOOK_(?!AGENT_HOME\b|SESSION\b)[A-Z_]+",
    r"voicehook-v4", r"raw\.githubusercontent", r"\bfactor\b", r"\badmin\b", r"\bon the box\b",
    r"bridge\.sqlite", r"LIVE_BUDGET", r"\bprices_as_of\b",
]


def test_public_protocol_has_no_internals():
    text = PUBLIC_PROTOCOL.read_text()
    hits = [p for p in FORBIDDEN if re.search(p, text)]
    assert not hits, f"interne Details in {PUBLIC_PROTOCOL.name}: {hits}"


def test_docs_points_to_public_protocol():
    docs = DOCS_PROTOCOL.read_text()
    assert PUBLIC_URL in docs and "web/agent/OPERATOR-PROTOCOL.md" in docs
    # SSOT: docs/ ist kein zweites Protokoll (keine Topic-Tabelle, keine Endpunkt-Tabelle).
    assert "| topic |" not in docs and "| endpoint |" not in docs


def test_skill_links_public_sources_only():
    for path in (SKILL, SERVED_SKILL):
        text = path.read_text()
        assert "voicehook-v4" not in text and "raw.githubusercontent" not in text
        assert "Canonical: https://voicehook.ai/agent/SKILL.md" in text
        assert PUBLIC_URL in text
        assert "docs/OPERATOR-PROTOCOL.md" not in text


def test_public_web_never_links_private_repo():
    for path in (ROOT / "web").rglob("*"):
        if path.is_file() and path.suffix in {".html", ".md", ".txt", ".js", ".json"}:
            assert "voicehook-v4" not in path.read_text(errors="ignore"), path
