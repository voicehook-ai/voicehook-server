"""E2E (echter lokaler livekit-server + echter livekit-client im Browser): Regler
"Delta gibt Statusupdates:" im Call-Panel (Produktentscheidung 09.10.2026).

Der Worker-Ersatz (Identität agent-AJ_*, Kind AGENT) fährt die ECHTEN relay-Handler
(build_relay_handlers, statustakt.StatusTakt) an einem echten rtc.Room; nur die Sprachausgabe
ist eine Attrappe (TaktSession, kein bezahlter TTS/LLM). Er meldet den Takt-Stand wie
worker.py (beim Start an alle Menschen, beim Beitritt eines Menschen an ihn).

Geprüft je Fall (DE 1280/390/320, EN-Seite /en.html 1280/390):
  voice    Sprach-Turn über den echten Handler: "Hör auf mit Updates" -> Regler springt auf Aus
           mit Bestätigung; "Alle zehn Minuten" -> Extra-Pill "Alle 10 Min" aktiv; Klick auf eine
           Stufe -> Pill weg; "Jede Minute" wird gemerkt (Reload, nächster Call: Extra-Pill wieder)
  hidden   im Call ohne Agent: Regler unsichtbar, Plus-Pill bzw. "+ KI" sichtbar
  shown    Agent tritt bei: Regler sichtbar, sieben Stufen, Default "1 Min" (Produktentscheidung 19.10.), Worker
           1min/False; Klick "2 Min" sendet delta.takt, Worker min:2
  click    Klick "Laufend": Bestätigung in Teal mit Häkchen, Worker stage=live user_set=True,
           ein Board-Wechsel des Agenten erzeugt sofort eine Takt-Ansage (Delta-Turn)
  click2   Klick "Alle 5 Min": Bestätigung exakt, Worker 5min, localStorage vh-takt-v2=5min
  layout   Bounding-Boxen: keine Überlappung mit Chips, Mitschrift, Steuerleiste; nichts
           abgeschnitten (scrollWidth <= clientWidth), alles im Viewport
  reload   Seite neu laden (gleicher Call): Regler zeigt 5min (Stand des Workers)
  next     neuer Call mit frischem Worker (Default): Browser schickt die gemerkte Stufe,
           Worker steht danach auf 5min/user_set, Delta fragt nicht
  sec      "Alle fünfzehn Sekunden" per Sprache (Produktentscheidung 16.10.): Extra-Pill "Alle 15 s", Worker
           sec:15, gemerkt als sec:15
  ask      gemerktes "Nur auf Frage" gilt seit 19.10. wie jede Wahl (gesendet, keine Takt-Frage);
           ein Wert unter dem alten Schlüssel vh-takt-v1 zählt nicht mehr
0 Console-Errors.

Lauf: python3 tests/e2e/status_takt_regler_ui.py [shot_dir]   (Exit 0 = grün)
Env: LIVEKIT_SERVER_BIN, VH_WEB_DIR (Positivkontrolle gegen alten Stand: muss rot werden).
"""

from __future__ import annotations

import asyncio
import http.server
import json
import os
import shutil
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "apps"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ.setdefault("VOICEHOOK_STATUS_TAKT_QUIET_S", "0.3")

import multi_operator_ui as mo  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

from agent.relay import RelayAgent, build_relay_handlers, topic_dispatch  # noqa: E402
from agent.statustakt import TAKT_MARK  # noqa: E402
from agent.tests.test_status_takt import TaktSession  # noqa: E402

WEB = mo.WEB
HOST, CLAUDE, WORKER, ROOM = mo.HOST, mo.CLAUDE, mo.WORKER, mo.ROOM

OK_DE = {"live": "Gemerkt: Delta gibt jetzt laufend Statusupdates.",
         "5min": "Gemerkt: Delta gibt jetzt alle 5 Min Statusupdates.",
         "off": "Gemerkt: Delta gibt jetzt keine Statusupdates.",
         "every10": "Gemerkt: Delta gibt jetzt alle 10 Min Statusupdates.",
         "every1": "Gemerkt: Delta gibt jetzt einmal pro Minute Statusupdates.",
         "2min": "Gemerkt: Delta gibt jetzt alle 2 Min Statusupdates.",
         "sec15": "Gemerkt: Delta gibt jetzt alle 15 Sekunden Statusupdates."}
