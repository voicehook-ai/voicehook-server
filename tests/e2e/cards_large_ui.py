"""E2E (headless Chromium, gemockter LiveKit-Raum wie panel_max_ui.py): Karten groß (Produktentscheidung 19.10.2026).

Ein Agent (CLI per WebRTC, Bridge oder MCP) zeigt ein Diagramm (Swimlane, 4 Bahnen, Schritte, Pfeile,
Beschriftungen) als Bild-Karte und öffnet sie groß: operator.card, dann delta.ui {panel: cards, open,
large: true, id}. Desktop 1280 x 900 und 1920 x 1080 (dunkel, hell), Handy 390 x 844:
  large    Karten-Ansicht offen, Klasse vh-cards-max, genau diese Karte groß (nicht die Liste)
  size     Desktop: Kasten >= 1100 px breit (1280: fast volle Breite), Bild >= 1000 px breit und ganz im
           Fenster; Handy: volle Breite
  mode     (Desktop; Handy ohne Knopf, Karten dort ohnehin Vollbild) Knopf im Kopf (Glas-Stil .vh-opp-mode, Icons der Mitschrift) zeigt "groß"; Klick -> normal
           (Kasten <= 640 px) und gemerkt (vh-cards-max-v1 = 0); erneut -> groß, gemerkt (1)
  once     Agent-groß gilt nur für dieses Öffnen: Esc schließt, danach öffnet die Vorschau wieder normal
  plain    delta.ui ohne large öffnet wie bisher die Liste
Je Lauf 0 Console-Errors, kein horizontaler Scroll. Screenshots cardsmax-*.png in shot_dir.
Lauf: uv run --with playwright python tests/e2e/cards_large_ui.py [shot_dir]  (Exit 0 = grün)
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))

from operator_alive_ui import _route, _serve, _start_call  # noqa: E402

OP = "claude-qwpnb35local-eb67"
CID = "0123456789abcdef"
URL = f"/api/card/calm-ember-tide-XTWQ/{CID}?e=9999999999&s=x"


def swimlane_svg() -> str:
    """4 Bahnen, 7 Schritte, Pfeile mit Beschriftung: groß lesbar erst in der großen Ansicht."""
    lanes = ["Kunde", "Vertrieb", "Technik", "Buchhaltung"]
    steps = [(0, 0, "Anfrage"), (1, 1, "Angebot"), (0, 2, "Zusage"), (2, 3, "Einrichtung"),
             (2, 4, "Test"), (3, 5, "Rechnung"), (0, 6, "Zahlung")]
    W, LH, X0, SW = 1800, 200, 220, 220
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {LH * 4}" font-family="system-ui, sans-serif">',
           '<defs><marker id="a" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="8" markerHeight="8" orient="auto">'
           '<path d="M0 0L10 5L0 10z" fill="#1a1a1a"/></marker></defs>',
           f'<rect width="{W}" height="{LH * 4}" fill="#ffffff"/>']
    fills = ["#e3f2f7", "#fdeedd", "#e8f5e9", "#f3e5f5"]
    for i, name in enumerate(lanes):
        out.append(f'<rect x="0" y="{i * LH}" width="{W}" height="{LH}" fill="{fills[i]}" stroke="#1a1a1a" stroke-width="2"/>')
        out.append(f'<text x="24" y="{i * LH + LH // 2 + 12}" font-size="34" font-weight="700">{name}</text>')
    pos = []
    for lane, col, label in steps:
        x, y = X0 + col * SW, lane * LH + 55
        pos.append((x, y))
        out.append(f'<rect x="{x}" y="{y}" width="170" height="90" rx="16" fill="#ffffff" stroke="#1a1a1a" stroke-width="3"/>')
        out.append(f'<text x="{x + 85}" y="{y + 56}" font-size="28" text-anchor="middle">{label}</text>')
    for (x1, y1), (x2, y2) in zip(pos, pos[1:], strict=False):
        out.append(f'<path d="M{x1 + 170},{y1 + 45} L{x2},{y2 + 45}" stroke="#1a1a1a" stroke-width="3" fill="none" '
                   'marker-end="url(#a)"/>')
    out.append(f'<text x="{W - 24}" y="{LH * 4 - 20}" font-size="24" text-anchor="end">Ablauf Neukunde</text></svg>')
    return "".join(out)


def _data(page, topic: str, obj: dict, sender: str = OP) -> None:
    page.evaluate(f"() => window.lkRoom._data({json.dumps(sender)}, {json.dumps(topic)}, {json.dumps(obj)})")


STATE_JS = """() => { const ov = document.getElementById('vh-cards'), box = ov && ov.querySelector('.vh-cards-box');
  const im = ov && ov.querySelector('.vh-card-big .vh-card-img'), b = document.getElementById('vh-cards-mode');
  const R = (e) => { if (!e) return null; const r = e.getBoundingClientRect(); return { l: r.left, t: r.top, r: r.right, b: r.bottom, w: r.width, h: r.height }; };
  return { open: !!ov && !ov.hidden, max: !!ov && ov.classList.contains('vh-cards-max'),
           big: !!(ov && ov.querySelector('.vh-card-big')), id: (ov && ov.querySelector('.vh-card-big') || {}).dataset ? (ov.querySelector('.vh-card-big') || { dataset: {} }).dataset.id : null,
           list: !!(ov && ov.querySelector('.vh-cards-hist')), box: R(box), img: R(im), loaded: !!(im && im.complete && im.naturalWidth > 0),
           mode: b ? b.dataset.mode : null, modeVis: !!b && b.getClientRects().length > 0,
           pref: (() => { try { return localStorage.getItem('vh-cards-max-v1'); } catch (_) { return 'x'; } })(),
           vw: innerWidth, vh: innerHeight, sx: document.documentElement.scrollWidth > innerWidth + 1 }; }"""


def run(shot_dir: str | None) -> int:
    srv, base = _serve()
    rows: list[tuple[str, bool, str]] = []
    svg = swimlane_svg()

    def ck(name: str, ok: bool, detail: str = "") -> None:
        rows.append((name, bool(ok), detail[:400]))

    def shot(page, name: str) -> None:
        if shot_dir:
            page.screenshot(path=str(Path(shot_dir) / f"cardsmax-{name}.png"))

    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        for w, h, theme in ((1280, 900, "dark"), (1280, 900, "light"), (1920, 1080, "dark"), (390, 844, "dark")):
            tag = f"{w}-{theme}"
            phone = w < 500
            ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": w, "height": h})
            ctx.add_init_script(f"try {{ if (!sessionStorage.getItem('vhx-cm')) {{ sessionStorage.setItem('vhx-cm', '1');"
                                f" localStorage.clear(); }} localStorage.setItem('vh-mode-v1', 'speech');"
                                f" localStorage.setItem('vh-theme-v1', '{theme}'); }} catch (_) {{}}")
            page = ctx.new_page()
            errors: list[str] = []
            page.on("console", lambda m, errors=errors: errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e, errors=errors: errors.append(str(e)))
            _route(page)
            page.route("**/api/version", lambda r: r.fulfill(json={"server_commit": "unknown"}))
            page.route("**/api/card/**", lambda r: r.fulfill(status=200, body=svg, content_type="image/svg+xml"))
            try:
                _start_call(page, base)
                page.evaluate(f"() => window.lkRoom._opJoin('{OP}', 'Claude Code')")
                _data(page, "operator.card", {"id": "fedcba9876543210", "seq": 1, "kind": "text", "title": "Notiz", "text": "vorher"})
                _data(page, "operator.card", {"id": CID, "seq": 2, "kind": "image", "title": "Swimlane Neukunde",
                                              "text": "", "url": URL, "mime": "image/svg+xml"})
                _data(page, "delta.ui", {"panel": "cards", "open": True, "via": "agent", "large": True, "id": CID})
                page.wait_for_function("() => { const i = document.querySelector('#vh-cards .vh-card-big .vh-card-img');"
                                       " return i && i.complete && i.naturalWidth > 0; }", timeout=5000)
                page.wait_for_timeout(300)
                st = page.evaluate(STATE_JS)
                ck(f"{tag} large open with this card", st["open"] and st["max"] and st["big"] and st["id"] == CID
                   and st["loaded"], json.dumps(st))
                if phone:
                    ck(f"{tag} size phone full width", st["box"]["w"] >= w - 2, json.dumps(st["box"]))
                else:
                    ck(f"{tag} size box wide", st["box"]["w"] >= min(1100, w - 40), json.dumps(st["box"]))
                    ck(f"{tag} size image big and inside", st["img"]["w"] >= 1000 and st["img"]["b"] <= h + 1
                       and st["img"]["t"] >= 0, json.dumps(st["img"]))
                ck(f"{tag} no h-scroll", not st["sx"])
                shot(page, f"large-{tag}")
                if phone:   # Handy: Karten sind ohnehin Vollbild, kein Größen-Knopf (wie #467)
                    ck(f"{tag} no mode button on phone", not st["modeVis"], json.dumps(st))
                    page.keyboard.press("Escape")
                    page.wait_for_timeout(100)
                    ck(f"{tag} esc closes", not page.evaluate(STATE_JS)["open"])
                    bad = [e for e in errors if "favicon" not in e]
                    ck(f"{tag} console errors", not bad, "; ".join(bad))
                    continue
                ck(f"{tag} mode button shows large", st["mode"] == "expanded" and st["modeVis"], json.dumps(st))
                page.click("#vh-cards-mode")
                st2 = page.evaluate(STATE_JS)
                ck(f"{tag} mode click -> normal + saved", not st2["max"] and st2["mode"] == "bottom" and st2["pref"] == "0"
                   and (phone or st2["box"]["w"] <= 641), json.dumps(st2))
                page.click("#vh-cards-mode")
                st3 = page.evaluate(STATE_JS)
                ck(f"{tag} mode click -> large + saved", st3["max"] and st3["pref"] == "1", json.dumps(st3))
                page.click("#vh-cards-mode")   # Wahl des Menschen: normal
                page.keyboard.press("Escape")
                _data(page, "delta.ui", {"panel": "cards", "open": True, "via": "agent", "large": True, "id": CID})
                page.wait_for_timeout(200)
                ck(f"{tag} agent large again", page.evaluate(STATE_JS)["max"])
                page.keyboard.press("Escape")
                page.wait_for_timeout(100)
                st4 = page.evaluate(STATE_JS)
                ck(f"{tag} once: closed, back to normal", not st4["open"] and not st4["max"] and st4["pref"] == "0",
                   json.dumps(st4))
                _data(page, "delta.ui", {"panel": "cards", "open": True, "via": "agent"})
                page.wait_for_timeout(200)
                st5 = page.evaluate(STATE_JS)
                ck(f"{tag} plain opens the list", st5["open"] and st5["list"] and not st5["max"], json.dumps(st5))
                shot(page, f"list-{tag}")
                bad = [e for e in errors if "favicon" not in e]
                ck(f"{tag} console errors", not bad, "; ".join(bad))
            except Exception as e:  # noqa: BLE001
                ck(f"{tag} run", False, repr(e))
            finally:
                ctx.close()
        browser.close()
    srv.shutdown()
    ok = all(r[1] for r in rows)
    for name, good, detail in rows:
        print(("PASS " if good else "FAIL ") + name + ("" if good else f"  {detail}"))
    print("GREEN" if ok else "RED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(run(sys.argv[1] if len(sys.argv) > 1 else None))
