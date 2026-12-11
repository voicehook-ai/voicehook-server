"""E2E (headless Chromium, gemockter LiveKit-Raum wie panel_max_ui.py): die ganze Call-Seite per
Stimme (Delta) und per Agent steuern (delta.ui v2, uicmd.py, Produktentscheidung 19.10.2026 abends).

Desktop 1440 x 900 (dunkel und hell), Agent "Claude Code" + Helfer "mac: vh-ring" (Voicehook) und
"mac: Produkt Review" (Produkt), Board/Aktivität/Entscheidungen mit Inhalt:
  foreign   v2-Paket von einem anderen Browser -> ignoriert
  window    dec large (Delta) -> offen und groß; dec min; board close; log open; wrap min/medium
  layout    thirds (Agent) -> vhTiles-Vorlage; bigmid zurück
  move      log -> r (Agent): Zuordnung im Raster; move log tl wechselt auf quarters
  focus     voicehook: nur Voicehook-Sektionen offen (in Board, Aktivität, Entscheidungen), Chip
            "Nur Projekt Voicehook" sichtbar; Klick auf eine Sektion klappt nur sie um; Chip-Klick hebt den
            Fokus auf (alle offen); focus all ebenso; `project` im Paket schlägt den Namen
  cards     window cards open -> Karten-Großansicht
Je Lauf 0 Console-Errors, kein horizontaler Scroll. Screenshots uictl-*.png in shot_dir.
Lauf: uv run --with playwright python tests/e2e/ui_control_ui.py [shot_dir]  (Exit 0 = grün)
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))

from operator_alive_ui import _route, _serve, _start_call  # noqa: E402

WORKER = "agent-AJ_test1"
OP = "claude-qwpnb35local-eb67"
VH, SE, MISC = "mac: vh-ring", "mac: Produkt Review", "mac: Notizen"

SECS_JS = """(pid) => { const b = document.querySelector('#' + pid + ' .vh-opp-body'); if (!b) return null;
  return [...b.querySelectorAll('.vh-opp-sec')].map(s => [((s.querySelector('.vh-opp-nm') || {}).textContent || '')
    .replace(/^[▾▸]/, '').split(' · ')[0], !s.classList.contains('vh-sec-shut')]); }"""


def _data(page, topic: str, obj: dict, sender: str = WORKER) -> None:
    page.evaluate(f"() => window.lkRoom._data({json.dumps(sender)}, {json.dumps(topic)}, {json.dumps(obj)})")


def _ui(page, obj: dict, sender: str = WORKER) -> None:
    _data(page, "delta.ui", {"v": 2, **obj, "via": "voice" if sender == WORKER else "agent"}, sender)
    page.wait_for_timeout(250)


def run(shot_dir: str | None) -> int:
    srv, base = _serve()
    fails: list[str] = []

    def ck(name: str, ok: bool, detail: str = "") -> None:
        print(("PASS " if ok else "FAIL ") + name + (f"  {detail[:400]}" if detail and not ok else ""))
        if not ok:
            fails.append(name)

    try:
        with sync_playwright() as pw:
            br = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
            for theme in ("dark", "light"):
                tag = theme
                ctx = br.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": 1440, "height": 900})
                ctx.add_init_script(f"try {{ if (!sessionStorage.getItem('vhx-ui')) {{ sessionStorage.setItem('vhx-ui', '1');"
                                    f" localStorage.clear(); }} localStorage.setItem('vh-mode-v1', 'speech');"
                                    f" localStorage.setItem('vh-theme-v1', '{theme}'); }} catch (_) {{}}")
                page = ctx.new_page()
                errs: list[str] = []
                page.on("console", lambda m, errs=errs: errs.append(m.text) if m.type == "error" else None)
                page.on("pageerror", lambda e, errs=errs: errs.append(str(e)))
                _route(page)
                page.route("**/api/version", lambda r: r.fulfill(json={"server_commit": "unknown"}))
                _start_call(page, base)
                page.evaluate(f"() => window.lkRoom._opJoin('{OP}', 'Claude Code')")
                _data(page, "operator.alive", {"alive": True, "idle_s": 1}, OP)
                _data(page, "operator.status", {"doing": "Koordiniert", "open": ["PR reviewen"], "done": []}, OP)
                for sub, doing in ((VH, "Ring-Satelliten"), (SE, "Onboarding-Review"), (MISC, "Notizen ordnen")):
                    _data(page, "operator.status", {"sub": sub, "doing": doing, "open": ["Tests"], "done": []}, OP)
                lines = [f"10:00:0{i} relay: Helfer {s}: Schritt {i}" for i, s in enumerate((VH, SE, VH, SE))]
                _data(page, "operator.activity", {"lines": lines + ["10:00:09 Bash: Tests"], "op": OP}, OP)
                now = time.time()
                for i, (snd, q) in enumerate(((VH, "Ring-PR mergen?"), (SE, "Onboarding live?"))):
                    _data(page, "delta.decisions", {"op": "upsert", "item": {
                        "id": f"d{i + 1}", "n": i + 1, "op": OP, "agent": "Claude Code", "sender": snd, "q": q,
                        "options": [], "state": "open", "created": now - 60 + i}})
                page.wait_for_timeout(600)

                # foreign: ein anderer Browser darf nichts
                page.evaluate("() => { const p = { identity: 'user-y', name: 'Gast', attributes: {}, kind: 'STANDARD',"
                              " trackPublications: new Map(), audioTrackPublications: new Map() };"
                              " window.lkRoom.remoteParticipants.set('user-y', p); window.lkRoom.emit('ParticipantConnected', p); }")
                _ui(page, {"cmd": "layout", "preset": "thirds"}, "user-y")
                ck(f"{tag} foreign ignored", page.evaluate("() => window.vhTiles.state().p") == "bigmid",
                   page.evaluate("() => window.vhTiles.state().p"))

                # window (Delta)
                _ui(page, {"cmd": "window", "win": "dec", "state": "large"})
                st = page.evaluate("() => [!document.getElementById('vh-opp-dec').hidden, window.vhPanMode('dec'), window.vhPanMax()]")
                ck(f"{tag} dec large", st == [True, "expanded", "dec"], json.dumps(st))
                if shot_dir:
                    page.screenshot(path=str(Path(shot_dir) / f"uictl-dec-large-{tag}.png"))
                _ui(page, {"cmd": "window", "win": "dec", "state": "min"})
                ck(f"{tag} dec min", page.evaluate("() => window.vhPanMode('dec')") == "min")
                _ui(page, {"cmd": "window", "win": "dec", "state": "medium"})
                _ui(page, {"cmd": "window", "win": "log", "state": "open"}, OP)
                _ui(page, {"cmd": "window", "win": "board", "state": "open"}, OP)
                vis = page.evaluate("() => ['board', 'log', 'dec'].map(k => !document.getElementById('vh-opp-' + k).hidden)")
                ck(f"{tag} panels open (agent)", vis == [True, True, True], json.dumps(vis))
                _ui(page, {"cmd": "window", "win": "board", "state": "close"})
                ck(f"{tag} board close", page.evaluate("() => document.getElementById('vh-opp-board').hidden") is True)
                _ui(page, {"cmd": "window", "win": "board", "state": "open"})
                _ui(page, {"cmd": "window", "win": "wrap", "state": "min"})
                ck(f"{tag} wrap min", page.evaluate("() => document.body.classList.contains('vh-transcript-min')"))
                _ui(page, {"cmd": "window", "win": "wrap", "state": "medium"})
                ck(f"{tag} wrap medium", not page.evaluate("() => document.body.classList.contains('vh-transcript-min')"))

                # layout + move (Agent)
                _ui(page, {"cmd": "layout", "preset": "thirds"}, OP)
                ck(f"{tag} layout thirds", page.evaluate("() => window.vhTiles.state().p") == "thirds")
                _ui(page, {"cmd": "move", "win": "log", "slot": "r"}, OP)
                m = page.evaluate("() => window.vhTiles.info()")
                ck(f"{tag} move log r", bool(m) and m["map"].get("log") == "r", json.dumps(m))
                if shot_dir:
                    page.screenshot(path=str(Path(shot_dir) / f"uictl-thirds-{tag}.png"))
                _ui(page, {"cmd": "move", "win": "log", "slot": "tl"}, OP)
                m = page.evaluate("() => window.vhTiles.info()")
                ck(f"{tag} move tl -> quarters", bool(m) and m["preset"] == "quarters" and m["map"].get("log") == "tl", json.dumps(m))
                _ui(page, {"cmd": "layout", "preset": "bigmid"})

                # focus
                _ui(page, {"cmd": "focus", "project": "voicehook"})
                b = page.evaluate(SECS_JS, "vh-opp-board")
                lg = page.evaluate(SECS_JS, "vh-opp-log")
                dc = page.evaluate(SECS_JS, "vh-opp-dec")
                ok_b = dict(b or []).get("vh-ring") is True and dict(b).get("Produkt Review") is False and dict(b).get("Notizen") is False
                ck(f"{tag} focus board", ok_b, json.dumps(b, ensure_ascii=False))
                ck(f"{tag} focus log", dict(lg or []).get("vh-ring") is True and dict(lg).get("Produkt Review") is False,
                   json.dumps(lg, ensure_ascii=False))
                ck(f"{tag} focus dec", dict(dc or []).get("vh-ring") is True and dict(dc).get("Produkt Review") is False,
                   json.dumps(dc, ensure_ascii=False))
                chip = page.evaluate("() => { const c = document.getElementById('vh-focus-chip'); return [!c.hidden, c.textContent.trim()]; }")
                ck(f"{tag} focus chip", chip == [True, "Nur Projekt Voicehook"], json.dumps(chip, ensure_ascii=False))
                if shot_dir:
                    page.screenshot(path=str(Path(shot_dir) / f"uictl-focus-{tag}.png"))
                # Klick auf eine fremde Sektion: nur sie geht auf
                page.evaluate("() => document.querySelector(\"#vh-opp-board .vh-opp-sec[data-helper='mac: Produkt Review'] [data-sec]\").click()")
                b = dict(page.evaluate(SECS_JS, "vh-opp-board"))
                ck(f"{tag} focus click one", b.get("Produkt Review") is True and b.get("Notizen") is False, json.dumps(b, ensure_ascii=False))
                # `project` im Paket schlägt den Namen: Notizen gehört zu Voicehook
                _data(page, "operator.status", {"sub": MISC, "doing": "Notizen ordnen", "open": [], "done": [], "project": "voicehook"}, OP)
                page.wait_for_timeout(300)
                b = dict(page.evaluate(SECS_JS, "vh-opp-board"))
                ck(f"{tag} focus project field", b.get("Notizen") is True, json.dumps(b, ensure_ascii=False))
                page.click("#vh-focus-chip")
                page.wait_for_timeout(200)
                b = page.evaluate(SECS_JS, "vh-opp-board")
                ck(f"{tag} chip clears focus", all(o for _n, o in b) and page.evaluate("() => document.getElementById('vh-focus-chip').hidden"),
                   json.dumps(b, ensure_ascii=False))
                _ui(page, {"cmd": "focus", "project": "produkt"}, OP)
                _ui(page, {"cmd": "focus", "project": "all"})
                ck(f"{tag} focus all", page.evaluate("() => document.getElementById('vh-focus-chip').hidden"))

                # ring an/aus (#496)
                _ui(page, {"cmd": "window", "win": "ring", "state": "close"})
                ck(f"{tag} ring off", page.evaluate("() => window.vhRingIsOn()") is False)
                _ui(page, {"cmd": "window", "win": "ring", "state": "open"}, OP)
                ck(f"{tag} ring on", page.evaluate("() => window.vhRingIsOn()") is True)
                # cards
                _ui(page, {"cmd": "window", "win": "cards", "state": "open"}, OP)
                ck(f"{tag} no h-scroll", page.evaluate("() => document.documentElement.scrollWidth <= innerWidth"))
                ck(f"{tag} console", not errs, "; ".join(errs[:3]))
                ctx.close()
            br.close()
    finally:
        srv.shutdown()
    print("GRÜN" if not fails else f"ROT: {len(fails)} Fehler")
    return 0 if not fails else 1


if __name__ == "__main__":
    sys.exit(run(sys.argv[1] if len(sys.argv) > 1 else None))
