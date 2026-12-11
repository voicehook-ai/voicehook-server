"""E2E Datenschutz im Call (Produktentscheidung 22.10.2026, Live-Call vom Handy, In-App-Browser der Claude-App).

Echter lokaler livekit-server, echter livekit-client im Browser (headless Chromium), /api/* gemockt.
Ein Python-Peer (Kind AGENT) spielt Audio, ein Agent-Peer (vh.role=agent) prüft von außen, ob die
Mikro-Spur des Menschen stumm ist bzw. ob er noch im Raum ist.

  a  Hintergrund (Handy 375 px, Tablet 1280 px), Standard seit Produktentscheidung 15.11.: hidden -> Mikro bleibt an,
     kein Auflegen. Alte Pause nur mit ?bgpause=1: visibilitychange hidden -> Spur aus, Veröffentlichung
     stumm (auch beim Peer), Titel und Hinweis "Mikro pausiert"; zurück -> "Weiter im Call?", Mikro
     bleibt aus bis zum Klick; Klick -> Spur wieder live. Frist abgelaufen -> aufgelegt, Peer sieht
     den Menschen nicht mehr. pagehide (weggewischt) mit ?bgpause=1 -> aufgelegt, Spur gestoppt.
     Standard Handy: hidden + freeze + gestoppte Spur -> nach resume ohne Klick wieder live (ggf. per
     Neuaufbau). Rechner 1280 px:
     verdeckt lässt das Mikro an (Absicht), pagehide legt auf.
  b  Mikro verweigert: verbunden, Hinweis mit Anleitung je Browser (iPhone Safari / Chrome), In-App
     (Claude-App): Link kopieren statt "Im Browser öffnen", Kopieren liefert den Raum-Link; hängende
     Mikro-Anfrage: nach der Frist Hinweis statt Hängen.
  c  zwei Tabs im selben Browser, selber Raum: der alte Tab wird stumm (Mikro UND Ton, beim Peer
     stumm) mit "Call läuft in einem anderen Fenster. Hierher holen?"; Klick tauscht.
  d  Auflegen-Knopf im Call sichtbar, im Bild und nicht verdeckt (auch mit Hinweis-Karte und offener
     Mitschrift am Handy), Klick legt auf.
Je 375 und 1280 px, DE und EN, 0 Console-Errors. Screenshots nach <shot_dir>/micprivacy-*.png.

Lauf: LIVEKIT_SERVER_BIN=... python3 tests/e2e/mic_privacy_ui.py [shot_dir]   (Exit 0 = grün)
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import multi_operator_ui as mo  # noqa: E402
import speaker_mute as sm  # noqa: E402  (Sinus-Audio-Peer)
from playwright.sync_api import sync_playwright  # noqa: E402

SHOTS = sys.argv[1] if len(sys.argv) > 1 else None
FAIL: list[str] = []
SECOND = "gast-second"
UA_IPHONE = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) "
             "Version/17.5 Mobile/15E148 Safari/604.1")
UA_IPAD = ("Mozilla/5.0 (iPad; CPU OS 17_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) "
           "Version/17.5 Mobile/15E148 Safari/604.1")
UA_CLAUDE = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) "
             "Mobile/15E148 Claude/1.250.0")
INIT = """(() => { window.__denyMic = %(deny)s; window.__hangMic = %(hang)s; window.__opened = '';
  %(extra)s
  const md = navigator.mediaDevices, o = md && md.getUserMedia && md.getUserMedia.bind(md);
  if (o) md.getUserMedia = (c) => (c && c.audio && window.__hangMic) ? new Promise(() => {})
    : (window.__denyMic && c && c.audio) ? Promise.reject(new DOMException('Permission denied', 'NotAllowedError')) : o(c);
  window.open = (u) => { window.__opened = String(u); return null; };
  window.__vis = (hidden) => {
    Object.defineProperty(document, 'hidden', { configurable: true, get: () => hidden });
    Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => hidden ? 'hidden' : 'visible' });
    document.dispatchEvent(new Event('visibilitychange'));
  }; })();"""
STATE = """() => { const r = window.lkRoom; const p = r && [...r.localParticipant.audioTrackPublications.values()][0];
  const t = p && p.track && p.track.mediaStreamTrack; const toast = document.getElementById('vh-tuo-toast');
  const audios = [...document.querySelectorAll('audio')].filter(a => a.srcObject && a.id !== 'livekit-dummy-audio-el');
  return { state: r ? r.state : null, track: t ? t.readyState : null, enabled: t ? t.enabled : null,
           pubMuted: p ? !!p.isMuted : null, title: document.title,
           toast: toast && !toast.hidden ? toast.textContent : '', kind: toast ? toast.dataset.kind : '',
           buttons: toast && !toast.hidden ? [...toast.querySelectorAll('.vh-toast-act')].map(x => x.textContent) : [],
           how: (toast && toast.querySelector('.vh-toast-how') || {}).textContent || '',
           audioMuted: audios.length ? audios.every(a => a.muted) : null, audios: audios.length,
           priv: window.vhPrivacyState ? window.vhPrivacyState() : null }; }"""
HANGUP = """() => { const b = document.getElementById('btn-vh-call'); if (!b) return { ok: false, why: 'fehlt' };
  const r = b.getBoundingClientRect(), cs = getComputedStyle(b);
  const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
  return { ok: cs.display !== 'none' && cs.visibility !== 'hidden' && r.width >= 32 && r.height >= 32
             && r.left >= 0 && r.right <= innerWidth && r.top >= 0 && r.bottom <= innerHeight && !!hit && b.contains(hit),
           on: b.classList.contains('on'), rect: [Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height)],
           hit: hit ? (hit.id || hit.className || hit.tagName) : null, vw: innerWidth, vh: innerHeight }; }"""
T = {
    "de": {"paused": "Mikro pausiert, Tab im Hintergrund.", "ask": "Weiter im Call?", "resume": "Weiter", "hangup": "Auflegen",
           "ended": "Call beendet: der Tab war im Hintergrund.", "title": "Mikro pausiert", "blocked": "Mikrofon blockiert.",
           "allow": "Mikro erlauben", "open": "Im Browser öffnen", "copy": "Link kopieren", "retry": "Erneut versuchen",
           "inapp": "Diese App lässt hier kein Mikrofon zu.", "ios": "iPhone Safari:", "chrome": "Chrome oder Edge:",
           "other": "Call läuft in einem anderen Fenster. Hierher holen?", "take": "Hierher holen"},
    "en": {"paused": "Mic paused, tab in background.", "ask": "Continue the call?", "resume": "Continue", "hangup": "Hang up",
           "ended": "Call ended: the tab was in the background.", "title": "Mic paused", "blocked": "Microphone blocked.",
           "allow": "Allow mic", "open": "Open in browser", "copy": "Copy link", "retry": "Try again",
           "inapp": "This app does not allow the microphone here.", "ios": "iPhone Safari:", "chrome": "Chrome or Edge:",
           "other": "Call is running in another window. Bring it here?", "take": "Bring it here"},
}


def check(ok: bool, what: str) -> None:
    print(("ok   " if ok else "FAIL ") + what, flush=True)
    if not ok:
        FAIL.append(what)


def shot(page, name: str) -> None:
    if SHOTS:
        page.screenshot(path=os.path.join(SHOTS, f"micprivacy-{name}.png"))


class Peers(sm.Speakers):
    async def agent(self) -> None:
        await self._join("claude-bridge-z9", name="Claude", attrs={"vh.role": "agent", "vh.name": "Claude"})

    def humans(self) -> dict[str, list[bool]]:
        """{Identität: [muted je Audio-Veröffentlichung]} aus Sicht des Agent-Peers."""
        room = self.rooms.get("claude-bridge-z9")
        out: dict[str, list[bool]] = {}
        for p in room.remote_participants.values():
            if (p.attributes or {}).get("vh.role") == "agent" or p.kind == 4 or p.identity.startswith("agent-"):
                continue
            out[p.identity] = [bool(pub.muted) for pub in p.track_publications.values() if pub.kind == 1]
        return out


def wait_until(fn, timeout: float = 8.0, step: float = 0.2):
    end = time.time() + timeout
    v = fn()
    while not v and time.time() < end:
        time.sleep(step)
        v = fn()
    return v


def new_ctx(browser, kind: str, lang: str):
    kw: dict = {"locale": "de-DE" if lang == "de" else "en-US",
                "permissions": ["microphone", "clipboard-read", "clipboard-write"]}
    if kind in ("phone", "inapp"):
        kw.update(viewport={"width": 375, "height": 812}, is_mobile=True, has_touch=True, device_scale_factor=2,
                  user_agent=UA_CLAUDE if kind == "inapp" else UA_IPHONE)
    elif kind == "tablet":
        kw.update(viewport={"width": 1280, "height": 800}, is_mobile=True, has_touch=True, user_agent=UA_IPAD)
    else:
        kw.update(viewport={"width": 1280, "height": 800})
    return browser.new_context(**kw)


def open_page(ctx, base, lk_url, lang, *, deny=False, hang=False, identity=None, extra="", query=""):
    ctx.add_init_script(INIT % {"deny": "true" if deny else "false", "hang": "true" if hang else "false", "extra": extra})
    page = ctx.new_page()
    errors: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("response", lambda r: errors.append(f"404 {r.url}") if r.status == 404 else None)
    mo._route(page, lk_url)
    page.route("**/api/version", lambda r: r.fulfill(json={"ok": True, "server_commit": "unknown"}))
    if identity:
        page.route("**/api/host-call", lambda r: r.fulfill(status=200, content_type="application/json", body=json.dumps(
            {"token": mo._token(identity), "url": lk_url, "room": mo.ROOM, "identity": identity})))
    page.goto(base + f"/r/{mo.ROOM}?go=1" + ("&lang=en" if lang == "en" else "") + query)
    page.wait_for_selector("#vh-join-gate", timeout=15000)
    page.click("#vh-join-gate")
    mo._wait(page, "() => window.lkRoom && window.lkRoom.state === 'connected'", 20000)
    return page, errors


def st(page) -> dict:
    return page.evaluate(STATE)


def live(page, timeout=10000) -> bool:
    try:
        mo._wait(page, f"() => {{ const s = ({STATE})(); return s.track === 'live' && s.enabled && !s.pubMuted; }}", timeout)
        return True
    except Exception:  # noqa: BLE001
        return False


def errs_ok(tag, errors) -> None:
    bad = [e for e in errors if "NotAllowedError" not in e and "Permission denied" not in e]
    check(not bad, f"{tag} 0 Console-Errors {bad[:3]}")


def hangup_visible(page, tag, what) -> None:
    h = page.evaluate(HANGUP)
    check(h["ok"] and h["on"], f"{tag} d Auflegen sichtbar, im Bild, nicht verdeckt ({what}) {h}")


def scen_bg(browser, base, lk_url, peers, kind, lang) -> None:
    tag = f"a_{kind}_{lang}"
    t = T[lang]
    ctx = new_ctx(browser, kind, lang)
    try:
        # Standard (Produktentscheidung 15.11.): Tab im Hintergrund lässt das Mikro an, kein Auflegen
        page, errors = open_page(ctx, base, lk_url, lang)
        check(live(page), f"{tag} Mikro live nach dem Beitritt")
        p0 = st(page)["priv"]
        check(p0["bgPause"] is False and p0["mobile"] is True, f"{tag} Standard: keine Hintergrund-Pause, Gerät mobil {p0}")
        page.evaluate("() => { window.VH_BG_HANGUP_MS = 1500; window.__vis(true); }")
        time.sleep(2.5)
        s = st(page)
        check(s["track"] == "live" and s["state"] is not None, f"{tag} Standard hidden: Mikro an, nicht aufgelegt {s['track']}/{s['state']}")
        check(not s["toast"].startswith(t["paused"]) and not s["title"].startswith(t["title"]), f"{tag} Standard hidden: kein Pause-Hinweis")
        check(peers.humans().get(mo.HOST) == [False], f"{tag} Standard hidden: Peer hört weiter {peers.humans()}")
        page.evaluate("() => { window.VH_BG_HANGUP_MS = 0; window.__vis(false); }")
        errs_ok(tag + " standard", errors)
        page.close()
        wait_until(lambda: mo.HOST not in peers.humans(), 10)
        # alte Pause nur mit ?bgpause=1 (Tests/Diagnose)
        page, errors = open_page(ctx, base, lk_url, lang, query="&bgpause=1")
        check(live(page), f"{tag} bgpause=1: Mikro live nach dem Beitritt")
        check(st(page)["priv"]["bgPause"] is True, f"{tag} bgpause=1: Hintergrund-Pause aktiv")
        hangup_visible(page, tag, "im Call")
        page.evaluate("() => window.__vis(true)")
        time.sleep(0.4)
        s = st(page)
        check(s["enabled"] is False or s["track"] in (None, "ended"), f"{tag} hidden: Spur sofort aus {s['track']}/{s['enabled']}")
        check(s["pubMuted"] is True, f"{tag} hidden: Veröffentlichung stumm")
        check(s["title"].startswith(t["title"]), f"{tag} hidden: Titel {s['title'][:30]!r}")
        check(s["toast"].startswith(t["paused"]), f"{tag} hidden: Hinweis {s['toast'][:50]!r}")
        hs = wait_until(lambda: (lambda h: h if h.get(mo.HOST) == [True] else None)(peers.humans()))
        check(bool(hs), f"{tag} hidden: Peer sieht das Mikro stumm {peers.humans()}")
        shot(page, f"a-hidden-{kind}-{lang}")
        time.sleep(1.0)
        page.evaluate("() => window.__vis(false)")
        time.sleep(0.4)
        s = st(page)
        check(t["ask"] in s["toast"] and s["buttons"] == [t["resume"], t["hangup"]], f"{tag} zurück: {s['toast'][:60]!r} {s['buttons']}")
        check(s["pubMuted"] is True and s["track"] != "live", f"{tag} zurück: Mikro bleibt aus bis zum Klick")
        check(not s["title"].startswith(t["title"]), f"{tag} zurück: Titel wieder normal")
        hangup_visible(page, tag, "mit Karte Weiter im Call")
        shot(page, f"a-return-{kind}-{lang}")
        page.click(f"#vh-tuo-toast .vh-toast-act:has-text('{t['resume']}')")
        check(live(page), f"{tag} Weiter: Spur wieder live")
        hs = wait_until(lambda: peers.humans().get(mo.HOST) == [False])
        check(bool(hs), f"{tag} Weiter: Peer hört wieder {peers.humans()}")
        # Mikro-Knopf als zweiter Weg: hidden -> visible -> Mikro-Knopf
        page.evaluate("() => window.__vis(true)")
        time.sleep(0.3)
        page.evaluate("() => window.__vis(false)")
        page.click("#btn-mute")
        check(live(page), f"{tag} Mikro-Knopf nach Rückkehr: Spur wieder live")
        # Frist abgelaufen -> aufgelegt
        page.evaluate("() => { window.VH_BG_HANGUP_MS = 2500; window.__vis(true); }")
        gone = wait_until(lambda: mo.HOST not in peers.humans(), 10)
        s = st(page)
        check(s["state"] is None and bool(gone), f"{tag} Frist: aufgelegt, Peer sieht den Menschen nicht mehr ({s['state']})")
        page.evaluate("() => window.__vis(false)")
        time.sleep(0.4)
        s = st(page)
        check(s["toast"].startswith(t["ended"]), f"{tag} Frist: Hinweis {s['toast'][:50]!r}")
        shot(page, f"a-ended-{kind}-{lang}")
        errs_ok(tag, errors)
        page.close()
        # Produktentscheidung 15.11. (b), wie vor #607: hidden + freeze (livekit trennt ggf. per onPageLeave) + vom
        # Browser gestoppte Spur -> Rückkehr: Call läuft bzw. baut ohne Klick neu auf, Mikro wieder live.
        page, errors = open_page(ctx, base, lk_url, lang)
        check(live(page), f"{tag} freeze: Mikro live vor dem Hintergrund")
        wait_until(lambda: mo.HOST in peers.humans())
        page.evaluate("""() => { window.__vis(true);
                                 [...window.lkRoom.localParticipant.audioTrackPublications.values()][0].track.mediaStreamTrack.stop();
                                 document.dispatchEvent(new Event('freeze')); window.dispatchEvent(new Event('freeze')); }""")
        time.sleep(1.0)
        s = st(page)
        check(not s["toast"].startswith(t["ended"]) and t["ask"] not in s["toast"], f"{tag} freeze: nicht beendet, keine Frage {s['toast'][:50]!r}")
        page.evaluate("() => { document.dispatchEvent(new Event('resume')); window.__vis(false); }")
        check(live(page, 20000), f"{tag} resume: Mikro-Spur wieder live, ohne Klick")
        hs = wait_until(lambda: peers.humans().get(mo.HOST) == [False], 20)
        check(bool(hs), f"{tag} resume: Peer hört wieder {peers.humans()}")
        errs_ok(tag + " freeze", errors)
        page.close()
        wait_until(lambda: mo.HOST not in peers.humans(), 10)
        # weggewischt (pagehide) mit ?bgpause=1: altes Verhalten, auflegen und Spur stoppen
        page, errors = open_page(ctx, base, lk_url, lang, query="&bgpause=1")
        check(live(page), f"{tag} pagehide: Mikro live vor dem Wegwischen")
        wait_until(lambda: mo.HOST in peers.humans())
        page.evaluate("""() => { window.__t = [...window.lkRoom.localParticipant.audioTrackPublications.values()][0].track.mediaStreamTrack;
                                 window.dispatchEvent(new PageTransitionEvent('pagehide', { persisted: false })); }""")
        time.sleep(0.3)
        s = st(page)
        tr = page.evaluate("() => window.__t.readyState")
        gone = wait_until(lambda: mo.HOST not in peers.humans(), 10)
        check(s["state"] is None and tr == "ended" and bool(gone), f"{tag} pagehide: aufgelegt, Spur {tr}, Peer: weg={bool(gone)}")
        errs_ok(tag + " pagehide", errors)
        page.close()
    finally:
        ctx.close()


def scen_desktop(browser, base, lk_url, peers, lang) -> None:
    tag = f"a_desktop_{lang}"
    ctx = new_ctx(browser, "desktop", lang)
    try:
        page, errors = open_page(ctx, base, lk_url, lang)
        check(live(page), f"{tag} Mikro live")
        pd = st(page)["priv"]
        check(pd["bgPause"] is False and pd["mobile"] is False, f"{tag} Rechner: keine Hintergrund-Pause, nicht als mobil erkannt {pd}")
        hangup_visible(page, tag, "im Call")
        shot(page, f"d-incall-1280-{lang}")
        page.evaluate("() => window.__vis(true)")
        time.sleep(0.5)
        check(st(page)["track"] == "live", f"{tag} verdeckt: Mikro bleibt an (Absicht)")
        page.evaluate("() => window.__vis(false)")
        wait_until(lambda: mo.HOST in peers.humans())
        page.evaluate("() => window.dispatchEvent(new PageTransitionEvent('pagehide', { persisted: false }))")
        gone = wait_until(lambda: mo.HOST not in peers.humans(), 10)
        check(st(page)["state"] is None and bool(gone), f"{tag} pagehide: aufgelegt")
        errs_ok(tag, errors)
        page.close()
        # d: Klick auf Auflegen beendet den Call
        page, errors = open_page(ctx, base, lk_url, lang)
        check(live(page), f"{tag} d Mikro live vor dem Auflegen")
        page.click("#btn-vh-call")
        time.sleep(0.5)
        check(st(page)["state"] is None, f"{tag} d Klick Auflegen beendet den Call")
        errs_ok(tag + " d", errors)
        page.close()
    finally:
        ctx.close()


def scen_denied(browser, base, lk_url, kind, lang) -> None:
    tag = f"b_{kind}_{lang}"
    t = T[lang]
    ctx = new_ctx(browser, kind, lang)
    try:
        page, errors = open_page(ctx, base, lk_url, lang, deny=True)
        time.sleep(1.5)
        s = st(page)
        check(s["state"] == "connected", f"{tag} bleibt verbunden")
        check(s["toast"].startswith(t["blocked"]), f"{tag} Hinweis {s['toast'][:60]!r}")
        if kind == "inapp":
            check(t["inapp"] in s["toast"], f"{tag} In-App-Text")
            check(s["buttons"][0] == t["copy"] and s["buttons"][-1] == t["retry"] and t["open"] not in s["buttons"],
                  f"{tag} In-App-Knöpfe {s['buttons']}")
            check(s["priv"]["inApp"] == "claude" and s["priv"]["help"] == "inapp", f"{tag} erkannt {s['priv']}")
        else:
            check(s["buttons"] == [t["allow"], t["open"], t["copy"]], f"{tag} Knöpfe {s['buttons']}")
            check(s["how"].startswith(t["ios"] if kind == "phone" else t["chrome"]), f"{tag} Anleitung {s['how'][:50]!r}")
        hangup_visible(page, tag, "mit Mikro-Hinweis")
        shot(page, f"b-denied-{kind}-{lang}")
        if kind == "inapp":
            page.click(f"#vh-tuo-toast .vh-toast-act:has-text('{t['copy']}')")
            time.sleep(0.3)
            clip = page.evaluate("() => navigator.clipboard.readText()")
            check(f"/r/{mo.ROOM}" in clip and "go=1" in clip, f"{tag} Link kopiert {clip}")
        # Freigabe nachträglich: Mikro geht an
        page.evaluate("() => { window.__denyMic = false; }")
        page.click("#btn-mute")
        check(live(page), f"{tag} nachträglich erlaubt: Spur live")
        errs_ok(tag, errors)
        page.close()
    finally:
        ctx.close()


def scen_hang(browser, base, lk_url, kind, lang) -> None:
    tag = f"b_hang_{kind}_{lang}"
    t = T[lang]
    ctx = new_ctx(browser, kind, lang)
    try:
        page, errors = open_page(ctx, base, lk_url, lang, hang=True, extra="window.VH_GUM_TIMEOUT_MS = 1500;")
        ok = True
        try:
            mo._wait(page, "() => { const t = document.getElementById('vh-tuo-toast'); return t && !t.hidden && t.dataset.kind === 'mic'; }", 8000)
        except Exception:  # noqa: BLE001
            ok = False
        s = st(page)
        check(ok and s["state"] == "connected" and s["toast"].startswith(t["blocked"]),
              f"{tag} hängende Mikro-Anfrage: nach der Frist Hinweis, verbunden ({s['state']}, {s['toast'][:40]!r})")
        hangup_visible(page, tag, "nach hängender Anfrage")
        errs_ok(tag, errors)
        page.close()
    finally:
        ctx.close()


def scen_tabs(browser, base, lk_url, peers, kind, lang) -> None:
    tag = f"c_{kind}_{lang}"
    t = T[lang]
    ctx = new_ctx(browser, kind, lang)
    try:
        p1, e1 = open_page(ctx, base, lk_url, lang)
        check(live(p1), f"{tag} Tab 1 live")
        wait_until(lambda: peers.humans().get(mo.HOST) == [False])
        p2, e2 = open_page(ctx, base, lk_url, lang, identity=SECOND)
        check(live(p2), f"{tag} Tab 2 live")
        time.sleep(0.8)
        s1 = st(p1)
        check(s1["toast"].startswith(t["other"]) and s1["buttons"] == [t["take"], t["hangup"]],
              f"{tag} Tab 1: {s1['toast'][:60]!r} {s1['buttons']}")
        check(s1["pubMuted"] is True and s1["track"] != "live", f"{tag} Tab 1: Mikro stumm")
        check(s1["audioMuted"] is True, f"{tag} Tab 1: Ton stumm ({s1['audios']} <audio>)")
        check(s1["priv"]["hold"] == "tab", f"{tag} Tab 1: Zustand {s1['priv']}")
        h = wait_until(lambda: (lambda x: x if x.get(mo.HOST) == [True] and x.get(SECOND) == [False] else None)(peers.humans()))
        check(bool(h), f"{tag} Peer: Tab 1 stumm, Tab 2 hörbar {peers.humans()}")
        s2 = st(p2)
        check(s2["track"] == "live" and s2["kind"] != "tab" and s2["audioMuted"] is not True, f"{tag} Tab 2 unberührt")
        p1.bring_to_front()
        hangup_visible(p1, tag, "mit Karte anderer Tab")
        shot(p1, f"c-othertab-{kind}-{lang}")
        p1.click(f"#vh-tuo-toast .vh-toast-act:has-text('{t['take']}')")
        check(live(p1), f"{tag} Hierher holen: Tab 1 live")
        time.sleep(0.8)
        s1, s2 = st(p1), st(p2)
        check(s1["audioMuted"] is False, f"{tag} Hierher holen: Tab 1 Ton an")
        check(s2["toast"].startswith(t["other"]) and s2["pubMuted"] is True and s2["audioMuted"] is True,
              f"{tag} Hierher holen: Tab 2 jetzt stumm mit Karte")
        h = wait_until(lambda: (lambda x: x if x.get(mo.HOST) == [False] and x.get(SECOND) == [True] else None)(peers.humans()))
        check(bool(h), f"{tag} Peer: getauscht {peers.humans()}")
        # Auflegen im stummen Tab beendet nur diesen
        p2.click(f"#vh-tuo-toast .vh-toast-act:has-text('{t['hangup']}')")
        time.sleep(0.5)
        check(st(p2)["state"] is None and st(p1)["state"] == "connected" and st(p1)["track"] == "live",
              f"{tag} Auflegen im stummen Tab: nur dieser endet")
        errs_ok(tag + " Tab 1", e1)
        errs_ok(tag + " Tab 2", e2)
        if kind == "phone":   # d am Handy: Mitschrift offen, Auflegen bleibt erreichbar
            with contextlib.suppress(Exception):
                p1.click("#vhm-text", timeout=3000)
            time.sleep(0.6)
            hangup_visible(p1, tag, "Mitschrift offen")
            shot(p1, f"d-incall-{kind}-{lang}")
        p1.close()
        p2.close()
    finally:
        ctx.close()


def main() -> int:
    if SHOTS:
        os.makedirs(SHOTS, exist_ok=True)
    proc, lk_url, _ = mo._start_lk()
    web, base = mo._serve(lk_url)
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
            peers = Peers(lk_url)
            try:
                peers.run(peers.join_all())
                peers.run(peers.publish(mo.WORKER, 440))
                peers.run(peers.agent())
                for lang in ("de", "en"):
                    scen_bg(browser, base, lk_url, peers, "phone", lang)
                    scen_tabs(browser, base, lk_url, peers, "phone", lang)
                    scen_tabs(browser, base, lk_url, peers, "desktop", lang)
                    scen_desktop(browser, base, lk_url, peers, lang)
                    scen_denied(browser, base, lk_url, "phone", lang)
                    scen_denied(browser, base, lk_url, "desktop", lang)
                    scen_denied(browser, base, lk_url, "inapp", lang)
                scen_bg(browser, base, lk_url, peers, "tablet", "de")
                scen_hang(browser, base, lk_url, "inapp", "de")
                scen_hang(browser, base, lk_url, "desktop", "en")
            finally:
                peers.running = False
                with contextlib.suppress(Exception):
                    peers.run(peers.close())
                browser.close()
    finally:
        web.shutdown()
        proc.terminate()
    print("GRÜN" if not FAIL else f"ROT: {len(FAIL)} Fehler", flush=True)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
