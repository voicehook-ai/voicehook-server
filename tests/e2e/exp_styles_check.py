"""E2E (headless Chromium): Experimental-Ring, Check vor jedem gebündelten Deploy.

Produktentscheidung 17.10.: Statt alle zehn Minuten einzeln zu deployen, wird gesammelt und vor dem Deploy
automatisch geprüft, damit Rückschritte (Blitzen, verschwundene Satelliten, vertauschte Modi)
auffallen, bevor er sie sieht.

Geprüft (frischer Kontext, 1280x800, voice.html?exp=1):
  - jeder Experimental-Style: Satelliten sichtbar (uHaloVis = 1), Helligkeit stabil
    (uExposure schwankt über 0,6 s um weniger als 15 %, kein Blitzen), keine NaN-Werte
  - Modi unabhängig: Leuchten in Zen ändern lässt Normal unverändert; Musik-Standard hat
    Ausschlag (musicPush > 0)
  - Zen = Zeitlupe: Tempo Zen / Normal zwischen 0,05 und 0,25; Helligkeit und Größe nie auf Code-Standard zurückgefallen
  - offenes Board schaltet automatisch auf Zen
  - Vollbild-Mitschrift überlappt ein offenes Board nicht
  - Flecken/Inseln (cluster) hängen nicht am vorher besuchten Style
  - 0 Console-Errors (404 /api ausgenommen)

Lauf: python3 tests/e2e/exp_styles_check.py      (Exit 0 = grün)
Messwerte: VH_OUT=/datei.json (optional).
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
OUT = os.environ.get("VH_OUT")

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


def _serve():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


def _route(page) -> None:
    def handle(route):
        path = route.request.url.split("://", 1)[1].split("/", 1)[1]
        path = "/" + path.split("?", 1)[0]
        if path in API:
            route.fulfill(status=200, content_type="application/json", body=json.dumps(API[path]))
        else:
            route.fulfill(status=404, body="")

    page.route("**/api/**", handle)


# Im Seitenkontext: alle Messungen, Ergebnis als ein Objekt
CHECK_JS = r"""
async () => {
  const W = ms => new Promise(r => setTimeout(r, ms));
  const fr = document.getElementById('vh-exp-ring');
  const L = fr && fr.contentWindow.__lab, a = L && L.api;
  if (!a) return { fatal: 'kein Lab im iframe' };
  if (a.tierAuto) a.tierAuto(false);   // Software-GPU: Leistungs-Automatik würde mitten in der Messung abstufen
  document.body.classList.remove('vh-mode-music'); document.body.classList.add('vh-mode-speech');
  const btn = m => document.querySelector('.vh-dpx-modes button[data-m=' + m + ']');
  const on = () => [...document.querySelectorAll('.vh-dpx-modes button.on')].map(b => b.dataset.m).join();
  const rate = async () => { const t = L.U.uTime.value, w0 = performance.now(); await W(1200); return (L.U.uTime.value - t) / ((performance.now() - w0) / 1000); };
  const o = { styles: [], bad: [] };
  if (!btn('normal')) { o.bad.push('Modus-Knöpfe fehlen'); return o; }
  btn('normal').click(); await W(700);
  // 1) alle Styles
  for (const s of a.styles()) {
    const tile = document.querySelector('.vh-dpx-sw[data-exp="' + s.id + '"]');
    if (!tile) { o.bad.push('Kachel fehlt: ' + s.id); continue; }
    tile.click(); await W(350);
    const ex = [];
    for (let i = 0; i < 6; i++) { ex.push(L.U.uExposure.value); await W(100); }
    const mn = Math.min(...ex), mx = Math.max(...ex);
    const r = { id: s.id, halo: L.U.uHaloVis.value, expMin: +mn.toFixed(3), expMax: +mx.toFixed(3) };
    o.styles.push(r);
    if (r.halo !== 1) o.bad.push(s.id + ': Satelliten-Sichtbarkeit vom Style überschrieben (uHaloVis ' + (+r.halo).toFixed(2) + ' statt 1)');
    if (!(mn > 0) || !isFinite(mx)) o.bad.push(s.id + ': Helligkeit ungültig ' + mn + '…' + mx);
    else if (mx / mn > 1.15) o.bad.push(s.id + ': Helligkeit springt ' + mn.toFixed(2) + '→' + mx.toFixed(2));
  }
  // 1b) Flecken/Inseln hängen nicht am vorher besuchten Style (fire hat cluster 0)
  for (const [from, to] of [['style:fire', 'zebra'], ['style:fire', 'style:giraffe']]) {
    const f = document.querySelector('.vh-dpx-sw[data-exp="' + from + '"]'), t2 = document.querySelector('.vh-dpx-sw[data-exp="' + to + '"]');
    if (!f || !t2) continue;
    f.click(); await W(300); t2.click(); await W(300);
    if (L.P.cluster !== 1) o.bad.push(to + ' nach ' + from + ': cluster ' + L.P.cluster + ' statt 1 (Flecken zu grob)');
  }
  // 2) Modi unabhängig
  const jar = document.querySelector('.vh-dpx-sw[data-exp="p:jarvis"]'); if (jar) { jar.click(); await W(500); }
  const glow = document.querySelector('.vh-dpx-box input[data-exp=glow]');
  btn('normal').click(); await W(900); const gN = a.get('glow'), eN = a.get('exposure'), sN = a.get('size'); const rN = await rate();
  btn('zen').click(); await W(2800); const rZ = await rate(); const eZ = a.get('exposure'), sZ = a.get('size');
  // Regression #387: Zen fiel auf den Code-Standard zurück, obwohl Normal anders eingestellt ist
  if ((eZ === a.def('exposure') && eN !== eZ) || (sZ === a.def('size') && sN !== sZ)) o.bad.push('Zen fällt auf Code-Standard zurück: ' + eN + '/' + sN + ' → ' + eZ + '/' + sZ);
  glow.value = 0.3; glow.dispatchEvent(new Event('input')); await W(200);
  btn('normal').click(); await W(900); const gN2 = a.get('glow');
  btn('music').click(); await W(900); const mp = a.get('musicPush');
  btn('normal').click(); await W(900);
  o.modes = { glowNormal: gN, glowNormalAfterZen: gN2, rateNormal: +rN.toFixed(3), rateZen: +rZ.toFixed(3), musicPush: mp };
  if (gN2 !== gN) o.bad.push('Zen-Leuchten hat Normal verändert: ' + gN + '→' + gN2);
  if (!(mp > 0)) o.bad.push('Musik-Standard ohne Ausschlag (musicPush ' + mp + ')');
  const ratio = rZ / rN;
  if (!(ratio > 0.05 && ratio < 0.25)) o.bad.push('Zen-Tempo/Normal = ' + ratio.toFixed(3) + ' (erwartet 0,05–0,25)');
  // 3) offenes Board → Zen; Vollbild-Mitschrift überlappt nicht
  const b = document.getElementById('vh-opp-board');
  b.hidden = false; b.style.display = 'block'; await W(900);
  o.boardMode = on();
  if (o.boardMode !== 'zen') o.bad.push('Board offen, Modus ' + o.boardMode + ' statt zen');
  document.body.classList.add('vh-transcript-expanded'); await W(700);
  const br = b.getBoundingClientRect(), wr = document.getElementById('vh-transcript-wrap').getBoundingClientRect();
  if (wr.right > br.left && wr.left < br.right) o.bad.push('Vollbild-Mitschrift überlappt das Board');
  document.body.classList.remove('vh-transcript-expanded'); b.hidden = true; b.style.display = ''; await W(700);
  return o;
}
"""


def main() -> int:
    srv, base = _serve()
    errs: list[str] = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            args=[
                "--autoplay-policy=no-user-gesture-required",
                "--use-gl=angle",
                "--use-angle=swiftshader",
                "--enable-unsafe-swiftshader",
            ]
        )
        ctx = browser.new_context(locale="de-DE", viewport={"width": 1280, "height": 800})
        page = ctx.new_page()
        page.on("console", lambda m: errs.append(m.text) if m.type == "error" and "404" not in m.text else None)
        page.on("pageerror", lambda e: errs.append(str(e)))
        _route(page)
        page.goto(f"{base}/voice.html?exp=1", wait_until="load")
        page.wait_for_function(
            "() => { const f = document.getElementById('vh-exp-ring'); return !!(f && f.contentWindow.__lab && document.querySelector('.vh-dpx-modes')); }",
            timeout=30000,
        )
        time.sleep(1.5)
        o = page.evaluate(CHECK_JS)
        browser.close()
    srv.shutdown()
    o["console_errors"] = errs
    if errs:
        o.setdefault("bad", []).append(f"Console-Errors: {errs[:5]}")
    if o.get("fatal"):
        o.setdefault("bad", []).append(o["fatal"])
    if OUT:
        Path(OUT).write_text(json.dumps(o, indent=2, ensure_ascii=False))
    n = len(o.get("styles", []))
    print(f"Styles geprüft: {n} · Modi: {o.get('modes')} · Board: {o.get('boardMode')}")
    if o.get("bad"):
        print("ROT:")
        for b in o["bad"]:
            print("  -", b)
        return 1
    print("GRÜN")
    return 0


if __name__ == "__main__":
    sys.exit(main())
