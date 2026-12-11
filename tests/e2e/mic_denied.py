"""E2E Mikro blockiert (P0, Produktentscheidung 10.10.): ohne Mikrofon-Erlaubnis (verweigert, eingebettetes
Pane, Policy) trennte der Call sofort ("call failed NotAllowedError"). Jetzt: verbunden
bleiben, nur zuhören, Hinweis mit "Mikro erlauben" / "Im Browser öffnen" / "Link kopieren".

Echter lokaler livekit-server; getUserMedia per Init-Skript abgelehnt (NotAllowedError), bis
der Test die Freigabe "nachträglich" erteilt. Ein Python-Peer (Kind AGENT, wie Delta) spielt
Audio und hört das Mikrofon ab; ein Agent-Peer (vh.role=agent) prüft, ob er den Menschen sieht.
Je 1280 / 390 / 320, DE und EN (320 nur DE):

  stay      nach dem Beitritt weiter verbunden (lkRoom connected, kein Startscreen)
  hint      Hinweis mit drei Knöpfen sichtbar, Mikro-Knopf zeigt "blockiert"
  audio     Delta-Audio kommt an (<audio> spielt), Mitschrift-Bereich da
  human     ein Agent im Raum sieht den Menschen (Identität, ohne Audio-Spur)
  open      "Im Browser öffnen" öffnet dieselbe Raum-URL mit go=1 (window.open)
  allow     Freigabe erteilt + "Mikro erlauben" -> Spur live, Audio kommt beim Peer an
  second    derselbe Raum in einem zweiten Browser (eigener Gast) mit Mikro: zwei Menschen,
            verschiedene Identitäten
  control   Positivkontrolle mit Mikro: kein Hinweis, Spur live
  errors    0 Console-Errors (der abgefangene NotAllowedError ist nur eine Warnung)

Lauf: python3 tests/e2e/mic_denied.py [shot_dir]   (Exit 0 = grün)
"""

from __future__ import annotations

import contextlib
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
DENY = """(() => { window.__denyMic = %s; window.__opened = '';
  const md = navigator.mediaDevices, o = md && md.getUserMedia && md.getUserMedia.bind(md);
  if (o) md.getUserMedia = (c) => (window.__denyMic && c && c.audio)
    ? Promise.reject(new DOMException('Permission denied', 'NotAllowedError')) : o(c);
  window.open = (u) => { window.__opened = String(u); return null; }; })();"""
TEXT = {"de": ("Mikrofon blockiert.", "Mikro erlauben", "Im Browser öffnen", "Link kopieren"),
        "en": ("Microphone blocked.", "Allow mic", "Open in browser", "Copy link")}
MIC = """() => { const p = window.lkRoom && [...window.lkRoom.localParticipant.audioTrackPublications.values()][0];
  const t = p && p.track && p.track.mediaStreamTrack; const b = document.getElementById('btn-mute');
  const toast = document.getElementById('vh-tuo-toast');
  return { state: window.lkRoom ? window.lkRoom.state : null, track: t ? t.readyState : null,
           blocked: !!(b && b.classList.contains('blocked')), toast: toast && !toast.hidden ? toast.textContent : '',
           buttons: toast ? [...toast.querySelectorAll('.vh-toast-act')].map(x => x.textContent) : [],
           audio: [...document.querySelectorAll('audio')].filter(a => a.srcObject && a.id !== 'livekit-dummy-audio-el').length,
           opened: window.__opened || '' }; }"""


VISIBLE = """() => { const t = document.getElementById('vh-tuo-toast'); if (!t || t.hidden) return {shown: false};
  const pts = [t, ...t.querySelectorAll('.vh-toast-act, .vh-toast-x')].map(e => { const r = e.getBoundingClientRect();
    const x = r.left + r.width / 2, y = r.top + r.height / 2; const hit = document.elementFromPoint(x, y);
    return {ok: !!(hit && t.contains(hit)), inView: r.left >= 0 && r.right <= innerWidth && r.top >= 0 && r.bottom <= innerHeight}; });
  return {shown: true, stay: t.classList.contains('vh-toast-stay'), all: pts.every(p => p.ok && p.inView), n: pts.length}; }"""


def toast_visible(page, tag: str, what: str) -> None:
    v = page.evaluate(VISIBLE)
    check(v.get("shown") and v.get("all") and v.get("n", 0) >= 5,
          f"{tag} Hinweis sichtbar und nicht verdeckt ({what}): {v}")


