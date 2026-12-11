"""E2E Transkript-Lag (Produktentscheidung 19.10.2026), headless Chromium, gemockter LiveKit-Raum.

Der Worker schickt Deltas Text jetzt ab Sprechbeginn als Zwischenfassung (final:false, eine
id je Ausgabe) und am Ende das Final mit derselben id. Geprüft:
  l1  Minimiert (Desktop 1280): Delta-Final mit 140 Zeichen steht im Ticker in < 150 ms
      ganz da (vorher, #422: Wort-Reveal 14 Zeichen/s ab Ankunft, also rund 10 s extra)
  l2  Ticker bleibt dabei zweizeilig/unten verankert: Höhe und Lage konstant
  l3  Mitschrift: genau eine Zeile je id, die Zwischenfassung wächst am Platz (gedimmt,
      vh-tr-interim), beim Final fällt die Klasse weg
  l4  Handy (320, 390): Ticker unsichtbar, die Mitschrift zeigt die Zeile sofort
0 Console-Errors. Lauf: python3 tests/e2e/transcript_lag_ui.py   (Exit 0 = grün)
WEB=<dir> liefert eine andere web/-Kopie aus (Positivkontrolle gegen origin/main),
SHOTS=<dir> speichert Screenshots.
"""

from __future__ import annotations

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
SHOTS = os.environ.get("SHOTS")
FULL = ("Kurzer Stand von mir: der Build ist durch, die Tests sind grün und der Deploy läuft "
        "gerade an. In zwei Minuten melde ich mich mit dem Ergebnis.")[:140]

# Paket senden und im selben Seiten-Takt messen, wann der Ticker den vollen Text zeigt
LAT_JS = """([obj, full, limit]) => new Promise((res) => {
  const r = window.lkRoom; const p = r.remoteParticipants.get('agent-AJ_test1');
  const t = document.getElementById('vh-tr-ticker');
  const t0 = performance.now();
  r.emit('DataReceived', new TextEncoder().encode(JSON.stringify(obj)), p, 0, 'transcript');
  const poll = () => {
    const dt = performance.now() - t0;
    if (t.textContent.endsWith(full)) return res(Math.round(dt));
    if (dt > limit) return res(null);
    requestAnimationFrame(poll);
  };
  poll();
})"""

ROWS_JS = """(id) => [...document.querySelectorAll('#vh-transcript .vh-tr-row')]
  .filter(r => r.dataset.seg === id).map(r => ({ text: r.querySelector('.vh-tr-txt').textContent,
    interim: r.classList.contains('vh-tr-interim') }))"""


def _shot(page, name: str) -> None:
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(SHOTS) / f"lag-{name}.png"))


def run_desktop(browser, w: int, hgt: int) -> list[tuple[str, bool, str]]:
    tag = f"desktop/{w}"
    res: list[tuple[str, bool, str]] = []
    ctx, page, errors = pl._new_page(browser, w, hgt, False)

    def check(name, fn):  # noqa: ANN001, ANN202
        try:
            res.append((f"{tag} {name}", True, fn() or ""))
        except Exception as e:  # noqa: BLE001
            res.append((f"{tag} {name}", False, f"{e}"[:400]))

    try:
        h._start_call(page, BASE)
        axis._join(page, *pl.CLAUDE)
        time.sleep(0.4)
        page.evaluate("() => window.vhTranscriptSet('min')")
        time.sleep(0.3)
        pl._tr(page, {"role": "user", "text": "Wie ist der Stand?", "id": "u-1", "t": time.time(), "final": True})
        samples: list = []
        t = time.time()
        sid = "a-speech_e2e1"
        rows_interim: list = []
        for k in (20, 60, 100):
            pl._tr(page, {"role": "agent", "speaker": "Delta", "text": FULL[:k], "id": sid, "t": t, "final": False}, 0)
            pl._sample(page, 0.8, samples)
            rows_interim.append(page.evaluate(ROWS_JS, sid))
        _shot(page, f"{w}-interim")
        pl._alive(page)
        lat = page.evaluate(LAT_JS, [{"role": "agent", "speaker": "Delta", "text": FULL, "id": sid, "t": t,
                                      "final": True}, FULL, 15000])
        pl._sample(page, 1.5, samples)
        _shot(page, f"{w}-final")
        rows_final = page.evaluate(ROWS_JS, sid)
        # alter Weg (ohne id, nur Final, z. B. alter Worker): ebenfalls sofort
        pl._alive(page)
        lat_old = page.evaluate(LAT_JS, [{"role": "agent", "speaker": "Delta", "text": FULL + " Ende."},
                                         FULL + " Ende.", 15000])

        def l1():
            info = f"mit Zwischenfassung {lat} ms, nur Final {lat_old} ms"
            assert lat is not None and lat < 150 and lat_old is not None and lat_old < 150, \
                f"Final zu spät im Ticker ({info}, Ziel < 150 ms)"
            return f"Final {len(FULL)} Zeichen: {info}"
        check("l1 Ticker sofort", l1)

        def l2():
            s = [x for x in samples if x["text"]]
            hs, tops = sorted({x["h"] for x in s}), sorted({x["top"] for x in s})
            assert len(hs) == 1 and len(tops) == 1, f"Höhe/Lage schwankt: {hs} {tops}"
            assert not any(x["ell"] for x in s), "Ellipse"
            assert not [x for x in s if x["last"] is not None and x["last"] > x["bot"] + 1], "letzte Zeile abgeschnitten"
            return f"{len(s)} Proben, Höhe {hs[0]}px, Oberkante {tops[0]}px"
        check("l2 Ticker ruhig", l2)

        def l3():
            assert all(len(r) == 1 and r[0]["interim"] for r in rows_interim), f"Zwischenfassung: {rows_interim}"
            assert [len(r[0]["text"]) for r in rows_interim] == sorted(len(r[0]["text"]) for r in rows_interim)
            assert len(rows_final) == 1 and not rows_final[0]["interim"] and rows_final[0]["text"].endswith(FULL), \
                f"Final: {rows_final}"
            return "eine Zeile je id, wächst am Platz, Final ohne vh-tr-interim"
        check("l3 ein Block je Turn", l3)
        res.append((f"{tag} console", not errors, f"{errors[:3]}" if errors else "0 Errors"))
    except Exception as e:  # noqa: BLE001
        res.append((f"{tag} setup", False, f"{e!r}"[:400]))
    finally:
        ctx.close()
    return res


