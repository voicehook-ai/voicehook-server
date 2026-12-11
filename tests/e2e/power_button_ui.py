"""E2E (headless Chromium, gemockter LiveKit-Raum): Power-Knopf (web/power.js), Inhabers Live-Test 06.11.

Je Viewport (1280 Desktop, 390 Handy) im Call, Power meldet state "fehler":
  Text "Power nicht verfügbar" (kein Technik-Grund), Klick sendet nichts.
  Hängt der Call noch im Power-Modus (mode power + fehler), führt der Klick zu Live zurück.
  Desktop: gleiche Höhe und Zeile wie die Call-Knöpfe (Stumm), 12 px wie "Auflegen", i-Knopf mit Blase.
  Handy: nur Symbol, kein i (Erklärung im Einstellungs-Fenster), nie über Call-Knöpfen oder "Stimme".
Karte buchen (GPU auf Abruf, Remo #859, Route gemockt), je Viewport:
  Gast 401 / allowed=false / Route 404: kein Dialog, Klick ohne Wirkung. Preis fehlt: Buchen aus.
  Dialog "Grafikkarte buchen?" mit Preis aus price_user_per_min und Leerlauf-Hinweis; Buchen sendet start mit confirm,
  409 preis_geaendert zeigt den neuen Preis und fragt erneut; starting mit ETA, ready -> delta.mode power;
  Power-Fenster: "Karte läuft seit … · Stoppen" mit Rückfrage -> stop.
Lauf: uv run --with playwright python tests/e2e/power_button_ui.py [shot_dir]  (Exit 0 = grün)
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))

import voice_window_ui as V  # noqa: E402

ck = V.ck
RECTS = """() => Object.fromEntries(['btn-mute','btn-vh-call','btn-speaker','vhm-text','vh-voice-btn','vh-power-btn','vh-power-gear','vh-power-i']
  .map(id => [id, document.getElementById(id)]).filter(([, e]) => e && e.getBoundingClientRect().width > 0
  && getComputedStyle(e).display !== 'none').map(([id, e]) => { const r = e.getBoundingClientRect();
  return [id, [r.left, r.top, r.right, r.bottom]]; }))"""


def _hit(a, b) -> bool:
    return a[0] < b[2] and a[2] > b[0] and a[1] < b[3] and a[3] > b[1]


def run_case(br, base: str, name: str, vp: dict, shot_dir: str | None) -> None:
    print(f"[{name}]")
    ctx = br.new_context(viewport=vp, locale="de-DE", permissions=["microphone"])
    ctx.add_init_script("try { localStorage.setItem('vh-purpose-dismissed-v1', '1'); } catch (_) {}")
    page = ctx.new_page()
    errs: list[str] = []
    page.on("pageerror", lambda e: errs.append(str(e)))
    V._route(page, {"logged_in": False, "live": False, "acct": "", "puts": []})
    page.goto(base + f"/r/{V.ROOM}?go=1")
    page.wait_for_selector("#vh-join-gate", timeout=15000)
    page.click("#vh-join-gate")
    page.wait_for_function("() => window.lkRoom && window.lkRoom.state === 'connected'", timeout=10000)
    page.evaluate(V.base_t.SENT)
    page.evaluate("() => window.vhPowerOnPacket({mode:'live', power:{state:'fehler', reason:'nicht_erreichbar'}})")
    page.wait_for_timeout(1300)
    lbl = page.get_attribute("#vh-power-btn", "aria-label")
    ck(f"{name} wording", lbl == "Power nicht verfügbar", str(lbl))
    page.click("#vh-power-btn", force=True)
    page.wait_for_timeout(200)
    ck(f"{name} click on unavailable sends nothing",
       page.evaluate("window.__sent.filter(x => x.topic === 'delta.mode').length") == 0)
    ck(f"{name} gpu route 404: no booking dialog", not page.locator("#vh-pw-book").is_visible())
    r = page.evaluate(RECTS)
    pw = r["vh-power-btn"]
    others = [k for k in ("btn-mute", "btn-vh-call", "btn-speaker", "vhm-text", "vh-voice-btn") if k in r]
    ck(f"{name} no overlap", not any(_hit(r[k], r[p]) for k in others for p in ("vh-power-btn", "vh-power-gear")),
       str({k: r[k] for k in r}))
    if vp["width"] > 600:
        ck(f"{name} same row as call buttons", abs(pw[1] - r["btn-mute"][1]) <= 1 and abs(pw[3] - r["btn-mute"][3]) <= 1,
           f"{pw} {r['btn-mute']}")
        fs = page.evaluate("[getComputedStyle(document.getElementById('vh-power-btn')).fontSize,"
                           " getComputedStyle(document.querySelector('#btn-vh-call')).fontSize]")
        ck(f"{name} font like call button", fs[0] == fs[1], str(fs))
        page.hover("#vh-power-i")
        page.wait_for_timeout(200)
        ck(f"{name} i shows text", page.locator("#vh-power-tip").is_visible()
           and "gemietet" in page.text_content("#vh-power-tip"))
    else:
        ck(f"{name} compact: icon only, no i", "vh-power-i" not in r and pw[2] - pw[0] <= 40, str(pw))
        page.click("#vh-power-gear")
        page.wait_for_timeout(200)
        ck(f"{name} compact: explanation in panel", page.locator("#vh-power-panel .vh-pw-what").is_visible())
    if shot_dir:
        page.screenshot(path=str(Path(shot_dir) / f"power-btn-{name}.png"))
    page.keyboard.press("Escape")
    page.evaluate("() => window.vhPowerOnPacket({mode:'power', power:{state:'fehler', reason:'x'}})")
    page.wait_for_timeout(200)
    ck(f"{name} stuck in power: button clickable", page.get_attribute("#vh-power-btn", "aria-disabled") == "false")
    page.click("#vh-power-btn", force=True)
    page.wait_for_timeout(200)
    ck(f"{name} stuck in power: click back to live", page.get_attribute("#vh-power-btn", "aria-label") == "Power")
    ck(f"{name} no page errors", not errs, "; ".join(errs)[:300])
    ctx.close()


OFFER = {"llm": {"gpu": "A40", "usd_per_h": 0.44}, "voice": {"gpu": "A4000", "usd_per_h": 0.22},
         "total_usd_per_h": 0.66, "available": True, "price_user_per_min": 0.033}
OFFER_NEW = dict(OFFER, total_usd_per_h=0.87, price_user_per_min=0.0435)
GPU_BASE = {"state": "off", "eta_s": None, "offer": OFFER, "model": {"id": "m", "file": "f", "label": "Qwen"},
            "started_at": None, "idle_stop_min": 10, "max_h": 2, "cap_left_usd": 5, "allowed": True,
            "mine": False, "reason": ""}


def _gpu_route(page, g: dict) -> None:
    """GET/POST /api/account/power/gpu wie Remos #859. g["mode"]: ok | 401 | denied; g["conflict"]: erster start -> 409."""
    def h(route):
        req = route.request
        if g["mode"] == "401":
            return route.fulfill(status=401, body='{"detail":"login"}', content_type="application/json")
        if req.method == "POST":
            body = json.loads(req.post_data or "{}")
            g["posts"].append(body)
            if body.get("action") == "start":
                if g["conflict"]:
                    g["conflict"] = False
                    return route.fulfill(status=409, content_type="application/json",
                                         body=json.dumps({"detail": "preis_geaendert", "offer": OFFER_NEW}))
                g["view"] = dict(g["view"], state="starting", eta_s=120, mine=True, offer=OFFER_NEW,
                                 started_at="2026-11-06T13:05:00Z")
                g["polls"] = 0
            else:
                g["view"] = dict(GPU_BASE)
            return route.fulfill(status=200, body=json.dumps(g["view"]), content_type="application/json")
        v = dict(g["view"], allowed=g["mode"] != "denied")
        if v["state"] == "starting":
            g["polls"] += 1
            if g["polls"] >= 2:   # zweiter Poll: Karte bereit
                g["view"] = v = dict(v, state="ready", eta_s=0)
        return route.fulfill(status=200, body=json.dumps(v), content_type="application/json")
    page.route("**/api/account/power/gpu", h)


