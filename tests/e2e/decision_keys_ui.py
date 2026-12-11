"""E2E (headless Chromium, gemockter LiveKit-Raum wie kanban_decisions_ui.py): Entscheidungen per Tastatur in der
Vollansicht (Produktentscheidung 06.11.2026: Pfeiltasten wählen die Option, Enter bestätigt, danach die nächste offene Entscheidung).

1280 x 800, dunkel und hell, Inhaber (Entscheidungen im Kanban), offene Karten d1 (Ja/Nein), d2 (A/B, Empfehlung A),
d3 (Ja/Nein); Klick auf d1 öffnet die Vollansicht, danach NUR Tastatur:
  right    → Ja hat den Fokus, → Nein, ← wieder Ja (Fokus wandert, nichts geht raus)
  enter1   Enter: Ja an d1 vorgemerkt (Countdown), Vollansicht zeigt sofort d2
  rec      → auf d2 beginnt bei der Empfehlung A, → B
  enter2   Enter: B an d2 vorgemerkt, Vollansicht zeigt d3
  updown   ↑ zurück zu d2 (B vorgemerkt sichtbar), ↓ wieder d3, am Ende kein Sprung
  type     Tippen "später" landet im Feld eigene Antwort (Fokus dort), Enter sendet
  sent     nach dem Countdown genau drei Pakete: d1 yes, d2 option 1, d3 other "später"
  esc      Esc schließt die Vollansicht, Kanban bleibt offen
  errors   0 Page-/Console-Errors
Lauf: cd tests/e2e && uv run -q --with playwright python decision_keys_ui.py [shot_dir]  (Exit 0 = grün)
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))

from kanban_panel_ui import STATES, _cards, _kb  # noqa: E402
from operator_alive_ui import _route, _serve, _start_call  # noqa: E402
from panel_max_ui import OP, _data, _dec  # noqa: E402

SENT = "() => window._sent.filter(x => x.topic === 'delta.decide').map(x => x.d)"
LB = """() => { const lb = document.getElementById('vh-lb'), a = document.activeElement;
  const f = lb && lb.querySelector('.vh-dec-full .vh-dec-it'), inp = f && f.querySelector('.vh-dec-own-in');
  return { vis: !!lb && !lb.hidden, id: f ? f.dataset.id : null, t: lb ? (lb.querySelector('.vh-lb-t') || {}).textContent : '',
    focus: a && a.dataset ? (a.dataset.ch || (a.classList.contains('vh-dec-own-in') ? 'own' : a.className)) : null,
    pend: f ? [...f.querySelectorAll('.pend')].map(e => e.dataset.ch) : [], undo: !!(f && f.querySelector('.vh-dec-undo')),
    own: inp ? inp.value : null, kb: !!document.getElementById('vh-opp-kanban') && !document.getElementById('vh-opp-kanban').hidden }; }"""


def _items(now: float) -> list[dict]:
    base = {"op": OP, "agent": "Claude Code", "options": [], "state": "open", "created": now - 30}
    return [
        {**base, "id": "d1", "n": 1, "q": "Heute noch deployen?"},
        {**base, "id": "d2", "n": 2, "q": "Welche Variante für das Decision Board?", "options": ["Raster 3 Spalten", "2 Spalten"], "rec": 0},
        {**base, "id": "d3", "n": 3, "q": "Darf die Begrüßungsmail an die Testkonten raus?"},
    ]


def run(shot_dir: str | None) -> int:
    srv, base = _serve()
    rows: list[tuple[str, bool, str]] = []

    def ck(name: str, ok: bool, detail: str = "") -> None:
        rows.append((name, bool(ok), detail[:900]))

    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        for theme in ("dark", "light"):
            tag = f"1280-{theme}"
            ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": 1280, "height": 800})
            ctx.add_init_script("try { if (!sessionStorage.getItem('vhx-kbd')) { sessionStorage.setItem('vhx-kbd', '1'); localStorage.clear(); }"
                                f" localStorage.setItem('vh-mode-v1', 'speech'); localStorage.setItem('vh-theme-v1', '{theme}'); }} catch (_) {{}}")
            page = ctx.new_page()
            errors: list[str] = []
            page.on("console", lambda m, errors=errors: errors.append(m.text) if m.type == "error" and "Failed to load resource" not in m.text else None)
            page.on("pageerror", lambda e, errors=errors: errors.append("pageerror " + str(e)))
            _route(page)
            page.route("**/api/version", lambda r: r.fulfill(json={"server_commit": "unknown"}))

            def shot(name, page=page, tag=tag):
                if shot_dir:
                    page.screenshot(path=str(Path(shot_dir) / f"deckeys-{tag}-{name}.png"))

            def key(k, page=page):
                page.keyboard.press(k)
                page.wait_for_timeout(250)
                return page.evaluate(LB)
            try:
                _start_call(page, base)
                page.evaluate(f"() => document.body.classList.toggle('theme-light', {str(theme == 'light').lower()})")
                page.evaluate(f"() => window.lkRoom._opJoin('{OP}', 'Claude Code')")
                _data(page, "operator.alive", {"alive": True, "idle_s": 1})
                page.evaluate("""() => { window._sent = []; window.lkRoom.localParticipant.publishData = async (d, o) => {
                  window._sent.push({ topic: o && o.topic, d: JSON.parse(new TextDecoder().decode(d)) }); }; }""")
                page.mouse.move(2, 2)
                now = time.time()
                _kb(page, {"op": "reset", "cards": _cards(now), "states": STATES})
                page.wait_for_timeout(400)
                for it in _items(now):
                    _dec(page, it)
                page.wait_for_timeout(1300)
                page.locator("#vh-kb-dech .vh-dec-it[data-id='d1'] .vh-dec-q").first.click()
                page.wait_for_timeout(350)
                s0 = page.evaluate(LB)
                ck(f"{tag} open: Klick auf d1 öffnet die Vollansicht", s0["vis"] and s0["id"] == "d1", json.dumps(s0))
                a, b, c = key("ArrowRight"), key("ArrowRight"), key("ArrowLeft")
                ck(f"{tag} right: → Ja, → Nein, ← Ja (Fokus wandert, nichts gesendet)",
                   [a["focus"], b["focus"], c["focus"]] == ["yes", "no", "yes"] and page.evaluate(SENT) == [], json.dumps([a, b, c]))
                shot("1-focus")
                s = key("Enter")
                ck(f"{tag} enter1: Enter merkt Ja vor und zeigt sofort d2", s["vis"] and s["id"] == "d2" and s["t"] == "Entscheidungen #2"
                   and page.evaluate(SENT) == [], json.dumps(s))
                a, b = key("ArrowRight"), key("ArrowRight")
                ck(f"{tag} rec: → beginnt bei der Empfehlung A, → B", [a["focus"], b["focus"]] == ["o0", "o1"], json.dumps([a, b]))
                shot("2-option")
                s = key("Enter")
                ck(f"{tag} enter2: Enter merkt B vor und zeigt d3", s["id"] == "d3", json.dumps(s))
                up = key("ArrowUp")
                ck(f"{tag} updown: ↑ zurück zu d2, B vorgemerkt sichtbar", up["id"] == "d2" and up["pend"] == ["o1"] and up["undo"], json.dumps(up))
                down, end = key("ArrowDown"), key("ArrowDown")
                ck(f"{tag} updown: ↓ wieder d3, am Ende kein Sprung", down["id"] == "d3" and end["id"] == "d3", json.dumps([down, end]))
                page.keyboard.type("später", delay=30)
                page.wait_for_timeout(250)
                t = page.evaluate(LB)
                ck(f"{tag} type: Tippen landet im Feld eigene Antwort", t["focus"] == "own" and t["own"] == "später", json.dumps(t))
                shot("3-type")
                key("Enter")
                page.wait_for_timeout(6000)
                sent = page.evaluate(SENT)
                ck(f"{tag} sent: d1 Ja, d2 Option B, d3 eigene Antwort",
                   sorted(sent, key=lambda x: x["id"]) == [{"id": "d1", "verdict": "yes"}, {"id": "d2", "verdict": "option", "option": 1},
                                                           {"id": "d3", "verdict": "other", "text": "später"}], json.dumps(sent))
                e = key("Escape")
                ck(f"{tag} esc: Esc schließt, Kanban bleibt offen", not e["vis"] and e["kb"], json.dumps(e))
                errs = [x for x in errors if "favicon" not in x]
                ck(f"{tag} errors: 0 Page-/Console-Errors", not errs, json.dumps(errs))
            except Exception as ex:  # noqa: BLE001
                ck(f"{tag} Ablauf", False, f"{type(ex).__name__}: {ex} | {errors[:3]}")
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
