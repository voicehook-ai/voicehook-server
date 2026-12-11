"""E2E (headless Chromium, gemockter LiveKit-Raum wie per_session_sections_ui.py): Panelfarben nur
aus dem Stil, Aktivität nach letzter Zeile, nichts springt unter dem Zeiger (Produktentscheidung 19.10.2026:
"jetzt ist alles total bunt"; "Buttons dürfen nie unter dem Cursor wandern").

Ablauf (1280x900; Stile earth und fire, je dunkel und hell; alle drei Panels offen)
  colors    jeder Sektionskopf und jeder Helfer-Rahmen in Status, Aktivität, Entscheidungen hat den
            Farbton des Akzents des Stils (--vh-pan-acc; Produktentscheidung 19.10. abends: nie die Chip-Farbe;
            Abstufungen nur zur Textfarbe hin, kein eigener Ton je Absender), auch für einen zweiten Agenten; Empfehlung, Auswahl, Zähler und Titel in
            --vh-pan-acc (Akzent des Stils, hell abgedunkelt); keine der alten festen Farben
  style     Stilwechsel ändert die Kopf-Farben mit (earth != fire)
  sort      Aktivität: Sektionen nach letzter Zeile, neueste oben
  hold      Zeiger über Aktivität: neue Zeile sortiert nicht um, auch nach 6 s nicht; 2 s nach dem
            Verlassen sortiert sie; danach höchstens alle 5 s
  dec-hold  Zeiger über Entscheidungen: letzte offene Fragen werden entschieden, Sektionen und Panel
            bleiben stehen; 2 s nach dem Verlassen blendet sich das Panel aus
  console   0 Console-Errors
Lauf: uv run --with playwright python tests/e2e/panel_theme_sort_ui.py [shot_dir]  (Exit 0 = grün)
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))

from operator_alive_ui import _route, _serve, _start_call  # noqa: E402
from per_session_sections_ui import HELPERS, OP, SECS_JS, _data, _dec, _k  # noqa: E402

OP2 = "codex-vmbox-a1b2"   # anderer Rechner als devbox (sonst entfällt "· devbox" zu Recht)

# Farbton (HSL, Grad) einer berechneten Farbe; rgb(...) oder color(srgb ...) aus color-mix
HUE_JS = """() => {
  const parse = (c) => { const m = /color\\(srgb ([\\d.e-]+) ([\\d.e-]+) ([\\d.e-]+)/.exec(c);
    if (m) return [+m[1] * 255, +m[2] * 255, +m[3] * 255];
    const r = /rgba?\\(([\\d.]+),\\s*([\\d.]+),\\s*([\\d.]+)/.exec(c); return r ? [+r[1], +r[2], +r[3]] : null; };
  const hue = (c) => { const v = parse(c); if (!v) return null; const [r, g, b] = v.map(x => x / 255);
    const mx = Math.max(r, g, b), mn = Math.min(r, g, b), d = mx - mn; if (d < 0.02) return null;
    let h = mx === r ? ((g - b) / d) % 6 : mx === g ? (b - r) / d + 2 : (r - g) / d + 4; h *= 60; return h < 0 ? h + 360 : h; };
  const probe = (v) => { const e = document.createElement('div'); e.style.color = 'var(' + v + ')'; document.body.appendChild(e);
    const c = getComputedStyle(e).color; e.remove(); return c; };
  const heads = [], borders = [];
  ['vh-opp-board', 'vh-opp-log', 'vh-opp-dec'].forEach(pid => document.querySelectorAll('#' + pid + ' .vh-opp-sec').forEach(s => {
    const w = s.querySelector('.vh-opp-who'); heads.push({ pid, t: w.textContent.slice(0, 20), c: getComputedStyle(w).color, h: hue(getComputedStyle(w).color) });
    if (s.classList.contains('vh-grp')) { const c = getComputedStyle(s).borderLeftColor; borders.push({ pid, c, h: hue(c) }); } }));
  const rec = document.querySelector('#vh-opp-dec .vh-dec-rec'), recOpt = rec && rec.closest('.vh-dec-opt');
  const badge = document.querySelector('#btn-vh-dec .vh-dec-n'), ttl = document.querySelector('#vh-opp-dec .vh-opp-ttl');
  return { senior: hue(probe('--vh-senior-ink')), seniorC: probe('--vh-senior-ink'), acc: probe('--vh-pan-acc'), heads, borders,
           rec: rec ? getComputedStyle(rec).color : null, recBorder: recOpt ? hue(getComputedStyle(recOpt).borderTopColor) : null,
           badge: badge ? getComputedStyle(badge).backgroundColor : null, ttl: ttl ? getComputedStyle(ttl).color : null,
           accH: hue(probe('--vh-pan-acc')) };
}"""
OLD_HEX = ("rgb(109, 201, 217)", "rgb(31, 127, 144)")   # frühere feste Teal-Werte in decisions.css


def _names(page, pid: str) -> list[str]:
    return [s["name"].lstrip("▾▸") for s in page.evaluate(SECS_JS, pid)]


def _hdiff(a: float | None, b: float | None) -> float:
    if a is None or b is None:
        return 999.0
    d = abs(a - b) % 360
    return min(d, 360 - d)


def _feed(page) -> list[str]:
    page.evaluate(f"() => window.lkRoom._opJoin('{OP}', 'Claude Code')")
    page.evaluate(f"() => window.lkRoom._opJoin('{OP2}', 'Codex')")
    _data(page, "operator.alive", {"alive": True, "idle_s": 1})
    _data(page, "operator.status", {"doing": "Koordiniert die Helfer", "open": ["PR 460 reviewen"], "done": ["Relay live"]})
    _data(page, "operator.status", {"doing": "Lint-Fix", "open": [], "done": []}, sender=OP2)
    for i, hname in enumerate(HELPERS):
        _data(page, "operator.status", {"sub": _k(hname), "doing": f"{hname}: Schritt {i + 1}", "open": ["Tests"], "done": []})
    lines: list[str] = []
    for i in range(12):
        t = f"Bash: Tests Lauf {i}" if i % 4 == 0 else f"relay: Helfer {_k(HELPERS[i % 3])}: Arbeitsschritt {i}"
        lines.append(f"10:00:{i:02d} {t}")
        _data(page, "operator.activity", {"lines": lines[-15:], "op": OP})
        page.wait_for_timeout(5)
    _data(page, "operator.activity", {"lines": ["10:00:20 Edit: lint.py"], "op": OP2}, sender=OP2)
    _dec(page, {"id": "d1", "n": 1, "op": OP, "agent": "Claude Code", "q": "Heute noch deployen?",
                "options": [], "state": "open", "created": time.time() - 90})
    _dec(page, {"id": "d2", "n": 2, "op": OP, "agent": "Claude Code", "sender": _k("Ring-Lab"),
                "q": "Ring-PR mergen?", "options": ["Ja, jetzt", "Nach Review"], "rec": 1,
                "state": "open", "created": time.time() - 30})
    return lines


def run(shot_dir: str | None) -> int:
    srv, base = _serve()
    rows: list[tuple[str, bool, str]] = []
    heads_by_style: dict[str, str] = {}

    def ck(name: str, ok: bool, detail: str = "") -> None:
        rows.append((name, bool(ok), detail[:500]))

    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        for style, theme in (("earth", "dark"), ("fire", "dark"), ("earth", "light"), ("fire", "light")):
            tag = f"{style}-{theme}"
            ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": 1280, "height": 900})
            ctx.add_init_script(f"try {{ localStorage.setItem('vh-mode-v1', 'speech'); localStorage.setItem('vh-theme-v1', '{theme}'); }} catch (_) {{}}")
            page = ctx.new_page()
            errors: list[str] = []
            page.on("console", lambda m, errors=errors: errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e, errors=errors: errors.append(str(e)))
            _route(page)
            page.route("**/api/version", lambda r: r.fulfill(status=200, content_type="application/json",
                                                             body=json.dumps({"server_commit": "e2e"})))
            try:
                _start_call(page, base)
                page.evaluate(f"() => {{ const t = document.querySelector('#vh-design-panel .vh-dp-sw[data-pal=\"{style}\"]'); if (t) t.click(); }}")
                page.wait_for_timeout(300)
                lines = _feed(page)
                for which in ("board", "log", "dec"):
                    page.evaluate(f"() => window.vhOppSet('{which}', true)")
                page.mouse.move(200, 30)
                page.wait_for_timeout(1300)
                c = page.evaluate(HUE_JS)
                bad = [h for h in c["heads"] if _hdiff(h["h"], c["accH"]) > 4]
                ck(f"{tag} heads in style hue", len(c["heads"]) == 12 and not bad, json.dumps({"acc": c["acc"], "bad": bad}, ensure_ascii=False))
                badb = [b for b in c["borders"] if _hdiff(b["h"], c["accH"]) > 4]
                ck(f"{tag} helper borders in style hue", len(c["borders"]) == 7 and not badb, json.dumps(badb))
                ck(f"{tag} heads differ subtly", len({h["c"] for h in c["heads"]}) >= 3, json.dumps(sorted({h["c"] for h in c["heads"]})))
                ck(f"{tag} dec accent", c["rec"] == c["acc"] and c["badge"] == c["acc"] and c["ttl"] == c["acc"]
                   and _hdiff(c["recBorder"], c["accH"]) <= 4 and not any(x in (c["rec"], c["badge"]) for x in OLD_HEX),
                   json.dumps({k: c[k] for k in ("acc", "rec", "badge", "ttl", "recBorder", "accH")}))
                heads_by_style.setdefault(theme, "")
                heads_by_style[theme] += f"|{style}:{c['acc']}"
                if shot_dir:
                    page.screenshot(path=str(Path(shot_dir) / f"theme-{tag}.png"))
                if tag == "earth-dark":
                    exp = ["Codex", "Docs · devbox", "Ring-Lab", "Produkt Review", "Claude Code"]
                    got = _names(page, "vh-opp-log")
                    ck("sort newest first", got == exp, json.dumps(got, ensure_ascii=False))
                    # hold: Zeiger über Aktivität, Ring-Lab bekommt eine neue Zeile
                    page.hover("#vh-opp-log .vh-opp-ttl")
                    lines.append(f"10:00:30 relay: Helfer {_k('Ring-Lab')}: frische Zeile")
                    _data(page, "operator.activity", {"lines": lines[-15:], "op": OP})
                    page.wait_for_timeout(6200)
                    got = _names(page, "vh-opp-log")
                    txt = page.evaluate(SECS_JS, "vh-opp-log")
                    ck("hold keeps order 6 s", got == exp and any("frische Zeile" in s["text"] for s in txt), json.dumps(got, ensure_ascii=False))
                    page.mouse.move(200, 30)
                    page.wait_for_timeout(1000)
                    got = _names(page, "vh-opp-log")
                    ck("hold grace 1 s", got == exp, json.dumps(got, ensure_ascii=False))
                    page.wait_for_timeout(1700)
                    got = _names(page, "vh-opp-log")
                    ck("resort after leave", got[0] == "Ring-Lab", json.dumps(got, ensure_ascii=False))
                    # Takt: neue Zeile des Agenten springt nicht sofort nach oben, nach <= 5 s schon
                    lines.append("10:00:31 Bash: Lauf frisch")
                    _data(page, "operator.activity", {"lines": lines[-15:], "op": OP})
                    page.wait_for_timeout(1200)
                    got1 = _names(page, "vh-opp-log")
                    page.wait_for_timeout(4600)
                    got2 = _names(page, "vh-opp-log")
                    ck("resort at most every 5 s", got1[0] == "Ring-Lab" and got2[0] == "Claude Code",
                       json.dumps([got1, got2], ensure_ascii=False))
                    # dec-hold: Zeiger über Entscheidungen; beide offenen Fragen werden entschieden (Sektion ohne
                    # offene Frage und Panel ohne offene Entscheidung blenden sich sonst aus, #467)
                    page.hover("#vh-opp-dec .vh-opp-ttl")
                    for it in ({"id": "d2", "n": 2, "sender": _k("Ring-Lab"), "q": "Ring-PR mergen?", "options": ["Ja, jetzt", "Nach Review"]},
                               {"id": "d1", "n": 1, "q": "Heute noch deployen?", "options": []}):
                        _dec(page, {"op": OP, "agent": "Claude Code", "rec": None, **it, "state": "decided", "verdict": "yes",
                                    "by": "Inhaber", "by_id": "host-x", "at": time.time(), "locked": True, "created": time.time() - 60})
                    page.wait_for_timeout(1500)
                    held = _names(page, "vh-opp-dec")
                    vis = page.evaluate("() => !document.getElementById('vh-opp-dec').hidden")
                    page.mouse.move(200, 30)
                    page.wait_for_timeout(1000)
                    vis1 = page.evaluate("() => !document.getElementById('vh-opp-dec').hidden")
                    page.wait_for_timeout(1800)
                    gone = page.evaluate("() => document.getElementById('vh-opp-dec').hidden")
                    ck("dec stays while hovered", held == ["Claude Code", "Ring-Lab"] and vis and vis1 and gone,
                       json.dumps([held, vis, vis1, gone], ensure_ascii=False))
                hs = page.evaluate("() => Math.max(document.documentElement.scrollWidth, document.body.scrollWidth) - window.innerWidth")
                ck(f"{tag} no h-scroll", hs <= 0, str(hs))
                ck(f"{tag} console", not errors, str(errors[:5]))
            except Exception as e:  # noqa: BLE001
                if shot_dir:
                    page.screenshot(path=str(Path(shot_dir) / f"FAIL-{tag}.png"))
                ck(f"{tag} run", False, f"{e} | console={errors[:3]}")
            finally:
                ctx.close()
        browser.close()
    srv.shutdown()
    for theme, v in heads_by_style.items():
        cs = [x.split(":", 1)[1] for x in v.strip("|").split("|")]
        ck(f"style changes heads ({theme})", len(cs) == 2 and cs[0] != cs[1], v)
    for name, good, detail in rows:
        print(f"{'PASS' if good else 'FAIL'} {name}: {detail}")
    return 0 if rows and all(r[1] for r in rows) else 1


if __name__ == "__main__":
    d = sys.argv[1] if len(sys.argv) > 1 else None
    if d:
        Path(d).mkdir(parents=True, exist_ok=True)
    sys.exit(run(d))
