"""E2E (headless Chromium): Ring rendert nur, wenn er sichtbar ist (Stromsparmodus).

Produktentscheidung 04.10.: Ring nicht rendern, wenn (1) Seite/Tab unsichtbar, (2) Ring ganz
verdeckt (deckendes Overlay) oder außerhalb des Viewports. Audio läuft weiter.

Je Viewport (390 px Handy-Emulation, 1280 px Desktop) wird gezählt, wie viele Bilder
der Render-Loop zeichnet (window.vhRingPerf.n, gibt es auch auf main):
  visible      Ring frei                         -> Bilder > 0
  zoom_max     maximal reingezoomt (Ring > Viewport) -> Bilder > 0 (06.10.: fror ein)
  zoom_max_overlay  dazu Aufladen-Overlay offen   -> 0 Bilder
  design       Design-Panel offen (Ring sichtbar)-> Bilder > 0 (kein Fehlalarm)
  expanded     Transkript-Vollbild (nur Desktop)  -> 0 Bilder
  overlay      Aufladen-Overlay (#vh-tuo) offen   -> 0 Bilder, danach sofort weiter
  hidden       visibilityState=hidden (CDP)       -> 0 Bilder
Dazu CPU (CDP Performance.getMetrics TaskDuration) im Overlay-Zustand und ein
laufendes MediaStream-<audio>, dessen currentTime weiterlaufen muss. 0 Console-Errors.

Lauf: python3 tests/e2e/ring_visibility.py            (Exit 0 = grün)
      VH_WEB=/pfad/zu/main/web VH_EXPECT=main python3 tests/e2e/ring_visibility.py
      (Positivkontrolle: main rendert unter dem Overlay weiter)
Screenshots: VH_SHOTS=/verzeichnis (optional).
"""

from __future__ import annotations

import http.server
import json
import os
import sys
import threading
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

WEB = Path(os.environ.get("VH_WEB") or Path(__file__).resolve().parents[2] / "web")
EXPECT_MAIN = os.environ.get("VH_EXPECT") == "main"
SHOTS = os.environ.get("VH_SHOTS")
WINDOW_S = 1.5

API = {
    "/api/me": {"free": {"eur_left": 0.67, "eur_per_day": 0.3}, "balance_eur": None, "email_masked": None},
    "/api/free/remaining": {"enabled": True, "eur_left": 0.67, "eur_per_day": 0.3},
    "/api/live/status": {"available": False},
    "/api/billing/config": {"normal": 1.0, "live": 2.0},
}


class _H(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *a, **k):
        super().__init__(*a, directory=str(WEB), **k)

    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path.split("?")[0] == "/":
            self.path = "/voice.html"
        elif self.path.split("?")[0] == "/aufladen":  # Caddy-Rewrite (Overlay-iframe)
            self.path = "/aufladen.html"
        return super().do_GET()


def _serve():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


def _route(page) -> None:
    def api(route):
        path = "/" + route.request.url.split("://", 1)[1].split("/", 1)[1].split("?")[0]
        body = API.get(path)
        if body is None:
            return route.fulfill(status=404, body="{}", content_type="application/json")
        return route.fulfill(status=200, body=json.dumps(body), content_type="application/json")
    page.route("**/api/**", api)


AUDIO_PROBE = """() => {
  const ac = new AudioContext();
  const osc = ac.createOscillator(); const dst = ac.createMediaStreamDestination();
  osc.connect(dst); osc.start();
  const a = document.createElement('audio'); a.id = 'probe-audio'; a.autoplay = true;
  a.srcObject = dst.stream; a.style.display = 'none'; document.body.appendChild(a);
  return a.play().then(() => true);
}"""

SET_HIDDEN = """(h) => {
  Object.defineProperty(document, 'hidden', { configurable: true, get: () => h });
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => h ? 'hidden' : 'visible' });
  document.dispatchEvent(new Event('visibilitychange'));
}"""


def _frames(page, secs: float = WINDOW_S) -> int:
    n0 = page.evaluate("() => window.vhRingPerf.n")
    time.sleep(secs)
    return page.evaluate("() => window.vhRingPerf.n") - n0


def _task_ms(cdp, secs: float = 3.0) -> float:
    def td():
        return {m["name"]: m["value"] for m in cdp.send("Performance.getMetrics")["metrics"]}["TaskDuration"]
    t0 = td()
    time.sleep(secs)
    return (td() - t0) * 1000.0


def _audio_t(page) -> float:
    return page.evaluate("() => { const a = document.getElementById('probe-audio'); return a.paused ? -1 : a.currentTime; }")


