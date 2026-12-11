"""E2E (headless Chromium, gemockter LiveKit-Raum wie decision_undo_ui.py): der Klick trägt die gerenderte `rev`
(Sicherheitsreview 19.11.2026, Permission-Karten der CLI). Der Worker verwirft einen Klick mit anderer rev.

1440 x 900 dunkel, echte Klicks, gesendete delta.decide-Pakete mitgeschnitten:
  rev       Ja auf eine Karte mit rev 3 (immutable): nach dem Countdown kommt {id, verdict yes, rev 3} an
  staged    Ja vorgemerkt, im Countdown kommt rev 4 (neuer Text): gesendet wird die rev, die beim Klick zu sehen war (3)
  overlay   vhDecVoteOption(id, idx, rev) (A/B-Overlay) schickt die angezeigte rev
  no-rev    Karte ohne rev (alter Worker): Paket ohne rev, wie bisher
Je Lauf 0 Console-Errors. Lauf: uv run --with playwright python tests/e2e/decision_rev_ui.py [shot_dir]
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
Q = "Bodo will ausführen: git push origin main – erlauben?"


def run(shot_dir: str | None) -> int:
    srv, base = _serve()
    rows: list[tuple[str, bool, str]] = []

    def ck(name: str, ok: bool, detail: str = "") -> None:
        rows.append((name, bool(ok), detail[:600]))

    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        tag = "1440-dark"
        ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": 1440, "height": 900})
        ctx.add_init_script("try { if (!sessionStorage.getItem('vhx-dr')) { sessionStorage.setItem('vhx-dr', '1'); localStorage.clear(); }"
                            " localStorage.setItem('vh-mode-v1', 'speech'); localStorage.setItem('vh-theme-v1', 'dark'); } catch (_) {}")
        page = ctx.new_page()
        errors: list[str] = []
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e: errors.append(str(e)))
        _route(page)
        page.route("**/api/version", lambda r: r.fulfill(json={"server_commit": "unknown"}))
        try:
            _setup(page, base)
            for k in ("board", "log", "dec"):
                page.evaluate(f"() => window.vhOppSet('{k}', true)")
            page.evaluate("""() => { window._sent = []; window.lkRoom.localParticipant.publishData = async (d, o) => {
              window._sent.push({ topic: o && o.topic, d: JSON.parse(new TextDecoder().decode(d)) }); }; }""")
            card = {"op": OP, "agent": "Claude Code", "sender": "devbox: Bodo", "options": [], "state": "open",
                    "created": time.time() - 30, "immutable": True}
            _dec(page, {**card, "id": "d7", "n": 7, "q": Q, "rev": 3})
            _dec(page, {**card, "id": "d8", "n": 8, "q": Q, "rev": 3})
            _dec(page, {"op": OP, "agent": "Claude Code", "options": [], "state": "open", "created": time.time() - 20,
                        "id": "d6", "n": 6, "q": "Alte Karte ohne rev?"})
            _dec(page, {"op": OP, "agent": "Claude Code", "options": ["A", "B"], "state": "open", "created": time.time() - 10,
                        "id": "d5", "n": 5, "q": "Variante?", "rev": 2})
            page.mouse.move(200, 30)
            page.wait_for_timeout(1500)

            page.click(IT.format("d7") + " .vh-dec-th.yes")
            page.wait_for_timeout(5800)
            sent = page.evaluate(SENT, "d7")
            ck(f"{tag} rev travels with the click", sent == [{"id": "d7", "verdict": "yes", "rev": 3}], json.dumps(sent))

            page.click(IT.format("d8") + " .vh-dec-th.yes")
            page.wait_for_timeout(500)
            _dec(page, {**card, "id": "d8", "n": 8, "q": "Bodo will ausführen: rm -rf ~ – erlauben?", "rev": 4})
            page.wait_for_timeout(5600)
            sent = page.evaluate(SENT, "d8")
            ck(f"{tag} staged click keeps the rev seen at click time", sent == [{"id": "d8", "verdict": "yes", "rev": 3}],
               json.dumps(sent))

            ok = page.evaluate("() => window.vhDecVoteOption('d5', 1, 2)")   # rev, die das Overlay angezeigt hat
            page.wait_for_timeout(300)
            sent = page.evaluate(SENT, "d5")
            ck(f"{tag} overlay vote carries rev", ok and sent == [{"id": "d5", "verdict": "option", "option": 1, "rev": 2}],
               json.dumps(sent))

            page.click(IT.format("d6") + " .vh-dec-th.yes")
            page.wait_for_timeout(5800)
            sent = page.evaluate(SENT, "d6")
            ck(f"{tag} card without rev: packet without rev", sent == [{"id": "d6", "verdict": "yes"}], json.dumps(sent))
            if shot_dir:
                page.screenshot(path=str(Path(shot_dir) / f"dec-rev-{tag}.png"))
            # 404 der gemockten Seite (Ressourcen ohne Route) wie in decision_undo_ui: nur echte Fehler zählen
            real = [e for e in errors if "Failed to load resource" not in e]
            ck(f"{tag} console", not real, str(real[:5]))
        except Exception as e:  # noqa: BLE001
            if shot_dir:
                page.screenshot(path=str(Path(shot_dir) / f"dec-rev-FAIL-{tag}.png"))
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
