"""E2E (headless Chromium, gemockter LiveKit-Raum wie board_hygiene_ui.py): Helfer-Lebenszeichen im Statusboard.

Server-Ereignis auf dem Board-Topic operator.status:
  {"op":"helper_liveness","helper":<Name>,"id":<identity>,"state":"stale"|"alive","since":<unix s>,"grund":"no_poll"|"no_ack"}
Bei 1280 und 390, dunkles und helles Theme:
  stale/no_poll  Warnung im Abschnitt des Helfers: "Helfer <Name> reagiert seit <N> Min nicht"
  stale/no_ack   anderer Satz: "... hat eine Antwort seit <N> Min nicht abgeholt"
  alive          Warnung sofort weg; ein älteres stale überschreibt ein neueres alive nicht
  unbekannt      Helfer ohne Abschnitt: eigene Zeile oben im Board
  Abschnitt weg  Warnung weg
Je Lauf 0 Console-Errors. Lauf: flock /tmp/vh-browser.lock python tests/e2e/helper_liveness_ui.py [shot_dir]
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))

from operator_alive_ui import _route, _serve, _start_call  # noqa: E402
from panel_max_ui import OP, _data  # noqa: E402

SUB = "laptop-01: Docs"
LIVE = "#vh-opp-board .vh-opp-live"


def _liv(page, helper: str, state: str, since: float, grund: str = "no_poll", ident: str = "") -> None:
    _data(page, "operator.status", {"op": "helper_liveness", "helper": helper, "id": ident or helper, "state": state,
                                    "since": int(since), **({"grund": grund} if state == "stale" else {})}, sender="agent-AJ_test1")


def _feed(page) -> None:
    page.evaluate(f"() => window.lkRoom._opJoin('{OP}', 'Claude Code')")
    _data(page, "operator.alive", {"alive": True, "idle_s": 1})
    _data(page, "operator.status", {"op": OP, "doing": "Agent arbeitet", "open": ["Offen A"], "done": []}, sender="agent-AJ_test1")
    _data(page, "operator.status", {"sub": SUB, "doing": "Docs schreiben", "open": ["Teil 2"], "done": []}, sender=OP)


def _open(page) -> None:
    for k in ("board", "log", "dec"):
        page.evaluate(f"() => window.vhOppSet('{k}', {'true' if k == 'board' else 'false'})")
    page.mouse.move(2, 2)
    page.wait_for_timeout(1300)


def _warns(page) -> list[dict]:
    return page.evaluate("""() => [...document.querySelectorAll('#vh-opp-board .vh-opp-live')].map(e => ({
      txt: e.textContent.trim(), top: !e.closest('.vh-opp-sec'), svg: !!e.querySelector('svg'),
      sec: (e.closest('.vh-opp-sec') || {dataset: {}}).dataset.helper || null, vis: !!e.offsetParent,
      color: getComputedStyle(e).color }))""")


def run(shot_dir: str | None) -> int:
    srv, base = _serve()
    rows: list[tuple[str, bool, str]] = []

    def ck(name: str, ok: bool, detail: str = "") -> None:
        rows.append((name, bool(ok), detail[:600]))

    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        for w, h in ((1280, 900), (390, 844)):
            for theme in ("dark", "light"):
                tag = f"{w}-{theme}"
                ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": w, "height": h})
                ctx.add_init_script("try { if (!sessionStorage.getItem('vhx-du')) { sessionStorage.setItem('vhx-du', '1'); localStorage.clear(); }"
                                    " localStorage.setItem('vh-mode-v1', 'speech'); } catch (_) {}")
                page = ctx.new_page()
                errors: list[str] = []
                page.on("console", lambda m, errors=errors: errors.append(m.text + " " + str(m.location.get("url"))) if m.type == "error" and "/api/funnel/event" not in str(m.location.get("url")) else None)
                page.on("pageerror", lambda e, errors=errors: errors.append(str(e)))
                _route(page)
                page.route("**/api/version", lambda r: r.fulfill(json={"server_commit": "unknown"}))
                try:
                    _start_call(page, base)
                    if theme == "light":
                        page.evaluate("() => { document.body.classList.add('theme-light'); document.body.classList.remove('theme-dark'); }")
                    _feed(page)
                    _open(page)
                    now = time.time()
                    # 1 stale / no_poll, 3 Min.
                    _liv(page, "Docs", "stale", now - 190, "no_poll")
                    page.wait_for_timeout(1300)
                    ws = _warns(page)
                    ck(f"{tag} no_poll: Satz mit Name und Minuten, im Abschnitt, mit SVG",
                       len(ws) == 1 and ws[0]["txt"] == "Helfer Docs reagiert seit 3 Min nicht" and ws[0]["sec"] == SUB and ws[0]["svg"] and ws[0]["vis"] and not ws[0]["top"], str(ws))
                    # Wiederholung (Server alle 60 s, gleiches since): Minutenzahl bleibt, kein Doppel
                    _liv(page, "Docs", "stale", now - 190, "no_poll")
                    page.wait_for_timeout(1300)
                    ws = _warns(page)
                    ck(f"{tag} Wiederholung setzt Minuten nicht zurück", len(ws) == 1 and "seit 3 Min" in ws[0]["txt"], str(ws))
                    # 2 no_ack
                    _liv(page, "Docs", "stale", now - 130, "no_ack")
                    page.wait_for_timeout(1300)
                    ws = _warns(page)
                    ck(f"{tag} no_ack: anderer Satz", len(ws) == 1 and ws[0]["txt"] == "Helfer Docs hat eine Antwort seit 2 Min nicht abgeholt", str(ws))
                    if shot_dir and w == 1280:
                        page.screenshot(path=str(Path(shot_dir) / f"helfer-liveness-{tag}.png"))
                    # 3 unter 1 Min.
                    _liv(page, "Docs", "stale", now - 20, "no_poll")
                    page.wait_for_timeout(1300)
                    ws = _warns(page)
                    ck(f"{tag} unter 1 Min: seit eben", len(ws) == 1 and ws[0]["txt"] == "Helfer Docs reagiert seit eben nicht", str(ws))
                    # 4 alive nach alter Reihenfolge ignoriert, neueres alive gewinnt
                    _liv(page, "Docs", "alive", now - 100)
                    page.wait_for_timeout(1300)
                    ck(f"{tag} altes alive (since kleiner) ändert nichts", len(_warns(page)) == 1, str(_warns(page)))
                    _liv(page, "Docs", "alive", now)
                    page.wait_for_timeout(1300)
                    ck(f"{tag} alive: Warnung weg", _warns(page) == [], str(_warns(page)))
                    # 5 unbekannter Helfer: eigene Zeile oben
                    _liv(page, "Fremdling", "stale", now - 400, "no_poll", ident="fremd-1")
                    page.wait_for_timeout(1300)
                    ws = _warns(page)
                    first = page.evaluate("() => (document.querySelector('#vh-opp-board .vh-opp-body').firstElementChild || {}).className || ''")
                    ck(f"{tag} unbekannt: eigene Zeile oben", len(ws) == 1 and ws[0]["top"] and "6 Min" in ws[0]["txt"] and "Fremdling" in ws[0]["txt"] and "vh-opp-live" in first, f"{ws} first={first}")
                    # 6 Warnfarbe aus Theme-Token (--vh-warm), keine neue Farbe
                    warm = page.evaluate("() => getComputedStyle(document.documentElement).getPropertyValue('--vh-warm').trim()")
                    ck(f"{tag} Warnfarbe aus --vh-warm", bool(warm) and ws and ws[0]["color"] != "", f"{warm} {ws[0]['color'] if ws else ''}")
                    if shot_dir:
                        page.screenshot(path=str(Path(shot_dir) / f"helfer-liveness-{tag}-top.png"))
                    _liv(page, "Fremdling", "alive", now, ident="fremd-1")
                    page.wait_for_timeout(1300)
                    ck(f"{tag} unbekannt alive: weg", _warns(page) == [], str(_warns(page)))
                    # 7 Abschnitt weg -> Warnung weg (Helfer leert sein Board)
                    _liv(page, "Docs", "stale", time.time() + 2)
                    page.wait_for_timeout(1300)
                    got = len(_warns(page))
                    _data(page, "operator.status", {"sub": SUB, "doing": "", "open": [], "done": []}, sender=OP)
                    page.wait_for_timeout(1300)
                    ck(f"{tag} Abschnitt weg: Warnung weg", got == 1 and _warns(page) == [], f"vorher={got} nachher={_warns(page)}")
                    ck(f"{tag} console", not errors, str(errors[:5]))
                except Exception as e:  # noqa: BLE001
                    if shot_dir:
                        page.screenshot(path=str(Path(shot_dir) / f"helfer-liveness-{tag}-FAIL.png"))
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
