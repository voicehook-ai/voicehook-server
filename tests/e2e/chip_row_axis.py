"""E2E (headless Chromium): Mittelachse der Chip-Leiste (Produktentscheidung 07.10.).

Dreispalter: links rechtsbündig der Nutzer-Chip, Mitte das Delta-Dreieck exakt auf der
Mittelachse der Call-Karte (#vh-transcript-wrap), rechts linksbündig alle Agenten-Chips und
die Pill "+", ganz außen der Mitschrift-Knopf. Die Mitte verschiebt sich nicht, egal wie
viele Agenten drin sind; viele Agenten brechen in der rechten Spalte um.

Je 1280 / 700 px, dark und light, DE und EN, im Call mit 0, 1 und 3 Operator-Agenten
(Fake-Teilnehmer vh.role=agent + operator.alive):
  - x-Mitte Delta-Chip == x-Mitte Karte (±1 px), in allen drei Fällen gleich
  - Nutzer-Chip links von Delta, alle Agenten-Chips und Pill rechts davon
  - Mitschrift-Knopf rechts außen (rechter Rand der rechten Spalte), letztes Element
  - Pill "+" immer sichtbar (Produktentscheidung 10.10.), mit Agenten direkt rechts neben dem letzten Agenten-Chip
  - nichts ragt aus Leiste oder Viewport, 0 Console-Errors

Nach dem Auflegen (Produktentscheidung 08.10., 2. Meldung: Pill "+" fehlte im leeren Screen nach dem Call),
je 1280 / 700, angemeldet und abgemeldet:
  (a) Call ohne Agent -> Auflegen   (b) Call mit Agent -> Auflegen   (c) call_end vom Worker (mit Agent)
  Jeweils mit zwei Trennarten des Fake-Raums: "lk" wie livekit-client (disconnect() ist async,
  Disconnected kommt erst nach sendLeave + engine.close) und "lost" (disconnect() endet ohne
  Disconnected-Ereignis). 1 s nach dem Ende: Pill "+" sichtbar, kein Agenten-Chip, Delta-Mitte
  == Karten-Mitte ±1 px und gleich wie vor dem Call, nicht mehr im Call, 0 Console-Errors.

Lauf: python3 tests/e2e/chip_row_axis.py            (Exit 0 = grün)
      VH_WEB=/pfad/zu/main/web python3 tests/e2e/chip_row_axis.py   (Positivkontrolle: main ROT)
Screenshots: VH_SHOTS=/verzeichnis (optional).
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
import delta_button as base  # noqa: E402  (gleicher Server, gleiche Fake-LiveKit-Schicht)

SHOTS = os.environ.get("VH_SHOTS")
base.API["/api/invite-room"] = {"token": "t", "url": "wss://rtc.test", "room": base.SLUG, "identity": "host-x"}
AGENTS = [("claude-mbp-ab12", "Claude", "opus-5-5"), ("ds-box-cd34", "DeepSeek", "v4"), ("gpt-ef56", "GPT", "5.5")]

AXIS_JS = """() => {
  const row = document.getElementById('vh-presence'); const card = document.getElementById('vh-transcript-wrap');
  const box = (e) => { const r = e.getBoundingClientRect(); return { l: r.left, r: r.right, t: r.top, b: r.bottom, cx: (r.left + r.right) / 2 }; };
  const vis = (e) => !e.hidden && getComputedStyle(e).display !== 'none' && e.getBoundingClientRect().width > 0;
  const right = row.querySelector('.vh-pres-r');
  const kids = [...row.children].flatMap(e => e === right ? [...e.children] : [e]).filter(vis)
    .map(e => ({ id: e.id || e.dataset.slot, ...box(e) }));
  const tri = row.querySelector('.vh-pres-chip[data-slot="voice-ai"] svg path:nth-child(2)');
  return { card: box(card), row: box(row), right: right ? box(right) : null, kids, tri: box(tri),
           sw: row.scrollWidth, cw: row.clientWidth, vw: innerWidth };
}"""


def _join(page, ident: str, name: str, model: str) -> None:
    page.evaluate("""([id, name, model]) => { const r = window.lkRoom;
      const p = { identity: id, name, attributes: { 'vh.role': 'agent', 'vh.name': name, 'vh.model': model },
                  kind: 'STANDARD', trackPublications: new Map(), audioTrackPublications: new Map() };
      r.remoteParticipants.set(id, p); r.numParticipants = r.remoteParticipants.size + 1;
      r.emit('ParticipantConnected', p);
      r.emit('DataReceived', new TextEncoder().encode(JSON.stringify({ alive: true })), p, 0, 'operator.alive'); }""",
                  [ident, name, model])


def _wait(fn, limit_s: float = 4.0, what: str = "") -> None:
    t0 = time.monotonic()
    while time.monotonic() - t0 < limit_s:
        if fn():
            return
        time.sleep(0.05)
    raise AssertionError(f"Timeout: {what}")


def _check(page, tag: str, n: int) -> tuple[str, float]:
    g = page.evaluate(AXIS_JS)
    k = g["kids"]
    ids = [x["id"] for x in k]
    d = next(x for x in k if x["id"] == "voice-ai")
    u = next(x for x in k if x["id"] == "user")
    dev = d["cx"] - g["card"]["cx"]
    assert abs(dev) <= 1, f"{tag}: Delta-Mitte {d['cx']:.2f} vs Karte {g['card']['cx']:.2f} ({dev:+.2f} px)"
    assert abs(g["tri"]["cx"] - g["card"]["cx"]) <= 1, f"{tag}: Dreieck-Mitte {g['tri']['cx']:.2f} vs Karte {g['card']['cx']:.2f}"
    assert u["r"] < d["l"], f"{tag}: Nutzer nicht links von Delta {u} {d}"
    agents = [x for x in k if x["id"] == "agent"]
    assert len(agents) == n, f"{tag}: {len(agents)} Agenten-Chips statt {n} ({ids})"
    rest = [x for x in k if x["id"] not in ("user", "voice-ai")]
    assert all(x["l"] > d["r"] for x in rest), f"{tag}: Element links der Delta-Spalte {rest}"
    assert ids[-1] == "vh-tr-ctl", f"{tag}: Mitschrift-Knopf nicht letztes Element {ids}"
    tr = k[-1]
    assert abs(tr["r"] - g["right"]["r"]) <= 0.5, f"{tag}: Mitschrift-Knopf nicht rechts außen {tr} {g['right']}"
    plus = "vh-pres-plus" in ids
    assert plus, f"{tag}: Pill + fehlt bei {n} Agenten (Regel 10.10.: immer sichtbar)"
    assert ids[-2] == "vh-pres-plus" and ids[-3] == ("agent" if n else "voice-ai"), \
        f"{tag}: Pill + nicht direkt nach dem letzten Agenten-Chip {ids}"
    assert g["sw"] <= g["cw"] + 1, f"{tag}: Leiste läuft über ({g['sw']} > {g['cw']})"
    for x in k:
        assert x["l"] >= g["row"]["l"] - 0.5 and x["r"] <= g["row"]["r"] + 0.5, f"{tag}: {x['id']} ragt aus der Leiste"
        assert x["l"] >= 0 and x["r"] <= g["vw"] + 0.5, f"{tag}: {x['id']} außerhalb Viewport"
    lines = len({round(x["t"]) for x in k})
    return (f"{n} Agenten: Delta x={d['cx']:.2f}, Karte x={g['card']['cx']:.2f}, Abw. {dev:+.2f} px, "
            f"{lines} Zeile(n), Reihe {ids}"), d["cx"]


def run(browser, srv_base: str, w: int, theme: str, lang: str) -> list[tuple[str, bool, str]]:
    tag = f"{w}/{theme}/{lang}"
    ctx = browser.new_context(locale="de-DE" if lang == "de" else "en-US", viewport={"width": 1280, "height": 800},
                              device_scale_factor=2, permissions=["microphone", "clipboard-read", "clipboard-write"])
    ctx.add_init_script(f"try {{ localStorage.setItem('vh-theme-v1', '{theme}'); localStorage.setItem('vh-seen-v1', '1');"
                        " } catch (_) {}")
    base._route(ctx, {"logged_in": True})
    page = ctx.new_page()
    errors: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    out: list[tuple[str, bool, str]] = []
    try:
        page.goto(srv_base + "/")
        page.wait_for_function("() => window.vhMeReady === true", timeout=10000)
        if w != 1280:
            page.set_viewport_size({"width": w, "height": 800})
        time.sleep(0.5)
        msg, cx_pre = _check(page, f"{tag}/vor-call", 0)
        out.append((f"{tag}/vor-call", True, msg))
        page.click("#vh-pres-plus")
        page.wait_for_function("() => window.lkRoom && window.lkRoom.state === 'connected'", timeout=10000)
        time.sleep(0.6)
        page.evaluate("() => { const t = document.getElementById('vh-tuo-toast'); if (t) t.hidden = true; }")
        cxs = [cx_pre]
        joined = 0
        n_agents = lambda: len([x for x in page.evaluate(AXIS_JS)["kids"] if x["id"] == "agent"])  # noqa: E731
        for n in (0, 1, 3):
            while joined < n:
                _join(page, *AGENTS[joined])
                joined += 1
                time.sleep(0.15)
            _wait(lambda n=n: n_agents() == n, what=f"{tag}: {n} Agenten")
            time.sleep(0.4)
            msg, cx = _check(page, f"{tag}/{n}", n)
            cxs.append(cx)
            if SHOTS:
                Path(SHOTS).mkdir(parents=True, exist_ok=True)
                page.screenshot(path=str(Path(SHOTS) / f"axis-{w}-{theme}-{lang}-{n}agenten.png"))
            out.append((f"{tag}/{n}", True, msg))
        assert max(cxs) - min(cxs) <= 1, f"{tag}: Mitte wandert {cxs}"
        assert not errors, f"Console-Errors: {errors}"
        out.append((f"{tag}/stabil", True, f"Delta-Mitte über vor Call/0/1/3 Agenten: {[round(c, 2) for c in cxs]}, 0 Console-Errors"))
    except Exception as e:  # noqa: BLE001
        out.append((f"{tag}", False, f"{e} | console={errors}"))
    finally:
        ctx.close()
    return out


# Trennarten des Fake-Raums nach dem Auflegen (siehe Docstring).
DISC_JS = {
    "lk": """() => { const r = window.lkRoom; r.disconnect = async function () {
      if (this.state === 'disconnected') return; await new Promise(f => setTimeout(f, 300));
      this.state = 'disconnected'; this.micOn = false; this.emit('Disconnected', 'CLIENT_INITIATED'); }; }""",
    "lost": """() => { const r = window.lkRoom; r.disconnect = async function () {
      await new Promise(f => setTimeout(f, 50)); this.state = 'disconnected'; this.micOn = false; }; }""",
}


def run_hangup(browser, srv_base: str, w: int, case: str, logged_in: bool, flavor: str) -> list[tuple[str, bool, str]]:
    tag = f"hangup/{w}/{case}/{'an' if logged_in else 'ab'}/{flavor}"
    ctx = browser.new_context(locale="de-DE", viewport={"width": 1280, "height": 800}, device_scale_factor=2,
                              permissions=["microphone", "clipboard-read", "clipboard-write"])
    ctx.add_init_script("try { localStorage.setItem('vh-theme-v1', 'dark'); localStorage.setItem('vh-seen-v1', '1'); } catch (_) {}")
    base._route(ctx, {"logged_in": logged_in})
    page = ctx.new_page()
    errors: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    try:
        page.goto(srv_base + "/")
        page.wait_for_function("() => window.vhMeReady === true", timeout=10000)
        if w != 1280:
            page.set_viewport_size({"width": w, "height": 800})
        time.sleep(0.5)
        _, cx_pre = _check(page, f"{tag}/vor-call", 0)
        page.click("#vh-pres-plus")
        page.wait_for_function("() => window.lkRoom && window.lkRoom.state === 'connected'", timeout=10000)
        time.sleep(0.4)
        page.evaluate("() => { const t = document.getElementById('vh-tuo-toast'); if (t) t.hidden = true; }")
        page.evaluate("() => window.lkRoom._agentJoin('agent-AJ_d1') && true")  # Delta (Worker)
        n = 0 if case == "none" else 1
        if n:
            _join(page, *AGENTS[0])
        n_agents = lambda: len([x for x in page.evaluate(AXIS_JS)["kids"] if x["id"] == "agent"])  # noqa: E731
        _wait(lambda: n_agents() == n, what=f"{tag}: {n} Agenten im Call")
        time.sleep(0.3)
        _check(page, f"{tag}/im-call", n)
        page.evaluate(DISC_JS[flavor])
        if case == "call_end":
            page.evaluate("() => { const r = window.lkRoom; r.emit('DataReceived', new TextEncoder().encode("
                          "JSON.stringify({ reason: 'ended' })), r.remoteParticipants.get('agent-AJ_d1'), 0, 'call_end'); }")
        else:
            page.click("#btn-vh-call")  # Auflegen
        time.sleep(1.0)
        st = page.evaluate("() => ({ on: document.getElementById('btn-vh-call').classList.contains('on'),"
                           " room: !!window.lkRoom, inCall: document.getElementById('vh-presence').classList.contains('vh-in-call') })")
        assert not st["on"] and not st["room"] and not st["inCall"], f"{tag}: noch im Call {st}"
        if SHOTS:
            Path(SHOTS).mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(Path(SHOTS) / f"hangup-{w}-{case}-{'an' if logged_in else 'ab'}-{flavor}.png"))
        msg, cx = _check(page, f"{tag}/nach", 0)
        assert abs(cx - cx_pre) <= 1, f"{tag}: Delta-Mitte nach dem Ende {cx:.2f} != vor dem Call {cx_pre:.2f}"
        assert not errors, f"Console-Errors: {errors}"
        return [(tag, True, f"nach dem Ende: {msg}")]
    except Exception as e:  # noqa: BLE001
        return [(tag, False, f"{e} | console={errors}")]
    finally:
        ctx.close()


def main() -> int:
    srv, srv_base = base._serve()
    results = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        for w in (1280, 700):
            for theme in ("dark", "light"):
                for lang in ("de", "en"):
                    results += run(browser, srv_base, w, theme, lang)
            for logged_in in (True, False):
                for case in ("none", "agent", "call_end"):
                    for flavor in ("lk", "lost"):
                        results += run_hangup(browser, srv_base, w, case, logged_in, flavor)
        browser.close()
    srv.shutdown()
    ok = all(r[1] for r in results)
    for name, good, detail in results:
        print(f"{'PASS' if good else 'FAIL'} {name}: {detail}")
    print("GRUEN" if ok else "ROT")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