def check(ok: bool, what: str) -> None:
    print(("ok   " if ok else "FAIL ") + what, flush=True)
    if not ok:
        FAIL.append(what)


class Peers(sm.Speakers):
    """Delta-Ersatz mit Audio + Abhörer des Menschen; dazu ein Agent-Teilnehmer."""

    async def agent(self) -> None:
        await self._join("claude-bridge-z9", name="Claude", attrs={"vh.role": "agent", "vh.name": "Claude"})

    def humans(self) -> list[tuple[str, bool]]:
        room = self.rooms.get("claude-bridge-z9")
        out = []
        for p in room.remote_participants.values():
            if (p.attributes or {}).get("vh.role") != "agent" and p.kind != 4 and not p.identity.startswith("agent-"):
                out.append((p.identity, any(pub.kind == 1 for pub in p.track_publications.values())))
        return out


def open_page(pw_browser, base, lk_url, w, h, lang, deny: bool):
    ctx = pw_browser.new_context(locale="de-DE" if lang == "de" else "en-US", viewport={"width": w, "height": h},
                                 permissions=["microphone", "clipboard-read", "clipboard-write"])
    ctx.add_init_script(DENY % ("true" if deny else "false"))
    page = ctx.new_page()
    errors: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    mo._route(page, lk_url)
    page.goto(base + f"/r/{mo.ROOM}?go=1" + ("&lang=en" if lang == "en" else ""))
    page.wait_for_selector("#vh-join-gate", timeout=15000)
    page.click("#vh-join-gate")
    return ctx, page, errors


