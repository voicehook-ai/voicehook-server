"""E2E Transkript-Auto-Follow (Produktentscheidung 28.10.2026), headless Chromium, gemockter LiveKit-Raum.

Wer in der Mitschrift hochgescrollt hat, landet nach AUTOFOLLOW_S = 30 s ohne eigene
Scroll-Aktion wieder am Ende. Geprüft (Uhr per page.clock gesteuert, kein echtes Warten):
  a1  Positivkontrolle: nach dem Hochscrollen steht die Position wirklich oben (nicht unten)
  a2  nach 29 s ohne Aktion bleibt die Position
  a3  erneutes Scrollen bei 29 s setzt die Frist zurück: 29 s später (58 s seit erstem Scroll) noch oben
  a4  30 s nach der letzten Aktion: am Ende, letzte Zeile sichtbar, Fokus unverändert
  a5  markierter Text im Transkript: kein Sprung, Frist neu; ohne Markierung danach Sprung
  a6  Nutzer unten: nichts passiert (scrollTop unverändert)
Viewports 1280 / 390 / 320, dazu EN (en.html, 1280). 0 Console-Errors, keine horizontale Scrollbar.
Lauf: python3 tests/e2e/transcript_autofollow_ui.py [shot_dir]   (Exit 0 = grün)
WEB=<dir> liefert eine andere web/-Kopie aus (Positivkontrolle gegen origin/main).
"""

from __future__ import annotations

import contextlib
import os
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
import call_end_ui as h  # noqa: E402
import chip_row_axis as axis  # noqa: E402
import transcript_punchlist as pl  # noqa: E402

if os.environ.get("WEB"):
    h.WEB = Path(os.environ["WEB"])
SHOTS = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("SHOTS")
EN = False


class _EnH(h._H):
    def do_GET(self):  # noqa: N802
        if self.path.split("?")[0] == "/r/calm-ember-tide-XTWQ":
            self.path = "/en.html"
            return super(h._H, self).do_GET()
        return super().do_GET()


def _shot(page, name: str) -> None:
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(Exception):  # Screenshot ist Beigabe, kein Prüfpunkt
            page.screenshot(path=str(Path(SHOTS) / f"autofollow-{name}.png"), timeout=60000)


ST_JS = """() => { const t = document.getElementById('vh-transcript');
  const rows = [...t.querySelectorAll('.vh-tr-row')]; const last = rows[rows.length - 1];
  const tb = t.getBoundingClientRect(), lb = last.getBoundingClientRect();
  return { top: Math.round(t.scrollTop), max: t.scrollHeight - t.clientHeight,
           lastVisible: lb.height > 0 && lb.bottom > tb.top && lb.top < tb.bottom,
           active: document.activeElement && document.activeElement.tagName }; }"""


def _wheel_up(page) -> None:
    box = page.evaluate("() => { const r = document.getElementById('vh-transcript').getBoundingClientRect();"
                        " return [r.left + r.width / 2, r.top + r.height / 2]; }")
    page.mouse.move(*box)
    page.mouse.wheel(0, -4000)
    _settle(page)


def _settle(page) -> None:
    """Warten, bis das (weiche) Scrollen steht: scrollTop dreimal gleich (Last auf devbox: großzügig)."""
    last, same, t0 = None, 0, time.monotonic()
    while time.monotonic() - t0 < 10 and same < 3:
        cur = page.evaluate("() => document.getElementById('vh-transcript').scrollTop")
        same = same + 1 if cur == last else 0
        last = cur
        time.sleep(0.12)


