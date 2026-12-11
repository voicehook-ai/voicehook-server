"""E2E Bild-Karte über die echte CLI (Live-Befund Produktentscheidung 21.10.2026): der Router legte
Screenshots per `voicehook-agent show --card image --file <png>` in den Call, die CLI meldete
ok, Inhaber sah sie nicht.

Echter lokaler livekit-server, echter API-Server (in-process), echte CLI (`voicehook-agent join`
als eigener Prozess über WebRTC, Quelle VH_CLI_SRC), echter livekit-client im Browser, Worker-Ersatz
(Delta im Raum, sonst beendet die Seite den Call). Kein bezahlter STT/TTS/LLM.

Zuschauer (je eigener Mensch im Call): 1280 Zen (Standard), 1280 Normal, 390 Zen (Handy), 320 Musik.

Ablauf
  small     Positivkontrolle: kleines PNG (wenige KB) -> CLI ok, bei allen Zuschauern Karte sichtbar
            (Pill im Bild, nicht verdeckt), Bild geladen
  big       realistischer Screenshot (PNG 200-800 KB, aus der Call-Seite selbst) -> CLI ok, bei allen
            Zuschauern sichtbar, Bild geladen
  over      PNG über 1 MB -> klarer Fehler (exit 2), nichts gesendet
  gone      Server verliert das Bild nach dem Ablegen (Neustart): CLI meldet NIE ok
  helper    Helfer-Session ohne eigene Raum-Verbindung (helper-credential, relay.json) legt per
            `voicehook-agent helper show` ein Bild in den Call: Karte mit Absender (Helfer-Name),
            Bild geladen; fremde URL / zu groß -> abgelehnt
  errors    0 Console-Errors

Lauf: VH_CLI_SRC=/pfad/voicehook-agent/src LIVEKIT_SERVER_BIN=/pfad/livekit-server \\
      PYTHONPATH=apps python3 tests/e2e/card_image_cli.py [shot_dir]      (Exit 0 = grün)
Env:  VH_CLI_PY  Python mit den CLI-Abhängigkeiten (livekit, httpx); Standard: dieses Python.
"""

from __future__ import annotations

import json
import os
import struct
import subprocess
import sys
import tempfile
import time
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import decision_board as db  # noqa: E402  (setzt Env, Logging, sys.path)
import mobile_board_sheet as mb  # noqa: E402
import multi_operator_ui as mo  # noqa: E402

from agent.tokens import mint_invite  # noqa: E402

CLI_SRC = os.environ.get("VH_CLI_SRC", "")
CLI_PY = os.environ.get("VH_CLI_PY") or sys.executable
CLI_NAME = "Router"
HELPER = "Scout"
VIEWERS = (("1280-zen", 1280, 800, "zen"), ("1280-normal", 1280, 800, "normal"),
           ("390-zen", 390, 844, "zen"), ("320-musik", 320, 700, "music"))


class Check:
    def __init__(self) -> None:
        self.fail: list[str] = []

    def __call__(self, name: str, ok: bool, detail: str = "") -> None:
        print(("ok   " if ok else "FAIL ") + name + (f"  [{detail}]" if detail else ""), flush=True)
        if not ok:
            self.fail.append(name)

    def exit(self) -> int:
        print("GRÜN" if not self.fail else f"ROT: {len(self.fail)} Fehler", flush=True)
        return 1 if self.fail else 0


def _png(w: int, h: int) -> bytes:
    """Kleines gültiges PNG (einfarbig), ohne PIL."""
    raw = b"".join(b"\x00" + b"\x30\x90\xc0" * w for _ in range(h))

    def chunk(t: bytes, d: bytes) -> bytes:
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


