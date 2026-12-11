"""E2E (headless Chromium): Stimme im Live-Modus (Produktentscheidung 07.10.). Kostenlos, offline.

Auswahl "Stimme im Live-Modus" im Menü (Desktop: Burger, Handy-Layout: Mehr-Sheet).
/api/* gemockt, livekit-client gefakt, kein Gemini, kein LiveKit.

Je Viewport (320 / 390 / 1280, dazu 390 Handy-Layout):
  * Live angeboten -> Block sichtbar, 30 Stimmen, vorgewählt die Server-Stimme
    ("Charon (Standard)"), Hinweis "gilt ab dem nächsten Live-Call"
  * Wahl "Kore" -> localStorage vh-live-voice-v1 = Kore, bleibt nach Reload gewählt
  * Live-Call starten (Mit Delta sprechen, Live-Modus) -> POST /api/live-room trägt voice "Kore"
  * zurück auf Standard -> Schlüssel weg, nächster live-room-Body ohne voice
  * Live nicht angeboten -> Block unsichtbar
  * Block liegt im Viewport, 0 Console-Errors
Dazu EN-Texte.

Lauf: python3 tests/e2e/live_voice_picker.py              (Exit 0 = grün)
      VH_WEB=/pfad/zu/main/web python3 tests/e2e/live_voice_picker.py   (Positivkontrolle:
      main hat den Block nicht und fällt durch)
Screenshots: VH_SHOTS=/verzeichnis (optional).
"""

from __future__ import annotations

import json
import os
import sys
import time

from delta_button import FAKE_LK, ME_OUT, WEB, _serve
from playwright.sync_api import sync_playwright

SHOTS = os.environ.get("VH_SHOTS")
KEY = "vh-live-voice-v1"
VOICES = ["Achernar", "Achird", "Algenib", "Algieba", "Alnilam", "Aoede", "Autonoe", "Callirrhoe",
          "Charon", "Despina", "Enceladus", "Erinome", "Fenrir", "Gacrux", "Iapetus", "Kore",
          "Laomedeia", "Leda", "Orus", "Pulcherrima", "Puck", "Rasalgethi", "Sadachbia",
          "Sadaltager", "Schedar", "Sulafat", "Umbriel", "Vindemiatrix", "Zephyr", "Zubenelgenubi"]
ROOM = "calm-ember-tide-XTWQ"

fails: list[str] = []


def check(ok, msg):
    print(f"  {'PASS' if ok else 'FAIL'}  {msg}", flush=True)
    if not ok:
        fails.append(msg)


def _route(ctx, state: dict) -> None:
    def api(route):
        req = route.request
        path = "/" + req.url.split("://", 1)[1].split("/", 1)[1].split("?")[0]
        body = None
        if path == "/api/me":
            body = ME_OUT
        elif path == "/api/free/remaining":
            body = {"enabled": True, "eur_left": 0.67, "eur_per_day": 0.3}
        elif path == "/api/live/status":
            body = {"available": state["live"]}
        elif path == "/api/live/voices":
            body = {"voices": VOICES, "default": "Charon"}
        elif path == "/api/live-room":
            state["bodies"].append(json.loads(req.post_data or "{}"))
            body = {"token": "t", "url": "wss://rtc.test", "room": ROOM, "identity": "host-x",
                    "invite_url": f"https://voicehook.ai/r/{ROOM}?invite=abc", "expires_in": 86400,
                    "agent": "voice-ai-live"}
        elif path == "/api/billing/config":
            body = {"normal": 1.0, "live": 2.0}
        if body is None:
            return route.fulfill(status=404, body="{}", content_type="application/json")
        return route.fulfill(status=200, body=json.dumps(body), content_type="application/json")
    ctx.route("**/api/**", api)
    ctx.route("**/livekit-client*", lambda r: r.fulfill(status=200, body=FAKE_LK,
                                                        content_type="application/javascript"))


def _shot(page, name):
    if SHOTS:
        os.makedirs(SHOTS, exist_ok=True)
        page.screenshot(path=os.path.join(SHOTS, f"live-voice-{name}.png"))


def _phone(page) -> bool:
    return page.evaluate("document.documentElement.classList.contains('vh-phone')")


def _open_menu(page):
    if _phone(page):
        page.click("#vhm-morebtn")
        page.wait_for_selector("#vhm-more.on", timeout=3000)
        time.sleep(0.4)  # Sheet-Animation
    else:
        page.click("#vh-burger")
        page.wait_for_selector("#vh-foot-menu:not([hidden])", timeout=3000)


def _close_menu(page):
    if _phone(page):
        page.click("#vhm-more [data-vhm-close]")
        time.sleep(0.4)
    else:
        page.keyboard.press("Escape")


def _start_live_call(page):
    page.wait_for_selector("#btn-vh-delta:not([hidden])", timeout=5000)
    page.click("#btn-vh-delta")
    page.wait_for_function("() => window.lkRoom && window.lkRoom.state === 'connected'", timeout=10000)
    page.evaluate("() => window.lkRoom.disconnect()")
    page.wait_for_function("() => !document.getElementById('btn-vh-call').classList.contains('on')",
                           timeout=5000)
    time.sleep(0.3)


