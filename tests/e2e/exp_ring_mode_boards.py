"""E2E (headless Chromium): Ring-Modus wählen, während Boards offen sind.

Produktentscheidung 20.10.: Sind Boards/Panels offen und Inhaber ändert über die Ringauswahl (Design-Panel) den Modus
(Normal, Musik, Zen) oder den Style, muss das funktionieren:
  - Öffnen der Ringauswahl darf die Boards schließen, Schließen der Ringauswahl öffnet genau die vorher
    offenen wieder.
  - Der gewählte Modus bleibt (kein Rücksprung auf Zen durch Auto-Zen bei offenen Panels).
  - Jeder frisch geöffnete Call startet in Zen, egal was ein früherer Call gespeichert hat.
  - Die aktive Wahl gilt für diesen Call (auch nach Neuladen derselben Seite), ein neuer Call startet wieder in Zen.

Geprüft (voice.html?exp=1) bei 1280, 390 und 320 px, je ein Screenshot nach VH_SHOTS (optional):
  Desktop: Board + Log auf · Ringauswahl auf (Boards zu) · Normal · zu → Board + Log wieder auf, normal ·
           Ringauswahl auf · Style + Musik · zu → music, Boards auf · Board-Knopf bei offener Ringauswahl →
           nur Board auf (Tipp gilt) · Neuladen → music · neuer Call → zen
  Handy:   Log-Tab auf · Ringauswahl auf · Normal · zu → Log-Tab wieder auf, normal
  Positivkontrolle: ohne offene Boards bleibt nach dem Schließen alles zu (nichts wird erfunden).
  0 Console-Errors (404 /api ausgenommen), kein horizontaler Scroll.

Lauf: python3 tests/e2e/exp_ring_mode_boards.py      (Exit 0 = grün)
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mobile_board_sheet as MB  # noqa: E402
import multi_operator_ui as mo  # noqa: E402

SHOTS = os.environ.get("VH_SHOTS")

HELPERS = r"""
window.__t = {
  W: ms => new Promise(r => setTimeout(r, ms)),
  on: () => [...document.querySelectorAll('.vh-dpx-modes button.on')].map(b => b.dataset.m).join(),
  vis: id => { const e = document.getElementById(id); return !!e && e.getClientRects().length > 0; },
  open: () => { const b = document.getElementById('btn-vh-design'); b.click(); },
  close: () => document.getElementById('vh-dp-close').click(),
  dp: () => !document.getElementById('vh-design-panel').hidden,
  // Sheet/Panel blenden animiert ein (Software-GPU langsam): bis zu ms warten, dann trotzdem prüfen
  until: async (f, ms) => { const t0 = performance.now(); while (!f() && performance.now() - t0 < ms) await new Promise(r => setTimeout(r, 100)); },
};
"""

DESKTOP_JS = r"""
async () => {
  const t = window.__t, o = { bad: [], steps: [] };
  const step = (what, mode, boards) => {
    const got = t.on(), b = t.vis('vh-opp-board'), l = t.vis('vh-opp-log');
    o.steps.push(what + ': ' + got + ' board ' + b + ' log ' + l + ' design ' + t.dp());
    if (mode && got !== mode) o.bad.push(what + ': Modus ' + got + ' statt ' + mode);
    if (boards && (b !== boards[0] || l !== boards[1])) o.bad.push(what + ': Boards ' + [b, l] + ' statt ' + boards);
  };
  step('Start frischer Call', 'zen', [false, false]);
  // Positivkontrolle: ohne offene Boards öffnet das Schließen der Ringauswahl nichts
  t.open(); await t.W(500); t.close(); await t.W(700); step('ohne Boards auf/zu', 'zen', [false, false]);
  window.vhOppSet('board', true); window.vhOppSet('log', true); await t.W(700);
  step('Board + Log auf', 'zen', [true, true]);
  t.open(); await t.W(700); step('Ringauswahl auf', null, [false, false]);
  document.querySelector('.vh-dpx-modes button[data-m=normal]').click(); await t.W(700);
  step('Normal gewählt', 'normal');
  t.close(); await t.until(() => t.vis('vh-opp-board') && t.vis('vh-opp-log'), 4000); step('Ringauswahl zu', 'normal', [true, true]);
  await t.W(1200); step('1,2 s später', 'normal', [true, true]);
  t.open(); await t.W(600);
  const tile = [...document.querySelectorAll('.vh-dpx-sw[data-exp]')].find(x => !x.classList.contains('on'));
  if (tile) { tile.click(); await t.W(600); }
  document.querySelector('.vh-dpx-modes button[data-m=music]').click(); await t.W(900);
  step('Style + Musik gewählt', 'music');
  t.close(); await t.until(() => t.vis('vh-opp-board') && t.vis('vh-opp-log'), 4000); step('Ringauswahl zu (Musik)', 'music', [true, true]);
  // Tippt der Mensch bei offener Ringauswahl selbst den Board-Knopf: sein Tipp gilt (Board auf), kein Doppel-Umschalten
  t.open(); await t.W(600);
  const bb = document.getElementById('btn-vh-board');
  bb.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true })); bb.click();
  await t.until(() => t.vis('vh-opp-board'), 4000); await t.W(300);
  step('Board-Knopf bei offener Ringauswahl', 'music', [true, false]);
  if (t.dp()) o.bad.push('Ringauswahl nach Board-Knopf noch offen');
  return o;
}
"""

PHONE_JS = r"""
async () => {
  const t = window.__t, o = { bad: [], steps: [] };
  const step = (what, mode, log) => {
    const got = t.on(), l = t.vis('vh-opp-log');
    o.steps.push(what + ': ' + got + ' log ' + l + ' design ' + t.dp());
    if (mode && got !== mode) o.bad.push(what + ': Modus ' + got + ' statt ' + mode);
    if (log !== undefined && l !== log) o.bad.push(what + ': Log ' + l + ' statt ' + log);
  };
  step('Start frischer Call', 'zen', false);
  window.vhOppSet('log', true); await t.W(900); step('Log-Tab auf', 'zen', true);
  t.open(); await t.W(700); step('Ringauswahl auf', null);
  document.querySelector('.vh-dpx-modes button[data-m=normal]').click(); await t.W(700);
  step('Normal gewählt', 'normal');
  t.close(); await t.until(() => t.vis('vh-opp-log'), 4000);
  step('Ringauswahl zu', 'normal', true);
  return o;
}
"""

READY = (
    "() => { const f = document.getElementById('vh-exp-ring'); "
    "return !!(f && f.contentWindow.__lab && document.querySelector('.vh-dpx-modes')); }"
)
# früherer Call hat Normal dauerhaft gespeichert (work: false); Board-Zustand frisch
INIT = (
    "try { if (!sessionStorage.getItem('vhx-init')) { sessionStorage.setItem('vhx-init', '1');"
    " localStorage.setItem('vh-swipe-hint-v1', '1'); localStorage.removeItem('vh-opp-v1');"
    " localStorage.setItem('vh-exp-p-v1', JSON.stringify({ pm: 2, work: false, per: {} })); } } catch (_) {}"
)


def _ready(p):
    p.wait_for_function(READY, timeout=30000)
    time.sleep(1.5)
    p.evaluate(HELPERS)


def _call(browser, base, lk, w, h, touch, errs):
    """Echter Call (lokaler livekit-server) mit Agent Claude, Status + Aktivität; Experimental-Ring an."""
    peers = MB.Peers(lk)
    ctx = browser.new_context(
        permissions=["microphone"],
        locale="de-DE",
        viewport={"width": w, "height": h},
        has_touch=touch,
        is_mobile=touch,
    )
    ctx.add_init_script(INIT)
    p = ctx.new_page()
    p.on(
        "console",
        lambda m: (
            errs.append(m.text)
            if m.type == "error" and "404" not in m.text and "favicon" not in m.text
            else None
        ),
    )
    p.on("pageerror", lambda e: errs.append(str(e)))
    mo._route(p, lk)
    p.goto(base + f"/r/{mo.ROOM}?go=1&exp=1")
    p.wait_for_selector("#vh-join-gate", timeout=15000)
    p.click("#vh-join-gate")
    mo._wait(p, "() => window.lkRoom && window.lkRoom.state === 'connected'", 15000)
    peers.run(peers.join_all())
    mo._wait(p, "() => !document.getElementById('btn-vh-board').hidden", 10000)
    peers.run(peers.send(mo.CLAUDE, "operator.status", MB.BOARD))
    peers.run(peers.send(mo.CLAUDE, "operator.activity", {"lines": MB.LINES, "ts": time.time()}))
    time.sleep(1.0)
    _ready(p)
    if not touch:  # erster Status blendet das Board einmal ein; Ausgang: alles zu
        p.evaluate("() => { window.vhOppSet('board', false); window.vhOppSet('log', false); }")
        time.sleep(0.5)
    return ctx, p, peers


def _hscroll(p) -> bool:
    return bool(p.evaluate("() => document.documentElement.scrollWidth > innerWidth + 1"))


def _shot(p, name):
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        p.screenshot(path=str(Path(SHOTS) / name))


def main() -> int:
    proc, lk, tmp = mo._start_lk()
    srv, base = MB._serve(MB.WEB)
    errs: list[str] = []
    bad: list[str] = []
    steps: list[str] = []
    try:
        with sync_playwright() as pw:
            b = pw.chromium.launch(
                args=[
                    "--use-fake-ui-for-media-stream",
                    "--use-fake-device-for-media-stream",
                    "--use-gl=angle",
                    "--use-angle=swiftshader",
                    "--enable-unsafe-swiftshader",
                ]
            )
            # Desktop
            ctx, p, peers = _call(b, base, lk, 1280, 800, False, errs)
            o = p.evaluate(DESKTOP_JS)
            steps += ["1280 " + s for s in o["steps"]]
            bad += ["1280 " + s for s in o["bad"]]
            _shot(p, "1280-nach-ringauswahl.png")
            p.evaluate("() => window.__t.open()")
            time.sleep(0.6)
            _shot(p, "1280-ringauswahl-offen.png")
            p.evaluate("() => window.__t.close()")
            time.sleep(0.6)
            if _hscroll(p):
                bad.append("1280 horizontaler Scroll")
            # Neuladen derselben Seite (derselbe Call): Wahl bleibt
            p.reload(wait_until="load")
            _ready(p)
            m = p.evaluate("() => window.__t.on()")
            steps.append("1280 Neuladen: " + m)
            if m != "music":
                bad.append(f"1280 Neuladen: Modus {m} statt music")
            # neuer Call (neuer Tab, gespeicherter Stand im localStorage bleibt): Zen
            p.close()
            p2 = ctx.new_page()
            p2.on("pageerror", lambda e: errs.append(str(e)))
            mo._route(p2, lk)
            p2.goto(base + f"/r/{mo.ROOM}?exp=1", wait_until="domcontentloaded")
            p2.bring_to_front()
            _ready(p2)
            m = p2.evaluate("() => window.__t.on()")
            steps.append("1280 neuer Call: " + m)
            if m != "zen":
                bad.append(f"1280 neuer Call: Modus {m} statt zen")
            ctx.close()
            peers.run(peers.close())
            # Handy
            for w, h in ((390, 844), (320, 640)):
                ctx, p, peers = _call(b, base, lk, w, h, True, errs)
                o = p.evaluate(PHONE_JS)
                steps += [f"{w} " + s for s in o["steps"]]
                bad += [f"{w} " + s for s in o["bad"]]
                _shot(p, f"{w}-nach-ringauswahl.png")
                p.evaluate("() => window.__t.open()")
                time.sleep(0.6)
                _shot(p, f"{w}-ringauswahl-offen.png")
                p.evaluate("() => window.__t.close()")
                if _hscroll(p):
                    bad.append(f"{w} horizontaler Scroll")
                ctx.close()
                peers.run(peers.close())
            b.close()
    finally:
        srv.shutdown()
        proc.terminate()
        import shutil

        shutil.rmtree(tmp, ignore_errors=True)
    if errs:
        bad.append(f"Console-Errors: {errs[:5]}")
    print("\n".join(steps))
    if bad:
        print("ROT:")
        for x in bad:
            print("  -", x)
        return 1
    print("GRÜN")
    return 0


if __name__ == "__main__":
    sys.exit(main())
