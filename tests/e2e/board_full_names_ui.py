"""E2E (headless Chromium, gemockter LiveKit-Raum wie board_state_pill_ui.py): Session-Namen im Statusboard voll lesbar
(Produktentscheidung 22.10.2026, Screenshot "Produkt E-Mail-Pro…", "devbox-Sa…": nicht zuzuordnen).

  wrap      langer Name bricht auf höchstens 2 Zeilen um statt Ellipse (Text passt: scrollHeight <= clientHeight + 1,
            scrollWidth <= clientWidth); Pill und Alter bleiben im Kopf
  origin    Rechner ("devbox") und Kennung vorn ("[R]") stehen in eigener, kleinerer Zeile unter dem Namen
  title     Tooltip enthält vollen Namen und Herkunft
  minw      Namensspalte nie schmaler als ~10em (kein Umbruch nach 3 Zeichen); kurzer Name bleibt so breit wie sein Text
  mobile    390 und 320 px: kein horizontales Scrollen, Köpfe überlappen nichts
  0 Console-Errors
Lauf: uv run --with playwright python tests/e2e/board_full_names_ui.py [shot_dir]  (Exit 0 = grün)
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))

from operator_alive_ui import _route, _serve  # noqa: E402
from panel_max_ui import _data  # noqa: E402
from window_layout_ui import _setup  # noqa: E402

LONG = [("devbox", "Produkt E-Mail-Prompt v7 Pilot"), ("devbox", "[R] Voicehook · Promo · Loop"),
        ("devbox", "devbox-Produkt-DEV")]

HEADS_JS = """(pid) => [...document.querySelectorAll('#' + pid + ' .vh-opp-sec[data-helper]')].map(s => {
  const w = s.querySelector('.vh-opp-who'), nm = w.querySelector('.vh-opp-nm'), t = nm.querySelector('.vh-opp-nmt') || nm;
  const h = nm.querySelector('.vh-opp-host'), lh = parseFloat(getComputedStyle(t).lineHeight) || 16;
  const r = (e) => { if (!e) return null; const b = e.getBoundingClientRect(); return [b.left, b.top, b.right, b.bottom]; };
  return { key: s.dataset.helper, text: t.textContent, title: nm.title || '', host: h ? h.textContent : null,
    hostFs: h ? parseFloat(getComputedStyle(h).fontSize) : null, nmFs: parseFloat(getComputedStyle(t).fontSize),
    hostBelow: h ? h.getBoundingClientRect().top >= t.getBoundingClientRect().bottom - 1 : null,
    sw: t.scrollWidth, cw: t.clientWidth, sh: t.scrollHeight, ch: t.clientHeight, lines: Math.round(t.clientHeight / lh),
    nmW: nm.getBoundingClientRect().width, fs: parseFloat(getComputedStyle(nm).fontSize),
    nm: r(nm), pill: r(w.querySelector('.vh-st-pill')), age: r(w.querySelector('.vh-opp-age')), who: r(w),
    sec: r(s), body: r(s.closest('.vh-opp-body') || s.parentElement) }; })"""
HSCROLL_JS = "() => Math.max(document.documentElement.scrollWidth, document.body.scrollWidth) - window.innerWidth"


def _ov(a, b) -> bool:
    return bool(a and b) and a[0] < b[2] - 0.5 and b[0] < a[2] - 0.5 and a[1] < b[3] - 0.5 and b[1] < a[3] - 0.5


def run(shot_dir: str | None) -> int:
    srv, base = _serve()
    rows: list[tuple[str, bool, str]] = []

    def ck(name: str, ok: bool, detail: str = "") -> None:
        rows.append((name, bool(ok), detail[:700]))

    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        for w, h in ((1280, 800), (390, 844), (320, 700)):
            tag = str(w)
            ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": w, "height": h})
            ctx.add_init_script("try { if (!sessionStorage.getItem('vhx-sp')) { sessionStorage.setItem('vhx-sp', '1'); localStorage.clear(); }"
                                " localStorage.setItem('vh-mode-v1', 'speech'); } catch (_) {}")
            page = ctx.new_page()
            errors: list[str] = []
            page.on("console", lambda m, errors=errors: errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e, errors=errors: errors.append(str(e)))
            _route(page)
            page.route("**/api/version", lambda r: r.fulfill(json={"server_commit": "unknown"}))
            try:
                _setup(page, base)
                for i, (host, name) in enumerate(LONG):
                    _data(page, "operator.status", {"sub": f"{host}: {name}", "doing": f"Schritt {i + 1}: Prompt prüfen",
                                                    "open": ["Tests"], "done": [], "state": "arbeitet" if i else "frage"})
                phone = w < 500
                for k in (["board"] if phone else ["board", "log", "dec"]):
                    page.evaluate(f"() => window.vhOppSet('{k}', true)")
                page.mouse.move(200, 30)
                page.wait_for_timeout(1500)
                heads = page.evaluate(HEADS_JS, "vh-opp-board")
                by = {x["key"]: x for x in heads}
                keys = [f"{hst}: {n}" for hst, n in LONG]
                ck(f"{tag} sections", all(k in by for k in keys), json.dumps([x["key"] for x in heads], ensure_ascii=False))
                if all(k in by for k in keys):
                    a, b, c = (by[k] for k in keys)
                    if not phone:
                        ck(f"{tag} no ellipsis", all(x["sw"] <= x["cw"] + 1 and x["sh"] <= x["ch"] + 1 and x["lines"] <= 2 for x in (a, b, c)),
                           json.dumps([(x["text"], x["sw"], x["cw"], x["sh"], x["ch"], x["lines"]) for x in (a, b, c)], ensure_ascii=False))
                        ck(f"{tag} full text", [a["text"], b["text"], c["text"]]
                           == ["Produkt E-Mail-Prompt v7 Pilot", "Voicehook · Promo · Loop", "devbox-Produkt-DEV"],
                           json.dumps([a["text"], b["text"], c["text"]], ensure_ascii=False))
                    ck(f"{tag} lines <= 2", all(x["lines"] <= 2 for x in (a, b, c)), json.dumps([x["lines"] for x in (a, b, c)]))
                    ck(f"{tag} origin line", a["host"] == " · devbox" and b["host"] == " · [R] · devbox" and c["host"] == " · devbox"
                       and all(x["hostBelow"] and x["hostFs"] < x["nmFs"] for x in (a, b, c)),
                       json.dumps([(x["host"], x["hostBelow"], x["hostFs"], x["nmFs"]) for x in (a, b, c)], ensure_ascii=False))
                    ck(f"{tag} title", a["title"] == "Produkt E-Mail-Prompt v7 Pilot · devbox"
                       and b["title"] == "[R] Voicehook · Promo · Loop · devbox" and c["title"] == "devbox-Produkt-DEV · devbox",
                       json.dumps([a["title"], b["title"], c["title"]], ensure_ascii=False))
                    ck(f"{tag} min width", all(x["nmW"] >= min(9.5 * x["fs"], x["who"][2] - x["who"][0] - 1) for x in (a, b, c)),
                       json.dumps([(x["nmW"], x["fs"]) for x in (a, b, c)]))
                    ck(f"{tag} no overlap", all(not _ov(x["nm"], x["pill"]) and not _ov(x["nm"], x["age"]) and not _ov(x["pill"], x["age"])
                                                and x["who"][2] <= x["body"][2] + 1 for x in (a, b, c)),
                       json.dumps([(x["nm"], x["pill"], x["age"], x["who"], x["body"]) for x in (a, b, c)]))
                sh = by.get("laptop-01: Produkt Review")
                ck(f"{tag} short name keeps width", bool(sh) and sh["nmW"] <= sh["sw"] + 1.2 * sh["fs"] + 2, json.dumps(sh))
                hs = page.evaluate(HSCROLL_JS)
                ck(f"{tag} kein h-scroll", hs <= 0, str(hs))
                if shot_dir:
                    page.screenshot(path=os.path.join(shot_dir, f"board-names-{tag}.png"))
                ck(f"{tag} 0 console errors", not errors, json.dumps(errors[:5], ensure_ascii=False))
            except Exception as e:  # noqa: BLE001
                ck(f"{tag} exception", False, repr(e))
            ctx.close()
        browser.close()
    srv.shutdown()
    bad = [r for r in rows if not r[1]]
    for n, ok, d in rows:
        print(("PASS " if ok else "FAIL ") + n + ("" if ok else "  " + d))
    print(f"{len(rows) - len(bad)}/{len(rows)} grün")
    return 1 if bad else 0


if __name__ == "__main__":
    d = sys.argv[1] if len(sys.argv) > 1 else None
    if d:
        os.makedirs(d, exist_ok=True)
    sys.exit(run(d))
