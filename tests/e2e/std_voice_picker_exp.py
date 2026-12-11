"""E2E (headless Chromium, gemockter LiveKit-Raum): eigene Stimmen (experimentell) in der
Stimmwahl des Burger-Menüs (apps/agent/selfhost_tts.py, deltavoice.py). Kostenlos, offline.

Je Viewport (1280 Desktop-Burger, 390 und 320 Handy-Layout Mehr-Sheet, 1280 EN):
  off      /api/voice/experimental leer (Server ohne Env): genau die 26 Google-Stimmen, keine
           Zeile "Eigene Stimme" (Positivkontrolle: Verhalten wie bisher)
  on       Server liefert 9 Stimmen: unten angehängt unter der Zeile "Eigene KI-Stimme (experimentell)",
           Anzeigename (Serena, Ono Anna ...), kein Hörprobe-Knopf, keine Anbieter-/Modellnamen,
           Standard Charon bleibt gewählt; price_hint 0.7 -> Preiszeile direkt unter der Überschrift
           ("ca. 0,7 $ pro Stunde Rechenzeit ..." / "approx. $0.7 per hour ..."), ohne Feld keine Zeile
  pick     Serena wählen -> localStorage vh-voice-v1 = self-serena, nach Reload weiter Serena
  call     Delta joint -> delta.voice {voice: "self-serena"} nur an den Worker
Keine horizontale Scrollbar, 0 Console-Errors. Screenshots std-voice-exp-*.png in shot_dir.
Lauf: uv run --with playwright python tests/e2e/std_voice_picker_exp.py [shot_dir]  (Exit 0 = grün)
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))

import std_voice_picker as base_t  # noqa: E402
from operator_alive_ui import _serve  # noqa: E402

KEY, WORKER, ROOM, VOICES = base_t.KEY, base_t.WORKER, base_t.ROOM, base_t.VOICES
EXP = [("self-serena", "Serena", "f"), ("self-vivian", "Vivian", "f"), ("self-ono_anna", "Ono Anna", "f"),
       ("self-sohee", "Sohee", "f"), ("self-uncle_fu", "Uncle Fu", "m"), ("self-ryan", "Ryan", "m"),
       ("self-aiden", "Aiden", "m"), ("self-eric", "Eric", "m"), ("self-dylan", "Dylan", "m")]
ck = base_t.ck


def _route(page, st: dict) -> None:
    base_t._route(page, st)

    def exp(route):
        voices = [{"voice": v, "label": lab, "gender": g} for v, lab, g in EXP] if st["exp"] else []
        body: dict = {"voices": voices}
        if st["exp"]:
            body["price_hint"] = 0.7
        route.fulfill(status=200, body=json.dumps(body), content_type="application/json")
    page.route("**/api/voice/experimental", exp)   # später registriert = gewinnt


def _rows(page) -> list[dict]:
    return page.eval_on_selector_all("#vh-sv-list .vh-sv-row", """rs => rs.map(r => { const b = r.querySelector('.vh-sv-pick');
      const p = r.querySelector('.vh-sv-play');
      return { v: b.dataset.voice, t: b.textContent, on: b.getAttribute('aria-checked') === 'true',
               play: !!p }; })""")


def run_case(br, base: str, name: str, kw: dict, locale: str, shot_dir: str | None) -> None:
    print(f"[{name}]")
    en = locale.startswith("en")
    st = {"logged_in": False, "live": False, "acct": "", "puts": [], "exp": False}
    ctx = br.new_context(locale=locale, permissions=["microphone"], **kw)
    ctx.add_init_script("try { localStorage.setItem('vh-purpose-dismissed-v1', '1'); } catch (_) {}")
    ctx.add_init_script(base_t.SPY)
    page = ctx.new_page()
    errs: list[str] = []
    page.on("console", lambda m: errs.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errs.append(str(e)))
    _route(page, st)

    # off: wie bisher
    page.goto(base + "/")
    page.wait_for_timeout(1500)
    base_t._open(page)
    rows = _rows(page)
    ck(f"{name} off: 26 voices", [r["v"] for r in rows] == VOICES, str([r["v"] for r in rows][-3:]))
    ck(f"{name} off: no exp heading", page.locator("#vh-sv-list .vh-sv-exp").count() == 0)
    ck(f"{name} off: no price line", page.locator("#vh-sv-list .vh-sv-exp-price").count() == 0)
    base_t._close(page)

    # on
    st["exp"] = True
    page.reload()
    page.wait_for_timeout(1500)
    base_t._open(page)
    rows = _rows(page)
    ck(f"{name} on: 26 + 9 voices", [r["v"] for r in rows] == VOICES + [v for v, _, _ in EXP],
       str([r["v"] for r in rows][-10:]))
    ck(f"{name} on: labels", [r["t"] for r in rows[26:]] == [lab for _, lab, _ in EXP], str([r["t"] for r in rows[26:]]))
    ck(f"{name} on: no preview for exp", not any(r["play"] for r in rows[26:]) and all(r["play"] for r in rows[:26]))
    hd = page.locator("#vh-sv-list .vh-sv-exp")
    want = "Own AI voice (experimental)" if en else "Eigene KI-Stimme (experimentell)"
    ck(f"{name} on: heading", hd.count() == 1 and hd.inner_text().strip() == want,
       hd.inner_text() if hd.count() else "none")
    pr = page.locator("#vh-sv-list .vh-sv-exp-price")
    want_pr = ("approx. $0.7 per hour of compute, regardless of how much you talk" if en
               else "ca. 0,7 $ pro Stunde Rechenzeit, unabhängig von der Gesprächsmenge")
    ck(f"{name} on: price line", pr.count() == 1 and pr.inner_text().strip() == want_pr,
       pr.inner_text() if pr.count() else "none")
    ck(f"{name} on: heading, price, then first exp row", page.evaluate(
        "() => { const h = document.querySelector('#vh-sv-list .vh-sv-exp'); const p = h && h.nextElementSibling;"
        " return !!p && p.classList.contains('vh-sv-exp-price') && !!p.nextElementSibling"
        " && p.nextElementSibling.querySelector('[data-voice=\"self-serena\"]') !== null; }"))
    ck(f"{name} on: default Charon still chosen", base_t._chosen(page) == "Charon")
    txt = page.inner_text("#vh-sv-list").lower()
    ck(f"{name} on: no vendor names", "qwen" not in txt and "runpod" not in txt)
    page.locator('#vh-sv-list .vh-sv-pick[data-voice="self-serena"]').scroll_into_view_if_needed()
    if shot_dir:
        page.screenshot(path=str(Path(shot_dir) / f"std-voice-exp-{name}-menu.png"))

    # pick + persist
    base_t._pick(page, "self-serena")
    ck(f"{name} pick stored", page.evaluate(f"localStorage.getItem('{KEY}')") == "self-serena")
    ck(f"{name} pick checked", base_t._chosen(page) == "self-serena")
    base_t._close(page)
    page.reload()
    page.wait_for_timeout(1500)
    base_t._open(page)
    ck(f"{name} pick survives reload", base_t._chosen(page) == "self-serena")
    base_t._close(page)

    # call
    page.goto(base + f"/r/{ROOM}?go=1")
    page.wait_for_selector("#vh-join-gate", timeout=15000)
    page.click("#vh-join-gate")
    page.wait_for_function("() => window.lkRoom && window.lkRoom.state === 'connected'", timeout=10000)
    page.evaluate(base_t.SENT)
    page.evaluate(f"() => window.lkRoom._agentJoin('{WORKER}')")
    page.wait_for_timeout(300)
    vs = [s for s in page.evaluate("() => window.__sent") if s["topic"] == "delta.voice"]
    ck(f"{name} call: exp voice sent on join", bool(vs) and vs[-1]["obj"] == {"voice": "self-serena"}
       and vs[-1]["dest"] == [WORKER], str(vs))
    page.evaluate("() => window.lkRoom.disconnect()")
    page.wait_for_timeout(400)
    ck(f"{name} no h-scroll", page.evaluate("() => document.documentElement.scrollWidth <= innerWidth"))
    ck(f"{name} console", not errs, "; ".join(errs[:3]))
    ctx.close()


def main() -> int:
    shot_dir = sys.argv[1] if len(sys.argv) > 1 else None
    if shot_dir:
        Path(shot_dir).mkdir(parents=True, exist_ok=True)
    srv, base = _serve()

    def phone(w: int) -> dict:
        return {"viewport": {"width": w, "height": 740}, "screen": {"width": w, "height": 740},
                "is_mobile": True, "has_touch": True}
    try:
        with sync_playwright() as pw:
            br = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
                                          "--autoplay-policy=no-user-gesture-required"])
            try:
                run_case(br, base, "1280", {"viewport": {"width": 1280, "height": 800}}, "de-DE", shot_dir)
                run_case(br, base, "390-phone", phone(390), "de-DE", shot_dir)
                run_case(br, base, "320-phone", phone(320), "de-DE", shot_dir)
                run_case(br, base, "1280-en", {"viewport": {"width": 1280, "height": 800}}, "en-US", shot_dir)
            finally:
                br.close()
    finally:
        srv.shutdown()
    print(f"{'OK' if not base_t.fails else 'FAILED'}: {len(base_t.fails)} failed check(s)")
    return 1 if base_t.fails else 0


if __name__ == "__main__":
    sys.exit(main())
