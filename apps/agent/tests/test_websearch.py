"""websearch.py: Anbieter-Wahl, Parser, Format, Drosselung/429 (ohne Netz)."""
from __future__ import annotations

import asyncio

from agent import websearch as ws


def test_provider_nach_key(monkeypatch):
    monkeypatch.delenv(ws.ENV_TAVILY, raising=False)
    monkeypatch.delenv(ws.ENV_BRAVE, raising=False)
    assert ws.provider() is None and ws.make_tool() is None
    monkeypatch.setenv(ws.ENV_BRAVE, "k")
    assert ws.provider() == "brave"
    monkeypatch.setenv(ws.ENV_TAVILY, "t")
    assert ws.provider() == "tavily"


def test_format_kurz_mit_quelle():
    hits = ws.parse_brave({"web": {"results": [
        {"title": "Canberra", "url": "https://www.example.org/a", "description": "x " * 400},
        {"title": "B", "url": "https://b.de", "description": "kurz"},
        {"title": "C", "url": "https://c.de", "description": "c"},
        {"title": "D", "url": "https://d.de", "description": "d"}]}})
    out = ws.format_hits(hits)
    assert out.count("\n") == 2 and "(example.org)" in out and len(out.splitlines()[0]) < 460
    assert ws.format_hits([]) == ws.NO_RESULT


class _Resp:
    def __init__(self, status, data):
        self.status, self._data = status, data

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    def raise_for_status(self):
        if self.status >= 400:
            raise RuntimeError(self.status)

    async def json(self):
        return self._data


class _Http:
    def __init__(self, statuses):
        self.statuses, self.calls = list(statuses), 0

    def get(self, *a, **k):
        self.calls += 1
        st = self.statuses.pop(0)
        return _Resp(st, {"web": {"results": [{"title": "T", "url": "https://t.de", "description": "ok"}]}})


def test_brave_retry_bei_429(monkeypatch):
    monkeypatch.delenv(ws.ENV_TAVILY, raising=False)
    monkeypatch.setenv(ws.ENV_BRAVE, "k")
    monkeypatch.setattr(ws, "MIN_GAP_S", 0.0)
    http = _Http([429, 200])
    out = asyncio.run(ws.search("frage", http=http))
    assert http.calls == 2 and "T (t.de): ok" in out


def test_fehler_wird_satz(monkeypatch):
    monkeypatch.delenv(ws.ENV_TAVILY, raising=False)
    monkeypatch.setenv(ws.ENV_BRAVE, "k")
    monkeypatch.setattr(ws, "MIN_GAP_S", 0.0)
    assert asyncio.run(ws.search("frage", http=_Http([500]))) == ws.FAILED
