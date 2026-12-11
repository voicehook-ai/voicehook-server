"""E2E (headless Chromium): Inhabers 12 Styles als eingebaute Kacheln, Namen englisch und klein.

Produktentscheidung 08.10. (Handy, angemeldet): beim Wischen über den Ring fehlten Styles, und einer hieß
noch "Mein Style". Ursache: #175 hat Geräten einmalig die erste Vorbelegung (7 Styles, der aktive
hieß "Mein Style") unter "Meine Styles" gespeichert und den Marker vh-my-seed-v1 gesetzt; die
neue Vorbelegung aus #178 (12 Styles) kam deshalb nie auf sein Gerät. Neu: die 12 Styles aus
web/default-styles.js sind eingebaute Kacheln im Abschnitt "styles" (für alle, ohne Plätze in
"my styles"), keine Vorbelegung mehr unter "my styles", Style-Namen und Überschriften der
Style-Auswahl englisch und klein (auch auf Deutsch), automatisch vergebene Namen
"Mein Style N"/"My style N" heißen einmalig "my style N", selbst vergebene bleiben.

Handy 390x844 (iPhone) und 320x568 (Android) mit echten Touch-Wischern über CDP, Desktop 1280x800
mit Pfeiltasten; deutsche Oberfläche:
  fresh     Gast und angemeldet: Abschnitt "styles" = 20 Grund-Styles (Planeten venus..pluto am
            Stück) + 12 aus default-styles.js in Dateireihenfolge; "my styles" leer, nichts in
            vh-my-styles-v1 geschrieben; Überschriften "styles"/"my styles"; alle Kacheln per
            Wischen/Pfeiltaste in Panel-Reihenfolge erreichbar ("name · i/n", klein).
  stale     Gerät mit der Vorbelegung aus #175 (Fixture default-styles-v1.json, aktiver Look
            my-muqkz6owo9): 12 eingebaute zusätzlich sichtbar und erreichbar; gespeicherte Styles
            unverändert bis auf "Mein Style" -> "my style"; kein "mein style" beim Wischen.
  own       eigene Styles mit eigenem Namen ("Zahnrad Blau", "eye", "fire") bleiben unverändert,
            "Mein Style 3" -> "my style 3", "My style 4" -> "my style 4", sonst nichts geschrieben;
            nach Reload gleich.
  click     eingebaute Kachel "67" (eigene Palette) und "fire" (auf Grund-Palette fire): Regler,
            Palette und Style-Zoom wie in default-styles.js, Akku-Stufe/HD/Partikelzahl unberührt,
            Kachel markiert, nach Reload weiter dieselbe Kachel markiert (nicht die Grund-Kachel).
Dazu Namensanzeige und Kachelnamen im Bildschirm (Bounding-Box), 0 Console-Errors (404 /api aus).

Lauf: python3 tests/e2e/builtin_default_styles.py      (Exit 0 = grün)
      VH_WEB=/pfad/zu/main/web VH_EXPECT=main python3 tests/e2e/builtin_default_styles.py
      (Positivkontrolle: main ist rot; Exit 0 heißt "wie erwartet rot")
Screenshots: VH_SHOTS=/verzeichnis (optional).
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import delta_button as base  # noqa: E402  (Server, /api-Mocks)
import ring_swipe as rs  # noqa: E402  (Touch über CDP, Handy-Kontexte)
from playwright.sync_api import sync_playwright  # noqa: E402

EXPECT_MAIN = os.environ.get("VH_EXPECT") == "main"
SHOTS = os.environ.get("VH_SHOTS")
HERE = Path(__file__).resolve().parent
V1 = json.loads((HERE / "fixtures/default-styles-v1.json").read_text())
DEF = json.loads(
    (Path(__file__).resolve().parents[2] / "web/default-styles.js").read_text().split("window.VH_DEFAULT_STYLES = ", 1)[1].strip().rstrip(";")
)
DEF_NAMES = [it["name"] for it in DEF["items"]]
# Inhabers fire/earth ersetzen die Grund-Kacheln an deren Platz (Produktentscheidung 08.10., "replaces")
REPLACES = {it["replaces"]: it for it in DEF["items"] if it.get("replaces")}
APPENDED = [it["name"] for it in DEF["items"] if not it.get("replaces")]
EARTH = REPLACES["earth"]
BASE_NAMES = ["delta", "fire", "water", "deepsea", "air", "forest", "zebra", "giraffe", "leopard", "tiger",
              "venus", "earth", "mars", "jupiter", "saturn", "neptune", "pluto", "flora", "frost", "ocean"]
PLANETS = ["venus", "earth", "mars", "jupiter", "saturn", "neptune", "pluto"]

PANEL_JS = """() => {
  const vis = (b) => !b.hidden;
  const name = (b) => { const e = b.querySelector('.vh-dp-sw-name'); const tt = getComputedStyle(e).textTransform;
    return tt === 'lowercase' ? e.textContent.toLowerCase() : tt === 'uppercase' ? e.textContent.toUpperCase() : e.textContent; };
  const hd = (sel) => { const e = document.querySelector(sel); if (!e) return null; const tt = getComputedStyle(e).textTransform;
    const t = e.textContent.trim(); return tt === 'lowercase' ? t.toLowerCase() : tt === 'uppercase' ? t.toUpperCase() : t; };
  const grid = document.querySelector('#vh-design-panel .vh-dp-styles:not(.vh-dp-mine)');
  return {
    builtin: [...grid.querySelectorAll('.vh-dp-sw')].filter(vis).map(b => ({ name: name(b), pal: b.dataset.pal, def: b.dataset.def || null })),
    mine: [...document.querySelectorAll('#vh-dp-my .vh-dp-sw')].filter(vis).map(b => name(b)),
    headStyles: hd('#vh-design-panel .vh-dp-sec[data-i18n="dp.styles"]'),
    headMy: hd('#vh-design-panel [data-i18n="dp.my"]'),
    raw: localStorage.getItem('vh-my-styles-v1'),
    on: [...document.querySelectorAll('#vh-design-panel .vh-dp-sw.on')].map(b => ({ name: b.title, def: b.dataset.def || null, my: b.dataset.my || null })),
    st: window.vhStyleState(),
    akku: localStorage.getItem('vh-akku-v1'),
    auto: (localStorage.getItem('vh-music-state-v3') || '').includes('"auto":1'),
    vals: Object.fromEntries(['size', 'brightness', 'fx-intensity', 'ring-fx', 'sat-amount', 'cluster', 'particle-count']
      .map(i => [i, document.getElementById(i).value])),
  };
}"""

BOX_JS = """(sel) => [...document.querySelectorAll(sel)].map(e => e.getBoundingClientRect()).filter(r => r.width > 0)
  .map(r => ({ l: r.left, r: r.right, t: r.top, b: r.bottom, w: innerWidth, h: innerHeight }))"""

HANDYS = [("390", rs.phone(390, 844, rs.IPHONE)), ("320", rs.phone(320, 568, rs.ANDROID))]
DESKTOP = ("1280", {"viewport": {"width": 1280, "height": 800}})


def _item(id_: str, name: str, pal: str = "fire") -> dict:
    return {"id": id_, "name": name, "t": 1791300000000, "pal": pal, "palette": None, "zoom": None,
            "vals": {"size": "0.12", "brightness": "1", "fx-intensity": "1", "ring-fx": "1", "sat-amount": "0.05"}, "img": ""}


MINE_EARTH = {"id": "ownearth1", "name": "meine erde", "t": 1791300000000, "pal": "earth", "palette": None, "zoom": None,
              "vals": {"size": "0.1", "brightness": "1", "fx-intensity": "1", "ring-fx": "1", "sat-amount": "0.05", "cluster": "0.5"},
              "img": ""}
OWN = [_item("own1abc", "Zahnrad Blau"), _item("own2abc", "Mein Style 3", "earth"), _item("own3abc", "eye", "air"),
       _item("own4abc", "My style 4", "zebra"), _item("own5abc", "fire")]


def _ctx(browser, args: dict, ls: dict | None, logged_in: bool = True):
    ctx = browser.new_context(locale="de-DE", permissions=["microphone"], **args)
    base._route(ctx, {"logged_in": logged_in})
    js = "try { localStorage.setItem('vh-seen-v1', '1'); localStorage.setItem('vh-swipe-hint-v1', '1');"
    if ls:
        # nur beim ersten Laden setzen (der Reload prüft, dass es so bleibt)
        js += "if (!sessionStorage.getItem('vh-t-init')) { sessionStorage.setItem('vh-t-init', '1');"
        for k, v in ls.items():
            js += f"localStorage.setItem({json.dumps(k)}, {json.dumps(v)});"
        js += "}"
    js += "} catch (_) {}"
    ctx.add_init_script(js)
    page = ctx.new_page()
    errs: list[str] = []
    page.on("console", lambda m: errs.append(m.text) if m.type == "error" and "404" not in m.text else None)
    page.on("pageerror", lambda e: errs.append(str(e)))
    return ctx, page, errs


def _shot(page, name: str) -> None:
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(SHOTS) / f"{name}.png"))


def _open_panel(page, scroll: str | None = None) -> None:
    page.evaluate("() => { const p = document.getElementById('vh-design-panel'); if (p.hidden) document.getElementById('btn-vh-design').click(); }")
    time.sleep(0.5)
    if scroll:
        page.evaluate("(s) => { const e = document.querySelector(s); if (e) e.scrollIntoView({ block: 'start' }); }", scroll)
        time.sleep(0.3)


def _cycle(ctx, page, desktop: bool) -> list[str]:
    """Wechselt n+1 mal zum nächsten Style (Touch-Wischen bzw. Pfeiltaste) und sammelt die Rückmeldungen."""
    t = None if desktop else rs.Touch(ctx, page)
    ring = None if desktop else page.evaluate(rs.RING_JS)
    labels: list[str] = []
    n = None
    for _ in range(90):
        if desktop:
            page.keyboard.press("ArrowRight")
            time.sleep(0.12)
        else:
            t.swipe(ring["x"], ring["y"], -120, 4)
            time.sleep(0.05)
        s = page.evaluate(rs.STATE_JS)
        labels.append(s["name"])
        if len(labels) == 1:
            for r in page.evaluate(BOX_JS, "#vh-swipe-name"):
                assert r["l"] >= 0 and r["r"] <= r["w"] and r["t"] >= 0 and r["b"] <= r["h"], f"Namensanzeige ragt raus {r}"
        if n is None:
            n = int(s["name"].rsplit("/", 1)[1])
        if len(labels) > n:
            break
    return labels


def _check_cycle(order: list[str], labels: list[str]) -> list[str]:
    f: list[str] = []
    n = len(order)
    got = [lb.split(" · ")[0] for lb in labels]
    idx = [int(lb.rsplit(" · ", 1)[1].split("/")[0]) for lb in labels]
    if any(lb != lb.lower() for lb in labels):
        f.append(f"Rückmeldung nicht klein: {labels}")
    if any(not lb.endswith(f"/{n}") for lb in labels):
        f.append(f"Zähler passt nicht zu {n} Kacheln: {labels[:3]}")
    missing = [x for x in order if x.lower() not in set(got)]
    if missing:
        f.append(f"nicht erreicht: {missing}")
    if any(b != a % n + 1 for a, b in zip(idx, idx[1:], strict=False)):
        f.append(f"Reihenfolge springt: {idx}")
    wrong = [(i, lb) for i, lb in zip(idx, got, strict=True) if 0 < i <= n and order[i - 1].lower() != lb]
    if wrong:
        f.append(f"Rückmeldung passt nicht zur Kachel: {wrong[:4]}")
    if any("mein style" in g for g in got):
        f.append("'mein style' beim Wischen")
    return f


def _vals_like(o: dict, it: dict, what: str, f: list[str], skip: tuple = ()) -> None:
    # skip: nach Reload kommen Satelliten nicht aus dem State (loadState, UI-Paket 6), wie bei jedem Style
    diff = {k: (o["vals"].get(k), v) for k, v in it["vals"].items()
            if k in o["vals"] and k not in skip and abs(float(o["vals"][k]) - float(v)) > 1e-6}
    if diff:
        f.append(f"{what}: Regler {diff}")


def _common(o: dict, f: list[str]) -> None:
    names = [x["name"] for x in o["builtin"]]
    if names != BASE_NAMES + APPENDED:
        f.append(f"Abschnitt styles: {names}")
    if len(set(names)) != len(names):
        f.append(f"doppelte Kacheln: {[n for n in names if names.count(n) > 1]}")
    for pal, it in REPLACES.items():
        t = [x for x in o["builtin"] if x["name"] == pal]
        if not t or t[0]["def"] != it["id"]:
            f.append(f"Kachel {pal} ist nicht Inhabers Version: {t}")
    pi = [names.index(p) for p in PLANETS if p in names]
    if pi != list(range(pi[0], pi[0] + len(PLANETS))) if pi else True:
        f.append(f"Planeten nicht am Stück: {pi}")
    if o["headStyles"] != "styles" or o["headMy"] != "my styles":
        f.append(f"Überschriften {o['headStyles']!r} / {o['headMy']!r}")
    bad = [x for x in names + o["mine"] if x != x.lower()]
    if bad:
        f.append(f"Kachelnamen nicht klein: {bad}")


def run(browser, srv: str, vw: str, args: dict, case: str, ls: dict | None, logged_in: bool = True) -> list[str]:
    f: list[str] = []
    desktop = vw == "1280"
    ctx, page, errs = _ctx(browser, args, ls, logged_in)
    rs._load(page, srv + "/")
    o = page.evaluate(PANEL_JS)
    _common(o, f)
    if case == "fresh":   # Start-Look = Inhabers earth, automatisch (nächster Aufruf wieder earth)
        if o["on"] != [{"name": "earth", "def": EARTH["id"], "my": None}] or o["st"]["palette"] != "earth":
            f.append(f"Start: markiert {o['on']}, Palette {o['st']['palette']}")
        if abs((o["st"]["myZoom"] or 0) - EARTH["zoom"]) > 1e-6 or not o["auto"]:
            f.append(f"Start: Style-Zoom {o['st']['myZoom']} (erwartet {EARTH['zoom']}), auto={o['auto']}")
        _vals_like(o, EARTH, "Start", f)
        _shot(page, f"start-{vw}-{'in' if logged_in else 'gast'}")
    if case in ("oldearth", "oldfire"):   # alte Wahl der Grund-Kachel -> Inhabers Version, markiert
        it = REPLACES[case[3:]]
        for k in range(2):
            if o["on"] != [{"name": it["name"], "def": it["id"], "my": None}] or o["st"]["palette"] != it["pal"]:
                f.append(f"alte Wahl ({k}): markiert {o['on']}, Palette {o['st']['palette']}")
            _vals_like(o, it, f"alte Wahl ({k})", f, skip=("sat-amount",) if k else ())
            if o["raw"] is not None:
                f.append("vh-my-styles-v1 geschrieben")
            if k == 0:
                rs._load(page, srv + "/")
                o = page.evaluate(PANEL_JS)
    if case == "oldmine":   # eigener Style auf earth war gewählt: der bleibt markiert und unverändert
        if o["on"] != [{"name": "meine erde", "def": None, "my": "ownearth1"}]:
            f.append(f"eigener earth-Style: markiert {o['on']}")
        if json.loads(o["raw"]) != {"v": 1, "items": [MINE_EARTH]}:
            f.append("eigener earth-Style verändert")
        if abs(float(o["vals"]["size"]) - 0.1) > 1e-6:
            f.append(f"eigener earth-Style: Regler überschrieben {o['vals']}")
    if case in ("fresh", "stale", "own"):
        order = [x["name"] for x in o["builtin"]] + o["mine"]
        f += _check_cycle(order, _cycle(ctx, page, desktop))
    raw = json.loads(o["raw"]) if o["raw"] else None
    if case == "fresh":
        if raw is not None:
            f.append(f"vh-my-styles-v1 geschrieben: {[i['name'] for i in raw['items']]}")
        if o["mine"]:
            f.append(f"my styles nicht leer: {o['mine']}")
    elif case == "stale":
        want = [dict(i, name="my style") if i["name"] == "Mein Style" else i for i in V1["items"]]
        if raw != {"v": 1, "items": want}:
            f.append(f"Vorbelegung verändert: {[i['name'] for i in (raw or {}).get('items', [])]}")
    elif case == "own":
        ren = {"Mein Style 3": "my style 3", "My style 4": "my style 4"}
        want = [dict(i, name=ren.get(i["name"], i["name"])) for i in OWN]
        if raw != {"v": 1, "items": want}:
            f.append(f"eigene Styles verändert: {[i['name'] for i in (raw or {}).get('items', [])]}")
    elif case == "click":
        _open_panel(page)
        a0 = o["akku"]
        for name in ("67", "fire"):
            it = next(i for i in DEF["items"] if i["name"] == name)
            page.evaluate("(id) => document.querySelector('#vh-design-panel .vh-dp-sw[data-def=\"' + id + '\"]').click()", it["id"])
            time.sleep(0.4)
            c = page.evaluate(PANEL_JS)
            want_pal = "def-" + it["id"] if it["palette"] else it["pal"]
            if c["st"]["palette"] != want_pal:
                f.append(f"{name}: Palette {c['st']['palette']}, erwartet {want_pal}")
            if c["on"] != [{"name": name, "def": it["id"], "my": None}]:
                f.append(f"{name}: markiert {c['on']}")
            if it.get("zoom") and abs((c["st"]["myZoom"] or 0) - it["zoom"]) > 1e-6:
                f.append(f"{name}: Style-Zoom {c['st']['myZoom']}, erwartet {it['zoom']}")
            vals = page.evaluate("(ids) => Object.fromEntries(ids.map(i => [i, document.getElementById(i).value]))", list(it["vals"]))
            diff = {k: (vals[k], v) for k, v in it["vals"].items() if abs(float(vals[k]) - float(v)) > 1e-6}
            if diff:
                f.append(f"{name}: Regler {diff}")
            if c["akku"] != a0:
                f.append(f"{name}: Akku-Stufe geändert {a0} -> {c['akku']}")
            _shot(page, f"click-{name}-{vw}")
            rs._load(page, srv + "/")
            c2 = page.evaluate(PANEL_JS)
            if c2["on"] != [{"name": name, "def": it["id"], "my": None}]:
                f.append(f"{name}: nach Reload markiert {c2['on']}")
            _open_panel(page)
    # Bounding-Box der Kachelnamen + Screenshots
    _open_panel(page, "#vh-design-panel .vh-dp-sw[data-def]" if case != "stale" else "#vh-dp-my")
    _shot(page, f"{case}-{vw}-{'in' if logged_in else 'gast'}")
    for r in page.evaluate(BOX_JS, "#vh-design-panel .vh-dp-sw-name"):
        if r["l"] < 0 or r["r"] > r["w"]:
            f.append(f"Kachelname außerhalb {r}")
            break
    if case in ("own", "stale"):
        rs._load(page, srv + "/")
        if page.evaluate("() => localStorage.getItem('vh-my-styles-v1')") != json.dumps(raw, separators=(",", ":")) and \
                json.loads(page.evaluate("() => localStorage.getItem('vh-my-styles-v1')")) != raw:
            f.append("nach Reload verändert")
    if errs:
        f.append(f"Console {errs[:3]}")
    ctx.close()
    return [f"{case}-{vw}{'' if logged_in else '-gast'}: {x}" for x in f]


def main() -> int:
    srv_obj, srv = base._serve()
    fails: list[str] = []
    stale = {"vh-my-styles-v1": json.dumps({"v": 1, "items": V1["items"]}), "vh-my-seed-v1": "1",
             "vh-music-state-v3": json.dumps(V1["state"])}
    own = {"vh-my-styles-v1": json.dumps({"v": 1, "items": OWN}), "vh-my-seed-v1": "1"}
    old_state = {"fx": "1", "ring": "1", "sat": "0.05", "hue": "0", "bright": "1", "size": "0.1", "cl": "0.5",
                 "pc": "0.2", "zv": 2, "pcv": 1}
    marks = {"vh-look-v1": "8", "vh-phone-look-v1": "1"}   # sonst setzen die Look-Migrationen den State zurück
    oldearth = {**marks, "vh-music-state-v3": json.dumps(dict(old_state, palette="earth"))}
    oldfire = {**marks, "vh-music-state-v3": json.dumps(dict(old_state, palette="fire"))}
    oldmine = {**marks, "vh-music-state-v3": json.dumps(dict(old_state, palette="earth")),
               "vh-my-styles-v1": json.dumps({"v": 1, "items": [MINE_EARTH]})}
    with sync_playwright() as p:
        for vw, args in HANDYS + [DESKTOP]:
            br = p.chromium.launch(args=rs.GL_ARGS)   # je Viewport frisch (Swiftshader-Speicher)
            plan = [("fresh", None, False), ("fresh", None, True), ("stale", stale, True), ("own", own, True)]
            if vw != "320":
                plan += [("click", None, True), ("oldearth", oldearth, True), ("oldfire", oldfire, True), ("oldmine", oldmine, True)]
            for case, ls, li in plan:
                try:
                    r = run(br, srv, vw, args, case, ls, li)
                except Exception as e:  # noqa: BLE001
                    r = [f"{case}-{vw}: {type(e).__name__}: {e}"]
                print(f"{case}-{vw}{'' if li else '-gast'}: {'ok' if not r else 'ROT'}")
                fails += r
            br.close()
    srv_obj.shutdown()
    for x in fails:
        print("FAIL", x)
    if EXPECT_MAIN:
        print("main wie erwartet rot" if fails else "main NICHT rot (Positivkontrolle fehlgeschlagen)")
        return 0 if fails else 1
    print("GRÜN" if not fails else f"ROT ({len(fails)})")
    return 0 if not fails else 1


if __name__ == "__main__":
    sys.exit(main())
