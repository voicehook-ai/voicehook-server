"""E2E (headless Chromium, gemockter LiveKit-Raum wie operator_alive_ui.py): eine feste Sektion je
Absender in Aktivität, Status und Entscheidungen (Produktentscheidung 19.10.2026 abends, Solo-Call mit ~20
Helfern: "Zeilen blinken auf und verschwinden", nur "Claude Code" sichtbar).

Ablauf (1280x900, alle drei Panels offen; dazu 390 px Handy, Tab Aktivität)
  feed      Agent "Claude Code" schickt operator.activity als gleitenden 15-Zeilen-Schnappschuss
            (wie Bridge-Ring bzw. CLI-Relay): eigene Zeilen + Helfer "laptop-01: Produkt Review",
            "laptop-01: Ring-Lab", "devbox: Docs" (Docs läuft auf einem anderen Rechner). Nach 40 Zeilen ist der erste Helfer längst aus dem Schnappschuss gefallen.
  persist   alle 4 Sektionen in allen 3 Panels gleichzeitig, Reihenfolge Agent, dann Helfer nach
            erstem Auftreten (Aktivität: nach letzter Zeile, neueste oben); jede mit Name und Alter; die Zeilen des ersten Helfers stehen noch da
  names     Titel = Session-Name (`from`); Rechner des Relay-Tokens nur als dezenter Zusatz
            "· devbox", und nur, wenn er nicht der Rechner des Agenten ist (Identität
            claude-qwpnb35local-eb67 = Mac laptop-01); der Mac-Name steht nirgends (Produktentscheidung 19.10.)
  clear     Helfer leert sein Board: Sektion verschwindet (leere Sektionen erscheinen nicht)
  fold      Kopf antippen klappt die Sektion zu (aria-expanded=false), bleibt nach Neuaufbau zu
  toast     Einblendung einer Helfer-Zeile: "Helfer Produkt Review: ...", ohne Rechner
  console   0 Console-Errors
Lauf: uv run --with playwright python tests/e2e/per_session_sections_ui.py [shot_dir]  (Exit 0 = grün)
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))

from operator_alive_ui import _route, _serve, _start_call  # noqa: E402

OP = "claude-qwpnb35local-eb67"   # CLI-Identität <Marke>-<Rechner>-<hex4> auf dem Mac "laptop-01"
HELPERS = ["Produkt Review", "Ring-Lab", "Docs"]
HOST = {"Produkt Review": "laptop-01", "Ring-Lab": "laptop-01", "Docs": "devbox"}


def _k(name: str) -> str:
    return f"{HOST[name]}: {name}"

SECS_JS = """(pid) => { const b = document.querySelector('#' + pid + ' .vh-opp-body');
  return [...b.children].filter(s => s.classList.contains('vh-opp-sec')).map(s => {
    const who = s.querySelector('.vh-opp-who');
    const h = s.querySelector('.vh-opp-who .vh-opp-host');
    return { name: (s.querySelector('.vh-opp-nm') || {}).textContent || '', helper: s.dataset.helper || null,
             host: h ? h.textContent : null, hostOp: h ? getComputedStyle(h).opacity : null,
             age: !!who.querySelector('.vh-opp-age'), open: who.getAttribute('aria-expanded'), text: s.textContent }; }); }"""


def _data(page, topic: str, obj: dict, sender: str = OP) -> None:
    page.evaluate(f"() => window.lkRoom._data({json.dumps(sender)}, {json.dumps(topic)}, {json.dumps(obj)})")


def _dec(page, item: dict) -> None:
    _data(page, "delta.decisions", {"op": "upsert", "item": item}, sender="agent-AJ_test1")


def run(shot_dir: str | None) -> int:
    srv, base = _serve()
    rows: list[tuple[str, bool, str]] = []

    def ck(name: str, ok: bool, detail: str = "") -> None:
        rows.append((name, bool(ok), detail[:400]))

    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        for w, h, theme in ((1280, 900, "dark"), (1280, 900, "light"), (390, 844, "dark")):
            tag = f"{w}-{theme}"
            ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": w, "height": h})
            ctx.add_init_script(f"try {{ localStorage.setItem('vh-mode-v1', 'speech'); localStorage.setItem('vh-theme-v1', '{theme}'); }} catch (_) {{}}")
            page = ctx.new_page()
            errors: list[str] = []
            page.on("console", lambda m, errors=errors: errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e, errors=errors: errors.append(str(e)))
            _route(page)
            # der statische Testserver kennt /api/version nicht (sonst 404 in der Konsole)
            page.route("**/api/version", lambda r: r.fulfill(status=200, content_type="application/json",
                                                             body=json.dumps({"server_commit": "e2e"})))
            try:
                _start_call(page, base)
                page.evaluate(f"() => window.lkRoom._opJoin('{OP}', 'Claude Code')")
                _data(page, "operator.alive", {"alive": True, "idle_s": 1})
                # Status in umgekehrter Reihenfolge der Erwartung: Board sortiert nach letzter Änderung, neueste oben
                # (Produktentscheidung 19.10. abends); eindeutige Ankunftszeit je Stand
                for i, hname in reversed(list(enumerate(HELPERS))):
                    _data(page, "operator.status", {"sub": _k(hname), "doing": f"{hname}: Schritt {i + 1}",
                                                    "open": ["Tests"], "done": ["Setup"] if i else []})
                    page.wait_for_timeout(5)
                _data(page, "operator.status", {"doing": "Koordiniert die Helfer", "open": ["PR 460 reviewen"], "done": ["Relay live"]})
                # gleitender Schnappschuss: 40 Zeilen, Helfer 1 nur am Anfang
                lines = []
                for i in range(40):
                    if i < 3:
                        t = f"relay: Helfer {_k(HELPERS[0])}: PR 45{i} geöffnet"
                    elif i % 4 == 0:
                        t = f"Bash: Tests Lauf {i}"
                    else:
                        t = f"relay: Helfer {_k(HELPERS[1 + i % 2])}: Arbeitsschritt {i}"
                    lines.append(f"10:{i // 60:02d}:{i % 60:02d} {t}")
                    _data(page, "operator.activity", {"lines": lines[-15:], "op": OP})
                    page.wait_for_timeout(5)   # eindeutige Ankunftszeit je Zeile (Aktivität sortiert danach)
                    if i == 0 and w >= 500:   # Einblendung der ersten Helfer-Zeile: Session-Name, kein Rechner
                        page.wait_for_timeout(100)
                        ein = page.evaluate("() => { const t = document.querySelector('[data-kind=\"ein\"]'); return t ? t.textContent : ''; }")
                        ck(f"{tag} toast helper name", "Helfer Produkt Review: PR 450 geöffnet" in ein and "laptop-01" not in ein, ein)
                _dec(page, {"id": "d1", "n": 1, "op": OP, "agent": "Claude Code", "q": "Heute noch deployen?",
                            "options": [], "state": "open", "created": time.time() - 90})
                _dec(page, {"id": "d2", "n": 2, "op": OP, "agent": "Claude Code", "sender": _k("Ring-Lab"),
                            "q": "Ring-PR mergen?", "options": ["Ja, jetzt", "Nach Review"], "rec": 1,
                            "state": "open", "created": time.time() - 30})
                phone = w < 500
                for which in (["log"] if phone else ["board", "log", "dec"]):
                    page.evaluate(f"() => window.vhOppSet('{which}', true)")
                page.wait_for_timeout(1300)
                exp = ["Claude Code", "Produkt Review", "Ring-Lab", "Docs · devbox"]
                # Aktivität nach letzter Zeile, neueste oben (Produktentscheidung 19.10.): Docs (Zeile 39), Ring-Lab (38),
                # Agent (36), Produkt Review (nur Zeilen 0-2)
                exp_log = ["Docs · devbox", "Ring-Lab", "Claude Code", "Produkt Review"]
                for pid in (["vh-opp-log"] if phone else ["vh-opp-board", "vh-opp-log", "vh-opp-dec"]):
                    secs = page.evaluate(SECS_JS, pid)
                    names = [s["name"].lstrip("▾▸") for s in secs]
                    by = dict(zip(names, secs, strict=True))
                    # Entscheidungen: nur Absender mit offener Frage (Produktentscheidung 19.10., panel_max_ui.py)
                    dec = pid == "vh-opp-dec"
                    want = [exp[0], exp[2]] if dec else (exp_log if pid == "vh-opp-log" else exp)
                    ck(f"{tag} {pid} order", names == want, json.dumps(names, ensure_ascii=False))
                    if not dec:
                        ck(f"{tag} {pid} names", [by[n]["helper"] for n in exp[1:]] == [_k(x) for x in HELPERS]
                           and [by[n]["host"] for n in exp] == [None, None, None, " · devbox"]
                           and 0 < float(by["Docs · devbox"]["hostOp"]) < 1
                           and not any("laptop-01" in s["text"] for s in secs), json.dumps(secs, ensure_ascii=False))
                        ck(f"{tag} {pid} ages", all(s["age"] for s in secs), json.dumps([s["age"] for s in secs]))
                    else:
                        ck(f"{tag} dec ages", secs[0]["age"] and secs[1]["age"] and "Ring-PR" in secs[1]["text"]
                           and "Helfer Ring-Lab" in secs[1]["text"] and not any("laptop-01" in s["text"] for s in secs),
                           json.dumps(secs, ensure_ascii=False))
                    if pid == "vh-opp-log":
                        ck(f"{tag} log first helper kept", "PR 452 geöffnet" in by["Produkt Review"]["text"], by["Produkt Review"]["text"])
                        ck(f"{tag} log own lines", "Tests Lauf 36" in by["Claude Code"]["text"]
                           and "relay" not in by["Claude Code"]["text"], by["Claude Code"]["text"])
                if shot_dir:
                    page.screenshot(path=str(Path(shot_dir) / f"sections-{tag}.png"))
                if not phone:
                    _data(page, "operator.status", {"sub": _k("Docs"), "doing": "", "open": [], "done": []})
                    page.wait_for_timeout(300)
                    secs = page.evaluate(SECS_JS, "vh-opp-board")
                    # geleertes Board: Sektion verschwindet, bis wieder Inhalt kommt (Produktentscheidung 19.10.)
                    ck(f"{tag} cleared board hides section", len(secs) == 3 and all("Docs" not in x["name"] for x in secs),
                       json.dumps(secs, ensure_ascii=False))
                    page.click("#vh-opp-log .vh-opp-sec[data-helper='laptop-01: Ring-Lab'] .vh-opp-who")
                    page.wait_for_timeout(1300)
                    secs = page.evaluate(SECS_JS, "vh-opp-log")
                    by = {s["helper"]: s for s in secs}
                    rl, se = by[_k("Ring-Lab")], by[_k("Produkt Review")]
                    ck(f"{tag} fold", rl["open"] == "false" and "Arbeitsschritt" not in rl["text"]
                       and se["open"] == "true", json.dumps(secs, ensure_ascii=False))
                    if shot_dir:
                        page.screenshot(path=str(Path(shot_dir) / f"sections-{tag}-folded.png"))
                    page.click("#vh-opp-log .vh-opp-sec[data-helper='laptop-01: Ring-Lab'] .vh-opp-who")
                hs = page.evaluate("() => Math.max(document.documentElement.scrollWidth, document.body.scrollWidth) - window.innerWidth")
                ck(f"{tag} no h-scroll", hs <= 0, str(hs))
                ck(f"{tag} console", not errors, str(errors[:5]))
            except Exception as e:  # noqa: BLE001
                if shot_dir:
                    page.screenshot(path=str(Path(shot_dir) / f"FAIL-{tag}.png"))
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
