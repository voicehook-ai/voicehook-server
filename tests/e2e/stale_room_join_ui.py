"""E2E (headless Chromium, gemockter LiveKit-Raum): alter Tab, Raum beendet -> "Call beendet".

Produktentscheidung 23.10.: morgens alter Tab mit /r/<raum>, "Tippen zum Beitreten" -> nichts passiert. Der
Server antwortete 410 (Raum ohne Menschen nach 120 s beendet, VH-R27), die Seite schrieb die
Meldung in einen unsichtbaren Platzhalter und hatte den Knopf schon entfernt.

Szenarien (je frische Seite, web/voice.html bzw. web/en.html lokal ausgeliefert, /api/* gemockt,
livekit-client durch den Fake aus call_end_ui ersetzt):
  click_ended_de   Beitreten -> /api/token 410 -> sichtbar "Call beendet." + Knopf "Neuen Call
                   starten"; Knopf startet einen frischen Call über /api/host-call
  click_ended_en   dasselbe auf en.html: "Call ended." + "Start a new call"
  agent_call       Agent-Call-Link (Tag ac:) beendet -> Knopf "Agent neu einladen"
  lk_gone          Token kommt, LiveKit lehnt ab ("room does not exist") -> "Call beendet."
  no_invite_prior  Tab ohne Einladung, der schon im Raum war: Beitreten legt NICHT still einen
                   neuen Raum an (kein /api/host-call), sondern zeigt "Call beendet."
  focus_ended      Tab eine Stunde im Hintergrund, wieder sichtbar -> /api/room/status "ended"
                   -> Meldung erscheint ohne Klick
  focus_active     dasselbe, Status "active" -> Knopf bleibt, Beitreten funktioniert wie bisher
  in_call          laufender Call: Wiederkehr fragt nie den Status ab, Call läuft weiter (VH-R25)
  expired_de       Einladung älter als 24 h, Raum läuft: 403 "invalid invite: expired" -> sichtbar
                   "Einladung abgelaufen." + "Neuen Call starten" (nie "Token server 403"), 1280
  expired_en       dasselbe auf en.html bei 390: "Invite expired." + "Start a new call"
  err500_de        /api/token 500 -> Fehlerzeile + Knopf "Erneut versuchen", der verbindet, 1280
  err500_en        dasselbe auf en.html bei 390: "Try again"
  net_de           Netzfehler (Anfrage abgebrochen) bei 390 -> Fehlerzeile + "Erneut versuchen"
Jeweils 0 Console-Errors (außer der erwarteten Fehlerantwort des Szenarios). Screenshots nach VH_SHOT_DIR, falls
gesetzt. Lauf: python3 tests/e2e/stale_room_join_ui.py   (Exit 0 = grün)
VH_WEB=<ordner> testet einen anderen web/-Stand (Repro gegen main: rot).
"""

from __future__ import annotations

import functools
import http.server
import json
import os
import sys
import threading
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
from call_end_ui import API, FAKE_LK  # noqa: E402

WEB = Path(os.environ.get("VH_WEB") or Path(__file__).resolve().parents[2] / "web")
ROOM = "calm-ember-tide-XTWQ"
INV = "v1.x.eDpo.sig"         # 4 Teile, Tag "x:h" (Einladung eines Menschen)
INV_AC = "v1.x.YWM6aA.sig"    # Tag "ac:h" (Agent ruft an, apps/agent/agent_call.py)
ENDED = {"detail": "call has ended (no_human): Call beendet, kein Mensch mehr verbunden."}
EXPIRED = {"detail": "invalid invite: expired"}
BODIES = {410: ENDED, 403: EXPIRED, 500: {"detail": "internal error"}}
TOKEN = {"token": "t", "url": "wss://rtc.test", "room": ROOM, "identity": "gast-x"}
SHOT_DIR = os.environ.get("VH_SHOT_DIR", "")


def _handler(page_file: str):
    class H(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *a, **k):
            super().__init__(*a, directory=str(WEB), **k)

        def log_message(self, *a):
            pass

        def do_GET(self):
            if self.path.split("?")[0] in ("/", "/en", f"/r/{ROOM}"):
                self.path = "/" + page_file
            return super().do_GET()
    return H


def _serve(page_file: str):
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _handler(page_file))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


