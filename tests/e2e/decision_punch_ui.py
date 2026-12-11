"""E2E (headless Chromium, gemockter LiveKit-Raum): Punchliste Entscheidungen (Produktentscheidung 06.11.2026), je 1280 x 800 und
390 x 844 (Touch), dunkel und hell. Tastatur der Vollansicht (Punkt 2/6): decision_keys_ui.py.

Teil A, Inhaber mit Entscheidungen im Kanban; d1 Ja/Nein mit Kontext, FAQ und SVG-Grafik (currentColor, var(--vh-acc)),
d2 A/B mit PNG-Grafik, d3 ohne alles, d4 mit böser Grafik (Script):
  1 graphic   d1/d2 zeigen die Grafik als <img> (data:-URL), d4 keine; SVG trägt die Theme-Farben (Textfarbe und
              Stilfarbe als berechnete Farbe, kein currentColor/var mehr); klein in der Karte (<= 96 px bzw. 120 px
              Handy), groß in der Vollansicht (höher als in der Karte); Theme-Wechsel zeichnet mit den neuen Farben
  3 focus     Vollansicht: "Alle Projekte" (#vh-focus-pick) und #vh-topnotes unsichtbar; Fokus-Liste: zwei Sessions
              "Claude Code" und zwei Helfer "doku" auf verschiedenen Rechnern stehen je nur einmal drin
  4 collapsed Kontext/FAQ zugeklappt (Karte und Vollansicht), Frage und Knöpfe sichtbar; Klick auf den Pfeil klappt auf
  5 tip       Desktop: beim ersten Öffnen der Vollansicht Hinweis unten mit Tastenbelegung, X blendet aus, nach dem
              Schließen und erneuten Öffnen kein Hinweis mehr (localStorage); Handy: nie
  7 clip      Aufklapp-Pfeil (.vh-dec-more) ganz innerhalb der scrollenden Liste (Bounding-Box), Karte, Panel und
              Vollansicht ragen nicht aus dem Bild
  errors      0 Page-/Console-Errors
Teil B, angemeldet, Power-Knopf sichtbar:
  8 colors    Konto-Knopf (angemeldet) und Power-Knöpfe nutzen die Theme-Tokens: Fläche = --vh-btn-bg, Schrift =
              --vh-pan-acc (Konto) bzw. --vh-btn-fg (Power); hell und dunkel verschieden (computed style)
Lauf: cd tests/e2e && uv run -q --with playwright python decision_punch_ui.py [shot_dir]  (Exit 0 = grün)
"""

from __future__ import annotations

import base64
import json
import sys
import time
import zlib
from pathlib import Path
from urllib.parse import unquote

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))

import std_voice_picker as SVP  # noqa: E402
from kanban_panel_ui import STATES, _cards, _kb  # noqa: E402
from operator_alive_ui import _route, _serve, _start_call  # noqa: E402
from panel_max_ui import OP, _data, _dec  # noqa: E402

SVG = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 80" width="200" height="80">'
       '<rect x="4" y="4" width="80" height="40" rx="8" fill="none" stroke="currentColor" stroke-width="2"/>'
       '<path d="M90 24h60" stroke="var(--vh-acc)" stroke-width="3"/>'
       '<rect x="150" y="8" width="44" height="32" rx="6" fill="var(--vh-acc)"/>'
       '<text x="6" y="70" fill="currentColor" font-size="13" font-family="monospace">heute vs. morgen</text></svg>')


def _png() -> str:
    def chunk(t: bytes, d: bytes) -> bytes:
        import struct
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
    import struct
    w, h = 40, 20
    raw = b"".join(b"\x00" + bytes([143, 123, 255, 255]) * w for _ in range(h))
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")
    return "data:image/png;base64," + base64.b64encode(png).decode()


EVIL = '<svg xmlns="http://www.w3.org/2000/svg"><script>window.__pwned=1</script></svg>'
CTX = "Was: Release 2.4 heute Abend.\nWarum: Kunde wartet.\nBei Ja: geht um 18 Uhr live.\nBei Nein: morgen früh."
FAQ = [{"q": "Risiko?", "a": "Gering, Tests grün."}, {"q": "Rollback?", "a": "Ein Klick."}]

