"""E2E (headless Chromium, /api als Attrappe, Netz gesperrt): /login nach einem Fehler-Rücksprung des Anbieters.

Prod 03.12.2026 (Zugriffslog): Anmeldung über GitHub, Bezahlvorgang gestartet, danach zweiter Callback mit
error=access_denied -> /login#error=state. Der Mensch stand angemeldet vor "Die Anmeldung ist abgelaufen"
und brach ab (PR #1072). Zweitblick Bodo: nicht still weiterleiten (gemeinsamer Browser), sondern zeigen,
als wer das Gerät angemeldet ist, mit "Abmelden".

Erwartet:
  angemeldet + Fehler      Hinweis ohne Warnfarbe, Konto-Zeile mit Abmelden, Knopf "Weiter" -> Ziel
  nicht angemeldet/401     Fehlermeldung in Warnfarbe wie bisher, Anmelde-Optionen sichtbar
  angemeldet ohne Fehler   unverändert (Knopf "Zurück")
Lauf: python3 tests/e2e/login_fehler_angemeldet.py   (Exit 0 = grün)
"""

from __future__ import annotations

import functools
import http.server
import json
import sys
import threading
from pathlib import Path

from playwright.sync_api import sync_playwright

WEB = str(Path(__file__).resolve().parents[2] / "web")
ME_IN = {"email_masked": "t***@example.org", "balance_eur": 0, "email_verified": True}
STATE_JS = """() => { const g = i => document.getElementById(i); const m = g('msg'), a = g('already'), b = g('already-back'), l = g('acct-line');
  return { msg: m && !m.hidden ? m.textContent : '', warn: !!(m && m.classList.contains('warn')),
           knopf: a && !a.hidden ? b.textContent : '', ziel: a && !a.hidden ? b.getAttribute('href') : '',
           konto: l && !l.hidden ? l.textContent : '', anbieter: !document.querySelector('.providers').hidden } }"""


def run(base: str, token: bool, me_status: int, url: str) -> tuple[dict, str, list]:
    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_context(viewport={"width": 390, "height": 844}, locale="en-US").new_page()
        errs: list[str] = []
        pg.on("pageerror", lambda e: errs.append(str(e)[:120]))

        def route(r):  # noqa: ANN001
            u = r.request.url
            if not u.startswith(base):
                return r.abort()
            path = u.replace(base, "").split("?")[0]
            if path == "/api/me":
                return r.fulfill(status=me_status, content_type="application/json",
                                 body=json.dumps(ME_IN if me_status == 200 else {"detail": "x"}))
            if path == "/api/auth/providers":
                return r.fulfill(status=200, content_type="application/json", body='{"google":true,"github":true,"email":true}')
            if path.startswith("/api/"):
                return r.fulfill(status=200, content_type="application/json", body="{}")
            if path in ("/login", "/aufladen", "/account"):
                f = Path(WEB) / (("account" if path == "/account" else path[1:]) + ".html")
                return r.fulfill(status=200, content_type="text/html", body=f.read_text())
            return r.continue_()

        pg.route("**/*", route)
        pg.goto(base + "/login")
        if token:
            pg.evaluate("() => localStorage.setItem('vh-wallet-v1', 'vhw_test')")
        pg.goto("about:blank")
        pg.goto(base + url)
        pg.wait_for_timeout(1200)
        st = pg.evaluate(STATE_JS)
        after = ""
        if st["knopf"]:
            pg.click("#already-back")
            pg.wait_for_timeout(600)
            after = pg.url.replace(base, "").split("#")[0]
        b.close()
        return st, after, errs


def main() -> int:
    h = functools.partial(http.server.SimpleHTTPRequestHandler, directory=WEB)
    h.log_message = lambda *a, **k: None  # type: ignore[method-assign]
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), h)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    bad: list[str] = []

    def check(name: str, ok: bool) -> None:
        print(("GRÜN " if ok else "ROT  ") + name)
        if not ok:
            bad.append(name)

    st, after, errs = run(base, True, 200, "/login#error=state")
    check("angemeldet + Fehler: Hinweis ohne Warnfarbe", "still logged in" in st["msg"] and not st["warn"])
    check("angemeldet + Fehler: Konto-Zeile mit Abmelden sichtbar", "t***@example.org" in st["konto"] and "Log out" in st["konto"])
    check("angemeldet + Fehler: Knopf Weiter führt zum Aufladen", st["knopf"] == "Continue" and after == "/aufladen")
    check("angemeldet + Fehler: keine Anmelde-Optionen, keine JS-Fehler", not st["anbieter"] and not errs)
    st, after, _ = run(base, True, 200, "/login?next=/account#error=denied")
    check("angemeldet + Fehler + Ziel: Knopf führt zum Ziel", st["ziel"] == "/account" and after == "/account")
    for name, tok in (("nicht angemeldet", False), ("Token ungültig (401)", True)):
        st, _, _ = run(base, tok, 401, "/login#error=state")
        check(f"{name} + Fehler: Meldung in Warnfarbe, Anmelde-Optionen da", "expired" in st["msg"] and st["warn"] and st["anbieter"] and not st["knopf"])
    st, _, _ = run(base, True, 200, "/login")
    check("angemeldet ohne Fehler: unverändert (Knopf Back, keine Meldung)", st["knopf"] == "Back" and not st["msg"])
    print("GESAMT:", "ROT" if bad else "GRÜN")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
