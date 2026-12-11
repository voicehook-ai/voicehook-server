"""Delta 2, Block 2: client.audio.stats (Wiedergabe-Zahlen des Browsers) als eine Logzeile, wie im alten Worker."""

from __future__ import annotations

import inspect
import json
import logging
from types import SimpleNamespace

from agent.delta2 import worker

from .test_client_audio import GOOD


def _p(ident, **attrs):  # noqa: ANN001, ANN202
    return SimpleNamespace(identity=ident, kind=0, attributes=dict(attrs))


def test_mensch_eine_logzeile_nur_kennzahlen(caplog):
    caplog.set_level(logging.INFO, logger="voicehook.delta2")
    assert worker.audio_stats("raum-1", _p("gast-1"), json.dumps(GOOD).encode()) is True
    lines = [r.getMessage() for r in caplog.records]
    assert len(lines) == 1 and "raum-1" in lines[0] and "gast-1" in lines[0]


def test_agent_und_unsinn_kein_log(caplog):
    caplog.set_level(logging.INFO, logger="voicehook.delta2")
    agent = _p("claude-1", **{"vh.role": "agent"})
    assert worker.audio_stats("raum-1", agent, json.dumps(GOOD).encode()) is False
    assert worker.audio_stats("raum-1", None, json.dumps(GOOD).encode()) is False
    assert worker.audio_stats("raum-1", _p("gast-1"), b"kein json") is False
    assert worker.audio_stats("raum-1", _p("gast-1"), json.dumps(dict(GOOD, recv=0)).encode()) is False
    assert caplog.records == []


def test_worker_verdrahtet_vor_der_agenten_pruefung():
    src = inspect.getsource(worker.entrypoint)
    assert src.index('topic == "client.audio.stats"') < src.index("sender not in st.agents")
    assert "audio_stats(room.name, p, pkt.data)" in src
