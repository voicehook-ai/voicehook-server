"""E2E leerer Aktivitäts-Feed (Produktentscheidung 10.10.2026, Raum 4QEC: Agent setzte status, nie
activity, das Aktivitäts-Panel blieb leer).

Echter lokaler livekit-server, echter Agent-Server (apps/agent/server.py: /api/bridge und
/mcp über HTTP), echter livekit-client im Browser. Zwei Agenten: Claude über die REST-Bridge,
Codex über MCP. Geprüft bei 1280 (390: Bildschirmfoto des Log-Sheets):

  joined    gleich nach dem Join zeigt das Log-Panel je Agent "<Label> ist dazugekommen"
  remind    Claude (keine activity): next bei 15 s ohne stale_error, nach 30 s stale_error mit
            activity_missing und "Send an activity line now", das nächste next ohne (Drossel)
  none      Codex (activity gleich nach dem Join): nach 30 s kein stale_error
  leave     Claude geht: sein Abschnitt verschwindet und bleibt weg (5 s), Codex bleibt
0 Console-Errors.

Lauf: python3 tests/e2e/activity_joined_ui.py [shot_dir]   (Exit 0 = grün, ~60 s)
Env wie multi_operator_ui.py (LIVEKIT_SERVER_BIN).
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "apps"))
import multi_operator_ui as mo  # noqa: E402

INVITE_SECRET = "e2e-activity-joined-secret"
LOG_JS = """() => { const p = document.getElementById('vh-opp-log'); if (!p || p.hidden) return null;
  return [...p.querySelectorAll('.vh-opp-sec')].map(s => ({
    who: s.querySelector('.vh-opp-who').firstChild.textContent,
    lines: [...s.querySelectorAll('.vh-opp-l')].map(e => e.textContent) })); }"""


def _start_server(lk_url: str) -> str:
    """Agent-Server im eigenen Thread gegen den lokalen livekit-server."""
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    os.environ.update(LIVEKIT_URL=lk_url, LIVEKIT_API_KEY=mo.KEY, LIVEKIT_API_SECRET=mo.SECRET,
                      INVITE_SECRET=INVITE_SECRET, VH_REQUIRE_OPERATOR_INVITE="1",
                      VH_BRIDGE_EGRESS_NETS="127.0.0.0/8,::1/128",
                      VOICEHOOK_STATE_DIR=tempfile.mkdtemp(prefix="vh-e2e-state-"))
    import uvicorn

    from agent import server as srv

    srv._room_has_human = lambda room: True
    srv._ensure_room = lambda room: None
    srv._ensure_agent_dispatched = lambda *a, **k: None
    server = uvicorn.Server(uvicorn.Config(srv.app, host="127.0.0.1", port=port, log_config=None))
    threading.Thread(target=server.run, daemon=True).start()
    base = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            urllib.request.urlopen(base + "/healthz", timeout=1)
            return base
        except Exception:  # noqa: BLE001
            time.sleep(0.1)
    raise SystemExit("agent server not up")


class Api:
    def __init__(self, base: str) -> None:
        from agent.tokens import mint_invite

        self.base = base
        self.invite_url = f"https://voicehook.ai/r/{mo.ROOM}?invite={mint_invite(mo.ROOM, 600, secret=INVITE_SECRET)}"

    def post(self, path: str, body: dict, sess: str | None = None) -> dict:
        h = {"content-type": "application/json", **({"authorization": f"Bearer {sess}"} if sess else {})}
        req = urllib.request.Request(self.base + path, data=json.dumps(body).encode(), method="POST", headers=h)
        return json.loads(urllib.request.urlopen(req, timeout=60).read())

    def next(self, sess: str) -> dict:
        req = urllib.request.Request(self.base + "/api/bridge/next?timeout=0", headers={"authorization": f"Bearer {sess}"})
        return json.loads(urllib.request.urlopen(req, timeout=30).read())

    def mcp(self, name: str, args: dict) -> dict:
        req = urllib.request.Request(self.base + "/mcp", method="POST", data=json.dumps({
            "jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}}).encode(),
            headers={"content-type": "application/json", "accept": "application/json, text/event-stream",
                     "mcp-protocol-version": "2025-06-18"})
        b = urllib.request.urlopen(req, timeout=70).read().decode()
        msgs = [json.loads(x[5:]) for x in b.splitlines() if x.startswith("data:")] or [json.loads(b)]
        r = [m for m in msgs if "result" in m][-1]["result"]
        if r.get("isError"):
            raise AssertionError(("mcp error", name, r["content"][0]["text"]))
        return r["structuredContent"]


def _log(page) -> dict:
    return {s["who"]: s["lines"] for s in (page.evaluate(LOG_JS) or [])}


def run(shot_dir: str | None) -> int:
    proc, lk_url, tmp = mo._start_lk()
    web, base = mo._serve(lk_url)
    api = Api(_start_server(lk_url))
    peers = mo.Peers(lk_url)
    errors: list[str] = []
    res: dict = {}
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
            ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": 1280, "height": 800})
            page = ctx.new_page()
            page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e: errors.append(str(e)))
            mo._route(page, lk_url)
            page.goto(base + f"/r/{mo.ROOM}?go=1")
            page.wait_for_selector("#vh-join-gate", timeout=15000)
            page.click("#vh-join-gate")
            mo._wait(page, "() => window.lkRoom && window.lkRoom.state === 'connected'", 15000)
            peers.run(peers._join(mo.WORKER, agent=True))   # Worker-Ersatz (Delta), sonst beendet der Browser den Call
            page.evaluate("""() => { window.__acts = []; lkRoom.on('dataReceived', (p, part, k, topic) => {
              if (topic === 'operator.activity') window.__acts.push([part && part.identity, part && part.attributes && part.attributes['vh.role'], Date.now()]); });
              lkRoom.on('participantConnected', (pp) => window.__acts.push(['CONNECTED', pp.identity, Date.now()]));
              lkRoom.on('participantDisconnected', (pp) => window.__acts.push(['DISCONNECTED', pp.identity, Date.now()])); }""")
            t0 = time.monotonic()
            page.evaluate("() => window.__acts.push(['T0', '', Date.now()])")
            claude = api.post("/api/bridge/join", {"invite_url": api.invite_url, "label": "Claude", "model": "opus-5-5",
                                                    "quiet": True})
            codex = api.mcp("join", {"invite_url": api.invite_url, "name": "Codex", "model": "gpt-6"})
            api.mcp("activity", {"session": codex["session"], "text": "liest den Code"})
            res["instructions_has_activity"] = "activity-Zeile" in codex["instructions"]
            mo._wait(page, "() => !document.getElementById('btn-vh-log').hidden", 10000)
            page.click("#btn-vh-log")
            try:
                mo._wait(page, f"() => {{ const l = ({LOG_JS})(); return l && l.length === 2 && l.every(s => s.lines.length); }}", 8000)
            except Exception:
                raise AssertionError(("panel", page.evaluate(LOG_JS), page.evaluate("() => window.__acts"))) from None
            res["panel_after_s"] = round(time.monotonic() - t0, 1)
            log = _log(page)
            res["log"] = log
            assert any(x == "Claude ist dazugekommen" for x in log["Claude"]), log
            assert "Codex ist dazugekommen" in log["Codex"] and "note: liest den Code" in log["Codex"], log
            if shot_dir:
                page.screenshot(path=f"{shot_dir}/activity_joined_1280.png")
            # 15 s: noch keine Erinnerung
            while time.monotonic() - t0 < 15:
                time.sleep(0.5)
            n15 = api.next(claude["session"])
            res["claude_15s_stale_error"] = "stale_error" in n15
            assert "stale_error" not in n15, n15
            while time.monotonic() - t0 < 31:
                time.sleep(0.5)
            n31 = api.next(claude["session"])
            e = n31.get("stale_error") or {}
            res["claude_31s"] = {"activity_missing": e.get("activity_missing"), "msg_start": (e.get("message") or "")[:44]}
            assert e.get("activity_missing") is True and e["message"].startswith("Send an activity line now"), n31
            assert "stale_error" not in api.next(claude["session"]), "Drossel"
            ncx = api.mcp("next", {"session": codex["session"], "timeout": 0})
            res["codex_31s_stale_error"] = "stale_error" in ncx
            assert "stale_error" not in ncx, ncx
            # 390: Log-Sheet (Bildschirmfoto)
            if shot_dir:
                page.set_viewport_size({"width": 390, "height": 844})
                page.wait_for_timeout(800)
                page.screenshot(path=f"{shot_dir}/activity_joined_390.png")
                page.set_viewport_size({"width": 1280, "height": 800})
                page.wait_for_timeout(800)
            # leave: Claude verschwindet und bleibt weg
            api.post("/api/bridge/leave", {}, claude["session"])
            try:
                mo._wait(page, f"() => {{ const l = ({LOG_JS})(); return l && l.length === 1; }}", 8000)
            except Exception:
                dbg = []
                for _ in range(4):
                    dbg.append(page.evaluate("""() => ({ rp: [...lkRoom.remoteParticipants.keys()],
                      chips: [...document.querySelectorAll('#vh-presence .vh-pres-chip[data-slot=agent]')].map(e => e.textContent),
                      log: [...document.querySelectorAll('#vh-opp-log .vh-opp-who')].map(e => e.textContent) })"""))
                    time.sleep(5)
                raise AssertionError(("leave", dbg, page.evaluate("() => window.__acts"))) from None
            time.sleep(5)
            log2 = _log(page)
            res["after_leave"] = sorted(log2)
            assert sorted(log2) == ["Codex"], log2
            if shot_dir:
                page.screenshot(path=f"{shot_dir}/activity_joined_after_leave_1280.png")
            api.mcp("leave", {"session": codex["session"]})
            browser.close()
    except AssertionError as ex:
        res["FAIL"] = str(ex)[:400]
    finally:
        peers.run(peers.close())
        web.shutdown()
        proc.terminate()
        shutil.rmtree(tmp, ignore_errors=True)
    res["console_errors"] = errors
    print(json.dumps(res, ensure_ascii=False, indent=1))
    ok = "FAIL" not in res and not errors
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    d = sys.argv[1] if len(sys.argv) > 1 else None
    if d:
        Path(d).mkdir(parents=True, exist_ok=True)
    sys.exit(run(d))
