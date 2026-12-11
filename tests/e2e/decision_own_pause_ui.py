"""E2E (headless Chromium, gemockter LiveKit-Raum wie decision_undo_ui.py): Fokus ins Feld "eigene Antwort" hält den
Sende-Countdown an (Produktentscheidung 21.10.2026: Option geklickt, dann ins Textfeld, die Option ging trotzdem raus).

320 x 568 und 390 x 844 (Touch, Handy-Sheet) sowie 1280 x 800 (Maus), echte Klicks bzw. Taps, gesendete
delta.decide-Pakete mitgeschnitten (nichts verlässt den Browser vor Ablauf des Countdowns):
  pause     Option A, nach 1 s ins Textfeld: Countdown weg, A nicht mehr vorgemerkt, Fokus bleibt im Feld;
            Blur ohne Text startet nichts neu; nach 6 s ist nichts gesendet
  own       danach eigene Antwort + Enter (Fokus bleibt im Feld, Neuzeichnen mittendrin): kommt nach 5 s als other an
  typing    Ja, dann Feld antippen, tippen, wieder löschen, Blur: nichts; erneut Ja: kommt nach 5 s an
  control   Positivkontrolle: Option ohne Textfeld kommt nach 5 s an
Je Lauf 0 Console-Errors. Lauf: python tests/e2e/decision_own_pause_ui.py [shot_dir]
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))

from operator_alive_ui import _route, _serve  # noqa: E402
from window_layout_ui import _setup  # noqa: E402

IT = "#vh-opp-dec .vh-dec-it[data-id='{}']"
SENT = "(id) => window._sent.filter(x => x.topic === 'delta.decide' && x.d.id === id).map(x => x.d)"
STATE = """(id) => { const box = document.querySelector("#vh-opp-dec .vh-dec-it[data-id='" + id + "']");
  const a = document.activeElement;
  return { pend: box.querySelectorAll('.pend').length, sel: box.querySelectorAll('.sel').length,
           undo: !!box.querySelector('.vh-dec-undo'), focus: !!(a && a.classList.contains('vh-dec-own-in') && a.dataset.id === id) }; }"""


def _open_phone(page) -> None:   # wie decision_board._open_panel: Tab Entscheidungen im Sheet unter dem Ring
    page.wait_for_function("() => !document.getElementById('btn-vh-dec').hidden", timeout=10000)
    if page.evaluate("() => document.getElementById('vh-opp-dec').hidden"):
        if not page.evaluate("() => window.vhmState().open"):
            page.click("#vhm-text")
        page.click("#vhm-tab-dec")
    page.wait_for_function("() => !document.getElementById('vh-opp-dec').hidden", timeout=5000)


def run(shot_dir: str | None) -> int:
    srv, base = _serve()
    rows: list[tuple[str, bool, str]] = []

    def ck(name: str, ok: bool, detail: str = "") -> None:
        rows.append((name, bool(ok), detail[:600]))

    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        for w, h, touch in ((320, 568, True), (390, 844, True), (1280, 800, False)):
            tag = f"{w}"
            ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": w, "height": h},
                                      has_touch=touch, is_mobile=touch)
            ctx.add_init_script("try { if (!sessionStorage.getItem('vhx-op')) { sessionStorage.setItem('vhx-op', '1'); localStorage.clear(); }"
                                " localStorage.setItem('vh-mode-v1', 'speech'); localStorage.setItem('vh-theme-v1', 'dark');"
                                " localStorage.setItem('vh-swipe-hint-v1', '1'); } catch (_) {}")
            page = ctx.new_page()
            errors: list[str] = []
            page.on("console", lambda m, errors=errors: errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e, errors=errors: errors.append(str(e)))
            _route(page)
            page.route("**/api/version", lambda r: r.fulfill(json={"server_commit": "unknown"}))

            def hit(sel: str, page=page, touch=touch) -> None:
                if touch:
                    page.tap(sel)
                else:
                    page.click(sel)

            def shot(name: str, page=page, tag=tag) -> None:
                if shot_dir:
                    page.screenshot(path=str(Path(shot_dir) / f"dec-own-pause-{name}-{tag}.png"))

            try:
                _setup(page, base)
                phone = page.evaluate("() => document.documentElement.classList.contains('vh-phone')")
                if phone:
                    _open_phone(page)
                else:
                    page.evaluate("() => window.vhOppSet('dec', true)")
                page.evaluate("""() => { window._sent = []; window.lkRoom.localParticipant.publishData = async (d, o) => {
                  window._sent.push({ topic: o && o.topic, d: JSON.parse(new TextDecoder().decode(d)) }); }; }""")
                if not touch:
                    page.mouse.move(200, 30)
                page.wait_for_timeout(1200)

                # pause: Option A, nach 1 s ins Textfeld
                hit(IT.format("d2") + " .vh-dec-opt >> nth=0")
                page.wait_for_timeout(300)
                before = page.evaluate(STATE, "d2")
                shot("1-option")
                page.wait_for_timeout(700)
                hit(IT.format("d2") + " .vh-dec-own-in")
                page.wait_for_timeout(300)
                after = page.evaluate(STATE, "d2")
                shot("2-field")
                page.evaluate("() => document.activeElement && document.activeElement.blur()")   # Blur ohne Text
                page.wait_for_timeout(5700)
                sent = page.evaluate(SENT, "d2")
                ck(f"{tag} pause: field focus stops option, blur does not restart",
                   before["pend"] == 1 and before["undo"] and after["pend"] == 0 and after["sel"] == 0 and not after["undo"]
                   and after["focus"] and sent == [] and not page.evaluate(STATE, "d2")["undo"],
                   json.dumps([before, after, sent]))

                # own: eigene Antwort + Enter, mittendrin Neuzeichnen (Fokus wird zurückgesetzt, darf nicht abbrechen)
                hit(IT.format("d2") + " .vh-dec-own-in")
                page.keyboard.type("lieber 2 Spalten")
                page.keyboard.press("Enter")
                page.wait_for_timeout(1500)
                page.evaluate("() => window.vhDecRedraw()")
                page.wait_for_timeout(300)
                mid = page.evaluate(STATE, "d2")
                shot("3-own-pending")
                page.wait_for_timeout(4200)
                sent = page.evaluate(SENT, "d2")
                shot("3c-own-sent")
                dbg = page.evaluate("() => [window.vhmState ? window.vhmState() : null, document.getElementById('vh-opp-dec').hidden]")
                ck(f"{tag} own answer via Enter sends after countdown",
                   mid["undo"] and sent == [{"id": "d2", "verdict": "other", "text": "lieber 2 Spalten"}], json.dumps([mid, sent, dbg]))

                # typing: Ja, Feld antippen, tippen, löschen, Blur -> nichts; erneut Ja -> kommt an
                hit(IT.format("d1") + " .vh-dec-th.yes")
                page.wait_for_timeout(800)
                hit(IT.format("d1") + " .vh-dec-own-in")
                page.keyboard.type("hm")
                page.keyboard.press("Backspace")
                page.keyboard.press("Backspace")
                page.evaluate("() => document.activeElement && document.activeElement.blur()")
                page.wait_for_timeout(300)
                st = page.evaluate(STATE, "d1")
                shot("5-typing")
                page.wait_for_timeout(5800)
                none = page.evaluate(SENT, "d1")
                hit(IT.format("d1") + " .vh-dec-th.yes")
                page.wait_for_timeout(5800)
                sent = page.evaluate(SENT, "d1")
                ck(f"{tag} yes paused by field, re-click sends", not st["undo"] and st["pend"] == 0 and none == []
                   and sent == [{"id": "d1", "verdict": "yes"}], json.dumps([st, none, sent]))

                # control: Option ohne Textfeld kommt nach 5 s an
                hit(IT.format("d3") + " .vh-dec-opt >> nth=1")
                page.wait_for_timeout(1000)
                early = page.evaluate(SENT, "d3")
                page.wait_for_timeout(4800)
                sent = page.evaluate(SENT, "d3")
                shot("4-control")
                ck(f"{tag} control: option alone sends after 5 s", early == [] and sent == [{"id": "d3", "verdict": "option", "option": 1}],
                   json.dumps([early, sent]))
                ck(f"{tag} console", not errors, str(errors[:5]))
            except Exception as e:  # noqa: BLE001
                shot("FAIL")
                ck(f"{tag} run", False, f"{e} | console={errors[:3]}")
            finally:
                ctx.close()
        browser.close()
    srv.shutdown()
    for name, good, detail in rows:
        print(f"{'PASS' if good else 'FAIL'} {name}: {detail}")
    return 0 if rows and all(r[1] for r in rows) else 1


if __name__ == "__main__":
    d = sys.argv[1] if len(sys.argv) > 1 else None
    if d:
        Path(d).mkdir(parents=True, exist_ok=True)
    sys.exit(run(d))
