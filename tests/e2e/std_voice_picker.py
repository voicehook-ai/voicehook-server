"""E2E (headless Chromium, gemockter LiveKit-Raum): Stimme im Standardmodus im Burger-Menü
(deltavoice.py, Produktentscheidung 19.10.2026 live). Kostenlos, offline.

Je Viewport (1280 Desktop-Burger, 390 Handy-Layout Mehr-Sheet, dazu 1280 EN):
  list     Block "Stimme" sichtbar, 26 Stimmen in Server-Reihenfolge, Standard Charon gewählt und
           "(Standard)" markiert, Favoriten Leda/Zephyr/Orus mit Stern direkt danach, keine gesperrte
  preview  Play bei Leda spielt /audio/voices/<de|en>/Leda.mp3 lokal (Clip liefert 200), zweiter Klick
           stoppt; Wahl unverändert, Menü bleibt offen (#502: Fenster solange ausgeblendet)
  pick     Leda wählen -> localStorage vh-voice-v1 = Leda, aria-checked, nach Reload weiter Leda
  call     Call starten, Delta joint -> delta.voice {voice: Leda} nur an den Worker; im Call Zephyr ->
           {voice: Zephyr}; Vorhören im Call sendet nichts in den Raum; Standard -> {voice: ""}, Schlüssel weg
  account  angemeldet: GET /api/me/voice (Orus) übernimmt, Wahl Kore -> PUT /api/me/voice {voice: Kore}
  live     Live-Modus gewählt und angeboten -> Block unsichtbar
Liste scrollt in sich (höchstens ~6 Zeilen hoch), Block im Viewport, keine horizontale Scrollbar, 0 Console-Errors. Screenshots std-voice-*.png in shot_dir.
Lauf: uv run --with playwright python tests/e2e/std_voice_picker.py [shot_dir]  (Exit 0 = grün)
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))

from operator_alive_ui import FAKE_LK, _serve  # noqa: E402

KEY = "vh-voice-v1"
WORKER = "agent-AJ_test1"
ROOM = "calm-ember-tide-XTWQ"
VOICES = ["Charon", "Leda", "Zephyr", "Orus", "Kore", "Puck", "Achernar", "Achird", "Algenib", "Algieba",
          "Alnilam", "Autonoe", "Callirrhoe", "Enceladus", "Erinome", "Gacrux", "Iapetus", "Laomedeia",
          "Pulcherrima", "Rasalgethi", "Sadachbia", "Sadaltager", "Schedar", "Umbriel", "Vindemiatrix",
          "Zubenelgenubi"]
FAVS = ["Leda", "Zephyr", "Orus"]
BLOCKED = {"Fenrir", "Aoede", "Despina", "Sulafat"}
ME_OUT = {"free": {"eur_left": 0.67, "eur_per_day": 0.3}, "balance_eur": None, "email_masked": None}
ME_IN = {"free": {"eur_left": 0.67, "eur_per_day": 0.3}, "balance_eur": 4.2,
         "email_masked": "o***@example.org", "email_verified": True}

fails: list[str] = []


def ck(name: str, ok: bool, detail: str = "") -> None:
    print(("PASS " if ok else "FAIL ") + name + (f"  {detail}" if detail and not ok else ""), flush=True)
    if not ok:
        fails.append(name)


def _route(page, st: dict) -> None:
    def api(route):
        req = route.request
        path = "/" + req.url.split("://", 1)[1].split("/", 1)[1].split("?")[0]
        body = None
        if path == "/api/me":
            body = ME_IN if st["logged_in"] else ME_OUT
        elif path == "/api/free/remaining":
            body = {"enabled": True, "eur_left": 0.67, "eur_per_day": 0.3}
        elif path == "/api/host-call":
            body = {"token": "t", "url": "wss://rtc.test", "room": ROOM, "identity": "host-x"}
        elif path == "/api/live/status":
            body = {"available": st["live"]}
        elif path == "/api/live/voices":
            body = {"voices": VOICES, "default": "Charon"}
        elif path == "/api/billing/config":
            body = {"normal": 1.0, "live": 2.0}
        elif path == "/api/voice/experimental":   # Server ohne eigene Stimmen
            body = {"voices": []}
        elif path == "/api/voices":   # Stimmen-Fenster (voice-window.js): nur Google
            body = {"groups": [{"id": "google", "self_hosted": False, "experimental": False, "price_ct_min": 2.5,
                                "voices": [{"voice": v, "label": v, "gender": "m", "langs": ["de", "en"], "clip": True}
                                           for v in VOICES]}], "default": {"de": "Charon", "en": "Charon"}}
        elif path == "/api/funnel/event":   # Funnel-Zähler der Seite (sonst 404 in der Konsole)
            return route.fulfill(status=204, body="")
        elif path == "/api/version":
            body = {"server_version": "test", "server_commit": "test"}
        elif path == "/api/me/voice":
            if not st["logged_in"]:
                return route.fulfill(status=401, body="{}", content_type="application/json")
            if req.method == "PUT":
                st["puts"].append(json.loads(req.post_data or "{}"))
                st["acct"] = st["puts"][-1].get("voice", "")
            body = {"voice": st["acct"]}
        if body is None:
            return route.fulfill(status=404, body="{}", content_type="application/json")
        return route.fulfill(status=200, body=json.dumps(body), content_type="application/json")
    page.route("**/api/**", api)
    page.route("**/livekit-client*", lambda r: r.fulfill(status=200, body=FAKE_LK,
                                                          content_type="application/javascript"))


# Vorhören mitschneiden: jede play()-Quelle, ob sie lädt (Clip da), ohne echte Ausgabe
SPY = """(() => { window.__plays = []; const orig = HTMLMediaElement.prototype.play;
  HTMLMediaElement.prototype.play = function () { window.__plays.push(this.src); this.muted = true; this.loop = true;
    return orig.call(this).catch(() => {}); }; })();"""
SENT = """() => { window.__sent = []; const lp = window.lkRoom.localParticipant;
  lp.publishData = async (data, opts) => { window.__sent.push({ topic: opts && opts.topic,
    dest: opts && opts.destinationIdentities, obj: JSON.parse(new TextDecoder().decode(data)) }); }; }"""


def _phone(page) -> bool:
    return page.evaluate("document.documentElement.classList.contains('vh-phone')")


def _open(page) -> None:
    if _phone(page):
        page.click("#vhm-morebtn")
        page.wait_for_selector("#vhm-more.on", timeout=3000)
        page.wait_for_timeout(400)
    else:
        for _ in range(3):  # Seite lädt noch (Konto/Live-Stand): Klick kann ins Leere gehen
            if page.is_visible("#vh-foot-menu"):
                break
            page.click("#vh-burger")
            page.wait_for_timeout(500)
        page.wait_for_selector("#vh-foot-menu:not([hidden])", timeout=3000)
    page.wait_for_selector("#vh-sv-list .vh-sv-pick", timeout=3000)


def _close(page) -> None:
    if _phone(page):
        page.click("#vhm-more [data-vhm-close]")
        page.wait_for_timeout(400)
    else:
        page.keyboard.press("Escape")


def _rows(page) -> list[dict]:
    return page.eval_on_selector_all("#vh-sv-list .vh-sv-row", """rs => rs.map(r => { const b = r.querySelector('.vh-sv-pick');
      return { v: b.dataset.voice, t: b.textContent, on: b.getAttribute('aria-checked') === 'true',
               play: !!r.querySelector('.vh-sv-play') }; })""")


def _pick(page, v: str) -> None:
    loc = page.locator(f'#vh-sv-list .vh-sv-pick[data-voice="{v}"]')
    loc.scroll_into_view_if_needed()
    loc.click()
    page.wait_for_timeout(150)


def _play(page, v: str) -> None:
    loc = page.locator(f'#vh-sv-list .vh-sv-play[data-voice="{v}"]')
    loc.scroll_into_view_if_needed()
    loc.click()
    page.wait_for_timeout(250)


def _chosen(page) -> str:
    return next((r["v"] for r in _rows(page) if r["on"]), "")


def run_case(br, base: str, name: str, kw: dict, locale: str, shot_dir: str | None) -> None:
    print(f"[{name}]")
    en = locale.startswith("en")
    st = {"logged_in": False, "live": False, "acct": "", "puts": []}
    ctx = br.new_context(locale=locale, permissions=["microphone"], **kw)
    ctx.add_init_script("try { localStorage.setItem('vh-purpose-dismissed-v1', '1'); } catch (_) {}")
    ctx.add_init_script(SPY)
    page = ctx.new_page()
    errs: list[str] = []
    page.on("console", lambda m: errs.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errs.append(str(e)))
    clips: dict[str, int] = {}
    page.on("response", lambda r: clips.__setitem__(r.url.split("/audio/voices/", 1)[1], r.status)
            if "/audio/voices/" in r.url else None)
    _route(page, st)
    page.goto(base + "/")
    page.wait_for_timeout(1500)

    # list
    _open(page)
    ck(f"{name} block visible", page.is_visible("#vh-foot-svoice") and page.is_visible("#vh-sv-list"))
    rows = _rows(page)
    ck(f"{name} 26 voices in order", [r["v"] for r in rows] == VOICES, str([r["v"] for r in rows]))
    ck(f"{name} no blocked voice", not BLOCKED & {r["v"] for r in rows})
    ck(f"{name} every row has play", all(r["play"] for r in rows))
    ck(f"{name} default Charon chosen", _chosen(page) == "Charon")
    ck(f"{name} default marked", rows[0]["t"] == ("Charon (default)" if en else "Charon (Standard)"), rows[0]["t"])
    ck(f"{name} favorites starred on top", [r["t"] for r in rows[1:4]] == [f"★ {v}" for v in FAVS],
       str([r["t"] for r in rows[1:4]]))
    hd = page.inner_text("#vh-sv-hd").strip().lower()
    ck(f"{name} heading", hd == ("voice" if en else "stimme"), hd)
    ck(f"{name} live block hidden", not page.is_visible("#vh-foot-lvoice"))
    page.locator("#vh-sv-note").scroll_into_view_if_needed()
    page.locator("#vh-sv-list").scroll_into_view_if_needed()
    box = page.evaluate("""() => { const b = document.getElementById('vh-sv-list').getBoundingClientRect();
      return [b.left, b.top, b.right, b.bottom, innerWidth, innerHeight]; }""")
    ck(f"{name} in viewport", box[0] >= 0 and box[2] <= box[4] and box[1] >= 0 and box[3] <= box[5],
       str([round(v) for v in box]))
    if shot_dir:
        page.locator("#vh-sv-list").scroll_into_view_if_needed()
        page.screenshot(path=str(Path(shot_dir) / f"std-voice-{name}-menu.png"))

    # preview
    _play(page, "Leda")
    lang = "en" if en else "de"
    plays = page.evaluate("() => window.__plays")
    ck(f"{name} preview plays Leda clip", bool(plays) and plays[-1].endswith(f"/audio/voices/{lang}/Leda.mp3"), str(plays))
    page.wait_for_timeout(300)
    ck(f"{name} clip served", clips.get(f"{lang}/Leda.mp3") in (200, 206, 304), str(clips))
    ck(f"{name} preview does not pick", _chosen(page) == "Charon")
    ck(f"{name} menu stays open", page.is_visible("#vh-sv-list"))
    if shot_dir:
        page.screenshot(path=str(Path(shot_dir) / f"std-voice-{name}-preview.png"))
    _play(page, "Leda")  # zweiter Klick stoppt
    ck(f"{name} second click stops", page.evaluate("() => !document.querySelector('#vh-sv-list .vh-sv-play.on')"))

    # pick + persist
    _pick(page, "Leda")
    ck(f"{name} pick stored", page.evaluate(f"localStorage.getItem('{KEY}')") == "Leda")
    ck(f"{name} pick checked", _chosen(page) == "Leda")
    ck(f"{name} menu open after pick", page.is_visible("#vh-sv-list"))
    _close(page)
    page.reload()
    page.wait_for_timeout(1500)
    _open(page)
    ck(f"{name} pick survives reload", _chosen(page) == "Leda")
    _close(page)

    # call: gespeicherte Wahl an Delta, Wechsel im Call, Vorhören bleibt lokal
    page.goto(base + f"/r/{ROOM}?go=1")
    page.wait_for_selector("#vh-join-gate", timeout=15000)
    page.click("#vh-join-gate")
    page.wait_for_function("() => window.lkRoom && window.lkRoom.state === 'connected'", timeout=10000)
    page.evaluate(SENT)
    page.evaluate(f"() => window.lkRoom._agentJoin('{WORKER}')")
    page.wait_for_timeout(300)

    def voice_sent() -> list[dict]:
        return [s for s in page.evaluate("() => window.__sent") if s["topic"] == "delta.voice"]

    vs = voice_sent()
    ck(f"{name} call: stored voice sent on join", bool(vs) and vs[-1]["obj"] == {"voice": "Leda"}
       and vs[-1]["dest"] == [WORKER], str(vs))
    _open(page)
    _pick(page, "Zephyr")
    vs = voice_sent()
    ck(f"{name} call: switch sent", vs[-1]["obj"] == {"voice": "Zephyr"} and vs[-1]["dest"] == [WORKER], str(vs))
    n_before = len(page.evaluate("() => window.__sent"))
    _play(page, "Orus")
    ck(f"{name} call: preview sends nothing", len(page.evaluate("() => window.__sent")) == n_before)
    clang = "en" if page.evaluate("() => window.VH_CALL_LANG || window.VH_LANG") == "en" else "de"   # Call-Sprache des Raums
    ck(f"{name} call: preview local", page.evaluate("() => window.__plays").pop().endswith(f"/{clang}/Orus.mp3"))
    _play(page, "Orus")
    _pick(page, "Charon")
    vs = voice_sent()
    ck(f"{name} call: default sent as empty", vs[-1]["obj"] == {"voice": ""}, str(vs))
    ck(f"{name} call: default clears key", page.evaluate(f"localStorage.getItem('{KEY}')") is None)
    if shot_dir:
        page.screenshot(path=str(Path(shot_dir) / f"std-voice-{name}-call.png"))
    _close(page)
    page.evaluate("() => window.lkRoom.disconnect()")
    page.wait_for_timeout(400)

    # account
    st["logged_in"], st["acct"] = True, "Orus"
    page.goto(base + "/")
    page.wait_for_timeout(1500)
    _open(page)
    ck(f"{name} account voice adopted", _chosen(page) == "Orus"
       and page.evaluate(f"localStorage.getItem('{KEY}')") == "Orus")
    _pick(page, "Kore")
    page.wait_for_timeout(300)
    ck(f"{name} account PUT", bool(st["puts"]) and st["puts"][-1] == {"voice": "Kore"}, str(st["puts"]))
    _close(page)

    # live
    st["logged_in"], st["live"] = False, True
    page.evaluate("() => localStorage.setItem('vh-live-mode-v1', 'live')")
    page.reload()
    page.wait_for_timeout(1500)
    if _phone(page):
        page.click("#vhm-morebtn")
        page.wait_for_selector("#vhm-more.on", timeout=3000)
        page.wait_for_timeout(400)
    else:
        page.click("#vh-burger")
    page.wait_for_timeout(300)
    ck(f"{name} live: block hidden", not page.is_visible("#vh-foot-svoice"))
    _close(page)
    ck(f"{name} no h-scroll", page.evaluate("() => document.documentElement.scrollWidth <= innerWidth"))
    ck(f"{name} console", not errs, "; ".join(errs[:3]))
    ctx.close()


def main() -> int:
    shot_dir = sys.argv[1] if len(sys.argv) > 1 else None
    if shot_dir:
        Path(shot_dir).mkdir(parents=True, exist_ok=True)
    srv, base = _serve()
    phone = {"viewport": {"width": 390, "height": 844}, "screen": {"width": 390, "height": 844},
             "is_mobile": True, "has_touch": True}
    try:
        with sync_playwright() as pw:
            br = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
                                          "--autoplay-policy=no-user-gesture-required"])
            try:
                run_case(br, base, "1280", {"viewport": {"width": 1280, "height": 800}}, "de-DE", shot_dir)
                run_case(br, base, "390-phone", phone, "de-DE", shot_dir)
                run_case(br, base, "1280-en", {"viewport": {"width": 1280, "height": 800}}, "en-US", shot_dir)
            finally:
                br.close()
    finally:
        srv.shutdown()
    print(f"{'OK' if not fails else 'FAILED'}: {len(fails)} failed check(s)")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
