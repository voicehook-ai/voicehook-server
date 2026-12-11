"""409 `no human in room`: Agenten joinen nicht endlos neu, sondern höchstens ca. 2 min
(wie die CLI), sagen es dann dem Nutzer und stoppen; nie einen neuen Raum (12.10.2026)."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
TEXTS = ("skills/voicehook-join/SKILL.md", "web/agent/SKILL.md",
         "skills/voicehook-join-mcp/SKILL.md", "web/agent/mcp/SKILL.md",
         "web/agent/OPERATOR-PROTOCOL.md")  # mcp_server.py seit 17.10. sachlich (Directory)


def _flat(p: str) -> str:
    t = (ROOT / p).read_text(encoding="utf-8")
    return re.sub(r'"\s*\n\s*"', "", t)  # Python-String-Verkettung zusammenziehen


def test_409_retry_has_a_cap_and_a_stop_everywhere():
    for p in TEXTS:
        t = _flat(p)
        assert "after about 15 s" not in t, p                  # kein unbegrenztes Neu-Joinen
        assert "every 15 s for at most 2 min" in t, p
        assert "nobody is in the call and stop" in t, p
        assert "never create a new room" in t, p


def test_docs_page_409_cap_and_waiting_for_human():
    html = (ROOT / "web" / "docs" / "mcp.html").read_text(encoding="utf-8")
    assert "every 15 seconds for at most 2 minutes" in html
    assert "nobody is in the call and stop" in html
    assert "after about 15 seconds" not in html
    assert "<code>409</code> on join after a <code>create_call</code>" not in html
    assert "<code>waiting_for_human</code> on join after a <code>create_call</code>" in html
