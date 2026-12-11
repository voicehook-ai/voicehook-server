"""E2E (headless Chromium, gemockter LiveKit-Raum): Fokus selbst setzen und verschieben (Produktentscheidung 28.10.2026).

Agenten "Claude Code" und "Codex", Helfer "mac: vh-ring" (Voicehook) und "mac: Produkt Review" (Produkt); Board,
Aktivität, Entscheidungen, Kanban und Mitschrift mit Inhalt. Je Viewport 1280 / 390 / 320 (dazu 1280 EN):
  button    im Call ohne Fokus: Knopf "Alle Projekte" in #vh-topnotes, kein Chip
  menu      Klick öffnet Auswahl: Alles zeigen, 4 Projekte, Sessions (Claude Code, Codex, vh-ring, Produkt Review)
  project   Projekt Voicehook gewählt -> Chip "Nur Projekt Voicehook"; Board/Aktivität/Entscheidungen: nur vh-ring offen;
            Kanban: nur Karten dieses Projekts (Karte ohne Zuständigen bleibt); Mitschrift ungefiltert
  session   Session Codex gewählt -> Chip "Nur Codex"; Codex-Sektion offen, andere zu; Kanban: nur Codex-Karten (+ ohne
            Zuständigen); Mitschrift: Nutzer, Codex, "Codex (Delta)" bleiben, Claude Code und "Claude Code (Delta)" weg
  switch    Wechsel von Session auf Projekt und zurück über den Pfeil neben dem Chip
  delta     Delta setzt per delta.ui Fokus -> derselbe Chip; Auswahl zeigt ihn als gewählt
  clear     x am Chip hebt auf: alles offen, Mitschrift/Kanban voll, Knopf wieder "Alle Projekte"
  all       Menüpunkt "Alles zeigen" hebt ebenfalls auf (Positivkontrolle: davor war gefiltert)
Je Lauf 0 Console-Errors, keine horizontale Scrollbar. Screenshots focuspick-*.png in shot_dir.
Lauf: uv run -q --with playwright python tests/e2e/focus_picker_ui.py [shot_dir]  (Exit 0 = grün)
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))

from operator_alive_ui import API, _route, _serve, _start_call  # noqa: E402

WORKER = "agent-AJ_test1"
OP, OP2 = "claude-qwpnb35local-eb67", "codex-qwpnb35local-aa11"
VH, SE = "mac: vh-ring", "mac: Produkt Review"

SECS_JS = """(pid) => { const b = document.querySelector('#' + pid + ' .vh-opp-body'); if (!b) return null;
  return [...b.querySelectorAll('.vh-opp-sec')].map(s => [((s.querySelector('.vh-opp-nm') || {}).textContent || '')
    .replace(/^[▾▸]/, '').split(' · ')[0].trim(), !s.classList.contains('vh-sec-shut')]); }"""
TR_JS = """() => [...document.querySelectorAll('#vh-transcript .vh-tr-row')].filter(r => !r.classList.contains('vh-tr-foc-off'))
  .map(r => (r.querySelector('.vh-tr-txt') || {}).textContent)"""
KB_JS_RAW = "() => [...document.querySelectorAll('#vh-opp-kanban .vh-kb-card')].map(c => Number(c.dataset.nr)).sort((a, b) => a - b)"


def _data(page, topic: str, obj: dict, sender: str = WORKER) -> None:
    page.evaluate(f"() => window.lkRoom._data({json.dumps(sender)}, {json.dumps(topic)}, {json.dumps(obj)})")


def kb(page) -> list:
    """Kanban-Karten; im Handy-Layout erst den Kanban-Tab öffnen."""
    if page.evaluate("document.documentElement.classList.contains('vh-phone')"):
        page.click("#vhm-tab-kanban")
        page.wait_for_timeout(350)
    return page.evaluate(KB_JS_RAW)


def secs(page, pid: str) -> dict:
    """Sektionen eines Panels; im Handy-Layout (nur der gewählte Tab wird gezeichnet) erst den Tab öffnen."""
    if page.evaluate("document.documentElement.classList.contains('vh-phone')"):
        page.click("#vhm-tab-" + pid.replace("vh-opp-", ""))
        page.wait_for_timeout(350)
    return dict(page.evaluate(SECS_JS, pid))


def run(shot_dir: str | None) -> int:
    srv, base = _serve()
    fails: list[str] = []

    def ck(name: str, ok: bool, detail: str = "") -> None:
        print(("PASS " if ok else "FAIL ") + name + (f"  {detail[:400]}" if detail and not ok else ""), flush=True)
        if not ok:
            fails.append(name)

    API.setdefault("/api/voices", {"groups": [], "default": {"de": "Charon", "en": "Charon"}})
    API.setdefault("/api/room/watch-interval", {"seconds": 0})
    try:
        with sync_playwright() as pw:
            br = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
            for tag, w, h, lang in (("1280", 1280, 900, "de-DE"), ("390", 390, 844, "de-DE"), ("320", 320, 640, "de-DE"),
                                    ("1280en", 1280, 900, "en-GB")):
                en = lang == "en-GB"
                ctx = br.new_context(permissions=["microphone"], locale=lang, viewport={"width": w, "height": h},
                                     has_touch=w < 500, is_mobile=w < 500)
                ctx.add_init_script("try { if (!sessionStorage.getItem('vhx-fp')) { sessionStorage.setItem('vhx-fp', '1');"
                                    " localStorage.clear(); } localStorage.setItem('vh-mode-v1', 'speech'); } catch (_) {}")
                page = ctx.new_page()
                errs: list[str] = []
                page.on("console", lambda m, errs=errs: errs.append(m.text) if m.type == "error" else None)
                page.on("pageerror", lambda e, errs=errs: errs.append(str(e)))
                _route(page)
                page.route("**/api/version", lambda r: r.fulfill(json={"server_commit": "unknown"}))
                page.route("**/api/voices", lambda r: r.fulfill(json=API["/api/voices"]))
                page.route("**/api/room/watch-interval", lambda r: r.fulfill(json=API["/api/room/watch-interval"]))
                _start_call(page, base)
                for op, nm in ((OP, "Claude Code"), (OP2, "Codex")):
                    page.evaluate(f"() => window.lkRoom._opJoin('{op}', '{nm}')")
                    _data(page, "operator.alive", {"alive": True, "idle_s": 1}, op)
                    _data(page, "operator.status", {"doing": "Arbeitet", "open": ["Tests"], "done": []}, op)
                for sub in (VH, SE):
                    _data(page, "operator.status", {"sub": sub, "doing": "Schritt", "open": ["Tests"], "done": []}, OP)
                _data(page, "operator.activity", {"lines": [f"10:00:0{i} relay: Helfer {s}: Schritt {i}" for i, s in enumerate((VH, SE, VH, SE))]
                                                  + ["10:00:09 Bash: Tests"], "op": OP}, OP)
                _data(page, "operator.activity", {"lines": ["10:00:10 Bash: Codex-Lauf"], "op": OP2}, OP2)
                now = time.time()
                for i, (op, ag, snd, q) in enumerate(((OP, "Claude Code", VH, "Ring-PR mergen?"), (OP, "Claude Code", SE, "Onboarding live?"),
                                                      (OP2, "Codex", "", "Codex fragt?"))):
                    _data(page, "delta.decisions", {"op": "upsert", "item": {"id": f"d{i + 1}", "n": i + 1, "op": op, "agent": ag,
                          **({"sender": snd} if snd else {}), "q": q, "options": [], "state": "open", "created": now - 60 + i}})
                for role, text, extra in (("user", "Hallo zusammen", {}), ("operator", "Claude meldet Stand", {"op": OP, "speaker": "Claude Code"}),
                                          ("agent", "Delta zu Claude", {"speaker": "Claude Code (Delta)"}),
                                          ("operator", "Codex meldet Stand", {"op": OP2, "speaker": "Codex"}),
                                          ("agent", "Delta zu Codex", {"speaker": "Codex (Delta)"}), ("agent", "Delta allgemein", {})):
                    _data(page, "transcript", {"role": role, "text": text, **extra})
                _data(page, "delta.kanban", {"op": "reset", "states": [], "cards": [
                    {"nr": 1, "title": "Ring bauen", "state": "in_arbeit", "assignee": {"label": "vh-ring", "kind": "helper"}},
                    {"nr": 2, "title": "Review", "state": "in_arbeit", "assignee": {"label": "Produkt Review", "kind": "helper"}},
                    {"nr": 3, "title": "Codex-Aufgabe", "state": "beauftragt", "assignee": {"label": "Codex", "kind": "agent"}},
                    {"nr": 4, "title": "Ohne Zuständigen", "state": "beauftragt"}]})
                for k in ("board", "log", "dec", "kanban"):
                    page.evaluate(f"() => window.vhOppSet && window.vhOppSet('{k}', true)")
                page.wait_for_timeout(700)
                pre = f"{tag}"
                def shot(n, page=page, tag=tag):  # noqa: ANN001, ANN202
                    if shot_dir:
                        page.screenshot(path=str(Path(shot_dir) / f"focuspick-{n}-{tag}.png"))
                chip = "() => { const c = document.getElementById('vh-focus-chip'); return c.hidden ? null : c.textContent.trim(); }"
                pickt = "() => { const b = document.getElementById('vh-focus-pick'); return b.hidden ? null : b.textContent.trim(); }"

                # button
                ck(f"{pre} button", page.evaluate(pickt) == ("All projects" if en else "Alle Projekte") and page.evaluate(chip) is None,
                   json.dumps([page.evaluate(pickt), page.evaluate(chip)]))
                ck(f"{pre} unfiltered start", len(page.evaluate(TR_JS)) == 8 and len(kb(page)) == 4,
                   json.dumps([page.evaluate(TR_JS), kb(page)]))
                # menu
                page.click("#vh-focus-pick")
                items = page.eval_on_selector_all("#vh-focus-menu .vh-fm-it", "e => e.map(x => x.textContent)")
                ck(f"{pre} menu", len(items) == 9 and items[1:5] == (["Voicehook", "Produkt", "Customers", "Other"] if en
                   else ["Voicehook", "Produkt", "Kunden", "Sonstiges"]) and set(items[5:]) == {"Claude Code", "Codex", "vh-ring", "Produkt Review"},
                   json.dumps(items, ensure_ascii=False))
                box = page.evaluate("() => { const r = document.getElementById('vh-focus-menu').getBoundingClientRect();"
                                    " return [r.left >= 0, r.right <= innerWidth, r.bottom <= innerHeight]; }")
                ck(f"{pre} menu in viewport", box == [True, True, True], json.dumps(box))
                shot("menu")
                # project
                page.click("#vh-focus-menu .vh-fm-it:text-is('Voicehook')")
                page.wait_for_timeout(300)
                ck(f"{pre} project chip", page.evaluate(chip) == ("Only project Voicehook" if en else "Nur Projekt Voicehook"), str(page.evaluate(chip)))
                b, lg, dc = (secs(page, p) for p in ("vh-opp-board", "vh-opp-log", "vh-opp-dec"))
                ck(f"{pre} project board", b.get("vh-ring") is True and b.get("Produkt Review") is False and b.get("Codex") is False, json.dumps(b))
                ck(f"{pre} project log", lg.get("vh-ring") is True and lg.get("Produkt Review") is False, json.dumps(lg))
                ck(f"{pre} project dec", dc.get("vh-ring") is True and dc.get("Produkt Review") is False, json.dumps(dc))
                ck(f"{pre} project kanban", kb(page) == [1, 4], json.dumps(kb(page)))
                ck(f"{pre} project transcript unfiltered", len(page.evaluate(TR_JS)) == 8)
                shot("project")
                # session via Pfeil neben dem Chip
                page.click("#vh-focus-pick")
                page.click("#vh-focus-menu .vh-fm-it:text-is('Codex')")
                page.wait_for_timeout(300)
                ck(f"{pre} session chip", page.evaluate(chip) == ("Only Codex" if en else "Nur Codex"), str(page.evaluate(chip)))
                b, lg, dc = (secs(page, p) for p in ("vh-opp-board", "vh-opp-log", "vh-opp-dec"))
                ck(f"{pre} session board", b.get("Codex") is True and b.get("Claude Code") is False and b.get("vh-ring") is False, json.dumps(b))
                ck(f"{pre} session log", lg.get("Codex") is True and lg.get("Claude Code") is False, json.dumps(lg))
                ck(f"{pre} session dec", dc.get("Codex") is True and dc.get("vh-ring") is False and dc.get("Produkt Review") is False, json.dumps(dc))
                ck(f"{pre} session kanban", kb(page) == [3, 4], json.dumps(kb(page)))
                tr = page.evaluate(TR_JS)
                ck(f"{pre} session transcript", any("Hallo zusammen" in t for t in tr) and any("Codex meldet Stand" in t for t in tr)
                   and any("Delta zu Codex" in t for t in tr) and not any("Claude meldet" in t or "Delta zu Claude" in t or "Delta allgemein" in t for t in tr),
                   json.dumps(tr, ensure_ascii=False))
                # neue Zeile während des Fokus: Claude-Zeile bleibt weg, Codex-Zeile kommt
                _data(page, "transcript", {"role": "operator", "text": "Claude spät", "op": OP, "speaker": "Claude Code"})
                _data(page, "transcript", {"role": "operator", "text": "Codex spät", "op": OP2, "speaker": "Codex"})
                page.wait_for_timeout(200)
                tr = page.evaluate(TR_JS)
                ck(f"{pre} session live rows", any("Codex spät" in t for t in tr) and not any("Claude spät" in t for t in tr), json.dumps(tr, ensure_ascii=False))
                shot("session")
                # Helfer-Session
                page.click("#vh-focus-pick")
                page.click("#vh-focus-menu .vh-fm-it:text-is('vh-ring')")
                page.wait_for_timeout(300)
                b = secs(page, "vh-opp-board")
                ck(f"{pre} helper session", page.evaluate(chip) == ("Only vh-ring" if en else "Nur vh-ring") and b.get("vh-ring") is True
                   and b.get("Produkt Review") is False, json.dumps([page.evaluate(chip), b]))
                # delta
                _data(page, "delta.ui", {"v": 2, "cmd": "focus", "project": "produkt", "via": "voice"})
                page.wait_for_timeout(300)
                ck(f"{pre} delta chip", page.evaluate(chip) == ("Only project Produkt" if en else "Nur Projekt Produkt"), str(page.evaluate(chip)))
                b = secs(page, "vh-opp-board")
                ck(f"{pre} delta board", b.get("Produkt Review") is True and b.get("vh-ring") is False, json.dumps(b))
                ck(f"{pre} delta transcript back", len(page.evaluate(TR_JS)) == 10)
                page.click("#vh-focus-pick")
                chk = page.eval_on_selector_all("#vh-focus-menu [aria-checked=true]", "e => e.map(x => x.textContent)")
                ck(f"{pre} delta menu checked", chk == ["Produkt"], json.dumps(chk))
                if w >= 500:   # Handy: Esc gehört dort dem Sheet (kein Esc auf Touch-Geräten)
                    page.keyboard.press("Escape")
                    ck(f"{pre} esc closes", page.evaluate("() => document.getElementById('vh-focus-menu').hidden"))
                else:
                    page.mouse.click(w // 2, 220)   # außerhalb tippen schließt
                    ck(f"{pre} outside tap closes", page.evaluate("() => document.getElementById('vh-focus-menu').hidden"))
                # reload-fest innerhalb des Tabs wird nicht geprüft; Layout
                ck(f"{pre} no h-scroll", page.evaluate("() => document.documentElement.scrollWidth <= innerWidth"))
                tn = page.evaluate("() => { const r = document.getElementById('vh-topnotes').getBoundingClientRect(); return [r.left >= -1, r.right <= innerWidth + 1]; }")
                ck(f"{pre} topnotes in viewport", tn == [True, True], json.dumps(tn))
                shot("delta")
                # clear
                page.click("#vh-focus-chip")
                page.wait_for_timeout(300)
                b = secs(page, "vh-opp-board")
                ck(f"{pre} clear", page.evaluate(chip) is None and all(b.values()) and len(kb(page)) == 4
                   and page.evaluate(pickt) == ("All projects" if en else "Alle Projekte"), json.dumps(b))
                # all (Positivkontrolle: erst filtern)
                page.click("#vh-focus-pick")
                page.click("#vh-focus-menu .vh-fm-it:text-is('Codex')")
                page.wait_for_timeout(250)
                filt = len(page.evaluate(TR_JS)) < 10
                page.click("#vh-focus-pick")
                page.click("#vh-focus-menu .vh-fm-it:first-child")
                page.wait_for_timeout(250)
                ck(f"{pre} all menu item", filt and page.evaluate(chip) is None and len(page.evaluate(TR_JS)) == 10, str(filt))
                ck(f"{pre} console", not errs, "; ".join(errs[:3]))
                ctx.close()
            br.close()
    finally:
        srv.shutdown()
    print("FAILED: " + ", ".join(fails) if fails else "ALL GREEN")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(run(sys.argv[1] if len(sys.argv) > 1 else None))
