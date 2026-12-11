"""Aus Status-/Feed-Text entsteht NIE automatisch eine Karte (Produktentscheidung 26.10.2026, Karten 19/27/28).
Karten nur per explizitem decide mit Frage und context. Worker-Verdrahtung, Fake-Modell/-Uhr."""
import asyncio
import json

from agent import question_check as qc
from agent import worker as wk

from .test_question_check import FakeModel, _rpc, _setup

LINE = "Funnel-Schrittdauern: wartet auf Inhabers Ja zur Ergänzung der Datenschutzerklärung"


def _worker_net(monkeypatch, x):
    monkeypatch.setenv("GOOGLE_API_KEY", "test")
    monkeypatch.setenv("VOICEHOOK_QCHECK", "on")
    monkeypatch.setattr(qc, "gemini_classifier", lambda model=None: FakeModel())
    net = wk._build_qnet(x.hub.room, x.hub, None, False)
    net.min_gap_s = 0.0
    net.stable_s = 0.0
    net.clock = x.clock
    return net


def test_open_entry_waiting_for_olivers_ja_creates_no_card(monkeypatch):
    async def go():
        x = _setup()
        net = _worker_net(monkeypatch, x)
        net.on_packet("operator.status", "dev2-bridge",
                      json.dumps({"doing": "", "open": [LINE], "done": []}).encode())
        await net.drain()
        x.clock.t += 600
        await net.sweep()
        await net.sweep()
        assert not x.hub.board.items
    asyncio.run(go())


def test_explicit_decide_with_question_and_context_creates_card():
    async def go():
        x = _setup()
        out = await _rpc(x.hub, "dev2-bridge", {
            "question": "Soll die Datenschutzerklärung um die Funnel-Schrittdauern ergänzt werden?",
            "context": "Neue Messung der Schrittdauern im Funnel; Text fehlt in der Erklärung."})
        assert out["ok"] is True
        (it,) = x.hub.board.items.values()
        assert it.question.startswith("Soll die Datenschutzerklärung") and not it.auto
    asyncio.run(go())
