"""E2E (headless Chromium, gemockter LiveKit-Raum): Beitritts-Knopf und Musik-Tipp ohne Überlappung.

Produktentscheidung 17.10.: (1) "Tippen zum Beitreten" überlappte das untere Panel (Modus-Leiste) bzw. die
Hinweise; (2) "Probier den Musik-Modus" lag auf der Chip-Reihe, zeigte nicht auf den Knopf und
blieb im Call stehen, obwohl die Modus-Leiste dort weg ist.

Erwartet bei 1280/700 (Desktop) und 390/320 (Handy):
  pre   Beitrittsseite: Gate, Bedienhinweis, Musik-Tipp und Modus-Leiste/Dock überlappen sich nicht
        (mind. 4 px Abstand); Gate frei über dem Dock; Musik-Tipp direkt am Musik-Knopf
        (Desktop rechts daneben und vertikal mittig, Handy darüber, Mitte über dem Knopf)
  call  im Call (Modus-Leiste weg): Musik-Tipp nicht sichtbar und nicht klickbar
  0 Console-Errors.
Lauf: python3 tests/e2e/join_tip_ui.py   (Exit 0 = grün; SHOTS=<dir> für Screenshots)
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
import call_end_ui as h  # noqa: E402  (lokaler Server, /api-Stubs, Fake-LiveKit)

SHOTS = os.environ.get("SHOTS")
JS = """() => { const R = (el) => { if (!el) return null; const r = el.getBoundingClientRect(); const cs = getComputedStyle(el);
    // Tipps blenden über opacity ein/aus (.on); Knöpfe dürfen gedimmt sein (inaktiver Modus)
    const vis = r.width > 0 && r.height > 0 && cs.visibility !== 'hidden' && cs.display !== 'none' && !el.closest('[hidden]')
      && (!el.classList.contains('vh-exp-tip') || parseFloat(cs.opacity) > 0.5);
    return { l: r.left, t: r.top, r: r.right, b: r.bottom, w: r.width, h: r.height, vis, pe: cs.pointerEvents }; };
  return { gate: R(document.getElementById('vh-join-gate')), mode: R(document.getElementById('vh-mode-row')),
           music: R(document.querySelector('[role="radio"][data-mode="music"]')),
           tip: R(document.querySelector('.vh-exp-tip-music')), ctl: R(document.querySelector('.vh-exp-tip:not(.vh-exp-tip-music)')),
           wrap: R(document.getElementById('vh-transcript-wrap')), pres: R(document.getElementById('vh-presence')),
           right: !!document.querySelector('.vh-exp-tip-music.vh-tip-right') }; }"""


def _apart(a: dict, b: dict, gap: float = 4.0) -> bool:
    return a["r"] + gap <= b["l"] or b["r"] + gap <= a["l"] or a["b"] + gap <= b["t"] or b["b"] + gap <= a["t"]


def run_case(browser, base: str, w: int, hgt: int, phone: bool) -> tuple[str, bool, str]:
    tag = f"{w}x{hgt}{' handy' if phone else ''}"
    ctx = browser.new_context(viewport={"width": w, "height": hgt}, is_mobile=phone, has_touch=phone,
                              locale="de-DE", permissions=["microphone"])
    page = ctx.new_page()
    errors: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    h._route(page)
    try:
        page.goto(base + "/r/calm-ember-tide-XTWQ?go=1")
        page.wait_for_selector("#vh-join-gate", timeout=15000)
        page.wait_for_function("() => document.querySelector('.vh-exp-tip-music.on')", timeout=10000)
        time.sleep(0.8)
        g = page.evaluate(JS)
        gate, tip, ctl, mb = g["gate"], g["tip"], g["ctl"], g["music"]
        assert gate["vis"] and tip["vis"] and mb["vis"], ("sichtbar", g)
        # Gate frei über dem Dock (Mitschrift-Hülle bzw. Modus-Leiste) und über dem Musik-Tipp
        dock_top = min(x["t"] for x in (g["wrap"], g["mode"]) if x and x["vis"])
        assert gate["b"] + 4 <= dock_top, ("gate über dock", gate, dock_top)
        assert _apart(gate, tip), ("gate/tip", gate, tip)
        if ctl and ctl["vis"]:
            assert _apart(gate, ctl) and _apart(ctl, tip), ("bedienhinweis", ctl, gate, tip)
        # Tipp am Knopf
        mcx, mcy = (mb["l"] + mb["r"]) / 2, (mb["t"] + mb["b"]) / 2
        if phone:
            assert not g["right"] and 0 <= mb["t"] - tip["b"] <= 16 and tip["l"] <= mcx <= tip["r"], ("handy über knopf", tip, mb)
        else:
            assert g["right"] and 0 <= tip["l"] - mb["r"] <= 16 and abs((tip["t"] + tip["b"]) / 2 - mcy) <= 2, ("desktop rechts", tip, mb)
        assert _apart(tip, g["mode"], 0) and (not g["pres"] or not g["pres"]["vis"] or _apart(tip, g["pres"], 0)), ("tip frei", g)
        assert tip["l"] >= 0 and tip["r"] <= w, ("im bild", tip)
        if SHOTS:
            Path(SHOTS).mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(Path(SHOTS) / f"join-{w}.png"))
        # im Call: Modus-Leiste weg -> Tipp weg und nicht klickbar
        page.click("#vh-join-gate")
        page.wait_for_function("() => window.lkRoom && window.lkRoom.state === 'connected'", timeout=10000)
        page.evaluate("() => window.lkRoom._agentJoin('agent-AJ_test1')")
        time.sleep(0.5)
        # Tipp blendet aus (opacity .45 s): bis 3 s warten, dann prüfen
        page.wait_for_function("""() => { const t = document.querySelector('.vh-exp-tip-music');
          return !t || parseFloat(getComputedStyle(t).opacity) < 0.05; }""", timeout=3000)
        g = page.evaluate(JS)
        assert not g["music"]["vis"], ("musik-knopf im call", g["music"])
        assert not g["tip"] or (not g["tip"]["vis"] and g["tip"]["pe"] == "none"), ("tip im call", g["tip"])
        if SHOTS:
            page.screenshot(path=str(Path(SHOTS) / f"call-{w}.png"))
        assert not errors, f"Console-Errors {errors[:5]}"
        return (tag, True, f"gate {gate['t']:.0f}-{gate['b']:.0f}, tip {tip['t']:.0f}-{tip['b']:.0f}, dock {dock_top:.0f}; call: tip aus")
    except Exception as e:  # noqa: BLE001
        return (tag, False, f"{e!r}"[:700] + f" | console={errors[:3]}")
    finally:
        ctx.close()


def run() -> int:
    srv, base = h._serve()
    results = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        for w, hgt, phone in [(1280, 800, False), (700, 768, False), (390, 844, True), (320, 568, True)]:
            results.append(run_case(browser, base, w, hgt, phone))
        browser.close()
    srv.shutdown()
    ok = all(r[1] for r in results)
    for name, good, detail in results:
        print(f"{'OK  ' if good else 'FAIL'} {name}: {detail}")
    print("GRÜN" if ok else "ROT")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(run())
