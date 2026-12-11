"""E2E (headless Chromium): Knopf "Mit Delta sprechen" = sichtbar, solange niemand angemeldet ist
oder das angemeldete Konto noch kein Gespräch hatte (/api/me has_called false, seit 26.11.).

Produktentscheidung 05.10.: Anruf ohne Ton (Kopfhörer nicht verbunden), aufgelegt, danach war der Knopf
für immer weg (Erstbesucher-Flag vh-seen-v1). Neu: sichtbar genau dann, wenn /api/me keinen
angemeldeten Nutzer meldet; aus auf /r/<slug>-Links und während eines Calls.

Je Viewport (320 / 390 Handy-Emulation, 1280 Desktop), /api/* gemockt, livekit-client gefakt:
  logged_out     /api/me ohne Mail                    -> Knopf sichtbar, body.vh-first-visit
  logged_in      /api/me mit bestätigter Mail          -> Knopf aus (auch has_called true)
  logged_in_new  angemeldet, has_called false (26.11.) -> Knopf sichtbar wie abgemeldet
  new_after_call dasselbe, Call und Auflegen           -> Knopf bleibt aus
  login_live     ausgeloggt, Login im zweiten Tab (Wallet-Token per storage-Event) -> Knopf geht
                 ohne Reload aus
  logout_live    eingeloggt, Konto-Popover -> Abmelden -> Knopf kommt ohne Reload
  after_call     ausgeloggt, alter Flag vh-seen-v1=1, Knopf -> Call (Knopf aus) -> Auflegen
                 -> Knopf wieder da (main: weg)
  invite_link    /r/<slug> -> Knopf aus
Dazu: Knopf liegt im Viewport, überlappt den Haupt-Knopf nicht. 0 Console-Errors.

Lauf: python3 tests/e2e/delta_button.py            (Exit 0 = grün)
      VH_WEB=/pfad/zu/main/web python3 tests/e2e/delta_button.py   (Positivkontrolle: main
      fällt in logged_in, login_live und after_call durch)
Screenshots: VH_SHOTS=/verzeichnis (optional).
"""

from __future__ import annotations

import http.server
import json
import os
import sys
import threading
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

WEB = Path(os.environ.get("VH_WEB") or Path(__file__).resolve().parents[2] / "web")
SHOTS = os.environ.get("VH_SHOTS")
SLUG = "calm-ember-tide-XTWQ"

FAKE_LK = r"""
(() => {
  class Emitter { constructor(){ this._h = {}; } on(e, f){ (this._h[e] = this._h[e] || []).push(f); return this; }
    off(){ return this; } emit(e, ...a){ (this._h[e] || []).forEach(f => { try { f(...a); } catch (x) { console.error(x); } }); } }
  const RoomEvent = new Proxy({}, { get: (_, k) => String(k) });
  const Track = { Kind: { Audio: 'audio', Video: 'video' }, Source: { Microphone: 'microphone' } };
  class Room extends Emitter {
    constructor(){ super(); this.remoteParticipants = new Map(); this.numParticipants = 1; this.canPlaybackAudio = true;
      this.state = 'disconnected'; this.micOn = false;
      this.localParticipant = { identity: 'host-x', attributes: {}, setMicrophoneEnabled: async (on) => { this.micOn = !!on; },
        publishData: async () => {}, audioTrackPublications: new Map(), trackPublications: new Map() };
      window.__fakeRooms = (window.__fakeRooms || []); window.__fakeRooms.push(this); }
    // Raum-Metadaten wie vom Server (CreateRoom: {"vh.lang":"en"} nur für EN, apps/agent/lang.py);
    // _route kodiert die Call-Sprache aus POST /api/host-call bzw. /api/invite-room im Fake-Token ("t:en").
    // Anfang "async connect(){ this.state = 'connected';" bleibt: lang_en_ui.py patcht genau ihn.
    async connect(){ this.state = 'connected'; const m = /^t:(\w+)$/.exec(arguments[1] || '');
      if (m) this.metadata = JSON.stringify({ 'vh.lang': m[1] }); setTimeout(() => this.emit('Connected'), 0); }
    async startAudio(){}
    disconnect(){ if (this.state === 'disconnected') return; this.state = 'disconnected'; this.micOn = false; this.emit('Disconnected', 'CLIENT_INITIATED'); }
    _agentJoin(id){ const p = { identity: id, attributes: {}, kind: 'AGENT', trackPublications: new Map(), audioTrackPublications: new Map() };
      this.remoteParticipants.set(id, p); this.numParticipants = this.remoteParticipants.size + 1; this.emit('ParticipantConnected', p); return p; }
  }
  window.LivekitClient = { Room, RoomEvent, Track, DisconnectReason: {}, ConnectionState: {} };
})();
"""

