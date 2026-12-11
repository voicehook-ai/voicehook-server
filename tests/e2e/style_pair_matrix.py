"""E2E (headless Chromium): Style-Paar-Matrix, jeder Style sieht nach jedem Vorgänger gleich aus.

Produktentscheidung 09.10. (#246): "Ein Klick auf einen Style ändert manchmal Größe und Design und
manchmal nicht." Alle Styles (Grund-Kacheln, Planeten, Muster, eingebaute Styles) sollen
sich wie "Meine Styles" verhalten: vollständig festgelegt, unabhängig vom Vorgänger. Maßstab
ist der Direktstart von B: frisch geladen, B angeklickt (earth: frisch geladen ohne Klick,
earth ist der Start-Style).

Ablauf je Breite:
  1. Direktstart-Snapshot je Style (eigener Kontext).
  2. EINE Seite schaltet per echtem Kachel-Klick durch alle geordneten Paare A -> B
     (Euler-Kreis über den vollständigen Graphen: jedes Paar genau einmal, 870 Klicks bei
     30 Styles) und vergleicht nach jedem Klick B mit seinem Snapshot.
  3. Weitere Wege zu B: über einen eigenen Style ("Meine Styles"), über Würfeln, über
     Mausrad-Zoom (Nutzer-Zoom) und über verstellte Regler (Cluster, Größe).
Verglichen: alle Werte aus vhStyleState (Palette und ihre Töne/Sättigung/Helligkeit, Muster,
Zoom-Ziel, Cluster, Punktgröße, Bewegung, Leuchten, Satelliten, Helligkeit, Dichte, Fell, ...),
die Palette selbst (JSON, inkl. Style-Größe ringScale), alle Regler im Design-Panel und die
Partikel-Dichte über 36 Ringsektoren. Farbpuffer und Canvas vergleicht style_freeze.py (dort
mit eingefrorener Animation); hier zählt der eingestellte Zustand, nicht die Animationsphase.

Geräte-Einstellungen bleiben global und sind ausgenommen (Produktentscheidung 09.10.): Akku-Stufe,
eigene Punktgröße (akkuCustom, size), HD, Partikelzahl. Nutzer-Zoom gilt nur bis zum nächsten
Style-Wechsel und wird geprüft.
Zusätzlich: Cluster im Direktstart = Wert der Style-Definition (eingebaute Styles: vals.cluster
aus default-styles.js, Grund-Kacheln: Regler-Grundwert), und ein "verschmutztes" Profil
(VH_DIRTY=1, Standard an): gespeicherter Zustand mit Cluster 0,06, Nutzer-Zoom 1,8 und Größe,
wie nach Benutzung, nur für die Durchlauf-Seite (Snapshots bleiben sauber).

Lauf: python3 tests/e2e/style_pair_matrix.py            (Exit 0 = grün)
      VH_WIDTHS=1280,390,320  VH_SAMPLE=40 (Paare bei Handy-Breiten)  VH_OUT=/datei.json
      VH_WEB=/pfad/zu/main/web VH_EXPECT=main  (Positivkontrolle: main ist rot)
"""

from __future__ import annotations

import json
import os
import random
import sys
import time
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from default_styles import VIEWPORTS, _errors, _route, _serve  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402
from style_isolation import GL_ARGS, PICK_JS, SEED_JS  # noqa: E402

EXPECT_MAIN = os.environ.get("VH_EXPECT") == "main"
WIDTHS = (os.environ.get("VH_WIDTHS") or "1280,390,320").split(",")
SAMPLE = int(os.environ.get("VH_SAMPLE") or 40)
OUT = os.environ.get("VH_OUT")
SETTLE_MS = 350   # Klick -> Zustand (Farb-Übergang 450 ms betrifft nur Zufall)
DENS_TOL = 0.004  # wie style_isolation
GLOBAL_KEYS = {"akku", "akkuCustom", "hd", "n", "size", "regler:size", "regler:particle-count"}
DIRTY = os.environ.get("VH_DIRTY", "1") == "1"
DIRTY_INIT = ("try { localStorage.setItem('vh-music-state-v3', " + json.dumps(json.dumps({
    "fx": "0.26", "ring": "0.375", "sat": "0.05", "pc": "0.6", "island": "0.6", "hue": "0", "bright": "1",
    "size": "0.155", "cl": "0.06", "zoom": "1.8", "zv": 2, "myz": "", "palette": "ice", "pcv": 1})) + "); } catch (_) {}")
CL_DEF_JS = """(nm) => { if (nm.startsWith('my:')) { const it = (window.VH_DEFAULT_STYLES.items || []).find(x => x.name === nm.slice(3));
  return it && it.vals.cluster !== undefined ? parseFloat(it.vals.cluster) : null; }
  const el = document.getElementById('cluster'); return parseFloat(el.getAttribute('value')); }"""

