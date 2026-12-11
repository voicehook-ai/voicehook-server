"""E2E (headless Chromium + ECHTER lokaler API-Server, VH_REQUIRE_OPERATOR_INVITE=1):
"Mit Delta sprechen" -> Agent per Pill "+" dazuholen -> der kopierte Link trägt die Einladung.

Vorher (main 540d3f7): /api/host-call lieferte keine invite_url, vhStartCall hängte die
Einladung nur im Live-Modus an. Der kopierte Link war /r/<slug> und ein Agent bekam mit
Flag 1 ein 403 "operator invite required".

Aufbau: agent.server (FastAPI) läuft in diesem Prozess unter uvicorn mit Flag 1. LiveKit ist
gefakt (Browser: livekit-client-Attrappe; Server: CreateRoom/Dispatch/Bridge-Room gestubbt),
sonst alles echt: Gratis-Euro, Raumanlage, HMAC-Einladung, Operator-Gate. Die Seite kommt
aus web/ (VH_WEB), /api/* wird an den lokalen Server durchgereicht.

Je Viewport (1280 Desktop, 390 Desktop-Fenster, 390 Handy-Emulation = Layout A):
  fresh   Pill "+" sichtbar (Handy: #btn-vh-call statt Pill, siehe chips_add_ai.py)
  call    Klick "Mit Delta sprechen" -> POST /api/host-call -> Call läuft; Pill "+" sichtbar,
          Klick -> Zwischenablage; Link darin = /r/<room>?invite=<hmac> (Handy: KI-Zeile
          #vh-pres-add -> Einladen-Knopf -> Schnipsel)
  join    mit genau diesem Link: CLI-Weg (GET /api/token?invite=1&op_invite=, wie
          voicehook-agent join) 200 und Bridge-Join (POST /api/bridge/join) 200.
          Gegenprobe: derselbe Raum ohne ?invite= -> 403 "operator invite required" (beide Wege)
  after   Auflegen -> Pill "+" wieder sichtbar
0 Console-Errors überall.

Lauf: PYTHONPATH=apps python3 tests/e2e/host_call_invite.py         (Exit 0 = grün)
      VH_WEB=/pfad/zu/main/web ... (Positivkontrolle Frontend: main ROT, Link ohne Einladung)
      VH_CLI_SRC=/pfad/zu/voicehook-agent/src: CLI-Schritt mit den echten CLI-Funktionen
      (_parse_invite, _operator_invite, _mint_token) statt nachgebautem Request.
Screenshots: VH_SHOTS=/verzeichnis (optional).
"""

from __future__ import annotations

import asyncio
import http.server
import os
import re
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[2]
WEB = Path(os.environ.get("VH_WEB") or ROOT / "web")
SHOTS = os.environ.get("VH_SHOTS")
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(ROOT / "apps"))

# Server-Umgebung VOR dem Import von agent.server (liest manches beim Import).
_STATE = tempfile.mkdtemp(prefix="vh-e2e-hc-")
os.environ.update({
    "INVITE_SECRET": "e2e-secret-do-not-use", "LIVEKIT_API_KEY": "API_E2E",
    "LIVEKIT_API_SECRET": "secret_e2e_value_0123456789abcdef", "LIVEKIT_URL": "wss://rtc.test",
    "VH_REQUIRE_OPERATOR_INVITE": "1", "VOICEHOOK_STATE_DIR": _STATE,
})
for k in ("GOOGLE_API_KEY", "GOOGLE_APPLICATION_CREDENTIALS", "VOICEHOOK_BRIDGE_LIVEKIT_URL"):
    os.environ.pop(k, None)  # kein Live-Modus: "Mit Delta sprechen" geht an /api/host-call

import delta_button as base  # noqa: E402  (livekit-client-Attrappe)
import uvicorn  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

from agent import bridge  # noqa: E402
from agent import server as srv  # noqa: E402


class _Pub:
    kind, muted = 1, False