ME_OUT = {"free": {"eur_left": 0.67, "eur_per_day": 0.3}, "balance_eur": None, "email_masked": None}
ME_IN = {"free": {"eur_left": 0.67, "eur_per_day": 0.3}, "balance_eur": 4.2,
         "email_masked": "o***@example.org", "email_verified": True}
API = {
    "/api/free/remaining": {"enabled": True, "eur_left": 0.67, "eur_per_day": 0.3},
    "/api/host-call": {"token": "t", "url": "wss://rtc.test", "room": SLUG, "identity": "host-x"},
    "/api/live/status": {"available": False},
    "/api/billing/config": {"normal": 1.0, "live": 2.0},
    "/api/logout": {"ok": True},
    "/api/funnel/event": {},  # Funnel-Stufe am Raum (Server: 204)
    "/api/version": {"server_commit": "e2e"},  # Versions-Check der Seite (sonst 404 als Console-Error)
    "/api/voice/experimental": {"voices": []},  # eigene Stimmen (#628): Server ohne, sonst 404 als Console-Error
    "/api/me/voice": {"voice": ""},  # Stimme am Konto (#508), angemeldet: keine gewählt
    "/api/bonus/offer": {"show": False},  # Gründer-Bonus nach dem Agent-Call: keine Karte
    "/api/voices": {"groups": [], "default": {}},  # Stimmen-Fenster (voice-window.js), sonst 404 als Console-Error
    "/api/besuch/config": {"stage": "off"},  # Besuchslernen (#1011) aus: keine Leiste, nichts gesendet
    "/api/room/watch-sessions": {"owner": False, "machines": []},  # Sessions im Call: keine, sonst 404 als Console-Error
}


class _H(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *a, **k):
        super().__init__(*a, directory=str(WEB), **k)

    def log_message(self, *a):
        pass

    def do_GET(self):
        p = self.path.split("?")[0]
        if p in ("/", f"/r/{SLUG}"):
            self.path = "/voice.html"
        elif p == "/aufladen":
            self.path = "/aufladen.html"
        return super().do_GET()


def _serve():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


def _route(ctx, state: dict) -> None:
    def api(route):
        path = "/" + route.request.url.split("://", 1)[1].split("/", 1)[1].split("?")[0]
        if path == "/api/logout":
            state["logged_in"] = False
        if path == "/api/me/styles":  # Meine Styles am Konto (#197): angemeldet Liste, sonst 401 wie der Server
            if not state["logged_in"]:
                return route.fulfill(status=401, body="{}", content_type="application/json")
            return route.fulfill(status=200, body=json.dumps({"items": [], "version": 0, "owner": "o1"}),
                                 content_type="application/json")
        body = (ME_IN if state["logged_in"] else ME_OUT) if path == "/api/me" else API.get(path)
        if path == "/api/me" and state["logged_in"] and "has_called" in state:   # Feld seit 26.11.; ohne Schlüssel: alter Server
            body = {**body, "has_called": state["has_called"]}
        if path in ("/api/host-call", "/api/invite-room") and body is not None:   # Call-Sprache wie der Server (vh.lang nur EN)
            try:
                lang = str((json.loads(route.request.post_data or "{}") or {}).get("lang") or "")
            except ValueError:
                lang = ""
            if lang.lower().startswith("en"):
                body = {**body, "token": "t:en"}
        if body is None:
            return route.fulfill(status=404, body="{}", content_type="application/json")
        return route.fulfill(status=200, body=json.dumps(body), content_type="application/json")
    ctx.route("**/api/**", api)
    ctx.route("**/livekit-client*", lambda r: r.fulfill(status=200, body=FAKE_LK,
                                                        content_type="application/javascript"))


def _visible(page) -> bool:
    return page.evaluate("""() => { const b = document.getElementById('btn-vh-delta');
        if (!b || b.hidden) return false; const r = b.getBoundingClientRect();
        return r.width > 0 && r.height > 0 && getComputedStyle(b).visibility !== 'hidden'; }""")


