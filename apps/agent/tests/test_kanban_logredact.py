"""Agenten-Schlüssel (vhak_…, K3) landen nie im Access-Log (logredact, Gegenprüfung K2/K3)."""

from __future__ import annotations

import logging
import secrets

from agent import agent_keys, logredact


def _key() -> str:
    return agent_keys.KEY_PREFIX + secrets.token_urlsafe(32)


def test_redact_query_schwaerzt_agenten_schluessel_ueberall():
    k = _key()
    f = logredact.redact_query
    assert f(f"/api/cli/tasks?key={k}&scope=open") == "/api/cli/tasks?key=vhak_…&scope=open"
    assert f(f"/api/cli/tasks/{k}/pick") == "/api/cli/tasks/vhak_…/pick"
    assert f(f"Authorization: Bearer {k}") == "Authorization: Bearer vhak_…"
    assert f(f"/x?token={k}") == "/x?token=…"
    assert f("/api/cli/tasks?scope=open&vhak=1") == "/api/cli/tasks?scope=open&vhak=1"   # Positivkontrolle


def test_access_log_enthaelt_nie_einen_agenten_schluessel(caplog):
    import agent.server  # noqa: F401  (installiert den Filter beim Import)

    k = _key()
    lg = logging.getLogger("uvicorn.access")
    with caplog.at_level(logging.INFO, logger="uvicorn.access"):
        lg.info('%s - "%s %s HTTP/%s" %d', "1.2.3.4:5", "GET", f"/api/cli/tasks?key={k}&scope=open", "1.1", 200)
        lg.info(f"GET /api/cli/tasks/{k} 401")
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert k not in text and k[len("vhak_"):] not in text
    assert "/api/cli/tasks?key=vhak_…&scope=open" in text     # Positivkontrolle: Zeile bleibt lesbar