STATE = """() => {
  const vis = (e) => !!e && !e.hidden && getComputedStyle(e).display !== 'none' && getComputedStyle(e).visibility !== 'hidden' && e.getBoundingClientRect().width > 0;
  const R = (e) => { if (!e) return null; const r = e.getBoundingClientRect(); return { l: r.left, t: r.top, r: r.right, b: r.bottom, w: r.width, h: r.height }; };
  const clipOf = (e) => { for (let p = e.parentElement; p && p !== document.body; p = p.parentElement) { const s = getComputedStyle(p);
    if (s.overflowX !== 'visible' || s.overflowY !== 'visible') return p; } return document.documentElement; };
  const host = document.getElementById('vh-kb-dech') || document.querySelector('#vh-opp-dec .vh-opp-body');
  const card = (id) => host && host.querySelector('.vh-dec-it[data-id="' + id + '"]');
  const img = (root) => root && root.querySelector('.vh-dec-gfx img');
  const out = { cards: {}, vw: innerWidth, vh: innerHeight, doc: document.documentElement.scrollWidth - innerWidth };
  ['d1', 'd2', 'd3', 'd4'].forEach((id) => { const c = card(id), im = img(c), mo = c && c.querySelector('.vh-dec-more'), det = c && c.querySelector('.vh-dec-det');
    const cl = mo ? R(clipOf(mo)) : null;
    out.cards[id] = { has: !!c, img: im ? { src: im.getAttribute('src'), r: R(im), ok: im.complete && im.naturalWidth > 0 } : null,
      more: mo ? { r: R(mo), clip: cl, exp: mo.getAttribute('aria-expanded') } : null, det: det ? !det.hidden : null,
      btns: c ? [...c.querySelectorAll('.vh-dec-th, .vh-dec-opt')].filter(vis).length : 0, q: c ? vis(c.querySelector('.vh-dec-q')) : false }; });
  const lb = document.getElementById('vh-lb'), f = lb && lb.querySelector('.vh-dec-full');
  const li = img(f), box = lb && lb.querySelector('.vh-lb-box'), lm = f && f.querySelector('.vh-dec-more'), ld = f && f.querySelector('.vh-dec-det');
  out.lb = { vis: vis(lb), id: f && f.querySelector('.vh-dec-it') ? f.querySelector('.vh-dec-it').dataset.id : null,
    img: li ? { r: R(li), ok: li.complete && li.naturalWidth > 0 } : null, box: R(box), det: ld ? !ld.hidden : null,
    more: lm ? { r: R(lm), clip: R(clipOf(lm)) } : null,
    tip: f && f.querySelector('.vh-dec-kbd') ? f.querySelector('.vh-dec-kbd').textContent : null };
  out.pick = vis(document.getElementById('vh-focus-pick')); out.notes = vis(document.getElementById('vh-topnotes'));
  const pr = document.createElement('span'); document.body.appendChild(pr);
  pr.style.color = 'var(--vh-btn-fg-hov)'; out.fg = getComputedStyle(pr).color;
  pr.style.color = 'var(--vh-pan-acc)'; out.acc = getComputedStyle(pr).color; pr.remove();
  out.pwned = !!window.__pwned;
  return out; }"""

COLORS = """() => { const pr = document.createElement('span'); document.body.appendChild(pr);
  const tok = (v, p) => { pr.style.color = ''; pr.style.backgroundColor = ''; pr.style[p] = 'var(' + v + ')'; return getComputedStyle(pr)[p]; };
  const t = { bg: tok('--vh-btn-bg', 'backgroundColor'), fg: tok('--vh-btn-fg', 'color'), acc: tok('--vh-pan-acc', 'color') }; pr.remove();
  const cs = (id) => { const e = document.getElementById(id); if (!e || !e.getBoundingClientRect().width) return null; const c = getComputedStyle(e);
    return { bg: c.backgroundColor, fg: c.color, bd: c.borderTopColor, cls: e.className }; };
  return { tok: t, acct: cs('btn-vh-account'), power: cs('vh-power-btn'), gear: cs('vh-power-gear'), call: cs('btn-mute') }; }"""


def _items(now: float) -> list[dict]:
    base = {"op": OP, "agent": "Claude Code", "options": [], "state": "open", "created": now - 30}
    return [
        {**base, "id": "d1", "n": 1, "q": "Release 2.4 heute noch deployen?", "context": CTX, "faq": FAQ, "graphic": SVG},
        {**base, "id": "d2", "n": 2, "q": "Welche Variante für das Decision Board?", "options": ["Raster 3 Spalten", "2 Spalten"],
         "rec": 0, "graphic": _png(), "context": CTX},
        {**base, "id": "d3", "n": 3, "q": "Darf die Begrüßungsmail an die Testkonten raus?"},
        {**base, "id": "d4", "n": 4, "q": "Diese Grafik ist böse, oder?", "graphic": EVIL},
    ]


