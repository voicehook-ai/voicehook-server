"""E2E (headless Chromium, gemockter LiveKit-Raum): Stimmen-Fenster (Inhaber-Entscheidung #22,
Mockup A, web/voice-window.js).

Je Viewport (1280 Desktop, 390 und 320 Handy, 1280 EN):
  Knopf "Stimme: Charon" sichtbar, fester Platz direkt unter der Chip-Zeile (Handy: erste Zeile im Stapel), über der Modus-Pille, mittig, nicht überdeckt.
  Klick -> Fenster: Gruppen Kartoffel, Google, Qwen in dieser Reihenfolge; je Gruppe 3 Stimmen +
  "+ N weitere"; Preis je Gruppe aus /api/voices (1,2 / 2,5 / 1,0 ct/min); "Charon (Standard)"
  gewählt; Filter weiblich zeigt nur Frauenstimmen; Hörprobe Leda lädt den Clip, Stimmen ohne Clip
  ohne Knopf; außerhalb des Calls nur "Übernehmen" (merkt für nächsten Call). Leda + "Übernehmen" -> gespeichert,
  Fenster zu, Knopf "Stimme: Leda". Im Call: Kore + "Übernehmen" -> delta.voice {voice: Kore}
  nur an den Worker, Standard bleibt Leda, Knopf "Stimme: Kore". Handy: Fenster deckt den
  ganzen Bildschirm. Esc schließt. EN: englische Texte, Kartoffel-Gruppe fällt mit Filter English weg.
Positivkontrolle: Filter männlich zeigt Charon wieder. Keine horizontale Scrollbar, 0 Console-Errors.
Screenshots voice-window-*.png in shot_dir.
Lauf: uv run --with playwright python tests/e2e/voice_window_ui.py [shot_dir]  (Exit 0 = grün)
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
ck = base_t.ck
FEMALE = {"Leda", "Zephyr", "Kore", "Achernar", "Autonoe", "Callirrhoe", "Erinome", "Gacrux", "Laomedeia",
          "Pulcherrima", "Sulafat", "Vindemiatrix"}
K = [("Julian", "m"), ("Sophie", "f"), ("Jannik", "m"), ("Mia", "f"), ("Lea", "f")]
Q = [("serena", "Serena", "f"), ("ryan", "Ryan", "m"), ("aiden", "Aiden", "m"), ("vivian", "Vivian", "f")]
CATALOG = {
    "groups": [
        {"id": "kartoffel", "self_hosted": True, "experimental": False, "price_ct_min": 1.2, "state": "starting",
         "voices": [{"voice": f"self-kartoffel_{n.lower()}", "label": n, "gender": g, "langs": ["de"],
                     "clip": n == "Julian"} for n, g in K]},
        {"id": "google", "self_hosted": False, "experimental": False, "price_ct_min": 2.5,
         "voices": [{"voice": v, "label": v, "gender": "f" if v in FEMALE else "m", "langs": ["de", "en"],
                     "clip": True} for v in VOICES]},
        {"id": "qwen", "self_hosted": True, "experimental": True, "price_ct_min": 1.0,
         "voices": [{"voice": f"self-{i}", "label": n, "gender": g, "langs": [], "clip": False} for i, n, g in Q]},
    ],
    "default": {"de": "Charon", "en": "Charon"},
}


def _route(page, st: dict) -> None:
    base_t._route(page, st)
    page.route("**/api/voices", lambda r: r.fulfill(status=200, body=json.dumps(CATALOG),
                                                     content_type="application/json"))
    # Menü-Liste kennt dieselben Kartoffel-Stimmen (sonst verwirft die Seite die Wahl als unbekannt)
    exp = {"voices": [dict(v, main=True) for v in CATALOG["groups"][0]["voices"]]}
    page.route("**/api/voice/experimental", lambda r: r.fulfill(status=200, body=json.dumps(exp),
                                                                content_type="application/json"))


def _rows(page) -> list[dict]:
    return page.eval_on_selector_all("#vh-vw .vh-vw-row", """rs => rs.map(r => ({ v: r.dataset.voice,
      g: r.dataset.group, t: r.querySelector('.vh-vw-name').textContent, on: r.classList.contains('on'),
      price: r.querySelector('.vh-vw-price').textContent,
      play: !r.querySelector('.vh-vw-play').classList.contains('vh-vw-noclip') }))""")


def _open(page) -> None:
    if page.locator("#vh-voice-btn").is_visible():
        page.click("#vh-voice-btn")
    else:   # Handy im Call: Knopf aus, Fenster über das Mehr-Menü (hier direkt)
        page.evaluate("() => window.vhVoiceWindow.open()")
    page.wait_for_selector("#vh-vw:not([hidden]) .vh-vw-row", timeout=5000)
    page.wait_for_timeout(250)


def run_case(br, base: str, name: str, kw: dict, locale: str, shot_dir: str | None) -> None:
    print(f"[{name}]")
    en = locale.startswith("en")
    st = {"logged_in": False, "live": False, "acct": "", "puts": []}
    ctx = br.new_context(locale=locale, permissions=["microphone"], **kw)
    ctx.add_init_script("try { localStorage.setItem('vh-purpose-dismissed-v1', '1'); } catch (_) {}")
    ctx.add_init_script(base_t.SPY)
    page = ctx.new_page()
    errs: list[str] = []
    clips: list[int] = []
    page.on("console", lambda m: errs.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errs.append(str(e)))
    page.on("response", lambda r: clips.append(r.status) if "/audio/voices/" in r.url else None)
    _route(page, st)
    page.goto(base + "/")
    page.wait_for_selector("#vh-voice-btn:not([hidden])", timeout=8000)
    page.wait_for_timeout(800)
    btn = page.evaluate("""() => { const b = document.getElementById('vh-voice-btn').getBoundingClientRect();
      const m = document.getElementById('vh-mode-row').getBoundingClientRect(), p = document.getElementById('vh-presence').getBoundingClientRect();
      const hit = document.elementFromPoint(b.left + b.width / 2, b.top + b.height / 2);
      const ref = p.width > 0 ? p : m;   // fester Platz (Produktentscheidung 29.10.): klein, ganz unten (unter der Modus-Pille), mittig
      return { t: document.querySelector('#vh-voice-btn .vh-vb-t').textContent, below: b.top >= m.bottom - 1 && b.height <= 30,
               mid: Math.abs((b.left + b.right) / 2 - (ref.left + ref.right) / 2) < 3 || Math.abs((b.left + b.right) / 2 - innerWidth / 2) < 6, w: m.width,
               inView: b.bottom <= innerHeight && b.top >= 0, free: !!hit && !!hit.closest('#vh-voice-btn') }; }""")
    ck(f"{name} button text", btn["t"] == ("Voice: Charon" if en else "Stimme: Charon"), btn["t"])
    if btn["w"] > 0:
        ck(f"{name} button small, below mode pill, centered", btn["below"] and btn["mid"], str(btn))
    ck(f"{name} button visible, not covered", btn["inView"] and btn["free"], str(btn))
    if shot_dir:
        page.screenshot(path=str(Path(shot_dir) / f"voice-window-{name}-button.png"))
    _open(page)
    rows = _rows(page)
    groups = page.eval_on_selector_all("#vh-vw .vh-vw-gh", "hs => hs.map(h => h.dataset.group)")
    if en:
        ck(f"{name} en: title", page.inner_text("#vh-vw h2") == "Voice for Delta")
        ck(f"{name} en: filter English hides Kartoffel", groups == ["google", "qwen"], str(groups))
        page.click('#vh-vw .vh-vw-chip[data-f="en"]')   # Sprachfilter aus: Kartoffel sichtbar
        page.locator('#vh-vw .vh-vw-row[data-voice="self-kartoffel_julian"] .vh-vw-play').click()
        page.wait_for_function("() => (window.__vwPlays || []).some(s => s.includes('/de/self-kartoffel_julian.mp3'))",
                               timeout=5000)
        ck(f"{name} en: kartoffel clip from de folder", True)
        page.locator('#vh-vw .vh-vw-row[data-voice="self-kartoffel_julian"] .vh-vw-play').click()   # stop
    else:
        ck(f"{name} groups in order", groups == ["kartoffel", "google", "qwen"], str(groups))
        kr = [r for r in rows if r["g"] == "kartoffel"]
        ck(f"{name} kartoffel: 3 shown + more", len(kr) == 3 and page.locator(
            '#vh-vw .vh-vw-more[data-group="kartoffel"]').inner_text() == "+ 2 weitere anzeigen")
        ck(f"{name} kartoffel price", kr[0]["price"] == "1,2 ct/min", kr[0]["price"])
        ck(f"{name} clip only where present", kr[0]["play"] and not kr[1]["play"])
        ck(f"{name} kartoffel: GPU starting note (no Kartoffel chosen yet)", page.locator("#vh-vw .vh-vw-gpu-starting").inner_text()
           == "Stimme fährt hoch … bis dahin spricht Google")
    gr = [r for r in rows if r["g"] == "google"]
    ck(f"{name} google price + Charon standard selected", gr[0]["price"] == ("2.5 ct/min" if en else "2,5 ct/min")
       and gr[0]["t"] == ("Charon (default)" if en else "Charon (Standard)") and gr[0]["on"], str(gr[0]))
    ck(f"{name} qwen: no previews", not any(r["play"] for r in rows if r["g"] == "qwen"))
    ic = page.evaluate("""() => { const b = document.querySelector('#vh-vw .vh-vw-row[data-voice="Charon"] .vh-vw-play');
      const r = b.getBoundingClientRect(), i = b.querySelector('svg').getBoundingClientRect();
      return [Math.abs((i.left + i.right) / 2 - (r.left + r.right) / 2), Math.abs((i.top + i.bottom) / 2 - (r.top + r.bottom) / 2), i.width, i.height]; }""")
    ck(f"{name} play icon centered, not distorted", ic[0] <= 1.5 and ic[1] <= 1 and abs(ic[2] / ic[3] - 0.9) < 0.05, str(ic))
    fs = page.evaluate("() => parseFloat(getComputedStyle(document.querySelector('#vh-vw .vh-vw-pick')).fontSize)")
    ck(f"{name} row font like page UI", fs <= (12 if kw.get("is_mobile") else 11.5), str(fs))
    if shot_dir:
        page.screenshot(path=str(Path(shot_dir) / f"voice-window-{name}-open.png"))
    box = page.evaluate("() => { const r = document.querySelector('#vh-vw .vh-vw-box').getBoundingClientRect(); return [r.width, r.height, innerWidth, innerHeight]; }")
    if kw.get("is_mobile"):
        ck(f"{name} phone: fullscreen sheet", abs(box[0] - box[2]) < 2 and abs(box[1] - box[3]) < 2, str(box))
    else:
        ck(f"{name} desktop: centered window", box[0] <= 680 and box[1] < box[3], str(box))
    # Trackpad/Mausrad scrollt die Liste (Produktentscheidung 28.10.: 2-Finger-Scroll ging nicht, der Ring-Zoom fing ihn ab)
    page.click('#vh-vw .vh-vw-more[data-group="google"]')
    lb = page.locator("#vh-vw .vh-vw-list").bounding_box()
    page.mouse.move(lb["x"] + lb["width"] / 2, lb["y"] + lb["height"] / 2)
    st0 = page.evaluate("() => document.querySelector('#vh-vw .vh-vw-list').scrollTop")
    page.mouse.wheel(0, 200)   # erstes Ereignis rastet in Chrome am vorigen Ziel ein (Wheel-Latching)
    page.wait_for_timeout(200)
    page.mouse.wheel(0, 400)
    page.wait_for_timeout(400)
    st1 = page.evaluate("() => document.querySelector('#vh-vw .vh-vw-list').scrollTop")
    ck(f"{name} wheel scrolls voice list", st1 > st0 + 50, f"{st0}->{st1}")
    page.click('#vh-vw .vh-vw-more[data-group="google"]')
    page.click('#vh-vw .vh-vw-chip[data-f="f"]')
    fr = _rows(page)
    ck(f"{name} filter female", fr and all(r["v"] in FEMALE or r["v"] in ("self-kartoffel_sophie", "self-kartoffel_mia",
       "self-kartoffel_lea", "self-serena", "self-vivian") for r in fr), str([r["v"] for r in fr][:5]))
    page.click('#vh-vw .vh-vw-chip[data-f="m"]')
    ck(f"{name} control: male shows Charon", any(r["v"] == "Charon" for r in _rows(page)))
    page.click('#vh-vw .vh-vw-chip[data-f="all"]')
    page.locator('#vh-vw .vh-vw-row[data-voice="Leda"] .vh-vw-play').click()
    page.wait_for_function("() => (window.__vwPlays || []).some(s => s.endsWith('/Leda.mp3'))", timeout=5000)
    page.wait_for_timeout(800)
    ck(f"{name} preview clip loads", any(c in (200, 206, 304) for c in clips), str(clips))
    page.locator('#vh-vw .vh-vw-row[data-voice="Leda"] .vh-vw-pick').click()
    # außerhalb des Calls (Produktentscheidung 06.11.): EIN Knopf "Übernehmen" = merken für den nächsten Call, kein "Als Standard"
    ck(f"{name} outside call: one apply button", page.locator("#vh-vw .vh-vw-apply").is_enabled()
       and page.locator("#vh-vw .vh-vw-std").is_hidden())
    page.click("#vh-vw .vh-vw-apply")
    page.wait_for_timeout(200)
    ck(f"{name} standard stored, window closed", page.evaluate(f"localStorage.getItem('{KEY}')") == "Leda"
       and page.locator("#vh-vw").is_hidden())
    ck(f"{name} button shows Leda", page.text_content("#vh-voice-btn .vh-vb-t") == ("Voice: Leda" if en else "Stimme: Leda"))
    # im Call: nur für diesen Call
    page.goto(base + f"/r/{ROOM}?go=1")
    page.wait_for_selector("#vh-join-gate", timeout=15000)
    page.click("#vh-join-gate")
    page.wait_for_function("() => window.lkRoom && window.lkRoom.state === 'connected'", timeout=10000)
    page.evaluate(base_t.SENT)
    page.evaluate(f"() => window.lkRoom._agentJoin('{WORKER}')")
    page.wait_for_timeout(400)
    vis = page.evaluate("() => { const b = document.getElementById('vh-voice-btn'); const r = b && b.getBoundingClientRect(); return !!b && !b.hidden && r.width > 0 && r.bottom <= innerHeight; }")
    ck(f"{name} call: button visible (fester Platz, auch am Handy)", vis)
    _open(page)
    page.click('#vh-vw .vh-vw-more[data-group="google"]')   # Kore steht hinter "weitere anzeigen"
    page.locator('#vh-vw .vh-vw-row[data-voice="Kore"] .vh-vw-pick').click()
    page.evaluate("() => { window.__sent = []; }")
    page.click("#vh-vw .vh-vw-apply")
    page.wait_for_timeout(200)
    sent = [s for s in page.evaluate("() => window.__sent") if s["topic"] == "delta.voice"]
    ck(f"{name} call: apply sends Kore to worker only", bool(sent) and sent[-1]["obj"] == {"voice": "Kore"}
       and sent[-1]["dest"] == [WORKER], str(sent))
    ck(f"{name} call: standard stays Leda", page.evaluate(f"localStorage.getItem('{KEY}')") == "Leda")
    ck(f"{name} call: button shows applying", page.text_content("#vh-voice-btn .vh-vb-t")
       == ("Voice: Kore · applying …" if en else "Stimme: Kore · wird übernommen …"), page.text_content("#vh-voice-btn .vh-vb-t"))
    page.evaluate(f"() => window.lkRoom._data('{WORKER}', 'delta.voice.ack', {{voice: 'Kore', ok: true}})")
    page.wait_for_timeout(200)
    ck(f"{name} call: worker ack shows applied", page.text_content("#vh-voice-btn .vh-vb-t")
       == ("Voice: Kore ✓ applied" if en else "Stimme: Kore ✓ übernommen"), page.text_content("#vh-voice-btn .vh-vb-t"))
    # Worker verwirft eine Wahl (alter Worker ohne die Stimme): Seite sagt es, Knopf "ab nächstem Call"
    page.evaluate(f"() => window.lkRoom._data('{WORKER}', 'delta.voice.ack', {{voice: 'Kore', ok: false}})")
    page.wait_for_timeout(200)
    _open(page)
    if page.locator('#vh-vw .vh-vw-more[data-group="google"]').count():
        page.click('#vh-vw .vh-vw-more[data-group="google"]')
    nc = page.locator('#vh-vw .vh-vw-row[data-voice="Leda"] .vh-vw-refused').count()
    ck(f"{name} call: refused pick shown at standard row only if refused", nc == 0)
    page.keyboard.press("Escape")
    page.evaluate(f"() => window.lkRoom._data('{WORKER}', 'delta.voice.ack', {{voice: 'Leda', ok: false}})")
    page.wait_for_timeout(200)
    ck(f"{name} call: refused -> button says next call", page.text_content("#vh-voice-btn .vh-vb-t")
       == ("Voice: Leda · from next call" if en else "Stimme: Leda · ab nächstem Call"), page.text_content("#vh-voice-btn .vh-vb-t"))
    _open(page)
    ck(f"{name} call: refused row note", page.locator('#vh-vw .vh-vw-row[data-voice="Leda"] .vh-vw-refused').inner_text()
       == ("Not available in this call · applies from the next call" if en else "In diesem Call nicht verfügbar · gilt ab dem nächsten Call"))
    page.keyboard.press("Escape")
    page.evaluate(f"() => window.lkRoom._data('{WORKER}', 'delta.voice.ack', {{voice: 'Leda', ok: true}})")   # Positivkontrolle
    page.wait_for_timeout(200)
    ck(f"{name} call: accepted clears note", page.text_content("#vh-voice-btn .vh-vb-t") == ("Voice: Leda" if en else "Stimme: Leda"))
    _open(page)
    page.keyboard.press("Escape")
    ck(f"{name} esc closes", page.locator("#vh-vw").is_hidden())
    if not en:   # Kartoffel als Standard, GPU fährt hoch: Knopf sagt es
        _open(page)
        page.locator('#vh-vw .vh-vw-row[data-voice="self-kartoffel_julian"] .vh-vw-pick').click()
        page.click("#vh-vw .vh-vw-std")
        page.wait_for_timeout(300)
        ck(f"{name} button: kartoffel loading", page.text_content("#vh-voice-btn .vh-vb-t")
           == "Stimme: Julian · wird geladen …", page.text_content("#vh-voice-btn .vh-vb-t"))
        ck(f"{name} row: spinner + text at Julian, window stays open", page.locator("#vh-vw").is_visible()
           and page.locator('#vh-vw .vh-vw-row[data-voice="self-kartoffel_julian"] .vh-vw-spin').count() == 1
           and page.locator('#vh-vw .vh-vw-row[data-voice="self-kartoffel_julian"] .vh-vw-load').inner_text()
           == "Stimme wird geladen … wechselt automatisch, sobald bereit")
        ck(f"{name} control: no spinner at other rows, no double note", page.locator("#vh-vw .vh-vw-spin").count() == 1
           and page.locator("#vh-vw .vh-vw-gpu-starting").count() == 0)
        if shot_dir:
            page.screenshot(path=str(Path(shot_dir) / f"voice-window-{name}-starting.png"))
    page.evaluate("() => window.lkRoom.disconnect()")
    page.wait_for_timeout(300)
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
