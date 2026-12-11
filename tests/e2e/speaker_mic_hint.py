"""E2E Ton aus bei offenem Mikro (07.12.2026).

"Ton aus" schaltet das Mikro nicht ab. Die Seite sagt das beim Ausschalten des Tons und bietet "Mikro aus"
an; sie schaltet selbst nichts ab. (Der ursprüngliche Anlass war eine falsche Annahme: Inhabers Mitschrift bei
Ton aus war Absicht.)

  hint      Ton aus bei Mikro an -> Hinweis mit Knopf (DE und EN), kein Überlauf bei 320 / 390 / 1280
  click     Knopf schaltet das Mikro aus (Knopf Mikro .muted), Hinweis weg
  mic_off   Mikro schon aus, dann Ton aus -> kein Hinweis
  on        Ton wieder an -> kein neuer Hinweis
  errors    0 Console-Errors

Fake-LiveKit und /api-Attrappen wie founder_bonus_card.py. Lauf: python3 tests/e2e/speaker_mic_hint.py [shot_dir]
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
from founder_bonus_card import IPHONE_UA, _route, _serve, _start  # noqa: E402

OUT = Path(sys.argv[1] if len(sys.argv) > 1 else os.path.expanduser("~/shots/ton-aus"))
TOAST = "#vh-tuo-toast"
TEXT = {"de": ("Dein Mikro ist noch an", "Mikro aus"), "en": ("Your mic is still on", "Mute mic")}


def _toast(page) -> str:
    return page.evaluate("""() => { const t = document.querySelector('#vh-tuo-toast');
        return t && !t.hidden && t.getBoundingClientRect().width > 0 ? t.innerText : ''; }""")


def _case(browser, base, width, lang, results):
    phone = width < 500
    ctx = browser.new_context(permissions=["microphone"], locale="de-DE" if lang == "de" else "en-US",
                              viewport={"width": width, "height": 812 if phone else 800},
                              **({"user_agent": IPHONE_UA, "is_mobile": True, "has_touch": True} if phone else {}))
    page = ctx.new_page()
    errors, calls = [], []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    _route(page, logged_in=False, calls=calls)
    name = f"{lang}_{width}"
    try:
        _start(page, base, en=(lang == "en"))
        page.wait_for_selector("#btn-speaker:not([hidden])", timeout=10000)
        assert not _toast(page) or TEXT[lang][0] not in _toast(page)
        page.click("#btn-speaker")                                   # Ton aus, Mikro an
        time.sleep(0.3)
        txt = _toast(page)
        assert TEXT[lang][0] in txt and TEXT[lang][1] in txt, f"Hinweis fehlt: {txt!r}"
        box = page.evaluate("""() => { const r = document.querySelector('#vh-tuo-toast').getBoundingClientRect();
            return {l: r.left, r: r.right, vw: innerWidth, sw: document.documentElement.scrollWidth}; }""")
        assert box["l"] >= 0 and box["r"] <= box["vw"] + 0.5 and box["sw"] <= box["vw"], box
        OUT.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(OUT / f"ton-aus-{name}.png"))
        page.click(f"{TOAST} .vh-toast-act")                         # Knopf: Mikro aus
        page.wait_for_function("() => document.querySelector('#btn-mute').classList.contains('muted')", timeout=4000)
        assert not _toast(page), "Hinweis bleibt nach Klick"
        page.click("#btn-speaker")                                   # Ton an: kein Hinweis
        time.sleep(0.3)
        assert TEXT[lang][0] not in _toast(page)
        page.click("#btn-speaker")                                   # Ton aus bei Mikro aus: kein Hinweis
        time.sleep(0.3)
        assert TEXT[lang][0] not in _toast(page), "Hinweis trotz Mikro aus"
        assert not errors, f"Console-Errors: {errors}"
        results.append((name, True, "Hinweis, Klick schaltet Mikro aus, kein Hinweis bei Mikro aus"))
    except Exception as e:  # noqa: BLE001
        results.append((name, False, f"{e} | console={errors}"))
    finally:
        ctx.close()


def main() -> int:
    srv, base = _serve()
    results: list = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        for width, lang in ((320, "de"), (390, "de"), (1280, "de"), (390, "en"), (1280, "en")):
            _case(browser, base, width, lang, results)
        browser.close()
    srv.shutdown()
    for name, ok, detail in results:
        print("PASS" if ok else "FAIL", name + ":", detail)
    return 0 if all(ok for _, ok, _ in results) else 1


if __name__ == "__main__":
    sys.exit(main())