STYLES_JS = """() => [...document.querySelectorAll('#vh-design-panel .vh-dp-styles:not(.vh-dp-mine) .vh-dp-sw')]
  .filter(b => !b.hasAttribute('data-my'))
  .map(b => b.hasAttribute('data-def') ? 'my:' + (b.textContent || '').trim() : b.dataset.pal)"""

STATE_JS = """() => {
  const st = window.vhStyleState(), s = {};
  for (const k of Object.keys(st)) if (k !== 'pal' && k !== 'drawN') s[k] = st[k];
  s.palJson = JSON.stringify(st.pal);
  const r = {};
  document.querySelectorAll('#vh-design-panel input[type="range"], #island, #pattern-density, #hue-shift')
    .forEach(el => { r['regler:' + el.id] = parseFloat(el.value); });
  const B = window.vhRingBuffers(), p = B.o || B.p, n = Math.min(B.n, p.length / 3), K = 36, cnt = new Array(K).fill(0);
  for (let i = 0; i < n; i++) { const th = Math.atan2(p[3*i+1], p[3*i]); cnt[Math.min(K - 1, Math.floor((th + Math.PI) / (2 * Math.PI) * K))]++; }
  return { s: Object.assign(s, r), dens: cnt.map(c => c / n) };
}"""

# eigener Style unter "Meine Styles" (wie ein gespeicherter Nutzer-Style, absichtlich abweichende Werte)
MY_ITEM = {"id": "pmx1", "name": "Matrix", "t": 1, "pal": "zebra", "palette": None, "zoom": 1.7,
           "vals": {"size": "0.09", "brightness": "1.3", "fx-intensity": "1.4", "ring-fx": "2",
                    "sat-amount": "0.4", "cluster": "0.9"}}
MY_INIT = "try { localStorage.setItem('vh-my-styles-v1', " + json.dumps(json.dumps({"v": 1, "items": [MY_ITEM]})) + "); } catch (_) {}"

PATHS = {   # Vorbereitung vor dem Klick auf B
    "meine": "() => { const b = document.querySelector('#vh-design-panel .vh-dp-sw[data-my]'); if (b) b.click(); return !!b; }",
    "wuerfeln": "() => { const b = document.getElementById('vh-dp-rand'); if (b) b.click(); return !!b; }",
    "mausrad": "() => { const c = document.querySelector('body > canvas'); c.dispatchEvent(new WheelEvent('wheel', { deltaY: -120, bubbles: true, cancelable: true })); "
               "c.dispatchEvent(new WheelEvent('wheel', { deltaY: -120, bubbles: true, cancelable: true })); return true; }",
    "regler": "() => { for (const [id, v] of [['cluster', '0.95'], ['size', '0.2'], ['zoom-ctl', '1.8'], ['brightness', '1.4']]) { const el = document.getElementById(id); "
              "if (!el) continue; el.value = v; el.dispatchEvent(new Event('input', { bubbles: true })); el.dispatchEvent(new Event('change', { bubbles: true })); } return true; }",
}


def _new(browser, args: dict, dirty: bool = False):
    ctx = browser.new_context(locale="de-DE", **args)
    ctx.add_init_script(SEED_JS)
    ctx.add_init_script(MY_INIT)
    if dirty:   # nur beim ersten Laden (Init-Skript läuft je Navigation; die Seite lädt einmal)
        ctx.add_init_script(DIRTY_INIT)
    page = ctx.new_page()
    errs = _errors(page)
    _route(page)
    return ctx, page, errs


def _load(page, url: str) -> None:
    page.goto(url)
    page.wait_for_function("() => window.vhRingPerf && window.vhRingPerf.n > 10 && window.vhMyStyles", timeout=30000)
    page.wait_for_timeout(500)


def _pick(page, nm: str) -> None:
    if page.evaluate(PICK_JS, nm) is None:
        raise AssertionError(f"Kachel {nm} fehlt")


def _diff(a: dict, b: dict) -> list[str]:
    out = []
    for k, vb in b["s"].items():
        if k in GLOBAL_KEYS:
            continue
        va = a["s"].get(k)
        if isinstance(vb, (int, float)) and not isinstance(vb, bool) and isinstance(va, (int, float)) and not isinstance(va, bool):
            if abs(va - vb) > 1e-6 * max(1.0, abs(vb)):
                out.append(k)
        elif va != vb:
            out.append(k)
    if max(abs(x - y) for x, y in zip(a["dens"], b["dens"], strict=True)) > DENS_TOL:
        out.append("dichte")
    return out


def _euler(n: int) -> list[int]:
    """Euler-Kreis im vollständigen gerichteten Graphen (Hierholzer): jede Kante i->j (i != j) einmal."""
    nxt = {i: [j for j in range(n) if j != i] for i in range(n)}
    stack, path = [0], []
    while stack:
        v = stack[-1]
        if nxt[v]:
            stack.append(nxt[v].pop())
        else:
            path.append(stack.pop())
    return path[::-1]


