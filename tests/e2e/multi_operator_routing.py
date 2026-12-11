"""E2E (echter lokaler livekit-server): revise/say_status landen nur beim Besitzer.

Produktentscheidung 06.10.2026: "Heute bekommt Claude Revises mit DeepSeek-Text." Aufbau:
- eigener livekit-server (Port 7990, nicht 7880, damit parallele E2E nicht kollidieren)
- "voice-ai": echte relay.build_relay_handlers an einem echten rtc.Room; nur die
  Sprachausgabe ist eine Attrappe (FakeSession aus test_say_queue: Handles, die erst auf
  Befehl fertig sind), damit kein bezahlter TTS/LLM läuft
- zwei Operator-Teilnehmer wie CLI/Bridge: claude-x (vh.name Claude, vh.model opus-5-5)
  und deepseek-y (vh.name DeepSeek, vh.model v3), senden operator.say über den Datenkanal
Ablauf: Claude spricht, Claudes zweite und DeepSeeks erste warten, Claude schickt mode
revise -> Claudes wartende wird ersetzt, operator.revise kommt NUR bei claude-x an
(owner=claude-x, nur Claude-Text), die laufende wird nie abgebrochen, deepseek-y bekommt nur
eigene say_status. Positivkontrolle: say_status für DeepSeek kommt an; auf main rot.
Lauf: python3 tests/e2e/multi_operator_routing.py   (Exit 0 = grün)
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "apps"))

from livekit import api, rtc  # noqa: E402

from agent.relay import RelayAgent, build_relay_handlers, topic_dispatch  # noqa: E402
from agent.tests.test_say_queue import FakeSession  # noqa: E402

PORT = 7990
KEY, SECRET = "devkey", "secretsecretsecretsecretsecret0123"
URL = f"ws://127.0.0.1:{PORT}"
ROOM = "multiop-e2e"


def _server_bin() -> str:
    for c in (os.environ.get("LIVEKIT_SERVER_BIN"), shutil.which("livekit-server"),
              str(ROOT.parent / "lkbin" / "livekit-server")):
        if c and Path(c).exists():
            return c
    raise SystemExit("livekit-server nicht gefunden (LIVEKIT_SERVER_BIN)")


def _token(identity: str, attrs: dict | None = None, name: str | None = None) -> str:
    t = (api.AccessToken(KEY, SECRET).with_identity(identity)
         .with_grants(api.VideoGrants(room_join=True, room=ROOM)))
    if name:
        t = t.with_name(name)
    if attrs:
        t = t.with_attributes(attrs)
    return t.to_jwt()


def _wait_port(port: int, timeout: float = 15.0) -> None:
    end = time.time() + timeout
    while time.time() < end:
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                return
        time.sleep(0.2)
    raise SystemExit(f"livekit-server nicht erreichbar auf {port}")


class Op:
    def __init__(self, identity: str, name: str, model: str) -> None:
        self.identity, self.name, self.model = identity, name, model
        self.room = rtc.Room()
        self.got: list[tuple[str, dict]] = []

        @self.room.on("data_received")
        def _on(pkt: rtc.DataPacket) -> None:
            with contextlib.suppress(ValueError):
                self.got.append((pkt.topic, json.loads(pkt.data.decode())))

    async def join(self) -> None:
        await self.room.connect(URL, _token(self.identity, {"vh.role": "agent", "vh.name": self.name,
                                                             "vh.model": self.model}, self.name))

    async def say(self, text: str, seq: int, **kw) -> None:  # noqa: ANN003
        await self.room.local_participant.publish_data(
            json.dumps({"text": text, "_seq": seq, **kw}).encode(), topic="operator.say", reliable=True)

    def topic(self, t: str) -> list[dict]:
        return [d for tp, d in self.got if tp == t]


async def _until(cond, timeout: float = 5.0) -> bool:  # noqa: ANN001
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        await asyncio.sleep(0.05)
    return False


async def main() -> int:
    worker = rtc.Room()
    await worker.connect(URL, _token("voice-ai"))
    session = FakeSession()
    agent = RelayAgent(instructions="x")
    handlers = build_relay_handlers(session, agent, room=worker, say_quiet=0.05, hold_s=30)
    routes = topic_dispatch(handlers)

    @worker.on("data_received")
    def _data(pkt: rtc.DataPacket) -> None:
        h = routes.get(pkt.topic)
        if h is not None:
            asyncio.create_task(h(pkt))

    claude, deepseek = Op("claude-x", "Claude", "opus-5-5"), Op("deepseek-y", "DeepSeek", "v3")
    await claude.join()
    await deepseek.join()
    await _until(lambda: len(worker.remote_participants) == 2)
    attrs = {p.identity: dict(p.attributes) for p in worker.remote_participants.values()}
    results: list[tuple[str, bool, str]] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        results.append((name, ok, detail))

    check("Teilnehmer-Attribute", attrs.get("claude-x", {}).get("vh.model") == "opus-5-5"
          and attrs.get("deepseek-y", {}).get("vh.name") == "DeepSeek", json.dumps(attrs))

    await claude.say("Der Fix ist gebaut.", 1)                 # läuft
    await _until(lambda: len(session.handles) == 1)
    await claude.say("Der PR wartet auf dich.", 2)             # wartet
    await asyncio.sleep(0.2)
    await deepseek.say("DeepSeek hat eine Rückfrage.", 1)       # wartet
    await asyncio.sleep(0.3)
    await claude.say("Noch was Neues.", 3, mode="revise")       # ersetzt Claudes seq 2
    await _until(lambda: claude.topic("operator.revise"))
    await asyncio.sleep(0.5)

    rc, rd = claude.topic("operator.revise"), deepseek.topic("operator.revise")
    check("revise nur an Claude", len(rc) == 1 and rd == [], f"claude={len(rc)} deepseek={len(rd)}")
    check("revise owner + nur Claude-Text", bool(rc) and rc[0].get("owner") == "claude-x"
          and rc[0].get("unspoken") == ["Der PR wartet auf dich."]
          and "DeepSeek" not in rc[0].get("text", ""), json.dumps(rc[:1], ensure_ascii=False))
    sc, sd = claude.topic("operator.say_status"), deepseek.topic("operator.say_status")
    check("say_status Claude nur eigene", bool(sc) and all(s.get("owner") == "claude-x" for s in sc),
          json.dumps(sc))
    check("say_status DeepSeek nur eigene (Positivkontrolle: kommt an)",
          bool(sd) and all(s.get("owner") == "deepseek-y" for s in sd), json.dumps(sd))
    check("laufende Claude-Aussage nie abgebrochen", not session.handles[0].done()
          and not any(s["seq"] == 1 and s["state"] in ("replaced", "interrupted") for s in sc), json.dumps(sc))
    check("DeepSeek-Aussage nicht abgebrochen",
          not any(s.get("state") in ("replaced", "interrupted") for s in sd), json.dumps(sd))
    session.handles[0].finish()
    await _until(lambda: len(session.handles) == 2)
    session.handles[1].finish()
    await _until(lambda: len(session.handles) == 3)
    check("Reihenfolge", session.said == ["Der Fix ist gebaut.", "Noch was Neues.",
                                          "DeepSeek hat eine Rückfrage."], json.dumps(session.said))

    for r in (claude.room, deepseek.room, worker):
        await r.disconnect()
    w = max(len(n) for n, _o, _d in results)
    print(f"{'Check'.ljust(w)} | Ergebnis")
    for n, ok, d in results:
        print(f"{n.ljust(w)} | {'PASS' if ok else 'FAIL'}" + ("" if ok else f"  {d}"))
    return 0 if all(ok for _n, ok, _d in results) else 1


def run() -> int:
    cfg = (f"port: {PORT}\nrtc:\n  tcp_port: {PORT + 1}\n  port_range_start: 51000\n"
           f"  port_range_end: 51100\n  use_external_ip: false\nkeys:\n  {KEY}: {SECRET}\n")
    srv = subprocess.Popen([_server_bin(), "--bind", "127.0.0.1", "--config-body", cfg],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        _wait_port(PORT)
        return asyncio.run(main())
    finally:
        srv.terminate()
        try:
            srv.wait(5)
        except subprocess.TimeoutExpired:
            srv.kill()


if __name__ == "__main__":
    sys.exit(run())
