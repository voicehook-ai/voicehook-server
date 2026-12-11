"""E2E (headless Chromium, gemockter LiveKit-Raum wie board_state_pill_ui.py): offene Posten je Agent im Statusboard
(Trello XXXXXXXX Punkt 5, Inhaber). Worker schickt vh.ledger_counts {v:1, agent, n, kinds[]} nur an Owner, nur bei Änderung.

Je 1280 und 390 px, hell und dunkel:
  n2       n=2, zwei bekannte + eine unbekannte Art -> "2 offene Posten" neben der Zustands-Pille, Tooltip nur bekannte Arten
  n1       n=1 -> Singular "1 offener Posten"
  n0       n=0 -> Hinweis weg
  invalid  v!=1, agent fehlt, n negativ/kein Integer, Absender = Agent selbst -> ignoriert (Zustand bleibt)
  gone     Agent verlässt den Raum (kein Paket) -> Hinweis weg, auch nach Wiederkehr
  layout   kein horizontaler Überlauf, 0 Console-Errors
Ohne Karte (Agent ohne Board, typisch board_stale), je 1280/390 hell/dunkel:
  chip     n=2 -> Zähler "2" am Teilnehmer-Chip (Handy: am Avatar im Kopf), --vh-warm, Tooltip/aria "2 offene Posten: …"
  move     Agent bekommt ein Board -> Hinweis nur noch als Pille auf der Karte, Chip-Zähler weg
  again    Wiederkehr ohne Board n=1 -> wieder am Chip; n=0 und Verlassen räumen ab; 0 Console-Errors
Englisch: "2 open items" / "1 open item", Tooltip englisch.
Screenshots: ledger-<laptop|handy>-<theme>-<fall>.png, ledger-chip-<laptop|handy>-<theme>-<n2|card|n1>.png
Lauf: flock /tmp/vh-browser.lock python tests/e2e/ledger_counts_ui.py [shot_dir]  (Exit 0 = grün)
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))

from operator_alive_ui import _route, _serve, _start_call  # noqa: E402
from panel_max_ui import OP, _data  # noqa: E402
from window_layout_ui import _setup  # noqa: E402

WORKER = "agent-AJ_test1"   # voice-ai (Worker) im gemockten Raum
SEC = f"#vh-opp-board .vh-opp-sec[data-op='{OP}']"
STATE = f"""() => {{ const s = document.querySelector("{SEC}"); if (!s) return {{ sec: false }};
  const p = s.querySelector('.vh-opp-who > .vh-led-pill'), sp = s.querySelector('.vh-opp-who > .vh-st-pill');
  if (!p) return {{ sec: true, pill: false }};
  const cs = getComputedStyle(p), pr = p.getBoundingClientRect(), sr = sp.getBoundingClientRect(),
    nr = s.querySelector('.vh-opp-who > .vh-opp-nm').getBoundingClientRect(), wr = s.querySelector('.vh-opp-who').getBoundingClientRect();
  return {{ sec: true, pill: true, text: p.textContent, title: p.title, aria: p.getAttribute('aria-label'),
    afterState: p.previousElementSibling === sp, inHead: pr.left >= wr.left - 1 && pr.right <= wr.right + 1 && pr.top >= wr.top - 1 && pr.bottom <= wr.bottom + 1,
    noOverlap: pr.left >= sr.right || pr.top >= sr.bottom, nameW: Math.round(nr.width), stNextToName: sr.left - nr.right < 20, color: cs.color, vis: pr.width > 0 && pr.height > 0 }}; }}"""
CHIP = f"""() => {{ const s = document.querySelector("{SEC}"), p = s && s.querySelector('.vh-opp-who > .vh-led-pill');
  const c = document.querySelector('#vh-presence .vh-pres-chip[data-op="{OP}"] > .vh-led-n'), a = document.querySelector('#vhm-stack .vhm-av .vh-led-n');
  const b = c || a, vis = (e) => !!e && e.getBoundingClientRect().width > 0 && getComputedStyle(e).display !== 'none';
  return {{ sec: !!s, pill: p ? p.textContent : null, chip: c ? c.textContent : null, chipVis: vis(c), av: a ? a.textContent : null, avVis: vis(a),
    title: c ? c.title : (document.querySelector('#vh-presence .vh-led-n') || {{}}).title || null,
    aria: (document.querySelector('#vh-presence .vh-led-n') || {{ getAttribute: () => null }}).getAttribute('aria-label'),
    bg: b ? getComputedStyle(b).backgroundColor : null }}; }}"""
WARM_BG = """() => { const t = document.createElement('i'); t.style.color = 'var(--vh-warm)'; document.body.appendChild(t);
  const c = getComputedStyle(t).color; t.remove(); return c; }"""
WARM = """() => { const t = document.createElement('i'); t.className = 'vh-opp-live'; document.getElementById('vh-opp-board').appendChild(t);
  const c = getComputedStyle(t).color; t.remove(); return c; }"""


def _led(page, obj: dict, sender: str = WORKER) -> None:
    _data(page, "vh.ledger_counts", obj, sender=sender)
    page.wait_for_timeout(150)


def _routes(page) -> None:
    _route(page)
    page.route("**/api/version", lambda r: r.fulfill(json={"server_commit": "unknown"}))
    page.route("**/api/room/watch-interval*", lambda r: r.fulfill(json={"owner": True, "interval_min": None}))
    page.route("**/api/room/watch-sessions*", lambda r: r.fulfill(json={"owner": True, "machines": []}))
    page.route("**/api/voices*", lambda r: r.fulfill(json={"voices": []}))


def run(shot_dir: str | None) -> int:
    srv, base = _serve()
    rows: list[tuple[str, bool, str]] = []

    def ck(name: str, ok: bool, detail: str = "") -> None:
        rows.append((name, bool(ok), detail[:600]))

    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        for width, height, theme in ((1280, 800, "dark"), (1280, 800, "light"), (390, 844, "dark"), (390, 844, "light")):
            tag = f"{'laptop' if width > 500 else 'handy'}-{theme}"
            ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": width, "height": height})
            ctx.add_init_script("try { if (!sessionStorage.getItem('vhx-led')) { sessionStorage.setItem('vhx-led', '1'); localStorage.clear(); }"
                                f" localStorage.setItem('vh-mode-v1', 'speech'); localStorage.setItem('vh-theme-v1', '{theme}'); }} catch (_) {{}}")
            page = ctx.new_page()
            errors: list[str] = []
            page.on("console", lambda m, errors=errors: errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e, errors=errors: errors.append(str(e)))
            _routes(page)

            def st(page=page):
                return page.evaluate(STATE)

            def shot(name, page=page, tag=tag):
                if shot_dir:
                    page.evaluate(f"() => {{ const s = document.querySelector(\"{SEC}\"); if (s) s.scrollIntoView({{ block: 'center' }}); }}")
                    page.screenshot(path=str(Path(shot_dir) / f"ledger-{tag}-{name}.png"))
            try:
                _setup(page, base)
                page.evaluate("() => vhOppSet('board', true)")
                page.wait_for_selector(SEC, timeout=6000)
                if width > 500:
                    page.mouse.move(2, 2)
                s = st()
                ck(f"{tag} no pill before packet", s.get("sec") and not s.get("pill"), json.dumps(s))
                _led(page, {"v": 1, "agent": OP, "n": 2, "kinds": ["board_stale", "question_not_decide", "secret_kind"]})
                s = st()
                warm = page.evaluate(WARM)
                ck(f"{tag} n=2 text", s.get("text") == "2 offene Posten", json.dumps(s, ensure_ascii=False))
                ck(f"{tag} n=2 tooltip", s.get("title") == "Board veraltet, Rückfrage ohne Entscheidungskarte", json.dumps(s, ensure_ascii=False))
                ck(f"{tag} n=2 aria", s.get("aria") == "2 offene Posten: Board veraltet, Rückfrage ohne Entscheidungskarte", str(s.get("aria")))
                ck(f"{tag} n=2 next to state pill", s.get("afterState") and s.get("vis") and s.get("inHead") and s.get("noOverlap"), json.dumps(s))
                ck(f"{tag} n=2 name not squeezed, state pill stays at name", s.get("nameW", 0) >= 80 and s.get("stNextToName"), json.dumps(s))
                ck(f"{tag} n=2 warm color like warnings", s.get("color") == warm, f"{s.get('color')} vs {warm}")
                shot("n2")
                _led(page, {"v": 1, "agent": OP, "n": 1, "kinds": ["unanswered_turn"]})
                s = st()
                ck(f"{tag} n=1 singular", s.get("text") == "1 offener Posten" and s.get("title") == "Frage unbeantwortet", json.dumps(s, ensure_ascii=False))
                shot("n1")
                # ungültige Pakete: Zustand n=1 bleibt
                for bad in ({"v": 2, "agent": OP, "n": 5}, {"v": 1, "n": 5}, {"v": 1, "agent": "", "n": 5},
                            {"v": 1, "agent": OP, "n": -1}, {"v": 1, "agent": OP, "n": 2.5}, {"v": 1, "agent": OP, "n": "3"},
                            {"v": 1, "agent": OP, "n": True}):
                    _led(page, bad)
                _led(page, {"v": 1, "agent": OP, "n": 7, "kinds": []}, sender=OP)   # vom Agenten selbst
                page.evaluate("() => window.lkRoom.emit('DataReceived', new TextEncoder().encode('{kaputt'), window.lkRoom.remoteParticipants.get('agent-AJ_test1'), 0, 'vh.ledger_counts')")
                page.wait_for_timeout(150)
                s = st()
                ck(f"{tag} invalid ignored", s.get("text") == "1 offener Posten", json.dumps(s, ensure_ascii=False))
                _led(page, {"v": 1, "agent": OP, "n": 0, "kinds": []})
                s = st()
                ck(f"{tag} n=0 gone", s.get("sec") and not s.get("pill"), json.dumps(s))
                shot("n0")
                # Agent verlässt den Raum: kein Paket, Seite räumt selbst ab
                _led(page, {"v": 1, "agent": OP, "n": 3, "kinds": ["waiting_without_card"]})
                ck(f"{tag} n=3 before leave", st().get("text") == "3 offene Posten", json.dumps(st(), ensure_ascii=False))
                left = page.evaluate(f"() => {{ window.lkRoom._agentLeave('{OP}'); return true; }}")
                page.wait_for_timeout(300)
                page.evaluate(f"() => window.lkRoom._opJoin('{OP}', 'Claude Code')")
                _data(page, "operator.alive", {"alive": True, "idle_s": 1})
                _data(page, "operator.status", {"doing": "Wieder da", "open": [], "done": []})
                page.wait_for_selector(SEC, timeout=6000)
                s = st()
                ck(f"{tag} leave clears", left and s.get("sec") and not s.get("pill"), json.dumps(s))
                ov = page.evaluate("() => document.documentElement.scrollWidth - window.innerWidth")
                ck(f"{tag} no overflow", ov <= 0, str(ov))
                ck(f"{tag} console", not errors, json.dumps(errors)[:300])
            finally:
                ctx.close()

        # Ohne Statusboard-Karte (kein Board, typisch board_stale): Zähler am Teilnehmer-Chip bzw. Handy-Avatar
        for width, height, theme in ((1280, 800, "dark"), (1280, 800, "light"), (390, 844, "dark"), (390, 844, "light")):
            phone = width < 500
            tag = f"{'handy' if phone else 'laptop'}-{theme}"
            ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": width, "height": height})
            ctx.add_init_script("try { if (!sessionStorage.getItem('vhx-ledc')) { sessionStorage.setItem('vhx-ledc', '1'); localStorage.clear(); }"
                                f" localStorage.setItem('vh-mode-v1', 'speech'); localStorage.setItem('vh-theme-v1', '{theme}'); }} catch (_) {{}}")
            page = ctx.new_page()
            errors = []
            page.on("console", lambda m, errors=errors: errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e, errors=errors: errors.append(str(e)))
            _routes(page)

            def cs(page=page):
                return page.evaluate(CHIP)

            def cshot(name, page=page, tag=tag):
                if shot_dir:
                    page.screenshot(path=str(Path(shot_dir) / f"ledger-chip-{tag}-{name}.png"))
            try:
                _start_call(page, base)
                page.evaluate(f"() => window.lkRoom._opJoin('{OP}', 'Claude Code')")
                _data(page, "operator.alive", {"alive": True, "idle_s": 1})
                page.evaluate("() => vhOppSet('board', true)")
                page.wait_for_function(f"() => !!document.querySelector('#vh-presence .vh-pres-chip[data-op=\"{OP}\"].in')", timeout=6000)
                if not phone:
                    page.mouse.move(2, 2)
                _led(page, {"v": 1, "agent": OP, "n": 2, "kinds": ["board_stale", "unanswered_turn", "secret_kind"]})
                page.wait_for_timeout(700)   # Handy-Kopf rendert gebündelt
                s = cs()
                lab = "2 offene Posten: Board veraltet, Frage unbeantwortet"
                ck(f"chip {tag} no card, no pill", not s["sec"] and not s["pill"], json.dumps(s))
                if phone:
                    ck(f"chip {tag} avatar counter", s["av"] == "2" and s["avVis"], json.dumps(s, ensure_ascii=False))
                else:
                    ck(f"chip {tag} chip counter", s["chip"] == "2" and s["chipVis"], json.dumps(s, ensure_ascii=False))
                ck(f"chip {tag} tooltip+aria", s["title"] == lab and s["aria"] == lab, json.dumps(s, ensure_ascii=False))
                ck(f"chip {tag} warm like pill", s["bg"] == page.evaluate(WARM_BG), f"{s['bg']}")
                cshot("n2")
                # Agent bekommt eine Karte: Hinweis wandert dorthin, nie an beiden Stellen
                _data(page, "operator.status", {"doing": "Baut das Board", "open": [], "done": []})
                page.wait_for_timeout(700)
                s = cs()
                ck(f"chip {tag} moves to card", s["sec"] and s["pill"] == "2 offene Posten" and s["chip"] is None and s["av"] is None, json.dumps(s, ensure_ascii=False))
                if shot_dir:
                    page.evaluate(f"() => {{ const x = document.querySelector(\"{SEC}\"); if (x) x.scrollIntoView({{ block: 'center' }}); }}")
                cshot("card")
                # Wiederkehr ohne Board: wieder am Chip; n=0 räumt ab; Verlassen räumt ab
                page.evaluate(f"() => {{ window.lkRoom._agentLeave('{OP}'); }}")
                page.wait_for_timeout(300)
                page.evaluate(f"() => window.lkRoom._opJoin('{OP}', 'Claude Code')")
                _data(page, "operator.alive", {"alive": True, "idle_s": 1})
                _led(page, {"v": 1, "agent": OP, "n": 1, "kinds": ["board_stale"]})
                page.wait_for_timeout(700)
                s = cs()
                ck(f"chip {tag} n=1 on chip again", (s["av"] if phone else s["chip"]) == "1" and s["title"] == "1 offener Posten: Board veraltet" and not s["pill"],
                   json.dumps(s, ensure_ascii=False))
                cshot("n1")
                _led(page, {"v": 1, "agent": OP, "n": 0, "kinds": []})
                page.wait_for_timeout(700)
                s = cs()
                ck(f"chip {tag} n=0 gone", s["chip"] is None and s["av"] is None, json.dumps(s))
                _led(page, {"v": 1, "agent": OP, "n": 3, "kinds": []})
                page.evaluate(f"() => {{ window.lkRoom._agentLeave('{OP}'); }}")
                page.wait_for_timeout(700)
                s = cs()
                ck(f"chip {tag} leave clears", s["chip"] is None and s["av"] is None and not page.evaluate("() => !!document.querySelector('.vh-led-n')"), json.dumps(s))
                ov = page.evaluate("() => document.documentElement.scrollWidth - window.innerWidth")
                ck(f"chip {tag} no overflow", ov <= 0, str(ov))
                ck(f"chip {tag} console", not errors, json.dumps(errors)[:300])
            finally:
                ctx.close()

        # Englisch über die vorhandene i18n
        ctx = browser.new_context(permissions=["microphone"], locale="en-US", viewport={"width": 1280, "height": 800})
        ctx.add_init_script("try { if (!sessionStorage.getItem('vhx-led')) { sessionStorage.setItem('vhx-led', '1'); localStorage.clear(); }"
                            " localStorage.setItem('vh-mode-v1', 'speech'); } catch (_) {}")
        page = ctx.new_page()
        errors = []
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e: errors.append(str(e)))
        _routes(page)
        _setup(page, base)
        page.evaluate("() => vhLangApply('en')")
        page.evaluate("() => vhOppSet('board', true)")
        page.wait_for_selector(SEC, timeout=6000)
        page.mouse.move(2, 2)
        _led(page, {"v": 1, "agent": OP, "n": 2, "kinds": ["board_stale", "unanswered_turn", "question_not_decide", "waiting_without_card"]})
        s = page.evaluate(STATE)
        ck("en n=2", s.get("text") == "2 open items" and s.get("title")
           == "board out of date, question unanswered, question without decision card, waiting without card", json.dumps(s))
        if shot_dir:
            page.screenshot(path=str(Path(shot_dir) / "ledger-laptop-en-n2.png"))
        _led(page, {"v": 1, "agent": OP, "n": 1, "kinds": []})
        s = page.evaluate(STATE)
        ck("en n=1", s.get("text") == "1 open item" and s.get("title") == "", json.dumps(s))
        ck("en console", not errors, json.dumps(errors)[:300])
        ctx.close()
        browser.close()
    srv.shutdown()
    for n, ok, d in rows:
        print(("PASS " if ok else "FAIL ") + n + ("" if ok else "  " + d))
    print(f"{sum(ok for _, ok, _ in rows)}/{len(rows)} PASS")
    return 0 if all(ok for _, ok, _ in rows) else 1


if __name__ == "__main__":
    sys.exit(run(sys.argv[1] if len(sys.argv) > 1 else None))