def _open_dlg(page, title: str) -> None:
    page.wait_for_function("t => { const d = document.getElementById('vh-pw-book');"
                           " return d && !d.hidden && document.getElementById('vh-pw-book-t').textContent === t; }",
                           arg=title, timeout=4000)


def _dlg(page) -> dict:
    return page.evaluate("""() => { const d = document.getElementById('vh-pw-book');
      if (!d || d.hidden) return { open: false };
      const q = s => d.querySelector(s), vis = e => !e.hidden && e.getBoundingClientRect().height > 0;
      const box = d.firstElementChild.getBoundingClientRect(), ok = q('#vh-pw-book-ok').getBoundingClientRect(),
            no = q('#vh-pw-book-no').getBoundingClientRect();
      return { open: true, t: q('#vh-pw-book-t').textContent, p: vis(q('#vh-pw-book-p')) ? q('#vh-pw-book-p').textContent : '',
               n: vis(q('#vh-pw-book-n')) ? q('#vh-pw-book-n').textContent : '', ok: q('#vh-pw-book-ok').textContent,
               dis: q('#vh-pw-book-ok').disabled,
               fits: box.left >= 0 && box.right <= innerWidth && box.top >= 0 && box.bottom <= innerHeight,
               sep: ok.bottom <= no.top || no.bottom <= ok.top }; }""")


