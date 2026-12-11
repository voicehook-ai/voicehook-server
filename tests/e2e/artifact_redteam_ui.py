"""E2E Red-Team der Artefakt-Karten (Produktentscheidung 22.10.2026, Karte 188): böse MD, CSV, PDF im echten Call.

Gemockter Raum wie tests/e2e/artifact_cards.py: lokaler livekit-server, echter API-Server
(REST-Bridge und /mcp), echter livekit-client im Browser, Worker-Ersatz (show_cards.Worker),
pdf.js aus web/vendor. Nichts gegen die Live-Seite. Böse Dateien aus
apps/agent/tests/fixtures/artifact_redteam/.

Je Breite (VH_SIZES, Standard 1280,390), nacheinander, ein Browser:
  md     xss_mix.md: kein Skript läuft (kein Dialog, keine __PWN-Globals), nur erlaubte Tags,
         jeder Link http(s)/mailto, kein javascript:-Link; ReDoS-Markdown (200 KB '[' und ')')
         blockiert die Seite nicht (Hauptthread antwortet in < 2 s)
  csv    formula_injection.csv: Anzeige zeigt das Original als Text, Download (Knopf, ?dl=1)
         enthält keine Zelle mehr, die mit = + - @ Tab CR beginnt
  pdf    js_openaction.pdf: gerendert im Canvas, kein Skript, kein embed/object/iframe im DOM,
         die Datei-URL selbst kommt nur als Anhang (nie Inline-PDF im Browser-Viewer);
         giant_page.pdf: Canvas je Kante <= 4096; polyglot_ws_html.pdf: Server lehnt ab
  errors 0 Console-Errors
Screenshots nach argv[1]: <w>_rt_md.png, <w>_rt_csv.png, <w>_rt_pdf.png.
"""

from __future__ import annotations

import base64
import contextlib
import csv
import io
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import show_cards as sc  # noqa: E402  (Server-Umgebung, LiveKit, API-Server, Worker)

ce, mo = sc.ce, sc.mo
from playwright.sync_api import sync_playwright  # noqa: E402

FIX = Path(__file__).resolve().parents[2] / "apps" / "agent" / "tests" / "fixtures" / "artifact_redteam"
SHOTS = sys.argv[1] if len(sys.argv) > 1 else None
FAIL: list[str] = []
SIZES = [s for s in ((1280, 800), (390, 844)) if str(s[0]) in os.environ.get("VH_SIZES", "1280,390").split(",")]
DANGER = ("=", "+", "-", "@", "\t", "\r")


def check(ok: bool, what: str) -> None:
    print(("ok   " if ok else "FAIL ") + what, flush=True)
    if not ok:
        FAIL.append(what)


def b64(b: bytes) -> str:
    return base64.b64encode(b).decode()


def wait(page, js: str, timeout: int = 15000) -> bool:
    return sc.wait(page, js, timeout)


def open_card(page, kind: str, title: str) -> None:
    page.evaluate("() => window.vhCardsOpen(true)")
    wait(page, "() => !document.getElementById('vh-cards').hidden")
    sel = f"#vh-cards .vh-card-row[data-kind={kind}]"
    wait(page, f"() => [...document.querySelectorAll('{sel}')].some(r => r.textContent.includes('{title}'))", 40000)
    page.evaluate(f"() => [...document.querySelectorAll('{sel}')].find(r => r.textContent.includes('{title}')).click()")
    wait(page, f"() => (document.querySelector('#vh-cards .vh-card-big') || {{dataset: {{}}}}).dataset.kind === '{kind}'")


def shot(page, name: str) -> None:
    if SHOTS:
        time.sleep(0.3)
        page.screenshot(path=os.path.join(SHOTS, name))


PWN = """() => Object.keys(window).filter(k => /^__PWN|^__mdxss/.test(k))"""
FOREIGN = """() => { const ok = new Set(['P','H1','H2','H3','H4','STRONG','EM','CODE','PRE','A','UL','OL','LI','BLOCKQUOTE',
    'TABLE','TBODY','THEAD','TR','TH','TD','HR','DIV']);
  const box = document.querySelector('#vh-cards .vh-card-md'); if (!box) return ['no-box'];
  const bad = [...box.querySelectorAll('*')].filter(e => !ok.has(e.tagName)).map(e => e.tagName);
  const attrs = [...box.querySelectorAll('*')].flatMap(e => [...e.attributes].map(a => a.name)).filter(n => /^on/i.test(n) || n === 'style' || n === 'src');
  const links = [...box.querySelectorAll('a')].map(a => a.getAttribute('href'));
  return { bad, attrs, links, text: box.textContent }; }"""


