"""E2E (headless Chromium + ECHTER lokaler API-Server): Call-Sprache Englisch (Produktentscheidung 09.10.2026).

LiveKit ist gefakt wie in host_call_invite.py; die Attrappe holt die Raum-Metadaten aber
vom Server-Stub (/__lkmeta), der genau den CreateRoom-Body von agent.server speichert
(_create_room_body). Gegen ein echtes livekit-server 1.13.7 ist geprüft: der Teilnehmer
sieht genau diese Metadaten.

Je Viewport (1280 Desktop, 390 Handy-Emulation = Layout A):
  en-fresh   Browser en-US: Seite englisch (html lang, Knöpfe), Pill "+" bzw. Handy-Knopf da,
             alle D.de-Schlüssel haben eine D.en-Fassung
  en-call    "Talk to Delta" -> POST /api/host-call mit lang=en -> CreateRoom mit
             {"vh.lang":"en"}; Call-UI englisch; Einladung trägt ?lang=en; Auflegen -> Pill da
  design     Design-Panel englisch (Screenshot)
  switch     Browser de-DE: Seite deutsch; Menü Sprache -> English -> Reload, englisch,
             host-call mit lang=en; zurück auf Deutsch -> host-call ohne Englisch (Raum wie bisher)
  live       im Call umschalten (Bug 17.10. ALK2): mit Delta im Raum geht delta.lang an den
             Worker, die Attrappe antwortet wie der Worker mit RoomMetadataChanged -> Call und
             Oberfläche englisch, Umschalter nicht mehr vorgemerkt; antwortet der Worker
             {via: failed}, gilt die Wahl wie bisher ab dem nächsten Call (Toast)
  guest      Browser de-DE öffnet /r/<raum>?invite=..&lang=en -> sofort englisch; ohne lang=
             im Link schaltet die Raum-Sprache beim Beitritt um; alter Raum ohne Metadaten
             lässt die Oberfläche deutsch
0 Console-Errors überall.

Lauf: PYTHONPATH=apps python3 tests/e2e/lang_en_ui.py      (Exit 0 = grün)
      VH_WEB=/pfad/zu/main/web ...  Gegenprobe: main ist ROT (kein Umschalter, kein lang)
Screenshots: VH_SHOTS=/verzeichnis (optional).
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(ROOT / "apps"))

_STATE = tempfile.mkdtemp(prefix="vh-e2e-lang-")
os.environ.update({
    "INVITE_SECRET": "e2e-secret-do-not-use", "LIVEKIT_API_KEY": "API_E2E",
    "LIVEKIT_API_SECRET": "secret_e2e_value_0123456789abcdef", "LIVEKIT_URL": "wss://rtc.test",
    "VOICEHOOK_STATE_DIR": _STATE,
})
for k in ("GOOGLE_API_KEY", "GOOGLE_APPLICATION_CREDENTIALS", "VOICEHOOK_BRIDGE_LIVEKIT_URL"):
    os.environ.pop(k, None)

import host_call_invite as hc  # noqa: E402  (Server, Web, Routing, Attrappe)
from playwright.sync_api import sync_playwright  # noqa: E402

from agent import server as srv  # noqa: E402
from agent.tokens import mint_invite  # noqa: E402

SHOTS = os.environ.get("VH_SHOTS")
CREATED: dict[str, dict] = {}  # Raum -> CreateRoom-Body (wie an LiveKit geschickt)


def _room_body(room: str) -> dict | None:
    """CreateRoom-Body ohne departureTimeout (seit #247 immer gesetzt, hier nicht Thema);
    dass er da ist und positiv, prüfen wir mit."""
    b = CREATED.get(room)
    if b is None:
        return None
    b = dict(b)
    dt = b.pop("departureTimeout", None)
    assert isinstance(dt, int) and dt > 0, f"CreateRoom ohne departureTimeout: {CREATED.get(room)}"
    return b

# Attrappe mit Raum-Metadaten: Raumname aus dem JWT (video.room), Metadaten vom Stub
FAKE_LK = hc.base.FAKE_LK.replace(
    "async connect(){ this.state = 'connected';",
    "async connect(url, token){ try { const p = JSON.parse(atob(String(token).split('.')[1]"
    ".replace(/-/g, '+').replace(/_/g, '/'))); const r = await fetch('/__lkmeta?room=' +"
    " encodeURIComponent((p.video || {}).room || '')); this.metadata = (await r.json()).metadata"
    " || ''; } catch (_) { this.metadata = ''; } this.name = ''; this.state = 'connected';")
assert FAKE_LK != hc.base.FAKE_LK, "Attrappe nicht gepatcht"


class _Web(hc._Web):
    def do_GET(self):  # noqa: N802  wie Caddy: /en -> en.html (englische Startseite), sonst voice.html
        if self.path.split("?")[0] in ("/en", "/en/"):
            self.path = "/en.html"
            return super(hc._Web, self).do_GET()
        return super().do_GET()


def _web_server() -> str:
    import http.server
    import threading

    s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Web)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{s.server_address[1]}"


def _stub() -> None:
    hc._stub_livekit()
    srv._ensure_room = lambda room: CREATED.setdefault(room, srv._create_room_body(room))


def _route(ctx, api: str, posts: list[tuple[str, dict]]) -> None:
    def fwd(route):
        u = urlparse(route.request.url)
        if route.request.method == "POST":
            try:
                posts.append((u.path, json.loads(route.request.post_data or "{}")))
            except ValueError:
                posts.append((u.path, {}))
        try:  # Kontext schon zu (Seite lud neu / Test fertig): Antwort verwerfen
            resp = route.fetch(url=api + u.path + (f"?{u.query}" if u.query else ""))
            route.fulfill(response=resp)
        except Exception:  # noqa: BLE001
            pass

    def meta(route):
        room = parse_qs(urlparse(route.request.url).query).get("room", [""])[0]
        body = CREATED.get(room) or {}
        route.fulfill(status=200, body=json.dumps({"metadata": body.get("metadata", "")}),
                      content_type="application/json")
    ctx.route("**/api/**", fwd)
    ctx.route("**/__lkmeta*", meta)
    ctx.route("**/livekit-client*", lambda r: r.fulfill(status=200, body=FAKE_LK,
                                                        content_type="application/javascript"))


def _shot(page, name: str) -> None:
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(SHOTS) / f"{name}.png"))


def _ui(page) -> dict:
    return page.evaluate("""() => ({
      lang: document.documentElement.lang, vh: window.VH_LANG,
      delta: (document.querySelector('#btn-vh-delta') || {}).textContent || '',
      title: document.title,
      call: (document.getElementById('btn-vh-call') || {}).title || '',
      langOn: [...document.querySelectorAll('#vh-foot-lang [data-lang]')].filter(b => b.classList.contains('on')).map(b => b.dataset.lang),
    })""")


def _ready(page) -> None:
    page.wait_for_function("() => window.vhMeReady === true", timeout=10000)
    time.sleep(0.4)


def _ctx(browser, locale: str, args: dict):
    ctx = browser.new_context(locale=locale, permissions=["microphone", "clipboard-read", "clipboard-write"], **args)
    return ctx


def _errs(page) -> list[str]:
    errs: list[str] = []
    page.on("console", lambda m: errs.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errs.append(str(e)))
    return errs


def _pill_or_add(page, phone: bool) -> bool:
    if phone:
        # Echtes Handy zeigt vor dem Call die Handy-Weiche (mobile_gate.py): kein "Deine KI hinzufügen",
        # der Einstieg ist "Probier die Stimme" (#btn-vh-delta). 07.12.2026: die alte Erwartung war rot.
        return page.evaluate("() => ['btn-vh-call', 'btn-vh-delta'].some(i => { const e = document.getElementById(i);"
                             " return !!e && e.getClientRects().length > 0; })")
    return page.evaluate(hc.PILL_JS)


def run_en(browser, web, api, label, args, phone) -> list:
    srv._HOST_HITS.clear()  # IP-Ratenlimit (5 je 10 min) gilt nicht über Testschritte
    out = []
    ctx = _ctx(browser, "en-US", args)
    posts: list = []
    _route(ctx, api, posts)
    page = ctx.new_page()
    errs = _errs(page)
    step = "en-fresh"
    try:
        page.goto(web + "/")
        _ready(page)
        ui = _ui(page)
        assert ui["lang"] == "en" and ui["vh"] == "en", ui
        assert "One board for all your coding agents" in ui["title"], ui
        missing = page.evaluate("() => Object.keys(VH_I18N.de).filter(k => VH_I18N.en[k] == null)")
        assert not missing, f"D.en fehlt: {missing}"
        assert _pill_or_add(page, phone), "Pill + / Handy-Knopf fehlt vor dem Call"
        assert ui["langOn"] == ["en"], ui
        _shot(page, f"{label}-1-landing-en")
        out.append((f"{label}/{step}", True, f"html lang=en, D.en vollständig, Delta-Knopf '{ui['delta'].strip()}'"))

        step = "en-call"
        hc._wait(lambda: page.evaluate("() => { const b = document.getElementById('btn-vh-delta');"
                                       " return !!b && !b.hidden && b.getClientRects().length > 0; }"),
                 "Talk to Delta fehlt")
        page.click("#btn-vh-delta")
        page.wait_for_function("() => window.lkRoom && window.lkRoom.state === 'connected'", timeout=10000)
        hc_posts = [b for p, b in posts if p == "/api/host-call"]
        assert hc_posts and hc_posts[-1].get("lang") == "en", f"host-call ohne lang=en: {posts}"
        room = page.evaluate("() => location.pathname.split('/').pop()")
        assert _room_body(room) == {"name": room, "metadata": '{"vh.lang":"en"}'}, CREATED.get(room)
        time.sleep(0.6)
        assert page.evaluate("() => window.VH_CALL_LANG") == "en"
        assert page.evaluate("() => document.getElementById('btn-vh-call').title") == "End call"
        assert _pill_or_add(page, phone) if not phone else page.evaluate(hc.ADD_JS), "Pill + / KI-Zeile im Call fehlt"
        page.evaluate("() => navigator.clipboard.writeText('')")
        if phone:
            page.click("#vh-pres-add")
        else:
            page.click("#vh-pres-plus")
        hc._wait(lambda: page.evaluate("() => navigator.clipboard.readText()") != "", "Zwischenablage leer")
        clip = page.evaluate("() => navigator.clipboard.readText()")
        link = hc._link_from(clip)
        assert "lang=en" in link and "Kannst du" not in clip and "Einladung" not in clip, clip
        _shot(page, f"{label}-2-call-en")
        out.append((f"{label}/{step}", True, f"host-call lang=en -> CreateRoom {CREATED[room]}; Einladung {urlparse(link).query.split('&')[-1]}"))

        step = "design"
        page.evaluate("() => document.getElementById('btn-vh-design').click()")
        hc._wait(lambda: page.evaluate("() => !document.getElementById('vh-design-panel').hidden"), "Design-Panel")
        assert page.evaluate("() => document.getElementById('vh-dp-title').textContent") == "Look"
        time.sleep(0.4)
        _shot(page, f"{label}-3-design-en")
        page.keyboard.press("Escape")
        page.evaluate("() => { const x = document.getElementById('vh-dp-close'); if (x && !document.getElementById('vh-design-panel').hidden) x.click(); }")
        out.append((f"{label}/{step}", True, "Design-Panel 'Look'"))

        step = "after"
        page.click("#btn-vh-call")
        hc._wait(lambda: page.evaluate("() => !window.lkRoom || window.lkRoom.state !== 'connected'"), "Auflegen")
        time.sleep(0.5)
        hc._wait(lambda: _pill_or_add(page, phone), "Pill + / Knopf nach Auflegen fehlt")
        assert not errs, f"Console-Errors: {errs}"
        out.append((f"{label}/{step}", True, "nach Auflegen Pill/Knopf da, 0 Console-Errors"))
    except Exception as e:  # noqa: BLE001
        out.append((f"{label}/{step}", False, f"{e} | console={errs}"))
    finally:
        ctx.close()
    return out


def _open_lang_menu(page, phone: bool) -> None:
    if phone:
        page.click("#vhm-morebtn")
        hc._wait(lambda: page.evaluate("() => { const b = document.querySelector('#vhm-more #vh-foot-lang [data-lang=en]');"
                                       " return !!b && b.getBoundingClientRect().height > 0; }"), "Sprache im Mehr-Sheet")
    else:
        page.click("#vh-burger")
        hc._wait(lambda: page.evaluate("() => !document.getElementById('vh-foot-menu').hidden"), "Menü")
    page.evaluate("() => document.getElementById('vh-lang-note').scrollIntoView({block: 'end'})")
    time.sleep(0.3)


def run_switch(browser, web, api, label, args, phone) -> list:
    srv._HOST_HITS.clear()  # IP-Ratenlimit (5 je 10 min) gilt nicht über Testschritte
    out = []
    ctx = _ctx(browser, "de-DE", args)
    posts: list = []
    _route(ctx, api, posts)
    page = ctx.new_page()
    errs = _errs(page)
    step = "switch-de"
    try:
        page.goto(web + "/")
        _ready(page)
        ui = _ui(page)
        assert ui["vh"] == "de" and ui["langOn"] == ["de"], ui
        _open_lang_menu(page, phone)
        _shot(page, f"{label}-4-menu-de")
        sel = ("#vhm-more " if phone else "#vh-foot-menu ") + "[data-lang=en]"
        with page.expect_navigation():
            page.click(sel)
        _ready(page)
        ui = _ui(page)
        assert ui["vh"] == "en" and ui["lang"] == "en" and ui["langOn"] == ["en"], ui
        assert page.evaluate("() => localStorage.getItem('vh.lang')") == "en"
        _open_lang_menu(page, phone)
        _shot(page, f"{label}-5-menu-en")
        page.keyboard.press("Escape")
        out.append((f"{label}/{step}", True, "de-DE: Menü English -> Reload, Seite englisch, gemerkt"))

        step = "switch-call"
        page.goto(web + "/")
        _ready(page)
        start, api_path = ("#btn-vh-delta", "/api/host-call") if phone else ("#btn-vh-call", "/api/invite-room")
        page.click(start)  # Rechner: "Add your AI" (/api/invite-room); Handy-Weiche: "Probier die Stimme" (/api/host-call)
        page.wait_for_function("() => window.lkRoom && window.lkRoom.state === 'connected'", timeout=10000)
        body = [b for p, b in posts if p == api_path][-1]
        assert body.get("lang") == "en", body
        # im Call: Wahl gilt ab dem nächsten Call, kein Reload, Raum bleibt englisch
        page.evaluate("() => window.vhLangPick('de')")
        time.sleep(0.3)
        assert page.evaluate("() => window.lkRoom.state") == "connected", "Sprachwahl hat aufgelegt"
        assert page.evaluate("() => document.getElementById('vh-lang-note').textContent") == "applies from the next call"
        page.click("#btn-vh-call")
        hc._wait(lambda: page.evaluate("() => window.VH_LANG") == "de", "nach Auflegen Deutsch")
        n = len(posts)
        time.sleep(0.4)
        page.click(start)
        page.wait_for_function("() => window.lkRoom && window.lkRoom.state === 'connected'", timeout=10000)
        body = [b for p, b in posts[n:] if p == api_path][-1]
        room = page.evaluate("() => location.pathname.split('/').pop()")
        assert body.get("lang") == "de", body
        if not phone:   # CreateRoom-Vertrag des Einladungswegs; der Delta-Weg trägt die Sprache als Metadatum
            assert _room_body(room) == {"name": room}, (body, CREATED[room])
        page.click("#btn-vh-call")
        assert not errs, f"Console-Errors: {errs}"
        out.append((f"{label}/{step}", True, "invite-room lang=en; Wahl im Call -> nächster Call de, CreateRoom wie bisher"))
    except Exception as e:  # noqa: BLE001
        out.append((f"{label}/{step}", False, f"{e} | console={errs}"))
    finally:
        ctx.close()
    return out


# Attrappe des Workers (langswitch.py): Delta tritt bei, delta.lang an ihn schreibt vh.lang in
# die Raum-Metadaten (RoomMetadataChanged) bzw. meldet {via: "failed"} zurück.
LIVE_WORKER_JS = """(mode) => {
  const r = window.lkRoom; const w = r._agentJoin('agent-AJ_e2e');
  window.__langSent = [];
  r.localParticipant.publishData = async (data, opts) => {
    if (!opts || opts.topic !== 'delta.lang') return;
    const o = JSON.parse(new TextDecoder().decode(data)); window.__langSent.push(o);
    setTimeout(() => {
      if (mode === 'ok') {
        r.metadata = JSON.stringify({ 'vh.lang': o.lang }); r.emit('RoomMetadataChanged', r.metadata);
        // wie der Worker nach STT/Stimme/Prompt: {lang, ready:true} gibt die Sperre der Seite frei
        r.emit('DataReceived', new TextEncoder().encode(JSON.stringify({ lang: o.lang, via: 'switch', ready: true })), w, 0, 'delta.lang');
      }
      else r.emit('DataReceived', new TextEncoder().encode(JSON.stringify({ lang: 'de', via: 'failed' })), w, 0, 'delta.lang');
    }, 120);
  };
}"""


def run_live(browser, web, api, label, args, phone) -> list:
    srv._HOST_HITS.clear()
    out = []
    ctx = _ctx(browser, "de-DE", args)
    posts: list = []
    _route(ctx, api, posts)
    page = ctx.new_page()
    errs = _errs(page)
    step = "live-switch"
    try:
        page.goto(web + "/")
        _ready(page)
        page.click("#btn-vh-delta" if phone else "#btn-vh-call")   # Handy-Weiche: Einstieg über "Probier die Stimme"
        page.wait_for_function("() => window.lkRoom && window.lkRoom.state === 'connected'", timeout=10000)
        assert page.evaluate("() => window.VH_CALL_LANG") == "de"
        page.evaluate(LIVE_WORKER_JS, "ok")
        page.evaluate("() => window.vhLangPick('en')")
        assert page.evaluate("() => document.getElementById('vh-lang-note').textContent") == "Call wird für alle umgestellt"
        hc._wait(lambda: page.evaluate("() => window.VH_CALL_LANG") == "en", "Call-Sprache folgt nicht")
        time.sleep(0.2)
        assert page.evaluate("() => window.__langSent") == [{"lang": "en"}]
        ui = _ui(page)
        assert ui["vh"] == "en" and ui["lang"] == "en", ui
        assert page.evaluate("() => window.lkRoom.state") == "connected", "Umschalten hat aufgelegt"
        tog = "#vhm-lang" if phone else "#btn-vh-lang"
        assert not page.evaluate(f"() => document.querySelector('{tog}').classList.contains('pending')")
        assert page.evaluate("() => document.getElementById('vh-lang-note').textContent") == "for page and call"
        assert page.evaluate("() => { const t = document.getElementById('vh-tuo-toast'); return !t || t.hidden"
                             " || !/next call|nächsten Call/.test(t.textContent); }"), "Hinweis 'nächster Call' steht"
        assert page.evaluate("() => localStorage.getItem('vh.lang')") == "en"
        _shot(page, f"{label}-live-1-en")
        out.append((f"{label}/{step}", not errs, "im Call DE->EN: Call + Oberfläche englisch, nichts vorgemerkt"
                    if not errs else f"Console-Errors: {errs}"))
        step = "live-revert"   # Review 17.10.: zurückgeklickt, bevor der Wechsel ankam
        page.evaluate("() => { window.vhLangPick('de'); window.vhLangPick('en'); }")
        sent = page.evaluate("() => window.__langSent.slice(-2)")
        assert sent == [{"lang": "de"}, {"lang": "en"}], sent
        time.sleep(0.8)
        assert page.evaluate("() => window.VH_CALL_LANG") == "en"
        assert page.evaluate("() => window.VH_LANG") == "en"
        assert not page.evaluate(f"() => document.querySelector('{tog}').classList.contains('pending')")
        assert page.evaluate("() => document.getElementById('vh-lang-note').textContent") == "for page and call"
        out.append((f"{label}/{step}", not errs, "DE und sofort zurück EN: Call bleibt bei der letzten Wahl"))
        step = "live-failed"
        page.evaluate(LIVE_WORKER_JS.replace("_agentJoin('agent-AJ_e2e')", "remoteParticipants.get('agent-AJ_e2e')"),
                      "fail")
        page.evaluate("() => window.vhLangPick('de')")
        hc._wait(lambda: page.evaluate("() => { const t = document.getElementById('vh-tuo-toast');"
                                       " return !!t && !t.hidden && /next call/.test(t.textContent); }"),
                 "kein Hinweis 'next call'")
        assert page.evaluate("() => window.VH_CALL_LANG") == "en"
        assert page.evaluate(f"() => document.querySelector('{tog}').classList.contains('pending')")
        assert page.evaluate("() => document.getElementById('vh-lang-note').textContent") == "applies from the next call"
        page.click("#btn-vh-call")
        hc._wait(lambda: page.evaluate("() => window.VH_LANG") == "de", "nach Auflegen Deutsch")
        assert not errs, f"Console-Errors: {errs}"
        out.append((f"{label}/{step}", True, "Worker meldet failed: Wahl gilt ab dem nächsten Call"))
    except Exception as e:  # noqa: BLE001
        out.append((f"{label}/{step}", False, f"{e} | console={errs}"))
    finally:
        ctx.close()
    return out


def run_guest(browser, web, api, label, args, phone) -> list:
    srv._HOST_HITS.clear()  # IP-Ratenlimit (5 je 10 min) gilt nicht über Testschritte
    out = []
    step = "guest"
    try:
        for case, room_lang, qs_lang, want_boot, want_call in (
            ("link", "en", True, "en", "en"),
            ("meta", "en", False, "de", "en"),
            ("old-de", None, False, "de", "de"),
        ):
            room = srv.gen_slug()
            srv._set_room_lang(room, room_lang)
            srv.freetier.register_room_if_absent(room, "normal")
            CREATED.pop(room, None)
            srv._ensure_room(room)
            ctx = _ctx(browser, "de-DE", args)
            posts: list = []
            _route(ctx, api, posts)
            page = ctx.new_page()
            errs = _errs(page)
            url = f"{web}/r/{room}?invite={mint_invite(room, 600)}&go=1" + ("&lang=en" if qs_lang else "")
            page.goto(url)
            _ready(page)
            assert page.evaluate("() => window.VH_LANG") == want_boot, (case, "boot", _ui(page))
            hc._wait(lambda p=page: p.evaluate("() => !!document.getElementById('vh-join-gate')"), "Join-Gate")
            gate = page.evaluate("() => document.getElementById('vh-join-gate').textContent")
            page.click("#vh-join-gate")
            page.wait_for_function("() => window.lkRoom && window.lkRoom.state === 'connected'", timeout=10000)
            hc._wait(lambda p=page, w=want_call: p.evaluate("() => window.VH_LANG") == w,
                     f"{case}: Oberfläche {want_call}")
            ui = _ui(page)
            assert ui["lang"] == want_call, (case, ui)
            if case == "meta":
                _shot(page, f"{label}-6-guest-en")
            page.click("#btn-vh-call")
            time.sleep(0.3)
            assert not errs, f"{case}: Console-Errors: {errs}"
            ctx.close()
            out.append((f"{label}/{step}-{case}", True, f"Start {want_boot} (Gate '{gate}'), im Call {want_call}"))
    except Exception as e:  # noqa: BLE001
        out.append((f"{label}/{step}", False, str(e)))
    return out


def main() -> int:
    _stub()
    api = hc._api_server()
    web_srv = _web_server()
    results: list = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            desk = {"viewport": {"width": 1280, "height": 800}}
            phone = {k: v for k, v in {**pw.devices["iPhone 13"], "is_mobile": True, "has_touch": True}.items()
                     if k not in ("default_browser_type", "locale")}
            for label, args, is_phone in (("1280", desk, False), ("390", phone, True)):
                results += run_en(browser, web_srv, api, label, args, is_phone)
                results += run_switch(browser, web_srv, api, label, args, is_phone)
                results += run_live(browser, web_srv, api, label, args, is_phone)
                results += run_guest(browser, web_srv, api, label, args, is_phone)
        finally:
            browser.close()
    for name, ok, detail in results:
        print(f"{'PASS' if ok else 'FAIL'} {name}: {detail}")
    bad = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(bad)}/{len(results)} grün")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