class Mock:
    def __init__(self, token_status=410, room_state="ended"):
        self.token_status, self.room_state, self.calls = token_status, room_state, []

    def install(self, page):
        def api(route):
            path = "/" + route.request.url.split("://", 1)[1].split("/", 1)[1].split("?")[0]
            self.calls.append(path)
            if path == "/api/token":
                if self.token_status == "abort":       # Netzfehler: Anfrage kommt nie an
                    return route.abort("internetdisconnected")
                body = BODIES.get(self.token_status, TOKEN)
                return route.fulfill(status=self.token_status, body=json.dumps(body), content_type="application/json")
            if path == "/api/room/status":
                return route.fulfill(status=200, content_type="application/json",
                                     body=json.dumps({"room": ROOM, "state": self.room_state}))
            body = API.get(path)
            return route.fulfill(status=200 if body is not None else 404, body=json.dumps(body or {}),
                                 content_type="application/json")
        page.route("**/api/**", api)
        page.route("**/livekit-client*", lambda r: r.fulfill(status=200, body=FAKE_LK,
                                                              content_type="application/javascript"))

    def n(self, path):
        return self.calls.count(path)


STATE_JS = """() => {
  const bn = document.getElementById('vh-invite-banner'), nb = document.getElementById('vh-new-call'),
        rb = document.getElementById('vh-retry-call');
  const vis = (el) => !!(el && el.getClientRects().length && getComputedStyle(el).visibility !== 'hidden');
  return { banner: bn && !bn.hidden && vis(bn) ? bn.textContent.trim() : '',
           btn: nb && vis(nb) ? nb.textContent.trim() : '', gate: !!document.getElementById('vh-join-gate'),
           retry: rb && vis(rb) ? rb.textContent.trim() : '',
           connected: !!(window.lkRoom && window.lkRoom.state === 'connected') };
}"""


def _state(page):
    return page.evaluate(STATE_JS)


def _wait(page, cond, what, limit=5.0):
    t0 = time.monotonic()
    while time.monotonic() - t0 < limit:
        st = _state(page)
        if cond(st):
            return st
        time.sleep(0.05)
    raise AssertionError(f"{what}: {_state(page)}")


def _away_and_back(page, ms=3600_000):
    """Tab versteckt, Uhr springt um ms weiter, Tab wieder sichtbar (der Morgen danach)."""
    page.evaluate("""() => { Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'hidden' });
                       document.dispatchEvent(new Event('visibilitychange')); }""")
    page.evaluate("""(ms) => { const now = Date.now.bind(Date); Date.now = () => now() + ms;
                       delete document.visibilityState; document.dispatchEvent(new Event('visibilitychange')); }""", ms)


def _shot(page, name):
    if "light" in name:   # Hell über den Theme-Knopf, wie ein Nutzer
        page.evaluate("() => { if (!document.body.classList.contains('theme-light')) document.getElementById('btn-theme').click(); }")
        assert page.evaluate("() => document.body.classList.contains('theme-light')")
        time.sleep(0.3)
    if SHOT_DIR:
        Path(SHOT_DIR).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(SHOT_DIR) / f"{name}.png"))


def _ended_ok(st, msg, btn):
    return msg in st["banner"] and st["btn"] == btn and not st["gate"]