def run_one(browser, w: int, hgt: int, phone: bool, tag: str) -> list[tuple[str, bool, str]]:
    res: list[tuple[str, bool, str]] = []
    ctx, page, errors = pl._new_page(browser, w, hgt, phone)
    page.clock.install()

    def check(name, fn):  # noqa: ANN001, ANN202
        try:
            res.append((f"{tag} {name}", True, fn() or ""))
        except Exception as e:  # noqa: BLE001
            res.append((f"{tag} {name}", False, f"{e}"[:400]))

    try:
        h._start_call(page, BASE)
        axis._join(page, *pl.CLAUDE)
        time.sleep(0.4)
        if not phone:
            page.evaluate("() => window.vhTranscriptSet('bottom')")
        else:
            page.click("#vhm-text")   # Handy: Mitschrift-Sheet aufmachen
            time.sleep(0.5)
        for i in range(40):
            pl._tr(page, {"role": "user" if i % 2 else "agent", "speaker": "Delta",
                          "text": f"Zeile {i}: " + "Testtext zum Scrollen " * 3, "id": f"s-{i}",
                          "t": time.time() + i * 0.01, "final": True}, 0.02)
        time.sleep(0.3)
        st = page.evaluate(ST_JS)
        assert st["max"] > 100, f"Transkript scrollt nicht (max={st['max']})"
        assert abs(st["top"] - st["max"]) <= 3 or st["lastVisible"], f"Start nicht am Ende: {st}"

        act0 = page.evaluate("() => document.activeElement && document.activeElement.outerHTML.slice(0, 80)")
        # Uhr ab hier einfrieren: nur fast_forward lässt Zeit vergehen (sonst läuft sie unter Last real mit)
        page.clock.pause_at(int(page.evaluate("() => Date.now()")) + 1000)
        time.sleep(1.2)
        _wheel_up(page)
        st0 = page.evaluate(ST_JS)

        def a1():
            assert st0["top"] < st0["max"] - 100, f"Hochscrollen wirkungslos: {st0}"
            return f"oben (scrollTop {st0['top']} von {st0['max']})"
        check("a1 Positivkontrolle hochgescrollt", a1)

        page.clock.fast_forward(29_000)
        time.sleep(0.15)
        st1 = page.evaluate(ST_JS)
        check("a2 29 s: bleibt oben", lambda: None if st1["top"] == st0["top"] else (_ for _ in ()).throw(
            AssertionError(f"sprang nach 29 s: {st0['top']} -> {st1['top']}")) or f"scrollTop {st1['top']}")

        _wheel_up(page)  # (schon ganz oben, Rad wirkt trotzdem als Nutzer-Aktion) -> Frist neu
        page.mouse.wheel(0, 120)
        _settle(page)
        st2 = page.evaluate(ST_JS)
        page.clock.fast_forward(29_000)
        time.sleep(0.15)
        st3 = page.evaluate(ST_JS)

        def a3():
            assert st3["top"] == st2["top"] and st3["top"] < st3["max"] - 50, f"Frist nicht zurückgesetzt: {st2} -> {st3}"
            return "58 s seit erstem Scroll, noch oben"
        check("a3 neues Scrollen setzt Frist zurück", a3)

        page.clock.fast_forward(1_500)
        time.sleep(0.2)
        st4 = page.evaluate(ST_JS)
        _shot(page, f"{tag}-nach30s")

        def a4():
            assert abs(st4["top"] - st4["max"]) <= 3 or st4["top"] >= st4["max"] - 3, f"nicht am Ende: {st4}"
            assert st4["lastVisible"], "letzte Zeile nicht sichtbar"
            act1 = page.evaluate("() => document.activeElement && document.activeElement.outerHTML.slice(0, 80)")
            assert act1 == act0, f"Fokus geklaut: {act0} -> {act1}"
            return f"scrollTop {st4['top']} == max {st4['max']}, letzte Zeile sichtbar, Fokus unverändert ({st4['active']})"
        check("a4 30 s: springt ans Ende", a4)

        # a5: Markierung blockt den Sprung
        _wheel_up(page)
        page.evaluate("""() => { const t = document.getElementById('vh-transcript');
          const el = t.querySelector('.vh-tr-txt'); const r = document.createRange(); r.selectNodeContents(el);
          const s = getSelection(); s.removeAllRanges(); s.addRange(r); }""")
        top5 = page.evaluate(ST_JS)["top"]
        page.clock.fast_forward(31_000)
        time.sleep(0.15)
        st5 = page.evaluate(ST_JS)
        page.evaluate("() => getSelection().removeAllRanges()")
        page.clock.fast_forward(31_000)
        time.sleep(0.2)
        st5b = page.evaluate(ST_JS)

        def a5():
            assert st5["top"] == top5 and st5["top"] < st5["max"] - 50, f"sprang trotz Markierung: {top5} -> {st5}"
            assert st5b["top"] >= st5b["max"] - 3, f"nach Markierungsende kein Sprung: {st5b}"
            return "Markierung: bleibt; ohne Markierung nach weiteren 30 s: Ende"
        check("a5 Markierung blockt Sprung", a5)

        # a6: unten bleibt unten
        before = page.evaluate(ST_JS)
        page.mouse.wheel(0, 500)
        page.clock.fast_forward(40_000)
        time.sleep(0.15)
        after = page.evaluate(ST_JS)
        check("a6 unten: nichts", lambda: None if abs(after["top"] - before["top"]) <= 2 else (_ for _ in ()).throw(
            AssertionError(f"{before} -> {after}")) or "unverändert")

        ov = page.evaluate("() => document.documentElement.scrollWidth - innerWidth")
        res.append((f"{tag} kein Overflow", ov <= 0, f"{ov}px"))
        res.append((f"{tag} console", not errors, f"{errors[:3]}" if errors else "0 Errors"))
    except Exception as e:  # noqa: BLE001
        res.append((f"{tag} setup", False, f"{e!r}"[:400]))
    finally:
        ctx.close()
    return res


BASE = ""


def run() -> int:
    global BASE
    results: list = []
    srv, BASE = h._serve()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        results += run_one(browser, 1280, 800, False, "desktop/1280")
        results += run_one(browser, 390, 844, True, "phone/390")
        results += run_one(browser, 320, 568, True, "phone/320")
        srv.shutdown()
        import http.server
        import threading
        s2 = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _EnH)
        threading.Thread(target=s2.serve_forever, daemon=True).start()
        BASE = f"http://127.0.0.1:{s2.server_address[1]}"
        results += run_one(browser, 1280, 800, False, "en/1280")
        s2.shutdown()
        browser.close()
    for name, good, detail in results:
        print(f"{'OK  ' if good else 'FAIL'} {name}: {detail}")
    ok = all(r[1] for r in results)
    print("GRÜN" if ok else "ROT")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(run())
