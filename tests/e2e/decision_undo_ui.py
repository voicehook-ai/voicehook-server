"""E2E (headless Chromium, gemockter LiveKit-Raum wie panel_stale_ui.py): Sende-Countdown der Entscheidungen
(Produktentscheidung 19.10.2026: "läuft der Countdown trotzdem auf null und schickt trotzdem ab"; "muss sofort abbrechen, wenn ich
da wieder draufklick").

1440 x 900 dunkel und hell, echte Klicks, gesendete delta.decide-Pakete mitgeschnitten:
  replace   Option A, im Countdown Option B: nach Ablauf kommt nur B an; B ist vorgemerkt (gestrichelt, "sendet in N s")
  again     Ja und gleich noch einmal Ja: sofort abgebrochen, nichts kommt an, Knopf wieder unmarkiert
  cancel    Nein, dann "Abbrechen": nichts kommt an
  text      eigene Antwort (Enter), im Countdown Ja: nur Ja kommt an
  change    beantwortete eigene Frage (fest): "Antwort ändern", Ja -> kommt als change: true an
Je Lauf 0 Console-Errors. Lauf: uv run --with playwright python tests/e2e/decision_undo_ui.py [shot_dir]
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


def run(shot_dir: str | None) -> int:
    srv, base = _serve()
    rows: list[tuple[str, bool, str]] = []

    def ck(name: str, ok: bool, detail: str = "") -> None:
        rows.append((name, bool(ok), detail[:600]))

    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        for theme in ("dark", "light"):
            tag = f"1440-{theme}"
            ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": 1440, "height": 900})
            ctx.add_init_script(f"try {{ if (!sessionStorage.getItem('vhx-du')) {{ sessionStorage.setItem('vhx-du', '1'); localStorage.clear(); }}"
                                f" localStorage.setItem('vh-mode-v1', 'speech'); localStorage.setItem('vh-theme-v1', '{theme}'); }} catch (_) {{}}")
            page = ctx.new_page()
            errors: list[str] = []
            page.on("console", lambda m, errors=errors: errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e, errors=errors: errors.append(str(e)))
            _route(page)
            page.route("**/api/version", lambda r: r.fulfill(json={"server_commit": "unknown"}))
            try:
                _setup(page, base)
                for k in ("board", "log", "dec"):
                    page.evaluate(f"() => window.vhOppSet('{k}', true)")
                page.evaluate("""() => { window._sent = []; window.lkRoom.localParticipant.publishData = async (d, o) => {
                  window._sent.push({ topic: o && o.topic, d: JSON.parse(new TextDecoder().decode(d)) }); }; }""")
                page.mouse.move(200, 30)
                page.wait_for_timeout(1200)

                # replace: A, dann B
                page.click(IT.format("d2") + " .vh-dec-opt >> nth=0")
                page.wait_for_timeout(1200)
                page.click(IT.format("d2") + " .vh-dec-opt >> nth=1")
                page.wait_for_timeout(300)
                pend = page.evaluate(f"""() => {{ const b = document.querySelectorAll("{IT.format('d2')} .vh-dec-opt");
                  const u = document.querySelector("{IT.format('d2')} .vh-dec-undo"); return [b[0].className, b[1].className, u ? u.textContent : null]; }}""")
                if shot_dir:
                    page.screenshot(path=str(Path(shot_dir) / f"dec-undo-pending-{tag}.png"))
                early = page.evaluate(SENT, "d2")
                page.wait_for_timeout(5600)
                sent = page.evaluate(SENT, "d2")
                ck(f"{tag} replace: only B arrives", not early and sent == [{"id": "d2", "verdict": "option", "option": 1}]
                   and "pend" in pend[1] and "pend" not in pend[0] and "sel" not in pend[0] and bool(pend[2] and "sendet in" in pend[2]),
                   json.dumps([pend, early, sent], ensure_ascii=False))

                # again: Ja, Ja
                page.click(IT.format("d1") + " .vh-dec-th.yes")
                page.wait_for_timeout(600)
                page.click(IT.format("d1") + " .vh-dec-th.yes")
                page.wait_for_timeout(300)
                cls = page.evaluate(f"() => document.querySelector(\"{IT.format('d1')} .vh-dec-th.yes\").className")
                page.wait_for_timeout(5600)
                ck(f"{tag} same button again cancels", page.evaluate(SENT, "d1") == [] and "pend" not in cls and "sel" not in cls, cls)

                # cancel: Nein, Abbrechen
                page.click(IT.format("d4") + " .vh-dec-th.no")
                page.wait_for_timeout(500)
                page.click(IT.format("d4") + " .vh-dec-cancel")
                page.wait_for_timeout(5600)
                ck(f"{tag} cancel sends nothing", page.evaluate(SENT, "d4") == [], json.dumps(page.evaluate(SENT, "d4")))

                # text, dann Ja
                page.click(IT.format("d1") + " .vh-dec-own-in")
                page.keyboard.type("lieber morgen")
                page.keyboard.press("Enter")
                page.wait_for_timeout(800)
                page.click(IT.format("d1") + " .vh-dec-th.yes")
                page.wait_for_timeout(5800)
                ck(f"{tag} text replaced by yes", page.evaluate(SENT, "d1") == [{"id": "d1", "verdict": "yes"}], json.dumps(page.evaluate(SENT, "d1")))

                # change: eigene beantwortete Frage, fest
                me = page.evaluate("() => window.lkRoom.localParticipant.identity")
                _dec(page, {"id": "d4", "n": 4, "op": OP, "agent": "Claude Code", "sender": "laptop-01: Produkt Review", "q": "Doku gleich mitziehen?",
                            "options": [], "state": "decided", "verdict": "no", "by": "Du", "by_id": me, "at": time.time() - 120,
                            "locked": True, "created": time.time() - 300})
                page.mouse.move(200, 30)
                page.wait_for_timeout(2600)
                page.click("#vh-opp-dec .vh-dec-done-hd")
                page.wait_for_timeout(300)
                page.click(IT.format("d4") + " .vh-dec-editb")
                page.wait_for_timeout(300)
                page.click(IT.format("d4") + " .vh-dec-th.yes")
                page.wait_for_timeout(5800)
                ck(f"{tag} change answer later", page.evaluate(SENT, "d4") == [{"id": "d4", "verdict": "yes", "change": True}],
                   json.dumps(page.evaluate(SENT, "d4")))
                ck(f"{tag} console", not errors, str(errors[:5]))
            except Exception as e:  # noqa: BLE001
                if shot_dir:
                    page.screenshot(path=str(Path(shot_dir) / f"dec-undo-FAIL-{tag}.png"))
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
