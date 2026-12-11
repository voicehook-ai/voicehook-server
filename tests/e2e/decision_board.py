"""E2E Decision Board (Produktentscheidung 10.10.2026): echter lokaler livekit-server, echter API-Server
(FastAPI-App mit Bridge und /mcp, in-process), echter livekit-client im Browser.

Teilnehmer
- Worker-Ersatz "agent-AJ_mo1" (Kind AGENT): echter decisions.Hub an einem echten rtc.Room
  (RPC vh.decide, Topics delta.decide / delta.decisions / operator.decision); ein Nutzer-Turn
  wird wie im Worker geroutet (Entscheidungsbefehl: Transkript nur an Menschen, fester Satz
  von Delta). Kein bezahlter STT/TTS/LLM.
- dev2 über REST (/api/bridge/join, /decide, /next), Claude über MCP (Tools join, decide, next).
- Mensch "Inhaber" im Browser (Join-Gate), weitere Menschen je Viewport.

Ablauf
  create    dev2 legt #1 (Optionen, Empfehlung) und #2 (ohne Optionen) an, Claude #3 (Optionen)
  ui        Knopf mit Zähler 3, Panel zeigt "#n · Label: Frage", Optionen als Pills, Empfehlung markiert
  version   Zeile "Stand fa816db · aktuell" unten im Panel (/api/version, Agenten ohne veraltete CLI)
  ask       Sprache "Daumen hoch" bei drei offenen: Delta fragt nach, KEIN Agent geweckt
  click     Daumen hoch auf #2 -> nur dev2 bekommt decision (by Inhaber); Option B auf #3 -> nur Claude
  voice     "Nummer eins Daumen runter" -> nur dev2 bekommt decision #1 down, Delta: "Nummer 1 für dev2: abgelehnt."
  positive  normaler Satz weckt beide Agenten (Positivkontrolle)
  rights    Claude löscht #1 von dev2 -> 403; zu lange Frage -> 422
  reload    Seite neu laden -> Verlauf (3 entschieden, by, Uhrzeit) wieder da
  layout    320/390/1280 x hell/dunkel x DE/EN, dazu 560 ohne Touch (neuer Mensch je Lauf, Replay): offen + Verlauf,
            Bounding-Boxen ohne Überlappung (Ring-Mitte, Dock/Bottom-Bar, Plus-Pill, Knopfreihe,
            Gate), 0 Console-Errors
  logs      kein Frage-/Options-/Namenstext in den Logs von API-Server und Worker-Ersatz

Lauf: python3 tests/e2e/decision_board.py [shot_dir]   (Exit 0 = grün)
Env: LIVEKIT_SERVER_BIN.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "apps"))
sys.path.insert(0, str(Path(__file__).parent))

import mobile_board_sheet as mb  # noqa: E402
import multi_operator_ui as mo  # noqa: E402

INVITE_SECRET = "e2e-decide-secret"
os.environ.update({
    "LIVEKIT_API_KEY": mo.KEY, "LIVEKIT_API_SECRET": mo.SECRET, "INVITE_SECRET": INVITE_SECRET,
    "VH_REQUIRE_OPERATOR_INVITE": "0", "VH_BRIDGE_EGRESS_NETS": "127.0.0.0/8",
    "VOICEHOOK_STATE_DIR": tempfile.mkdtemp(prefix="vh-dec-state-"),
    "VOICEHOOK_BRIDGE_STALE_ERROR_S": "0",
})

LOG = io.StringIO()
_h = logging.StreamHandler(LOG)
_h.setFormatter(logging.Formatter("%(name)s %(levelname)s %(message)s"))
logging.getLogger().addHandler(_h)
logging.getLogger().setLevel(logging.DEBUG)
for noisy in ("livekit", "httpx", "httpcore", "asyncio", "mcp", "sse_starlette", "uvicorn.access"):
    logging.getLogger(noisy).setLevel(logging.WARNING)

Q1, Q2, Q3 = "Hinweistext kurz oder lang?", "Soll ich den Fix gleich deployen?", "Welche Farbe für den Knopf?"
O1, O3 = ["kurz", "lang"], ["Teal", "Grau", "Weiß"]
Q4, Q5 = "Changelog heute oder morgen?", "Darf ich den alten Branch löschen?"
ANSWER = "lieber mittellang, mit Beispiel"
SECRETS = [Q1, Q2, Q3, Q4, Q5, "Hinweistext", "Changelog", "Teal", "Grau", "Inhaber", "mittellang"]
HUMAN = "Inhaber"


def _free() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


# ----- API-Server ---------------------------------------------------------------------
def start_api(lk_url: str) -> str:
    os.environ["LIVEKIT_URL"] = lk_url
    import uvicorn

    from agent import server as srv

    srv._ensure_agent_dispatched = lambda *a, **k: None
    srv._lk_http_url = lambda: lk_url.replace("ws://", "http://")
    port = _free()
    server = uvicorn.Server(uvicorn.Config(srv.app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.1)
    return f"http://127.0.0.1:{port}"


# ----- Worker-Ersatz mit echtem Hub -----------------------------------------------------
class Worker:
    def __init__(self, url: str) -> None:
        self.url = url
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()
        self.room = None
        self.hub = None
        self.said: list[str] = []

    def run(self, coro, timeout: float = 15.0):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    async def start(self) -> None:
        from livekit import rtc

        from agent.decisions import TOPIC_VOTE, Hub, chip_label
        from agent.participants import human_name
        from agent.worker import is_human, is_operator_agent

        self.room = rtc.Room()
        await self.room.connect(self.url, mo._token(mo.WORKER, agent=True))
        self.hub = Hub(self.room, is_human=is_human, is_operator=is_operator_agent,
                       human_label=human_name, agent_label=chip_label)
        assert self.hub.register()

        @self.room.on("data_received")
        def _data(pkt) -> None:  # noqa: ANN001
            if is_operator_agent(pkt.participant):
                self.hub.on_operator_packet(pkt.topic, pkt.participant.identity)
            if pkt.topic == TOPIC_VOTE:
                asyncio.ensure_future(self.hub.on_vote(pkt))

        @self.room.on("participant_connected")
        def _joined(p) -> None:  # noqa: ANN001
            if is_human(p):
                asyncio.ensure_future(self.hub.replay_to(p.identity))

        async def _tick() -> None:
            while True:
                await asyncio.sleep(1.0)
                self.hub.tick()
        asyncio.ensure_future(_tick())

    async def user_says(self, text: str) -> str | None:
        """Wie worker._on_user_transcript + RelayAgent.on_user_turn_completed (Normal-Modus)."""
        from agent.worker import human_identities

        cmd = self.hub.is_voice_command(text)
        kw = {"destination_identities": human_identities(self.room)} if cmd else {}
        seg = f"U_{int(time.time() * 1000)}"
        await self.room.local_participant.publish_data(
            json.dumps({"role": "user", "text": text, "final": True, "id": seg, "t": time.time(),
                        "speaker": HUMAN}).encode(), topic="transcript", reliable=True, **kw)
        if not cmd:
            return None
        sentence = self.hub.voice(text)
        self.said.append(sentence)
        await self.room.local_participant.publish_data(
            json.dumps({"role": "agent", "text": sentence, "final": True, "id": "A" + seg, "t": time.time(),
                        "speaker": "Delta"}).encode(), topic="transcript", reliable=True)
        return sentence


# ----- Agenten ------------------------------------------------------------------------
class Rest:
    def __init__(self, api: str) -> None:
        import httpx

        self.c = httpx.Client(base_url=api, timeout=70)
        self.h: dict = {}

    def join(self, label: str, identity: str) -> dict:
        r = self.c.post("/api/bridge/join", json={"room": mo.ROOM, "label": label, "model": "opus-5-5",
                                                  "identity": identity, "quiet": True})
        assert r.status_code == 200, r.text
        self.h = {"Authorization": f"Bearer {r.json()['session']}"}
        return r.json()

    def decide(self, **body) -> tuple[int, dict]:
        r = self.c.post("/api/bridge/decide", headers=self.h, json=body)
        return r.status_code, r.json()

    def next(self, timeout: float) -> dict:
        return self.c.get(f"/api/bridge/next?timeout={timeout}", headers=self.h).json()

    def drain(self) -> None:
        while self.next(0)["type"] != "timeout":
            pass


class Mcp:
    def __init__(self, api: str) -> None:
        self.url = f"{api}/mcp"
        self.h = None
        self.loop = asyncio.new_event_loop()   # Playwright (sync) belegt die Loop des Hauptthreads
        threading.Thread(target=self.loop.run_forever, daemon=True).start()

    def call(self, tool: str, args: dict) -> dict:
        from mcp import Client

        async def go():
            async with Client(self.url, mode="legacy") as c:
                res = await c.call_tool(tool, args)
                if res.is_error:
                    return {"_error": " ".join(getattr(x, "text", "") for x in res.content)}
                return res.structured_content
        return asyncio.run_coroutine_threadsafe(go(), self.loop).result(70)

    def join(self, label: str) -> dict:
        from agent.tokens import mint_invite

        inv = mint_invite(mo.ROOM, 900, secret=INVITE_SECRET)
        out = self.call("join", {"invite_url": f"https://voicehook.ai/r/{mo.ROOM}?invite={inv}",
                                 "label": label, "model": "claude-opus-5-5", "quiet": True})
        assert "session" in out, out
        self.h = out["session"]
        return out

    def decide(self, **kw) -> dict:
        return self.call("decide", {"session": self.h, **kw})

    def next(self, timeout: float) -> dict:
        return self.call("next", {"session": self.h, "timeout": timeout})

    def drain(self) -> None:
        while self.next(0).get("type") != "timeout":
            pass


# ----- Browser ------------------------------------------------------------------------
PANEL_JS = """() => { const p = document.getElementById('vh-opp-dec'); if (!p || p.hidden) return null;
  const its = [...p.querySelectorAll('.vh-dec-it')].map(e => ({ id: e.dataset.id, done: e.classList.contains('done'),
    q: e.querySelector('.vh-dec-q').textContent, yn: [...e.querySelectorAll('.vh-dec-th')].map(b => b.textContent), opts: [...e.querySelectorAll('.vh-dec-opt')].map(b => ({ t: b.textContent,
    rec: b.classList.contains('rec'), sel: b.classList.contains('sel') })), thumbs: e.querySelectorAll('.vh-dec-th').length,
    res: (e.querySelector('.vh-dec-res') || {}).textContent || '' }));
  return { title: p.querySelector('.vh-opp-ttl').textContent, items: its,
    badge: document.querySelector('#btn-vh-dec .vh-dec-n').hidden ? '' : document.querySelector('#btn-vh-dec .vh-dec-n').textContent }; }"""


E2E_COMMIT = "fa816db0123456789abcdef0123456789abcdef0"


def _route(page, lk_url: str, identity: str, name: str) -> None:
    api = {
        "/api/me": {"free": {"eur_left": 0.67, "eur_per_day": 0.3}, "balance_eur": None, "email_masked": None},
        "/api/free/remaining": {"enabled": True, "eur_left": 0.67, "eur_per_day": 0.3},
        "/api/host-call": {"token": mo._token(identity, name=name), "url": lk_url, "room": mo.ROOM, "identity": identity},
        "/api/live/status": {"available": False},
        "/api/billing/config": {"normal": 1.0, "live": 2.0},
        # Versions-Hinweis (version.py): Agenten treten per Bridge ohne CLI-Header bei -> aktuell
        "/api/version": {"ok": True, "server_version": "4.0.0-dev", "server_commit": E2E_COMMIT,
                         "cli_min": "0.14.1", "cli_latest": "0.14.3", "cli_update": "unknown"},
    }

    def handle(route):
        path = "/" + route.request.url.split("://", 1)[1].split("/", 1)[1].split("?")[0]
        body = api.get(path)
        if body is None:
            return route.fulfill(status=404, body="{}", content_type="application/json")
        return route.fulfill(status=200, body=json.dumps(body), content_type="application/json")
    page.route("**/api/**", handle)


def _errors(page) -> list[str]:
    errs: list[str] = []
    page.on("console", lambda m: errs.append(m.text) if m.type == "error" and "404" not in m.text else None)
    page.on("pageerror", lambda e: errs.append(str(e)))
    return errs


def _join_page(page, base: str) -> None:
    page.goto(base + f"/r/{mo.ROOM}?go=1")
    page.wait_for_selector("#vh-join-gate", timeout=15000)
    page.click("#vh-join-gate")
    page.wait_for_function("() => window.lkRoom && window.lkRoom.state === 'connected'", timeout=15000)


def _open_panel(page, phone: bool = False) -> None:
    page.wait_for_function("() => !document.getElementById('btn-vh-dec').hidden", timeout=10000)
    if page.evaluate("() => document.getElementById('vh-opp-dec').hidden"):
        if phone:   # Handy (10.10.): Tab Entscheidungen im Sheet unter dem Ring, Text-Knopf öffnet es
            if not page.evaluate("() => window.vhmState().open"):
                page.click("#vhm-text")
            page.click("#vhm-tab-dec")
        else:
            page.click("#btn-vh-dec")
    page.wait_for_function("() => !document.getElementById('vh-opp-dec').hidden", timeout=5000)


def _panel(page) -> dict:
    return page.evaluate(PANEL_JS)


def _until(fn, what: str, timeout: float = 8.0):
    end = time.time() + timeout
    last = None
    while time.time() < end:
        last = fn()
        if last:
            return last
        time.sleep(0.15)
    raise AssertionError(f"{what}: {last!r}")


class Check:
    def __init__(self) -> None:
        self.rows: list[tuple[str, bool, str]] = []

    def __call__(self, name: str, ok: bool, detail: str = "") -> None:
        self.rows.append((name, bool(ok), detail))
        if not ok:
            raise AssertionError(f"{name}: {detail}")


# ----- Ablauf -------------------------------------------------------------------------
def flow(browser, base, lk_url, api, worker, dev2: Rest, claude: Mcp, ck: Check, shots) -> dict:
    ctx = mb._context(browser, 1280, 800, "de", "dark", False)
    page = ctx.new_page()
    errs = _errors(page)
    _route(page, lk_url, mo.HOST, HUMAN)
    _join_page(page, base)
    dev2.join("dev2", "dev2-bridge")
    claude.join("Claude")
    dev2.drain()
    claude.drain()
    # create
    s1, d1 = dev2.decide(question=Q1, options=O1, recommend=0)
    s2, d2 = dev2.decide(question=Q2)
    d3 = claude.decide(question=Q3, options=O3, recommend=2)
    ck("create", s1 == s2 == 200 and (d1["number"], d2["number"], d3.get("number")) == (1, 2, 3), f"{d1} {d2} {d3}")
    # ui
    _open_panel(page)
    p = _until(lambda: (lambda x: x if x and len(x["items"]) == 3 else None)(_panel(page)), "3 Items im Panel")
    qs = [i["q"] for i in p["items"]]
    ck("ui", p["badge"] == "3" and qs == [f"#1 · dev2: {Q1}", f"#2 · dev2: {Q2}", f"#3 · Claude: {Q3}"]
       and [o["rec"] for o in p["items"][0]["opts"]] == [True, False] and p["items"][1]["opts"] == []
       and [i["thumbs"] for i in p["items"]] == [0, 2, 0] and p["items"][1]["yn"] == ["Ja", "Nein"],
       json.dumps(p, ensure_ascii=False))
    ver = _until(lambda: page.evaluate("() => { const e = document.querySelector('#vh-opp-dec .vh-dec-ver'); "
                                       "return e && !e.hidden ? e.textContent : null; }"), "Versionszeile")
    ck("version", ver == "Stand fa816db · aktuell", ver)
    if shots:
        page.screenshot(path=os.path.join(shots, "flow-1280-dark-de-open.png"))
    # ask: Nummer fehlt, drei offen
    sent = worker.run(worker.user_says("Daumen hoch"))
    n_dev2, n_cl = dev2.next(1.5), claude.next(1.5)
    ck("ask", sent == "Welche Nummer? Offen sind 1, 2 und 3." and n_dev2["type"] == "timeout"
       and n_cl.get("type") == "timeout", f"{sent} {n_dev2.get('type')} {n_cl.get('type')}")
    # click: Ja auf #2 (Ja/Nein-Frage)
    page.click(f".vh-dec-it[data-id='{d2['id']}'] .vh-dec-th.yes")
    ev = dev2.next(8)
    other = claude.next(1.5)
    ck("click-yes", ev.get("type") == "decision" and ev.get("number") == 2 and ev.get("verdict") == "yes"
       and ev.get("by") == HUMAN and ev.get("id") == d2["id"] and other.get("type") == "timeout", f"{ev} / {other.get('type')}")
    # change: derselbe Mensch ändert binnen 10 s (Eintrag bleibt oben mit "deine Wahl", Daumen markiert)
    hint = page.wait_for_selector(f".vh-dec-it[data-id='{d2['id']}'] .vh-dec-hint", timeout=5000).text_content()
    sel_up = page.evaluate(f"() => document.querySelector(\".vh-dec-it[data-id='{d2['id']}'] .vh-dec-th.yes\").classList.contains('sel')")
    if shots:
        page.screenshot(path=os.path.join(shots, "flow-1280-dark-de-change.png"))
    page.click(f".vh-dec-it[data-id='{d2['id']}'] .vh-dec-th.no")
    ev = dev2.next(8)
    ck("change-10s", "deine Wahl" in hint and "änderbar" in hint and sel_up and ev.get("type") == "decision"
       and ev.get("verdict") == "no" and ev.get("changed") is True and ev.get("number") == 2, f"{hint!r} {sel_up} {ev}")
    # click: Option B auf #3
    page.click(f".vh-dec-it[data-id='{d3['id']}'] .vh-dec-opt >> nth=1")
    ev = claude.next(8)
    other = dev2.next(1.5)
    ck("click-option", ev.get("type") == "decision" and ev.get("number") == 3 and ev.get("verdict") == "option"
       and ev.get("option") == 1 and ev.get("by") == HUMAN and other["type"] == "timeout", f"{ev} / {other['type']}")
    # Agenten sprechen danach -> fest (kein Ändern mehr)
    dev2.c.post("/api/bridge/say", headers=dev2.h, json={"text": "Alles klar, ich deploye."})
    claude.call("say", {"session": claude.h, "text": "Dann nehme ich Grau."})
    # voice: Optionsfrage mit "Daumen runter" -> Delta fragt nach Option, kein Ereignis
    sent = worker.run(worker.user_says("Daumen runter für Nummer eins"))
    a, b = dev2.next(1.5), claude.next(1.5)
    ck("voice-which", sent == "Welche Option für Nummer 1? A oder B, oder eine eigene Antwort."
       and a.get("type") == "timeout" and b.get("type") == "timeout", f"{sent} {a.get('type')} {b.get('type')}")
    # voice: eigene Antwort (nur per Sprache) -> nur dev2, verdict other mit Text
    sent = worker.run(worker.user_says(f"Nummer eins, eigene Antwort: {ANSWER}"))
    ev = dev2.next(8)
    other = claude.next(1.5)
    ck("voice-own-answer", sent == "Nummer 1 für dev2: eigene Antwort übermittelt." and ev.get("type") == "decision"
       and ev.get("number") == 1 and ev.get("verdict") == "other" and ev.get("text") == ANSWER
       and other.get("type") == "timeout", f"{sent} {ev} / {other.get('type')}")
    rows = page.evaluate("() => [...document.querySelectorAll('#vh-transcript .vh-tr-row')].map(r => r.textContent)")
    ck("voice-transcript", any("eigene Antwort" in r and "Inhaber" in r for r in rows)
       and any("Nummer 1 für dev2: eigene Antwort übermittelt." in r for r in rows), str(rows[-4:]))
    # positive control: normaler Satz weckt beide
    worker.run(worker.user_says("Wie weit seid ihr?"))
    a, b = dev2.next(8), claude.next(8)
    ck("positive", a.get("type") == "user" and b.get("type") == "user", f"{a.get('type')} {b.get('type')}")
    # rights
    r403 = claude.decide(id=d1["id"], delete=True)
    s422, b422 = dev2.decide(question="x" * 161)
    ck("rights", "403" in r403.get("_error", "") and s422 == 422 and "max 160" in b422["detail"], f"{r403} {b422}")
    # Verlauf im Panel
    p = _until(lambda: (lambda x: x if x and sum(i["done"] for i in x["items"]) == 3 else None)(_panel(page)), "Verlauf 3")
    # Klicks tragen den Namen; Sprache mit zwei Menschen im Raum: Sprecher unbekannt -> "per Sprache"
    res = {i["q"].split(":")[0]: i["res"] for i in p["items"]}
    # eigene Entscheidungen zeigt das Panel als "Du" (by_id = eigene Identität), decision.by bleibt der Name
    ck("history", p["badge"] == "" and "· Du ·" in res["#2 · dev2"] and res["#2 · dev2"].startswith("nein")
       and "· Du ·" in res["#3 · Claude"] and f"eigene Antwort: „{ANSWER}“" in res["#1 · dev2"]
       and "per Sprache" in res["#1 · dev2"]
       and any("Option B: Grau" in i["res"] for i in p["items"]),
       json.dumps(p, ensure_ascii=False))
    if shots:
        page.screenshot(path=os.path.join(shots, "flow-1280-dark-de-history.png"))
    # reload
    page.reload()
    page.wait_for_selector("#vh-join-gate", timeout=15000)
    page.click("#vh-join-gate")
    page.wait_for_function("() => window.lkRoom && window.lkRoom.state === 'connected'", timeout=15000)
    _open_panel(page)
    p = _until(lambda: (lambda x: x if x and sum(i["done"] for i in x["items"]) == 3 else None)(_panel(page)), "Reload Verlauf")
    ck("reload", len(p["items"]) == 3, json.dumps(p, ensure_ascii=False))
    # zwei offene für die Layout-Runde
    s4, d4 = dev2.decide(question=Q4, options=["heute", "morgen"], recommend=0)
    d5 = claude.decide(question=Q5)
    ck("more", s4 == 200 and d4["number"] == 4 and d5.get("number") == 5, f"{d4} {d5}")
    # show-Karte (Vorschau oben links, #267): darf sich mit Panel und Knopf nie überlappen
    sc = claude.call("show", {"session": claude.h, "text": "Zwei offene Punkte, Details im Panel.", "title": "Notiz"})
    ck("show-card", "seq" in sc, str(sc))
    SHOW_CB[0] = lambda: claude.call("show", {"session": claude.h, "text": "Zwei offene Punkte.", "title": "Notiz"})
    ck("flow-console", not errs, str(errs[:5]))
    return {"ctx": ctx, "page": page}


HIT_JS = """(sel) => { const p = document.querySelector('#vh-opp-dec'), pr = p.getBoundingClientRect();
  return [...document.querySelectorAll(sel)].filter(e => e.offsetParent).map((e, i) => {
    const b = e.getBoundingClientRect(), x = b.left + b.width / 2, y = b.top + b.height / 2;
    const hit = document.elementFromPoint(x, y);
    return { i, top: Math.round(b.top), bot: Math.round(b.bottom), inside: b.top >= pr.top - 0.5 && b.bottom <= pr.bottom + 0.5,
             hit: !!(hit && (hit === e || e.contains(hit))) }; }); }"""


def _swipe(cdp, x: float, y0: float, y1: float, n: int = 8) -> None:
    """Ein Finger wischt von y0 nach y1 (synthesizeScrollGesture scrollt headless nicht)."""
    cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": x, "y": y0}]})
    for i in range(1, n + 1):
        cdp.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [{"x": x, "y": y0 + (y1 - y0) * i / n}]})
        time.sleep(0.016)
    cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})


def _touch_reach(page, pan: dict) -> dict:
    """Sheet per echter Touch-Wischgeste (CDP dispatchTouchEvent) Schritt für Schritt nach
    unten scrollen; jedes Bedienelement muss irgendwann ganz im Panel und oben liegen."""
    cdp = page.context.new_cdp_session(page)
    sel = "#vh-opp-dec .vh-dec-th, #vh-opp-dec .vh-dec-opt"
    page.evaluate("() => { document.querySelector('#vh-opp-dec').scrollTop = 0; }")
    seen: dict[int, bool] = {}
    steps, last = 0, -1
    x, y = (pan["x"] + pan["r"]) / 2, pan["y"] + max(60, pan["h"] * 0.6)
    while steps < 12:
        for r in page.evaluate(HIT_JS, sel):
            if r["inside"] and r["hit"]:
                seen[r["i"]] = True
            seen.setdefault(r["i"], False)
        st = page.evaluate("() => document.querySelector('#vh-opp-dec').scrollTop")
        if st == last:
            break
        last = st
        _swipe(cdp, x, y, y - 100)
        time.sleep(0.35)
        steps += 1
    sh = page.evaluate("() => { const p = document.querySelector('#vh-opp-dec'); return [p.scrollHeight, p.clientHeight, p.scrollTop]; }")
    # sh = [Inhalt, sichtbare Höhe, erreichte Scroll-Position nach den Touch-Gesten]
    page.evaluate("() => { document.querySelector('#vh-opp-dec').scrollTop = 0; }")
    return {"ok": bool(seen) and all(seen.values()),
            "controls": len(seen), "reached": sum(seen.values()), "scroll": sh, "steps": steps}


SHOW_CB = [None]   # show-Karte nach dem Beitritt (der Worker-Ersatz spielt Karten nicht nach)


def layout(browser, base, lk_url, w, h, lang, theme, ck: Check, shots, n: int) -> str:
    phone = w < 500   # 560: schmales Fenster ohne Touch, Desktop-Logik
    ctx = mb._context(browser, w, h, lang, theme, phone)
    page = ctx.new_page()
    errs = _errors(page)
    ident = f"gast-{n}"
    _route(page, lk_url, ident, f"Gast{n}")
    tag = f"{w}-{theme}-{lang}"
    try:
        _join_page(page, base)
        # realistischer Zustand: Agenten-Chips da (Lebenszeichen der Brücke alle 10 s), Board/Log-Knöpfe sichtbar
        page.wait_for_function("() => !document.getElementById('btn-vh-board').hidden", timeout=20000)
        _open_panel(page, phone)
        p = _until(lambda: (lambda x: x if x and len(x["items"]) == 5 else None)(_panel(page)), f"{tag} 5 Items")
        want_title = "Entscheidungen" if lang == "de" else "Decisions"
        assert want_title in p["title"] and p["badge"] == "2", (tag, p["title"], p["badge"])
        open_items = [i for i in p["items"] if not i["done"]]
        assert [i["q"].split(":")[0] for i in open_items] == ["#4 · dev2", "#5 · Claude"], (tag, open_items)
        time.sleep(0.6)
        box = lambda s: page.evaluate(mb.BOX_JS, s)  # noqa: E731
        pan = box("#vh-opp-dec")
        btn = box("#vhm-tab-dec" if phone else "#btn-vh-dec")   # Handy: der Tab ersetzt den Knopf
        assert pan and btn, (tag, "panel/knopf fehlt")
        if SHOW_CB[0]:
            SHOW_CB[0]()
        page.wait_for_function("() => { const e = document.getElementById('vh-cards-pv'); return e && !e.hidden; }",
                               timeout=10000)   # show-Vorschau muss sichtbar sein (Positivkontrolle)
        refs = {"bottom": "#vh-bottom-bar", "plus": "#vh-pres-plus", "presence": "#vh-presence", "btnDec": "#btn-vh-dec",
                "btnBoard": "#btn-vh-board", "btnLog": "#btn-vh-log", "gate": "#vh-join-gate",
                "show": "#vh-cards-pv", "logo": "#label"}
        if phone:
            refs.update({"plusAdd": "#vh-pres-add", "kopf": "#vhm-head"})   # Panel ist ein Tab im Sheet #vhm-ts
        ovs = {k: round(mb._ov(pan, box(s)), 1) for k, s in refs.items()}
        assert all(v == 0 for v in ovs.values()), (tag, "Panel überlappt", ovs)
        bovs = {k: round(mb._ov(btn, box(s)), 1) for k, s in refs.items() if k != "btnDec"}
        assert all(v == 0 for v in bovs.values()), (tag, "Knopf überlappt", bovs)
        assert btn["x"] >= 0 and btn["r"] <= w and pan["x"] >= 0 and pan["r"] <= w + 0.5, (tag, "aus dem Bild", btn, pan)
        if phone:
            st = page.evaluate("() => window.vhmState()")
            ring = st["ring"]
            sh = box("#vhm-ts")
            assert sh and sh["y"] <= pan["y"] and pan["b"] <= sh["b"] + 0.5, (tag, "Panel nicht im Sheet", sh, pan)
            # Ring-Mitte nie unter dem Panel (Panel darüber nur, wenn kein Platz ist, wie #250)
            cy = (ring["top"] + ring["bottom"]) / 2
            assert not (pan["y"] <= cy <= pan["b"]) or (pan["y"] - ring["stageTop"]) < 140, (tag, "Ring-Mitte", ring, pan)
            # Touch-Scroll im Sheet: jeder Daumen/jede Option erreichbar, nach dem Scrollen ganz
            # im Panel und per elementFromPoint oben (nie unter Plus-Pill/Einladen-Knopf).
            reach = _touch_reach(page, pan)
            assert reach["ok"], (tag, "nicht erreichbar", reach)
            tgt = page.evaluate("() => [...document.querySelectorAll('#vh-opp-dec .vh-dec-th, #vh-opp-dec .vh-dec-opt')]"
                                ".filter(e => e.offsetParent).map(e => e.getBoundingClientRect().height)")
            assert tgt and min(tgt) >= 43.5, (tag, "Tippziel < 44 px", tgt)
        else:
            r = page.evaluate("() => window.vhRingScreen ? window.vhRingScreen() : null")
            # 481-640 px ohne Touch: Panel (320 px) liegt wie Statusboard/Log zwangsläufig über dem
            # Ring (Verhalten aus #250); dort nur die Überlappungen oben, keine Ring-Mitte.
            if r and w > 640:
                cx, cy = (r["left"] + r["right"]) / 2, (r["top"] + r["bottom"]) / 2
                assert not (pan["x"] <= cx <= pan["r"] and pan["y"] <= cy <= pan["b"]), (tag, "Ring-Mitte", r, pan)
        if shots:
            page.screenshot(path=os.path.join(shots, f"layout-{tag}.png"))
        assert not errs, (tag, "Console-Errors", errs[:5])
        extra = ""
        if phone:
            extra = f" sheet h={round(pan['h'])} scroll={reach['scroll']} controls {reach['reached']}/{reach['controls']} per Touch erreichbar"
            if shots:   # Bild nach Touch-Scroll bis zu den Daumen von #4
                page.evaluate("() => { const p = document.querySelector('#vh-opp-dec'), t = p.querySelector('.vh-dec-th');"
                              " p.scrollTop = Math.max(0, t.offsetTop - p.clientHeight + t.offsetHeight + 12); }")
                time.sleep(0.3)
                page.screenshot(path=os.path.join(shots, f"layout-{tag}-scrolled.png"))
        ck(f"layout {tag}", True, f"panel y={round(pan['y'])}..{round(pan['b'])} x={round(pan['x'])}..{round(pan['r'])}{extra}")
        return ""
    except AssertionError as e:
        if shots:
            page.screenshot(path=os.path.join(shots, f"FAIL-layout-{tag}.png"))
        ck.rows.append((f"layout {tag}", False, repr(e)[:400]))
        return repr(e)
    finally:
        ctx.close()


def run(shots: str | None) -> int:
    from playwright.sync_api import sync_playwright

    if shots:
        os.makedirs(shots, exist_ok=True)
    proc, lk_url, tmp = mo._start_lk()
    srv, base = mo._serve(lk_url)
    ck = Check()
    worker = Worker(lk_url)
    ok = True
    try:
        api = start_api(lk_url)
        with sync_playwright() as pw:
            browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
            try:
                # Host zuerst (Mensch im Raum), dann Worker, dann Agenten
                host = mb._context(browser, 1280, 800, "de", "dark", False)
                hp = host.new_page()
                _route(hp, lk_url, "host-keep", "Haupt")
                _join_page(hp, base)
                worker.run(worker.start())
                dev2, claude = Rest(api), Mcp(api)
                keep = flow(browser, base, lk_url, api, worker, dev2, claude, ck, shots)
                n = 0
                for w, h in ((1280, 800), (390, 844), (320, 568)):
                    for theme in ("dark", "light"):
                        for lang in ("de", "en"):
                            n += 1
                            if layout(browser, base, lk_url, w, h, lang, theme, ck, shots, n):
                                ok = False
                # schmales Fenster ohne Handy-Layout (Knöpfe in der zweiten Reihe)
                n += 1
                if layout(browser, base, lk_url, 560, 800, "de", "dark", ck, shots, n):
                    ok = False
                keep["ctx"].close()
                host.close()
            finally:
                browser.close()
    except AssertionError as e:
        ok = False
        print(f"FAIL {e}")
    finally:
        with __import__("contextlib").suppress(Exception):
            worker.run(worker.room.disconnect(), 5)
        srv.shutdown()
        proc.terminate()
    logs = LOG.getvalue()
    leaks = [s for s in SECRETS if s in logs]
    ck.rows.append(("logs", not leaks and "[decide]" in logs, f"leaks={leaks}, decide-lines={logs.count('[decide]')}"))
    for name, good, detail in ck.rows:
        print(f"{'PASS' if good else 'FAIL'} {name}: {detail}")
    return 0 if ok and all(g for _n, g, _d in ck.rows) else 1


if __name__ == "__main__":
    code = run(sys.argv[1] if len(sys.argv) > 1 else None)
    sys.stdout.flush()
    os._exit(code)   # LiveKit-FFI räumt beim normalen Interpreter-Ende nicht sauber ab (Rust-Panic)
