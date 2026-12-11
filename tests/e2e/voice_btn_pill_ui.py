"""E2E (headless Chromium, gemockter LiveKit-Raum): Stimmen-Knopf #vh-voice-btn ist KLEIN (Regression #772, Produktentscheidung 29.10.).

Knopf so hoch wie die Status-Pille "CLI aktiv" (+-2 px, gleiche Schrift), nie eine volle Zeile (Breite <= Inhalt + Padding),
bei 320/390/1280, vor dem Call, im Call ohne/mit Agent (mit CLI-Pille), Mitschrift klein/normal, Ring aus.
Position: UNTEN in der Zeile der Pillen, direkt rechts neben "CLI aktiv" (gleiche Mittellinie, Abstand <= 16 px), in jedem Modus. Immer sichtbar, frei klickbar,
keine Überlappung mit Chips/Pillen, keine horizontale Scrollbar, 0 Console-Errors. Klick öffnet die Stimmenwahl.
Lauf: uv run -q --with playwright python tests/e2e/voice_btn_pill_ui.py [shot_dir]  (Exit 0 = grün)
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))

from operator_alive_ui import API, _route, _serve  # noqa: E402
from voice_window_ui import CATALOG  # noqa: E402

API.setdefault("/api/voices", {"voices": []})
API.setdefault("/api/room/watch-interval", {"minutes": 15})
ROOM = "calm-ember-tide-XTWQ"
ARGS = ["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"]
INIT = ("try { localStorage.setItem('vh-mode-v1', 'speech'); localStorage.setItem('vh-theme-v1', 'dark');"
        " localStorage.setItem('vh-purpose-dismissed-v1', '1'); } catch (_) {}")
MEASURE = """() => {
  const r = (e) => { if (!e || e.hidden) return null; const cs = getComputedStyle(e); if (cs.display === 'none' || cs.visibility === 'hidden') return null;
    const b = e.getBoundingClientRect(); return b.width ? { l: b.left, t: b.top, r: b.right, b: b.bottom, w: b.width, h: b.height, cy: (b.top + b.bottom) / 2,
      fs: cs.fontSize, ff: cs.fontFamily } : null; };
  const q = (s) => r(document.querySelector(s));
  const btn = q('#vh-voice-btn'), pill = q('#vh-transport .vh-tp-chip'), wrap = q('#vh-transcript-wrap');
  let free = false;
  if (btn) { const t = document.elementFromPoint((btn.l + btn.r) / 2, (btn.t + btn.b) / 2); free = !!t && !!t.closest('#vh-voice-btn'); }
  const bt = document.querySelector('#vh-voice-btn');
  const nat = bt ? [...bt.children].reduce((a, c) => a + c.scrollWidth, 0) : 0;
  const cs = bt ? getComputedStyle(bt) : null;
  return { btn, pill, wrap, free, nat, pad: cs ? parseFloat(cs.paddingLeft) + parseFloat(cs.paddingRight) + 2 + parseFloat(cs.columnGap || 6) : 0,
    tile: document.documentElement.classList.contains('vh-tiles') && !!document.querySelector('#vh-transcript-wrap.vh-tile-on'),
    vw: innerWidth, sx: document.documentElement.scrollWidth > innerWidth + 1,
    others: ['#vh-pres-plus', '#vh-presence .vh-pres-chip[data-slot="agent"]', '#vh-presence .vh-pres-chip[data-slot="user"]',
      '#vh-presence .vh-pres-chip[data-slot="voice-ai"]', '#vh-takt-chip', '#vh-transport .vh-tp-chip'].map((s) => [s, q(s)]) };
}"""


def ov(a, b) -> float:
    return max(0.0, min(a["r"], b["r"]) - max(a["l"], b["l"])) * max(0.0, min(a["b"], b["b"]) - max(a["t"], b["t"]))


def run(shot_dir: str | None) -> int:
    srv, base = _serve()
    rows: list[tuple[str, bool, str]] = []

    def ck(name: str, ok: bool, detail: str = "") -> None:
        rows.append((name, bool(ok), detail[:500]))

    def check(page, tag: str, want_row: bool = False) -> None:
        m = page.evaluate(MEASURE)
        b = m["btn"]
        ck(f"{tag}: visible + free", bool(b) and m["free"] and b["l"] >= 0 and b["r"] <= m["vw"] + 1, json.dumps(m["btn"]))
        if not b:
            return
        ck(f"{tag}: compact height (<=30)", b["h"] <= 30, f"h={b['h']}")
        ck(f"{tag}: width <= content + padding (never full row)", b["w"] <= m["nat"] + m["pad"] + 8 and b["w"] < max(m["vw"] * 0.7, 200),
           f"w={b['w']} nat={m['nat']} pad={m['pad']}")
        if m["pill"]:
            ck(f"{tag}: height == status pill (+-2)", abs(b["h"] - m["pill"]["h"]) <= 2, f"{b['h']} vs {m['pill']['h']}")
            ck(f"{tag}: font like status pill", b["fs"] == m["pill"]["fs"] and b["ff"] == m["pill"]["ff"], f"{b['fs']} vs {m['pill']['fs']}")
            if want_row:
                gap = b["l"] - m["pill"]["r"]
                ck(f"{tag}: same row as CLI pill, directly right of it", abs(b["cy"] - m["pill"]["cy"]) <= 3 and -1 <= gap <= 16,
                   f"cy {b['cy']} vs {m['pill']['cy']}, gap {gap}")
        wr = m["wrap"]
        if wr and (m["tile"] or not m["pill"]):   # mit Pille (Handy-Sheet, Pillen-Zeile bestimmt die Lage) gilt die Nachbarschaft zur Pille
            ck(f"{tag}: bottom area of the transcript window", b["cy"] >= wr["t"] + wr["h"] * 0.6 and b["b"] <= wr["b"] + 2,
               f"btn {b['t']}-{b['b']} wrap {wr['t']}-{wr['b']}")
        hit = [(s, round(ov(b, o))) for s, o in m["others"] if o and ov(b, o) > 1]
        ck(f"{tag}: overlaps nothing", not hit, json.dumps(hit))
        ck(f"{tag}: no h-scroll", not m["sx"])

    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=ARGS)
        for w, h in ((1280, 800), (390, 844), (320, 700)):
            phone = w < 500
            kw = {"is_mobile": True, "has_touch": True} if phone else {}
            ctx = browser.new_context(permissions=["microphone"], viewport={"width": w, "height": h}, **kw)
            ctx.add_init_script(INIT)
            page = ctx.new_page()
            errs: list[str] = []
            page.on("console", lambda m, errs=errs: errs.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e, errs=errs: errs.append(str(e)))
            _route(page)
            page.route("**/api/voices", lambda r: r.fulfill(status=200, body=json.dumps(CATALOG), content_type="application/json"))
            tag = str(w)
            try:
                page.goto(base + "/")
                page.wait_for_selector("#vh-voice-btn:not([hidden])", timeout=8000)
                page.wait_for_timeout(500)
                check(page, f"{tag} before call")
                page.goto(base + f"/r/{ROOM}?go=1")
                page.wait_for_selector("#vh-join-gate", timeout=15000)
                page.click("#vh-join-gate")
                page.wait_for_function("() => window.lkRoom && window.lkRoom.state === 'connected'", timeout=10000)
                page.wait_for_timeout(500)
                check(page, f"{tag} call, no agent")
                page.evaluate("() => window.lkRoom._agentJoin('agent-AJ_test1')")
                page.wait_for_function("() => window.lkRoom && window.lkRoom.micOn", timeout=5000)
                page.evaluate("""() => { const r = window.lkRoom, p = { identity: 'claude-cli-x1', name: 'CLI', kind: 'STANDARD',
                  attributes: { 'vh.role': 'agent', 'vh.name': 'Codex', 'vh.transport': 'cli', 'vh.owner_agent': '1' }, trackPublications: new Map(), audioTrackPublications: new Map() };
                  r.remoteParticipants.set(p.identity, p); r.emit('ParticipantConnected', p); }""")
                page.evaluate("""() => window.lkRoom._data('agent-AJ_test1', 'delta.takt', {active: true})""")
                page.wait_for_timeout(900)
                check(page, f"{tag} call + agent + CLI pill", want_row=True)
                if shot_dir:
                    page.screenshot(path=str(Path(shot_dir) / f"voicebtn-{tag}-call.png"))
                if not phone:
                    for st in ("min", "bottom"):
                        page.evaluate(f"() => window.vhTranscriptSet('{st}')")
                        page.wait_for_timeout(500)
                        check(page, f"{tag} transcript={st}", want_row=True)
                        if shot_dir:
                            page.screenshot(path=str(Path(shot_dir) / f"voicebtn-{tag}-{st}.png"))
                    for k in ("board", "log", "dec"):   # Fenster-Raster (tiles.js): Knopf IN der Pillen-Zeile
                        page.evaluate(f"() => window.vhOppSet('{k}', true)")
                    for st in ("min", "bottom"):
                        page.evaluate(f"() => window.vhTranscriptSet('{st}')")
                        page.wait_for_timeout(700)
                        check(page, f"{tag} grid transcript={st}", want_row=True)
                        if shot_dir:
                            page.screenshot(path=str(Path(shot_dir) / f"voicebtn-{tag}-grid-{st}.png"))
                    if page.locator("#btn-vh-ring").count() and page.locator("#btn-vh-ring").is_visible():
                        page.click("#btn-vh-ring")
                        page.wait_for_timeout(400)
                        check(page, f"{tag} ring off", want_row=True)
                page.click("#vh-voice-btn", timeout=3000)
                page.wait_for_selector("#vh-vw:not([hidden]) .vh-vw-row", timeout=5000)
                ck(f"{tag}: click opens voice window", True)
                bad = [e for e in errs if "favicon" not in e and "404" not in e]
                ck(f"{tag}: console errors", not bad, "; ".join(bad[:3]))
            except Exception as e:  # noqa: BLE001
                ck(f"{tag} run", False, repr(e))
            ctx.close()
        browser.close()
    srv.shutdown()
    bad = [r for r in rows if not r[1]]
    for n, ok, d in rows:
        print(("PASS " if ok else "FAIL ") + n + ("" if ok else "  -> " + d))
    print(f"{len(rows) - len(bad)}/{len(rows)} ok")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(run(sys.argv[1] if len(sys.argv) > 1 else None))