OK_EN = {"live": "Saved: Delta now gives live status updates.",
         "5min": "Saved: Delta now gives status updates every 5 min.",
         "off": "Saved: Delta now gives no status updates.",
         "every10": "Saved: Delta now gives status updates every 10 min.",
         "every1": "Saved: Delta now gives status updates once a minute.",
         "2min": "Saved: Delta now gives status updates every 2 min.",
         "sec15": "Saved: Delta now gives status updates every 15 seconds."}
# 19.10.: sieben Stufen, Default 1 Min (Inhaber: "für die Zukunft immer standardmäßig einmal pro Minute")
LABEL = {"de": ["Aus", "Nur auf Frage", "30\u00a0s", "1\u00a0Min", "2\u00a0Min", "5\u00a0Min", "Laufend"],
         "en": ["Off", "On question", "30\u00a0s", "1\u00a0min", "2\u00a0min", "5\u00a0min", "Live"]}
DEFAULT_IX = 3
# Sprach-Turns (echter Handler RelayAgent.on_user_turn_completed) und Extra-Pill
VOICE = {"de": {"off": "Hör auf mit Updates.", "every10": "Alle zehn Minuten, bitte.", "every1": "Jede Minute.",
                "sec15": "Alle fünfzehn Sekunden."},
         "en": {"off": "Stop the updates.", "every10": "Every ten minutes, please.", "every1": "Every minute.",
                "sec15": "Every fifteen seconds."}}
XPILL = {"de": {"every10": "Alle 10\u00a0Min", "sec15": "Alle 15\u00a0s"},
         "en": {"every10": "Every 10\u00a0min", "sec15": "Every 15\u00a0s"}}
N = len(LABEL["de"])


class Peers(mo.Peers):
    """Worker mit echten relay-Handlern + Operator Claude."""

    def __init__(self, url: str) -> None:
        super().__init__(url)
        self.h = None
        self.session = None
        self.tick = None

    async def join_worker(self) -> None:
        from livekit import rtc

        await self._join(WORKER, agent=True)
        room = self.rooms[WORKER]
        self.session = TaktSession()
        self.session.agent_state = "listening"
        agent = RelayAgent(instructions="x", speakers=None)

        async def _noop(*_a, **_k) -> None:  # noqa: ANN002, ANN003
            return None
        agent.update_instructions = _noop
        self.agent = agent
        self.h = h = build_relay_handlers(self.session, agent, room=room, say_quiet=0.05, hold_s=30)
        routes = topic_dispatch(h)

        @room.on("data_received")
        def _data(pkt: rtc.DataPacket) -> None:
            fn = routes.get(pkt.topic)
            if fn is not None:
                asyncio.create_task(fn(pkt))

        @room.on("participant_connected")
        def _joined(p) -> None:  # noqa: ANN001  wie worker._sync_role/_board_replay
            if (p.attributes or {}).get("vh.role") == "agent":
                # wie worker._sync_role: alle anwesenden Operatoren, Name des zuletzt beigetretenen
                ops = [q.identity for q in room.remote_participants.values() if (q.attributes or {}).get("vh.role") == "agent"]
                asyncio.create_task(h.on_agent_presence(True, (p.attributes or {}).get("vh.name") or "Claude", operators=ops))
            else:
                asyncio.create_task(h.takt_publish([p.identity]))

        async def _ticker() -> None:  # wie worker._takt_tick, schneller
            seen: dict[int, float] = {}
            while True:
                await asyncio.sleep(0.1)
                # feste Sätze (Bestätigung, seit 20.10. auch beim Regler-Klick) sind nach 0,3 s
                # "gesprochen", wie bei einer echten TTS; sonst blockiert der offene Handle den Takt
                for hd in self.session.handles:
                    if hd in self.session.replies or hd.done():
                        continue
                    t0 = seen.setdefault(id(hd), time.time())
                    if time.time() - t0 > 0.3:
                        hd.finish()
                h.status_takt_tick()
        self.tick = asyncio.create_task(_ticker())
        await h.takt_publish()  # Menschen, die schon da sind (worker.py nach _sync_role)

    async def join_claude(self) -> None:
        await self._join(CLAUDE, name="Claude", attrs={"vh.role": "agent", "vh.name": "Claude", "vh.model": "opus-5-5"})
        self.beat[CLAUDE] = True
        self.loop.create_task(self._beat(CLAUDE))

    async def voice(self, text: str) -> None:
        """Nutzer-Turn wie im Worker (Normal-Modus): Takt-Phrase -> StopResponse."""
        from types import SimpleNamespace
        from unittest.mock import MagicMock

        from livekit.agents import StopResponse
        try:
            await self.agent.on_user_turn_completed(MagicMock(), new_message=SimpleNamespace(text_content=text))
        except StopResponse:
            return
        raise AssertionError(f"keine Takt-Umstellung erkannt: {text!r}")

    def _takt_state(self) -> dict:
        # Zustand aus dem echten Handler: takt_publish liest StatusTakt.state()
        for cell in self.h.takt_publish.__closure__ or ():
            v = cell.cell_contents
            if type(v).__name__ == "StatusTakt":
                return {"stage": v.stage(), "user_set": v.user_set, "mode": v.mode, "asked": v.asked,
                        "every_min": v.state()["every_min"], "every_sec": v.state()["every_sec"]}
        raise AssertionError("StatusTakt nicht gefunden")

    async def close(self) -> None:
        if self.tick is not None:
            self.tick.cancel()
        await super().close()