def _inside(r: dict | None, c: dict | None) -> bool:
    return bool(r and c and r["l"] >= c["l"] - 0.5 and r["r"] <= c["r"] + 0.5)


def part_a(browser, base: str, w: int, h: int, theme: str, ck, shot_dir) -> None:
    tag, touch = f"{w}-{theme}", w < 500
    ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": w, "height": h}, has_touch=touch, is_mobile=touch)
    ctx.add_init_script("try { if (!sessionStorage.getItem('vhx-p')) { sessionStorage.setItem('vhx-p', '1'); localStorage.clear(); }"
                        f" localStorage.setItem('vh-mode-v1', 'speech'); localStorage.setItem('vh-theme-v1', '{theme}'); }} catch (_) {{}}")
    page = ctx.new_page()
    errors: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" and "Failed to load resource" not in m.text else None)
    page.on("pageerror", lambda e: errors.append("pageerror " + str(e)))
    _route(page)
    page.route("**/api/version", lambda r: r.fulfill(json={"server_commit": "unknown"}))

    def shot(name):
        if shot_dir:
            page.screenshot(path=str(Path(shot_dir) / f"punch-{tag}-{name}.png"))

    def tap(sel):
        loc = page.locator(sel).first
        loc.scroll_into_view_if_needed()
        loc.tap() if touch else loc.click()
        page.wait_for_timeout(350)

    def close_lb():
        if touch:
            page.locator("#vh-lb .vh-lb-x").tap()
        else:
            page.keyboard.press("Escape")
        page.wait_for_timeout(300)
    try:
        _start_call(page, base)
        page.evaluate(f"() => document.body.classList.toggle('theme-light', {str(theme == 'light').lower()})")
        page.evaluate(f"() => window.lkRoom._opJoin('{OP}', 'Claude Code')")
        page.evaluate("() => window.lkRoom._opJoin('claude-werkbank-77aa', 'Claude Code')")
        _data(page, "operator.alive", {"alive": True, "idle_s": 1})
        page.evaluate("() => { window.vhHelperNote('laptop: doku'); window.vhHelperNote('werkbank: doku'); }")
        if not touch:
            page.mouse.move(2, 2)
        now = time.time()
        _kb(page, {"op": "reset", "cards": _cards(now), "states": STATES})
        page.wait_for_timeout(400)
        for it in _items(now):
            _dec(page, it)
        page.wait_for_timeout(1300)
        page.evaluate("() => { const h = document.getElementById('vh-kb-dech'); const s = h && h.closest('.vh-kb-list'); if (s) s.scrollTop = 0; }")
        s = page.evaluate(STATE)
        c1, c2, c4 = s["cards"]["d1"], s["cards"]["d2"], s["cards"]["d4"]
        src = unquote(c1["img"]["src"]) if c1["img"] else ""
        lim = 120 if touch else 96
        ck(f"{tag} 1 graphic: SVG und PNG als <img> in der Karte, böse Grafik nie",
           bool(c1["img"] and c2["img"] and c1["img"]["ok"] and c2["img"]["ok"]) and src.startswith("data:image/svg+xml")
           and c2["img"]["src"].startswith("data:image/png;base64,") and c4["has"] and not c4["img"] and not s["pwned"], json.dumps(s["cards"])[:900])
        ck(f"{tag} 1 graphic: Theme-Farben eingesetzt (Text {s['fg']}, Stil {s['acc']})",
           s["fg"] in src and s["acc"] in src and "currentColor" not in src and "var(--vh" not in src, src[:400])
        ck(f"{tag} 1 graphic: klein in der Karte (<= {lim} px)", c1["img"]["r"]["h"] <= lim + 0.5 and c1["img"]["r"]["h"] > 20, json.dumps(c1["img"]["r"]))
        # 4 zugeklappt
        ck(f"{tag} 4 collapsed: Kontext/FAQ zugeklappt, Frage und Knöpfe sichtbar",
           c1["det"] is False and c1["more"] and c1["more"]["exp"] == "false" and c1["q"] and c1["btns"] == 2
           and c2["det"] is False and c2["btns"] == 2, json.dumps([c1, c2])[:900])
        # 7 Abschneiden
        ck(f"{tag} 7 clip: Aufklapp-Pfeil ganz in der Liste",
           _inside(c1["more"]["r"], c1["more"]["clip"]) and _inside(c2["more"]["r"], c2["more"]["clip"]) and s["doc"] <= 0,
           json.dumps([c1["more"], c2["more"], s["doc"]]))
        shot("1-cards")
        tap("#vh-kb-dech .vh-dec-it[data-id='d1'] .vh-dec-more")
        s2 = page.evaluate(STATE)
        ck(f"{tag} 4 collapsed: Klick auf den Pfeil klappt auf", s2["cards"]["d1"]["det"] is True, json.dumps(s2["cards"]["d1"])[:500])
        tap("#vh-kb-dech .vh-dec-it[data-id='d1'] .vh-dec-more")
        # Vollansicht über die Grafik
        tap("#vh-kb-dech .vh-dec-it[data-id='d1'] .vh-dec-gfx")
        L = page.evaluate(STATE)
        lb = L["lb"]
        ck(f"{tag} 1 graphic: Klick öffnet die Vollansicht, Grafik dort groß",
           lb["vis"] and lb["id"] == "d1" and lb["img"] and lb["img"]["ok"] and lb["img"]["r"]["h"] > c1["img"]["r"]["h"] + 20
           and lb["img"]["r"]["r"] <= L["vw"] + 0.5 and lb["box"]["r"] <= L["vw"] + 0.5 and lb["box"]["l"] >= -0.5, json.dumps([lb, c1["img"]["r"]]))
        ck(f"{tag} 4 collapsed: Vollansicht ebenfalls zugeklappt", lb["det"] is False, json.dumps(lb))
        ck(f"{tag} 7 clip: Pfeil in der Vollansicht ganz sichtbar", _inside(lb["more"]["r"], lb["more"]["clip"]), json.dumps(lb["more"]))
        ck(f"{tag} 3 focus: Alle Projekte und Hinweise oben in der Vollansicht unsichtbar", not L["pick"] and not L["notes"], json.dumps([L["pick"], L["notes"]]))
        if touch:
            ck(f"{tag} 5 tip: am Handy kein Tastatur-Hinweis", lb["tip"] is None, json.dumps(lb))
        else:
            ck(f"{tag} 5 tip: erster Öffnen zeigt den Hinweis unten", bool(lb["tip"]) and "Enter entscheiden" in lb["tip"] and "↑↓" in lb["tip"], json.dumps(lb))
        shot("2-full")
        if not touch:
            page.locator("#vh-lb .vh-dec-kbd-x").click()
            page.wait_for_timeout(250)
            t1 = page.evaluate(STATE)["lb"]["tip"]
            page.keyboard.press("ArrowDown")
            page.wait_for_timeout(250)
            t2 = page.evaluate(STATE)["lb"]
            close_lb()
            tap("#vh-kb-dech .vh-dec-it[data-id='d3'] .vh-dec-q")
            t3 = page.evaluate(STATE)["lb"]
            ck(f"{tag} 5 tip: X blendet aus, bleibt beim Blättern und beim nächsten Öffnen weg (gemerkt)",
               t1 is None and t2["tip"] is None and t2["id"] == "d2" and t3["vis"] and t3["tip"] is None
               and page.evaluate("localStorage.getItem('vh-dec-kbd-tip-v1')") == "1", json.dumps([t1, t2, t3]))
        close_lb()
        # Theme-Wechsel: neue Farben
        page.evaluate(f"() => document.body.classList.toggle('theme-light', {str(theme != 'light').lower()})")
        page.wait_for_timeout(400)
        s3 = page.evaluate(STATE)
        src3 = unquote(s3["cards"]["d1"]["img"]["src"])
        ck(f"{tag} 1 graphic: Theme-Wechsel zeichnet mit den neuen Farben", s3["fg"] != s["fg"] and s3["fg"] in src3 and src3 != src,
           json.dumps([s["fg"], s3["fg"]]))
        page.evaluate(f"() => document.body.classList.toggle('theme-light', {str(theme == 'light').lower()})")
        page.wait_for_timeout(300)
        # 3 Fokus-Liste ohne doppelte Einträge
        page.evaluate("() => { const p = document.getElementById('vh-focus-pick'); p.hidden = false; p.click(); }")
        page.wait_for_timeout(300)
        names = page.evaluate("() => [...document.querySelectorAll('#vh-focus-menu .vh-fm-it')].map(e => e.textContent)")
        ck(f"{tag} 3 focus: Liste ohne doppelte Einträge (Claude Code, doku je einmal)",
           names.count("Claude Code") == 1 and names.count("doku") == 1 and len(names) == len(set(names)), json.dumps(names))
        shot("3-focus-menu")
        page.keyboard.press("Escape")
        errs = [e for e in errors if "favicon" not in e]
        ck(f"{tag} errors: 0 Page-/Console-Errors", not errs, json.dumps(errs))
    except Exception as e:  # noqa: BLE001
        ck(f"{tag} A Ablauf", False, f"{type(e).__name__}: {e} | {errors[:3]}")
        shot("error")
    finally:
        ctx.close()