def run_case(browser, base, name, kw, locale="de-DE"):
    print(f"[{name}]")
    ctx = browser.new_context(locale=locale, **kw)
    state = {"live": True, "bodies": []}
    _route(ctx, state)
    ctx.add_init_script("try { localStorage.setItem('vh-live-mode-v1', 'live'); "
                        "localStorage.setItem('vh-purpose-dismissed-v1', '1'); } catch (_) {}")
    page = ctx.new_page()
    errs: list[str] = []
    page.on("console", lambda m: m.type == "error" and errs.append(m.text))
    page.on("pageerror", lambda e: errs.append(str(e)))
    page.goto(base + "/")
    page.wait_for_timeout(1500)
    en = locale.startswith("en")

    _open_menu(page)
    check(page.is_visible("#vh-lv-select"), "Auswahl sichtbar (Live angeboten)")
    opts = page.eval_on_selector_all("#vh-lv-select option", "os => os.map(o => [o.value, o.textContent])")
    check([o[0] for o in opts] == VOICES, f"30 Stimmen in Server-Reihenfolge ({len(opts)})")
    check(page.input_value("#vh-lv-select") == "Charon", "Standard vorgewählt = Server-Stimme Charon")
    dflt = dict(opts).get("Charon")
    check(dflt == ("Charon (default)" if en else "Charon (Standard)"), f"Standard markiert: {dflt!r}")
    title = page.inner_text("#vh-lv-hd").strip().lower()
    note = page.inner_text("#vh-lv-note").strip()
    check(title == ("voice in live mode" if en else "stimme im live-modus"), f"Überschrift {title!r}")
    check(note == ("applies from the next Live call" if en else "gilt ab dem nächsten Live-Call"),
          f"Hinweis {note!r}")
    page.locator("#vh-lv-select").scroll_into_view_if_needed()  # Mehr-Sheet scrollt
    page.locator("#vh-lv-note").scroll_into_view_if_needed()
    box = page.evaluate("""() => { const b = document.getElementById('vh-lv-select').getBoundingClientRect();
      return [b.left, b.top, b.right, b.bottom, innerWidth, innerHeight]; }""")
    check(box[0] >= 0 and box[2] <= box[4] and box[1] >= 0 and box[3] <= box[5],
          f"erreichbar, im Viewport {[round(v) for v in box]}")
    page.select_option("#vh-lv-select", "Kore")
    check(page.evaluate(f"localStorage.getItem('{KEY}')") == "Kore", "Wahl in localStorage")
    _shot(page, f"{name}-menu")
    _close_menu(page)

    page.reload()
    page.wait_for_timeout(1500)
    _open_menu(page)
    check(page.input_value("#vh-lv-select") == "Kore", "nach Reload weiter Kore")
    _close_menu(page)

    _start_live_call(page)
    b = state["bodies"][-1] if state["bodies"] else {}
    check(b.get("voice") == "Kore" and str(b.get("identity", "")).startswith("host-"),
          f"live-room-Body trägt voice=Kore: {b}")

    _open_menu(page)
    page.select_option("#vh-lv-select", "Charon")
    check(page.evaluate(f"localStorage.getItem('{KEY}')") is None, "Standard gewählt -> Schlüssel weg")
    _close_menu(page)
    _start_live_call(page)
    b = state["bodies"][-1] if len(state["bodies"]) > 1 else {"voice": "?"}
    check("voice" not in b, f"live-room-Body ohne voice bei Standard: {b}")

    state["live"] = False
    page.reload()
    page.wait_for_timeout(1500)
    _open_menu(page)
    check(not page.is_visible("#vh-lv-select") and not page.is_visible("#vh-foot-lvoice"),
          "Live nicht angeboten -> Auswahl unsichtbar")
    _shot(page, f"{name}-no-live")
    _close_menu(page)
    check(not errs, f"0 Console-Errors {errs or ''}")
    ctx.close()


def main():
    srv, base = _serve()
    phone = {"viewport": {"width": 390, "height": 844}, "screen": {"width": 390, "height": 844},
             "is_mobile": True, "has_touch": True}
    cases = [("320", {"viewport": {"width": 320, "height": 640}}),
             ("390", {"viewport": {"width": 390, "height": 844}}),
             ("1280", {"viewport": {"width": 1280, "height": 800}}),
             ("390-phone", phone)]
    print(f"web: {WEB}")
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            try:
                for name, kw in cases:
                    run_case(browser, base, name, kw)
                run_case(browser, base, "1280-en", {"viewport": {"width": 1280, "height": 800}}, locale="en-US")
            finally:
                browser.close()
    finally:
        srv.shutdown()
    print(f"{'OK' if not fails else 'FAILED'}: {len(fails)} failed check(s)")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
