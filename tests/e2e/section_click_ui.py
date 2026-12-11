"""E2E (headless Chromium, gemockter LiveKit-Raum wie window_layout_ui.py): Sektionsköpfe klappen per echtem Klick,
auch während Pakete eintreffen (gemeldet 19.10.2026: "Klick auf Sektionsköpfe scheint kaputt").

1440 x 900 dunkel; Board, Aktivität, Entscheidungen offen. Je Panel 4 echte Klicks (mouse down, 150 ms halten, up) auf
den Kopf der zweiten Sektion, während alle 40 ms ein Status-, Aktivitäts- bzw. Entscheidungs-Paket eintrifft: jeder
Klick schaltet zu/auf. Danach ohne Pakete ebenso. 0 Console-Errors.
Lauf: uv run --with playwright python tests/e2e/section_click_ui.py  (Exit 0 = grün)
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))

from operator_alive_ui import _route, _serve  # noqa: E402
from panel_max_ui import OP  # noqa: E402
from window_layout_ui import _setup  # noqa: E402

# Sektion über ihre Kennung (data-sec), nicht über die Lage: Board und Aktivität sortieren nach Aktualität um
SHUT = """([pid, id]) => { const h = [...document.querySelectorAll('#' + pid + ' .vh-opp-body [data-sec]')].find(x => x.dataset.sec === id);
  return h ? (h.closest('.vh-opp-sec').classList.contains('vh-sec-shut') ? 1 : 0) : -1; }"""
HEAD = """(pid) => { const s = document.querySelectorAll('#' + pid + ' .vh-opp-body > .vh-opp-sec')[1]; if (!s) return null;
  const w = s.querySelector('.vh-opp-who'), r = w.querySelector('.vh-opp-nm').getBoundingClientRect();
  return [r.left + r.width / 2, r.top + r.height / 2, w.dataset.sec]; }"""
STREAM = """([pid, op]) => { let i = 0; window.__st = setInterval(() => { i++;
  if (pid === 'vh-opp-board') window.lkRoom._data(op, 'operator.status', { doing: 'Schritt ' + i, open: ['A' + (i % 3)], done: [] });
  else if (pid === 'vh-opp-log') window.lkRoom._data(op, 'operator.activity', { lines: ['10:00:' + String(i % 60).padStart(2, '0') + ' Bash: Lauf ' + i], op });
  else window.lkRoom._data('agent-AJ_test1', 'delta.decisions', { op: 'upsert', item: { id: 'dz', n: 99, op, agent: 'Claude Code', q: 'Frage ' + i, options: [], state: 'open', created: Date.now() / 1000 } });
}, 40); }"""


def run() -> int:
    srv, base = _serve()
    rows: list[tuple[str, bool, str]] = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": 1440, "height": 900})
        ctx.add_init_script("try { localStorage.clear(); localStorage.setItem('vh-mode-v1', 'speech'); } catch (_) {}")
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
            page.mouse.move(200, 30)
            page.wait_for_timeout(1300)
            for pid in ("vh-opp-board", "vh-opp-log", "vh-opp-dec"):
                for load in (True, False):
                    if load:
                        page.evaluate(STREAM, [pid, OP])
                    ok, trail = 0, []
                    for _ in range(4):
                        # erst in das Panel zeigen (ab dann sortiert nichts mehr unter dem Zeiger um), dann zielen
                        pb = page.evaluate(f"() => {{ const r = document.getElementById('{pid}').getBoundingClientRect(); return [r.left + 20, r.bottom - 20]; }}")
                        page.mouse.move(pb[0], pb[1])
                        page.wait_for_timeout(300)
                        xy = page.evaluate(HEAD, pid)
                        s0 = page.evaluate(SHUT, [pid, xy[2]])
                        page.mouse.move(xy[0], xy[1])
                        page.mouse.down()
                        time.sleep(0.15)
                        page.mouse.up()
                        page.wait_for_timeout(250)
                        page.mouse.move(200, 30)
                        s1 = page.evaluate(SHUT, [pid, xy[2]])
                        trail.append([xy[2], s0, s1])
                        ok += int(s0 in (0, 1) and s1 in (0, 1) and s0 != s1)
                        page.wait_for_timeout(2300)   # Halten nach dem Verlassen vorbei
                    if load:
                        page.evaluate("() => clearInterval(window.__st)")
                    rows.append((f"{pid} {'under load' if load else 'quiet'}", ok == 4, json.dumps(trail)))
            rows.append(("console", not errors, str(errors[:5])))
        except Exception as e:  # noqa: BLE001
            rows.append(("run", False, f"{e} | console={errors[:3]}"))
        finally:
            ctx.close()
        browser.close()
    srv.shutdown()
    for name, good, detail in rows:
        print(f"{'PASS' if good else 'FAIL'} {name}: {detail[:400]}")
    return 0 if rows and all(r[1] for r in rows) else 1


if __name__ == "__main__":
    sys.exit(run())
