"""E2E (headless Chromium, gemockter LiveKit-Raum): klickbare Links überall (Produktentscheidung 06.11.2026: "eigentlich überall auf der
Oberfläche. Die dann im neuen Tab öffnen."), eine Funktion web/linkify.js (vhLinkify / vhLinkifyNode).

1280 x 800 dunkel, Inhaber und Gast:
  owner   je Bereich ein http(s)-Link als <a target=_blank rel="noopener noreferrer">, Linktext gekürzt (Host + Pfadanfang),
          volle Adresse im Tooltip: Entscheidung im Kanban-Abschnitt (Frage und Details), Kanban-Karte, Statusboard (doing,
          offen), Aktivität, Mitschrift; javascript:/data: bleiben Text (kein <a> mit anderem Schema auf der Seite)
  click   Klick auf den Link der Entscheidung bzw. der Kanban-Karte öffnet einen neuen Tab und NICHT die Großansicht,
          löst keine Antwort aus
  guest   Gast: Link in der Entscheidung im alten Panel
  errors  0 Page-/Console-Errors (404 der Attrappe wie in kanban_ui_control_ui.py ignoriert)
Lauf: cd tests/e2e && uv run -q --with playwright python linkify_ui.py [shot_dir]  (Exit 0 = grün)
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))

from kanban_panel_ui import STATES, WORKER, _cards, _kb  # noqa: E402
from operator_alive_ui import _route, _serve, _start_call  # noqa: E402
from panel_max_ui import OP, _data, _dec  # noqa: E402

PR = "https://github.com/voicehook-ai/voicehook-v4/pull/856"
TR = "https://trello.com/c/AbC123/42-entscheidungen-im-kanban"
BAD = " Nicht klicken: javascript:alert(1) und data:text/html,<b>x</b>"
LINKS = """(sel) => [...document.querySelectorAll(sel)].map(a => ({ href: a.getAttribute('href'), t: a.textContent, title: a.title,
  target: a.target, rel: a.rel }))"""
BADA = "() => [...document.querySelectorAll('a[href]')].filter(a => !/^(https?:|\\/|#|mailto:)/i.test(a.getAttribute('href'))).map(a => a.outerHTML)"


def run(shot_dir: str | None) -> int:
    srv, base = _serve()
    rows: list[tuple[str, bool, str]] = []

    def ck(name: str, ok: bool, detail: str = "") -> None:
        rows.append((name, bool(ok), detail[:900]))

    def good(ls: list[dict], href: str) -> bool:
        return any(x["href"] == href and x["target"] == "_blank" and x["rel"] == "noopener noreferrer" and x["title"] == href for x in ls)

    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        for role in ("owner", "guest"):
            tag = f"1280-{role}"
            ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": 1280, "height": 800})
            ctx.add_init_script("try { if (!sessionStorage.getItem('vhx-lk')) { sessionStorage.setItem('vhx-lk', '1'); localStorage.clear(); }"
                                " localStorage.setItem('vh-mode-v1', 'speech'); localStorage.setItem('vh-theme-v1', 'dark'); } catch (_) {}")
            # neue Tabs nicht wirklich laden
            ctx.route("https://**", lambda r: r.fulfill(body="ok", content_type="text/plain"))
            page = ctx.new_page()
            errors: list[str] = []
            page.on("console", lambda m, errors=errors: errors.append(m.text) if m.type == "error" and "Failed to load resource" not in m.text else None)
            page.on("pageerror", lambda e, errors=errors: errors.append("pageerror " + str(e)))
            _route(page)
            page.route("**/api/version", lambda r: r.fulfill(json={"server_commit": "unknown"}))

            def shot(name, page=page, tag=tag):
                if shot_dir:
                    page.screenshot(path=str(Path(shot_dir) / f"link-{tag}-{name}.png"))
            try:
                _start_call(page, base)
                page.evaluate(f"() => window.lkRoom._opJoin('{OP}', 'Claude Code')")
                _data(page, "operator.alive", {"alive": True, "idle_s": 1})
                page.evaluate("""() => { window._sent = []; window.lkRoom.localParticipant.publishData = async (d, o) => {
                  window._sent.push({ topic: o && o.topic, d: JSON.parse(new TextDecoder().decode(d)) }); }; }""")
                page.mouse.move(2, 2)
                now = time.time()
                _data(page, "operator.status", {"doing": f"Review läuft: {PR}." + BAD, "open": [f"Karte {TR} prüfen"], "done": []})
                _data(page, "operator.activity", {"lines": [f"10:00:01 Bash: gh pr view {PR}"], "op": OP})
                _data(page, "transcript", {"role": "user", "text": f"Schau dir {TR} an." + BAD, "speaker": "Inhaber"}, sender=WORKER)
                if role == "owner":
                    cards = _cards(now)
                    for c in cards:
                        if c["nr"] == 24:
                            c["title"] = f"Abstand im Handymenü angleichen, siehe ({PR})."
                    _kb(page, {"op": "reset", "cards": cards, "states": STATES})
                    page.wait_for_timeout(300)
                _dec(page, {"op": OP, "agent": "Claude Code", "options": [], "state": "open", "id": "d1", "n": 1, "created": now - 20,
                            "q": f"PR mergen? {PR}" + BAD, "context": f"Was: Review grün\nWarum: Trello-Karte {TR}"})
                page.wait_for_timeout(1300)
                page.evaluate("() => { window.vhOppSet('board', true); window.vhOppSet('log', true); }")
                page.wait_for_timeout(1300)
                shot("1")
                bad = page.evaluate(BADA)
                txt = page.evaluate("() => document.body.textContent")
                ck(f"{tag} javascript:/data: bleiben Text", not bad and "javascript:alert(1)" in txt, json.dumps(bad))
                tr = page.evaluate(LINKS, "#vh-transcript .vh-tr-txt a.vh-link")
                ck(f"{tag} Mitschrift: Link, neuer Tab", good(tr, TR), json.dumps(tr))
                bd = page.evaluate(LINKS, "#vh-opp-board a.vh-link")
                ck(f"{tag} Statusboard: doing und offen verlinkt", good(bd, PR) and good(bd, TR), json.dumps(bd))
                lg = page.evaluate(LINKS, "#vh-opp-log .vh-opp-l a.vh-link")
                ck(f"{tag} Aktivität: Link, neuer Tab", good(lg, PR), json.dumps(lg))
                root = "#vh-kb-dech" if role == "owner" else "#vh-opp-dec"
                dq = page.evaluate(LINKS, f"{root} .vh-dec-it[data-id='d1'] .vh-dec-q a.vh-link")
                short = dq[0]["t"] if dq else ""
                ck(f"{tag} Entscheidung: Link in der Frage, Text gekürzt", good(dq, PR) and short.startswith("github.com/voicehook-ai/")
                   and len(short) <= 48, json.dumps(dq))
                page.locator(f"{root} .vh-dec-it[data-id='d1'] .vh-dec-more").click()
                page.wait_for_timeout(300)
                dd = page.evaluate(LINKS, f"{root} .vh-dec-it[data-id='d1'] .vh-dec-det a.vh-link")
                ck(f"{tag} Entscheidung: Link in den Details", good(dd, TR), json.dumps(dd))
                if role == "owner":
                    page.locator("#vh-opp-kanban .vh-kb-fullb").click()   # Einzelspalte -> ganzes Kanban
                    page.wait_for_timeout(400)
                    shot("2-full")
                    kc = page.evaluate(LINKS, "#vh-opp-kanban .vh-kb-card[data-nr='24'] .vh-kb-t a.vh-link")
                    ck(f"{tag} Kanban-Karte: Link im Titel", good(kc, PR), json.dumps(kc))
                    # Klick: neuer Tab, keine Großansicht, keine Antwort
                    for nm, sel in (("Entscheidung", f"{root} .vh-dec-it[data-id='d1'] .vh-dec-q a.vh-link"),
                                    ("Kanban-Karte", "#vh-opp-kanban .vh-kb-card[data-nr='24'] .vh-kb-t a.vh-link")):
                        with ctx.expect_page(timeout=5000) as np:
                            page.locator(sel).first.click()
                        newp = np.value
                        newp.wait_for_load_state()
                        url = newp.url
                        newp.close()
                        page.wait_for_timeout(5600 if nm == "Entscheidung" else 300)
                        lb = page.evaluate("() => { const lb = document.getElementById('vh-lb'); return !!lb && !lb.hidden; }")
                        sent = page.evaluate("() => window._sent.filter(x => x.topic === 'delta.decide')")
                        ck(f"{tag} click {nm}: neuer Tab, keine Großansicht, keine Antwort", url == PR and not lb and not sent,
                           json.dumps([url, lb, sent]))
                errs = [e for e in errors if "favicon" not in e]
                ck(f"{tag} errors: 0 Page-/Console-Errors", not errs, json.dumps(errs))
            except Exception as e:  # noqa: BLE001
                ck(f"{tag} Ablauf", False, f"{type(e).__name__}: {e} | {errors[:3]}")
                shot("error")
            finally:
                ctx.close()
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