def _wait(page, want: bool, limit_s: float = 4.0) -> None:
    t0 = time.monotonic()
    while time.monotonic() - t0 < limit_s:
        if _visible(page) == want:
            return
        time.sleep(0.05)
    raise AssertionError(f"Delta-Knopf sichtbar={_visible(page)}, erwartet {want}")


def _layout(page) -> str:
    """Knopf im Viewport, keine Überlappung mit dem Haupt-Knopf, Klasse passt zum Knopf."""
    g = page.evaluate("""() => { const d = document.getElementById('btn-vh-delta').getBoundingClientRect();
        const c = document.getElementById('btn-vh-call').getBoundingClientRect();
        return { d: [d.left, d.top, d.right, d.bottom], c: [c.left, c.top, c.right, c.bottom],
                 vw: innerWidth, vh: innerHeight, cls: document.body.classList.contains('vh-first-visit') }; }""")
    d, c = g["d"], g["c"]
    assert g["cls"], "body.vh-first-visit fehlt bei sichtbarem Knopf"
    assert d[0] >= 0 and d[2] <= g["vw"] + 0.5 and d[1] >= 0 and d[3] <= g["vh"] + 0.5, f"außerhalb: {g}"
    overlap = not (d[2] <= c[0] or c[2] <= d[0] or d[3] <= c[1] or c[3] <= d[1])
    assert not overlap, f"Delta überlappt Haupt-Knopf: {g}"
    return f"delta={[round(v) for v in d]} call={[round(v) for v in c]}"


def _shot(page, name: str) -> None:
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(SHOTS) / f"{name}.png"))