def run() -> int:
    results = []
    srv_de, base_de = _serve("voice.html")
    srv_en, base_en = _serve("en.html")
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])

        def scenario(name, mock_kw=None, locale="de-DE", vw=1280, vh=800, allow=("410",)):
            def deco(fn):
                @functools.wraps(fn)
                def wrapped():
                    ctx = browser.new_context(permissions=["microphone"], locale=locale,
                                              viewport={"width": vw, "height": vh})
                    page = ctx.new_page()
                    errors = []
                    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
                    page.on("pageerror", lambda e: errors.append(str(e)))
                    mock = Mock(**(mock_kw or {}))
                    mock.install(page)
                    try:
                        detail = fn(page, mock)
                        # erwartet: die Fehlerantwort des Szenarios selbst (Positivkontrolle:
                        # der Server bzw. das Netz liefert genau diesen Fehler)
                        bad = [e for e in errors if not any(a in e for a in allow)]
                        assert not bad, f"Console-Errors: {bad}"
                        results.append((name, True, detail))
                    except Exception as e:  # noqa: BLE001
                        results.append((name, False, f"{e} | console={errors}"))
                    finally:
                        ctx.close()
                return wrapped
            return deco

        def _gate(page, base, query):
            page.goto(f"{base}/r/{ROOM}{query}")
            page.wait_for_selector("#vh-join-gate", timeout=15000)

        @scenario("click_ended_de")
        def _click_de(page, mock):
            _gate(page, base_de, f"?invite={INV}")
            page.click("#vh-join-gate")
            st = _wait(page, lambda s: _ended_ok(s, "Call beendet.", "Neuen Call starten"), "keine Endmeldung")
            assert mock.n("/api/token") == 1, mock.calls
            _shot(page, "ended-de-1280-dark")
            mock.token_status = 200
            page.click("#vh-new-call")
            _wait(page, lambda s: s["connected"], "Neuer Call verbindet nicht")
            assert mock.n("/api/host-call") == 1 and mock.n("/api/token") == 1, mock.calls
            assert "/r/" + ROOM in page.url and "invite=" not in page.url, page.url
            return f"Meldung '{st['banner'][:40]}', Knopf startet frischen Call über host-call"

        @scenario("click_ended_en", locale="en-US", vw=390, vh=844)
        def _click_en(page, mock):
            _gate(page, base_en, f"?invite={INV}")
            page.click("#vh-join-gate")
            st = _wait(page, lambda s: _ended_ok(s, "Call ended.", "Start a new call"), "no end message")
            box = page.locator("#vh-new-call").bounding_box()
            assert box and box["x"] >= 0 and box["x"] + box["width"] <= 390, box
            _shot(page, "ended-en-390-light")
            return f"EN 390 hell: '{st['banner'][:40]}'"

        @scenario("agent_call")
        def _agent(page, mock):
            _gate(page, base_de, f"?invite={INV_AC}")
            page.click("#vh-join-gate")
            st = _wait(page, lambda s: _ended_ok(s, "Call beendet.", "Agent neu einladen"), "kein Agent-Knopf")
            _shot(page, "ended-agent-de-1280-light")
            return f"Knopf '{st['btn']}'"

        @scenario("lk_gone", {"token_status": 200})
        def _lk_gone(page, mock):
            _gate(page, base_de, f"?invite={INV}")
            page.evaluate("""() => { window.LivekitClient.Room.prototype.connect = async function () {
                throw new Error('could not establish signal connection: requested room does not exist'); }; }""")
            page.click("#vh-join-gate")
            st = _wait(page, lambda s: _ended_ok(s, "Call beendet.", "Neuen Call starten"), "keine Endmeldung")
            return f"LiveKit-Ablehnung -> '{st['banner'][:30]}'"

        @scenario("no_invite_prior")
        def _prior(page, mock):
            page.add_init_script(f"try {{ localStorage.setItem('vh-id:v1:{ROOM}', 'host-old1'); }} catch (_) {{}}")
            _gate(page, base_de, "")
            page.click("#vh-join-gate")
            _wait(page, lambda s: _ended_ok(s, "Call beendet.", "Neuen Call starten"), "keine Endmeldung")
            assert mock.n("/api/host-call") == 0, f"still neuer Raum: {mock.calls}"
            assert mock.n("/api/room/status") == 1, mock.calls
            return "kein stiller neuer Raum, Status gefragt, Meldung sichtbar"

        @scenario("focus_ended", vw=390, vh=844)
        def _focus_ended(page, mock):
            _gate(page, base_de, f"?invite={INV}")
            time.sleep(0.5)
            assert mock.n("/api/room/status") == 0, "Status schon beim Laden gefragt"
            _away_and_back(page)
            _wait(page, lambda s: _ended_ok(s, "Call beendet.", "Neuen Call starten"), "keine Meldung ohne Klick")
            assert mock.n("/api/token") == 0, mock.calls
            _shot(page, "ended-de-390-dark")
            return "nach 1 h im Hintergrund: Meldung ohne Klick"

        @scenario("focus_active", {"token_status": 200, "room_state": "active"})
        def _focus_active(page, mock):
            _gate(page, base_de, f"?invite={INV}")
            _away_and_back(page)
            time.sleep(0.6)
            st = _state(page)
            assert mock.n("/api/room/status") == 1, mock.calls
            assert st["gate"] and not st["btn"], st
            page.click("#vh-join-gate")
            _wait(page, lambda s: s["connected"] and not s["gate"], "Beitreten klappt nicht")
            assert mock.n("/api/token") == 1, mock.calls
            return "Status active: Knopf bleibt, Beitreten wie bisher"

        @scenario("in_call", {"token_status": 200})
        def _in_call(page, mock):
            _gate(page, base_de, f"?invite={INV}")
            page.click("#vh-join-gate")
            _wait(page, lambda s: s["connected"], "verbindet nicht")
            page.evaluate("() => window.lkRoom._agentJoin('agent-AJ_test1')")
            mock.room_state = "ended"   # selbst wenn: ein laufender Call wird nie abgefragt
            _away_and_back(page)
            time.sleep(0.8)
            st = _state(page)
            assert mock.n("/api/room/status") == 0, mock.calls
            assert st["connected"] and not st["btn"], st
            return "laufender Call: keine Abfrage, läuft weiter"

        def _in_box(page, sel, vw):
            box = page.locator(sel).bounding_box()
            assert box and box["x"] >= 0 and box["x"] + box["width"] <= vw, box

        def _expired(page, mock, base, msg, btn, vw, shot):
            _gate(page, base, f"?invite={INV}")
            page.click("#vh-join-gate")
            st = _wait(page, lambda s: _ended_ok(s, msg, btn), "keine Ablauf-Zeile")
            assert "Token server" not in st["banner"] and not st["retry"], st
            _in_box(page, "#vh-new-call", vw)
            _shot(page, shot)
            mock.token_status = 200
            page.click("#vh-new-call")
            _wait(page, lambda s: s["connected"], "Neuer Call verbindet nicht")
            assert mock.n("/api/host-call") == 1 and mock.n("/api/token") == 1, mock.calls
            return f"'{st['banner'][:40]}', Knopf startet frischen Call"

        @scenario("expired_de", {"token_status": 403}, allow=("403",))
        def _expired_de(page, mock):
            return _expired(page, mock, base_de, "Einladung abgelaufen.", "Neuen Call starten", 1280,
                            "expired-de-1280-dark")

        @scenario("expired_en", {"token_status": 403}, locale="en-US", vw=390, vh=844, allow=("403",))
        def _expired_en(page, mock):
            return _expired(page, mock, base_en, "Invite expired.", "Start a new call", 390,
                            "expired-en-390-light")

        def _failed(page, mock, base, msg, btn, vw, shot):
            _gate(page, base, f"?invite={INV}")
            page.click("#vh-join-gate")
            st = _wait(page, lambda s: msg in s["banner"] and s["retry"] == btn and not s["btn"], "keine Fehlerzeile")
            _in_box(page, "#vh-retry-call", vw)
            _shot(page, shot)
            mock.token_status = 200
            page.click("#vh-retry-call")
            _wait(page, lambda s: s["connected"] and not s["gate"], "Erneut versuchen verbindet nicht")
            assert mock.n("/api/token") == 2 and mock.n("/api/host-call") == 0, mock.calls
            return f"'{st['banner'][:40]}', '{btn}' verbindet"

        @scenario("err500_de", {"token_status": 500}, allow=("500", "call failed"))
        def _err500_de(page, mock):
            return _failed(page, mock, base_de, "Keine Verbindung", "Erneut versuchen", 1280, "err500-de-1280-dark")

        @scenario("err500_en", {"token_status": 500}, locale="en-US", vw=390, vh=844, allow=("500", "call failed"))
        def _err500_en(page, mock):
            return _failed(page, mock, base_en, "No connection", "Try again", 390, "err500-en-390-light")

        @scenario("net_de", {"token_status": "abort"}, vw=390, vh=844,
                  allow=("ERR_INTERNET_DISCONNECTED", "call failed"))
        def _net_de(page, mock):
            return _failed(page, mock, base_de, "Keine Verbindung", "Erneut versuchen", 390, "net-de-390-dark")

        for fn in (_click_de, _click_en, _agent, _lk_gone, _prior, _focus_ended, _focus_active, _in_call,
                   _expired_de, _expired_en, _err500_de, _err500_en, _net_de):
            fn()
        browser.close()
    srv_de.shutdown()
    srv_en.shutdown()
    ok = all(r[1] for r in results)
    for name, good, detail in results:
        print(f"{'PASS' if good else 'FAIL'} {name}: {detail}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(run())
