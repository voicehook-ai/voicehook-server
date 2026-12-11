"""E2E (headless Chromium, Fake-LiveKit wie chips_add_ai.py): Plus-Pill IMMER sichtbar.

Produktentscheidung 10.10.2026 (live, englischer Call, Desktop): die Pill zum Einladen weiterer Agenten oder
Personen war im laufenden Call weg, sobald ein Agent im Raum war (alte Regel 08.10.: "sichtbar,
solange keine KI im Raum ist"). Neue feste Regel: in JEDEM Zustand sichtbar, mit Agenten direkt
rechts neben dem letzten Agenten-Chip; Klick lädt in DENSELBEN Raum ein (kein neuer Raum).

Desktop je 1280 und 1440, DE und EN, Zustände:
  fresh     frischer Load vor dem Call
  call0     im Call ohne Agent
  call1     im Call mit 1 Agent (Label mit Emoji)
  call3     im Call mit 3 Agenten (lange Labels mit Emoji)
  regler    Regler "Delta gibt Statusupdates:" sichtbar (Worker meldet delta.takt active)
  click     Klick auf die Pill mit 3 Agenten: Zwischenablage = Einladung in denselben Raum,
            kein /api/invite-room, Call läuft weiter
  hangup    nach dem Auflegen
  Je Zustand: sichtbar, klickbar (elementFromPoint in der Pill-Mitte trifft die Pill), mit
  Agenten rechts vom letzten Agenten-Chip und direkt danach in der Reihe, im Viewport.
Handy (Layout A) 390 und 320, DE: der dortige Einladen-Weg ist in jedem Zustand erreichbar
  (vor dem Call / nach dem Auflegen der Hauptknopf, im Call ohne Agent die Zeile "+ KI", mit
  Agent der Einladen-Knopf im Teilnehmer-Sheet), klickbar per elementFromPoint.
0 Console-Errors.

Lauf: python3 tests/e2e/plus_pill_always.py            (Exit 0 = grün)
      VH_WEB=/pfad/zu/altem/web python3 tests/e2e/plus_pill_always.py   (Positivkontrolle: ROT)
Screenshots: VH_SHOTS=/verzeichnis (optional).
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
import chip_row_axis as axis  # noqa: E402  (Fake-Raum, _join, DISC_JS)
import delta_button as base  # noqa: E402

SHOTS = os.environ.get("VH_SHOTS")
AGENTS = [("claude-mbp-ab12", "🛠️ Build-Agent", "opus-5-5"),
          ("ds-box-cd34", "🦊 Recherche Nachtschicht", "v4"),
          ("gpt-ef56", "🧪 Testlauf und Review", "5.5")]

PILL_JS = """() => {
  const p = document.getElementById('vh-pres-plus');
  const vis = (e) => !!e && !e.hidden && getComputedStyle(e).display !== 'none' && getComputedStyle(e).visibility !== 'hidden'
    && e.getBoundingClientRect().width > 0;
  const box = (e) => { const r = e.getBoundingClientRect(); return { l: r.left, r: r.right, t: r.top, b: r.bottom }; };
  const row = document.getElementById('vh-presence'); const right = row.querySelector('.vh-pres-r');
  const kids = [...row.children].flatMap(e => e === right ? [...e.children] : [e]).filter(vis).map(e => e.id || e.dataset.slot);
  const ags = [...row.querySelectorAll('.vh-pres-chip[data-slot="agent"]')].filter(vis).map(box);
  if (!vis(p)) return { shown: false, kids, agents: ags.length };
  const b = box(p); const cx = (b.l + b.r) / 2, cy = (b.t + b.b) / 2;
  const hit = document.elementFromPoint(cx, cy);
  const col = right ? right.getBoundingClientRect().left : 0;
  return { shown: true, col, box: b, hit: !!hit && (hit === p || p.contains(hit)), hitId: hit ? (hit.id || hit.className || hit.tagName) : null,
           kids, agents: ags.length, last: ags.length ? ags[ags.length - 1] : null, vw: innerWidth, vh: innerHeight };
}"""


def _wait(fn, limit_s: float = 5.0, what: str = ""):  # noqa: ANN202
    t0 = time.monotonic()
    last = None
    while time.monotonic() - t0 < limit_s:
        last = fn()
        if last:
            return last
        time.sleep(0.05)
    raise AssertionError(f"Timeout: {what} (zuletzt {last})")


def _pill_ok(page, tag: str, n: int) -> str:
    p = _wait(lambda: (x := page.evaluate(PILL_JS))["shown"] and x["agents"] == n and x, what=f"{tag}: Pill sichtbar bei {n} Agenten")
    assert p["hit"], f"{tag}: Pill nicht klickbar, elementFromPoint trifft {p['hitId']}"
    b = p["box"]
    assert b["l"] >= 0 and b["r"] <= p["vw"] + 0.5 and b["t"] >= 0 and b["b"] <= p["vh"], f"{tag}: Pill außerhalb {b}"
    k = p["kids"]
    i = k.index("vh-pres-plus")
    if n:
        assert k[i - 1] == "agent", f"{tag}: Pill nicht direkt nach dem letzten Agenten-Chip {k}"
        last = p["last"]
        right_of = b["l"] >= last["r"] - 0.5 and b["t"] < last["b"] and b["b"] > last["t"]
        # passt sie in der rechten Spalte nicht mehr neben den Chip (lange Labels), steht sie
        # am Anfang der nächsten Zeile direkt darunter (Lesereihenfolge: nach dem letzten Chip)
        wrapped = b["t"] >= last["b"] - 0.5 and b["t"] - last["b"] < 16 and abs(b["l"] - p["col"]) <= 0.5
        assert right_of or wrapped, f"{tag}: Pill nicht rechts neben/direkt unter dem letzten Agenten-Chip {b} {last}"
    return f"{tag}: Pill {b['r'] - b['l']:.0f}x{b['b'] - b['t']:.0f} @x={b['l']:.0f}, klickbar"


def _shot(page, name: str) -> None:
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(SHOTS) / f"{name}.png"))


def _ctx(browser, lang: str, args: dict):  # noqa: ANN202
    ctx = browser.new_context(locale="de-DE" if lang == "de" else "en-US",
                              permissions=["microphone", "clipboard-read", "clipboard-write"], **args)
    ctx.add_init_script("try { localStorage.setItem('vh-theme-v1', 'dark'); localStorage.setItem('vh-seen-v1', '1'); } catch (_) {}")
    base._route(ctx, {"logged_in": True})
    return ctx


def run_desktop(browser, srv_base: str, w: int, lang: str) -> list[tuple[str, bool, str]]:
    tag = f"{w}/{lang}"
    ctx = _ctx(browser, lang, {"viewport": {"width": w, "height": 860}, "device_scale_factor": 2})
    hits: list[str] = []
    ctx.on("request", lambda r: hits.append(r.url) if "/api/invite-room" in r.url or "/api/host-call" in r.url else None)
    page = ctx.new_page()
    errors: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    notes, step = [], "fresh"
    try:
        page.goto(srv_base + "/")
        page.wait_for_function("() => window.vhMeReady === true", timeout=10000)
        time.sleep(0.5)
        notes.append(_pill_ok(page, f"{tag}/fresh", 0))
        _shot(page, f"pill-{w}-{lang}-a-fresh")
        step = "call0"
        page.click("#vh-pres-plus")
        page.wait_for_function("() => window.lkRoom && window.lkRoom.state === 'connected'", timeout=10000)
        page.evaluate("() => { const t = document.getElementById('vh-tuo-toast'); if (t) t.hidden = true; }")
        page.evaluate("() => window.lkRoom._agentJoin('agent-AJ_d1') && true")  # Delta (Worker)
        time.sleep(0.4)
        notes.append(_pill_ok(page, f"{tag}/call0", 0))
        step = "call1"
        axis._join(page, *AGENTS[0])
        notes.append(_pill_ok(page, f"{tag}/call1", 1))
        _shot(page, f"pill-{w}-{lang}-b-call1")
        step = "call3"
        for a in AGENTS[1:]:
            axis._join(page, *a)
        notes.append(_pill_ok(page, f"{tag}/call3", 3))
        _shot(page, f"pill-{w}-{lang}-c-call3")
        step = "regler"
        page.evaluate("""() => { const r = window.lkRoom; r.emit('DataReceived', new TextEncoder().encode(JSON.stringify(
          { stage: 'ask', every_min: null, user_set: false, active: true })), r.remoteParticipants.get('agent-AJ_d1'), 0, 'delta.takt'); }""")
        _wait(lambda: page.evaluate("() => { const e = document.getElementById('vh-takt'); return !!e && !e.hidden && e.getClientRects().length > 0; }"),
              what=f"{tag}: Regler sichtbar")
        notes.append(_pill_ok(page, f"{tag}/regler", 3))
        _shot(page, f"pill-{w}-{lang}-d-regler")
        step = "click"
        msg = page.evaluate("() => (document.getElementById('vh-invite-msg') || {}).textContent || ''")
        n_hits = len(hits)
        page.evaluate("() => navigator.clipboard.writeText('')")
        page.click("#vh-pres-plus")
        clip = _wait(lambda: page.evaluate("() => navigator.clipboard.readText()"), what=f"{tag}: Zwischenablage nach Klick mit Agenten")
        assert f"/r/{base.SLUG}" in clip and (not msg or clip == msg), f"{tag}: Einladung nicht für denselben Raum {clip!r}"
        assert len(hits) == n_hits, f"{tag}: Klick mit Agenten hat einen neuen Raum angelegt {hits[n_hits:]}"
        assert page.evaluate("() => window.lkRoom.state === 'connected'"), f"{tag}: Klick hat aufgelegt"
        notes.append(f"{tag}/click: Einladung in denselben Raum ({len(clip)} Zeichen), kein neuer Raum")
        step = "hangup"
        page.evaluate(axis.DISC_JS["lk"])
        page.click("#btn-vh-call")
        _wait(lambda: page.evaluate("() => !window.lkRoom || window.lkRoom.state !== 'connected'"), what=f"{tag}: aufgelegt")
        time.sleep(1.0)
        notes.append(_pill_ok(page, f"{tag}/hangup", 0))
        _shot(page, f"pill-{w}-{lang}-e-hangup")
        assert not errors, f"{tag}: Console-Errors {errors[:5]}"
        return [(tag, True, "; ".join(notes))]
    except Exception as e:  # noqa: BLE001
        return [(f"{tag}/{step}", False, f"{e!r}"[:600] + f" | console={errors[:3]}")]
    finally:
        ctx.close()


PHONE_HIT = """(sel) => { const e = document.querySelector(sel); if (!e || e.hidden || getComputedStyle(e).display === 'none') return null;
  const r = e.getBoundingClientRect(); if (!r.width || !r.height) return null;
  const h = document.elementFromPoint((r.left + r.right) / 2, (r.top + r.bottom) / 2);
  return { hit: !!h && (h === e || e.contains(h)), hitId: h ? (h.id || h.className) : null, l: r.left, r: r.right, t: r.top, b: r.bottom }; }"""


def run_phone(browser, srv_base: str, w: int, h: int, lang: str) -> list[tuple[str, bool, str]]:
    tag = f"handy-{w}/{lang}"
    phone = {"viewport": {"width": w, "height": h}, "device_scale_factor": 3, "is_mobile": True, "has_touch": True,
             "user_agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
                           "(KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"}
    ctx = _ctx(browser, lang, phone)
    page = ctx.new_page()
    errors: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    notes, step = [], "fresh"

    def ok(sel: str, what: str) -> str:
        _wait(lambda: page.evaluate(PHONE_HIT, sel), what=f"{tag}/{what}: {sel} sichtbar")
        try:  # Sheets fahren ein (Transform): bis der Punkt das Element trifft
            r = _wait(lambda: (x := page.evaluate(PHONE_HIT, sel)) and x["hit"] and x, limit_s=2.0)
        except AssertionError:
            r = page.evaluate(PHONE_HIT, sel)
        assert r["hit"], f"{tag}/{what}: {sel} nicht klickbar (trifft {r['hitId']})"
        assert r["l"] >= 0 and r["r"] <= w + 0.5 and r["t"] >= 0 and r["b"] <= h + 0.5, f"{tag}/{what}: außerhalb {r}"
        return f"{what}: {sel}"
    try:
        page.goto(srv_base + "/")
        page.wait_for_function("() => window.vhMeReady === true", timeout=10000)
        time.sleep(0.6)
        notes.append(ok("#btn-vh-call", "fresh"))
        step = "call0"
        page.click("#btn-vh-call")
        page.wait_for_function("() => window.lkRoom && window.lkRoom.state === 'connected'", timeout=10000)
        page.evaluate("() => { const t = document.getElementById('vh-tuo-toast'); if (t) t.hidden = true; }")
        page.evaluate("() => window.lkRoom._agentJoin('agent-AJ_d1') && true")
        time.sleep(0.6)
        notes.append(ok("#vh-pres-add", "call0"))
        step = "call1"
        axis._join(page, *AGENTS[0])
        time.sleep(0.6)
        page.click("#vhm-stack")
        time.sleep(0.5)
        # Sheet ist scrollbar: wie ein Nutzer bis zum Knopf scrollen (Sheet-Inhalt, nicht die Seite)
        page.evaluate("() => { const b = document.getElementById('vhm-partbtn'); let e = b && b.parentElement;"
                      " while (e && e.scrollHeight <= e.clientHeight + 1) e = e.parentElement;"
                      " if (e) e.scrollTop = e.scrollHeight; }")
        notes.append(ok("#vhm-partbtn", "call1 (Teilnehmer-Sheet)"))
        _shot(page, f"pill-handy-{w}-{lang}-call1-sheet")
        page.evaluate("() => navigator.clipboard.writeText('')")
        page.click("#vhm-partbtn")
        clip = _wait(lambda: page.evaluate("() => navigator.clipboard.readText()"), what=f"{tag}: Einladung kopiert")
        assert f"/r/{base.SLUG}" in clip, f"{tag}: Einladung nicht für denselben Raum {clip!r}"
        assert page.evaluate("() => window.lkRoom.state === 'connected'"), f"{tag}: Klick hat aufgelegt"
        time.sleep(0.4)
        step = "hangup"
        page.evaluate(axis.DISC_JS["lk"])
        page.click("#btn-vh-call")
        _wait(lambda: page.evaluate("() => !window.lkRoom || window.lkRoom.state !== 'connected'"), what=f"{tag}: aufgelegt")
        time.sleep(1.0)
        notes.append(ok("#btn-vh-call", "hangup"))
        assert not errors, f"{tag}: Console-Errors {errors[:5]}"
        return [(tag, True, "; ".join(notes))]
    except Exception as e:  # noqa: BLE001
        return [(f"{tag}/{step}", False, f"{e!r}"[:600] + f" | console={errors[:3]}")]
    finally:
        ctx.close()


def main() -> int:
    srv, srv_base = base._serve()
    results = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        for w in (1280, 1440):
            for lang in ("de", "en"):
                results += run_desktop(browser, srv_base, w, lang)
        for w, h in ((390, 844), (320, 640)):
            results += run_phone(browser, srv_base, w, h, "de")
        results += run_phone(browser, srv_base, 390, 844, "en")
        browser.close()
    srv.shutdown()
    ok = all(r[1] for r in results)
    for name, good, detail in results:
        print(f"{'PASS' if good else 'FAIL'} {name}: {detail}")
    print(json.dumps({"pass": sum(r[1] for r in results), "total": len(results)}))
    print("GRUEN" if ok else "ROT")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
