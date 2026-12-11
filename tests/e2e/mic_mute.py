"""E2E Mikro stumm (iOS-Meldung Produktentscheidung 09.10.): "Stumm" muss die Mikrofon-Spur wirklich
stoppen (sonst nimmt das Gerät weiter auf, iOS zeigt die orange Mikro-Anzeige), und
Entmuten muss wieder Audio liefern.

Echter lokaler livekit-server; ein Python-Peer (Kind AGENT, wie der Worker) abonniert das
Mikrofon des Browsers und misst die Lautstärke (RMS) je Zeitfenster. Geprüft in Chromium
(1280 und 390) und WebKit (iPhone 13, falls der Host es starten kann):

  live     vor dem Stummschalten kommt Audio beim Peer an (RMS > 0)
  mute     Klick Stumm -> Publikation muted, MediaStreamTrack readyState "ended"
           (Aufnahme gestoppt), beim Peer kommt kein Audio mehr (RMS 0)
  unmute   Klick erneut -> neue Spur "live", Audio kommt wieder an; Zahl der
           getUserMedia-Aufrufe wird gemeldet (Entmuten holt die Spur neu)
  errors   0 Console-Errors

Lauf: python3 tests/e2e/mic_mute.py   (Exit 0 = grün)
WebKit ohne Systembibliotheken: PLAYWRIGHT_BROWSERS_PATH auf eine Kopie mit sys/lib.
"""

from __future__ import annotations

import asyncio
import contextlib
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import multi_operator_ui as mo  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

FAIL: list[str] = []
GUM_COUNT = """(() => { window.__vhGum = 0; const md = navigator.mediaDevices;
  if (md && md.getUserMedia) { const o = md.getUserMedia.bind(md);
    md.getUserMedia = (c) => { window.__vhGum++; return o(c); }; } })();"""
MIC_JS = """() => { const p = window.lkRoom && [...window.lkRoom.localParticipant.audioTrackPublications.values()][0];
  const t = p && p.track && p.track.mediaStreamTrack;
  return { pub: !!p, muted: p ? p.isMuted : null, state: t ? t.readyState : null, gum: window.__vhGum,
           btn: (document.getElementById('btn-mute') || {}).className || '' }; }"""


def check(ok: bool, what: str) -> None:
    print(("ok   " if ok else "FAIL ") + what)
    if not ok:
        FAIL.append(what)


class Listener(mo.Peers):
    """Worker-Ersatz: misst das Mikrofon des Browsers (RMS je Frame mit Zeitstempel)."""

    def __init__(self, url: str) -> None:
        super().__init__(url)
        self.samples: list[tuple[float, float]] = []

    async def join_all(self) -> None:
        from livekit import rtc

        await self._join(mo.WORKER, agent=True)
        room = self.rooms[mo.WORKER]

        def on_sub(track, _pub, part) -> None:
            if track.kind == rtc.TrackKind.KIND_AUDIO and part.identity == mo.HOST:
                self.loop.create_task(self._read(track))
        room.on("track_subscribed", on_sub)
        for p in room.remote_participants.values():
            for pub in p.track_publications.values():
                if pub.track is not None:
                    on_sub(pub.track, pub, p)

    async def _read(self, track) -> None:
        from livekit import rtc

        stream = rtc.AudioStream(track)
        async for ev in stream:
            d = ev.frame.data
            n = len(d) or 1
            self.samples.append((time.monotonic(), (sum(x * x for x in d[::8]) / (n / 8)) ** 0.5))

    def rms(self, since: float) -> tuple[float, int]:
        xs = [r for t, r in self.samples if t >= since]
        return (max(xs) if xs else 0.0), len(xs)


def run(pw, kind: str, name: str, ctx_kw: dict, lk_url: str, base: str) -> None:
    bt = getattr(pw, kind)
    args = {"args": ["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"]} if kind == "chromium" else {}
    browser = bt.launch(**args)
    ctx = browser.new_context(locale="de-DE", **ctx_kw, permissions=["microphone"])  # WebKit: Mock-Mikrofon
    page = ctx.new_page()
    page.add_init_script(GUM_COUNT)
    errors: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    peer = Listener(lk_url)
    try:
        mo._route(page, lk_url)
        page.goto(base + f"/r/{mo.ROOM}?go=1")
        page.wait_for_selector("#vh-join-gate", timeout=15000)
        page.click("#vh-join-gate")
        mo._wait(page, "() => window.lkRoom && window.lkRoom.state === 'connected'", 20000)
        peer.run(peer.join_all())
        mo._wait(page, f"() => ({MIC_JS})().state === 'live'", 15000)
        time.sleep(2.5)
        t0 = time.monotonic() - 1.5
        r_live, n_live = peer.rms(t0)
        m0 = page.evaluate(MIC_JS)
        check(n_live > 0 and r_live > 0, f"{name} live: Audio beim Peer (max RMS {r_live:.0f}, {n_live} Frames)")
        page.wait_for_selector("#btn-mute:not([hidden])", timeout=10000)
        page.click("#btn-mute")
        mo._wait(page, f"() => ({MIC_JS})().muted === true", 8000)
        time.sleep(1.0)
        m1 = page.evaluate(MIC_JS)
        check(m1["state"] == "ended" and "muted" in m1["btn"], f"{name} mute: Spur gestoppt {m1}")
        t1 = time.monotonic()
        time.sleep(2.0)
        r_mute, n_mute = peer.rms(t1)
        check(r_mute == 0, f"{name} mute: kein Audio beim Peer (max RMS {r_mute:.0f}, {n_mute} Frames)")
        page.click("#btn-mute")
        mo._wait(page, f"() => ({MIC_JS})().muted === false && ({MIC_JS})().state === 'live'", 10000)
        m2 = page.evaluate(MIC_JS)
        time.sleep(2.5)
        r_on, n_on = peer.rms(time.monotonic() - 1.5)
        check(r_on > 0 and "muted" not in m2["btn"], f"{name} unmute: Audio wieder da (max RMS {r_on:.0f}) {m2}")
        print(f"info {name} getUserMedia-Aufrufe: vor Stumm {m0['gum']}, nach Entmuten {m2['gum']}")
        check(not errors, f"{name} 0 Console-Errors {errors[:3]}")
    finally:
        with contextlib.suppress(Exception):
            peer.run(peer.close())
        ctx.close()
        browser.close()


def main() -> int:
    proc, lk_url, _ = mo._start_lk()
    web, base = mo._serve(lk_url)
    try:
        with sync_playwright() as pw:
            run(pw, "chromium", "chromium_1280", {"viewport": {"width": 1280, "height": 800}}, lk_url, base)
            run(pw, "chromium", "chromium_390", {"viewport": {"width": 390, "height": 844}, "has_touch": True,
                                                  "is_mobile": True}, lk_url, base)
            try:
                run(pw, "webkit", "webkit_iphone", dict(pw.devices["iPhone 13"]), lk_url, base)
            except Exception as e:  # noqa: BLE001
                if "missing dependencies" not in str(e):
                    raise
                print("SKIP webkit_iphone: WebKit startet auf diesem Host nicht (Systembibliotheken)")
    finally:
        web.shutdown()
        proc.terminate()
    print("GRÜN" if not FAIL else f"ROT: {len(FAIL)} Fehler")
    return 1 if FAIL else 0


if __name__ == "__main__":
    asyncio.set_event_loop_policy(None)
    sys.exit(main())