class Cli:
    """Die echte CLI als Prozess (join) plus Einzelbefehle (eigener Prozess je Befehl)."""

    def __init__(self, api: str) -> None:
        self.api = api
        self.home = tempfile.mkdtemp(prefix="vh-cli-home-")
        self.env = {**os.environ, "PYTHONPATH": CLI_SRC, "VOICEHOOK_AGENT_HOME": self.home,
                    "HOME": self.home, "PYTHONUNBUFFERED": "1"}
        for k in ("VOICEHOOK_SESSION", "CLAUDE_CODE_SESSION_ID", "CLAUDE_PID", "VOICEHOOK_OWNER_PID",
                  "VOICEHOOK_SESSION_LABEL"):
            self.env.pop(k, None)
        self.proc: subprocess.Popen | None = None
        self.log = Path(self.home) / "join.log"

    def _cmd(self, *args: str) -> list[str]:
        return [CLI_PY, "-c", "from voicehook_agent.cli import main; main()", *args]

    def join(self) -> None:
        url = f"{self.api}/r/{mo.ROOM}?invite={mint_invite(mo.ROOM, 3600)}"
        self.proc = subprocess.Popen(self._cmd("join", url, "--name", CLI_NAME, "--model", "claude-opus-5-5",
                                               "--no-greet", "--no-self-update", "--quiet", "--idle-timeout", "0",
                                               "--no-human-timeout", "0", "--transport", "webrtc"),
                                     env=self.env, stdin=subprocess.DEVNULL, stdout=self.log.open("w"),
                                     stderr=subprocess.STDOUT)

    pump = None   # Playwright-Seite: während die CLI wartet, Events weiterreichen (Route /api/card/**)

    def run(self, *args: str, timeout: float = 60.0, stdin: str | None = None) -> tuple[int, dict | str]:
        p = subprocess.Popen(self._cmd(*args), env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL, text=True)
        if stdin is not None:
            p.stdin.write(stdin)
            p.stdin.close()
        end = time.time() + timeout
        while p.poll() is None and time.time() < end:
            if Cli.pump is not None:
                Cli.pump.wait_for_timeout(100)   # sync Playwright: Routen laufen nur in Playwright-Aufrufen
            else:
                time.sleep(0.1)
        if p.poll() is None:
            p.kill()
        out, err = p.stdout.read(), p.stderr.read()
        line = (out.strip().splitlines() or [""])[-1]
        try:
            return p.returncode, json.loads(line)
        except ValueError:
            return p.returncode, (out + err)[-400:]

    def stop(self) -> None:
        if self.proc is not None:
            self.run("leave", timeout=20)
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()


# Karte sichtbar = Pill im Viewport, nicht verdeckt (elementFromPoint in der Mitte), Titel stimmt,
# Thumbnail geladen
SEEN_JS = """(title) => { const pv = document.getElementById('vh-cards-pv');
  if (!pv || pv.hidden) return { vis: false, why: 'hidden' };
  const b = pv.getBoundingClientRect(), cs = getComputedStyle(pv);
  const inView = b.width > 0 && b.height > 0 && b.left >= 0 && b.top >= 0 && b.right <= innerWidth && b.bottom <= innerHeight;
  const hit = document.elementFromPoint(b.left + b.width / 2, b.top + b.height / 2);
  const im = pv.querySelector('img');
  return { vis: inView && cs.visibility !== 'hidden' && +cs.opacity > 0.5, top: !!(hit && pv.contains(hit)),
           hitId: hit ? (hit.id || hit.className || hit.tagName) : null,
           t: pv.querySelector('.vh-cpv-t').textContent, want: title,
           thumb: im ? (im.complete && im.naturalWidth > 0) : null, box: [b.left, b.top, b.width, b.height].map(Math.round) }; }"""


def _seen(page, title: str, timeout: float = 15.0) -> dict:
    end = time.time() + timeout
    st: dict = {}
    while time.time() < end:
        st = page.evaluate(SEEN_JS, title)
        if st.get("vis") and st.get("top") and st.get("t") == title and st.get("thumb") is True:
            st["ok"] = True
            return st
        time.sleep(0.25)
    st["ok"] = False
    return st


def _agent_in_room(page) -> bool:
    return page.evaluate("() => [...(window.lkRoom ? window.lkRoom.remoteParticipants.values() : [])]"
                         ".some(p => (p.attributes || {})['vh.role'] === 'agent')")


def _big_png(browser, page, path: Path) -> int:
    """Realistischer Screenshot (Call-Seite, CSS-Pixel); passt er nicht in 200-800 KB, Rauschbild."""
    page.screenshot(path=str(path), scale="css")
    size = path.stat().st_size
    if 200_000 <= size <= 800_000:
        return size
    ctx = browser.new_context(viewport={"width": 1280, "height": 800}, device_scale_factor=1)
    p2 = ctx.new_page()
    p2.set_content("<body style=margin:0><canvas id=c width=1280 height=800></canvas><script>const c=document."
                   "getElementById('c').getContext('2d');const d=c.createImageData(1280,800);let s=7;for(let i=0;"
                   "i<d.data.length;i++){s=(s*1103515245+12345)&0x7fffffff;d.data[i]=i%4==3?255:(s>>16)&255;}"
                   "c.putImageData(d,0,0);</script></body>")
    p2.screenshot(path=str(path), clip={"x": 0, "y": 0, "width": 460, "height": 320})
    ctx.close()
    return path.stat().st_size