def _serve() -> tuple[http.server.ThreadingHTTPServer, str]:
    class H(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *a, **k):
            super().__init__(*a, directory=str(WEB), **k)

        def log_message(self, *a):
            pass

        def do_GET(self):
            path, _, q = self.path.partition("?")
            if path in ("/", f"/r/{ROOM}"):
                self.path = "/en.html" if "page=en" in q else "/voice.html"
            return super().do_GET()

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


BOX = """() => { const r = s => { const e = document.querySelector(s); if (!e || e.hidden) return null;
  const cs = getComputedStyle(e); if (cs.display === 'none' || cs.visibility === 'hidden') return null;
  const b = e.getBoundingClientRect(); if (!b.width || !b.height) return null;
  return {x: b.left, y: b.top, w: b.width, h: b.height, r: b.right, b: b.bottom}; };
  const o = {}; ['#vh-takt', '#vh-takt-seg', '#vh-takt-ok', '#vh-presence', '#vh-transcript', '#vh-transcript-wrap',
    '#vhm-ts', '#vh-bottom-bar', '#vhm-head', '#vh-pres-plus', '#vh-pres-add', '#vh-tr-mode', '#vh-mode-row'].forEach(s => o[s] = r(s));
  o.segs = [...document.querySelectorAll('#vh-takt-seg .vh-takt-s')].filter(e => !e.hidden).map(e => { const b = e.getBoundingClientRect();
    return {t: e.textContent, x: b.left, r: b.right, w: b.width, h: b.height, sw: e.scrollWidth, cw: e.clientWidth,
            sh: e.scrollHeight, ch: e.clientHeight, on: e.getAttribute('aria-checked') === 'true'}; });
  const th = document.querySelector('#vh-takt-seg .vh-takt-thumb'); const tb = th && th.getBoundingClientRect();
  o.thumb = tb ? {x: tb.left, w: tb.width, op: getComputedStyle(th).opacity} : null;
  o.chips = [...document.querySelectorAll('#vh-presence .vh-pres-chip')].filter(e => getComputedStyle(e).display !== 'none')
    .map(e => { const b = e.getBoundingClientRect(); return {x: b.left, y: b.top, r: b.right, b: b.bottom}; });
  const ok = document.getElementById('vh-takt-ok');
  o.ok = ok && !ok.hidden ? {text: ok.textContent, color: getComputedStyle(ok).color, svg: !!ok.querySelector('svg')} : null;
  o.label = r('#vh-takt .vh-takt-l');
  o.hscroll = document.documentElement.scrollWidth > innerWidth;
  o.vw = innerWidth; o.vh = innerHeight; return o; }"""


