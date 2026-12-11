"""E2E (headless Chromium, Fake-LiveKit wie plus_pill_always.py): Plus-Pill auch am Handy mit Agent.

Inhaber (mehrfach, zuletzt Board-Ja 19.10.2026): die Pill "+" zum Einladen ist IMMER sichtbar,
auch im Call MIT Agent, rechts neben dem letzten Chip. Befund vorher: am Handy (Layout A) war
sie mit Agent weg (vhPresAddSync: Pill nur Desktop, Zeile "+ KI" nur ohne Agent), Einladen ging
nur noch über das Teilnehmer-Sheet.

Board 19.10.2026: Variante "Logo weicht in ganzen Wörtern" ABGELEHNT, Variante B gewählt: das
Logo bleibt am Handy exakt wie auf main, die Pill rutscht in eine zweite Zeile unter die Chip-Reihe.

Je Breite 320, 390 (Handy, Layout A) und 1280 (Desktop), DE, Call mit 1 und mit 3 Agenten:
  - Pill sichtbar, klickbar (elementFromPoint in der Mitte trifft die Pill), im Viewport
  - Handy: zweite Zeile direkt unter der Kopf-Chip-Reihe (#vhm-stack), rechtsbündig unter dem
    letzten Chip (max. 2 px Versatz, max. 16 px Abstand); kein Überlapp mit Chips, Sprachknopf,
    Mehr-Knopf und Logo-Label; die Pill überdeckt nichts außer Fläche (Ring-Canvas/Body) und
    wird von nichts überdeckt; Trefferfeld 44x44
  - Handy: Logo-Text exakt wie auf main ("by voicehook.ai" ab 360 px, "voicehook.ai" darunter),
    Logo-Box identisch zum Zustand ohne Agent, keine Logo-Klassen, nicht abgeschnitten
  - Desktop: direkt nach dem letzten Agenten-Chip (Prüfung aus plus_pill_always._pill_ok)
  - kein horizontaler Scroll, 0 Console-Errors
  - Klick: Einladung in denselben Raum in der Zwischenablage, Call läuft weiter
Handy ohne Agent bleibt wie bisher: Pill aus, Zeile "+ KI" (#vh-pres-add) sichtbar.
Seit Layout B (Produktentscheidung 10.12., mobile_pager_b.py) gibt es im Call am Handy keinen Kopf mit Chips und Pill mehr:
der + steht im B-Kopf rechts neben dem Titel (nicht im Menü "⋯"), pulst nur ohne Agent und läuft über dieselbe
Pill; dazu ✕ an der Einladungskarte und "Karte weg bei Agent" (geprüft in _phone_b, Produktentscheidung 10.12.).
Der Hinweis-Toast oben mittig (#vh-tuo-toast, flüchtig, z-index über allem) wird vor jeder
Messung ausgeblendet, sonst misst der Test den Toast statt des Kopfes.

Lauf: python3 tests/e2e/plus_pill_phone.py             (Exit 0 = grün)
      VH_WEB=/pfad/zu/altem/web python3 tests/e2e/plus_pill_phone.py   (Positivkontrolle: ROT)
Screenshots: VH_SHOTS=/verzeichnis (optional).
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
import chip_row_axis as axis  # noqa: E402
import delta_button as base  # noqa: E402
import plus_pill_always as pp  # noqa: E402

SHOTS = os.environ.get("VH_SHOTS")

HEAD_JS = """() => {
  const vis = (e) => !!e && !e.hidden && getComputedStyle(e).display !== 'none' && getComputedStyle(e).visibility !== 'hidden'
    && e.getBoundingClientRect().width > 0;
  const box = (e) => { const r = e.getBoundingClientRect(); return { l: r.left, r: r.right, t: r.top, b: r.bottom }; };
  const p = document.getElementById('vh-pres-plus');
  const add = document.getElementById('vh-pres-add');
  const st = document.getElementById('vhm-stack');
  const out = { shown: vis(p), add: vis(add), hscroll: document.documentElement.scrollWidth > innerWidth + 0.5,
                vw: innerWidth, vh: innerHeight, avs: st ? st.querySelectorAll('.vhm-av[data-slot="agent"]').length : 0 };
  // gekürzter Stapel (phone_head_overlap, 19.10.): "+N" zählt die nicht gezeigten Agenten mit
  const more = st && st.querySelector('.vhm-av[data-slot="more"]'); if (more) out.avs += +more.dataset.agents;
  const lb = document.getElementById('label');
  out.labClip = !!lb && lb.scrollWidth > lb.clientWidth + 0.5;
  out.labCls = lb ? [...lb.classList].filter(c => c.startsWith('vhm-lab')) : [];
  out.labTxt = lb ? [...lb.children].filter(vis).map(c => c.textContent.trim()).filter(Boolean).join(' ') : '';
  out.labBox = lb ? box(lb) : null;
  if (!out.shown) return out;
  const b = box(p); out.box = b;
  const h = document.elementFromPoint((b.l + b.r) / 2, (b.t + b.b) / 2);
  out.hit = !!h && (h === p || p.contains(h)); out.hitId = h ? (h.id || h.className || h.tagName) : null;
  out.prev = p.previousElementSibling ? p.previousElementSibling.id : null;
  const avs = st ? [...st.querySelectorAll('.vhm-av')].filter(vis) : [];
  out.lastAv = avs.length ? box(avs[avs.length - 1]) : null;
  // was liegt unter/über der sichtbaren Pill: nur Fläche (Kopf, Ring-Canvas, Body) ist erlaubt
  const okUnder = (e) => e === document.body || e === document.documentElement || e.tagName === 'CANVAS' || e.id === 'vhm-head';
  out.cover = []; out.under = [];
  for (const [x, y] of [[b.l + 1, b.t + 1], [b.r - 1, b.t + 1], [b.l + 1, b.b - 1], [b.r - 1, b.b - 1], [(b.l + b.r) / 2, (b.t + b.b) / 2]]) {
    const es = document.elementsFromPoint(x, y); const i = es.findIndex(e => e === p || p.contains(e));
    if (i !== 0) out.cover.push(es[0] ? (es[0].id || es[0].className || es[0].tagName) : null);
    for (const e of es.slice(i + 1)) if (!okUnder(e) && !p.contains(e)) out.under.push(e.id || String(e.className) || e.tagName);
  }
  const cx = (b.l + b.r) / 2, cy = (b.t + b.b) / 2;
  out.tap = [[cx, cy - 20], [cx, cy + 20], [cx - 20, cy], [cx + 20, cy]].every(([x, y]) => { const e = document.elementFromPoint(x, y); return !!e && (e === p || p.contains(e)); });
  out.nb = {};
  for (const id of ['vhm-stack', 'vhm-lang', 'vhm-morebtn', 'label']) { const e = document.getElementById(id); if (vis(e)) out.nb[id] = box(e); }
  return out;
}"""


def _over(a: dict, b: dict) -> bool:
    return a["l"] < b["r"] - 0.5 and b["l"] < a["r"] - 0.5 and a["t"] < b["b"] - 0.5 and b["t"] < a["b"] - 0.5


# Logo-Text wie auf main (ohne Pill): unter 360 px ohne "by" (@media max-width:359px)
def _main_label(w: int) -> str:
    return "voicehook.ai" if w < 360 else "by voicehook.ai"


def _hide_toast(page) -> None:
    page.evaluate("() => { const t = document.getElementById('vh-tuo-toast'); if (t) t.hidden = true; }")


def _phone_ok(page, tag: str, n: int, w: int, lab0: dict) -> str:
    def probe():
        _hide_toast(page)
        return page.evaluate(HEAD_JS)
    g = pp._wait(lambda: (x := probe())["shown"] and x["avs"] == n and x,
                 what=f"{tag}: Pill sichtbar bei {n} Agenten (zuletzt {page.evaluate(HEAD_JS)})")
    time.sleep(0.3)  # Kopf-Breite (Sprachknopf, Chips) setzt sich
    g = probe()
    b = g["box"]
    assert g["hit"], f"{tag}: Pill nicht klickbar, trifft {g['hitId']}"
    assert b["l"] >= 0 and b["r"] <= g["vw"] + 0.5 and b["t"] >= 0 and b["b"] <= g["vh"], f"{tag}: Pill außerhalb {b}"
    assert g["prev"] == "vhm-stack", f"{tag}: Pill nicht direkt nach der Chip-Reihe (vorher: {g['prev']})"
    last = g["lastAv"]
    assert last, f"{tag}: kein Chip in der Kopf-Reihe"
    gap = b["t"] - last["b"]
    assert 0 <= gap <= 16, f"{tag}: Pill nicht direkt unter der Chip-Reihe (Abstand {gap:.1f}) {b} {last}"
    assert abs(b["r"] - last["r"]) <= 2, f"{tag}: Pill nicht rechtsbündig unter dem letzten Chip {b} {last}"
    for k, nb in g["nb"].items():
        assert not _over(b, nb), f"{tag}: Pill überlappt {k} {b} {nb}"
    assert not g["cover"], f"{tag}: Pill wird überdeckt von {g['cover']}"
    assert not g["under"], f"{tag}: Pill überdeckt {sorted(set(g['under']))}"
    # Chip-Reihe vs. Logo wird hier bewusst NICHT geprüft: das ist der Stand von main (Logo unverändert,
    # Board 19.10.), die Pill nimmt dem Kopf keine Breite mehr.
    assert not g["hscroll"], f"{tag}: horizontaler Scroll"
    assert not g["add"], f"{tag}: Zeile '+ KI' trotz Agent sichtbar"
    # Logo exakt wie auf main (Board 19.10.: Kürzen in ganzen Wörtern abgelehnt)
    assert g["labTxt"] == _main_label(w), f"{tag}: Logo-Text {g['labTxt']!r} statt {_main_label(w)!r} (main)"
    assert not g["labCls"], f"{tag}: Logo-Label verändert {g['labCls']}"
    assert not g["labClip"], f"{tag}: Logo-Label abgeschnitten"
    assert all(abs(g["labBox"][k] - lab0[k]) <= 0.5 for k in "lrtb"), f"{tag}: Logo-Box {g['labBox']} != ohne Agent {lab0}"
    # Trefferfeld 44x44 wie die Kopf-Knöpfe (Pill selbst bleibt 38x22)
    assert g["tap"], f"{tag}: Trefferfeld der Pill kleiner als 44x44"
    return (f"{tag}: Pill {b['r'] - b['l']:.0f}x{b['b'] - b['t']:.0f} (Treffer 44x44) @x={b['l']:.0f},y={b['t']:.0f} "
            f"unter letztem Chip (r={last['r']:.0f}, b={last['b']:.0f}, Abstand {gap:.0f}), klickbar, Logo '{g['labTxt']}'")


def _shot(page, name: str) -> None:
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(SHOTS) / f"{name}.png"))


INV_VIS = "() => { const b = document.getElementById('vh-invite-banner'); return !!b && b.getClientRects().length > 0 && getComputedStyle(b).display !== 'none'; }"


def _phone_b(page, tag: str, hits: list[str]) -> list[str]:
    """Handy im Call, Layout B (Produktentscheidung 10.12., mobile_pager_b.py): der + (Plus-Pill VH-F25) bleibt im Kopf rechts neben
    dem Titel, pulst nur ohne Agent und öffnet die Einladung (kopiert sie für denselben Raum, Call läuft weiter).
    Die Einladungskarte hat ein ✕ (pro Raum in sessionStorage); + holt sie zurück. Ist ein Agent verbunden, ist sie weg,
    auch wenn sein operator.alive älter als 20 s ist (Ursache von Inhabers Screenshot: Statuszeile "Deine KI ist da",
    Karte trotzdem sichtbar)."""
    notes = []
    pp._wait(lambda: page.evaluate("() => !!(window.vhbState && window.vhbState().on)"), what=f"{tag}: Layout B im Call")
    plus = page.locator("#vhb-plus")
    pp._wait(lambda: plus.is_visible(), what=f"{tag}: + im Kopf sichtbar")
    assert page.locator('#vhb-msec [data-a="add"]').count() == 0, f"{tag}: + KI steht noch im Menü ⋯"
    g = page.evaluate("""() => { const r = e => document.getElementById(e).getBoundingClientRect();
        const p = r('vhb-plus'), t = r('vhb-ttl'), m = r('vhb-mute');
        return { right_of_title: p.left >= t.right - 1, left_of_mic: p.right <= m.left + 1, w: p.width, h: p.height }; }""")
    assert g["right_of_title"] and g["left_of_mic"], f"{tag}: + nicht zwischen Titel und Mikro {g}"
    assert g["w"] >= 44 and g["h"] >= 44, f"{tag}: + kleiner als 44 px {g}"
    assert page.evaluate("() => document.getElementById('vhb-plus').classList.contains('vhb-pulse')"), f"{tag}: + pulst ohne Agent nicht"
    notes.append("+ im Kopf zwischen Titel und Mikro, pulst ohne Agent, nicht im ⋯")
    # Karte ohne Agent: sichtbar, mit ✕
    pp._wait(lambda: page.evaluate(INV_VIS), limit_s=8, what=f"{tag}: Einladungskarte ohne Agent sichtbar")
    x = page.locator("#vh-invite-banner .vhb-inv-x")
    pp._wait(lambda: x.is_visible(), what=f"{tag}: ✕ an der Karte")
    _shot(page, f"pill-phone-{tag}-1-karte-x")
    x.tap()
    pp._wait(lambda: not page.evaluate(INV_VIS), what=f"{tag}: Karte nach ✕ weg")
    key = page.evaluate("() => sessionStorage.getItem(window.vhbInvKey())")
    assert key == "off", f"{tag}: ✕ nicht pro Raum gemerkt {key!r}"
    k0 = page.evaluate("() => window.vhbInvKey()")
    assert base.SLUG in k0, f"{tag}: Schlüssel nicht am Raum {k0!r}"
    # Adresse wechselt (Start auf "/", replaceState auf /r/<raum>, Schrägstrich am Ende): ✕ bleibt beim Raum
    for path in ("/", f"/r/{base.SLUG}/", f"/r/{base.SLUG}"):
        page.evaluate("(p) => history.replaceState(null, '', p)", path)
        time.sleep(0.7)
        k1 = page.evaluate("() => window.vhbInvKey()")
        assert k1 == k0 and not page.evaluate(INV_VIS), f"{tag}: ✕ nach Adresswechsel auf {path!r} verloren ({k1!r} statt {k0!r})"
    notes.append("✕ bleibt beim Raum über replaceState /, /r/<raum>/ und /r/<raum>")
    time.sleep(1.2)  # sync (500 ms) darf sie nicht zurückholen
    assert not page.evaluate(INV_VIS), f"{tag}: Karte kam nach ✕ von selbst zurück"
    _shot(page, f"pill-phone-{tag}-2-nach-x")
    notes.append("✕ blendet die Karte aus, gemerkt in sessionStorage")
    # + holt sie zurück und kopiert die Einladung in denselben Raum
    n_hits = len(hits)
    page.evaluate("() => navigator.clipboard.writeText('')")
    plus.tap()
    clip = pp._wait(lambda: page.evaluate("() => navigator.clipboard.readText()"), what=f"{tag}: Zwischenablage nach +")
    assert f"/r/{base.SLUG}" in clip, f"{tag}: Einladung nicht für denselben Raum {clip!r}"
    assert len(hits) == n_hits, f"{tag}: + hat einen neuen Raum angelegt {hits[n_hits:]}"
    assert page.evaluate("() => window.lkRoom.state === 'connected'"), f"{tag}: + hat aufgelegt"
    pp._wait(lambda: page.evaluate(INV_VIS), what=f"{tag}: + holt die Karte zurück")
    page.evaluate("() => { const t = document.getElementById('vh-tuo-toast'); if (t) t.hidden = true; }")
    _shot(page, f"pill-phone-{tag}-3-plus-holt")
    notes.append("+ kopiert die Einladung (selber Raum) und holt die Karte zurück")
    # Agent verbunden: Karte weg (automatisch), + pulst nicht mehr; bleibt so, wenn operator.alive veraltet (> 20 s)
    page.evaluate("() => sessionStorage.removeItem(window.vhbInvKey())")
    axis._join(page, *pp.AGENTS[0])
    pp._wait(lambda: not page.evaluate(INV_VIS), what=f"{tag}: Karte bei Agent weg")
    assert not page.evaluate("() => document.getElementById('vhb-plus').classList.contains('vhb-pulse')"), f"{tag}: + pulst trotz Agent"
    assert plus.is_visible(), f"{tag}: + mit Agent nicht mehr sichtbar"
    _shot(page, f"pill-phone-{tag}-4-agent-da")
    time.sleep(22)
    stale = page.evaluate("() => !document.getElementById('vh-transcript-wrap').classList.contains('vh-agent-in')")
    assert not page.evaluate(INV_VIS), f"{tag}: Karte kam mit veraltetem alive zurück (stale={stale})"
    notes.append(f"Agent da: Karte weg, + ruhig; nach 22 s ohne alive weiter weg (VH-R32 allein: {'zeigte sie' if stale else 'verbirgt'})")
    # + mit Agent: Karte trotzdem holbar
    plus.tap()
    pp._wait(lambda: page.evaluate(INV_VIS), what=f"{tag}: + holt die Karte auch mit Agent")
    notes.append("+ holt sie auch mit Agent")
    return notes


def run(browser, srv_base: str, w: int, h: int) -> list[tuple[str, bool, str]]:
    phone = w < 600
    tag = f"{'handy' if phone else 'desktop'}-{w}"
    args = {"viewport": {"width": w, "height": h}, "device_scale_factor": 2}
    if phone:
        args.update(is_mobile=True, has_touch=True,
                    user_agent="Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
                               "(KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1")
    ctx = pp._ctx(browser, "de", args)
    hits: list[str] = []
    ctx.on("request", lambda r: hits.append(r.url) if "/api/invite-room" in r.url or "/api/host-call" in r.url else None)
    page = ctx.new_page()
    errors: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    # der statische Testserver kennt /api/version nicht (sonst 404 in der Konsole)
    page.route("**/api/version", lambda r: r.fulfill(status=200, content_type="application/json",
                                                     body=json.dumps({"server_commit": "e2e"})))
    notes, step = [], "call0"
    lab0: dict = {}
    check = (lambda t, n: _phone_ok(page, t, n, w, lab0)) if phone else (lambda t, n: pp._pill_ok(page, t, n))
    try:
        page.goto(srv_base + "/")
        page.wait_for_function("() => window.vhMeReady === true", timeout=10000)
        time.sleep(0.6)
        page.click("#btn-vh-call")
        page.wait_for_function("() => window.lkRoom && window.lkRoom.state === 'connected'", timeout=10000)
        page.evaluate("() => { const t = document.getElementById('vh-tuo-toast'); if (t) t.hidden = true; }")
        page.evaluate("() => window.lkRoom._agentJoin('agent-AJ_d1') && true")
        time.sleep(0.6)
        if phone:  # Handy im Call: Layout B (Kopf A mit Chips und Pill gibt es im Call nicht mehr)
            step = "call-b"
            notes += _phone_b(page, tag, hits)
            assert not page.evaluate("() => document.documentElement.scrollWidth > innerWidth + 0.5"), f"{tag}: horizontaler Scroll"
            assert not errors, f"{tag}: Console-Errors {errors[:5]}"
            return [(tag, True, "; ".join(notes))]
        _shot(page, f"pill-phone-{w}-a-call0")
        step = "call1"
        axis._join(page, *pp.AGENTS[0])
        notes.append(check(f"{tag}/call1", 1))
        _shot(page, f"pill-phone-{w}-b-call1")
        step = "call3"
        for a in pp.AGENTS[1:]:
            axis._join(page, *a)
        notes.append(check(f"{tag}/call3", 3))
        _shot(page, f"pill-phone-{w}-c-call3")
        step = "click"
        n_hits = len(hits)
        page.evaluate("() => navigator.clipboard.writeText('')")
        page.click("#vh-pres-plus")
        clip = pp._wait(lambda: page.evaluate("() => navigator.clipboard.readText()"), what=f"{tag}: Zwischenablage nach Klick")
        assert f"/r/{base.SLUG}" in clip, f"{tag}: Einladung nicht für denselben Raum {clip!r}"
        assert len(hits) == n_hits, f"{tag}: Klick hat einen neuen Raum angelegt {hits[n_hits:]}"
        assert page.evaluate("() => window.lkRoom.state === 'connected'"), f"{tag}: Klick hat aufgelegt"
        time.sleep(0.5)
        _shot(page, f"pill-phone-{w}-d-click")
        notes.append(f"{tag}/click: Einladung in denselben Raum")
        assert not page.evaluate("() => document.documentElement.scrollWidth > innerWidth + 0.5"), f"{tag}: horizontaler Scroll nach Klick"
        assert not errors, f"{tag}: Console-Errors {errors[:5]}"
        return [(tag, True, "; ".join(notes))]
    except Exception as e:  # noqa: BLE001
        with contextlib.suppress(Exception):
            _shot(page, f"pill-phone-{w}-fail-{step}")
        return [(f"{tag}/{step}", False, f"{e!r}"[:700] + f" | console={errors[:3]}")]
    finally:
        ctx.close()


def main() -> int:
    srv, srv_base = base._serve()
    results = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        for w, h in ((320, 640), (390, 844), (1280, 860)):
            results += run(browser, srv_base, w, h)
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