def run_book(br, base: str, name: str, vp: dict, shot_dir: str | None) -> None:
    """Karte buchen bei "Power nicht verfügbar" (GPU auf Abruf, Remo #859), gemockte Route."""
    print(f"[{name} book]")
    ctx = br.new_context(viewport=vp, locale="de-DE", permissions=["microphone"])
    ctx.add_init_script("try { localStorage.setItem('vh-purpose-dismissed-v1', '1'); } catch (_) {} window.vhPowerPollMs = 300;")
    page = ctx.new_page()
    errs: list[str] = []
    page.on("pageerror", lambda e: errs.append(str(e)))
    V._route(page, {"logged_in": False, "live": False, "acct": "", "puts": []})
    g = {"mode": "401", "view": dict(GPU_BASE), "posts": [], "conflict": True, "polls": 0}
    _gpu_route(page, g)
    page.goto(base + f"/r/{V.ROOM}?go=1")
    page.wait_for_selector("#vh-join-gate", timeout=15000)
    page.click("#vh-join-gate")
    page.wait_for_function("() => window.lkRoom && window.lkRoom.state === 'connected'", timeout=10000)
    page.evaluate(V.base_t.SENT)
    page.evaluate(f"() => window.lkRoom._agentJoin('{V.WORKER}')")   # Delta im Raum, sonst geht delta.mode nirgends hin
    page.evaluate("() => window.vhPowerOnPacket({mode:'live', power:{state:'fehler', reason:'nicht_erreichbar'}})")
    page.wait_for_timeout(1300)
    modes = "window.__sent.filter(x => x.topic === 'delta.mode').map(x => x.obj.mode)"

    # Gast (401) und nicht freigegeben: kein Buchen, Klick ohne Wirkung
    page.click("#vh-power-btn", force=True)
    page.wait_for_timeout(700)
    ck(f"{name} guest 401: no booking dialog", not _dlg(page)["open"] and page.evaluate(modes) == [])
    g["mode"] = "denied"
    page.click("#vh-power-btn", force=True)
    page.wait_for_timeout(700)
    ck(f"{name} allowed=false: no booking dialog", not _dlg(page)["open"] and page.evaluate(modes) == [])

    # Preis fehlt: kein Preis-Text, Buchen aus
    g["mode"] = "ok"
    g["view"] = dict(GPU_BASE, offer=dict(OFFER, price_user_per_min=None))
    page.click("#vh-power-btn", force=True)
    _open_dlg(page, "Grafikkarte buchen?")
    d = _dlg(page)
    ck(f"{name} no price: no price line, Buchen disabled", d.get("open") and d["p"] == "" and d["dis"], str(d))
    page.click("#vh-pw-book-no")
    page.wait_for_timeout(100)
    ck(f"{name} Abbrechen closes, nothing booked", not _dlg(page)["open"] and g["posts"] == [])

    # Normalfall: Dialog mit Preis und Leerlauf-Hinweis
    g["view"] = dict(GPU_BASE)
    page.click("#vh-power-btn", force=True)
    _open_dlg(page, "Grafikkarte buchen?")
    d = _dlg(page)
    ck(f"{name} dialog: title", d.get("t") == "Grafikkarte buchen?", str(d))
    ck(f"{name} dialog: price", d.get("p") == "ca. 3,3 ct/min, solange die Karte läuft", str(d.get("p")))
    ck(f"{name} dialog: idle hint", d.get("n") == "Stoppt nach 10 Min ohne Gespräch", str(d.get("n")))
    ck(f"{name} dialog: Buchen/Abbrechen", d.get("ok") == "Buchen" and not d.get("dis"), str(d))
    ck(f"{name} dialog fits viewport, buttons apart", d.get("fits") and d.get("sep"), str(d))
    if shot_dir:
        page.screenshot(path=str(Path(shot_dir) / f"power-book-{name}.png"))

    # Buchen -> 409 neuer Preis -> erneut bestätigen
    page.click("#vh-pw-book-ok")
    _open_dlg(page, "Der Preis hat sich geändert")
    ck(f"{name} Buchen sends start with confirm", g["posts"][:1] == [{"action": "start", "confirm_usd_per_h": 0.66}],
       str(g["posts"]))
    d = _dlg(page)
    ck(f"{name} 409: dialog again with new price", d.get("open") and d["t"] == "Der Preis hat sich geändert"
       and d["p"] == "ca. 4,4 ct/min, solange die Karte läuft" and not d["dis"], str(d))
    ck(f"{name} 409: not booked silently", len(g["posts"]) == 1)
    page.click("#vh-pw-book-ok")
    page.wait_for_selector("#vh-pw-book", state="hidden", timeout=4000)
    ck(f"{name} second confirm with new price", g["posts"][1:] == [{"action": "start", "confirm_usd_per_h": 0.87}],
       str(g["posts"]))
    ck(f"{name} dialog closed after booking", not _dlg(page)["open"])

    # starting: "Power startet · ca. 2 Min.", dann ready -> normaler Power-Fluss
    lbl = page.get_attribute("#vh-power-btn", "aria-label")
    ck(f"{name} starting label with eta", lbl == "Power startet · ca. 2 Min.", str(lbl))
    r = page.evaluate(RECTS)
    others = [k for k in ("btn-mute", "btn-vh-call", "btn-speaker", "vhm-text", "vh-voice-btn") if k in r]
    ck(f"{name} starting: no overlap", not any(_hit(r[k], r[p]) for k in others for p in ("vh-power-btn", "vh-power-gear")),
       str(r))
    page.wait_for_function(f"() => {modes}.includes('power')", timeout=5000)
    ck(f"{name} ready -> send power", page.evaluate(modes) == ["power"], str(page.evaluate(modes)))

    # Power-Fenster: "Karte läuft seit … · Stoppen" -> Rückfrage -> stop
    page.evaluate("() => window.vhPowerOnPacket({mode:'power', power:{state:'bereit'}})")
    page.click("#vh-power-gear")
    page.wait_for_selector("#vh-pw-gpu:not([hidden])", timeout=3000)
    row = page.inner_text("#vh-pw-gpu")
    ck(f"{name} panel: card row", "Karte" in row and "läuft seit" in row and "Stoppen" in row, row)
    page.click("#vh-pw-gpu-stop")
    _open_dlg(page, "Karte stoppen?")
    d = _dlg(page)
    ck(f"{name} stop asks first", d.get("t") == "Karte stoppen?" and d.get("ok") == "Stoppen"
       and len(g["posts"]) == 2, str(d))
    page.click("#vh-pw-book-ok")
    page.wait_for_selector("#vh-pw-gpu", state="hidden", timeout=4000)
    ck(f"{name} stop sends stop", g["posts"][2:] == [{"action": "stop"}], str(g["posts"]))
    ck(f"{name} card row gone after stop", page.locator("#vh-pw-gpu").is_hidden())
    ck(f"{name} book: no page errors", not errs, "; ".join(errs)[:300])
    ctx.close()


def main() -> int:
    shot_dir = sys.argv[1] if len(sys.argv) > 1 else None
    if shot_dir:
        Path(shot_dir).mkdir(parents=True, exist_ok=True)
    srv, base = V._serve()
    try:
        with sync_playwright() as pw:
            br = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
            try:
                run_case(br, base, "1280", {"width": 1280, "height": 800}, shot_dir)
                run_case(br, base, "390-phone", {"width": 390, "height": 740}, shot_dir)
                run_book(br, base, "1280", {"width": 1280, "height": 800}, shot_dir)
                run_book(br, base, "390-phone", {"width": 390, "height": 740}, shot_dir)
            finally:
                br.close()
    finally:
        srv.shutdown()
    print(f"{'OK' if not V.base_t.fails else 'FAILED'}: {len(V.base_t.fails)} failed check(s)")
    return 1 if V.base_t.fails else 0


if __name__ == "__main__":
    sys.exit(main())
