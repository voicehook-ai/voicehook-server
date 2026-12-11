"""E2E (echter lokaler livekit-server): Status-Takt mit simuliertem Operator.

Produktentscheidung 08.10.2026: Delta sagt im gewählten Takt in Sprechpausen, was der Agent gerade macht.
Aufbau wie multi_operator_routing.py:
- eigener livekit-server (Port 7992), "voice-ai" = echte relay.build_relay_handlers an einem
  echten rtc.Room, Ticker wie im Worker (status_takt_tick); nur die Sprachausgabe ist eine
  Attrappe (FakeSession + generate_reply), kein bezahlter TTS/LLM
- Operator "claude-x" (vh.name Claude) schickt operator.say (Begrüßung), operator.status und
  operator.activity über den Datenkanal
Takt verkürzt: VOICEHOOK_STATUS_TAKT_MINUTE_S=3, VOICEHOOK_STATUS_TAKT_QUIET_S=0.3, VOICEHOOK_STATUS_TAKT_ASK_QUIET_S=0.5.
Ablauf: Begrüßung -> Frage genau einmal -> Nutzer "Jede Minute." -> Bestätigung, keine
LLM-Antwort -> Board doing -> Ansage über Delta-Turn (Instruktion mit genau dieser Info) ->
nächster Takt ohne Neues still -> neue Activity-Zeile -> Ansage nur mit der neuesten Zeile ->
Barge-in bricht ab, nie wiederholt -> Operator-Say hat Vorrang.
Lauf: python3 tests/e2e/status_takt.py   (Exit 0 = grün)
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "apps"))
os.environ.setdefault("VOICEHOOK_STATUS_TAKT_MINUTE_S", "3")
os.environ.setdefault("VOICEHOOK_STATUS_TAKT_QUIET_S", "0.3")
os.environ.setdefault("VOICEHOOK_STATUS_TAKT_ASK_QUIET_S", "0.5")   # Frage erst bei Operator-Ruhe (#204, Standard 8 s)

import multi_operator_routing as mo  # noqa: E402
from livekit import rtc  # noqa: E402
from livekit.agents import StopResponse  # noqa: E402

from agent.relay import RelayAgent, build_relay_handlers, topic_dispatch  # noqa: E402
from agent.statustakt import CONFIRM, TAKT_MARK, question, say_instruction  # noqa: E402
from agent.tests.test_status_takt import TaktSession  # noqa: E402

PORT = 7992
mo.PORT, mo.URL, mo.ROOM = PORT, f"ws://127.0.0.1:{PORT}", "statustakt-e2e"


async def main() -> int:
    worker = rtc.Room()
    await worker.connect(mo.URL, mo._token("voice-ai"))
    session = TaktSession()
    session.agent_state = "listening"
    agent = RelayAgent(instructions="x", speakers=None)

    async def _noop(*_a, **_k) -> None:  # noqa: ANN002, ANN003
        return None
    agent.update_instructions = _noop
    handlers = build_relay_handlers(session, agent, room=worker, say_quiet=0.05, hold_s=30)
    routes = topic_dispatch(handlers)

    @worker.on("data_received")
    def _data(pkt: rtc.DataPacket) -> None:
        h = routes.get(pkt.topic)
        if h is not None:
            asyncio.create_task(h(pkt))

    async def _ticker() -> None:  # wie worker._takt_tick, schneller
        while True:
            await asyncio.sleep(0.1)
            handlers.status_takt_tick()
    tick = asyncio.create_task(_ticker())

    claude = mo.Op("claude-x", "Claude", "opus-5-5")
    await claude.join()
    await mo._until(lambda: len(worker.remote_participants) == 1)
    await handlers.on_agent_presence(True, "Claude", operators=["claude-x"])
    results: list[tuple[str, bool, str]] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        results.append((name, ok, detail))

    def finish_last() -> None:
        session.handles[-1].finish()
        session.listeners["agent_state_changed"](SimpleNamespace(old_state="speaking",
                                                                 new_state="listening"))

    def updates() -> list[str]:
        return [h.instructions for h in session.replies if (h.instructions or "").startswith(TAKT_MARK)]

    async def pub(topic: str, payload: dict) -> None:
        await claude.room.local_participant.publish_data(json.dumps(payload).encode(),
                                                         topic=topic, reliable=True)

    # 1. Begrüßung, dann genau einmal die Frage
    await claude.say("Hallo, hier ist Claude.", 1)
    await mo._until(lambda: len(session.handles) == 1)
    await asyncio.sleep(0.5)
    check("keine Frage während der Begrüßung", session.said == ["Hallo, hier ist Claude."],
          json.dumps(session.said, ensure_ascii=False))
    finish_last()
    ok = await mo._until(lambda: question("Claude") in session.said, 3)
    check("Frage nach der Begrüßung", ok, json.dumps(session.said, ensure_ascii=False))
    finish_last()
    # 2. Antwort per Code: Bestätigung, keine LLM-Antwort
    try:
        await agent.on_user_turn_completed(None, new_message=SimpleNamespace(text_content="Jede Minute."))
        stopped = False
    except StopResponse:
        stopped = True
    check("Umstellung ohne LLM-Antwort + Bestätigung", stopped and session.said[-1] == CONFIRM["minute"],
          json.dumps(session.said[-2:], ensure_ascii=False))
    finish_last()
    # 3. Board + Feed über den Datenkanal, Ansage im nächsten Takt über Delta
    await pub("operator.activity", {"lines": ["10:00:01 Read: relay.py"]})
    await asyncio.sleep(0.2)
    await pub("operator.status", {"doing": "baut den Status-Takt", "open": ["Doku"], "done": []})
    ok = await mo._until(lambda: len(updates()) == 1, 5)
    check("Ansage über Delta-Turn mit Board doing", ok and updates() == [
        say_instruction("doing", "baut den Status-Takt", "Claude")], json.dumps(updates(), ensure_ascii=False))
    check("nie roh an die TTS", not any("Status-Takt" in t and not t.startswith(TAKT_MARK)
                                        for t in session.said), json.dumps(session.said, ensure_ascii=False))
    finish_last()
    await asyncio.sleep(3.3)
    check("nächster Takt ohne Neues still", len(updates()) == 1, str(len(updates())))
    # 4. neue Zeilen: nur die neueste
    await pub("operator.activity", {"lines": ["10:00:01 Read: relay.py", "10:00:09 Bash: Running tests",
                                              "10:00:12 Bash: Sending deploy to JEV"]})
    ok = await mo._until(lambda: len(updates()) == 2, 5)
    check("nur die neueste Zeile", ok and updates()[-1] == say_instruction(
        "activity", "Sending deploy to JEV", "Claude") and "Running tests" not in updates()[-1],
        json.dumps(updates()[-1:], ensure_ascii=False))
    # 5. Barge-in: abbrechen, nie wiederholen
    upd = session.handles[-1]
    session.user("speaking")
    check("Barge-in bricht ab", upd.done() and upd.interrupted)
    session.user("listening")
    await asyncio.sleep(3.5)
    check("abgebrochene Ansage nicht wiederholt", len(updates()) == 2, str(len(updates())))
    # 6. Operator-Say hat Vorrang vor einer laufenden Ansage
    await pub("operator.status", {"doing": "schreibt die Doku", "done": ["Status-Takt"]})
    ok = await mo._until(lambda: len(updates()) == 3, 8)
    upd = session.handles[-1]
    await claude.say("Kurze Rückfrage an dich.", 2)
    await mo._until(lambda: upd.done(), 3)
    check("Operator-Say verdrängt Ansage", ok and upd.interrupted, f"ok={ok} int={upd.interrupted}")
    sc = claude.topic("operator.say_status")
    check("Positivkontrolle: say_status kommt beim Operator an", bool(sc), json.dumps(sc))

    tick.cancel()
    for r in (claude.room, worker):
        await r.disconnect()
    w = max(len(n) for n, _o, _d in results)
    print(f"{'Check'.ljust(w)} | Ergebnis")
    for n, ok, d in results:
        print(f"{n.ljust(w)} | {'PASS' if ok else 'FAIL'}" + ("" if ok else f"  {d}"))
    return 0 if all(ok for _n, ok, _d in results) else 1


def run() -> int:
    cfg = (f"port: {PORT}\nrtc:\n  tcp_port: {PORT + 1}\n  port_range_start: 51200\n"
           f"  port_range_end: 51300\n  use_external_ip: false\nkeys:\n  {mo.KEY}: {mo.SECRET}\n")
    srv = subprocess.Popen([mo._server_bin(), "--bind", "127.0.0.1", "--config-body", cfg],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        mo._wait_port(PORT)
        return asyncio.run(main())
    finally:
        srv.terminate()
        with contextlib.suppress(subprocess.TimeoutExpired):
            srv.wait(5)
        if srv.poll() is None:
            srv.kill()
        time.sleep(0)


if __name__ == "__main__":
    sys.exit(run())