def run(shots: str | None) -> int:
    from playwright.sync_api import sync_playwright

    if not CLI_SRC:
        raise SystemExit("VH_CLI_SRC fehlt (Pfad zu voicehook-agent/src)")
    if shots:
        os.makedirs(shots, exist_ok=True)
    proc, lk_url, _tmp = mo._start_lk()
    srv, base = mo._serve(lk_url)
    ck = Check()
    worker = db.Worker(lk_url)
    cli = None
    tmp = Path(tempfile.mkdtemp(prefix="vh-img-"))
    try:
        api = db.start_api(lk_url)
        os.environ["VOICEHOOK_PUBLIC_URL"] = api   # Helfer-Relay-URL zeigt auf diesen Server, nie auf Prod
        worker.run(worker.start())
        cli = Cli(api)
        with sync_playwright() as pw:
            browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
            pages: dict[str, tuple] = {}
            for i, (tag, w, h, mode) in enumerate(VIEWERS):
                ctx = mb._context(browser, w, h, "de", "dark", w < 500)
                ctx.add_init_script(f"try {{ sessionStorage.setItem('vh-exp-mode:/r/{mo.ROOM}', '{mode}'); }} catch (_) {{}}")
                page = ctx.new_page()
                errs = db._errors(page)
                db._route(page, lk_url, f"mensch-{i}", f"Mensch{i}")
                # Bilder der Karten wie in Prod vom selben Origin: hier an den echten API-Server
                page.route("**/api/card/**", lambda r: r.fulfill(response=r.fetch(
                    url=api + "/api/card/" + r.request.url.split("/api/card/", 1)[1])))
                page.set_default_timeout(90000)
                page.goto(base + f"/r/{mo.ROOM}?go=1", wait_until="domcontentloaded")
                page.wait_for_selector("#vh-join-gate", state="attached")
                # Klick per DOM: unter Last ist das Gate kurz verdeckt bzw. animiert (Playwright-Klick wartet ewig)
                page.wait_for_function("""() => { const g = document.getElementById('vh-join-gate');
                  if (window.lkRoom && window.lkRoom.state === 'connected') return true;
                  if (g && !window.__vhGateClicked) { window.__vhGateClicked = 1; g.click(); } return false; }""",
                                       polling=500)
                pages[tag] = (page, errs, ctx)
            cli.join()
            main_page = pages[VIEWERS[0][0]][0]
            Cli.pump = main_page
            ok = False
            for _ in range(60):
                if _agent_in_room(main_page):
                    ok = True
                    break
                time.sleep(0.5)
            ck("cli join im Raum", ok, "" if ok else cli.log.read_text()[-400:])
            time.sleep(1.5)

            def seen_all(title: str, step: str) -> None:
                for tag, (page, _e, _c) in pages.items():
                    st = _seen(page, title)
                    ck(f"{step}: {tag} Karte sichtbar, Bild geladen", st["ok"], "" if st["ok"] else json.dumps(st))
                    if shots:
                        page.screenshot(path=os.path.join(shots, f"{step}_{tag}.png"))

            # small: Positivkontrolle
            small = tmp / "small.png"
            small.write_bytes(_png(64, 40))
            rc, out = cli.run("show", "--card", "image", "--title", "Klein", "--file", str(small))
            ck("small: CLI ok", rc == 0 and isinstance(out, dict) and out.get("ok") is True, str(out))
            seen_all("Klein", "small")
            # big: realistischer Screenshot 200-800 KB
            big = tmp / "screenshot.png"
            size = _big_png(browser, main_page, big)
            ck(f"big: Screenshot {size // 1024} KB im Bereich 200-800 KB", 200_000 <= size <= 800_000, str(size))
            rc, out = cli.run("show", "--card", "image", "--title", "Screenshot", "--file", str(big))
            ck("big: CLI ok", rc == 0 and isinstance(out, dict) and out.get("ok") is True, str(out)[:300])
            seen_all("Screenshot", "big")
            # over: über 1 MB -> klarer Fehler, nichts gesendet
            over = tmp / "over.png"
            over.write_bytes(_png(8, 8)[:-12] + b"\x00" * (1100 * 1024) + _png(8, 8)[-12:])
            rc, out = cli.run("show", "--card", "image", "--title", "Zu groß", "--file", str(over))
            ck("over: >1 MB abgelehnt (exit 2)", rc == 2 and isinstance(out, dict) and out.get("ok") is False, str(out)[:200])
            # gone: Ablage geht verloren (wie nach Neustart des API-Prozesses) -> CLI nie ok
            from agent import cards as scards
            real_put = scards.IMAGES.put
            scards.IMAGES.put = lambda *a, **k: None
            try:
                rc, out = cli.run("show", "--card", "image", "--title", "Weg", "--file", str(small))
            finally:
                scards.IMAGES.put = real_put
            ck("gone: CLI meldet Fehler statt ok", rc != 0 and isinstance(out, dict) and out.get("ok") is False,
               str(out)[:300])
            # helper: Helfer ohne eigene Raum-Verbindung
            if os.environ.get("VH_SKIP_HELPER") != "1":
                _helper(cli, api, pages, big, tmp, ck, shots)
            time.sleep(0.5)
            for tag, (_p, errs, _c) in pages.items():
                ck(f"{tag} 0 Console-Errors", not errs, str(errs[:3]))
            Cli.pump = None   # leave danach ohne Playwright
            browser.close()
    finally:
        Cli.pump = None
        if cli is not None:
            cli.stop()
        srv.shutdown()
        proc.terminate()
    return ck.exit()