class _Part:
    def __init__(self, identity: str, kind: int) -> None:
        self.identity, self.kind, self.name, self.attributes = identity, kind, identity, {}
        self.track_publications = {"a": _Pub()}


class _Local:
    async def publish_data(self, data: bytes, reliable: bool = True, topic: str = "") -> None:
        return None


class FakeBridgeRoom:
    """Duck-Type livekit.rtc.Room für den Bridge-Join (kein echtes LiveKit)."""

    def __init__(self) -> None:
        self.remote_participants = {p.identity: p for p in (_Part("voice-ai-1", 4), _Part("host-x", 0))}
        self.local_participant = _Local()

    def on(self, ev, cb=None):
        return cb

    async def connect(self, url, token, options=None) -> None:
        return None

    async def disconnect(self) -> None:
        return None


def _stub_livekit() -> None:
    srv._ensure_room = lambda room: None
    srv._ensure_agent_dispatched = lambda *a, **k: None
    srv._room_has_human = lambda room: True
    bridge.ROOM_FACTORY = FakeBridgeRoom
    bridge.ROOM_OPTIONS = lambda: None
    bridge.ALIVE_EVERY_S = 0


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def _api_server() -> str:
    port = _free_port()
    os.environ["VOICEHOOK_PUBLIC_URL"] = f"http://127.0.0.1:{port}"
    cfg = uvicorn.Config(srv.app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(cfg)
    threading.Thread(target=server.run, daemon=True).start()
    t0 = time.monotonic()
    while not server.started:
        if time.monotonic() - t0 > 10:
            raise RuntimeError("API-Server startet nicht")
        time.sleep(0.05)
    return f"http://127.0.0.1:{port}"


class _Web(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *a, **k):
        super().__init__(*a, directory=str(WEB), **k)

    def log_message(self, *a):
        pass

    def do_GET(self):
        p = self.path.split("?")[0]
        if p == "/" or p.startswith("/r/"):
            self.path = "/voice.html"
        return super().do_GET()


def _web_server() -> str:
    s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Web)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{s.server_address[1]}"


def _route(ctx, api: str, hits: list[str]) -> None:
    def fwd(route):
        u = urlparse(route.request.url)
        hits.append(u.path)
        resp = route.fetch(url=api + u.path + (f"?{u.query}" if u.query else ""))
        route.fulfill(response=resp)
    ctx.route("**/api/**", fwd)
    ctx.route("**/livekit-client*", lambda r: r.fulfill(status=200, body=base.FAKE_LK,
                                                        content_type="application/javascript"))


PILL_JS = """() => { const p = document.getElementById('vh-pres-plus');
  return !!p && !p.hidden && getComputedStyle(p).display !== 'none' && p.getClientRects().length > 0
    && p.getBoundingClientRect().width > 0; }"""
ADD_JS = """() => { const b = document.getElementById('vh-pres-add');
  return !!b && !b.hidden && getComputedStyle(b).display !== 'none' && b.getBoundingClientRect().width > 0; }"""


def _wait(fn, what: str, limit_s: float = 6.0) -> None:
    t0 = time.monotonic()
    while time.monotonic() - t0 < limit_s:
        if fn():
            return
        time.sleep(0.05)
    raise AssertionError(f"Timeout: {what}")


def _link_from(text: str) -> str:
    m = re.search(r"https?://[^\s'\"`<>]+/r/[A-Za-z0-9-]+[^\s'\"`<>]*", text or "")
    assert m, f"kein /r/-Link im kopierten Text: {text!r}"
    return m.group(0).rstrip(".,;)")


