"""E2E (headless Chromium, Fake-LiveKit wie plus_pill_phone.py): Kopf-Chips nie über dem Logo.

Befund (Decision Board 19.10.2026, Inhaber: ja, separat fixen): am Handy lagen bei 320 px mit
3 Agenten die Chips der Kopfzeile (#vhm-stack) über dem Logo-Label (sichtbar nur "voiceho…"),
bei 390 px mit 3 Agenten berührten sie den Logo-Rand. Schon auf main so.
Logo-Kürzung ist abgelehnt (Board 19.10.): das Logo bleibt exakt wie auf main.

Je Breite 320, 390 (Handy) und 1280 (Desktop), DE, Call mit 1, 3 und 5 Agenten:
  - 0 px Überlappung zwischen Logo-Label (#label) und jedem sichtbaren Chip
    (Handy: .vhm-av in #vhm-stack und #vhm-stack selbst; Desktop: .vh-pres-chip und Pill)
  - Handy: alle Prüfungen aus plus_pill_phone._phone_ok (Logo-Text und Logo-Box wie ohne Agent,
    Pill rechtsbündig unter dem letzten Chip, nichts überdeckt, 44x44, kein hscroll)
  - Desktop: Pill direkt nach dem letzten Agenten-Chip (plus_pill_always._pill_ok)
  - kein horizontaler Scroll, 0 Console-Errors

Seit Layout B (Produktentscheidung 10.12., mobile_pager_b.py) hat das Handy im Call keinen Kopf mit Logo und Chips mehr: geprüft
wird der B-Kopf (_b_head: kein Überlapp, Viewport, 44 px, Abstand Auflegen).

Lauf: python3 tests/e2e/phone_head_overlap.py             (Exit 0 = grün)
      VH_WEB=/pfad/zu/altem/web python3 tests/e2e/phone_head_overlap.py   (Positivkontrolle: ROT)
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
import chip_row_axis as axis  # noqa: E402
import delta_button as base  # noqa: E402
import plus_pill_always as pp  # noqa: E402
import plus_pill_phone as ph  # noqa: E402

SHOTS = os.environ.get("VH_SHOTS")

AGENTS = pp.AGENTS + [("cx-box-gh78", "🛰️ Lagebild Nacht", "4.1"),
                      ("hm-box-ij90", "📚 Archiv und Quellen", "2")]

OVER_JS = """() => {
  const vis = (e) => !!e && !e.hidden && getComputedStyle(e).display !== 'none' && getComputedStyle(e).visibility !== 'hidden'
    && e.getBoundingClientRect().width > 0;
  const box = (e) => { const r = e.getBoundingClientRect(); return { l: r.left, r: r.right, t: r.top, b: r.bottom }; };
  const lb = document.getElementById('label');
  const out = { lab: vis(lb) ? box(lb) : null, chips: [], hscroll: document.documentElement.scrollWidth > innerWidth + 0.5 };
  const st = document.getElementById('vhm-stack');
  if (vis(st)) {
    out.chips.push(['vhm-stack', box(st)]);
    st.querySelectorAll('.vhm-av').forEach((a, i) => { if (vis(a)) out.chips.push(['av' + i + ':' + a.textContent.trim(), box(a)]); });
  }
  document.querySelectorAll('#vh-presence .vh-pres-chip').forEach((c, i) => { if (vis(c)) out.chips.push(['chip' + i + ':' + (c.dataset.slot || ''), box(c)]); });
  const p = document.getElementById('vh-pres-plus'); if (vis(p)) out.chips.push(['plus', box(p)]);
  return out;
}"""


def _overlap(a: dict, b: dict) -> float:
    """Überlappungsfläche in px² (0 = berührt höchstens)."""
    return max(0.0, min(a["r"], b["r"]) - max(a["l"], b["l"])) * max(0.0, min(a["b"], b["b"]) - max(a["t"], b["t"]))


def _no_overlap(page, tag: str) -> str:
    ph._hide_toast(page)
    g = page.evaluate(OVER_JS)
    assert g["lab"], f"{tag}: Logo-Label nicht sichtbar"
    bad = [(k, round(_overlap(g["lab"], b), 1), b) for k, b in g["chips"] if _overlap(g["lab"], b) > 0]
    assert not bad, f"{tag}: Chips überlappen das Logo {g['lab']}: {bad}"
    assert not g["hscroll"], f"{tag}: horizontaler Scroll"
    lab_r = g["lab"]["r"]
    near = min((b["l"] - lab_r for _, b in g["chips"] if b["t"] < g["lab"]["b"] and b["b"] > g["lab"]["t"] and b["l"] >= lab_r),
               default=None)
    return f"{tag}: 0 px Überlapp Logo/Chips" + (f" (Abstand {near:.0f} px)" if near is not None else "")


B_JS = """() => { const box = (e) => { const r = e.getBoundingClientRect(); return { l: r.left, r: r.right, t: r.top, b: r.bottom, w: r.width, h: r.height }; };
  const ids = ['vhb-ttl', 'vhb-plus', 'vhb-mute', 'vhb-spk', 'vhb-end', 'vhb-more'];
  return { on: !!(window.vhbState && window.vhbState().on), items: ids.map(id => [id, box(document.getElementById(id))]),
    lab: getComputedStyle(document.getElementById('label')).display, vw: innerWidth,
    hscroll: document.documentElement.scrollWidth > innerWidth + 0.5 }; }"""


def _b_head(page, tag: str) -> str:
    """Handy im Call, Layout B (Produktentscheidung 10.12.): Kopf = Titel, +, Mikro, Ton, Auflegen, ⋯; keine Chips, kein Logo.
    Kein Überlapp im Kopf, alles im Viewport, Knöpfe mind. 44 px hoch, Auflegen mit Abstand zu Mikro/Ton."""
    ph._hide_toast(page)
    g = pp._wait(lambda: (x := page.evaluate(B_JS))["on"] and x, what=f"{tag}: Layout B im Call")
    it = g["items"]
    bad = [(a, b) for i, (a, x) in enumerate(it) for b, y in it[i + 1:] if _overlap(x, y) > 0]
    assert not bad, f"{tag}: Kopf überlappt {bad}"
    assert all(x["l"] >= 0 and x["r"] <= g["vw"] for _, x in it), f"{tag}: Kopf ragt aus dem Viewport {it}"
    assert all(x["h"] >= 44 for k, x in it if k != "vhb-ttl"), f"{tag}: Knopf unter 44 px {it}"
    gap = dict(it)["vhb-end"]["l"] - dict(it)["vhb-spk"]["r"]
    assert gap >= 10, f"{tag}: Auflegen zu nah an Ton ({gap:.0f} px)"
    assert g["lab"] == "none" and not g["hscroll"], f"{tag}: Logo sichtbar oder horizontaler Scroll"
    return f"{tag}: Kopf B ohne Überlapp (Abstand Auflegen {gap:.0f} px)"


def run(browser, srv_base: str, w: int, h: int) -> list[tuple[str, bool, str]]:
    phone = w < 600
    tag = f"{'handy' if phone else 'desktop'}-{w}"
    args = {"viewport": {"width": w, "height": h}, "device_scale_factor": 2}
    if phone:
        args.update(is_mobile=True, has_touch=True,
                    user_agent="Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
                               "(KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1")
    ctx = pp._ctx(browser, "de", args)
    page = ctx.new_page()
    errors: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.route("**/api/version", lambda r: r.fulfill(status=200, content_type="application/json",
                                                     body=json.dumps({"server_commit": "e2e"})))
    notes, step = [], "call0"
    lab0: dict = {}
    check = (lambda t, n: ph._phone_ok(page, t, n, w, lab0)) if phone else (lambda t, n: pp._pill_ok(page, t, n))
    try:
        page.goto(srv_base + "/")
        page.wait_for_function("() => window.vhMeReady === true", timeout=10000)
        time.sleep(0.6)
        page.click("#btn-vh-call")
        page.wait_for_function("() => window.lkRoom && window.lkRoom.state === 'connected'", timeout=10000)
        ph._hide_toast(page)
        page.evaluate("() => window.lkRoom._agentJoin('agent-AJ_d1') && true")
        time.sleep(0.6)
        # Handy im Call: Layout B (kein Logo, keine Chips im Kopf), Desktop unverändert
        notes.append(_b_head(page, f"{tag}/call0") if phone else _no_overlap(page, f"{tag}/call0"))
        joined = 0
        for n in (1, 3, 5):
            step = f"call{n}"
            for a in AGENTS[joined:n]:
                axis._join(page, *a)
            joined = n
            if phone:
                notes.append(_b_head(page, f"{tag}/{step}"))
            else:
                notes.append(check(f"{tag}/{step}", n).split(":")[0] + " ok")
                notes.append(_no_overlap(page, f"{tag}/{step}"))
            if SHOTS:
                Path(SHOTS).mkdir(parents=True, exist_ok=True)
                ph._hide_toast(page)
                page.screenshot(path=str(Path(SHOTS) / f"head-{w}-{n}.png"))
        assert not errors, f"{tag}: Console-Errors {errors[:5]}"
        return [(tag, True, "; ".join(notes))]
    except Exception as e:  # noqa: BLE001
        if SHOTS:
            try:
                Path(SHOTS).mkdir(parents=True, exist_ok=True)
                page.screenshot(path=str(Path(SHOTS) / f"head-{w}-fail-{step}.png"))
            except Exception:  # noqa: BLE001
                pass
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
