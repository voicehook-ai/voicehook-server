"""E2E-Härtetest (headless Chromium, gemockter LiveKit-Raum): eine Entscheidung geht genau einmal raus (#866, Punkt 3:
einmal doppeltes delta.decide aus der Großansicht in einem frühen Lauf).

Ursache des Einzelfalls: Der zweite Klick kam erst NACH dem 5-s-Countdown an (Playwright wartete auf das stabile Element),
die erste Antwort war schon gesendet; die Attrappe quittiert nie, darum war die Frage nach 4 s wieder offen und der zweite
Klick eine neue Antwort. Darum misst dieser Test den Abstand der beiden Klicks im Browser mit.

1280 x 800 dunkel:
  undo   20x: neue Frage, Klick darauf -> Großansicht, Option B, Option B noch einmal (Abstand < 5 s gemessen),
         danach 5,6 s warten: 0 Pakete je Frage, Summe 0
  once   ein Klick = genau ein Paket, auch 10 s später noch genau eins: Kanban-Abschnitt (Ja), Großansicht (Option A),
         Gäste-Panel (Ja)
  errors 0 Page-/Console-Errors (404 der Attrappe ignoriert)
Lauf: cd tests/e2e && uv run -q --with playwright python decision_click_once_ui.py [n]  (Exit 0 = grün, n Standard 20)
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))

from kanban_decisions_ui import _kcards  # noqa: E402
from kanban_panel_ui import STATES, _kb  # noqa: E402
from operator_alive_ui import _route, _serve, _start_call  # noqa: E402
from panel_max_ui import OP, _data, _dec  # noqa: E402

SENT = "(id) => window._sent.filter(x => x.topic === 'delta.decide' && x.d.id === id).map(x => x.d)"
CLICKS = "() => window._clicks.splice(0)"


def _q(i: int, opts: bool) -> dict:
    return {"op": OP, "agent": "Claude Code", "state": "open", "id": f"x{i}", "n": 100 + i, "created": time.time() - 2,
            "q": f"Frage {i}: Variante wählen?", "options": ["Variante eins", "Variante zwei"] if opts else []}


def run(n: int) -> int:
    srv, base = _serve()
    rows: list[tuple[str, bool, str]] = []

    def ck(name: str, ok: bool, detail: str = "") -> None:
        rows.append((name, bool(ok), detail[:900]))

    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        for role in ("owner", "guest"):
            ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": 1280, "height": 800})
            ctx.add_init_script("try { if (!sessionStorage.getItem('vhx-once')) { sessionStorage.setItem('vhx-once', '1'); localStorage.clear(); }"
                                " localStorage.setItem('vh-mode-v1', 'speech'); localStorage.setItem('vh-theme-v1', 'dark'); } catch (_) {}")
            page = ctx.new_page()
            errors: list[str] = []
            page.on("console", lambda m, errors=errors: errors.append(m.text) if m.type == "error" and "Failed to load resource" not in m.text else None)
            page.on("pageerror", lambda e, errors=errors: errors.append("pageerror " + str(e)))
            _route(page)
            page.route("**/api/version", lambda r: r.fulfill(json={"server_commit": "unknown"}))
            try:
                _start_call(page, base)
                page.evaluate(f"() => window.lkRoom._opJoin('{OP}', 'Claude Code')")
                _data(page, "operator.alive", {"alive": True, "idle_s": 1})
                page.evaluate("""() => { window._sent = []; window._clicks = []; window.lkRoom.localParticipant.publishData = async (d, o) => {
                  window._sent.push({ topic: o && o.topic, d: JSON.parse(new TextDecoder().decode(d)), at: performance.now() }); };
                  document.addEventListener('click', (e) => { if (e.target.closest && e.target.closest('.vh-dec-opt, .vh-dec-th')) window._clicks.push(performance.now()); }, true); }""")
                page.mouse.move(2, 2)
                if role == "owner":
                    _kb(page, {"op": "reset", "cards": _kcards(time.time()), "states": STATES})
                    page.wait_for_timeout(300)
                    # undo 20x in der Großansicht
                    total, gaps, bad = 0, [], []
                    for i in range(n):
                        _dec(page, _q(i, True))
                        page.wait_for_timeout(500)
                        page.locator(f"#vh-kb-dech .vh-dec-it[data-id='x{i}'] .vh-dec-q").click()
                        page.wait_for_timeout(250)
                        opt = page.locator("#vh-lb .vh-dec-full .vh-dec-opt").nth(1)
                        opt.click()
                        page.wait_for_timeout(250)
                        opt.click()
                        cl = page.evaluate(CLICKS)
                        page.wait_for_timeout(5600)
                        k = len(page.evaluate(SENT, f"x{i}"))
                        total += k
                        gap = round(cl[1] - cl[0]) if len(cl) == 2 else -1
                        gaps.append(gap)
                        if k or not 0 < gap < 5000:
                            bad.append({"i": i, "sent": k, "gap_ms": gap})
                        page.keyboard.press("Escape")
                        page.wait_for_timeout(200)
                    ck(f"undo {n}x Großansicht: zweiter Klick bricht ab, 0 Pakete", total == 0 and not bad,
                       json.dumps({"total": total, "bad": bad, "gaps_ms": gaps}))
                    print(f"undo {n}x: Pakete gesamt {total}, Klickabstand ms min {min(gaps)} max {max(gaps)}")
                    # once: Kanban-Abschnitt
                    _dec(page, _q(900, False))
                    page.wait_for_timeout(500)
                    page.locator("#vh-kb-dech .vh-dec-it[data-id='x900'] .vh-dec-th.yes").click()
                    page.wait_for_timeout(10000)
                    s = page.evaluate(SENT, "x900")
                    ck("once Kanban-Abschnitt: ein Klick = genau ein Paket (auch nach 10 s)", s == [{"id": "x900", "verdict": "yes"}], json.dumps(s))
                    # once: Großansicht
                    _dec(page, _q(901, True))
                    page.wait_for_timeout(500)
                    page.locator("#vh-kb-dech .vh-dec-it[data-id='x901'] .vh-dec-q").click()
                    page.wait_for_timeout(250)
                    page.locator("#vh-lb .vh-dec-full .vh-dec-opt").nth(0).click()
                    page.wait_for_timeout(10000)
                    s = page.evaluate(SENT, "x901")
                    ck("once Großansicht: ein Klick = genau ein Paket (auch nach 10 s)", s == [{"id": "x901", "verdict": "option", "option": 0}], json.dumps(s))
                    page.keyboard.press("Escape")
                else:
                    _dec(page, _q(902, False))
                    page.wait_for_timeout(900)
                    page.locator("#vh-opp-dec .vh-dec-it[data-id='x902'] .vh-dec-th.yes").click()
                    page.wait_for_timeout(10000)
                    s = page.evaluate(SENT, "x902")
                    ck("once Gäste-Panel: ein Klick = genau ein Paket (auch nach 10 s)", s == [{"id": "x902", "verdict": "yes"}], json.dumps(s))
                errs = [e for e in errors if "favicon" not in e]
                ck(f"{role} errors: 0 Page-/Console-Errors", not errs, json.dumps(errs))
            except Exception as e:  # noqa: BLE001
                ck(f"{role} Ablauf", False, f"{type(e).__name__}: {e} | {errors[:3]}")
            finally:
                ctx.close()
        browser.close()
    srv.shutdown()
    bad = [r for r in rows if not r[1]]
    for name, ok, detail in rows:
        print(("OK   " if ok else "FAIL ") + name + ("" if ok else "  " + detail))
    print(f"\n{len(rows) - len(bad)}/{len(rows)} grün")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(run(int(sys.argv[1]) if len(sys.argv) > 1 else 20))