def defused(text: str, sep: str) -> list[str]:
    bad = []
    for row in csv.reader(io.StringIO(text, newline=""), delimiter=sep):
        for cell in row:
            s = cell.lstrip("﻿ \"")
            if s[:1] in DANGER and not s.strip().lstrip("+-").replace(",", "").replace(".", "").isdigit():
                bad.append(cell)
    return bad


def run_case(browser, base, api, lk_url, w: int, h: int) -> None:
    tag = f"{w}"
    ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": w, "height": h},
                              device_scale_factor=1, accept_downloads=True)
    ctx.add_init_script("try { localStorage.setItem('vh-theme-v1', 'dark'); } catch (e) {}")
    page = ctx.new_page()
    page.set_default_timeout(60000)   # devbox ist oft ausgelastet: großzügige Fristen, Prüfungen bleiben streng
    errors: list[str] = []
    dialogs: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("dialog", lambda d: (dialogs.append(d.message), d.dismiss()))
    mo._route(page, lk_url)
    page.route("**/api/version", lambda r: r.fulfill(status=200, content_type="application/json", body="{}"))
    # Statik-Server ohne API: eigene Stimmen leer wie ein Server ohne Env (sonst 404 in der Konsole)
    page.route("**/api/voice/experimental", lambda r: r.fulfill(status=200, content_type="application/json", body='{"voices": []}'))

    def card_route(r):
        resp = r.fetch(url=api + "/api/card/" + r.request.url.split("/api/card/", 1)[1])
        r.fulfill(response=resp)
    page.route("**/api/card/**", card_route)
    agents = sc.Show(api)
    try:
        page.goto(base + f"/r/{mo.ROOM}?go=1")
        page.wait_for_selector("#vh-join-gate", timeout=60000)
        page.click("#vh-join-gate")
        mo._wait(page, "() => window.lkRoom && window.lkRoom.state === 'connected'", 120000)
        agents.join_two()
        time.sleep(1.0)
        # 1) Markdown: XSS-Mix
        agents.show(kind="md", title="RT XSS", data=b64((FIX / "xss_mix.md").read_bytes()), name="xss.md")
        open_card(page, "md", "RT XSS")
        wait(page, "() => !!document.querySelector('#vh-cards .vh-card-md p, #vh-cards .vh-card-md h1')")
        page.wait_for_timeout(800)
        st = page.evaluate(FOREIGN)
        check(st["bad"] == [] and st["attrs"] == [], f"{tag} MD: nur erlaubte Tags, keine on*/src/style-Attribute ({st['bad'][:5]}, {st['attrs'][:5]})")
        check(all(str(x).lower().startswith(("http:", "https:", "mailto:")) for x in st["links"]) and st["links"],
              f"{tag} MD: Links nur http(s)/mailto ({len(st['links'])} Links)")
        check("<script>alert(1)</script>" in st["text"], f"{tag} MD: raw HTML bleibt sichtbarer Text")
        check(not page.evaluate(PWN) and not dialogs, f"{tag} MD: kein Skript lief (Dialoge {dialogs[:2]})")
        shot(page, f"{tag}_rt_md.png")
        page.click("#vh-cards .vh-card-back")
        # 1b) ReDoS-Markdown: Seite bleibt bedienbar
        redos = ("x[" * 100000 + "\n\nhttp://a" + ")" * 100000 + "\n\n" + "|a" * 100000 + "|\n|" + "---|" * 100000 + "\n").encode()
        agents.show(kind="md", title="RT ReDoS", data=b64(redos), name="redos.md")
        open_card(page, "md", "RT ReDoS")
        t0 = time.monotonic()
        ok = wait(page, "() => !!document.querySelector('#vh-cards .vh-card-md p')", 20000)
        t1 = time.monotonic()
        page.evaluate("() => 1")
        lag = time.monotonic() - t1
        n = page.evaluate("() => document.querySelectorAll('#vh-cards .vh-card-md *').length")
        check(ok and lag < 2.0 and n <= 6000, f"{tag} MD-ReDoS: gerendert in {t1 - t0:.1f} s, Seite antwortet ({lag:.2f} s), {n} Elemente")
        page.click("#vh-cards .vh-card-back")
        # 2) CSV mit Formeln
        evil_csv = (FIX / "formula_injection.csv").read_bytes()
        agents.show_mcp(kind="csv", title="RT Formeln", data=b64(evil_csv), name="leads.csv")
        open_card(page, "csv", "RT Formeln")
        wait(page, "() => document.querySelectorAll('#vh-cards .vh-card-tbl tbody tr').length > 0")
        cells = page.evaluate("() => [...document.querySelectorAll('#vh-cards .vh-card-tbl td')].map(e => e.textContent)")
        check(any(c.startswith("=HYPERLINK(") for c in cells), f"{tag} CSV-Anzeige zeigt das Original als Text")
        got = page.evaluate("""async () => { const a = document.querySelector('#vh-cards .vh-card-dl');
          const r = await fetch(a.getAttribute('href')); return { cd: r.headers.get('content-disposition') || '',
          ct: r.headers.get('content-type') || '', text: await r.text() }; }""")
        bad = defused(got["text"], ";")
        check(got["cd"].startswith("attachment;") and got["ct"].startswith("text/csv") and not bad,
              f"{tag} CSV-Download ohne Formel am Zellanfang ({bad[:3]})")
        check(not page.evaluate(PWN) and not dialogs, f"{tag} CSV: kein Skript lief")
        shot(page, f"{tag}_rt_csv.png")
        page.click("#vh-cards .vh-card-back")
        # 3) PDF mit OpenAction/Launch/XFA/javascript:-Link
        r = agents.show(kind="pdf", title="RT PDF", data=b64((FIX / "js_openaction.pdf").read_bytes()), name="aktion.pdf")
        open_card(page, "pdf", "RT PDF")
        ok = wait(page, "() => { const b = document.querySelector('#vh-cards .vh-card-pdf'); return b && b.dataset.rendered === '1'; }", 30000)
        page.wait_for_timeout(1000)
        dom = page.evaluate("""() => ({ emb: [...document.querySelectorAll('#vh-cards embed, #vh-cards object, #vh-cards iframe, #vh-lb embed, #vh-lb object, #vh-lb iframe')].length
            + [...document.querySelectorAll('embed, object, iframe')].filter(e => /\\/api\\/card\\//.test(e.getAttribute('src') || e.getAttribute('data') || '')).length,
          links: [...document.querySelectorAll('#vh-cards a')].map(a => a.getAttribute('href')).filter(h => /^javascript:/i.test(h || '')) })""")
        check(ok, f"{tag} PDF im Canvas gerendert (pdf.js)")
        check(dom["emb"] == 0 and not dom["links"], f"{tag} PDF: kein embed/object/iframe für Karten-Dateien, kein javascript:-Link ({dom})")
        check(not page.evaluate(PWN) and not dialogs, f"{tag} PDF: kein Skript lief (OpenAction, XFA, Widget)")
        hd = page.evaluate("""async () => { const a = document.querySelector('#vh-cards .vh-card-dl');
          const u = a.getAttribute('href').replace('&dl=1', ''); const r = await fetch(u);
          return { cd: r.headers.get('content-disposition') || '', ct: r.headers.get('content-type') || '' }; }""")
        check(hd["cd"].startswith("attachment;") and hd["ct"] == "application/pdf", f"{tag} PDF-URL nie inline ({hd['cd'][:30]})")
        shot(page, f"{tag}_rt_pdf.png")
        page.click("#vh-cards .vh-card-back")
        agents.show(kind="pdf", title="RT Riese", data=b64((FIX / "giant_page.pdf").read_bytes()), name="riese.pdf")
        open_card(page, "pdf", "RT Riese")
        wait(page, "() => { const b = document.querySelector('#vh-cards .vh-card-pdf'); return b && (b.dataset.rendered === '1' || !!b.querySelector('canvas')); }", 30000)
        page.wait_for_timeout(800)
        cv = page.evaluate("() => { const c = document.querySelector('#vh-cards .vh-card-pdf canvas'); return c ? [c.width, c.height] : [0, 0]; }")
        check(0 < cv[0] <= 4096 and 0 < cv[1] <= 4096, f"{tag} Riesenseite: Canvas gedeckelt {cv}")
        page.click("#vh-cards .vh-card-back")
        try:
            agents.show(kind="pdf", title="RT Polyglot", data=b64((FIX / "polyglot_ws_html.pdf").read_bytes()), name="p.pdf")
            check(False, f"{tag} Polyglot-PDF abgelehnt")
        except RuntimeError as e:
            check(" 422 " in str(e), f"{tag} Polyglot-PDF abgelehnt (422)")
        time.sleep(0.5)
        errs = [e for e in errors if "standardFontDataUrl" not in e]
        check(not errs, f"{tag} 0 Console-Errors {errs[:3]}")
        _ = r
    finally:
        agents.leave_all()
        ctx.close()
        time.sleep(1.0)


def main() -> int:
    proc, lk_url, _tmp = mo._start_lk()
    os.environ["LIVEKIT_URL"] = lk_url
    api_srv, api = ce._api_server()
    web, base = mo._serve(lk_url)
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
            for w, h in SIZES:   # nacheinander, ein Browser
                worker = sc.Worker(lk_url)
                worker.run(worker.join_all())
                try:
                    run_case(browser, base, api, lk_url, w, h)
                finally:
                    with contextlib.suppress(Exception):
                        worker.run(worker.close())
                    time.sleep(0.5)
            browser.close()
    finally:
        web.shutdown()
        api_srv.should_exit = True
        proc.terminate()
    print("GRÜN" if not FAIL else f"ROT: {len(FAIL)} Fehler", flush=True)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