def run(pw, base, lk_url, w: int, h: int, lang: str) -> None:
    tag = f"{lang}_{w}"
    browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
    peers = Peers(lk_url)
    ctx2 = None
    try:
        peers.run(peers.join_all())
        peers.run(peers.publish(mo.WORKER, 440))
        peers.run(peers.agent())
        ctx, page, errors = open_page(browser, base, lk_url, w, h, lang, deny=True)
        ok = True
        try:
            mo._wait(page, "() => window.lkRoom && window.lkRoom.state === 'connected'", 20000)
        except Exception:  # noqa: BLE001
            ok = False
        time.sleep(3.0)
        st = page.evaluate(MIC)
        check(ok and st["state"] == "connected", f"{tag} bleibt verbunden ({st['state']})")
        t = TEXT[lang]
        check(st["toast"].startswith(t[0]) and st["buttons"] == list(t[1:]), f"{tag} Hinweis {st['toast'][:40]!r} {st['buttons']}")
        check("tipp" not in st["toast"] and " type" not in st["toast"], f"{tag} Hinweis verspricht kein Tippen (kein Eingabefeld)")
        check(st["blocked"] and st["track"] is None, f"{tag} Mikro-Knopf blockiert, keine Spur")
        check(st["audio"] >= 1, f"{tag} Delta-Audio kommt an ({st['audio']} <audio>)")
        for _ in range(40):   # ein Gast aus dem vorigen Fall verlässt den Raum erst nach LiveKits Timeout
            hs = peers.humans()
            if [i for i, _ in hs] == [mo.HOST]:
                break
            time.sleep(0.5)
        check(len(hs) == 1 and hs[0][0] == mo.HOST and hs[0][1] is False, f"{tag} Agent sieht den Menschen ohne Audio {hs}")
        toast_visible(page, tag, "nach dem Beitritt")
        # Mitschrift aufgeklappt (Handy: Sheet, Desktop: Mitschrift groß) und Regler sichtbar
        with contextlib.suppress(Exception):
            if page.evaluate("() => document.documentElement.classList.contains('vh-phone')"):
                page.click("#vhm-text")
            else:
                page.evaluate("() => window.vhTranscriptSet && window.vhTranscriptSet('expanded')")
            page.evaluate("() => { const r = document.getElementById('vh-takt'); if (r) r.hidden = false; }")
        time.sleep(0.6)
        toast_visible(page, tag, "Mitschrift offen, Regler sichtbar")
        if SHOTS:
            page.screenshot(path=os.path.join(SHOTS, f"{tag}_blockiert.png"))
        with contextlib.suppress(Exception):   # Mitschrift wieder zu (Handy: Sheet mit Scrim)
            if page.evaluate("() => document.documentElement.classList.contains('vh-phone')"):
                page.click("#vhm-text", timeout=3000)
            else:
                page.evaluate("() => window.vhTranscriptSet && window.vhTranscriptSet('bottom')")
        time.sleep(0.4)
        if w == 1280 and lang == "de":
            time.sleep(21)   # früher lief der Hinweis nach 20 s aus
            toast_visible(page, tag, "nach 21 s noch da")
        # Schließen per X: weg; Mikro-Knopf bleibt der dauerhafte Hinweis, Klick zeigt ihn wieder
        page.click("#vh-tuo-toast .vh-toast-x")
        check(page.evaluate("() => document.getElementById('vh-tuo-toast').hidden"), f"{tag} Hinweis per X geschlossen")
        page.click("#btn-mute")
        time.sleep(0.6)
        toast_visible(page, tag, "nach Klick auf den blockierten Mikro-Knopf")
        page.click(f"#vh-tuo-toast .vh-toast-act:has-text('{t[2]}')")
        url = page.evaluate("() => window.__opened")
        check(f"/r/{mo.ROOM}" in url and "go=1" in url, f"{tag} Im Browser öffnen -> {url}")
        # zweiter Browser im selben Raum (eigener Gast, mit Mikro)
        if w == 1280 and lang == "de":
            ctx2 = browser.new_context(locale="de-DE", viewport={"width": 1280, "height": 800}, permissions=["microphone"])
            p2 = ctx2.new_page()
            mo._route(p2, lk_url)
            # Gast über den Raumlink: /api/token liefert in der Attrappe einen eigenen Gast
            p2.route("**/api/host-call", lambda r: r.fulfill(status=200, content_type="application/json",
                     body=__import__("json").dumps({"token": mo._token("gast-second"), "url": lk_url, "room": mo.ROOM,
                                                    "identity": "gast-second"})))
            p2.goto(base + f"/r/{mo.ROOM}?go=1")
            p2.wait_for_selector("#vh-join-gate", timeout=15000)
            p2.click("#vh-join-gate")
            mo._wait(p2, "() => window.lkRoom && window.lkRoom.state === 'connected'", 20000)
            time.sleep(2.5)
            hs = peers.humans()
            ids = sorted(i for i, _ in hs)
            check(len(hs) == 2 and len(set(ids)) == 2 and any(m for _, m in hs),
                  f"{tag} zweiter Browser: zwei Menschen, eigene Identität, einer mit Mikro {hs}")
            with contextlib.suppress(Exception):
                p2.evaluate("() => window.lkRoom && window.lkRoom.disconnect()")
            ctx2.close()
            ctx2 = None
        # nachträgliche Freigabe
        page.evaluate("() => { window.__denyMic = false; }")
        page.evaluate("() => window.vhMicState && window.vhMicState()")
        page.click("#btn-mute")
        with contextlib.suppress(Exception):
            mo._wait(page, f"() => ({MIC})().track === 'live'", 10000)
        time.sleep(1.0)
        st = page.evaluate(MIC)
        check(st["track"] == "live" and not st["blocked"], f"{tag} Mikro erlaubt: Spur live, Knopf normal")
        check(not [e for e in errors if "NotAllowedError" not in e and "Permission denied" not in e],
              f"{tag} 0 unerwartete Console-Errors {errors[:3]}")
        ctx.close()
        # Positivkontrolle: mit Mikro wie bisher
        if lang == "de":
            ctx3, p3, err3 = open_page(browser, base, lk_url, w, h, lang, deny=False)
            mo._wait(p3, f"() => window.lkRoom && window.lkRoom.state === 'connected' && ({MIC})().track === 'live'", 20000)
            st = p3.evaluate(MIC)
            check(not st["blocked"] and not st["toast"].startswith(TEXT[lang][0]), f"{tag} Kontrolle mit Mikro: kein Hinweis")
            check(not err3, f"{tag} Kontrolle 0 Console-Errors {err3[:3]}")
            ctx3.close()
    finally:
        if ctx2:
            ctx2.close()
        peers.running = False
        with contextlib.suppress(Exception):
            peers.run(peers.close())
        browser.close()
        time.sleep(0.5)


def main() -> int:
    proc, lk_url, _ = mo._start_lk()
    web, base = mo._serve(lk_url)
    try:
        with sync_playwright() as pw:
            for w, h, lang in ((1280, 800, "de"), (1280, 800, "en"), (560, 800, "de"), (390, 844, "de"), (390, 844, "en"),
                               (320, 700, "de")):
                run(pw, base, lk_url, w, h, lang)
    finally:
        web.shutdown()
        proc.terminate()
    print("GRÜN" if not FAIL else f"ROT: {len(FAIL)} Fehler", flush=True)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
