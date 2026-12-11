"""E2E (headless Chromium, gemockter LiveKit-Raum wie decision_undo_ui.py): Herkunft beantworteter
Karten (Produktentscheidung 23.10.2026). Die Ergebniszeile der Karte nennt, WER gesetzt hat:
  click        eigene Antwort per Klick  -> "Du · per Klick" / "You · by click"
  voice        Owner per Stimme über Delta -> "Inhaber · per Stimme über Delta" / "by voice via Delta"
  helper       Helfer setzt (api)        -> "von Helfer Produkt Review" / "from helper Produkt Review"
  legacy       Stand ohne Herkunft (Positivkontrolle): nur Name und Zeit, kein Herkunftstext
390 x 844 und 1280 x 800, de und en, je 0 Console-Errors.
Lauf: uv run --with playwright python tests/e2e/decision_origin_ui.py [shot_dir]
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))

from operator_alive_ui import _route, _serve  # noqa: E402
from panel_max_ui import OP, _dec  # noqa: E402
from window_layout_ui import _setup  # noqa: E402

IT = "#vh-opp-dec .vh-dec-it[data-id='{}'] .vh-dec-res"
WANT = {
    "de": {"o1": "Du · per Klick", "o2": "Inhaber · per Stimme über Delta", "o3": "von Helfer Produkt Review"},
    "en": {"o1": "You · by click", "o2": "Inhaber · by voice via Delta", "o3": "from helper Produkt Review"},
}
NOT_ORIGIN = ("per Klick", "per Stimme", "von Helfer", "by click", "by voice", "from helper")


def _items(me: str) -> list[dict]:
    now = time.time()
    base = {"op": OP, "agent": "Claude Code", "state": "decided", "locked": True}
    return [
        {**base, "id": "o1", "n": 1, "q": "Heute noch deployen?", "options": [], "verdict": "yes",
         "by": "Du", "by_id": me, "at": now - 50, "created": now - 300,
         "answered_by": "owner", "answered_via": "click", "answered_by_label": "", "answered_role": "owner"},
        {**base, "id": "o2", "n": 2, "q": "Welche Variante?", "options": ["Raster", "Liste"], "rec": 0,
         "verdict": "option", "option": 0, "by": "Inhaber", "by_id": "host-oli", "at": now - 40, "created": now - 250,
         "answered_by": "delta_voice", "answered_via": "voice", "answered_by_label": "", "answered_role": "owner"},
        {**base, "id": "o3", "n": 3, "sender": "laptop-01: Produkt Review", "q": "PR 458 mergen?", "options": [],
         "verdict": "no", "by": "Produkt Review", "by_id": "dev2-bridge", "at": now - 30, "created": now - 200,
         "answered_by": "helper", "answered_via": "api", "answered_by_label": "Produkt Review"},
        {**base, "id": "o4", "n": 4, "q": "Changelog schreiben?", "options": [], "verdict": "yes",
         "by": "Inhaber", "by_id": "host-oli", "at": now - 20, "created": now - 150},
    ]


def run(shot_dir: str | None) -> int:
    srv, base = _serve()
    rows: list[tuple[str, bool, str]] = []

    def ck(name: str, ok: bool, detail: str = "") -> None:
        rows.append((name, bool(ok), detail[:600]))

    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        for lang in ("de", "en"):
            for w, h in ((390, 844), (1280, 800)):
                tag = f"{w}-{lang}"
                ctx = browser.new_context(permissions=["microphone"], locale="de-DE" if lang == "de" else "en-US",
                                          viewport={"width": w, "height": h})
                ctx.add_init_script("try { if (!sessionStorage.getItem('vhx-do')) { sessionStorage.setItem('vhx-do', '1');"
                                    " localStorage.clear(); } localStorage.setItem('vh-mode-v1', 'speech');"
                                    f" localStorage.setItem('vh.lang', '{lang}'); }} catch (_) {{}}")
                page = ctx.new_page()
                errors: list[str] = []
                page.on("console", lambda m, errors=errors: errors.append(m.text) if m.type == "error" else None)
                page.on("pageerror", lambda e, errors=errors: errors.append(str(e)))
                page.on("response", lambda r, errors=errors: errors.append(f"404 {r.url}") if r.status == 404 else None)
                _route(page)
                page.route("**/api/version", lambda r: r.fulfill(json={"server_commit": "unknown"}))
                # Mock-Server kennt den Endpunkt (seit #646) nicht: leer statt 404 im Console-Check
                page.route("**/api/voice/experimental", lambda r: r.fulfill(json={}))
                try:
                    _setup(page, base)
                    for k in ("board", "log", "dec"):
                        page.evaluate(f"() => window.vhOppSet('{k}', true)")
                    me = page.evaluate("() => window.lkRoom.localParticipant.identity")
                    for it in _items(me):
                        _dec(page, it)
                    page.mouse.move(200, 30)
                    page.wait_for_timeout(1500)
                    hd = page.query_selector("#vh-opp-dec .vh-dec-done-hd")
                    if hd and hd.get_attribute("aria-expanded") != "true":
                        hd.click()
                    page.wait_for_timeout(400)
                    got = {i: page.evaluate("(s) => { const e = document.querySelector(s); return e ? e.textContent : null; }",
                                            IT.format(i)) for i in ("o1", "o2", "o3", "o4")}
                    actual_lang = page.evaluate("() => document.documentElement.lang")
                    want = WANT["en" if actual_lang.startswith("en") else "de"]
                    for i, txt in want.items():
                        ck(f"{tag} {i}", bool(got[i]) and txt in got[i], json.dumps([actual_lang, got[i]], ensure_ascii=False))
                    ck(f"{tag} legacy shows no origin", bool(got["o4"]) and not any(x in got["o4"] for x in NOT_ORIGIN),
                       json.dumps(got["o4"], ensure_ascii=False))
                    ck(f"{tag} lang", actual_lang.startswith(lang), actual_lang)
                    if shot_dir:
                        box = page.query_selector("#vh-opp-dec")
                        if box:
                            page.evaluate("() => document.querySelector(\"#vh-opp-dec .vh-dec-it[data-id='o1']\").scrollIntoView({block: 'center'})")
                            box.screenshot(path=str(Path(shot_dir) / f"origin-{tag}.png"))
                        page.screenshot(path=str(Path(shot_dir) / f"origin-full-{tag}.png"))
                    ck(f"{tag} console", not errors, str(errors[:5]))
                except Exception as e:  # noqa: BLE001
                    if shot_dir:
                        page.screenshot(path=str(Path(shot_dir) / f"origin-FAIL-{tag}.png"))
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