def _inter(a: dict | None, b: dict | None) -> bool:
    if not a or not b:
        return False
    return min(a["r"], b["r"]) - max(a["x"], b["x"]) > 0.5 and min(a["b"], b["b"]) - max(a["y"], b["y"]) > 0.5


def _layout(o: dict, phone: bool, tag: str) -> None:
    t = o["#vh-takt"]
    assert t, f"{tag}: Regler unsichtbar"
    assert not o["hscroll"], f"{tag}: horizontaler Scroll"
    assert t["x"] >= 0 and t["r"] <= o["vw"] + 0.5 and t["y"] >= 0 and t["b"] <= o["vh"], f"{tag}: außerhalb {t}"
    for s in o["segs"]:
        assert s["sw"] <= s["cw"] + 1 and s["sh"] <= s["ch"] + 1, f"{tag}: Text abgeschnitten {s}"
        if phone:
            assert s["h"] >= 40, f"{tag}: Touch-Ziel zu klein {s}"
    others = (["#vhm-ts", "#vh-bottom-bar", "#vhm-head"] if phone
              else ["#vh-presence", "#vh-transcript", "#vh-bottom-bar", "#vh-mode-row"])
    for k in others:
        assert not _inter(t, o[k]), f"{tag}: Regler überlappt {k} {t} {o[k]}"
        assert not _inter(o["#vh-takt-ok"], o[k]), f"{tag}: Bestätigung überlappt {k}"
    assert not _inter(t, o["#vh-takt-ok"]), f"{tag}: Regler überlappt Bestätigung"
    for c in o["chips"]:
        assert not _inter(t, c), f"{tag}: Regler überlappt Chip {c}"
    if phone:
        assert o["#vhm-ts"] and t["b"] <= o["#vhm-ts"]["y"] + 0.5, f"{tag}: Karte nicht über der Mitschrift"
    else:
        assert o["#vh-presence"]["b"] <= t["y"] + 0.5 and t["b"] <= o["#vh-transcript"]["y"] + 0.5, f"{tag}: Reihenfolge"
        w = o["#vh-transcript-wrap"]
        assert t["x"] >= w["x"] and t["r"] <= w["r"] + 0.5 and t["b"] <= w["b"], f"{tag}: nicht im Panel"
        sg = o["#vh-takt-seg"]
        lb = o.get("label")
        for b in (sg, lb):
            if b:
                assert b["x"] >= w["x"] - 0.5 and b["r"] <= w["r"] + 0.5, f"{tag}: Regler ragt aus dem Panel {b} {w}"
    on = [s for s in o["segs"] if s["on"]]
    if on and o["thumb"]:
        assert abs(o["thumb"]["x"] - on[0]["x"]) < 1.5 and abs(o["thumb"]["w"] - on[0]["w"]) < 1.5, \
            f"{tag}: Schieber nicht unter der Stufe {o['thumb']} {on[0]}"


def _open(page, base: str, lang: str) -> None:
    q = "&page=en" if lang == "en" else ""
    page.goto(base + f"/r/{ROOM}?go=1{q}")
    page.wait_for_selector("#vh-join-gate", timeout=15000)
    page.click("#vh-join-gate")
    mo._wait(page, "() => window.lkRoom && window.lkRoom.state === 'connected'", 15000)


def _poll(fn, limit: float = 6.0, what: str = ""):  # noqa: ANN001, ANN202
    end = time.time() + limit
    last = None
    while time.time() < end:
        last = fn()
        if last:
            return last
        time.sleep(0.1)
    raise AssertionError(f"Timeout: {what} (zuletzt {last})")


