"""E2E (headless Chromium, gemockter LiveKit-Raum): Hinweis "teilt Aktivität" am Agent-Chip.

Produktentscheidung 05.10. (Aktivitäts-Feed Variante B): kommen im Raum operator.activity-Updates an,
zeigt der Agent-Chip dezent "Claude arbeitet gerade" (EN "is working", seit #182). Nach 60 s
ohne Update verschwindet der Hinweis. Inhalt des Feeds landet nie im Transkript.
Je Viewport 390 (Layout A: Zeile im Teilnehmer-Sheet) und 1280 (Chip), dazu 1280 auf Englisch:
  none     Agent da, Lebenszeichen, kein Feed        -> kein Hinweis
  sharing  operator.activity                         -> Hinweis
  45s      Uhr +45 s (Lebenszeichen frisch)          -> Hinweis bleibt (Positivkontrolle)
  61s      Uhr +61 s seit dem Update                 -> Hinweis weg
0 Console-Errors. Lauf: python3 tests/e2e/activity_hint.py [shot_dir]   (Exit 0 = grün)
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
from operator_alive_ui import OP, _alive, _route, _serve, _start_call  # noqa: E402

# Text seit #182 (Alltagssprache): "arbeitet gerade" / "is working" (vorher "teilt Aktivität").
TXT = {"de-DE": "arbeitet gerade", "en-US": "is working"}


def _state(page) -> dict:
    return page.evaluate("""() => { const el = document.querySelector('#vh-presence .vh-pres-chip[data-slot="agent"]');
        const act = el.querySelector('.vh-pres-act'); const row = document.querySelector('#vhm-parts-body .vhm-part[data-slot="agent"] small');
        return { shown: getComputedStyle(el).display !== 'none', sharing: el.classList.contains('sharing'),
                 act: getComputedStyle(act).display !== 'none' ? act.textContent : '',
                 row: row ? row.textContent : null,
                 transcript: (document.getElementById('vh-transcript') || {}).textContent || '' }; }""")


def _advance(page, ms: int) -> None:
    page.evaluate(f"""() => {{ if (!window.__now0) {{ window.__now0 = Date.now.bind(Date); window.__off = 0;
        Date.now = () => window.__now0() + window.__off; }} window.__off += {ms}; }}""")


def _activity(page) -> None:
    page.evaluate(f"""() => window.lkRoom._data('{OP}', 'operator.activity',
        {{lines: ['Bash: Tests laufen lassen', 'Edit: web/voice.html'], ts: Date.now()/1000}})""")


def run(shot_dir: str | None) -> int:
    srv, base = _serve()
    results = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        for w, h, loc in ((390, 844, "de-DE"), (1280, 800, "de-DE"), (1280, 800, "en-US")):
            ctx = browser.new_context(permissions=["microphone"], locale=loc, viewport={"width": w, "height": h})
            page = ctx.new_page()
            errors: list[str] = []
            page.on("console", lambda m, errors=errors: errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e, errors=errors: errors.append(str(e)))
            _route(page)
            tag = f"{w}-{loc}"
            phone = False
            try:
                _start_call(page, base)
                page.evaluate(f"() => window.lkRoom._opJoin('{OP}', 'Claude')")
                _alive(page)
                page.wait_for_timeout(300)
                phone = page.evaluate("() => document.documentElement.classList.contains('vh-phone')")
                if phone:
                    page.click("#vhm-stack")                       # Teilnehmer-Sheet öffnen
                    page.wait_for_selector("#vhm-parts-body .vhm-part[data-slot='agent']", timeout=3000)
                s = _state(page)
                assert s["shown"] and not s["sharing"] and s["act"] == "", ("none", s)
                assert not phone or TXT[loc] not in (s["row"] or ""), ("none-row", s)
                _activity(page)
                page.wait_for_timeout(300)
                s = _state(page)
                assert s["sharing"], ("sharing", s)
                if phone:
                    assert s["row"] == TXT[loc], ("sharing-row", s)
                else:
                    assert s["act"] == TXT[loc], ("sharing-chip", s)
                assert "Tests laufen lassen" not in s["transcript"], "Feed im Transkript"
                if shot_dir:
                    if phone:
                        page.screenshot(path=os.path.join(shot_dir, f"{tag}_sharing.png"))
                    else:
                        page.locator("#vh-presence").screenshot(path=os.path.join(shot_dir, f"{tag}_sharing_chip.png"))
                        page.screenshot(path=os.path.join(shot_dir, f"{tag}_sharing.png"))
                for _ in range(3):                                 # +45 s, Lebenszeichen frisch halten
                    _advance(page, 15000)
                    _alive(page)
                page.wait_for_timeout(2300)                        # ein Takt des 2-s-Intervalls
                s = _state(page)
                assert s["sharing"], ("45s", s)
                _advance(page, 16000)
                _alive(page)
                page.wait_for_timeout(2300)
                s = _state(page)
                assert s["shown"] and not s["sharing"] and s["act"] == "", ("61s", s)
                assert not phone or TXT[loc] not in (s["row"] or ""), ("61s-row", s)
                if shot_dir and not phone:
                    page.locator("#vh-presence").screenshot(path=os.path.join(shot_dir, f"{tag}_after60s_chip.png"))
                assert not errors, f"Console-Errors: {errors}"
                results.append((tag, True, "none/sharing/45s/61s ok, 0 Console-Errors"))
            except Exception as e:  # noqa: BLE001
                results.append((tag, False, f"{e} | console={errors}"))
            finally:
                ctx.close()
        browser.close()
    srv.shutdown()
    for tag, good, detail in results:
        print(f"{'PASS' if good else 'FAIL'} {tag}: {detail}")
    return 0 if all(r[1] for r in results) else 1


if __name__ == "__main__":
    d = sys.argv[1] if len(sys.argv) > 1 else None
    if d:
        Path(d).mkdir(parents=True, exist_ok=True)
    sys.exit(run(d))
