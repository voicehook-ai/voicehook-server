"""E2E (headless Chromium, gemockter LiveKit-Raum): Knopf „Ton aktivieren“ und Gast-Hinweis.

Vorfall 10.11.2026: Agent-Ton kam an (client-audio recv_s=5.0 lost=0), der Gast hörte nichts und
sah keinen Hinweis (Autoplay-Sperre). Hier blockiert ein gemocktes HTMLMediaElement.play() mit
NotAllowedError, solange window.__blocked gilt.

  sound   Track kommt, play() abgelehnt -> Knopf „Ton aktivieren“ mittig (unter dem Ring), Bericht
          client.audio.stats meldet playing=false, blocked="autoplay"
  click   Klick -> room.startAudio() + play() je Element, Knopf weg, Element spielt, Bericht playing=true
  again   Wiedergabe erneut blockiert (Element pausiert) -> Knopf wieder da
  lk      LiveKit-Weg: canPlaybackAudio=false + AudioPlaybackStatusChanged -> Knopf da; startAudio -> weg
  guest   Einladung, Raum gehört einem Konto (watch-interval account:true), kein vh.owner -> Hinweis
          „Ist das dein Raum? Anmelden“; X merkt es je Raum (localStorage), nach Neuladen weg
  owner   Token mit vh.owner=1 -> kein Hinweis (Positivkontrolle der Gegenrichtung); Laptop dunkel/hell, Handy hell
  login   Anmelden -> Raum verlassen (disconnect), dann /login?next=%2Fr%2F<slug> (nur dieser Pfad)
Je Laptop 1280 und Handy 390, hell und dunkel; Screenshots ton-*.png / ton-gast-*.png / ton-owner-*.png. 0 Console-Errors.
Lauf: uv run --with playwright==1.64.0 python tests/e2e/sound_gate_ui.py [shot_dir]  (Exit 0 = grün)
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))

import std_voice_picker as base_t  # noqa: E402
from operator_alive_ui import FAKE_LK, _serve  # noqa: E402

WORKER, ROOM = base_t.WORKER, base_t.ROOM
INV = "v1.x.eDpo.sig"
SHOTS = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("VH_SHOTS", "")
FAILS: list[str] = []
LK = FAKE_LK.replace("identity: 'host-x', attributes: {},",
                     "identity: (window.__lpIdent || 'host-x'), attributes: (window.__lpAttrs || {}),")
assert LK != FAKE_LK

BLOCK_PLAY = """
window.__blocked = true; window.__plays = 0;
(() => { const orig = HTMLMediaElement.prototype.play;
  HTMLMediaElement.prototype.play = function () { window.__plays++;
    if (window.__blocked && this.srcObject) return Promise.reject(new DOMException('play() blocked', 'NotAllowedError'));
    return orig.call(this); }; })();
// <audio autoplay>: der Browser startet selbst; gesperrt -> sofort wieder pausiert wie die echte Sperre
document.addEventListener('play', (e) => { const t = e.target;
  if (window.__blocked && t && t.srcObject) t.pause(); }, true);