SHOWN = "() => { const e = document.getElementById('vh-takt'); return e && !e.hidden && e.getClientRects().length > 0; }"
DIAG = """() => ({ takt_hidden: document.getElementById('vh-takt').hidden,
  agent_in: document.getElementById('vh-transcript-wrap').classList.contains('vh-agent-in'),
  in_call: document.getElementById('vh-presence').classList.contains('vh-in-call'),
  state: window.lkRoom && window.lkRoom.state,
  remotes: window.lkRoom ? [...window.lkRoom.remoteParticipants.keys()] : [] })"""


def _shown(page, what: str, timeout: int = 10000) -> None:
    try:
        page.wait_for_function(SHOWN, timeout=timeout)
    except Exception as e:  # noqa: BLE001
        raise AssertionError(f"Regler nicht sichtbar ({what}): {page.evaluate(DIAG)}") from e


def _expand(page) -> None:
    """Regler aufklappen (seit 10.10. eingeklappt: Chip "Updates: ..."), Schieber abwarten."""
    if page.evaluate("() => document.getElementById('vh-takt').classList.contains('vh-takt-min')"):
        page.click("#vh-takt-chip")
    page.wait_for_function("() => !document.getElementById('vh-takt').classList.contains('vh-takt-min')"
                           " && document.getElementById('vh-takt-seg').getBoundingClientRect().width > 0", timeout=5000)
    time.sleep(0.3)


def _tap(page, stage: str) -> None:
    _expand(page)
    page.click(f'#vh-takt-seg [data-takt="{stage}"]')


def _visible(page, sel: str) -> bool:
    return page.evaluate(f"""() => {{ const e = document.querySelector('{sel}'); if (!e || e.hidden) return false;
      const cs = getComputedStyle(e); return cs.display !== 'none' && cs.visibility !== 'hidden' && e.getClientRects().length > 0; }}""")


