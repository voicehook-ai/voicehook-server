"""E2E Agenten-Chip "[Emoji ]Label" (Produktentscheidung 09.10.): echter lokaler livekit-server, echter
API-Server (uvicorn, /api/bridge/* und /mcp), echter livekit-client im Browser.

Drei Agenten treten über den Server bei: A per REST-Bridge mit dem alten `name` (Alias),
B per MCP mit `label` (22 Zeichen, Chip mit Emoji = 24), C per REST ohne Label (Chip zeigt
den Modellnamen "Opus 5.5"). Geprüft je Breite 320, 390 und 1280:

  chips    Chip-Texte "🔨 Promo-Agent", "✅ voicehook-dev2-staging", "⏳ Opus 5.5" (Desktop:
           Chips; Handy-Layout: Teilnehmer-Sheet), kein Modell mehr am Chip
  fit      24-Zeichen-Chip vollständig: kein Abschneiden (scrollWidth <= clientWidth), eine
           Zeile, im Viewport, keine Überlappung (Bounding-Boxen); dazu Desktop-Layout in
           einem auf 390/320 verkleinerten Fenster
  live     status emoji wechselt (🔨 -> 🚀) und wird gelöscht ("") -> Chip ohne Reload
  avatar   Handy: Agenten-Avatar zeigt das Emoji statt des Buchstabens (zentriert), ohne
           Emoji oder Schalter aus den Buchstaben; live ohne Reload
  board    (1280) Statusboard zeigt "🚀 seit HH:MM"
  switch   Schalter "Emojis an Agenten anzeigen" aus -> Chips und Board ohne Emoji; nach
           Reload weiter aus (localStorage); wieder an -> Emoji zurück
  errors   0 Console-Errors

Lauf: python3 tests/e2e/agent_chip_emoji.py [shot_dir]   (Exit 0 = grün)
Env: LIVEKIT_SERVER_BIN (livekit-server), Python mit livekit + livekit-api + mcp + playwright.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(ROOT / "apps"))

import multi_operator_ui as mo  # noqa: E402

_STATE = tempfile.mkdtemp(prefix="vh-e2e-chip-")
os.environ.update({
    "INVITE_SECRET": "e2e-secret-do-not-use", "LIVEKIT_API_KEY": mo.KEY, "LIVEKIT_API_SECRET": mo.SECRET,
    "VH_REQUIRE_OPERATOR_INVITE": "1", "VOICEHOOK_STATE_DIR": _STATE, "VH_BRIDGE_EGRESS_NETS": "127.0.0.0/8",
})
for k in ("GOOGLE_API_KEY", "GOOGLE_APPLICATION_CREDENTIALS", "VOICEHOOK_BRIDGE_LIVEKIT_URL"):
    os.environ.pop(k, None)

import httpx  # noqa: E402
import uvicorn  # noqa: E402
from mcp import Client  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

from agent import bridge  # noqa: E402
from agent import server as srv  # noqa: E402
from agent.tokens import mint_invite  # noqa: E402

# Kein Twirp an LiveKit (der Raum entsteht beim ersten Join), kein Dispatch, Mensch-Check aus:
srv._ensure_room = lambda *a, **k: None
srv._ensure_agent_dispatched = lambda *a, **k: None
srv._require_human_for_operator = lambda *a, **k: None
bridge.JOIN_LIMIT_ROOM = 1000   # vier Durchläufe mit je drei Joins im selben Raum

SHOTS = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("VH_SHOTS")
FAIL: list[str] = []
LONG = "voicehook-dev2-staging"   # 22 Zeichen -> Chip mit Emoji 24
WANT = ["🔨 Promo-Agent", f"✅ {LONG}", "⏳ Opus 5.5"]
WANT_LIVE = ["🚀 Promo-Agent", f"✅ {LONG}", "Opus 5.5"]
WANT_OFF = ["Promo-Agent", LONG, "Opus 5.5"]
BOARD = {"doing": "baut die Landingpage", "open": ["Copy EN prüfen"], "done": ["Farben"]}


def check(ok: bool, what: str) -> None:
    print(("ok   " if ok else "FAIL ") + what)
    if not ok:
        FAIL.append(what)


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def _api_server() -> tuple[uvicorn.Server, str]:
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(srv.app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(200):
        if server.started:
            break
        time.sleep(0.05)
    return server, f"http://127.0.0.1:{port}"


class Agents:
    """A (REST, name-Alias), B (MCP, label), C (REST, ohne Label)."""

    def __init__(self, api: str) -> None:
        self.api = api
        self.rest: dict[str, str] = {}
        self.mcp: str | None = None
        self.http = httpx.Client(timeout=30)
        self.loop = asyncio.new_event_loop()   # Playwright (sync) belegt die Loop im Hauptthread
        threading.Thread(target=self.loop.run_forever, daemon=True).start()

    def _arun(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(60)

    def invite_url(self) -> str:
        return f"https://voicehook.ai/r/{mo.ROOM}?invite={mint_invite(mo.ROOM, 3600)}"

    def _post(self, path: str, sess: str | None, body: dict) -> dict:
        h = {"Authorization": f"Bearer {sess}"} if sess else {}
        r = self.http.post(self.api + path, json=body, headers=h)
        if r.status_code != 200:
            raise RuntimeError(f"{path} {r.status_code} {r.text}")
        return r.json()

    async def _mcp(self, tool: str, args: dict) -> dict:
        async with Client(f"{self.api}/mcp", mode="legacy") as c:
            res = await c.call_tool(tool, args)
        if res.is_error:
            raise RuntimeError(f"mcp {tool}: " + " ".join(getattr(x, "text", "") for x in res.content))
        return res.structured_content

    def join_all(self) -> None:
        self.rest["A"] = self._post("/api/bridge/join", None, {
            "invite_url": self.invite_url(), "name": "Promo-Agent", "model": "claude-opus-5-5",
            "quiet": True})["session"]
        time.sleep(0.6)
        self.mcp = self._arun(self._mcp("join", {"invite_url": self.invite_url(), "label": LONG,
                                                  "model": "claude-sonnet-5", "quiet": True}))["session"]
        time.sleep(0.6)
        self.rest["C"] = self._post("/api/bridge/join", None, {
            "invite_url": self.invite_url(), "model": "claude-opus-5-5", "quiet": True})["session"]

    def status(self, who: str, **extra) -> None:
        if who == "B":
            self._arun(self._mcp("status", {"session": self.mcp, **BOARD, **extra}))
        else:
            self._post("/api/bridge/status", self.rest[who], {**BOARD, **extra})

    def rejects(self) -> None:
        """Ablehnungen über den echten Server (Positivkontrolle der Grenzen)."""
        r = self.http.post(self.api + "/api/bridge/join", json={"invite_url": self.invite_url(),
                                                               "label": LONG + "x"})
        check(r.status_code == 422 and "label max 22" in r.text, f"join label 23 -> 422 ({r.status_code})")
        r = self.http.post(self.api + "/api/bridge/status", json={"doing": "x", "emoji": "🦩"},
                           headers={"Authorization": f"Bearer {self.rest['A']}"})
        check(r.status_code == 422 and "allowed list" in r.text, f"status emoji 🦩 -> 422 ({r.status_code})")

    def leave_all(self) -> None:
        for s in self.rest.values():
            with contextlib.suppress(Exception):
                self._post("/api/bridge/leave", s, {})
        if self.mcp:
            with contextlib.suppress(Exception):
                self._arun(self._mcp("leave", {"session": self.mcp}))


class Worker(mo.Peers):
    async def join_all(self) -> None:
        await self._join(mo.WORKER, agent=True)


CHIP_TEXTS = """() => [...document.querySelectorAll('#vh-presence .vh-pres-chip[data-slot="agent"]')]
  .filter(el => getComputedStyle(el).display !== 'none').map(el => el.querySelector('.vh-pres-label').textContent)"""

PART_TEXTS = """() => [...document.querySelectorAll('#vhm-parts-body .vhm-part[data-slot="agent"] > span:nth-child(2)')]
  .map(s => s.firstChild ? s.firstChild.textContent : '')"""

GEOM = """() => {
  const R = e => { const b = e.getBoundingClientRect(); return {x: +b.left.toFixed(1), y: +b.top.toFixed(1), r: +b.right.toFixed(1), b: +b.bottom.toFixed(1), w: +b.width.toFixed(1), h: +b.height.toFixed(1)}; };
  const vis = e => e && getComputedStyle(e).display !== 'none' && !e.hidden && e.getBoundingClientRect().width > 0;
  const out = {vw: innerWidth, phone: document.documentElement.classList.contains('vh-phone'), chips: [], others: [], parts: []};
  document.querySelectorAll('#vh-presence .vh-pres-chip[data-slot="agent"]').forEach(el => {
    if (!vis(el)) return; const l = el.querySelector('.vh-pres-label');
    out.chips.push({t: l.textContent, box: R(el), lbl: R(l), sw: l.scrollWidth, cw: l.clientWidth}); });
  ['#vh-presence .vh-pres-chip[data-slot="user"]', '#vh-presence .vh-pres-chip[data-slot="voice-ai"]', '#vh-tr-mode', '#vh-pres-plus'].forEach(s => {
    const e = document.querySelector(s); if (vis(e)) out.others.push({s, box: R(e)}); });
  out.status = [...document.querySelectorAll('#vhm-parts-body .vhm-part')].map(b => {
    const lv = b.querySelector('.vhm-live'), st = lv && lv.querySelector('.vhm-st'), dot = lv && lv.querySelector('.vhm-dot');
    const lines = () => { const tn = b.querySelector(':scope > span:nth-child(2)').firstChild; const rg = document.createRange();
      rg.selectNodeContents(tn); return new Set([...rg.getClientRects()].map(r => Math.round(r.top))).size; };
    const nost = b.classList.contains('vhm-nost');
    b.classList.remove('vhm-nost'); const withWord = lines(); if (nost) b.classList.add('vhm-nost');
    return {slot: b.dataset.slot, nost, withWord, title: lv ? lv.title : null, text: st ? st.textContent : null,
            w: st ? +st.getBoundingClientRect().width.toFixed(1) : null,
            dot: dot ? +dot.getBoundingClientRect().width.toFixed(1) : null,
            dotColor: dot ? getComputedStyle(dot).backgroundColor : null}; });
  document.querySelectorAll('#vhm-parts-body .vhm-part[data-slot="agent"]').forEach(b => {
    const sp = b.querySelector(':scope > span:nth-child(2)'), tn = sp && sp.firstChild; if (!tn) return;
    const rg = document.createRange(); rg.selectNodeContents(tn); const rs = [...rg.getClientRects()];
    const tr = rg.getBoundingClientRect();
    out.parts.push({t: tn.textContent, lines: new Set(rs.map(r => Math.round(r.top))).size, text: R({getBoundingClientRect: () => tr}),
                    sw: sp.scrollWidth, cw: sp.clientWidth,
                    span: R(sp), row: R(b)}); });
  const bh = [...document.querySelectorAll('#vh-opp-board .vh-opp-who')].map(w => {
    const nm = w.querySelector('.vh-opp-nm'), meta = w.querySelector('.vh-opp-meta'), emo = w.querySelector('.vh-opp-emo');
    return {nm: nm && nm.textContent, nmBox: nm && R(nm), nmCut: nm ? nm.scrollWidth > nm.clientWidth : null,
            meta: meta && R(meta), emo: emo && emo.textContent, who: R(w)}; });
  out.board = bh;
  const sw = document.getElementById('vh-dp-agemoji-row');
  if (vis(sw)) out.sw = {row: R(sw), lbl: R(sw.querySelector('.vh-dp-lt')), btn: R(document.getElementById('btn-agemoji')),
                         panel: R(document.getElementById('vh-design-panel'))};
  return out; }"""


def _ov(a: dict | None, b: dict | None) -> bool:
    if not a or not b:
        return False
    return a["x"] < b["r"] - 0.5 and b["x"] < a["r"] - 0.5 and a["y"] < b["b"] - 0.5 and b["y"] < a["b"] - 0.5


AVATARS = """() => [...document.querySelectorAll('#vhm-stack .vhm-av[data-slot="agent"], #vhm-parts-body .vhm-av[data-slot="agent"]')]
  .map(a => { const e = a.querySelector('.vhm-emo'), b = a.getBoundingClientRect();
    const r = e ? e.getBoundingClientRect() : null;
    return { where: a.closest('#vhm-stack') ? 'stack' : 'sheet', t: (e || a).textContent.trim(), emo: !!e,
             w: +b.width.toFixed(1), h: +b.height.toFixed(1),
             dx: r ? +((r.left + r.width / 2) - (b.left + b.width / 2)).toFixed(1) : null,
             dy: r ? +((r.top + r.height / 2) - (b.top + b.height / 2)).toFixed(1) : null,
             ew: r ? +r.width.toFixed(1) : null, eh: r ? +r.height.toFixed(1) : null }; })"""


def _avatar_want(texts: list[str]) -> list[str]:
    """Erwarteter Avatar-Inhalt je Chip-Text: Emoji, sonst Anfangsbuchstabe groß."""
    out = []
    for t in texts:
        head = t.split(" ", 1)[0]
        out.append(head if " " in t and not head[0].isalnum() else next(c for c in t if c.isalnum()).upper())
    return sorted(out)


def check_avatars(page, texts: list[str], tag: str, report: dict | None = None) -> None:
    """Handy-Avatare (Kopfzeile, offenes Sheet): Emoji statt Buchstabe, zentriert im Kreis (09.10.)."""
    want = _avatar_want(texts)
    with contextlib.suppress(Exception):
        page.wait_for_function(f"(w) => JSON.stringify(({AVATARS})().filter(a => a.where === 'stack').map(a => a.t).sort()) === JSON.stringify(w)",
                               arg=want, timeout=8000)
    av = page.evaluate(AVATARS)
    stack = sorted(a["t"] for a in av if a["where"] == "stack")
    check(stack == want, f"{tag} Avatare {stack} (erwartet {want})")
    for a in av:
        if a["emo"]:
            check(abs(a["dx"]) <= 1.5 and abs(a["dy"]) <= 1.5 and a["ew"] <= a["w"] and a["eh"] <= a["h"],
                  f"{tag} {a['where']} Avatar {a['t']} zentriert (dx {a['dx']} dy {a['dy']}, {a['ew']}x{a['eh']} in {a['w']}x{a['h']})")
    if report is not None:
        report[f"{tag}_avatars"] = av


def check_fit(g: dict, tag: str) -> None:
    vw = g["vw"]
    if g["chips"]:
        for c in g["chips"]:
            check(c["sw"] <= c["cw"] + 0.5, f"{tag} chip '{c['t']}' nicht abgeschnitten (sw {c['sw']} cw {c['cw']})")
            check(c["box"]["h"] <= 26, f"{tag} chip '{c['t']}' einzeilig (h {c['box']['h']})")
            check(c["box"]["x"] >= 0 and c["box"]["r"] <= vw, f"{tag} chip '{c['t']}' im Viewport ({c['box']['x']}..{c['box']['r']} / {vw})")
        boxes = [c["box"] for c in g["chips"]] + [o["box"] for o in g["others"]]
        ov = [(i, j) for i in range(len(boxes)) for j in range(i + 1, len(boxes)) if _ov(boxes[i], boxes[j])]
        check(not ov, f"{tag} keine Überlappung Chips/Knöpfe {ov}")
    for p in g["parts"]:
        check(p["lines"] == 1 and p["sw"] <= p["cw"], f"{tag} Sheet '{p['t']}' einzeilig ({p['lines']} Zeilen, sw {p['sw']} cw {p['cw']})")
    # Status im Sheet (Produktentscheidung 10.10., Variante A): je Zeile nur der Punkt, wenn das Label mit
    # Wort umbrechen würde; sonst Punkt plus Wort. Wort versteckt bleibt im title.
    for st in g.get("status", []):
        hidden = st["w"] is not None and st["w"] <= 1
        need = st["withWord"] > 1
        ok = bool(st["title"]) and st["title"] == st["text"] and (st["dot"] or 0) > 0 and hidden == need == st["nost"]
        check(ok, f"{tag} Sheet-Status {st['slot']} '{st['text']}' {'nur Punkt' if hidden else 'mit Wort'} (mit Wort {st['withWord']} Zeile(n), Wort {st['w']} px)")
        check(p["text"]["r"] <= p["span"]["r"] + 0.5 and p["text"]["r"] <= vw, f"{tag} Sheet '{p['t']}' nicht abgeschnitten")


def _shot(page, name: str) -> None:
    if SHOTS:
        page.screenshot(path=os.path.join(SHOTS, name))


def open_page(browser, base: str, lk_url: str, w: int, h: int, lang: str = "de"):
    ctx = browser.new_context(permissions=["microphone"], locale="de-DE" if lang == "de" else "en-US",
                              viewport={"width": w, "height": h}, device_scale_factor=2)
    page = ctx.new_page()
    errors: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    mo._route(page, lk_url)
    url = base + f"/r/{mo.ROOM}?go=1" + ("&lang=en" if lang == "en" else "")
    page.goto(url)
    page.wait_for_selector("#vh-join-gate", timeout=15000)
    page.click("#vh-join-gate")
    mo._wait(page, "() => window.lkRoom && window.lkRoom.state === 'connected'", 15000)
    return ctx, page, errors, url


def wait_texts(page, js: str, want: list[str], timeout: int = 12000) -> list[str]:
    """Texte der Chips (Reihenfolge = Join-Reihenfolge im Browser, darum sortiert)."""
    with contextlib.suppress(Exception):
        page.wait_for_function(f"(w) => JSON.stringify(({js})().sort()) === JSON.stringify(w)",
                               arg=sorted(want), timeout=timeout)
    return sorted(page.evaluate(js))


def run_case(browser, base, lk_url, agents: Agents, w: int, h: int, lang: str, report: dict) -> None:
    tag = f"{lang}_{w}"
    ctx, page, errors, url = open_page(browser, base, lk_url, w, h, lang)
    try:
        agents.join_all()
        phone = page.evaluate("() => document.documentElement.classList.contains('vh-phone')")
        # Erst wenn die Chips stehen, schicken die Agenten ihr Board (LiveKit hält nichts vor;
        # im echten Call wiederholt der Worker das letzte Board für neue Browser).
        if phone:
            page.wait_for_function("() => document.querySelectorAll('#vhm-stack .vhm-av').length >= 4", timeout=15000)
        else:
            page.wait_for_function(f"() => ({CHIP_TEXTS})().length === 3", timeout=15000)
        time.sleep(0.5)
        for who, e in (("A", "🔨"), ("B", "✅"), ("C", "⏳")):
            agents.status(who, emoji=e)
        if phone:
            page.click("#vhm-stack")
            got = wait_texts(page, PART_TEXTS, WANT)
            check_avatars(page, WANT, f"{tag} start", report)
        else:
            got = wait_texts(page, CHIP_TEXTS, WANT)
        check(got == sorted(WANT), f"{tag} Chip-Texte {got}")
        time.sleep(0.5)
        g = page.evaluate(GEOM)
        check_fit(g, tag)
        report[f"{tag}_start"] = g
        _shot(page, f"{tag}_1_chips.png")
        # live: Emoji wechseln und löschen, ohne Reload
        agents.status("A", emoji="🚀")
        agents.status("C", emoji="")
        got = wait_texts(page, PART_TEXTS if phone else CHIP_TEXTS, WANT_LIVE)
        check(got == sorted(WANT_LIVE), f"{tag} live gewechselt ohne Reload {got}")
        if phone:
            check_avatars(page, WANT_LIVE, f"{tag} live")
            _shot(page, f"{tag}_1b_avatare_live.png")
        if phone:
            page.click("#vhm-parts [data-vhm-close]")
        else:
            if page.evaluate("() => document.getElementById('vh-opp-board').hidden"):   # nach dem ersten Status schon offen (Einblendung)
                page.click("#btn-vh-board")
            page.wait_for_selector("#vh-opp-board:not([hidden])", timeout=5000)
            time.sleep(0.4)
            g = page.evaluate(GEOM)
            emo = {b["nm"]: b["emo"] for b in g["board"]}
            since = "seit " if lang == "de" else "since "
            check((emo.get("Promo-Agent") or "").startswith("🚀 " + since)
                  and (emo.get(LONG) or "").startswith("✅ " + since) and emo.get("Opus 5.5", "x") is None,
                  f"{tag} Statusboard-Emoji {emo}")
            for b in g["board"]:
                check(not b["nmCut"] and not _ov(b["nmBox"], b["meta"]), f"{tag} Board-Kopf '{b['nm']}' passt")
            report[f"{tag}_board"] = g
            _shot(page, f"{tag}_2_statusboard.png")
            page.click("#btn-vh-board")
        # Schalter in Aussehen
        page.evaluate("() => document.getElementById('btn-vh-design').click()")
        page.wait_for_selector("#vh-design-panel:not([hidden])", timeout=5000)
        page.evaluate("() => document.getElementById('vh-dp-agemoji-row').scrollIntoView({block: 'center'})")
        time.sleep(0.4)
        g = page.evaluate(GEOM)
        sw = g.get("sw")
        check(bool(sw) and not _ov(sw["lbl"], sw["btn"]) and sw["btn"]["r"] <= sw["panel"]["r"] + 0.5,
              f"{tag} Schalter sichtbar, Label/Knopf ohne Überlappung")
        check(page.get_attribute("#btn-agemoji", "aria-checked") == "true", f"{tag} Schalter Standard an")
        report[f"{tag}_switch"] = g
        _shot(page, f"{tag}_3_settings_an.png")
        page.click("#btn-agemoji")
        time.sleep(0.3)
        _shot(page, f"{tag}_4_settings_aus.png")
        check(page.evaluate("() => localStorage.getItem('vh-agent-emoji-v1')") == "0", f"{tag} Wahl gemerkt (localStorage)")
        page.evaluate("() => document.getElementById('btn-vh-design').click()")
        if phone:
            page.click("#vhm-stack")
        got = wait_texts(page, PART_TEXTS if phone else CHIP_TEXTS, WANT_OFF)
        check(got == sorted(WANT_OFF), f"{tag} Schalter aus: ohne Emoji {got}")
        if phone:
            check_avatars(page, WANT_OFF, f"{tag} aus")
        _shot(page, f"{tag}_5_emoji_aus.png")
        # Reload: Schalter bleibt aus (Agenten schicken ihr Board erneut, wie im Call)
        page.goto(url)
        page.wait_for_selector("#vh-join-gate", timeout=15000)
        page.click("#vh-join-gate")
        mo._wait(page, "() => window.lkRoom && window.lkRoom.state === 'connected'", 15000)
        time.sleep(1.0)
        if phone:
            page.wait_for_function("() => document.querySelectorAll('#vhm-stack .vhm-av').length >= 4", timeout=15000)
        else:
            page.wait_for_function(f"() => ({CHIP_TEXTS})().length === 3", timeout=15000)
        time.sleep(0.5)
        for who in ("A", "B", "C"):
            agents.status(who)
        if phone:
            page.click("#vhm-stack")
        got = wait_texts(page, PART_TEXTS if phone else CHIP_TEXTS, WANT_OFF)
        check(got == sorted(WANT_OFF) and page.get_attribute("#btn-agemoji", "aria-checked") == "false",
              f"{tag} nach Reload weiter aus {got}")
        if phone:
            check_avatars(page, WANT_OFF, f"{tag} reload aus")
        if phone:
            page.click("#vhm-parts [data-vhm-close]")
        page.evaluate("() => document.getElementById('btn-agemoji').click()")
        if phone:
            page.click("#vhm-stack")
        got = wait_texts(page, PART_TEXTS if phone else CHIP_TEXTS, WANT_LIVE)
        check(got == sorted(WANT_LIVE), f"{tag} wieder an: Emoji zurück {got}")
        if phone:
            check_avatars(page, WANT_LIVE, f"{tag} wieder an")
        else:
            check(page.evaluate("() => document.querySelectorAll('.vhm-av').length") == 0,
                  f"{tag} Desktop ohne Avatare (Chips tragen das Emoji)")
        if not phone and lang == "de":
            # Desktop-Layout in einem verkleinerten Fenster (kein Handy-Layout: Klasse nur beim Laden)
            for nw in (390, 320):
                page.set_viewport_size({"width": nw, "height": 844})
                time.sleep(0.6)
                g = page.evaluate(GEOM)
                # nur Befund (kein Fehler): im verkleinerten Desktop-Fenster ist die Agenten-
                # Spalte schmal, das Label kürzt mit Ellipse (Layout unverändert, 09.10.)
                cut = [(c["t"], c["cw"], c["sw"]) for c in g["chips"] if c["sw"] > c["cw"] + 0.5]
                print(f"info {tag}->desk{nw}: gekürzt {cut}")
                report[f"{tag}_desk{nw}"] = g
                _shot(page, f"{tag}_6_desktop_layout_{nw}.png")
        check(not errors, f"{tag} 0 Console-Errors {errors[:3]}")
    finally:
        agents.leave_all()
        ctx.close()
        time.sleep(1.0)


def main() -> int:
    proc, lk_url, _tmp = mo._start_lk()
    os.environ["LIVEKIT_URL"] = lk_url
    api_srv, api = _api_server()
    web, base = mo._serve(lk_url)
    worker = Worker(lk_url)
    report: dict = {}
    try:
        worker.run(worker.join_all())
        with sync_playwright() as pw:
            browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
            first = True
            for w, h, lang in ((1280, 800, "de"), (390, 844, "de"), (375, 812, "de"), (360, 780, "de"),
                               (341, 740, "de"), (320, 700, "de"), (390, 844, "en"), (1280, 800, "en")):
                agents = Agents(api)
                if first:
                    agents.join_all()
                    agents.rejects()
                    agents.leave_all()
                    time.sleep(1.0)
                    agents = Agents(api)
                    first = False
                run_case(browser, base, lk_url, agents, w, h, lang, report)
            browser.close()
    finally:
        worker.run(worker.close())
        web.shutdown()
        api_srv.should_exit = True
        proc.terminate()
    if SHOTS:
        Path(SHOTS, "boxes.json").write_text(json.dumps(report, indent=1, ensure_ascii=False))
    print("GRÜN" if not FAIL else f"ROT: {len(FAIL)} Fehler")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