def _cli_join(link: str, identity: str) -> tuple[int, str]:
    """Wie `voicehook-agent join <link>`: Slug + ?invite= aus dem Link, GET /api/token?invite=1."""
    cli_src = os.environ.get("VH_CLI_SRC")
    if cli_src:
        sys.path.insert(0, cli_src)
        from voicehook_agent import cli as vcli
        api_base, slug = vcli._parse_invite(link)
        res: list[tuple[int, str]] = []

        def go() -> None:  # eigener Thread: Playwright-Sync hält hier schon eine Event-Loop
            try:
                tok = asyncio.run(vcli._mint_token(api_base, slug, identity, name="Claude", model="opus-5.5",
                                                   op_invite=vcli._operator_invite(link)))
                res.append((200, tok.get("room", "")))
            except vcli.TokenMintError as e:
                res.append((e.status, e.detail))
        t = threading.Thread(target=go)
        t.start()
        t.join(15)
        return res[0] if res else (0, "CLI-Join hängt")
    import httpx
    u = urlparse(link)
    slug = u.path.rsplit("/", 1)[-1]
    params = {"room": slug, "identity": identity, "invite": "1", "name": "Claude", "model": "opus-5.5"}
    inv = parse_qs(u.query).get("invite", [""])[0]
    if inv and inv != "1":
        params["op_invite"] = inv
    r = httpx.get(f"{u.scheme}://{u.netloc}/api/token", params=params, timeout=10)
    return r.status_code, r.text


def _bridge_join(api: str, link: str) -> tuple[int, str]:
    import httpx
    r = httpx.post(f"{api}/api/bridge/join", json={"invite_url": link, "name": "Claude", "model": "opus-5.5"},
                   timeout=10)
    if r.status_code == 200:  # Session wieder freigeben
        httpx.post(f"{api}/api/bridge/leave", headers={"Authorization": f"Bearer {r.json()['session']}"}, timeout=10)
    return r.status_code, r.text


def _shot(page, name: str) -> None:
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(SHOTS) / f"{name}.png"))