def run_phone(browser, w: int, hgt: int) -> list[tuple[str, bool, str]]:
    tag = f"phone/{w}"
    ctx, page, errors = pl._new_page(browser, w, hgt, True)
    try:
        h._start_call(page, BASE)
        axis._join(page, *pl.CLAUDE)
        time.sleep(0.4)
        sid, t = "a-speech_ph", time.time()
        pl._tr(page, {"role": "agent", "speaker": "Delta", "text": FULL[:50], "id": sid, "t": t, "final": False}, 0.05)
        interim = page.evaluate(ROWS_JS, sid)
        pl._tr(page, {"role": "agent", "speaker": "Delta", "text": FULL, "id": sid, "t": t, "final": True}, 0.05)
        final = page.evaluate(ROWS_JS, sid)
        tick = page.evaluate("() => getComputedStyle(document.getElementById('vh-tr-ticker')).display")
        vis = page.evaluate("""(id) => { const r = [...document.querySelectorAll('#vh-transcript .vh-tr-row')].find(x => x.dataset.seg === id);
          const b = r.getBoundingClientRect(), t = document.getElementById('vh-transcript').getBoundingClientRect();
          return b.height > 0 && b.top >= t.top - 1 && b.bottom <= t.bottom + 1; }""", sid)
        ov = page.evaluate("() => document.documentElement.scrollWidth - innerWidth")
        _shot(page, f"{w}-phone")
        assert len(interim) == 1 and interim[0]["interim"], f"Zwischenfassung {interim}"
        assert len(final) == 1 and not final[0]["interim"] and final[0]["text"].endswith(FULL), f"Final {final}"
        assert tick == "none", f"Ticker am Handy sichtbar ({tick})"
        assert vis, "Zeile nicht sichtbar in der Mitschrift"
        assert ov <= 0, f"Seite {ov}px breiter als Viewport"
        assert not errors, f"Console-Errors {errors[:3]}"
        return [(f"{tag} handy", True, "Zeile sofort (Interim, dann Final am Platz), Ticker aus, kein Overflow, 0 Errors")]
    except Exception as e:  # noqa: BLE001
        return [(f"{tag} handy", False, f"{e}"[:400] + f" | console={errors[:3]}")]
    finally:
        ctx.close()


BASE = ""


def run() -> int:
    global BASE
    srv, BASE = h._serve()
    results: list = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        results += run_desktop(browser, 1280, 800)
        for w, hgt in [(320, 568), (390, 844)]:
            results += run_phone(browser, w, hgt)
        browser.close()
    srv.shutdown()
    ok = all(r[1] for r in results)
    for name, good, detail in results:
        print(f"{'OK  ' if good else 'FAIL'} {name}: {detail}")
    print("GRÜN" if ok else "ROT")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(run())
