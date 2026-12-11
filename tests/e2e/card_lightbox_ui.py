"""E2E (headless Chromium, gemockter LiveKit-Raum wie cards_large_ui.py): Lightbox für Karten (Produktentscheidung 22.10.2026).

"Groß öffnen" einer Bildkarte öffnete einen neuen Tab, der Rückweg in den Call ging verloren. Jetzt
öffnet sich eine Lightbox im selben Fenster. 3 Karten (Bild alt, Text mit Link, Bild neu), Liste =
neueste oben, also Lightbox-Reihenfolge Bild neu, Text, Bild alt. Desktop 1280 x 900 und Handy 390 x 844:
  open      Karten-Ansicht, Bildkarte, Klick aufs Bild -> #vh-lb offen, aria-modal, KEIN neuer Tab
            (context.pages bleibt 1), Zähler "1 / 3", Zurück-Knopf aus
  arrows    ArrowRight -> 2 / 3 (Text, groß lesbar), -> 3 / 3, am Ende kein Sprung (bleibt 3 / 3,
            Weiter-Knopf aus), ArrowLeft -> 2 / 3; keine Taste erreicht die Call-Kürzel dahinter
  buttons   Knopf Weiter / Zurück blättern (Desktop); Handy: Wischen links / rechts blättert
  trap      Tab und Shift+Tab bleiben in der Lightbox
  esc       Esc schließt nur die Lightbox: Karten-Ansicht und Call bleiben offen, Fokus zurück aufs Bild
  backdrop  Groß-öffnen-Knopf im Kartenkopf öffnet die Lightbox (Textkarte); Klick daneben schließt
  api       window.vhLightboxOpen(id) öffnet direkt; unbekannte id -> false
  layout    Kasten und Pfeile ganz im Fenster, Bild ganz sichtbar, kein horizontaler Scroll
Dazu "Alle gelesen" (Produktentscheidung 22.10.), 1280 und 390, hell und dunkel, mit 3 und mit 22 Karten (Call hält
höchstens 20): Vorschau zeigt "N neu", Knopf im Kopf der Karten-Ansicht sichtbar; Klick -> Zähler weg
(.vh-cpv-n leer und unsichtbar, keine Gesamtzahl wie "20"), title/aria-label ohne Zahl, kein "neu" in der
Liste, Knopf weg; nach Reload und erneutem Eintreffen derselben Karten (Wiederherstellung durch den
Server) bleibt alles so.
Je Lauf 0 Console-Errors. Screenshots lightbox-*.png in shot_dir.
Lauf: uv run --with playwright python tests/e2e/card_lightbox_ui.py [shot_dir]  (Exit 0 = grün)
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))

from cards_large_ui import swimlane_svg  # noqa: E402
from operator_alive_ui import _route, _serve, _start_call  # noqa: E402

OP = "claude-qwpnb35local-eb67"
ROOM = "calm-ember-tide-XTWQ"
IMG_OLD, TXT, IMG_NEW = "00000000000000a1", "00000000000000b2", "00000000000000c3"


def _data(page, topic: str, obj: dict, sender: str = OP) -> None:
    page.evaluate(f"() => window.lkRoom._data({json.dumps(sender)}, {json.dumps(topic)}, {json.dumps(obj)})")


STATE_JS = """() => { const lb = document.getElementById('vh-lb'), ov = document.getElementById('vh-cards');
  const R = (e) => { if (!e || !e.getClientRects().length) return null; const r = e.getBoundingClientRect();
                     return { l: r.left, t: r.top, r: r.right, b: r.bottom, w: r.width, h: r.height }; };
  const q = (s) => lb && lb.querySelector(s), card = q('.vh-lb-card'), im = q('.vh-card-img'), a = document.activeElement;
  return { open: !!lb && !lb.hidden, modal: !!lb && lb.getAttribute('aria-modal') === 'true' && lb.getAttribute('role') === 'dialog',
           n: (q('.vh-lb-n') || {}).textContent || '', id: card ? card.dataset.id : null, kind: card ? card.dataset.kind : null,
           title: (q('.vh-lb-t') || {}).textContent || '',
           prevOff: !!(q('.vh-lb-prev') || {}).disabled, nextOff: !!(q('.vh-lb-next') || {}).disabled,
           box: R(q('.vh-lb-box')), img: R(im), prev: R(q('.vh-lb-prev')), next: R(q('.vh-lb-next')),
           loaded: !!(im && im.complete && im.naturalWidth > 0),
           txtFs: (() => { const t = q('.vh-card-txt'); return t ? parseFloat(getComputedStyle(t).fontSize) : 0; })(),
           cards: !!ov && !ov.hidden, big: (ov && ov.querySelector('.vh-card-big') || { dataset: {} }).dataset.id || null,
           call: !!(window.lkRoom && window.lkRoom.state === 'connected'),
           focusIn: !!(lb && lb.contains(a)), focusImg: !!(a && a.classList && a.classList.contains('vh-card-img') && !(lb && lb.contains(a))),
           behind: window.__vhKeysBehind || 0,
           vw: innerWidth, vh: innerHeight, sx: document.documentElement.scrollWidth > innerWidth + 1 }; }"""

# Zähler hinter der Lightbox: ein Tasten-Hörer auf document (Bubble), wie die Call-Kürzel
SPY_JS = """() => { window.__vhKeysBehind = 0; if (window.__vhSpy) return; window.__vhSpy = true;
  document.addEventListener('keydown', () => { window.__vhKeysBehind++; }); }"""

SWIPE_JS = """(dx) => { const b = document.querySelector('#vh-lb .vh-lb-box'), r = b.getBoundingClientRect();
  const x = r.left + r.width / 2, y = r.top + r.height / 2;
  const ev = (t, cx) => b.dispatchEvent(new PointerEvent(t, { bubbles: true, pointerType: 'touch', isPrimary: true, pointerId: 7, clientX: cx, clientY: y }));
  ev('pointerdown', x); ev('pointermove', x + dx / 2); ev('pointerup', x + dx); }"""


READ_JS = """() => { const n = document.querySelector('#vh-cards-pv .vh-cpv-n'), b = document.getElementById('vh-cards-read');
  const pv = document.getElementById('vh-cards-pv');
  return { pvNew: !!(n && n.classList.contains('new')), pvTxt: n ? n.textContent : '',
           pvNVis: !!(n && n.getClientRects().length && n.getBoundingClientRect().width > 0),
           pvShown: !!(pv && !pv.hidden && pv.getClientRects().length), pvTitle: pv ? pv.title : '',
           pvAria: pv ? pv.getAttribute('aria-label') || '' : '',
           btn: !!b && !b.hidden && b.getClientRects().length > 0,
           btnTxt: b ? b.textContent : '', rowsNew: document.querySelectorAll('#vh-cards .vh-card-new').length,
           sx: document.documentElement.scrollWidth > innerWidth + 1 }; }"""


def _cards3(page) -> None:
    _data(page, "operator.card", {"id": IMG_OLD, "seq": 1, "kind": "image", "title": "Swimlane alt", "text": "",
                                  "url": f"/api/card/{ROOM}/{IMG_OLD}?e=9999999999&s=x", "mime": "image/svg+xml"})
    _data(page, "operator.card", {"id": TXT, "seq": 2, "kind": "text", "title": "Notiz", "text": "Erste Zeile der Notiz."})
    _data(page, "operator.card", {"id": IMG_NEW, "seq": 3, "kind": "image", "title": "Swimlane neu", "text": "",
                                  "url": f"/api/card/{ROOM}/{IMG_NEW}?e=9999999999&s=x", "mime": "image/svg+xml"})


def _cards_many(page, n: int) -> None:
    # n Textkarten (Titel ohne Ziffern), dann die 3 bekannten; der Call behält die neuesten 20
    for i in range(max(0, n - 3)):
        cid = f"{0xd000 + i:016x}"
        _data(page, "operator.card", {"id": cid, "seq": 10 + i, "kind": "text", "title": "Notiz " + chr(65 + i),
                                      "text": "Zeile.", "at": 1000 + i})
    _cards3(page)


def _no_count(st: dict) -> bool:
    # Zähler weg: keine Zahl in der Einblendung, title/aria-label ohne Zahl (Produktentscheidung 22.10., PR #615)
    return (st["pvShown"] and st["pvTxt"] == "" and not st["pvNVis"] and not st["pvNew"]
            and not any(ch.isdigit() for ch in st["pvTitle"] + st["pvAria"]))


def run_allread(browser, base: str, svg: str, ck, shot_dir: str | None) -> None:
    for w, h, n_cards, scheme in ((1280, 900, 3, "light"), (390, 844, 3, "light"),
                                  (1280, 900, 22, "dark"), (390, 844, 22, "dark")):
        tag = f"allread-{w}-{n_cards}-{scheme}"
        phone = w < 500
        unread = min(n_cards, 20)
        ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": w, "height": h},
                                  has_touch=phone, is_mobile=phone, color_scheme=scheme)
        # frischer Kontext = leerer Speicher; nicht je Tab leeren, sonst prüft der zweite Tab nichts
        ctx.add_init_script("try { localStorage.setItem('vh-mode-v1', 'speech'); } catch (_) {}")
        moved = w == 1280 and n_cards == 3   # Pfad ändert sich nach dem Laden (Call von "/" -> /r/<raum>)
        page = ctx.new_page()
        errors: list[str] = []
        page.on("console", lambda m, errors=errors: errors.append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e, errors=errors: errors.append(str(e)))
        _route(page)
        page.route("**/api/version", lambda r: r.fulfill(json={"server_commit": "unknown"}))
        page.route("**/api/card/**", lambda r: r.fulfill(status=200, body=svg, content_type="image/svg+xml"))
        try:
            _start_call(page, base)
            if moved:   # wie history.replaceState beim Call-Start auf der Startseite
                page.evaluate("() => history.replaceState(null, '', '/r/quiet-harbor-moss-YJ69?go=1')")
            page.evaluate(f"() => window.lkRoom._opJoin('{OP}', 'Claude Code')")
            _cards_many(page, n_cards)
            page.wait_for_timeout(200)
            st = page.evaluate(READ_JS)
            ck(f"{tag} {unread} unread", st["pvNew"] and str(unread) in st["pvTxt"] and st["pvNVis"]
               and f"{unread} neu" in st["pvAria"], json.dumps(st))
            page.click("#vh-cards-pv")
            page.wait_for_timeout(150)
            st = page.evaluate(READ_JS)
            ck(f"{tag} button visible, rows new", st["btn"] and st["btnTxt"] == "Alle gelesen" and st["rowsNew"] == unread
               and not st["sx"], json.dumps(st))
            if shot_dir:
                page.screenshot(path=str(Path(shot_dir) / f"lightbox-{tag}.png"))
            page.click("#vh-cards-read")
            page.wait_for_timeout(100)
            st = page.evaluate(READ_JS)
            ck(f"{tag} click: counter gone, button gone", _no_count(st) and not st["btn"] and st["rowsNew"] == 0,
               json.dumps(st))
            page.click("#vh-cards-x")
            page.wait_for_timeout(100)
            st = page.evaluate(READ_JS)
            ck(f"{tag} closed: still no count", _no_count(st), json.dumps(st))
            if shot_dir:
                page.screenshot(path=str(Path(shot_dir) / f"lightbox-{tag}-read.png"))
            page.reload()
            page.wait_for_selector("#vh-join-gate", timeout=15000)
            page.click("#vh-join-gate")
            page.wait_for_function("() => window.lkRoom && window.lkRoom.state === 'connected'", timeout=10000)
            page.evaluate(f"() => window.lkRoom._opJoin('{OP}', 'Claude Code')")
            _cards_many(page, n_cards)   # Server stellt die Karten des Calls wieder her (gleiche ids)
            page.wait_for_timeout(200)
            st = page.evaluate(READ_JS)
            ck(f"{tag} after reload still read, no count", _no_count(st) and not st["btn"], json.dumps(st))
            if moved:   # zweiter Tab desselben Raums kennt den Gelesen-Stand (localStorage)
                p2 = ctx.new_page()
                p2.on("console", lambda m, errors=errors: errors.append(m.text) if m.type == "error" else None)
                _route(p2)
                p2.route("**/api/version", lambda r: r.fulfill(json={"server_commit": "unknown"}))
                p2.route("**/api/card/**", lambda r: r.fulfill(status=200, body=svg, content_type="image/svg+xml"))
                p2.goto(base + "/r/quiet-harbor-moss-YJ69?go=1")   # derselbe Raum (der Mock schreibt den Pfad sonst um)
                p2.wait_for_selector("#vh-join-gate", timeout=15000)
                p2.click("#vh-join-gate")
                p2.wait_for_function("() => window.lkRoom && window.lkRoom.state === 'connected'", timeout=10000)
                p2.evaluate(f"() => window.lkRoom._opJoin('{OP}', 'Claude Code')")
                _cards_many(p2, n_cards)
                p2.wait_for_timeout(200)
                st = p2.evaluate(READ_JS)
                dbg = p2.evaluate("() => ({path: location.pathname, keys: Object.keys(localStorage).filter(k => k.startsWith('vh-cards-seen')),"
                                  " v: localStorage.getItem('vh-cards-seen:' + location.pathname)})")
                ck(f"{tag} second tab still read, no count", _no_count(st) and not st["btn"], json.dumps([st, dbg]))
            bad = [e for e in errors if "favicon" not in e]
            ck(f"{tag} console errors", not bad, "; ".join(bad))
        except Exception as e:  # noqa: BLE001
            ck(f"{tag} run", False, repr(e))
        finally:
            ctx.close()


def run(shot_dir: str | None) -> int:
    srv, base = _serve()
    rows: list[tuple[str, bool, str]] = []
    svg = swimlane_svg()

    def ck(name: str, ok: bool, detail: str = "") -> None:
        rows.append((name, bool(ok), detail[:500]))

    def shot(page, name: str) -> None:
        if shot_dir:
            page.screenshot(path=str(Path(shot_dir) / f"lightbox-{name}.png"))

    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        for w, h, theme in ((1280, 900, "dark"), (1280, 900, "light"), (390, 844, "dark")):
            tag = f"{w}-{theme}"
            phone = w < 500
            ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": w, "height": h},
                                      has_touch=phone, is_mobile=phone)
            ctx.add_init_script(f"try {{ if (!sessionStorage.getItem('vhx-lb')) {{ sessionStorage.setItem('vhx-lb', '1');"
                                f" localStorage.clear(); }} localStorage.setItem('vh-mode-v1', 'speech');"
                                f" localStorage.setItem('vh-theme-v1', '{theme}'); }} catch (_) {{}}")
            page = ctx.new_page()
            errors: list[str] = []
            page.on("console", lambda m, errors=errors: errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e, errors=errors: errors.append(str(e)))
            _route(page)
            page.route("**/api/version", lambda r: r.fulfill(json={"server_commit": "unknown"}))
            page.route("**/api/card/**", lambda r: r.fulfill(status=200, body=svg, content_type="image/svg+xml"))
            st = {}
            try:
                _start_call(page, base)
                page.evaluate(f"() => window.lkRoom._opJoin('{OP}', 'Claude Code')")
                _data(page, "operator.card", {"id": IMG_OLD, "seq": 1, "kind": "image", "title": "Swimlane alt", "text": "",
                                              "url": f"/api/card/{ROOM}/{IMG_OLD}?e=9999999999&s=x", "mime": "image/svg+xml"})
                _data(page, "operator.card", {"id": TXT, "seq": 2, "kind": "text", "title": "Notiz",
                                              "text": "Erste Zeile der Notiz.\nMehr dazu unter https://example.org/doku und im Board."})
                _data(page, "operator.card", {"id": IMG_NEW, "seq": 3, "kind": "image", "title": "Swimlane neu", "text": "Ablauf Neukunde",
                                              "url": f"/api/card/{ROOM}/{IMG_NEW}?e=9999999999&s=x", "mime": "image/svg+xml"})
                page.click("#vh-cards-pv")
                page.click(f'#vh-cards .vh-card-row[data-id="{IMG_NEW}"]')
                page.wait_for_function("() => { const i = document.querySelector('#vh-cards .vh-card-big .vh-card-img');"
                                       " return i && i.complete && i.naturalWidth > 0; }", timeout=5000)
                page.evaluate(SPY_JS)
                page.click("#vh-cards .vh-card-big .vh-card-img")
                page.wait_for_function("() => { const i = document.querySelector('#vh-lb .vh-card-img');"
                                       " return i && i.complete && i.naturalWidth > 0; }", timeout=5000)
                page.wait_for_timeout(200)
                st = page.evaluate(STATE_JS)
                ck(f"{tag} open: lightbox, same window", st["open"] and st["modal"] and len(ctx.pages) == 1
                   and st["id"] == IMG_NEW and st["n"] == "1 / 3" and st["prevOff"] and not st["nextOff"] and st["focusIn"],
                   json.dumps({**st, "pages": len(ctx.pages)}))
                ck(f"{tag} layout: box, image, arrows inside", st["box"] and st["box"]["l"] >= 0 and st["box"]["r"] <= w + 0.5
                   and st["box"]["t"] >= 0 and st["box"]["b"] <= h + 0.5 and st["img"] and st["img"]["b"] <= h + 0.5
                   and st["img"]["w"] >= (w - 60 if phone else 900) and st["prev"] and st["next"]
                   and st["prev"]["l"] >= 0 and st["next"]["r"] <= w + 0.5 and st["next"]["b"] <= h + 0.5, json.dumps(st))
                ck(f"{tag} no h-scroll (image)", not st["sx"])
                shot(page, f"image-{tag}")
                page.keyboard.press("ArrowRight")
                st = page.evaluate(STATE_JS)
                ck(f"{tag} arrow right -> text 2 / 3", st["n"] == "2 / 3" and st["id"] == TXT and st["kind"] == "text"
                   and st["txtFs"] >= 14 and not st["prevOff"] and not st["nextOff"], json.dumps(st))
                ck(f"{tag} no h-scroll (text)", not st["sx"])
                shot(page, f"text-{tag}")
                page.keyboard.press("ArrowRight")
                page.keyboard.press("ArrowRight")   # am Ende: kein Sprung
                st = page.evaluate(STATE_JS)
                ck(f"{tag} end: stays 3 / 3, next off", st["n"] == "3 / 3" and st["id"] == IMG_OLD and st["nextOff"],
                   json.dumps(st))
                page.keyboard.press("ArrowLeft")
                st = page.evaluate(STATE_JS)
                ck(f"{tag} arrow left -> 2 / 3", st["n"] == "2 / 3" and st["id"] == TXT, json.dumps(st))
                if phone:
                    page.evaluate(SWIPE_JS, -120)   # nach links wischen = weiter
                    st = page.evaluate(STATE_JS)
                    ck(f"{tag} swipe left -> 3 / 3", st["n"] == "3 / 3", json.dumps(st))
                    page.evaluate(SWIPE_JS, 120)
                    page.evaluate(SWIPE_JS, 120)
                    st = page.evaluate(STATE_JS)
                    ck(f"{tag} swipe right x2 -> 1 / 3", st["n"] == "1 / 3", json.dumps(st))
                    page.evaluate(SWIPE_JS, 20)   # zu kurz: nichts
                    ck(f"{tag} short swipe ignored", page.evaluate(STATE_JS)["n"] == "1 / 3")
                    page.tap("#vh-lb .vh-lb-next")
                    st = page.evaluate(STATE_JS)
                    ck(f"{tag} tap next -> 2 / 3", st["n"] == "2 / 3", json.dumps(st))
                    page.keyboard.press("ArrowLeft")
                else:
                    page.click("#vh-lb .vh-lb-next")
                    ck(f"{tag} button next -> 3 / 3", page.evaluate(STATE_JS)["n"] == "3 / 3")
                    page.click("#vh-lb .vh-lb-prev")
                    page.click("#vh-lb .vh-lb-prev")
                    ck(f"{tag} button prev x2 -> 1 / 3", page.evaluate(STATE_JS)["n"] == "1 / 3")
                for _ in range(6):
                    page.keyboard.press("Tab")
                    if not page.evaluate(STATE_JS)["focusIn"]:
                        break
                ok_tab = page.evaluate(STATE_JS)["focusIn"]
                for _ in range(6):
                    page.keyboard.press("Shift+Tab")
                    ok_tab = ok_tab and page.evaluate(STATE_JS)["focusIn"]
                ck(f"{tag} focus trap", ok_tab)
                ck(f"{tag} keys never reach the call behind", page.evaluate(STATE_JS)["behind"] == 0,
                   json.dumps(page.evaluate(STATE_JS)))
                page.keyboard.press("Escape")
                page.wait_for_timeout(100)
                st = page.evaluate(STATE_JS)
                ck(f"{tag} esc: only lightbox closes, focus back", not st["open"] and st["cards"] and st["big"] == IMG_NEW
                   and st["call"] and st["focusImg"], json.dumps(st))
                # Groß-öffnen-Knopf im Kopf einer Textkarte, dann Klick daneben
                page.click("#vh-cards .vh-card-back")
                page.click(f'#vh-cards .vh-card-row[data-id="{TXT}"]')
                page.click("#vh-cards .vh-card-big .vh-card-lbopen")
                st = page.evaluate(STATE_JS)
                ck(f"{tag} header button opens text card", st["open"] and st["id"] == TXT and st["n"] == "2 / 3", json.dumps(st))
                if phone:
                    page.touchscreen.tap(4, 4)
                else:
                    page.mouse.click(4, 4)
                page.wait_for_timeout(100)
                st = page.evaluate(STATE_JS)
                ck(f"{tag} backdrop click closes, cards stay", not st["open"] and st["cards"] and st["call"], json.dumps(st))
                ok_api = page.evaluate(f"() => window.vhLightboxOpen('{IMG_OLD}')")
                st = page.evaluate(STATE_JS)
                bad_api = page.evaluate("() => { window.vhLightboxClose(); return window.vhLightboxOpen('ffffffffffffffff'); }")
                ck(f"{tag} api vhLightboxOpen", ok_api and st["open"] and st["id"] == IMG_OLD and st["n"] == "3 / 3"
                   and bad_api is False and not page.evaluate(STATE_JS)["open"], json.dumps(st))
                ck(f"{tag} still one tab", len(ctx.pages) == 1)
                bad = [e for e in errors if "favicon" not in e]
                ck(f"{tag} console errors", not bad, "; ".join(bad))
            except Exception as e:  # noqa: BLE001
                ck(f"{tag} run", False, repr(e) + " " + json.dumps(st))
            finally:
                ctx.close()
        run_allread(browser, base, svg, ck, shot_dir)
        browser.close()
    srv.shutdown()
    ok = all(r[1] for r in rows)
    for name, good, detail in rows:
        print(("PASS " if good else "FAIL ") + name + ("" if good else f"  {detail}"))
    print("GREEN" if ok else "RED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(run(sys.argv[1] if len(sys.argv) > 1 else None))