def _one(browser, base, lk_url, lang, w, h, shot_dir) -> list[str]:
    tag = f"{lang}_{w}"
    phone = w < 700
    ok_txt = OK_EN if lang == "en" else OK_DE
    notes: list[str] = []
    ctx = browser.new_context(permissions=["microphone"], locale="en-US" if lang == "en" else "de-DE",
                              viewport={"width": w, "height": h}, device_scale_factor=2)
    page = ctx.new_page()
    errors: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    mo._route(page, lk_url)
    shot = (lambda n: page.screenshot(path=os.path.join(shot_dir, f"{tag}_{n}.png"))) if shot_dir else (lambda n: None)
    peers = Peers(lk_url)
    try:
        _open(page, base, lang)
        peers.run(peers.join_worker())
        # hidden: Worker meldet sich, aber kein Agent -> Regler aus, Plus sichtbar
        time.sleep(1.0)
        assert not _visible(page, "#vh-takt"), f"{tag}: Regler ohne Agent sichtbar"
        assert _visible(page, "#vh-pres-add" if phone else "#vh-pres-plus"), f"{tag}: Plus-Pill fehlt ohne Agent"
        shot("0_ohne_agent")
        # shown: Claude kommt -> Regler mit Default "1 Min"
        peers.run(peers.join_claude())
        _shown(page, "Agent kommt")
        time.sleep(0.8)
        _expand(page)
        o = page.evaluate(BOX)
        assert [s["t"] for s in o["segs"]] == LABEL[lang], f"{tag}: Stufen {[s['t'] for s in o['segs']]}"
        assert [s["t"] for s in o["segs"] if s["on"]] == [LABEL[lang][DEFAULT_IX]], f"{tag}: Default nicht 1 Min"
        label = page.evaluate("() => document.getElementById('vh-takt-l').textContent")
        assert label == ("Delta status updates:" if lang == "en" else "Delta gibt Statusupdates:"), label
        st = peers._takt_state()
        assert st["stage"] == "1min" and st["user_set"] is False and st["mode"] == "minute", f"{tag}: Worker-Default {st}"
        _layout(o, phone, tag + " default")
        if phone:
            tt = page.evaluate("() => getComputedStyle(document.querySelector('#vh-takt .vh-takt-l')).textTransform")
            assert tt == "uppercase", f"{tag}: Kartentitel nicht in Versalien"
        shot("1_default_1min")
        # Wechsel sendet delta.takt: 2 Min -> Worker min:2
        _tap(page, "2min")
        _poll(lambda: (s := peers._takt_state())["stage"] == "2min" and s["mode"] == "min:2" and s,
              what="Worker 2min nach Klick")
        assert page.evaluate(BOX)["ok"]["text"] == ok_txt["2min"]
        time.sleep(0.4)
        _layout(page.evaluate(BOX), phone, tag + " 2min")
        shot("1b_klick_2min")
        notes.append("Klick 2 Min -> delta.takt -> Worker min:2")
        _poll(lambda: page.evaluate("() => document.getElementById('vh-takt-ok').hidden"), limit=9.0,
              what="Bestätigung 2 Min weg")  # 6 s, danach klappt der Regler ein
        # click: Laufend -> sofort beim Worker, Board-Wechsel -> Takt-Ansage
        _tap(page, "live")
        o = page.evaluate(BOX)
        assert o["ok"] and o["ok"]["text"] == ok_txt["live"] and o["ok"]["svg"], f"{tag}: Bestätigung {o['ok']}"
        # Akzent = Stilfarbe (--vh-teal folgt --vh-delta-color, seit 17.10. nicht mehr fest #6dc9d9)
        accent = page.evaluate("""() => { const d = document.createElement('i'); d.style.color = 'var(--vh-teal)';
            document.body.appendChild(d); const c = getComputedStyle(d).color; d.remove(); return c; }""")
        assert accent not in ("", "rgba(0, 0, 0, 0)"), f"{tag}: --vh-teal leer"
        assert o["ok"]["color"] == accent, f"{tag}: Bestätigung nicht in Akzentfarbe {o['ok']['color']} != {accent}"
        st = _poll(lambda: (s := peers._takt_state())["stage"] == "live" and s, what="Worker live")
        assert st["user_set"] is True, st
        n0 = sum(1 for r in peers.session.replies if (r.instructions or "").startswith(TAKT_MARK))
        peers.run(peers.send(CLAUDE, "operator.status", {"doing": "baut den Login-Fix", "open": [], "done": []}))
        _poll(lambda: sum(1 for r in peers.session.replies if (r.instructions or "").startswith(TAKT_MARK)) > n0,
              what="Takt-Ansage nach Board-Wechsel (Laufend)")
        notes.append("live: Board-Wechsel -> Takt-Ansage")
        # click2: Alle 5 Min
        _tap(page, "5min")
        time.sleep(0.4)
        o = page.evaluate(BOX)
        assert o["ok"]["text"] == ok_txt["5min"], o["ok"]
        _poll(lambda: peers._takt_state()["stage"] == "5min", what="Worker 5min")
        ls = page.evaluate("() => localStorage.getItem('vh-takt-v2')")
        assert ls == "5min", f"{tag}: localStorage {ls}"
        _layout(o, phone, tag + " bestaetigung")
        shot("2_bestaetigung_alle5min")
        notes.append(f"Boxen ok: takt={ {k: round(v) for k, v in o['#vh-takt'].items()} }")
        # Sprache -> Regler: "Hör auf mit Updates" -> Aus, mit Bestätigung
        page.evaluate("() => { const o = document.getElementById('vh-takt-ok'); o.hidden = true; o.textContent = ''; }")
        peers.run(peers.voice(VOICE[lang]["off"]))
        _poll(lambda: page.evaluate(BOX)["ok"], what="Bestätigung nach Sprache")
        _expand(page)
        time.sleep(0.4)  # Schieber-Animation (0,2 s)
        o = page.evaluate(BOX)
        _layout(o, phone, tag + " sprache-aus")
        assert [s["t"] for s in o["segs"] if s["on"]] == [LABEL[lang][0]], f"{tag}: Sprache aus {o['segs']}"
        assert o["ok"]["text"] == ok_txt["off"], o["ok"]
        assert peers._takt_state()["stage"] == "off"
        assert page.evaluate("() => localStorage.getItem('vh-takt-v2')") == "off"
        shot("2b_sprache_aus")
        # Wert ohne Stufe per Sprache -> Extra-Pill aktiv
        peers.run(peers.voice(VOICE[lang]["every10"]))
        _expand(page)
        _poll(lambda: len(page.evaluate(BOX)["segs"]) == N + 1, what="Extra-Pill")
        time.sleep(0.4)
        o = page.evaluate(BOX)
        assert [s["t"] for s in o["segs"] if s["on"]] == [XPILL[lang]["every10"]], f"{tag}: Extra-Pill {o['segs']}"
        assert o["ok"]["text"] == ok_txt["every10"], o["ok"]
        st = peers._takt_state()
        assert st["mode"] == "min:10" and st["every_min"] == 10, st
        assert page.evaluate("() => localStorage.getItem('vh-takt-v2')") == "every:10"
        _layout(o, phone, tag + " extra-pill")
        shot("2c_sprache_alle10min_extra_pill")
        notes.append(f"Extra-Pill ok ({N + 1} Pills, min. Breite {min(round(x['w']) for x in o['segs'])} px)")
        # Regler -> Delta: normale Stufe -> Pill weg
        _tap(page, "5min")
        _poll(lambda: len(page.evaluate(BOX)["segs"]) == N, what="Extra-Pill weg")
        _poll(lambda: peers._takt_state()["stage"] == "5min", what="Worker 5min nach Extra-Pill")
        # Sekunden-Takt per Sprache (Produktentscheidung 16.10.: "alle 15 Sekunden") -> Extra-Pill, gemerkt
        peers.run(peers.voice(VOICE[lang]["sec15"]))
        _expand(page)
        _poll(lambda: [s["t"] for s in page.evaluate(BOX)["segs"] if s["on"]] == [XPILL[lang]["sec15"]],
              what="Extra-Pill 15 s")
        time.sleep(0.4)
        o = page.evaluate(BOX)
        assert o["ok"]["text"] == ok_txt["sec15"], o["ok"]
        st = peers._takt_state()
        assert st["mode"] == "sec:15" and st["every_sec"] == 15 and st["stage"] is None, st
        assert page.evaluate("() => localStorage.getItem('vh-takt-v2')") == "sec:15"
        _layout(o, phone, tag + " sekunden")
        shot("2d_sprache_alle15s_extra_pill")
        notes.append("Sekunden: Extra-Pill 15 s, Worker sec:15, gemerkt")
        # "Jede Minute" per Sprache -> Stufe 1 Min (seit 19.10. keine Extra-Pill), bleibt für Reload
        peers.run(peers.voice(VOICE[lang]["every1"]))
        _expand(page)
        _poll(lambda: [s["t"] for s in page.evaluate(BOX)["segs"] if s["on"]] == [LABEL[lang][DEFAULT_IX]],
              what="Stufe 1 Min nach Sprache")
        assert page.evaluate(BOX)["ok"]["text"] == ok_txt["every1"]
        assert page.evaluate("() => localStorage.getItem('vh-takt-v2')") == "1min"
        # reload im selben Call: Stand des Workers
        _open(page, base, lang)
        _shown(page, "Reload")
        time.sleep(0.6)
        _expand(page)
        o = page.evaluate(BOX)
        assert [s["t"] for s in o["segs"] if s["on"]] == [LABEL[lang][DEFAULT_IX]], f"{tag}: nach Reload {o['segs']}"
        assert o["ok"] is None, f"{tag}: Bestätigung nach Reload ohne Klick"
        _layout(o, phone, tag + " reload")
        shot("3_reload")
    finally:
        peers.run(peers.close())
    # next: neuer Call, frischer Worker (Default), gleiche localStorage
    peers = Peers(lk_url)
    try:
        time.sleep(0.5)
        _open(page, base, lang)
        peers.run(peers.join_worker())
        peers.run(peers.join_claude())
        _poll(lambda: (s := peers._takt_state())["mode"] == "minute" and s["user_set"] and s,
              what="gemerkter Wert (jede Minute) beim neuen Worker")
        _shown(page, "neuer Call")
        time.sleep(1.5)
        _expand(page)
        st = peers._takt_state()
        assert st["asked"] is False, f"{tag}: Delta fragt trotz gemerkter Stufe {st}"
        o = page.evaluate(BOX)
        assert [s["t"] for s in o["segs"] if s["on"]] == [LABEL[lang][DEFAULT_IX]], f"{tag}: neuer Call {o['segs']}"
        _layout(o, phone, tag + " next")
        shot("4_naechster_call_1min")
        _tap(page, "live")
        _poll(lambda: peers._takt_state()["stage"] == "live", what="Worker live im neuen Call")
        notes.append("next call: Worker 1 Min/user_set, keine Frage; Laufend gesendet")
    finally:
        peers.run(peers.close())
    # ask: gemerktes "Nur auf Frage" gilt seit 19.10. wie jede Wahl (Default 1 Min, keine Frage);
    # alte Wahl unter vh-takt-v1 zählt nicht mehr (neuer Default für alle)
    peers = Peers(lk_url)
    try:
        time.sleep(0.5)
        page.evaluate("() => { localStorage.setItem('vh-takt-v2', 'ask'); localStorage.setItem('vh-takt-v1', 'live'); }")
        _open(page, base, lang)
        peers.run(peers.join_worker())
        peers.run(peers.join_claude())
        _shown(page, "neuer Call mit gemerktem ask")
        st = _poll(lambda: (s := peers._takt_state())["user_set"] and s, what="gemerktes ask gesendet")
        assert st["stage"] == "ask" and st["asked"] is False, f"{tag}: ask-Call {st}"
        time.sleep(1.0)
        q = ("How often should I tell you", "Wie oft soll ich dir sagen")
        assert not any(t.startswith(q) for t in peers.session.said), f"{tag}: Takt-Frage {peers.session.said}"
        _expand(page)
        o = page.evaluate(BOX)
        assert [s["t"] for s in o["segs"] if s["on"]] == [LABEL[lang][1]], f"{tag}: ask-Call {o['segs']}"
        _layout(o, phone, tag + " ask")
        shot("5_gemerktes_ask_keine_frage")
        notes.append("ask gemerkt: gesendet, keine Takt-Frage")
        assert not errors, f"{tag}: Console-Errors {errors[:5]}"
    finally:
        peers.run(peers.close())
        ctx.close()
    return notes


def run(shot_dir: str | None) -> int:
    proc, lk_url, tmp = mo._start_lk()
    srv, base = _serve()
    results = []
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
            for lang, w, h in (("de", 1280, 800), ("de", 390, 844), ("de", 320, 640), ("en", 1280, 800), ("en", 390, 844)):
                try:
                    notes = _one(browser, base, lk_url, lang, w, h, shot_dir)
                    results.append((f"{lang} {w}", True, "; ".join(notes)))
                except Exception as e:  # noqa: BLE001
                    results.append((f"{lang} {w}", False, repr(e)[:600]))
            browser.close()
    finally:
        srv.shutdown()
        proc.terminate()
        shutil.rmtree(tmp, ignore_errors=True)
    for name, good, detail in results:
        print(f"{'PASS' if good else 'FAIL'} {name}: {detail}")
    print(json.dumps({"pass": sum(r[1] for r in results), "total": len(results)}))
    return 0 if all(r[1] for r in results) else 1


if __name__ == "__main__":
    d = sys.argv[1] if len(sys.argv) > 1 else None
    if d:
        Path(d).mkdir(parents=True, exist_ok=True)
    sys.exit(run(d))
