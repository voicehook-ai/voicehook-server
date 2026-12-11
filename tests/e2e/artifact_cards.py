"""E2E Artefakt-Karten (Produktentscheidung 22.10.2026): PDF, CSV, Markdown im Call, Board-Anhänge, Bild nach
Reload und nach Neustart von voicehook-http. Echter lokaler livekit-server, echter API-Server
(REST-Bridge und /mcp), echter livekit-client im Browser, Worker-Ersatz mit dem echten BoardCache
(show_cards.Worker), pdf.js aus web/vendor (kein CDN).

Je Breite 1280 und 390 (dunkel):
  pdf      3-seitiges PDF (REST show kind pdf): Vorschau Seite 1 gerendert, Weiter/Zurück blättern,
           "Seite n von 3", Download-Knopf liefert die Datei als Anhang mit Dateinamen
  csv      CSV (MCP show kind csv): Tabelle mit Kopfzeile, höchstens 20 Zeilen, Hinweis "20 von 45"
  md       Markdown mit <script> und javascript:-Link: als Text, nichts ausgeführt, Überschrift/Liste gerendert
  server   Karte vom Server selbst (LiveKit SendData, via server, wie Helfer im CLI-Raum): erscheint,
           Laden der Datei zählt als Bestätigung (cards.FETCHES)
  board    Board mit attach + erwähntem Pfad ~/shots/<name>.pdf: Datei-Knopf und Textlink öffnen die Karte
  reload   Bild-Karte: nach Reload und nach "Neustart" (neuer Speicher, Datei von Platte) weiter sichtbar
  errors   0 Console-Errors
Screenshots nach argv[1]: <w>_pdf.png, <w>_csv.png, <w>_md.png, <w>_board.png.
"""

from __future__ import annotations

import base64
import contextlib
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import show_cards as sc  # noqa: E402  (Server-Umgebung, LiveKit, API-Server, Worker)

ce, mo = sc.ce, sc.mo
from playwright.sync_api import sync_playwright  # noqa: E402

from agent import bridge_routes, cards  # noqa: E402

SHOTS = sys.argv[1] if len(sys.argv) > 1 else None
FAIL: list[str] = []
SIZES = [s for s in ((1280, 800), (390, 844)) if str(s[0]) in os.environ.get("VH_SIZES", "1280,390").split(",")]
PNG_SVG = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 400 240"><rect width="400" height="240" fill="#0b2a3a"/>'
           '<circle cx="200" cy="120" r="80" fill="none" stroke="#3fd1c5" stroke-width="8"/></svg>')


def check(ok: bool, what: str) -> None:
    print(("ok   " if ok else "FAIL ") + what, flush=True)
    if not ok:
        FAIL.append(what)