def run_viewport(browser, base: str, label: str, ctx_args: dict) -> list[tuple[str, bool, str]]:
    out = []

    def scenario(name, logged_in, fn, **extra):
        state = {"logged_in": logged_in, **extra}
        ctx = browser.new_context(locale="de-DE", permissions=["microphone"], **ctx_args)
        _route(ctx, state)
        page = ctx.new_page()
        errors: list[str] = []
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e: errors.append(str(e)))
        try:
            detail = fn(ctx, page, state)
            assert not errors, f"Console-Errors: {errors}"
            out.append((f"{label}/{name}", True, detail))
        except Exception as e:  # noqa: BLE001
            out.append((f"{label}/{name}", False, f"{e} | console={errors}"))
        finally:
            ctx.close()

    def load(page, path="/"):
        page.goto(base + path)
        page.wait_for_function("() => window.vhMeReady === true", timeout=10000)
        time.sleep(0.3)

    def logged_out(ctx, page, state):
        load(page)
        _wait(page, True)
        _shot(page, f"{label}-logged-out")
        return _layout(page)

    def logged_in(ctx, page, state):
        load(page)
        _wait(page, False)
        assert not page.evaluate("() => document.body.classList.contains('vh-first-visit')")
        _shot(page, f"{label}-logged-in")
        return "Knopf aus, Klasse aus"

    def logged_in_new(ctx, page, state):
        page.add_init_script("try { localStorage.setItem('vh-wallet-v1', 'w_test_token'); } catch (_) {}")
        load(page)
        _wait(page, True)
        _shot(page, f"{label}-logged-in-new")
        # Echtes Handy (Touch-UA): Hauptknopf bleibt, der Delta-Link hat mindestens 44 px Tippfläche.
        m = page.evaluate("""() => { const d = document.getElementById('btn-vh-delta'), c = document.getElementById('btn-vh-call');
            return { tap: document.documentElement.classList.contains('vh-hh-acct'), gate: document.documentElement.classList.contains('vh-handheld'),
                     h: d.getBoundingClientRect().height, call: c.getClientRects().length > 0 }; }""")
        assert m["tap"] == bool(ctx_args.get("has_touch")), f"Marke vh-hh-acct: {m}"
        assert not m["gate"] and m["call"], f"Handy-Weiche für Angemeldete an oder Hauptknopf weg: {m}"
        if m["tap"]:
            assert m["h"] >= 44, f"Tippfläche Delta-Link {m['h']} px < 44"
        else:
            assert m["h"] < 30, f"Desktop-Link verändert: {m['h']} px"
        return f"angemeldet ohne Gespräch: Knopf da, Höhe {round(m['h'])} px; " + _layout(page)

    def new_after_call(ctx, page, state):
        page.add_init_script("try { localStorage.setItem('vh-wallet-v1', 'w_test_token'); } catch (_) {}")
        load(page)
        _wait(page, True)
        page.click("#btn-vh-delta")
        page.wait_for_function("() => window.lkRoom && window.lkRoom.state === 'connected'", timeout=10000)
        _wait(page, False)
        page.evaluate("() => window.lkRoom.disconnect()")  # Auflegen; /api/me meldet weiter has_called false (Buchzeile fehlt noch)
        page.wait_for_function("() => !document.getElementById('btn-vh-call').classList.contains('on')",
                               timeout=5000)
        time.sleep(2.5)  # vhFreeRefreshSoon abwarten
        _wait(page, False)
        return "nach dem ersten Call in dieser Seite bleibt der Knopf aus"

    def login_live(ctx, page, state):
        load(page)
        _wait(page, True)
        state["logged_in"] = True
        other = ctx.new_page()  # Login-Rückweg im anderen Tab legt das Wallet-Token ab
        other.goto(base + "/impressum.html")
        other.evaluate("() => localStorage.setItem('vh-wallet-v1', 'w_test_token')")
        other.close()
        _wait(page, False)
        _shot(page, f"{label}-after-login")
        return "ohne Reload ausgeblendet"

    def logout_live(ctx, page, state):
        page.add_init_script("try { localStorage.setItem('vh-wallet-v1', 'w_test_token'); } catch (_) {}")
        load(page)
        _wait(page, False)
        if page.evaluate("() => document.documentElement.classList.contains('vh-phone')"):
            page.click("#vhm-morebtn")                      # Layout A: Konto im Mehr-Sheet
            page.wait_for_selector("#vhm-acct-out", state="visible", timeout=3000)
            page.click("#vhm-acct-out")
            _wait(page, True)
            page.click("#vhm-more [data-vhm-close]")
            time.sleep(0.5)
        else:
            page.click("#btn-vh-account")
            page.wait_for_selector("#vh-acct-out", state="visible", timeout=3000)
            page.click("#vh-acct-out")
            _wait(page, True)
        assert state["logged_in"] is False, "POST /api/logout kam nicht an"
        _shot(page, f"{label}-after-logout")
        return "ohne Reload eingeblendet; " + _layout(page)

    def after_call(ctx, page, state):
        page.add_init_script("try { localStorage.setItem('vh-seen-v1', '1'); } catch (_) {}")
        load(page)
        _wait(page, True)
        page.click("#btn-vh-delta")
        page.wait_for_function("() => window.lkRoom && window.lkRoom.state === 'connected'", timeout=10000)
        page.evaluate("() => window.lkRoom._agentJoin('agent-AJ_test1')")
        _wait(page, False)
        _shot(page, f"{label}-in-call")
        page.evaluate("() => window.lkRoom.disconnect()")  # Auflegen
        page.wait_for_function("() => !document.getElementById('btn-vh-call').classList.contains('on')",
                               timeout=5000)
        _wait(page, True)
        time.sleep(1.0)  # Farbübergang des Haupt-Knopfs abwarten
        _shot(page, f"{label}-after-call")
        return "im Call aus, nach Auflegen wieder da; " + _layout(page)

    def invite_link(ctx, page, state):
        load(page, f"/r/{SLUG}")
        _wait(page, False)
        return "auf /r/<slug> aus"

    scenario("logged_out", False, logged_out)
    scenario("logged_in", True, logged_in)
    scenario("logged_in_called", True, logged_in, has_called=True)
    scenario("logged_in_new", True, logged_in_new, has_called=False)
    scenario("new_after_call", True, new_after_call, has_called=False)
    scenario("login_live", False, login_live)
    scenario("logout_live", True, logout_live)
    scenario("after_call", False, after_call)
    scenario("invite_link", False, invite_link)
    return out


def main() -> int:
    srv, base = _serve()
    phone = {"device_scale_factor": 3, "is_mobile": True, "has_touch": True,
             "user_agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
                           "(KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"}
    results = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        for label, args in (
            ("320", {"viewport": {"width": 320, "height": 640}, **phone}),
            ("390", {"viewport": {"width": 390, "height": 844}, **phone}),
            ("1280", {"viewport": {"width": 1280, "height": 800}}),
        ):
            results += run_viewport(browser, base, label, args)
        browser.close()
    srv.shutdown()
    ok = all(r[1] for r in results)
    for name, good, detail in results:
        print(f"{'PASS' if good else 'FAIL'} {name}: {detail}")
    print("GRUEN" if ok else "ROT")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
