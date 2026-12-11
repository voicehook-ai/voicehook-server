"""E2E (headless Chromium, gemockter LiveKit-Raum wie watch_sessions_ui.py): Session-Liste im Statusboard
standardmäßig eingeklappt (Produktentscheidung 10.11.: "Sessions standardmäßig eingeklappt und nur der Status angezeigt,
Sessions bei Bedarf hinzuholen, aber nicht, dass die ganze Liste immer die ganze Zeit steht").

  default   frisches Gerät: Kopf "Sessions · N im Call" sichtbar, aria-expanded=false, Liste zu; Board-Status sichtbar
  open      Klick auf den Kopf: Liste auf, aria-expanded=true, Aktion "ausblenden"; Status bleibt
  persist   Reload: Zustand bleibt (localStorage vh-ss-open-v1); erneuter Klick zu, Reload bleibt zu
  keys      Enter auf dem Kopf schaltet (nativer Knopf)
  layout    1280 und 390 px, hell und dunkel: kein horizontaler Überlauf, 0 Console-Errors
Lauf: uv run --with playwright python tests/e2e/board_sessions_fold_ui.py [shot_dir]  (Exit 0 = grün)
Browser nur unter flock /tmp/vh-browser.lock.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))

from operator_alive_ui import _route, _serve  # noqa: E402
from watch_sessions_ui import sessions  # noqa: E402
from window_layout_ui import _setup  # noqa: E402

HD = "#vh-sess .vh-ss-hd"


def run(shot_dir: str | None) -> int:
    srv, base = _serve()
    rows: list[tuple[str, bool, str]] = []

    def ck(name: str, ok: bool, detail: str = "") -> None:
        rows.append((name, bool(ok), detail[:500]))

    devbox, mac, _ = sessions()
    machines = [{"machine": "devbox", "at": 1.0, "sessions": devbox}, {"machine": "Mac", "at": 1.0, "sessions": mac}]

    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        for width, height, theme in ((1280, 800, "dark"), (1280, 800, "light"), (390, 844, "dark"), (390, 844, "light")):
            tag = f"{'laptop' if width > 500 else 'handy'}-{theme}"
            ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": width, "height": height})
            ctx.add_init_script("try { if (!sessionStorage.getItem('vhx-sf')) { sessionStorage.setItem('vhx-sf', '1'); localStorage.clear(); }"
                                f" localStorage.setItem('vh-mode-v1', 'speech'); localStorage.setItem('vh-theme-v1', '{theme}'); }} catch (_) {{}}")
            page = ctx.new_page()
            errors: list[str] = []
            page.on("console", lambda m, errors=errors: errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e, errors=errors: errors.append(str(e)))
            _route(page)
            page.route("**/api/room/watch-interval*", lambda r: r.fulfill(json={"owner": True, "interval_min": None}))
            page.route("**/api/room/watch-sessions*", lambda r: r.fulfill(json={"owner": True, "machines": machines}))
            page.route("**/api/version", lambda r: r.fulfill(json={"server_commit": "unknown"}))
            page.route("**/api/voices*", lambda r: r.fulfill(json={"voices": []}))

            def boot(page=page, width=width):
                _setup(page, base)
                page.wait_for_timeout(600)
                page.evaluate("() => vhSessFetch()")
                page.wait_for_function("() => /im Call/.test((document.querySelector('#vh-sess .vh-ss-hd') || {}).textContent || '')", timeout=6000)
                page.evaluate("() => vhOppSet('board', true)")
                page.wait_for_selector("#vh-sess:not([hidden])", timeout=4000)
                page.wait_for_timeout(400)
                if width > 500:
                    page.mouse.move(2, 2)

            def state(page=page):
                return page.evaluate("""() => { const b = document.getElementById('vh-sess'), h = b.querySelector('.vh-ss-hd'),
                  body = document.getElementById('vh-sess-body'), st = document.querySelector('#vh-opp-board .vh-opp-body');
                  return { exp: h.getAttribute('aria-expanded'), shut: b.classList.contains('vh-ss-shut'), act: h.dataset.act,
                    text: h.textContent, tag: h.tagName, bodyVis: !!(body.offsetWidth || body.offsetHeight),
                    after: getComputedStyle(h, '::after').content, before: getComputedStyle(h, '::before').content,
                    statusVis: !!(st && st.offsetHeight && /Koordiniert/.test(st.textContent)),
                    store: localStorage.getItem('vh-ss-open-v1'), h: Math.round(h.getBoundingClientRect().height) }; }""")

            def shot(name, page=page, tag=tag):
                if shot_dir:
                    page.screenshot(path=str(Path(shot_dir) / f"board-{tag}-{name}.png"))
            try:
                boot()
                s = state()
                ck(f"{tag} default shut", s["exp"] == "false" and s["shut"] and not s["bodyVis"] and s["act"] == "anzeigen"
                   and s["tag"] == "BUTTON" and "anzeigen" in s["after"] and "▸" in s["before"], json.dumps(s, ensure_ascii=False))
                ck(f"{tag} header text unchanged", s["text"] == "Sessions · 3 im Call", s["text"])
                ck(f"{tag} status visible while shut", s["statusVis"], json.dumps(s, ensure_ascii=False))
                if width < 500:
                    ck(f"{tag} touch target", s["h"] >= 44, str(s["h"]))
                shot("zu")
                page.click(HD)
                page.wait_for_timeout(300)
                s = state()
                ck(f"{tag} click opens", s["exp"] == "true" and not s["shut"] and s["bodyVis"] and s["act"] == "ausblenden"
                   and "▾" in s["before"] and s["store"] == "1" and s["statusVis"], json.dumps(s, ensure_ascii=False))
                if width > 500:
                    page.mouse.move(2, 2)
                shot("auf")
                page.reload()
                boot()
                s = state()
                ck(f"{tag} open persists after reload", s["exp"] == "true" and s["bodyVis"], json.dumps(s, ensure_ascii=False))
                page.focus(HD)
                page.keyboard.press("Enter")
                page.wait_for_timeout(300)
                s = state()
                ck(f"{tag} Enter closes", s["exp"] == "false" and not s["bodyVis"] and s["store"] == "0", json.dumps(s, ensure_ascii=False))
                page.reload()
                boot()
                s = state()
                ck(f"{tag} shut persists after reload", s["exp"] == "false" and not s["bodyVis"], json.dumps(s, ensure_ascii=False))
                ov = page.evaluate("() => document.documentElement.scrollWidth - window.innerWidth")
                ck(f"{tag} no overflow", ov <= 0, str(ov))
                ck(f"{tag} console", not errors, json.dumps(errors)[:300])
            finally:
                ctx.close()

        # Englisch über die vorhandene i18n
        ctx = browser.new_context(permissions=["microphone"], locale="en-US", viewport={"width": 1280, "height": 800})
        ctx.add_init_script("try { localStorage.clear(); localStorage.setItem('vh-mode-v1', 'speech'); } catch (_) {}")
        page = ctx.new_page()
        _route(page)
        page.route("**/api/room/watch-interval*", lambda r: r.fulfill(json={"owner": True, "interval_min": None}))
        page.route("**/api/room/watch-sessions*", lambda r: r.fulfill(json={"owner": True, "machines": machines}))
        page.route("**/api/version", lambda r: r.fulfill(json={"server_commit": "unknown"}))
        page.route("**/api/voices*", lambda r: r.fulfill(json={"voices": []}))
        _setup(page, base)
        page.evaluate("() => vhLangApply('en')")
        page.wait_for_timeout(300)
        page.evaluate("() => vhSessFetch()")
        page.wait_for_function("() => /in the call/.test((document.querySelector('#vh-sess .vh-ss-hd') || {}).textContent || '')", timeout=6000)
        act = page.get_attribute(HD, "data-act")
        ck("en: action text", act == "show", str(act))
        ctx.close()
        browser.close()
    srv.shutdown()
    for n, ok, d in rows:
        print(("PASS " if ok else "FAIL ") + n + ("" if ok else "  " + d))
    return 0 if all(ok for _, ok, _ in rows) else 1


if __name__ == "__main__":
    sys.exit(run(sys.argv[1] if len(sys.argv) > 1 else None))