"""

SUBSCRIBE = """(W) => {
  const r = window.lkRoom; const p = r.remoteParticipants.get(W);
  window.__sent = []; window.__starts = 0;
  r.localParticipant.publishData = async (data, opts) => { window.__sent.push({ topic: opts && opts.topic,
    obj: JSON.parse(new TextDecoder().decode(data)) }); };
  r.startAudio = async () => { window.__starts++; window.__blocked = false;
    if (!r.canPlaybackAudio) { r.canPlaybackAudio = true; r.emit('AudioPlaybackStatusChanged', true); } };
  const ac = new AudioContext(); const dst = ac.createMediaStreamDestination();
  const osc = ac.createOscillator(); osc.connect(dst); osc.start();
  const mst = dst.stream.getAudioTracks()[0]; let n = 0;
  const track = { kind: 'audio', mediaStreamTrack: mst, attachedElements: [],
    attach() { const el = document.createElement('audio'); el.srcObject = new MediaStream([mst]); this.attachedElements.push(el); return el; },
    detach() { const e = this.attachedElements; this.attachedElements = []; return e; },
    getRTCStatsReport: async () => { n += 1; return new Map([['x', { type: 'inbound-rtp', kind: 'audio',
      totalSamplesReceived: n * 240000, packetsReceived: n * 250, packetsLost: 0 }]]); } };
  const pub = { trackSid: 'TR_1', track, isSubscribed: true, kind: 'audio' };
  p.audioTrackPublications.set('TR_1', pub); p.trackPublications.set('TR_1', pub);
  r.emit('TrackSubscribed', track, pub, p);
}"""

GATE = """() => { const b = document.getElementById('vh-sound-gate'); if (!b) return null;
  const q = b.getBoundingClientRect(); const els = [...document.querySelectorAll('audio')].filter(e => e.srcObject);
  // Schrift-Helligkeit (0 dunkel .. 1 hell): hell im dunklen, dunkel im hellen Theme (sonst unlesbar)
  const cs = getComputedStyle(b).color, k = cs.startsWith('color(') ? 1 : 255;   // color-mix -> color(srgb 0..1)
  const c = cs.replace(/^color\\(srgb/, '').match(/[\\d.]+/g).map(n => Number(n) / k);
  return { text: b.textContent, cx: q.left + q.width / 2, top: q.top, bottom: q.bottom, w: innerWidth, h: innerHeight,
           bh: q.height, lum: 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2], paused: els.map(e => e.paused) }; }"""

HINT = """() => { const h = document.getElementById('vh-guest-hint');
  if (!h || h.hidden || !h.getClientRects().length) return null;
  const q = h.getBoundingClientRect();
  // überdeckt kein sichtbares Bedienelement oben (Projekt-Auswahl, Fokus-Chip)
  const hit = ['vh-focus-pick', 'vh-focus-chip'].map(id => document.getElementById(id)).filter(e => e && !e.hidden && e.getClientRects().length)
    .some(e => { const r = e.getBoundingClientRect(); return r.left < q.right && r.right > q.left && r.top < q.bottom && r.bottom > q.top; });
  return { text: h.innerText, left: q.left, right: q.right, w: innerWidth, hit }; }"""


GATE_ON = "() => !!document.getElementById('vh-sound-gate')"
HINT_ON = "() => { const h = document.getElementById('vh-guest-hint'); return !!(h && !h.hidden); }"


def _until(page, js: str, ms: int) -> None:
    """Polling statt wait_for_selector (hängt auf der WebGL-Seite trotz sichtbarem Element)."""
    page.wait_for_function(js, timeout=ms, polling=100)


def ck(what: str, ok: bool, info: str = "") -> None:
    print(("ok   " if ok else "FAIL ") + what + ("" if ok else f"  [{info}]"))
    if not ok:
        FAILS.append(what)


def _route(page, st: dict) -> None:
    base_t._route(page, {"logged_in": False, "live": False, "acct": "", "puts": []})

    def extra(route):
        path = "/" + route.request.url.split("://", 1)[1].split("/", 1)[1].split("?")[0]
        st.setdefault("calls", []).append(path)
        if path == "/api/room/watch-interval":
            body = {"owner": False, "account": st.get("account", True)}
        elif path == "/api/room/watch-sessions":   # Sitzungs-Liste der Seite, Gast: leer (sonst 404)
            body = {"owner": False}
        elif path == "/api/token":
            body = {"token": "t", "url": "wss://rtc.test", "room": ROOM, "identity": "gast-x"}
        elif path == "/api/room/status":
            body = {"room": ROOM, "state": "live"}
        else:
            return route.fallback()
        return route.fulfill(status=200, body=json.dumps(body), content_type="application/json")
    page.route("**/api/**", extra)
    page.route("**/livekit-client*", lambda r: r.fulfill(status=200, body=LK, content_type="application/javascript"))
    page.route("**/login?*", lambda r: r.fulfill(status=200, body="<!doctype html><title>login</title>login",
                                                content_type="text/html"))


def _ctx(br, phone: bool, theme: str, extra_init: str = ""):
    vp = {"width": 390, "height": 844} if phone else {"width": 1280, "height": 800}
    ctx = br.new_context(locale="de-DE", permissions=["microphone"], viewport=vp, is_mobile=phone, has_touch=phone,
                         device_scale_factor=2 if phone else 1)
    ctx.add_init_script("try { localStorage.setItem('vh-purpose-dismissed-v1', '1'); localStorage.setItem('vh-purpose-dismissed-v2', '1');"
                        " localStorage.setItem('vh-mode-v1', 'speech');"   # sonst setzt der Erstbesuch-Standard dark
                        f" localStorage.setItem('vh-theme-v1', '{theme}'); }} catch (_) {{}}" + extra_init)
    return ctx


def _join(page, base: str, query: str) -> None:
    page.goto(base + f"/r/{ROOM}{query}")
    _until(page, "() => !!document.getElementById('vh-join-gate')", 45000)   # großzügig: WebGL-Seite auf belasteter Box
    page.click("#vh-join-gate")
    _until(page, "() => !!(window.lkRoom && window.lkRoom.state === 'connected')", 20000)


def _shot(page, name: str) -> None:
    if SHOTS:
        page.wait_for_timeout(500)
        page.screenshot(path=str(Path(SHOTS) / name))


def _errs(page) -> list[str]:
    errs: list[str] = []
    page.on("console", lambda m: errs.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errs.append(str(e)))
    return errs


def sound(br, base: str, phone: bool, theme: str, full: bool) -> None:
    tag = f"{'handy' if phone else 'laptop'}-{'hell' if theme == 'light' else 'dunkel'}"
    ctx = _ctx(br, phone, theme, BLOCK_PLAY)
    page = ctx.new_page()
    errs = _errs(page)
    st: dict = {}
    _route(page, st)
    _join(page, base, "?go=1")
    page.evaluate(f"() => window.lkRoom._agentJoin('{WORKER}')")
    page.evaluate(SUBSCRIBE, WORKER)
    _until(page, GATE_ON, 4000)
    g = page.evaluate(GATE)
    ck(f"{tag} sound: Knopf da, Text", bool(g) and g["text"] == "Ton aktivieren", str(g))
    ck(f"{tag} sound: mittig", bool(g) and abs(g["cx"] - g["w"] / 2) < 4 and g["top"] > g["h"] * 0.2
       and g["bottom"] < g["h"] - 40, str(g))
    ck(f"{tag} sound: Tippfläche >= 44 px hoch", bool(g) and g["bh"] >= 44, str(g))
    ck(f"{tag} sound: Schrift lesbar im Theme", bool(g) and ((g["lum"] < 0.35) if theme == "light" else (g["lum"] > 0.65)),
       str(g))
    page.wait_for_timeout(1500)   # Wisch-Hinweis (Handy, Erstbesuch) läuft nach ~1,2 s an
    ov = page.evaluate("""() => { const b = document.getElementById('vh-sound-gate'), q = b.getBoundingClientRect();
      return ['vh-swipe-hint', 'vh-join-gate'].map(id => document.getElementById(id))
        .filter(e => e && !e.hidden && e.getClientRects().length && getComputedStyle(e).opacity !== '0')
        .filter(e => { const r = e.getBoundingClientRect(); return r.left < q.right && r.right > q.left && r.top < q.bottom && r.bottom > q.top; })
        .map(e => e.id); }""")
    ck(f"{tag} sound: überdeckt nichts (Wisch-Hinweis, Beitritt)", ov == [], str(ov))
    ck(f"{tag} sound: Element paused", bool(g) and g["paused"] == [True], str(g))
    ck(f"{tag} sound: kein Gast-Hinweis im eigenen Call", page.evaluate(HINT) is None
       and "/api/room/watch-interval" not in st.get("calls", []), str(st.get("calls")))
    _shot(page, f"ton-{tag}.png")
    if full:   # Bericht braucht zwei 5-s-Intervalle: nur einmal
        _until(page, "() => window.__sent.some(s => s.topic === 'client.audio.stats')", 16000)
        pk =[s["obj"] for s in page.evaluate("() => window.__sent") if s["topic"] == "client.audio.stats"]
        ck("bericht blockiert: playing=false, blocked=autoplay", bool(pk) and pk[-1].get("playing") is False
           and pk[-1].get("blocked") == "autoplay" and pk[-1].get("recv") == 240000, str(pk))
    page.click("#vh-sound-gate")
    page.wait_for_timeout(900)
    g = page.evaluate(GATE)
    ck(f"{tag} click: startAudio + play, Knopf weg, spielt",
       g is None and page.evaluate("() => window.__starts") >= 1
       and page.evaluate("() => [...document.querySelectorAll('audio')].filter(e => e.srcObject).every(e => !e.paused)"), str(g))
    if full:
        n = len(page.evaluate("() => window.__sent"))
        _until(page, f"() => window.__sent.slice({n}).some(s => s.topic === 'client.audio.stats')", 12000)
        pk = [s["obj"] for s in page.evaluate("() => window.__sent")[n:] if s["topic"] == "client.audio.stats"]
        ck("bericht spielt: playing=true, kein blocked", bool(pk) and pk[-1].get("playing") is True
           and "blocked" not in pk[-1], str(pk))
    # erneut blockiert: Browser pausiert das Element
    page.evaluate("() => { window.__blocked = true; document.querySelectorAll('audio').forEach(e => e.srcObject && e.pause()); }")
    _until(page, GATE_ON, 8000)
    ck(f"{tag} again: Knopf wieder da", page.evaluate(GATE) is not None)
    page.click("#vh-sound-gate")
    page.wait_for_timeout(900)
    ck(f"{tag} again: Klick -> weg", page.evaluate(GATE) is None)
    # LiveKit-Hauptweg
    page.evaluate("() => { const r = window.lkRoom; r.canPlaybackAudio = false; r.emit('AudioPlaybackStatusChanged', false); }")
    _until(page, GATE_ON, 8000)
    ck(f"{tag} lk: canPlaybackAudio=false -> Knopf", page.evaluate(GATE) is not None)
    page.click("#vh-sound-gate")
    page.wait_for_timeout(900)
    ck(f"{tag} lk: startAudio -> weg", page.evaluate(GATE) is None and page.evaluate("() => window.lkRoom.canPlaybackAudio"))
    page.evaluate("() => window.lkRoom.disconnect()")
    page.wait_for_timeout(300)
    ck(f"{tag} aufgelegt: kein Knopf", page.evaluate(GATE) is None)
    ck(f"{tag} console", not errs, "; ".join(errs[:3]))
    ctx.close()


def guest(br, base: str, phone: bool, theme: str, full: bool) -> None:
    tag = f"{'handy' if phone else 'laptop'}-{'hell' if theme == 'light' else 'dunkel'}"
    ctx = _ctx(br, phone, theme)
    page = ctx.new_page()
    errs = _errs(page)
    st: dict = {}
    _route(page, st)
    _join(page, base, f"?invite={INV}")
    _until(page, HINT_ON, 4000)
    h = page.evaluate(HINT)
    ck(f"{tag} guest: Hinweis", bool(h) and "Ist das dein Raum?" in h["text"] and "Anmelden" in h["text"]
       and "Als Gast zählen deine Klicks auf Entscheidungen nicht." in h["text"], str(h))
    ck(f"{tag} guest: im Bild, überdeckt nichts", bool(h) and h["left"] >= 0 and h["right"] <= h["w"] and not h["hit"], str(h))
    ck(f"{tag} theme", page.evaluate("() => document.body.classList.contains('theme-light')") == (theme == "light"))
    _shot(page, f"ton-gast-{tag}.png")
    if full:
        page.click("#vh-guest-hint-x")
        ck("guest X: weg + je Raum gemerkt", page.evaluate(HINT) is None
           and page.evaluate(f"() => localStorage.getItem('vh-guest-hint-x:{ROOM}')") == "1")
        page.evaluate("() => window.lkRoom.disconnect()")
        page.wait_for_timeout(300)
        n = st["calls"].count("/api/room/watch-interval")
        _join(page, base, f"?invite={INV}")
        page.wait_for_timeout(800)
        ck("guest X: nach Neuladen weg, keine Abfrage", page.evaluate(HINT) is None
           and st["calls"].count("/api/room/watch-interval") == n)
        page.evaluate(f"() => localStorage.removeItem('vh-guest-hint-x:{ROOM}')")
        page.evaluate("() => window.lkRoom.disconnect()")
        page.wait_for_timeout(300)
        _join(page, base, f"?invite={INV}")
        _until(page, HINT_ON, 4000)
        page.evaluate("() => { window.__disc = 0; const r = window.lkRoom, d = r.disconnect.bind(r);"
                      " r.disconnect = () => { window.__disc++; return d(); }; window.__discRoom = r; }")
        with page.expect_navigation(url="**/login?*"):
            page.click("#vh-guest-hint-in")
        ck("login: next nur /r/<slug>", page.url.endswith(f"/login?next=%2Fr%2F{ROOM}"), page.url)
    ck(f"{tag} guest console", not errs, "; ".join(errs[:3]))
    ctx.close()


def owner(br, base: str, phone: bool, theme: str, full: bool) -> None:
    tag = f"{'handy' if phone else 'laptop'}-{'hell' if theme == 'light' else 'dunkel'}"
    # Besitzer mit Gast-Präfix (Beleg: gast-ysudky mit owner=1): zählt nur vh.owner, nie der Präfix
    ctx = _ctx(br, phone, theme, "\nwindow.__lpAttrs = { 'vh.owner': '1' }; window.__lpIdent = 'gast-ysudky';")
    page = ctx.new_page()
    errs = _errs(page)
    st: dict = {}
    _route(page, st)
    _join(page, base, f"?invite={INV}")
    page.wait_for_timeout(1000)
    ck(f"{tag} owner gast-…+vh.owner=1: kein Hinweis, keine Abfrage",
       page.evaluate("() => window.lkRoom.localParticipant.identity") == "gast-ysudky" and page.evaluate(HINT) is None
       and "/api/room/watch-interval" not in st.get("calls", []), str(st.get("calls")))
    ck(f"{tag} owner theme", page.evaluate("() => document.body.classList.contains('theme-light')") == (theme == "light"))
    _shot(page, f"ton-owner-{tag}.png")
    ck(f"{tag} owner console", not errs, "; ".join(errs[:3]))
    ctx.close()
    if not full:   # Gegenprobe, Attribut-Update, anonymer Raum: einmal (Laptop dunkel)
        return
    # Gegenprobe: gleiche Gast-Identität OHNE vh.owner -> Hinweis (Positivkontrolle)
    ctx = _ctx(br, False, "dark", "\nwindow.__lpIdent = 'gast-ysudky';")
    page = ctx.new_page()
    st = {}
    _route(page, st)
    _join(page, base, f"?invite={INV}")
    _until(page, HINT_ON, 8000)
    ck("gast-… ohne vh.owner: Hinweis", page.evaluate(HINT) is not None)
    # vh.owner kommt später (Attribut-Update) -> Hinweis weg
    page.evaluate("() => { const r = window.lkRoom, lp = r.localParticipant; lp.attributes = { 'vh.owner': '1' };"
                  " r.emit('ParticipantAttributesChanged', { 'vh.owner': '1' }, lp); }")
    page.wait_for_timeout(300)
    ck("vh.owner nachträglich: Hinweis weg", page.evaluate(HINT) is None)
    ctx.close()
    ctx = _ctx(br, False, "dark")
    page = ctx.new_page()
    st = {"account": False}
    _route(page, st)
    _join(page, base, f"?invite={INV}")
    page.wait_for_timeout(1000)
    ck("anonymer Raum: kein Hinweis", page.evaluate(HINT) is None
       and "/api/room/watch-interval" in st.get("calls", []), str(st.get("calls")))
    ctx.close()


def main() -> int:
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
    srv, base = _serve()
    try:
        with sync_playwright() as pw:
            br = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
            first = True
            for phone in (False, True):
                for theme in ("dark", "light"):
                    sound(br, base, phone, theme, first)
                    guest(br, base, phone, theme, first)
                    first = False
            owner(br, base, False, "dark", True)
            owner(br, base, False, "light", False)
            owner(br, base, True, "light", False)
            br.close()
    finally:
        srv.shutdown()
    print(f"{'OK' if not FAILS else 'FAILED'}: {len(FAILS)} failed check(s)")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
