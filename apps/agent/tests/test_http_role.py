"""Abnahme-HTTP (Karte XXXXXXXX, Team 09.11.): eine zweite HTTP-Instanz mit VOICEHOOK_HTTP_ROLE=abnahme
startet keinen einzigen Prod-Startjob (Bridge-Restore, Pods, Anrufe, SMS, Janitor ...) und keinen
Redispatch. Ohne Rolle laufen alle wie bisher (Prod unverändert). Je Job einzeln geprüft."""
import asyncio

import pytest

from agent import server

JOBS = ["_restore_bridge_sessions", "_ledger_retention", "_power_gpu_watcher", "_funnel_retention",
        "_helper_liveness", "_kanban_orphans", "_scheduled_calls", "_selfhost_gpu", "_sms_sender",
        "_sip_dialer"]


def test_alle_startjobs_sind_erfasst():
    assert sorted(server.STARTUP_JOBS) == sorted(JOBS)
    hooks = [h.__name__ for h in server.app.router.on_startup]
    for name in JOBS:
        assert hooks.count(name) == 1, name
    # kein Startjob hängt ungeschützt am App-Start (nur die geschützten und der MCP-Endpunkt)
    unguarded = [h for h in server.app.router.on_startup
                 if h.__name__ not in JOBS and "startup" not in h.__name__]
    assert unguarded == [], [h.__name__ for h in unguarded]


def _run(monkeypatch, name: str, role: str | None) -> list[str]:
    called: list[str] = []

    async def spy() -> None:
        called.append(name)

    monkeypatch.setitem(server.STARTUP_JOBS, name, spy)
    if role is None:
        monkeypatch.delenv("VOICEHOOK_HTTP_ROLE", raising=False)
    else:
        monkeypatch.setenv("VOICEHOOK_HTTP_ROLE", role)
    hook = next(h for h in server.app.router.on_startup if h.__name__ == name)
    asyncio.run(hook())
    return called


@pytest.mark.parametrize("name", JOBS)
def test_abnahme_startet_den_job_nicht(monkeypatch, name):
    assert _run(monkeypatch, name, "abnahme") == []
    assert _run(monkeypatch, name, " Abnahme ") == []


@pytest.mark.parametrize("name", JOBS)
def test_ohne_rolle_startet_der_job_wie_bisher(monkeypatch, name):
    assert _run(monkeypatch, name, None) == [name]
    assert _run(monkeypatch, name, "") == [name]
    assert _run(monkeypatch, name, "prod") == [name]


def test_redispatch_nicht_in_abnahme(monkeypatch):
    import agent.__main__ as m
    import agent.redispatch as rd

    calls = []
    monkeypatch.setattr(rd, "start_background", lambda: calls.append(1))
    monkeypatch.setenv("VOICEHOOK_HTTP_ROLE", "abnahme")
    m._start_redispatch()
    assert calls == []
    monkeypatch.delenv("VOICEHOOK_HTTP_ROLE")
    m._start_redispatch()
    assert calls == [1]