def run_width(browser, url: str, label: str, args: dict) -> dict:
    t0 = time.time()
    ctx, page, _ = _new(browser, args)
    _load(page, url)
    styles = page.evaluate(STYLES_JS)
    ctx.close()
    snap: dict[str, dict] = {}
    cl_bad: list[str] = []
    errs_all: list[str] = []
    for sty in styles:
        ctx, page, errs = _new(browser, args)
        _load(page, url)
        if sty not in ("earth", "my:earth"):
            _pick(page, sty)
        page.wait_for_timeout(SETTLE_MS + 300)
        snap[sty] = page.evaluate(STATE_JS)
        want = page.evaluate(CL_DEF_JS, sty)
        if sty in ("earth", "my:earth"):
            want = page.evaluate(CL_DEF_JS, "my:earth")
        if want is not None and abs(snap[sty]["s"]["cluster"] - want) > 1e-6 and snap[sty]["s"]["spatial"] != "bands":
            cl_bad.append(f"{sty}: Cluster {snap[sty]['s']['cluster']} statt Definition {want}")
        errs_all += errs
        ctx.close()
    if "earth" not in styles and "my:earth" in styles:
        pass
    full = label.startswith("1280")
    if full:
        seq = [styles[i] for i in _euler(len(styles))]
    else:   # Stichprobe: Zufallsweg mit festem Seed
        rnd = random.Random(1)
        seq = [rnd.choice(styles)]
        while len(seq) <= SAMPLE:
            seq.append(rnd.choice([s for s in styles if s != seq[-1]]))
    ctx, page, errs = _new(browser, args, dirty=DIRTY)
    _load(page, url)
    pairs: dict[str, list[str]] = {}
    _pick(page, seq[0])
    page.wait_for_timeout(SETTLE_MS)
    for a, b in zip(seq, seq[1:], strict=False):
        _pick(page, b)
        page.wait_for_timeout(SETTLE_MS)
        pairs[f"{a}>{b}"] = _diff(page.evaluate(STATE_JS), snap[b])
    # weitere Wege zu B
    ways: dict[str, list[str]] = {}
    targets = styles if full else styles[:: max(1, len(styles) // 8)]
    for way, js in PATHS.items():
        for b in targets:
            _pick(page, "ice" if b != "ice" else "zebra")
            page.wait_for_timeout(150)
            if not page.evaluate(js):
                raise AssertionError(f"Weg {way} fehlt")
            page.wait_for_timeout(SETTLE_MS + 300)
            _pick(page, b)
            page.wait_for_timeout(SETTLE_MS)
            ways[f"{way}>{b}"] = _diff(page.evaluate(STATE_JS), snap[b])
    errs_all += errs
    ctx.close()
    bad_pairs = {k: v for k, v in pairs.items() if v}
    bad_ways = {k: v for k, v in ways.items() if v}
    keys = Counter(k for v in list(pairs.values()) + list(ways.values()) for k in v)
    print(f"  {label}: {len(styles)} Styles, {len(pairs)} Paare, abweichend {len(bad_pairs)}; "
          f"Wege {len(ways)}, abweichend {len(bad_ways)}; Cluster != Definition {len(cl_bad)}; "
          f"Console-Errors {len(errs_all)}; Profil {'verschmutzt' if DIRTY else 'sauber'}; {time.time() - t0:.0f} s")
    for x in cl_bad[:6]:
        print("     ", x)
    if keys:
        print("     Parameter:", ", ".join(f"{k} ({c})" for k, c in keys.most_common(12)))
    for k, v in list(bad_pairs.items())[:6] + list(bad_ways.items())[:6]:
        print(f"     {k}: {v[:6]}")
    return {"styles": styles, "pairs": pairs, "ways": ways, "keys": dict(keys), "errors": errs_all[:5],
            "cluster_def": cl_bad, "bad": len(bad_pairs) + len(bad_ways) + len(cl_bad) + (1 if errs_all else 0)}


def main() -> int:
    srv, url = _serve()
    res = {}
    with sync_playwright() as p:
        browser = p.chromium.launch(args=GL_ARGS)
        try:
            for label, args in VIEWPORTS:
                if label.split("-")[0] in WIDTHS:
                    res[label] = run_width(browser, url, label, args)
        finally:
            browser.close()
            srv.shutdown()
    if OUT:
        Path(OUT).write_text(json.dumps(res, indent=1))
    bad = sum(r["bad"] for r in res.values())
    if EXPECT_MAIN:
        print("Positivkontrolle main:", "rot wie erwartet" if bad else "UNERWARTET GRÜN")
        return 0 if bad else 1
    print("GRÜN" if not bad else f"ROT ({bad})")
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
