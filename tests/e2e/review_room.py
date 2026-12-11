"""E2E (headless Chromium + ECHTER lokaler API-Server, Fake-LiveKit): Review-Demo-Raum
(review_room.py) ohne Inhaber, so wie ein Reviewer ihn durchläuft.

  create   POST /api/admin/review-room (Bearer) -> room_url + agent_url, fester Slug
  open     Browser öffnet room_url (/r/<slug>?invite=..&lang=en&go=1) -> Ein-Tipp-Knopf ->
           GET /api/token 200 -> Delta dispatcht, CreateRoom mit vh.lang=en, Call verbunden
  mcp      offizieller MCP-Client auf /mcp: join(agent_url) -> say -> next (Nutzer-Turn
           kommt an) -> leave
  reopen   Call endet (Worker markiert ended) -> Agent-Join 409 "open the room link";
           Browser öffnet denselben Link erneut -> neuer Call im selben Raum (calls_today 2)
  revoke   DELETE /api/admin/review-room -> Browser 403, MCP-join 403
  logs     keine Einladung, kein Session-Handle, kein Admin-Key in einer Server-Logzeile
0 Console-Errors bis vor dem Widerruf (danach erwartet: 403).

Lauf: PYTHONPATH=apps python3 tests/e2e/review_room.py   (Exit 0 = grün)
Screenshots: VH_SHOTS=/verzeichnis (optional). Breite: VH_VIEW_W=390 (Default 1280).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))

import host_call_invite as hc  # noqa: E402  (setzt Server-Env, Fake-LiveKit im Browser, Web-Server)
from mcp import Client  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

from agent import bridge, freetier, review_room  # noqa: E402
from agent import server as srv  # noqa: E402

KEY = "e2e-admin-key-do-not-use"
os.environ["VOICEHOOK_LIVE_KEY"] = KEY
os.environ["VH_BRIDGE_EGRESS_NETS"] = "127.0.0.0/8"
ADMIN = {"Authorization": f"Bearer {KEY}"}
SHOTS = os.environ.get("VH_SHOTS")
VIEW_W = int(os.environ.get("VH_VIEW_W", "1280"))  # 390 / 320: Handy-Breiten

DISPATCHED: list[str] = []
CREATED: list[dict] = []
SAID: list[str] = []


class _LogSink(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        if not record.name.startswith(("httpx", "httpcore")):  # Client-Seite dieses Skripts
            self.lines.append(record.getMessage())


class FakeVoiceRoom:
    """Bridge-Room: Delta + Reviewer im Raum; 0,5 s nach dem Connect ein Nutzer-Turn,
    jedes operator.say kommt als gesprochenes Transkript zurück."""

    def __init__(self) -> None:
        self.handlers: dict[str, list] = {}
        self.remote_participants = {p.identity: p for p in (hc._Part("voice-ai-1", 4),
                                                            hc._Part("reviewer", 0))}
        self.metadata = CREATED[-1].get("metadata", "") if CREATED else ""
        self.local_participant = SimpleNamespace(publish_data=self._publish)

    def on(self, ev, cb=None):
        self.handlers.setdefault(ev, []).append(cb)
        return cb

    def _data(self, topic: str, payload: dict) -> None:
        pkt = SimpleNamespace(topic=topic, data=json.dumps(payload).encode(),
                              participant=SimpleNamespace(identity="voice-ai-1"))
        for cb in self.handlers.get("data_received", []):
            cb(pkt)

    async def connect(self, url, token, options=None) -> None:
        asyncio.get_running_loop().call_later(
            0.5, self._data, "transcript", {"role": "user", "text": "Hello, can you hear me?", "final": True})

    async def disconnect(self) -> None:
        return None

    async def _publish(self, data: bytes, reliable: bool = True, topic: str = "") -> None:
        if topic == "operator.say":
            text = json.loads(data).get("text", "")
            SAID.append(text)
            asyncio.get_running_loop().call_later(
                0.2, self._data, "transcript", {"role": "operator", "text": text, "final": True})


def _stub() -> None:
    hc._stub_livekit()
    srv._ensure_room = lambda room: CREATED.append(srv._create_room_body(room))
    srv._ensure_agent_dispatched = lambda room, *a, **k: DISPATCHED.append(room)
    review_room._delete_lk_room = lambda room: None
    bridge.ROOM_FACTORY = FakeVoiceRoom


def _data(res) -> dict:
    if res.is_error:
        return {"_error": " ".join(getattr(c, "text", "") for c in res.content)}
    return res.structured_content


async def _mcp_session(api: str, agent_url: str) -> dict:
    """join -> say -> next (Nutzer-Turn) -> leave, wie Claude über den Konnektor."""
    async with Client(f"{api}/mcp", mode="legacy") as c:
        j = _data(await c.call_tool("join", {"invite_url": agent_url, "name": "Claude",
                                              "model": "claude-opus-5-5"}))
        if "_error" in j:
            return {"join_error": j["_error"]}
        s = j["session"]
        say = _data(await c.call_tool("say", {"session": s, "text": "Hi, I'm Claude. I can hear you."}))
        user = None
        for _ in range(6):
            ev = _data(await c.call_tool("next", {"session": s, "timeout": 5}))
            if ev.get("type") == "user":
                user = ev
                break
        leave = _data(await c.call_tool("leave", {"session": s}))
        return {"join": j, "say": say, "user": user, "leave": leave, "session": s}


def _mcp(api: str, agent_url: str) -> dict:
    """Eigener Thread: Playwright-Sync hält in diesem Thread schon eine Event-Loop."""
    out: list[dict] = []
    t = threading.Thread(target=lambda: out.append(asyncio.run(_mcp_session(api, agent_url))))
    t.start()
    t.join(60)
    return out[0] if out else {"join_error": "MCP-Durchlauf hängt"}


def _shot(page, name: str) -> None:
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(SHOTS) / f"{name}.png"))


FREE_VISIBLE_JS = """() => { const el = document.querySelector('#vh-mode-info .vh-free-left');
  return !!el && !el.hidden && el.getClientRects().length > 0 && (el.textContent || '').length > 0; }"""


def _free_line_on_home(ctx, web: str) -> str:
    """Positivkontrolle: auf der Startseite (kein Review-Raum) ist die Zeile da."""
    page = ctx.new_page()
    try:
        page.goto(web + "/")
        page.wait_for_function("() => window.vhMeReady === true", timeout=10000)
        hc._wait(lambda: page.evaluate(FREE_VISIBLE_JS), "Gratis-Zeile auf der Startseite fehlt")
        return page.evaluate("() => document.querySelector('#vh-mode-info .vh-free-left').textContent")
    finally:
        page.close()


def _open_room(ctx, web: str, room_url: str, hits: list[str], errors: list[str], name: str):
    page = ctx.new_page()
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    u = urlparse(room_url)
    page.goto(f"{web}{u.path}?{u.query}")
    page.wait_for_selector("#vh-join-gate", timeout=10000)
    page.wait_for_function("() => window.vhMeReady === true", timeout=10000)
    assert not page.evaluate(FREE_VISIBLE_JS), "Gratis-/Aufladen-Zeile im Review-Raum sichtbar"
    _shot(page, f"{name}-gate")
    page.click("#vh-join-gate")
    page.wait_for_function("() => window.lkRoom && window.lkRoom.state === 'connected'", timeout=10000)
    _shot(page, f"{name}-call")
    return page


def main() -> int:  # noqa: PLR0915
    import httpx

    _stub()
    sink = _LogSink()
    logging.getLogger().addHandler(sink)
    logging.getLogger().setLevel(logging.DEBUG)
    api = hc._api_server()
    web = hc._web_server()
    results: list[tuple[str, bool, str]] = []
    step = "create"
    secrets: list[str] = [KEY]
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        ctx = browser.new_context(locale="en-US", permissions=["microphone"],
                                  viewport={"width": VIEW_W, "height": 800})
        hits: list[str] = []
        hc._route(ctx, api, hits)
        errors: list[str] = []
        try:
            r = httpx.post(f"{api}/api/admin/review-room", headers=ADMIN, json={"ttl_days": 60}, timeout=10)
            assert r.status_code == 200, r.text
            body = r.json()
            room, room_url, agent_url = body["room"], body["room_url"], body["agent_url"]
            secrets += [urlparse(room_url).query, urlparse(agent_url).query]
            assert room == review_room.DEFAULT_SLUG and body["active"]
            results.append(("create", True, f"Raum {room}, gültig bis {body['expires_at']}, "
                            f"Budget {body['budget']['month_cap_eur']} EUR/Monat, "
                            f"{body['budget']['day_cap_eur']} EUR/Tag"))

            step = "freeline"
            home = _free_line_on_home(ctx, web)
            results.append(("freeline", True, f"Startseite zeigt Gratis-Zeile ({home!r}), Review-Raum nicht"))

            step = "open"
            page = _open_room(ctx, web, room_url, hits, errors, "a")
            assert "/api/token" in hits, f"kein /api/token: {hits}"
            assert [room] == DISPATCHED, f"Delta nicht dispatcht: {DISPATCHED}"
            assert CREATED and json.loads(CREATED[-1].get("metadata", "{}")).get("vh.lang") == "en", CREATED
            results.append(("open", True, "Link im Browser -> Ein-Tipp -> Call verbunden, Delta dispatcht, "
                            "Raum Englisch"))

            step = "mcp"
            m = _mcp(api, agent_url)
            assert "join_error" not in m, m
            secrets.append(m["session"])
            assert m["join"]["room"] == room and m["join"]["lang"] == "en", m["join"]
            assert m["say"].get("ok") and SAID == ["Hi, I'm Claude. I can hear you."], (m["say"], SAID)
            assert m["user"] and m["user"]["text"] == "Hello, can you hear me?", m["user"]
            assert m["leave"].get("ok"), m["leave"]
            results.append(("mcp", True, "join(agent_url) lang=en -> say -> next (Nutzer-Turn) -> leave"))

            step = "reopen"
            page.click("#btn-vh-call")  # Auflegen
            hc._wait(lambda: page.evaluate("() => !window.lkRoom || window.lkRoom.state !== 'connected'"),
                     "Auflegen")
            page.close()
            freetier.mark_room_ended(room, "idle_no_human")  # wie der Worker beim Call-Ende
            m2 = _mcp(api, agent_url)
            assert "409" in m2.get("join_error", "") and "open the room link" in m2["join_error"], m2
            n_disp = len(DISPATCHED)  # Operator-Join dispatcht auch (idempotent, #42)
            page = _open_room(ctx, web, room_url, hits, errors, "b")
            assert freetier.room_ended(room) is None and len(DISPATCHED) == n_disp + 1, DISPATCHED
            st = httpx.get(f"{api}/api/admin/review-room", headers=ADMIN, timeout=10).json()
            assert st["limits"]["calls_today"] == 2, st
            m3 = _mcp(api, agent_url)
            assert "join_error" not in m3, m3
            secrets.append(m3["session"])
            assert not errors, f"Console-Errors: {errors}"
            results.append(("reopen", True, "nach Call-Ende: Agent 409 mit Hinweis; Link erneut -> "
                            "neuer Call (calls_today 2), Agent wieder drin; 0 Console-Errors"))

            step = "revoke"
            page.close()
            d = httpx.delete(f"{api}/api/admin/review-room", headers=ADMIN, timeout=10)
            assert d.status_code == 200 and d.json()["revoked"], d.text
            tok = httpx.get(f"{api}/api/token", params={"room": room, "identity": "gast-x",
                                                        "invite": urlparse(room_url).query.split("invite=")[1].split("&")[0]},
                            timeout=10)
            assert tok.status_code == 403 and "revoked" in tok.text, tok.text
            m4 = _mcp(api, agent_url)
            assert "403" in m4.get("join_error", "") and "revoked" in m4["join_error"], m4
            results.append(("revoke", True, "Widerruf: Raum-Link 403, MCP-join 403 (revoked)"))

            step = "logs"
            leaks = [ln for ln in sink.lines for s in secrets if s and s in ln]
            assert sink.lines and any("[review] rotated" in ln for ln in sink.lines), "Positivkontrolle"
            assert not leaks, f"Geheimnis im Log: {len(leaks)} Zeilen"
            results.append(("logs", True, f"{len(sink.lines)} Server-Logzeilen, 0 mit Einladung/Handle/Key"))
        except Exception as e:  # noqa: BLE001
            results.append((step, False, f"{e} | console={errors}"))
        finally:
            ctx.close()
            browser.close()
    ok = all(r[1] for r in results)
    for name, good, msg in results:
        print(f"[{'OK ' if good else 'ERR'}] {name}: {msg}")
    print("GRÜN" if ok else "ROT")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