def part_b(browser, base: str, w: int, h: int, ck, shot_dir) -> None:
    touch = w < 500
    got = {}
    for theme in ("dark", "light"):
        tag = f"{w}-{theme}"
        ctx = browser.new_context(viewport={"width": w, "height": h}, locale="de-DE", permissions=["microphone"], has_touch=touch, is_mobile=touch)
        ctx.add_init_script("try { localStorage.setItem('vh-purpose-dismissed-v1', '1'); } catch (_) {}")
        page = ctx.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda e, errors=errors: errors.append(str(e)))
        try:
            SVP._route(page, {"logged_in": True, "live": False, "acct": "", "puts": []})
            page.goto(base + f"/r/{SVP.ROOM}?go=1")
            page.wait_for_selector("#vh-join-gate", timeout=15000)
            page.click("#vh-join-gate")
            page.wait_for_function("() => window.lkRoom && window.lkRoom.state === 'connected'", timeout=10000)
            page.evaluate("() => window.vhPowerOnPacket({mode:'live', power:{state:'aus'}})")
            page.wait_for_timeout(1200)
            page.evaluate(f"() => document.body.classList.toggle('theme-light', {str(theme == 'light').lower()})")
            page.wait_for_timeout(1500)   # Knöpfe blenden Farben über (transition)
            c = page.evaluate(COLORS)
            got[theme] = c
            t = c["tok"]
            pw_ok = c["power"] and c["power"]["bg"] == t["bg"] and c["power"]["fg"] == t["fg"] and c["gear"]["bg"] == t["bg"]
            ck(f"{tag} 8 colors: Power-Knöpfe auf --vh-btn-bg/--vh-btn-fg", bool(pw_ok), json.dumps(c))
            if not touch:
                ac = c["acct"]
                ck(f"{tag} 8 colors: Konto-Knopf angemeldet in Stilfarbe auf --vh-btn-bg",
                   bool(ac) and "in" in ac["cls"].split() and ac["bg"] == t["bg"] and ac["fg"] == t["acc"], json.dumps(c))
            if shot_dir:
                page.screenshot(path=str(Path(shot_dir) / f"punch-{tag}-4-buttons.png"))
            ck(f"{tag} B errors: 0 Page-Errors", not errors, json.dumps(errors))
        except Exception as e:  # noqa: BLE001
            ck(f"{tag} B Ablauf", False, f"{type(e).__name__}: {e}")
        finally:
            ctx.close()
    if len(got) == 2:
        d, l = got["dark"], got["light"]
        ck(f"{w} 8 colors: hell und dunkel verschieden (Power, Konto)",
           d["power"]["bg"] != l["power"]["bg"] and d["power"]["fg"] != l["power"]["fg"]
           and (touch or d["acct"]["bg"] != l["acct"]["bg"]), json.dumps([d, l]))


def run(shot_dir: str | None) -> int:
    srv, base = _serve()
    rows: list[tuple[str, bool, str]] = []

    def ck(name: str, ok: bool, detail: str = "") -> None:
        rows.append((name, bool(ok), detail[:900]))

    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        for w, h in ((1280, 800), (390, 844)):
            for theme in ("dark", "light"):
                part_a(browser, base, w, h, theme, ck, shot_dir)
            part_b(browser, base, w, h, ck, shot_dir)
        browser.close()
    srv.shutdown()
    bad = [r for r in rows if not r[1]]
    for name, ok, detail in rows:
        print(("OK   " if ok else "FAIL ") + name + ("" if ok else "  " + detail))
    print(f"\n{len(rows) - len(bad)}/{len(rows)} grün")
    return 1 if bad else 0


if __name__ == "__main__":
    d = sys.argv[1] if len(sys.argv) > 1 else None
    if d:
        Path(d).mkdir(parents=True, exist_ok=True)
    sys.exit(run(d))