def pdf3() -> bytes:
    """Gültiges 3-Seiten-PDF (je Seite Fläche, Rahmen und Text), mit korrekter xref."""
    colors = ["0.12 0.55 0.6", "0.85 0.45 0.2", "0.35 0.3 0.75"]
    objs = ["<< /Type /Catalog /Pages 2 0 R >>",
            "<< /Type /Pages /Kids [3 0 R 5 0 R 7 0 R] /Count 3 >>"]
    for i in range(3):
        stream = (f"{colors[i]} rg 40 300 515 420 re f 0 0 0 RG 4 w 40 300 515 420 re S "
                  f"BT /F1 48 Tf 70 200 Td (Seite {i + 1} von 3) Tj ET").encode()
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents {len(objs) + 2} 0 R "
                    f"/Resources << /Font << /F1 9 0 R >> >> >>")
        objs.append(f"<< /Length {len(stream)} >>\nstream\n{stream.decode()}\nendstream")
    objs.append("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    out = bytearray(b"%PDF-1.4\n")
    offs = []
    for n, o in enumerate(objs, 1):
        offs.append(len(out))
        out += f"{n} 0 obj\n{o}\nendobj\n".encode()
    x = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    for o in offs:
        out += f"{o:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{x}\n%%EOF\n".encode()
    return bytes(out)


PDF = pdf3()
CSV = ("Firma;Ort;Leads;Antworten\n" + "".join(f"Firma {i};Köln;{10 + i};{i % 4}\n" for i in range(45))).encode()
MD = ("# Wochenbericht\n\nErgebnis: **42** neue Leads, *drei* Termine.\n\n"
      "<script>window.__mdxss=1</script>\n\n<img src=x onerror=\"window.__mdxss=2\">\n\n"
      "- Punkt eins\n- Punkt zwei mit `code`\n\n[böse](javascript:window.__mdxss=3) und [gut](https://voicehook.ai)\n\n"
      "| A | B |\n|---|---|\n| 1 | 2 |\n").encode()


def b64(b: bytes) -> str:
    return base64.b64encode(b).decode()


STATE = """() => { const q = (s) => document.querySelector(s);
  const box = q('#vh-cards .vh-card-pdf');
  return { kind: (q('#vh-cards .vh-card-big') || {dataset: {}}).dataset.kind || null,
    page: box ? box.dataset.page : null, pages: box ? box.dataset.pages : null, rendered: box ? box.dataset.rendered : null,
    pg: (q('#vh-cards .vh-card-pg') || {}).textContent || '', canvasW: (q('#vh-cards .vh-card-pdf canvas') || {}).width || 0,
    dl: (q('#vh-cards .vh-card-dl') || {}).href || '', dlName: q('#vh-cards .vh-card-dl') ? q('#vh-cards .vh-card-dl').getAttribute('download') : null,
    th: [...document.querySelectorAll('#vh-cards .vh-card-tbl th')].map(e => e.textContent),
    rows: document.querySelectorAll('#vh-cards .vh-card-tbl tbody tr').length,
    note: (q('#vh-cards .vh-card-note') || {}).textContent || '',
    mdH: (q('#vh-cards .vh-card-md h1') || {}).textContent || '', mdLi: document.querySelectorAll('#vh-cards .vh-card-md li').length,
    mdText: (q('#vh-cards .vh-card-md') || {}).textContent || '',
    mdBad: document.querySelectorAll('#vh-cards .vh-card-md script, #vh-cards .vh-card-md img, #vh-cards .vh-card-md a[href^="javascript"]').length,
    mdGood: document.querySelectorAll('#vh-cards .vh-card-md a[href^="https://voicehook.ai"]').length,
    xss: window.__mdxss || 0, sw: document.documentElement.scrollWidth, vw: innerWidth }; }"""


def wait(page, js: str, timeout: int = 15000) -> bool:
    return sc.wait(page, js, timeout)


def open_card(page, kind: str) -> None:
    page.evaluate("() => window.vhCardsOpen(true)")
    wait(page, "() => !document.getElementById('vh-cards').hidden")
    wait(page, f"() => !!document.querySelector('#vh-cards .vh-card-row[data-kind={kind}]')", 40000)
    page.evaluate(f"() => document.querySelector('#vh-cards .vh-card-row[data-kind={kind}]').click()")
    wait(page, f"() => (document.querySelector('#vh-cards .vh-card-big') || {{dataset: {{}}}}).dataset.kind === '{kind}'")


def shot(page, name: str) -> None:
    if SHOTS:
        time.sleep(0.3)
        page.screenshot(path=os.path.join(SHOTS, name))


def run_case(browser, base, api, lk_url, w: int, h: int, report: dict) -> None:
    tag = f"{w}"
    ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": w, "height": h},
                              device_scale_factor=1, accept_downloads=True)
    ctx.add_init_script("try { localStorage.setItem('vh-theme-v1', 'dark'); } catch (e) {}")
    page = ctx.new_page()
    errors: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    mo._route(page, lk_url)
    page.route("**/api/version", lambda r: r.fulfill(status=200, content_type="application/json", body="{}"))

    def card_route(r):
        resp = r.fetch(url=api + "/api/card/" + r.request.url.split("/api/card/", 1)[1])
        r.fulfill(response=resp)
    page.route("**/api/card/**", card_route)
    agents = sc.Show(api)
    try:
        page.goto(base + f"/r/{mo.ROOM}?go=1")
        page.wait_for_selector("#vh-join-gate", timeout=15000)
        page.click("#vh-join-gate")
        mo._wait(page, "() => window.lkRoom && window.lkRoom.state === 'connected'", 60000)
        agents.join_two()
        time.sleep(1.0)
        # 1) PDF, 3 Seiten, blättern, Download
        r = agents.show(kind="pdf", title="Quartalsbericht", data=b64(PDF), name="quartalsbericht.pdf")
        pdf_id = r["id"]
        wait(page, "() => { const p = document.getElementById('vh-cards-pv'); return p && !p.hidden; }")
        open_card(page, "pdf")
        ok = wait(page, "() => { const b = document.querySelector('#vh-cards .vh-card-pdf'); return b && b.dataset.rendered === '1'; }", 20000)
        st = page.evaluate(STATE)
        check(ok and st["pages"] == "3" and st["pg"] == "Seite 1 von 3" and st["canvasW"] > 100,
              f"{tag} PDF Vorschau Seite 1 gerendert ({st['pg']!r}, canvas {st['canvasW']})")
        px = page.evaluate("""() => { const c = document.querySelector('#vh-cards .vh-card-pdf canvas');
          const d = c.getContext('2d').getImageData(Math.floor(c.width / 2), Math.floor(c.height * 0.3), 1, 1).data; return [...d]; }""")
        check(px[3] == 255 and not (px[0] > 240 and px[1] > 240 and px[2] > 240), f"{tag} PDF-Seite wirklich gezeichnet (Pixel {px})")
        prev_dis = page.evaluate("() => document.querySelector('#vh-cards .vh-card-prev').disabled")
        page.click("#vh-cards .vh-card-next")
        wait(page, "() => document.querySelector('#vh-cards .vh-card-pdf').dataset.rendered === '2'")
        page.click("#vh-cards .vh-card-next")
        ok3 = wait(page, "() => document.querySelector('#vh-cards .vh-card-pdf').dataset.rendered === '3'")
        st = page.evaluate(STATE)
        next_dis = page.evaluate("() => document.querySelector('#vh-cards .vh-card-next').disabled")
        check(prev_dis and ok3 and st["pg"] == "Seite 3 von 3" and next_dis, f"{tag} PDF blättern bis Seite 3, Grenzen gesperrt")
        page.click("#vh-cards .vh-card-prev")
        check(wait(page, "() => document.querySelector('#vh-cards .vh-card-pdf').dataset.rendered === '2'"), f"{tag} PDF zurück auf Seite 2")
        # neue Karte kommt an, während die PDF-Karte offen ist: kein Sprung auf Seite 1, kein Neuaufbau
        page.evaluate("() => { window.__pdfBox = document.querySelector('#vh-cards .vh-card-pdf'); }")
        agents.show(text="Zwischendurch", title="Notiz neu")
        wait(page, "() => document.querySelector('#vh-cards-pv .vh-cpv-t').textContent === 'Notiz neu'")
        page.wait_for_timeout(800)
        st2 = page.evaluate("""() => { const b = document.querySelector('#vh-cards .vh-card-pdf');
          return { same: b === window.__pdfBox, page: b && b.dataset.page, pg: (document.querySelector('#vh-cards .vh-card-pg') || {}).textContent }; }""")
        check(st2["same"] and st2["page"] == "2" and st2["pg"] == "Seite 2 von 3",
              f"{tag} neue Karte: offene PDF bleibt auf Seite 2 ({st2})")
        check(st["dl"].endswith("&dl=1") and st["dlName"] == "quartalsbericht.pdf", f"{tag} Download-Knopf {st['dlName']}")
        # Download: der Knopf zeigt auf ?dl=1, der Server liefert die Datei als Anhang mit Dateinamen
        got = page.evaluate("""async () => { const a = document.querySelector('#vh-cards .vh-card-dl');
          const r = await fetch(a.getAttribute('href')); const b = new Uint8Array(await r.arrayBuffer());
          return { cd: r.headers.get('content-disposition') || '', n: b.length, head: String.fromCharCode(...b.slice(0, 5)) }; }""")
        check(got["n"] == len(PDF) and got["head"] == "%PDF-" and got["cd"].startswith("attachment;")
              and 'filename="quartalsbericht.pdf"' in got["cd"], f"{tag} Download liefert die Datei als Anhang ({got['cd']})")
        check(st["sw"] <= st["vw"], f"{tag} PDF ohne horizontalen Seiten-Scroll ({st['sw']} <= {st['vw']})")
        report[f"{tag}_pdf"] = st
        shot(page, f"{tag}_pdf.png")
        page.click("#vh-cards .vh-card-back")
        # 2) CSV (MCP), 3) Markdown (REST)
        agents.show_mcp(kind="csv", title="Leads je Firma", data=b64(CSV), name="leads.csv")
        agents.show(kind="md", data=b64(MD), name="wochenbericht.md")
        wait(page, "() => document.querySelectorAll('#vh-cards .vh-card-row').length >= 3")
        open_card(page, "csv")
        wait(page, "() => document.querySelectorAll('#vh-cards .vh-card-tbl tbody tr').length > 0")
        st = page.evaluate(STATE)
        check(st["th"] == ["Firma", "Ort", "Leads", "Antworten"] and st["rows"] == 20 and st["note"] == "20 von 45 Zeilen",
              f"{tag} CSV-Tabelle Kopf {st['th']}, {st['rows']} Zeilen, {st['note']!r}")
        check(st["sw"] <= st["vw"], f"{tag} CSV ohne horizontalen Seiten-Scroll")
        report[f"{tag}_csv"] = st
        shot(page, f"{tag}_csv.png")
        page.click("#vh-cards .vh-card-back")
        open_card(page, "md")
        wait(page, "() => !!document.querySelector('#vh-cards .vh-card-md h1')")
        st = page.evaluate(STATE)
        check(st["mdH"] == "Wochenbericht" and st["mdLi"] == 2 and st["mdGood"] == 1, f"{tag} Markdown gerendert (h1, 2 Punkte, Link)")
        check(st["xss"] == 0 and st["mdBad"] == 0 and "<script>window.__mdxss=1</script>" in st["mdText"],
              f"{tag} Markdown sicher: Script-Tag bleibt Text, kein img, kein javascript:-Link")
        report[f"{tag}_md"] = st
        shot(page, f"{tag}_md.png")
        page.click("#vh-cards .vh-card-back")
        # Lightbox (#615): Groß-Knopf der PDF-Karte öffnet sie, PDF blättert darin, Seitenstand bleibt,
        # Pfeiltasten wechseln die Karte, Esc schließt
        open_card(page, "pdf")
        page.evaluate("() => document.querySelector('#vh-cards .vh-card-bigbtn').click()")
        LB = "document.querySelector('#vh-lb')"
        ok = wait(page, f"() => {LB} && !{LB}.hidden && {LB}.querySelector('.vh-lb-box').dataset.kind === 'pdf'")
        ok_r = wait(page, f"() => {{ const b = {LB}.querySelector('.vh-card-pdf'); return b && b.dataset.rendered === '2'; }}", 20000)
        check(ok and ok_r, f"{tag} Groß-Knopf öffnet die Lightbox, PDF dort auf Seite 2 (Seitenstand gemerkt)")
        page.evaluate(f"() => {LB}.querySelector('.vh-card-next').click()")
        ok = wait(page, f"() => {LB}.querySelector('.vh-card-pdf').dataset.rendered === '3'")
        big = page.evaluate(f"() => {{ const c = {LB}.querySelector('.vh-card-pdf canvas'); return c ? c.getBoundingClientRect().height : 0; }}")
        bigbtn = page.evaluate(f"() => {{ const b = {LB}.querySelector('.vh-card-bigbtn'); return !!b && getComputedStyle(b).display !== 'none'; }}")
        check(ok and big > 200 and not bigbtn, f"{tag} PDF blättert in der Lightbox auf Seite 3 (Höhe {big:.0f}, kein Groß-Knopf)")
        shot(page, f"{tag}_lightbox_pdf.png")
        kinds = []
        for key in ("ArrowLeft", "ArrowLeft"):
            page.keyboard.press(key)
            page.wait_for_timeout(300)
            kinds.append(page.evaluate(f"() => {LB}.querySelector('.vh-lb-box').dataset.kind"))
        tbl = wait(page, f"() => {LB}.querySelectorAll('.vh-card-tbl tbody tr').length === 20")
        page.keyboard.press("ArrowRight")
        page.wait_for_timeout(300)
        kinds.append(page.evaluate(f"() => {LB}.querySelector('.vh-lb-box').dataset.kind"))
        check(kinds == ["text", "csv", "text"] and tbl, f"{tag} Pfeiltasten blättern zwischen Karten {kinds}, CSV-Tabelle in der Lightbox")
        page.keyboard.press("Escape")
        check(wait(page, f"() => {LB}.hidden", 3000), f"{tag} Esc schließt die Lightbox")
        page.keyboard.press("Escape")
        # 4) Karte vom Server selbst (Helfer im CLI-Raum): SendData, Laden = Bestätigung
        cid = "c0ffee00c0ffee00"
        cards.IMAGES.put(mo.ROOM, cid, CSV, cards.FILE_MIME["csv"], "helfer.csv")
        cards.FETCHES.expect(cid)
        card = {"id": cid, "seq": 0, "kind": "csv", "title": "Helfer-Tabelle", "text": "", "at": time.time(),
                "url": cards.image_url(mo.ROOM, cid), "mime": cards.FILE_MIME["csv"], "name": "helfer.csv",
                "size": len(CSV), "from": "devbox: Scout"}
        os.environ["VOICEHOOK_LK_TWIRP"] = lk_url.replace("ws://", "http://")   # lokaler Testserver statt :7880
        sent = bridge_routes.lk_send_data(mo.ROOM, cards.TOPIC, {**card, "via": "server"})
        # Routen von Playwright (sync) laufen nur, während der Test auf die Seite wartet
        for _ in range(60):
            page.wait_for_timeout(250)
            if (cards.FETCHES._w.get(cid) or {}).get("n"):
                break
        n = agents._arun(cards.FETCHES.wait(cid, timeout=0.2))
        seen = wait(page, "() => !!document.querySelector('#vh-cards-pv') && document.querySelector('#vh-cards-pv .vh-cpv-t').textContent === 'Helfer-Tabelle'")
        check(sent and seen and n >= 1, f"{tag} Server-Karte (via server) erscheint und gilt als geladen "
                                       f"(gesendet {sent}, sichtbar {seen}, Abrufe {n})")
        # 5) Board-Anhang + erwähnter Pfad
        agents._post("/api/bridge/send", agents.rest["A"], {"topic": "operator.status", "payload": {
            "doing": "Bericht liegt unter ~/shots/quartalsbericht.pdf", "open": ["Tabelle prüfen"],
            "attach": [{"id": pdf_id, "name": "quartalsbericht.pdf", "kind": "pdf"}]}})
        page.evaluate("() => window.vhOppSet ? window.vhOppSet('board', true) : document.getElementById('btn-vh-board').click()")
        ok = wait(page, "() => !!document.querySelector('#vh-opp-board .vh-opp-att button[data-card]')")
        lk = wait(page, "() => !!document.querySelector('#vh-opp-board .vh-opp-flink')")
        txt = page.evaluate("() => (document.querySelector('#vh-opp-board .vh-opp-flink') || {}).textContent || ''")
        check(ok and lk and txt == "~/shots/quartalsbericht.pdf", f"{tag} Board: Datei-Knopf und Pfad-Link ({txt!r})")
        shot(page, f"{tag}_board.png")
        page.evaluate("() => document.querySelector('#vh-opp-board .vh-opp-att button[data-card]').click()")
        ok = wait(page, f"() => {{ const c = document.querySelector('#vh-cards .vh-card-big'); return c && c.dataset.id === '{pdf_id}'; }}")
        check(ok, f"{tag} Klick auf Board-Anhang öffnet die PDF-Karte")
        page.keyboard.press("Escape")
        wait(page, "() => document.getElementById('vh-cards').hidden", 3000)
        page.evaluate("() => document.querySelector('#vh-opp-board .vh-opp-flink').click()")
        ok = wait(page, f"() => {{ const c = document.querySelector('#vh-cards .vh-card-big'); return c && c.dataset.id === '{pdf_id}'; }}")
        check(ok, f"{tag} Klick auf erwähnten Pfad öffnet die PDF-Karte")
        page.keyboard.press("Escape")
        # 6) Bild nach Reload und nach Neustart (Speicher leer, Datei von Platte)
        agents.show(kind="image", image=PNG_SVG, title="Radar", context="Radar Schriftzug")
        wait(page, "() => document.querySelector('#vh-cards-pv .vh-cpv-t').textContent === 'Radar'")
        for step in ("Reload", "Neustart"):
            if step == "Neustart":
                cards.IMAGES = cards.ImageStore()   # neuer voicehook-http-Prozess
            page.reload()
            page.wait_for_selector("#vh-join-gate", timeout=15000)
            page.click("#vh-join-gate")
            mo._wait(page, "() => window.lkRoom && window.lkRoom.state === 'connected'", 60000)
            wait(page, "() => document.querySelector('#vh-cards-pv .vh-cpv-t') && document.querySelector('#vh-cards-pv .vh-cpv-t').textContent === 'Radar'", 40000)
            open_card(page, "image")
            ok = wait(page, "() => { const i = document.querySelector('#vh-cards .vh-card-img'); return i && i.complete && i.naturalWidth > 0; }")
            gone = page.evaluate("() => !!document.querySelector('#vh-cards .vh-card-gone')")
            check(ok and not gone, f"{tag} Bild nach {step} sichtbar")
            page.keyboard.press("Escape")
        time.sleep(0.5)
        errs = [e for e in errors if "standardFontDataUrl" not in e]
        check(not errs, f"{tag} 0 Console-Errors {errs[:3]}")
    finally:
        agents.leave_all()
        ctx.close()
        time.sleep(1.0)


def main() -> int:
    proc, lk_url, _tmp = mo._start_lk()
    os.environ["LIVEKIT_URL"] = lk_url
    api_srv, api = ce._api_server()
    web, base = mo._serve(lk_url)
    report: dict = {}
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
            for w, h in SIZES:
                worker = sc.Worker(lk_url)
                worker.run(worker.join_all())
                try:
                    run_case(browser, base, api, lk_url, w, h, report)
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