def _shot(page, name: str) -> None:
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(SHOTS) / f"{name}.png"))


def run_viewport(browser, base: str, label: str, ctx_args: dict) -> dict:
    ctx = browser.new_context(locale="de-DE", **ctx_args)
    # Bestandsnutzer: frische Browser bekommen seit 17.10. Inhabers Design inkl. Exp-Ring (Lab-iframe,
    # Haupt-Canvas steht). Dieser Test misst den klassischen Ring -> Look-Marke vorab setzen.
    ctx.add_init_script("try { if (!localStorage.getItem('vh-look-v1')) localStorage.setItem('vh-look-v1', '8'); } catch (e) {}")
    page = ctx.new_page()
    errors: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    _route(page)
    cdp = ctx.new_cdp_session(page)
    cdp.send("Performance.enable")
    page.goto(base + "/")
    page.wait_for_function("() => window.vhRingPerf && window.vhRingPerf.n > 10", timeout=20000)
    time.sleep(1.0)
    page.evaluate(AUDIO_PROBE)
    out: dict = {"label": label, "phone": page.evaluate("() => !!window.vhPhone")}

    out["visible"] = _frames(page)
    out["cpu_visible_ms_3s"] = round(_task_ms(cdp), 1)
    _shot(page, f"{label}-visible")

    # Design-Panel offen: Ring bleibt (verkleinert) sichtbar -> darf NICHT pausieren
    page.evaluate("() => { const p = document.getElementById('vh-design-panel'); if (p) p.hidden = false; }")
    time.sleep(0.5)
    out["design"] = _frames(page)
    _shot(page, f"{label}-design")
    page.evaluate("() => { const p = document.getElementById('vh-design-panel'); if (p) p.hidden = true; }")
    time.sleep(0.5)

    # Maximal reingezoomt (06.10.): Ring größer als der Viewport, alle 8 Ringpunkte draußen.
    # Ring füllt den Schirm -> sichtbar, muss weiterrendern; Overlay drüber -> 0.
    vw = page.viewport_size
    page.mouse.move(vw["width"] / 2, vw["height"] / 2)
    for _ in range(40):   # Mausrad wie der Nutzer, bis zum Anschlag (VH_ZOOM_MAX)
        page.mouse.wheel(0, -120)
    time.sleep(3.0)   # Zoom gleitet hin
    out["zoom_max"] = _frames(page)
    out["zoom_ring_px"] = page.evaluate("() => { const r = window.vhRingScreen(); return [Math.round(r.right - r.left), Math.round(r.bottom - r.top)]; }")
    _shot(page, f"{label}-zoom-max")
    page.evaluate("""() => { const o = document.getElementById('vh-tuo');
        document.getElementById('vh-tuo-frame').src = '/aufladen?embed=1';
        o.hidden = false; void o.offsetWidth; o.classList.add('on'); }""")
    page.frame_locator('#vh-tuo-frame').locator('body.embed').wait_for(timeout=5000)
    time.sleep(0.5)
    out["zoom_max_overlay"] = _frames(page)
    page.evaluate("""() => { const o = document.getElementById('vh-tuo'); o.classList.remove('on'); o.hidden = true;
        document.getElementById('vh-tuo-frame').src = 'about:blank'; }""")
    for _ in range(40):   # wieder raus (Anschlag VH_ZOOM_MIN, Ring klein, ganz sichtbar)
        page.mouse.wheel(0, 120)
    time.sleep(3.0)

    # Transkript-Vollbild (Desktop; das Handy kennt keinen Vollbild-Zustand)
    if not out["phone"]:
        page.evaluate("() => window.vhTranscriptSet('expanded')")
        time.sleep(0.4)
        out["expanded"] = _frames(page)
        _shot(page, f"{label}-expanded")
        page.evaluate("() => window.vhTranscriptSet('bottom')")
        time.sleep(0.5)

    # Deckendes Overlay: Aufladen (#vh-tuo mit /aufladen?embed=1 im iframe, wie vhTopupOpen)
    a0 = _audio_t(page)
    page.evaluate("""() => { const o = document.getElementById('vh-tuo');
        document.getElementById('vh-tuo-frame').src = '/aufladen?embed=1';
        o.hidden = false; void o.offsetWidth; o.classList.add('on'); }""")
    page.frame_locator('#vh-tuo-frame').locator('body.embed').wait_for(timeout=5000)
    time.sleep(0.5)
    out["overlay"] = _frames(page)
    out["cpu_overlay_ms_3s"] = round(_task_ms(cdp), 1)
    a1 = _audio_t(page)
    out["audio_overlay_s"] = round(a1 - a0, 2) if a0 >= 0 and a1 >= 0 else -1
    _shot(page, f"{label}-overlay")
    # Schließen wie vhTopupClose; Zeit bis zum ersten neuen Bild im Browser gemessen
    out["resume_ms"] = page.evaluate("""() => new Promise(res => {
        const o = document.getElementById('vh-tuo'); const n0 = window.vhRingPerf.n, t0 = performance.now();
        o.classList.remove('on'); o.hidden = true; document.getElementById('vh-tuo-frame').src = 'about:blank';
        const iv = setInterval(() => { if (window.vhRingPerf.n > n0) { clearInterval(iv); res(Math.round(performance.now() - t0)); } }, 5);
        setTimeout(() => { clearInterval(iv); res(-1); }, 3000); })""")
    out["after_overlay"] = _frames(page, 1.0)

    # Seite unsichtbar (visibilitychange mit hidden=true)
    a0 = _audio_t(page)
    page.evaluate(SET_HIDDEN, True)
    time.sleep(0.3)
    out["hidden"] = _frames(page)
    out["cpu_hidden_ms_3s"] = round(_task_ms(cdp), 1)
    a1 = _audio_t(page)
    out["audio_hidden_s"] = round(a1 - a0, 2) if a0 >= 0 and a1 >= 0 else -1
    page.evaluate(SET_HIDDEN, False)
    out["after_hidden"] = _frames(page, 1.0)
    _shot(page, f"{label}-after")

    out["console_errors"] = errors
    ctx.close()
    return out


