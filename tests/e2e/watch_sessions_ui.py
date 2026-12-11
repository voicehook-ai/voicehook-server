"""E2E (headless Chromium, gemockter LiveKit-Raum wie watch_interval_ui.py): Session-Liste des
Session Watchers im Statusboard (Produktentscheidung 29.10.2026).

  groups    Gruppen = Projekte (Voicehook, Produkt, Kunden, Sonstiges), darin jüngste zuerst; zwei Rechner
  count     Produktentscheidung 06.11.: keine schwebende Zeile mehr unter "Alle Projekte"; Überschrift "Sessions · N im Call",
            N = Hauptsessions im Call (Subagenten zählen nicht)
  nosub     Subagenten erscheinen gar nicht (Produktentscheidung 06.11.: "dürfen da gar nicht vorkommen")
  times     heute/gestern "zuletzt aktiv: HH:MM" (Europe/Berlin), älter "zuletzt aktiv: DD.MM."; "Thema: ..."
  toggle    "Im Call" schaltet per POST {room, machine, id, on}; Fehler (500) setzt zurück und zeigt Hinweis
  guest     owner:false -> Abschnitt unsichtbar
  layout    320/390/1280 px: kein horizontaler Überlauf; 0 Console-Errors
Zeitstempel relativ zu Berlin-Mitternacht (deterministisch, unabhängig von der Uhrzeit des Laufs).
Lauf: uv run --with playwright python tests/e2e/watch_sessions_ui.py [shot_dir]  (Exit 0 = grün)
Browser nur unter flock /tmp/vh-browser.lock.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))

from operator_alive_ui import _route, _serve  # noqa: E402
from panel_max_ui import _data  # noqa: E402
from window_layout_ui import _setup  # noqa: E402

BER = ZoneInfo("Europe/Berlin")


def _ts(days_back: int, hh: int, mm: int) -> float:
    today = dt.datetime.now(BER).date() - dt.timedelta(days=days_back)
    return dt.datetime(today.year, today.month, today.day, hh, mm, tzinfo=BER).timestamp()


def sessions() -> tuple[list[dict], list[dict], float]:
    def e(i, name, topic, ts, project="", parent=None, pname="", on=False):
        return {"id": i, "name": name, "topic": topic, "last_active": ts, "parent": parent, "parent_name": pname,
                "on": on, "in_call": on, "agent": "claude", "project": project}
    old = _ts(5, 8, 15)
    devbox = [
        e("c1", "Resend-Einrichtung", "Domain prüfen", _ts(0, 9, 30), "voicehook-v4", on=True),
        e("c1s", "Mail-Prüfer", "", _ts(0, 9, 31), "voicehook-v4", parent="c1", pname="Resend-Einrichtung", on=True),
        e("c2", "Kundenmails", "Angebot", _ts(1, 16, 45), "kunde-x", on=True),
        e("c3", "Notizen", "", _ts(0, 7, 5), "inhaber"),
        # Bug 29.10.: alter /rename-Titel, kein Repository (Home), aktuelles Thema Trading -> Sonstiges, nie "Kunden"/"Produkt"
        e("c4", "[R] Produkt · Helfer · Inbox Kunde", "Trading bots Anbindungen", _ts(0, 6, 0), ""),
    ]
    mac = [
        e("m1", "Preisseite", "Layout", _ts(0, 8, 0), "acme-produkt", on=True),
        e("m2", "Alte Session", "", old, "voicehook-v4"),
        e("m3", "Spaet", "", _ts(0, 11, 0), "voicehook-v4"),
    ]
    return devbox, mac, old


def run(shot_dir: str | None) -> int:
    srv, base = _serve()
    rows: list[tuple[str, bool, str]] = []

    def ck(name: str, ok: bool, detail: str = "") -> None:
        rows.append((name, bool(ok), detail[:500]))

    devbox, mac, old_ts = sessions()
    old_dm = dt.datetime.fromtimestamp(old_ts, BER).strftime("%d.%m.")
    store = {"owner": True, "posts": [], "fail": False, "machines": []}

    def full():
        return [{"machine": "devbox", "at": 1.0, "sessions": devbox}, {"machine": "Mac", "at": 1.0, "sessions": mac}]

    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])

        def watch(route):
            req = route.request
            if req.method == "POST":
                store["posts"].append(json.loads(req.post_data or "{}"))
                return route.fulfill(status=500 if store["fail"] else 200, content_type="application/json", body="{}")
            data = {"owner": store["owner"]}
            if store["owner"]:
                data["machines"] = store["machines"]
            return route.fulfill(status=200, content_type="application/json", body=json.dumps(data))

        def open_page(width: int, height: int, owner: bool = True):
            ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": width, "height": height})
            ctx.add_init_script("try { if (!sessionStorage.getItem('vhx-sp')) { sessionStorage.setItem('vhx-sp', '1'); localStorage.clear(); }"
                                " localStorage.setItem('vh-mode-v1', 'speech'); localStorage.setItem('vh-theme-v1', 'dark'); } catch (_) {}")
            page = ctx.new_page()
            errors: list[str] = []
            page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e: errors.append(str(e)))
            _route(page)
            page.route("**/api/room/watch-interval*", lambda r: r.fulfill(json={"owner": owner, "interval_min": None}))
            page.route("**/api/room/watch-sessions*", watch)
            page.route("**/api/version", lambda r: r.fulfill(json={"server_commit": "unknown"}))
            page.route("**/api/voices*", lambda r: r.fulfill(json={"voices": []}))
            _setup(page, base)
            return page, errors

        for width, height in ((1280, 800), (390, 844), (320, 700)):
            tag = str(width)
            store.update(owner=True, posts=[], fail=False, machines=[])
            page, errors = open_page(width, height)
            try:
                page.wait_for_timeout(800)
                hd = lambda pg=page: pg.text_content("#vh-sess .vh-ss-hd")  # noqa: E731
                store["machines"] = full()
                page.evaluate("() => vhSessFetch()")
                page.wait_for_function("() => /im Call/.test((document.querySelector('#vh-sess .vh-ss-hd') || {}).textContent || '')", timeout=6000)
                ck(f"{tag} no floating line under Alle Projekte", not page.is_visible("#vh-ss-abox"), "")
                ck(f"{tag} header count main sessions only", hd() == "Sessions · 3 im Call", hd())
                page.evaluate("() => vhOppSet('board', true)")
                page.wait_for_selector("#vh-sess:not([hidden])", timeout=4000)
                # Produktentscheidung 10.11.: Liste standardmäßig zu, Kopf klappt auf (board_sessions_fold_ui.py prüft das genauer)
                ck(f"{tag} list shut by default", not page.is_visible("#vh-sess-body"), "")
                page.click("#vh-sess .vh-ss-hd")
                page.wait_for_timeout(300)
                if width == 1280:
                    grp = page.eval_on_selector_all("#vh-sess-body .vh-ss-grp", "e => e.map(x => x.textContent)")
                    ck("groups are projects", grp == ["Voicehook", "Produkt", "Kunden", "Sonstiges"], str(grp))
                    c4grp = page.evaluate("""() => { let g = '', el = document.querySelector('#vh-sess-body [data-id=c4]');
                      for (let n = el; n; n = n.previousElementSibling) if (n.classList && n.classList.contains('vh-ss-grp')) { g = n.textContent; break; }
                      if (!g) { const all = [...document.querySelectorAll('#vh-sess-body .vh-ss-grp, #vh-sess-body [data-id]')];
                        for (const n of all) { if (n.classList.contains('vh-ss-grp')) g = n.textContent; if (n.dataset && n.dataset.id === 'c4') break; } }
                      return g; }""")
                    ck("stale title without repo -> Sonstiges (bug Tradingbot)", c4grp == "Sonstiges", c4grp)
                    order = page.eval_on_selector_all("#vh-sess-body .vh-ss-row", "e => e.map(x => x.dataset.id)")
                    ck("order: recent first, no subagent", order == ["m3", "c1", "m2", "m1", "c2", "c3", "c4"], str(order))
                    txt = lambda i, pg=page: pg.inner_text(f"#vh-sess-body [data-id={i}] .vh-ss-txt")  # noqa: E731
                    ck("meta: time and machine", "Thema: Domain prüfen" in txt("c1") and "zuletzt aktiv: 09:30" in txt("c1"), txt("c1"))
                    ck("mac machine", "zuletzt aktiv: 08:00" in txt("m1"), txt("m1"))
                    ck("older date + machine", f"zuletzt aktiv: {old_dm}" in txt("m2"), txt("m2"))
                    ck("yesterday time", "zuletzt aktiv: 16:45" in txt("c2"), txt("c2"))
                    ck("no machine headings", page.locator("#vh-sess-body .vh-ss-mach").count() == 0, "")
                    st = page.eval_on_selector_all("#vh-sess-body input", "e => e.map(x => x.checked)")
                    ck("toggle state from on", st == [False, True, False, True, True, False, False], str(st))
                    page.click("[data-id=c3] .vh-ss-tg")
                    page.wait_for_timeout(400)
                    p0 = store["posts"][0] if store["posts"] else {}
                    ck("toggle post body", len(store["posts"]) == 1 and p0.get("machine") == "devbox" and p0.get("id") == "c3"
                       and p0.get("on") is True and p0.get("room"), json.dumps(store["posts"]))
                    ck("count follows toggle", hd() == "Sessions · 4 im Call", hd())
                    store["fail"] = True
                    page.click("[data-id=m3] .vh-ss-tg")
                    page.wait_for_timeout(500)
                    ck("toggle reverts on error", not page.is_checked("[data-id=m3] input")
                       and page.get_attribute("[data-id=m3] .vh-ss-tg", "title") == "Nicht gespeichert, bitte noch einmal versuchen.", "")
                    # Nur "ausgeblendet" einzeln: alle abonniert -> Zeile 2 weg; keine on -> Zeile 1 weg
                    store["fail"] = False
                ov = page.evaluate("() => document.documentElement.scrollWidth - window.innerWidth")
                inb = page.evaluate("() => { const p = document.getElementById('vh-opp-board').getBoundingClientRect();"
                                    " return [...document.querySelectorAll('#vh-sess .vh-ss-row, #vh-sess .vh-ss-tg')].every(e => { const a = e.getBoundingClientRect(); return a.left >= p.left - 1 && a.right <= p.right + 1; }); }")
                ck(f"{tag} layout", ov <= 0 and inb, f"{ov} {inb}")
                if shot_dir:
                    page.screenshot(path=str(Path(shot_dir) / f"sessions-{tag}.png"))
                errs = [x for x in errors if not (width == 1280 and "status of 500" in x)]
                ck(f"{tag} console", not errs, json.dumps(errs)[:300])
            finally:
                page.context.close()

        # Überschrift: Einzahl bzw. ohne Session im Call nur "Sessions"
        def only(sess_list):
            store["machines"] = [{"machine": "devbox", "at": 1.0, "sessions": sess_list}]
        page, errors = open_page(390, 844)
        only([dict(devbox[0], on=True)])
        page.evaluate("() => vhSessFetch()")
        page.wait_for_function("() => /im Call/.test((document.querySelector('#vh-sess .vh-ss-hd') || {}).textContent || '')", timeout=6000)
        ck("singular", page.text_content("#vh-sess .vh-ss-hd") == "Sessions · 1 im Call", page.text_content("#vh-sess .vh-ss-hd"))
        only([dict(devbox[3], on=False)])
        page.evaluate("() => { vhSessState.at = 0; return vhSessFetch(); }")
        page.wait_for_function("() => !/im Call/.test((document.querySelector('#vh-sess .vh-ss-hd') || {}).textContent || '')", timeout=6000)
        ck("none in call: header only", page.text_content("#vh-sess .vh-ss-hd") == "Sessions", page.text_content("#vh-sess .vh-ss-hd"))
        page.context.close()

        # Geräte-Pille (Produktentscheidung 29.10.): je Eintrag in Status, Aktivität, Entscheidungen; kein "<Rechner>:" im Text
        for width, height in ((1280, 800), (390, 844), (320, 700)):
            tag = f"dev{width}"
            store.update(owner=True, machines=[], posts=[], fail=False)
            page, errors = open_page(width, height)
            try:
                _data(page, "operator.status", {"sub": "devbox: Neue Session", "device": "devbox", "doing": "Mit Feld", "open": [], "done": []})
                _data(page, "operator.status", {"sub": "x: Lang", "device": "build-server-17", "doing": "Langer Gerätename", "open": [], "done": []})
                page.evaluate("() => { vhOppSet('board', true); " + ("vhOppSet('log', true); vhOppSet('dec', true);" if width > 700 else "") + " }")
                page.wait_for_timeout(600)
                panels = ["#vh-opp-board"] + (["#vh-opp-log", "#vh-opp-dec"] if width > 700 else [])
                for sel in panels:
                    n = page.locator(f"{sel} .vh-dev-pill").count()
                    ck(f"{tag} pill per entry in {sel}", n >= 1, str(n))
                    txt = page.inner_text(sel)
                    ck(f"{tag} no device prefix in {sel}", "devbox:" not in txt and "laptop-01:" not in txt and "x:" not in txt.replace("Gestern:", ""), txt[:200])
                pills = page.eval_on_selector_all("#vh-opp-board .vh-dev-pill", "e => e.map(x => [x.textContent, x.title, x.getAttribute('aria-label'), Math.round(x.getBoundingClientRect().height)])")
                ck(f"{tag} field device shown", ["devbox", "devbox", "devbox", 14] in pills, str(pills))
                ck(f"{tag} long device cut with ellipsis + tooltip", ["build-se\u2026", "build-server-17", "build-server-17", 14] in pills, str(pills))
                ck(f"{tag} legacy (no field) split from sub", any(x[1] == "laptop-01" and x[0] == "laptop-3\u2026" for x in pills), str(pills))
                ov = page.evaluate("() => document.documentElement.scrollWidth - window.innerWidth")
                inb = page.evaluate("() => { const p = document.getElementById('vh-opp-board').getBoundingClientRect();"
                                    " return [...document.querySelectorAll('#vh-opp-board .vh-dev-pill')].every(e => { const a = e.getBoundingClientRect(); return a.left >= p.left - 1 && a.right <= p.right + 1; }); }")
                ck(f"{tag} pills inside panel, no overflow", ov <= 0 and inb, f"{ov} {inb}")
                if width == 390 and shot_dir:
                    out2 = Path(shot_dir) / "session-watcher-geraete-pill.png"
                    if out2.parent.is_dir():
                        page.screenshot(path=str(out2))
                ck(f"{tag} console", not errors, json.dumps(errors)[:300])
            finally:
                page.context.close()

        # Gast: nichts
        store.update(owner=False)
        page, errors = open_page(1280, 800, owner=False)
        page.evaluate("() => vhSessFetch()")
        page.wait_for_timeout(1500)
        ck("guest: no line, no list", not page.is_visible("#vh-ss-abox") and not page.is_visible("#vh-sess"), "")
        ck("guest console", not errors, json.dumps(errors)[:300])
        page.context.close()

        # Screenshot 390: Zähler + Liste
        store.update(owner=True, machines=full(), fail=False)
        page, errors = open_page(390, 844)
        page.evaluate("() => vhSessFetch()")
        page.wait_for_function("() => /im Call/.test((document.querySelector('#vh-sess .vh-ss-hd') || {}).textContent || '')", timeout=6000)
        page.evaluate("() => vhOppSet('board', true)")
        page.wait_for_selector("#vh-sess:not([hidden])", timeout=4000)
        page.wait_for_timeout(500)
        out = Path(os.environ.get("VH_E2E_SHOT_DIR", "/tmp")) / "session-watcher-abo-anzeige.png"
        if out.parent.is_dir():
            page.screenshot(path=str(out))
        page.context.close()
        browser.close()
    srv.shutdown()
    for n, ok, d in rows:
        print(("PASS " if ok else "FAIL ") + n + ("" if ok else "  " + d))
    return 0 if all(ok for _, ok, _ in rows) else 1


if __name__ == "__main__":
    sys.exit(run(sys.argv[1] if len(sys.argv) > 1 else None))