def run(browser, web: str, api: str, label: str, ctx_args: dict, phone: bool,
        resize: dict | None = None) -> list[tuple[str, bool, str]]:
    ctx = browser.new_context(locale="de-DE", permissions=["microphone", "clipboard-read", "clipboard-write"],
                              **ctx_args)
    hits: list[str] = []
    _route(ctx, api, hits)
    page = ctx.new_page()
    errors: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    out: list[tuple[str, bool, str]] = []
    step = "fresh"
    try:
        page.goto(web + "/")
        page.wait_for_function("() => window.vhMeReady === true", timeout=10000)
        if resize:  # schmales Desktop-Fenster: Chip-Reihe mit Pill (wie chips_add_ai.py)
            page.set_viewport_size(resize)
        time.sleep(0.5)
        if phone:
            assert page.evaluate("() => document.documentElement.classList.contains('vh-phone')"), "kein Handy-Layout"
            assert page.evaluate("() => document.getElementById('btn-vh-call').getClientRects().length > 0"), \
                "Handy: Knopf Deine KI hinzufügen fehlt vor dem Call"
        else:
            assert page.evaluate(PILL_JS), "Pill + vor dem Call nicht sichtbar"
        _shot(page, f"{label}-a-fresh")
        out.append((f"{label}/fresh", True, "Handy: Knopf KI hinzufügen da" if phone else "Pill + sichtbar"))

        step = "call"
        _wait(lambda: page.evaluate("() => { const b = document.getElementById('btn-vh-delta');"
                                    " return !!b && !b.hidden && b.getClientRects().length > 0; }"),
              "Knopf Mit Delta sprechen fehlt")
        page.click("#btn-vh-delta")
        page.wait_for_function("() => window.lkRoom && window.lkRoom.state === 'connected'", timeout=10000)
        assert "/api/host-call" in hits, f"Mit Delta sprechen ging nicht an /api/host-call: {hits}"
        assert "/api/invite-room" not in hits, "unerwartet /api/invite-room"
        room = page.evaluate("() => window.lkRoom && location.pathname.split('/').pop()")
        time.sleep(0.5)
        page.evaluate("() => navigator.clipboard.writeText('')")
        if phone:
            _wait(lambda: page.evaluate(ADD_JS), "Handy: KI-Zeile im Call fehlt")
            page.click("#vh-pres-add")
            _wait(lambda: page.evaluate("() => document.getElementById('vh-invite-btn').classList.contains('copied')"),
                  "Handy: KI-Zeile kopiert nicht")
        else:
            _wait(lambda: page.evaluate(PILL_JS), "Pill + im Call nicht sichtbar")
            page.click("#vh-pres-plus")
        _wait(lambda: page.evaluate("() => navigator.clipboard.readText()") != "", "Zwischenablage leer")
        clip = page.evaluate("() => navigator.clipboard.readText()")
        assert page.evaluate("() => window.lkRoom.state === 'connected'"), "Klick hat aufgelegt"
        link = _link_from(clip)
        _shot(page, f"{label}-b-call")
        assert f"/r/{room}" in link, f"Link {link} zeigt nicht auf Raum {room}"
        inv = parse_qs(urlparse(link).query).get("invite", [""])[0]
        assert inv and inv != "1", f"kopierter Link ohne Einladung: {link}"
        out.append((f"{label}/call", True, f"host-call -> Raum {room}; kopiert: /r/{room}?invite=<{len(inv)} Zeichen>"))

        step = "join"
        api_link = api + urlparse(link).path + "?" + urlparse(link).query  # gleicher Link, API-Host
        st, body = _cli_join(api_link, f"claude-e2e-{label.replace('/', '-')}")
        assert st == 200, f"CLI-Join mit kopiertem Link: {st} {body}"
        bst, bbody = _bridge_join(api, api_link)
        assert bst == 200, f"Bridge-Join mit kopiertem Link: {bst} {bbody}"
        bare = api + urlparse(link).path
        gst, gbody = _cli_join(bare, f"claude-e2e-bare-{label.replace('/', '-')}")
        assert gst == 403 and "operator invite required" in gbody, f"Gegenprobe CLI ohne Einladung: {gst} {gbody}"
        gbst, gbbody = _bridge_join(api, bare)
        assert gbst == 403 and "operator invite required" in gbbody, f"Gegenprobe Bridge ohne Einladung: {gbst} {gbbody}"
        out.append((f"{label}/join", True, "CLI 200, Bridge 200; ohne Einladung CLI 403, Bridge 403"))

        step = "after"
        page.click("#btn-vh-call")  # Auflegen
        _wait(lambda: page.evaluate("() => !window.lkRoom || window.lkRoom.state !== 'connected'"), "Auflegen")
        time.sleep(0.5)
        if phone:
            assert page.evaluate("() => document.getElementById('btn-vh-call').getClientRects().length > 0"), \
                "Handy: Knopf nach Auflegen weg"
        else:
            _wait(lambda: page.evaluate(PILL_JS), "Pill + nach Auflegen nicht sichtbar")
        _shot(page, f"{label}-c-after")
        assert not errors, f"Console-Errors: {errors}"
        out.append((f"{label}/after", True, "nach Auflegen " + ("Knopf da" if phone else "Pill + sichtbar") + ", 0 Console-Errors"))
    except Exception as e:  # noqa: BLE001
        out.append((f"{label}/{step}", False, f"{e} | console={errors}"))
    finally:
        ctx.close()
    return out


def main() -> int:
    _stub_livekit()
    api = _api_server()
    web = _web_server()
    results: list[tuple[str, bool, str]] = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            desk = {"viewport": {"width": 1280, "height": 800}}
            for label, ctx_args, phone, resize in (
                ("1280", desk, False, None),
                ("390-fenster", desk, False, {"width": 390, "height": 844}),
                ("390-handy", {**pw.devices["iPhone 13"], "is_mobile": True, "has_touch": True}, True, None),
                ("320-handy", {"viewport": {"width": 320, "height": 640}, "is_mobile": True, "has_touch": True,
                               "device_scale_factor": 2}, True, None),
            ):
                ctx_args = {k: v for k, v in ctx_args.items() if k != "default_browser_type"}
                results += run(browser, web, api, label, ctx_args, phone, resize)
        finally:
            browser.close()
    for name, ok, detail in results:
        print(f"{'PASS' if ok else 'FAIL'} {name}: {detail}")
    bad = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(bad)}/{len(results)} grün")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