def check(o: dict) -> list[str]:
    bad = []
    if o["visible"] <= 10:
        bad.append(f"visible: nur {o['visible']} Bilder")
    if o["design"] <= 10:
        bad.append(f"design: Ring sichtbar, aber nur {o['design']} Bilder (Fehlalarm)")
    if o["zoom_max"] <= 10:
        bad.append(f"zoom_max: Ring füllt den Schirm, aber nur {o['zoom_max']} Bilder (eingefroren)")
    if not EXPECT_MAIN and o["zoom_max_overlay"] != 0:
        bad.append(f"zoom_max_overlay: {o['zoom_max_overlay']} Bilder")
    if "expanded" in o and o["expanded"] != 0:
        bad.append(f"expanded: {o['expanded']} Bilder")
    if EXPECT_MAIN:
        if o["overlay"] <= 10:
            bad.append(f"Positivkontrolle: main sollte unter dem Overlay weiterrendern, {o['overlay']} Bilder")
    elif o["overlay"] != 0:
        bad.append(f"overlay: {o['overlay']} Bilder")
    if o["hidden"] != 0:
        bad.append(f"hidden: {o['hidden']} Bilder")
    # Wiederanlauf = der Loop zeichnet wieder (nicht: volle Bildrate in der ersten Sekunde).
    # Seit der pulsierenden Pill "+" (6b37d65, Desktop ohne Agent) zeichnet headless SwiftShader
    # bei 1280 nach dem Sichtbarwerden ~2 s lang nur ~11 Bilder/s, dann wieder ~23 (ohne Puls ~40).
    if o["after_overlay"] <= 4 or o["after_hidden"] <= 4:
        bad.append("kein Wiederanlauf")
    if o["audio_overlay_s"] < 1.0 or o["audio_hidden_s"] < 1.0:
        bad.append(f"Audio stand: overlay {o['audio_overlay_s']}s, hidden {o['audio_hidden_s']}s")
    if o["console_errors"]:
        bad.append(f"Console-Errors: {o['console_errors']}")
    return bad


def run() -> int:
    srv, base = _serve()
    ok = True
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--autoplay-policy=no-user-gesture-required", "--use-gl=angle",
                                           "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        vps = [
            ("390-mobile", {"viewport": {"width": 390, "height": 844}, "device_scale_factor": 3,
                            "is_mobile": True, "has_touch": True,
                            "screen": {"width": 390, "height": 844}}),
            ("1280-desktop", {"viewport": {"width": 1280, "height": 800}}),
        ]
        for label, args in vps:
            o = run_viewport(browser, base, label, args)
            bad = check(o)
            ok = ok and not bad
            print(("PASS " if not bad else "FAIL ") + json.dumps(o, ensure_ascii=False))
            for b in bad:
                print("   - " + b)
        browser.close()
    srv.shutdown()
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(run())
