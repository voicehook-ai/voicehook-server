"""E2E (headless Chromium, gemockter LiveKit-Raum wie decision_undo_ui.py): Markierung "automatisch erkannt"
an Entscheidungen, die der Server aus einer Meldung des Agenten angelegt hat (question_check.py, Produktentscheidung 20.10.2026).

320/390/1280 dunkel, 1280 hell, dazu 1280 englisch:
  badge     #7 (auto: true) zeigt den Hinweis "automatisch erkannt" bzw. "detected automatically" im Kopf der Karte,
            #1 (ohne auto) nicht
  layout    Hinweis liegt ganz im Panel, keine horizontale Scroll-Leiste im Panel, Ja/Nein-Knöpfe sichtbar
  click     Mensch klickt Ja an #7 -> nach dem Countdown geht delta.decide {id, verdict: yes} raus
Je Lauf 0 Console-Errors. Lauf: uv run --with playwright python tests/e2e/decision_auto_ui.py [shot_dir]
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))

from operator_alive_ui import _route, _serve  # noqa: E402
from panel_max_ui import OP, _dec  # noqa: E402
from window_layout_ui import _setup  # noqa: E402

IT = "#vh-opp-dec .vh-dec-it[data-id='{}']"
SENT = "(id) => window._sent.filter(x => x.topic === 'delta.decide' && x.d.id === id).map(x => x.d)"
AUTO = {"id": "d7", "n": 7, "op": OP, "agent": "Claude Code", "options": [], "state": "open", "auto": True,
        "q": "PR grün. Soll ich mergen und deployen?"}


def run(shot_dir: str | None) -> int:
    srv, base = _serve()
    rows: list[tuple[str, bool, str]] = []

    def ck(name: str, ok: bool, detail: str = "") -> None:
        rows.append((name, bool(ok), detail[:600]))

    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        for w, h, theme, loc in ((320, 640, "dark", "de-DE"), (390, 844, "dark", "de-DE"), (1280, 800, "dark", "de-DE"),
                                 (1280, 800, "light", "de-DE"), (1280, 800, "dark", "en-US")):
            tag = f"{w}-{theme}-{loc[:2]}"
            ctx = browser.new_context(permissions=["microphone"], locale=loc, viewport={"width": w, "height": h})
            ctx.add_init_script(f"try {{ if (!sessionStorage.getItem('vhx-da')) {{ sessionStorage.setItem('vhx-da', '1'); localStorage.clear(); }}"
                                f" localStorage.setItem('vh-mode-v1', 'speech'); localStorage.setItem('vh-theme-v1', '{theme}');"
                                f" }} catch (_) {{}}")
            page = ctx.new_page()
            errors: list[str] = []
            page.on("console", lambda m, errors=errors: errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e, errors=errors: errors.append(str(e)))
            _route(page)
            page.route("**/api/version", lambda r: r.fulfill(json={"server_commit": "unknown"}))
            try:
                _setup(page, base)
                _dec(page, {**AUTO, "created": time.time() - 5})
                page.evaluate("() => window.vhOppSet('dec', true)")
                page.evaluate("""() => { window._sent = []; window.lkRoom.localParticipant.publishData = async (d, o) => {
                  window._sent.push({ topic: o && o.topic, d: JSON.parse(new TextDecoder().decode(d)) }); }; }""")
                page.mouse.move(2, 2)
                page.wait_for_timeout(1500)
                page.locator(IT.format("d7")).scroll_into_view_if_needed()
                page.wait_for_timeout(300)
                geo = page.evaluate(f"""() => {{
                  const b = document.querySelector("{IT.format('d7')} .vh-dec-auto"), one = document.querySelector("{IT.format('d1')} .vh-dec-auto");
                  const pan = document.querySelector('#vh-opp-dec'), yes = document.querySelector("{IT.format('d7')} .vh-dec-th.yes");
                  const r = (e) => {{ if (!e) return null; const x = e.getBoundingClientRect(); return {{ l: x.left, r: x.right, t: x.top, b: x.bottom, w: x.width, h: x.height }}; }};
                  const sc = pan ? [...pan.querySelectorAll('*')].filter(e => e.scrollWidth > e.clientWidth + 1 && getComputedStyle(e).overflowX !== 'visible').length : -1;
                  return {{ text: b && b.textContent, title: b && b.title, one: !!one, b: r(b), pan: r(pan), yes: r(yes), sc,
                           doc: document.documentElement.scrollWidth - window.innerWidth,
                           aria: document.querySelector("{IT.format('d7')} .vh-dec-q").getAttribute('aria-label') }}; }}""")
                if shot_dir:
                    page.locator("#vh-opp-dec").screenshot(path=str(Path(shot_dir) / f"dec-auto-{tag}.png"))
                    page.screenshot(path=str(Path(shot_dir) / f"dec-auto-page-{tag}.png"))
                want = "detected automatically" if loc.startswith("en") else "automatisch erkannt"
                ck(f"{tag} badge", geo["text"] == want and not geo["one"] and want in (geo["aria"] or ""), json.dumps(geo))
                b, p, y = geo["b"], geo["pan"], geo["yes"]
                inside = bool(b and p and b["l"] >= p["l"] - 0.5 and b["r"] <= p["r"] + 0.5 and b["w"] > 20 and b["h"] > 8)
                ck(f"{tag} layout", inside and y is not None and y["w"] > 30 and geo["sc"] == 0 and geo["doc"] <= 0, json.dumps(geo))
                page.click(IT.format("d7") + " .vh-dec-th.yes")
                page.wait_for_timeout(5800)
                ck(f"{tag} click", page.evaluate(SENT, "d7") == [{"id": "d7", "verdict": "yes"}], json.dumps(page.evaluate(SENT, "d7")))
                ck(f"{tag} console", not errors, str(errors[:5]))
            except Exception as e:  # noqa: BLE001
                if shot_dir:
                    page.screenshot(path=str(Path(shot_dir) / f"dec-auto-FAIL-{tag}.png"))
                ck(f"{tag} run", False, f"{e} | console={errors[:3]}")
            finally:
                ctx.close()
        browser.close()
    srv.shutdown()
    for name, good, detail in rows:
        print(f"{'PASS' if good else 'FAIL'} {name}: {detail}")
    return 0 if rows and all(r[1] for r in rows) else 1


if __name__ == "__main__":
    d = sys.argv[1] if len(sys.argv) > 1 else None
    if d:
        Path(d).mkdir(parents=True, exist_ok=True)
    sys.exit(run(d))
