"""E2E (Handy 320/390, headless Chromium): Wisch-Hinweis "Wische über den Kringel …" weicht offenen Sheets.

Produktentscheidung 10.10.: die Sprechblase steht auf dem Handy über offenen Sheets. Erwartet:
  - solange irgendein Sheet offen ist (Sheet unter dem Ring mit Mitschrift bzw. Board-Tab, Im Call, Mehr, Aussehen, Info),
    ist der Hinweis aus
  - nach dem Schließen erscheint er wieder, solange er noch nicht als gesehen gilt
  - verdeckt gilt er nicht als gesehen (localStorage vh-swipe-hint-v1 bleibt leer);
    erst unverdeckt ausgelaufen (6 s) gilt er als gesehen und kommt nach Reload nicht wieder
  - 0 Console-Errors
Lauf: python3 tests/e2e/swipe_hint_sheets.py   (Exit 0 = grün; VH_SHOTS=<dir> für Screenshots)
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
import chip_row_axis as axis  # noqa: E402  (_join externer Agent)
import ring_swipe as rs  # noqa: E402  (Handy-Kontext, Server, Ring-Laden)

KEY = "vh-swipe-hint-v1"
HINT_ON = "() => window.vhSwipe && window.vhSwipe.hint()"
SEEN = f"() => !!localStorage.getItem('{KEY}')"


def _on(page) -> bool:
    return page.evaluate(HINT_ON)


def _covered(page, what: str, open_fn, close_fn, shot: str) -> str:
    """Hinweis steht -> Sheet auf -> Hinweis weg, nicht gesehen -> zu -> Hinweis wieder da."""
    page.wait_for_function(HINT_ON, timeout=4000)
    open_fn()
    t0 = time.monotonic()
    page.wait_for_function(f"() => !({HINT_ON[6:]})", timeout=2000)
    dt = time.monotonic() - t0
    time.sleep(1.5)
    assert not _on(page), f"{what}: Hinweis über offenem Sheet"
    assert not page.evaluate(SEEN), f"{what}: verdeckt als gesehen gemerkt"
    rs._shot(page, shot)
    close_fn()
    page.wait_for_function(HINT_ON, timeout=4000)
    return f"{what}: weg nach {dt:.2f}s, nach Schließen wieder da"


def run(browser, srv: str, label: str, args: dict, lang: str) -> dict:
    o: dict = {"label": f"{label}/{lang}"}
    ctx, page, errs = rs._ctx(browser, args, lang)
    notes = []
    rs._load(page, srv + "/")
    # 1. Mehr
    notes.append(_covered(page, "Mehr", lambda: page.tap("#vhm-morebtn"), lambda: page.keyboard.press("Escape"),
                          f"hint-sheet-{label}-{lang}-mehr"))
    # 2. Im Call / Teilnehmer
    notes.append(_covered(page, "Im Call", lambda: page.tap("#vhm-stack"), lambda: page.tap("#vhm-scrim", position={"x": 20, "y": 20}),
                          f"hint-sheet-{label}-{lang}-parts"))
    # 3. Aussehen (über Mehr)
    def open_design():
        page.tap("#vhm-morebtn")
        time.sleep(0.4)
        page.tap("#vhm-q-design")
        page.wait_for_function("() => !document.getElementById('vh-design-panel').hidden", timeout=3000)
    notes.append(_covered(page, "Aussehen", open_design,
                          lambda: page.evaluate("() => document.getElementById('btn-vh-design').click()"),
                          f"hint-sheet-{label}-{lang}-design"))
    # 4. Info (über Mehr)
    def open_info():
        page.tap("#vhm-morebtn")
        time.sleep(0.4)
        page.tap("#vhm-q-info")
        page.wait_for_function("() => !document.getElementById('vh-info-pop').hidden", timeout=3000)
    notes.append(_covered(page, "Info", open_info,
                          lambda: page.evaluate("() => document.getElementById('btn-info').click()"),
                          f"hint-sheet-{label}-{lang}-info"))
    # 5. Call: Mitschrift und Board
    page.tap("#btn-vh-delta")
    page.wait_for_function("() => window.lkRoom && window.lkRoom.state === 'connected'", timeout=10000)
    page.evaluate("() => window.lkRoom._agentJoin('agent-AJ_test1')")
    axis._join(page, "claude-mbp-ab12", "Claude", "opus-5-5")
    page.evaluate("""() => { const r = window.lkRoom; const p = r.remoteParticipants.get('agent-AJ_test1');
      r.emit('DataReceived', new TextEncoder().encode(JSON.stringify({ role: 'agent', text: 'Hallo, ich bin da.' })), p, 0, 'transcript'); }""")
    time.sleep(0.4)
    # Handy seit 10.10.: Mini-Zeile (Pfeil) öffnet das Sheet auf Mitschrift, Text-Knopf schließt es;
    # Board ist ein Tab in demselben Sheet (keine Knöpfe oben)
    notes.append(_covered(page, "Mitschrift", lambda: page.tap("#vhm-tog"), lambda: page.tap("#vhm-text"),
                          f"hint-sheet-{label}-{lang}-mitschrift"))
    page.wait_for_function("() => { const b = document.getElementById('btn-vh-board'); return b && !b.hidden; }", timeout=4000)
    notes.append(_covered(page, "Board", lambda: (page.tap("#vhm-text"), page.tap("#vhm-tab-board")),
                          lambda: page.tap("#vhm-text"), f"hint-sheet-{label}-{lang}-board"))
    # 6. unverdeckt ausgelaufen -> gesehen, nach Reload nicht wieder
    page.wait_for_function(f"() => !({HINT_ON[6:]})", timeout=9000)
    assert page.evaluate(SEEN), "unverdeckt ausgelaufen, aber nicht als gesehen gemerkt"
    page.evaluate("() => window.lkRoom.disconnect()")
    rs._load(page, srv + "/")
    time.sleep(2.0)
    assert not _on(page), "Hinweis nach Reload erneut"
    notes.append("ausgelaufen = gesehen, nach Reload nicht wieder")
    o["notes"] = notes
    o["console_errors"] = errs
    ctx.close()
    return o


def main() -> int:
    srv, url = rs.base._serve()
    bad: list[str] = []
    with sync_playwright() as p:
        browser = p.chromium.launch(args=rs.GL_ARGS)
        for (label, args), lang in [(rs.PHONES[0], "de"), (rs.PHONES[3], "en"), (rs.PHONES[2], "de"), (rs.PHONES[1], "en")]:
            try:
                o = run(browser, url, label, args, lang)
                if o["console_errors"]:
                    bad.append(f"{o['label']}: Console-Errors {o['console_errors'][:3]}")
                print("OK  " if not o["console_errors"] else "FAIL", o["label"], "; ".join(o["notes"]))
            except Exception as e:  # noqa: BLE001
                bad.append(f"{label}/{lang}: {e!r}"[:500])
        browser.close()
    srv.shutdown()
    for b in bad:
        print("FAIL", b)
    print("GRÜN" if not bad else f"ROT ({len(bad)})")
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