def _helper(cli: Cli, api: str, pages: dict, big: Path, tmp: Path, ck: Check, shots) -> None:
    """Helfer-Session wie im Leben: Haupt-Agent gibt den Helfer-Zugang aus (helper-credential),
    der Helfer importiert ihn (helper-import, eigenes HOME, kein eigener Join) und ruft dann ganz
    normal `show --card image --file` auf: geht über den Relay mit Absender."""
    rc, cred = cli.run("helper-credential", "--label", "Mac")
    good = rc == 0 and isinstance(cred, dict) and bool(cred.get("token"))
    ck("helper: credential", good, "" if good else str(cred)[:200])
    if not good:
        print("\n".join(ln for ln in db.LOG.getvalue().splitlines() if "helper" in ln.lower())[-1500:])
        return
    hcli = Cli(api)
    hcli.env["VOICEHOOK_SESSION_LABEL"] = HELPER
    rc, imp = hcli.run("helper-import", stdin=json.dumps(cred))
    ck("helper: import", rc == 0, str(imp)[:200])
    rc, out = hcli.run("show", "--card", "image", "--title", "Helferbild", "--file", str(big))
    ck("helper: CLI ok (Relay)", rc == 0 and isinstance(out, dict) and out.get("ok") is True
       and out.get("via") == "relay", str(out)[:300])
    for tag, (page, _e, _c) in pages.items():
        st = _seen(page, "Helferbild")
        ck(f"helper: {tag} Karte sichtbar, Bild geladen", st["ok"], "" if st["ok"] else json.dumps(st))
    for tag in ("1280-zen", "320-musik"):
        page = pages[tag][0]
        page.click("#vh-cards-pv")
        page.wait_for_selector("#vh-cards .vh-card-row", timeout=5000)
        row = page.evaluate("() => { const r = document.querySelector('#vh-cards .vh-card-row'); return r ? r.textContent : ''; }")
        ck(f"helper: {tag} Absender (Helfer-Name) in der Karte", f"Mac: {HELPER}" in row, row)
        hs = page.evaluate("() => document.documentElement.scrollWidth - innerWidth")
        ck(f"helper: {tag} kein horizontaler Scroll", hs <= 0, str(hs))
        if shots:
            page.screenshot(path=os.path.join(shots, f"helper_liste_{tag}.png"))
        page.click("#vh-cards .vh-card-row")
        page.wait_for_selector("#vh-cards .vh-card-big .vh-card-img", timeout=5000)
        big_ok = page.evaluate("() => { const i = document.querySelector('#vh-cards .vh-card-img');"
                               " const t = document.querySelector('#vh-cards .vh-card-big .vh-card-tm');"
                               " return { img: !!(i && i.complete && i.naturalWidth > 0), tm: t ? t.textContent : '' }; }")
        ck(f"helper: {tag} Großansicht Bild + Absender", big_ok["img"] and f"Mac: {HELPER}" in big_ok["tm"], json.dumps(big_ok))
        if shots:
            page.screenshot(path=os.path.join(shots, f"helper_gross_{tag}.png"))
        page.keyboard.press("Escape")
    rc, out = hcli.run("show", "--card", "text", "--title", "Notiz", "--text", "Helfer-Notiz https://voicehook.ai")
    ck("helper: Text-Karte ok", rc == 0 and isinstance(out, dict) and out.get("ok") is True, str(out)[:300])
    st = _seen(pages["1280-zen"][0], "Notiz")
    ck("helper: Text-Karte sichtbar", st.get("t") == "Notiz", json.dumps(st))
    over = tmp / "over.png"
    rc, out = hcli.run("show", "--card", "image", "--title", "Zu groß", "--file", str(over))
    ck("helper: >1 MB abgelehnt", rc == 2 and isinstance(out, dict) and out.get("ok") is False, str(out)[:200])
    import httpx
    r = httpx.post(api + "/api/activity/relay/show", headers={"authorization": f"Bearer {cred['token']}"},
                   json={"from": HELPER, "kind": "image", "url": "https://evil.example/x.png"})
    ck("helper: fremde URL abgelehnt (422)", r.status_code == 422, f"{r.status_code}")
    r = httpx.post(api + "/api/activity/relay/show", headers={"authorization": "Bearer falsch.token.x"},
                   json={"from": HELPER, "kind": "text", "text": "x"})
    ck("helper: falscher Zugang abgelehnt (403)", r.status_code == 403, f"{r.status_code}")


if __name__ == "__main__":
    sys.exit(run(sys.argv[1] if len(sys.argv) > 1 else None))
