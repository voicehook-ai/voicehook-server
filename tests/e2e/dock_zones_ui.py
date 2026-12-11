"""E2E Andock-Zonen am Desktop (Produktentscheidung 10.10.2026, web/dock.js).

Echter lokaler livekit-server + livekit-client im Browser (Harness wie status_log_ui.py), zwei
Operatoren (Claude, DeepSeek) mit Board und Log, der Worker-Ersatz schickt eine lange
Mitschrift. Je Viewport 1024 x 768, 1280 x 800, 1440 x 900, 1920 x 1080:

  standard  Board und Log offen -> beide "rechts oben" (heutiger Platz), Mitschrift "Mitte unten";
            Entscheidungen (#270, echtes #vh-opp-dec) -> "rechts unten" (Standard)
  zonen     Zonen-Knöpfe im Panel-Kopf: jede angebotene Zone einmal belegt (aria-pressed);
            nicht passende Zonen sind deaktiviert (Zone "unten" nur mit Mindestmaß)
  stapeln   zwei Panels in einer Zone: rechts/links untereinander, unten nebeneinander; passt
            das zweite nicht, weicht das alte in seine Standardzone
  ziehen    Kopf ziehen blendet die erlaubten Zonen ein, Loslassen rastet ein; Escape bricht ab
  mitschrift  Griff links in der Chip-Zeile: Zonen-Menü, Mitschrift dockt links bzw. rechts an,
            ihr Platz unten wird frei (Zone "unten" wächst); lange Mitschrift, nach jedem
            Zonenwechsel steht die neueste Nachricht wie #266 (unten, sonst Oberkante oben);
            per Ziehen zurück nach "Mitte unten" und wieder an den Rand
  sprache   delta.ui (Panels per Sprache, #258) öffnet das Board in seiner gedockten Zone
  reload    Zonen bleiben (localStorage vh-dock-v1)
  gate      Gate-Pill und Hinweis (#246: unter der Ring-Box, Fallback über dem Dock) zählen als
            Hindernis: Zone "unten" beginnt darunter, kein Panel überlappt sie
  resize    groß -> 1024 x 768 -> 800 x 600: weggefallene Zonen fallen auf den Standard (bzw. die
            nächste freie Zone) zurück, ohne Platz klappt ein Panel zu seinem Knopf zusammen (Punkt
            am Knopf), gemerkte Wahl bleibt; zurück auf groß -> wieder die gemerkte Zone
Bei jedem Schritt Bounding-Boxen: Panels gegeneinander und gegen Ring-Box (vhRingScreen),
Bottom-Controls (Leiste, Tagline, Footer), Plus-Pill, show-Pill (#vh-cards-pv, falls da),
Mitschrift (solange unten) und Kopfzeile = 0 px; gedockte Mitschrift ebenso. 0 Console-Errors.

Lauf: python3 tests/e2e/dock_zones_ui.py [shot_dir]   (Exit 0 = grün)
Env wie multi_operator_ui.py (LIVEKIT_SERVER_BIN).
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "apps"))
import multi_operator_ui as mo  # noqa: E402
import status_log_ui as sl  # noqa: E402

LINES = ["Kannst du kurz sagen, wo der Login gerade hängt?", "Ich frage Claude, einen Moment.",
         "Der Token-Refresh läuft zweimal, ich baue gerade den Fix.", "Wie lange noch?",
         "Etwa zwei Minuten, die Tests laufen.", "Gut, sag Bescheid.", "Mach ich.",
         "Und DeepSeek, wie weit ist der Index?", "Der Index ist zur Hälfte neu aufgebaut.",
         "Danke euch.", "Gern.", "Noch etwas: bitte die Panels links andocken.",
         "Erledigt, das Statusboard steht jetzt links, die Aktivität rechts oben, die Mitschrift bleibt "
         "unten in der Mitte. Wenn du willst, schiebe ich auch die Mitschrift an den Rand, dann wird unten "
         "Platz frei für ein drittes Panel."]

HEAD_IDS = ["btn-info", "btn-vh-design", "btn-vh-lang", "btn-vh-account", "btn-theme", "label",
            "btn-vh-board", "btn-vh-log", "btn-vh-dec"]
GEO_JS = """(head) => { const vis = e => e && !e.hidden && getComputedStyle(e).display !== 'none' && getComputedStyle(e).visibility !== 'hidden';
  const R = e => { if (!vis(e)) return null; const b = e.getBoundingClientRect(); return b.width > 0 && b.height > 0 ? [b.left, b.top, b.right, b.bottom] : null; };
  const $ = id => document.getElementById(id);
  let ring = null; try { const x = window.vhRingScreen(); ring = [x.left, x.top, x.right, x.bottom]; } catch (_) {}
  const hb = Math.max(...head.map(id => (R($(id)) || [0, 0, 0, 0])[3]), (R($('vh-cards-pv')) || [0, 0, 0, 0])[3]);
  const wrap = $('vh-transcript-wrap');
  return { vw: innerWidth, vh: innerHeight,
    panels: [...document.querySelectorAll('.vh-opp-pan')].map(p => [p.id, R(p)]).filter(x => x[1]),
    wrap: R(wrap), wrapDocked: wrap.classList.contains('vh-dock-on'),
    obst: { ring, kopf: [0, 0, innerWidth, hb], leiste: R($('vh-bottom-bar')), tagline: R($('tagline')), footer: R($('vh-foot')),
            plus: R($('vh-pres-plus')), showpill: R($('vh-cards-pv')), gate: R($('vh-join-gate')), gatehint: R($('vh-join-gate-hint')) },
    info: window.vhDock ? window.vhDock.info() : null, state: window.vhDock ? window.vhDock.state() : null }; }"""
# Neueste Nachricht wie #266 (vhTrEndTop): unten anschlagen, außer sie passt nicht ganz, dann ihre
# Oberkante oben. "pinned" = scrollTop steht genau dort (2 px Toleranz).
TR_JS = """() => { const tr = document.getElementById('vh-transcript'); const rows = [...tr.querySelectorAll('.vh-tr-row:not(.system)')];
  const last = rows[rows.length - 1]; if (!last) return null; const a = tr.getBoundingClientRect(), b = last.getBoundingClientRect();
  const bottom = tr.scrollHeight - tr.clientHeight;
  const top = b.top - a.top - tr.clientTop + tr.scrollTop - (parseFloat(getComputedStyle(tr).paddingTop) || 0);
  const want = Math.max(0, Math.min(bottom, Math.floor(top)));
  return { rows: rows.length, top: Math.round(b.top - a.top), bottom: Math.round(b.bottom - a.bottom), ch: tr.clientHeight,
           st: Math.round(tr.scrollTop), want, pinned: Math.abs(tr.scrollTop - want) <= 2,
           visible: b.top >= a.top - 1 && b.top < a.bottom - 8 }; }"""


# Gate-Pill wie #246 (vhJoinGatePlace): Oberkante = Ring-Unterkante + 10 + 6 % der Ringhöhe, mittig;
# im laufenden Call gibt es sie nicht, daher ein Platzhalter mit dieser Lage (echte Pill, falls vorhanden).
GATE_JS = """() => { let g = document.getElementById('vh-join-gate'); if (g && !g.hidden) return false;
  const r = window.vhRingScreen(); g = document.createElement('div'); g.id = 'vh-join-gate'; g.dataset.stub = '1';
  const top = r.bottom + 10 + (r.bottom - r.top) * 0.06;
  g.style.cssText = `position:fixed;left:50%;transform:translateX(-50%);top:${Math.round(top)}px;width:220px;height:46px;z-index:35;border-radius:23px;background:rgba(109,201,217,.25)`;
  document.body.appendChild(g); return true; }"""


def _ov(a, b) -> float:
    if not a or not b:
        return 0.0
    return max(0.0, min(a[2], b[2]) - max(a[0], b[0])) * max(0.0, min(a[3], b[3]) - max(a[1], b[1]))


class T:
    def __init__(self, page, d, tag, peers):
        self.page, self.d, self.tag, self.peers, self.log = page, d, tag, peers, []

    def shot(self, name):
        if self.d:
            self.page.screenshot(path=os.path.join(self.d, f"{self.tag}-{name}.png"))

    def wait(self, js, t=6000, arg=None):
        self.page.wait_for_function(js, arg=arg, timeout=t)

    def info(self):
        return self.page.evaluate("() => window.vhDock.info()")

    def eff(self, k):
        return self.info()["eff"].get(k)

    def settle(self):
        time.sleep(0.35)

    def check(self, name):
        """0 px Überlappung: Panels untereinander und gegen alle Hindernisse; gedockte Mitschrift ebenso."""
        g = self.page.evaluate(GEO_JS, HEAD_IDS)
        bad, items = [], list(g["panels"])
        obst = dict(g["obst"])
        obst["bottom"] = [0, g["vh"], g["vw"], g["vh"] + 1]
        if g["wrapDocked"]:
            items.append(["mitschrift", g["wrap"]])
            obst.pop("plus")   # liegt in der Mitschrift selbst
        else:
            obst["mitschrift"] = g["wrap"]
        for nm, r in items:
            assert r[0] >= -0.5 and r[2] <= g["vw"] + 0.5 and r[1] >= -0.5 and r[3] <= g["vh"] + 0.5, (name, "außerhalb", nm, r)
            for on, o in obst.items():
                v = _ov(r, o)
                if v > 0:
                    bad.append((nm, on, round(v)))
        for i in range(len(items)):
            for j in range(i + 1, len(items)):
                v = _ov(items[i][1], items[j][1])
                if v > 0:
                    bad.append((items[i][0], items[j][0], round(v)))
        self.log.append((self.tag, name, [(n.replace("vh-opp-", ""), [round(x) for x in r]) for n, r in items],
                         g["info"]["eff"] if g["info"] else None, bad))
        assert not bad, (name, "Überlappung", bad, g)
        return g

    def zone_btn(self, k, z):
        return f"#vh-opp-{k} .vh-dock-b[data-z='{z}']"

    def place(self, k, z):
        self.page.click(self.zone_btn(k, z))
        self.wait("([k, z]) => window.vhDock.info().eff[k] === z", arg=[k, z])
        self.settle()


def _call(page, base, peers):
    sl._join(page, base)
    peers.run(peers.join_all())
    mo._wait(page, "() => !document.getElementById('btn-vh-board').hidden", 10000)
    peers.run(peers.send(mo.CLAUDE, "operator.status", sl.BOARD_C))
    peers.run(peers.send(mo.DEEPSEEK, "operator.status", sl.BOARD_D))
    # erster Status im Call öffnet das Statusboard einmal (Einblendung, Produktentscheidung 10.10.)
    mo._wait(page, "() => !document.getElementById('vh-opp-board').hidden")
    peers.run(peers.send(mo.CLAUDE, "operator.activity", {"lines": sl.LINES_C, "ts": time.time()}))
    for i, text in enumerate(LINES):
        role = ("user", "agent", "operator")[i % 3]
        extra = {"op": mo.CLAUDE, "speaker": "Claude"} if role == "operator" else {"speaker": "Delta"} if role == "agent" else {}
        peers.run(peers.send(mo.WORKER, "transcript", {"role": role, "text": text, **extra}))
    for n, (q, opts) in enumerate((("PR #263 mergen?", []), ("Welche Zone für das Board?", ["Links", "Rechts oben"]),
                                    ("Index heute Nacht neu aufbauen?", [])), start=1):
        item = {"id": f"d{n}", "n": n, "q": q, "options": opts, "state": "open", "op": mo.CLAUDE}
        peers.run(peers.send(mo.WORKER, "delta.decisions", {"op": "upsert", "item": item}))
    # neue offene Entscheidungen öffnen das Panel (Produktentscheidung 19.10., decision_autoshow.py); der Mensch schließt es
    mo._wait(page, "() => !document.getElementById('vh-opp-dec').hidden")
    page.click("#vh-opp-dec .vh-opp-x")
    mo._wait(page, "() => document.getElementById('vh-opp-dec').hidden")
    mo._wait(page, f"() => document.querySelectorAll('#vh-transcript .vh-tr-row:not(.system)').length >= {len(LINES)}")
    time.sleep(0.6)


def _drag(page, src_sel, to_xy, hold=None):
    b = page.locator(src_sel).bounding_box()
    page.mouse.move(b["x"] + min(14, b["width"] / 2), b["y"] + b["height"] / 2)
    page.mouse.down()
    page.mouse.move(to_xy[0], to_xy[1], steps=10)
    time.sleep(0.25)
    if hold:
        hold()
    page.mouse.up()
    time.sleep(0.4)


def _target_center(page, k, z):
    tg = page.evaluate("([k]) => window.vhDock.targets(k)", [k])
    t = next(x for x in tg if x["z"] == z)
    return t["l"] + t["w"] / 2, t["t"] + t["h"] / 2


def _desktop(page, base, peers, t: T, big: bool):
    _call(page, base, peers)
    page.click("#btn-vh-log")
    t.wait("() => !document.getElementById('vh-opp-board').hidden && !document.getElementById('vh-opp-log').hidden")
    page.click("#btn-vh-dec")
    t.wait("() => !document.getElementById('vh-opp-dec').hidden")
    t.settle()
    inf = t.info()
    col = inf["zones"]["tr"]["box"]
    assert inf["eff"].get("board") == "tr" and inf["eff"].get("log") == "tr" and inf["wrapZone"] == "mid", ("standard", inf)
    if col[3] - col[1] >= 2 * 150 + 8 + 10 + 150:   # Board + Log oben, Entscheidungen darunter passen
        assert inf["eff"].get("dec") == "br", ("standard Entscheidungen", inf)
    else:   # Spalte zu niedrig für drei: wer zuerst da war, bleibt; Entscheidungen (zuletzt) weicht aus, nie gequetscht
        assert inf["eff"].get("dec") in ("l", "b"), ("Entscheidungen weicht aus", inf)
    assert page.evaluate("() => document.querySelectorAll('#vh-opp-dec .vh-dock-b').length") == 4, "Zonen-Knöpfe im Entscheidungen-Kopf"
    t.check("standard")
    t.shot("1-standard")
    t.log.append((t.tag, "zonen", inf["zones"], inf["wrapZone"], f"wrapMinH={inf['wrapMinH']}"))

    # Entscheidungen per Knopf nach links und zurück, dann zu (die weiteren Schritte mit Board/Log)
    t.place("dec", "l")
    t.check("dec-links")
    # zurück nach rechts unten, falls dort Platz ist (sonst ist der Knopf aus: kein Verdrängen)
    if not page.evaluate("() => document.querySelector(\"#vh-opp-dec .vh-dock-b[data-z='br']\").disabled"):
        t.place("dec", "br")
    page.click("#vh-opp-dec .vh-opp-x")
    t.wait("() => document.getElementById('vh-opp-dec').hidden")
    # jede angebotene Zone einmal (Board), nicht passende sind deaktiviert
    page.click("#vh-opp-log .vh-opp-x")
    t.settle()
    offered = []
    for z in ("tr", "l", "br", "b"):
        dis = page.evaluate("(s) => document.querySelector(s).disabled", t.zone_btn("board", z))
        assert dis == (not t.info()["zones"][z]["ok"]), ("disabled passt nicht", z, dis, t.info()["zones"][z])
        if dis:
            continue
        t.place("board", z)
        pressed = page.evaluate("() => [...document.querySelectorAll('#vh-opp-board .vh-dock-b')].map(b => [b.dataset.z, b.getAttribute('aria-pressed')])")
        assert dict(pressed)[z] == "true" and sum(1 for _, p in pressed if p == "true") == 1, ("aria-pressed", pressed)
        t.check(f"zone-{z}")
        t.shot(f"2-zone-{z}")
        offered.append(z)
    assert "tr" in offered and "l" in offered, ("rechts oben/links müssen angeboten sein", offered)
    aria = page.evaluate("() => document.querySelector(\"#vh-opp-board .vh-dock-b[data-z='l']\").getAttribute('aria-label')")
    assert aria == "Andocken: Links", ("aria-label", aria)
    t.place("board", "tr")
    page.click("#btn-vh-log")
    t.wait("() => !document.getElementById('vh-opp-log').hidden")
    t.settle()

    # stapeln links: zwei Panels untereinander (oder Ausweichen, wenn nur eins passt)
    t.place("board", "l")
    t.place("log", "l")
    inf = t.info()
    lh = inf["zones"]["l"]["box"][3] - inf["zones"]["l"]["box"][1]
    if lh >= 2 * 150 + 8:
        assert inf["eff"]["board"] == "l", ("stapeln links", inf)
    else:
        assert inf["eff"]["board"] == "tr", ("ausweichen in Standard", inf)
    t.check("stapel-links")
    t.shot("3-stapel-links")

    # ziehen: Log an die Kopfzeile nach rechts oben, Zonen eingeblendet; Escape bricht ab
    to = _target_center(page, "log", "tr")
    seen = {}

    def hold():
        seen["n"] = page.evaluate("() => document.querySelectorAll('#vh-dock-ov .vh-dock-tgt').length")
        seen["hot"] = page.evaluate("() => (document.querySelector('#vh-dock-ov .vh-dock-tgt.hot') || {}).dataset?.z")
        t.shot("4-ziehen")

    _drag(page, "#vh-opp-log .vh-opp-ttl", to, hold)
    n_ok = sum(1 for z in ("tr", "l", "br", "b") if t.info()["zones"][z]["ok"])
    assert seen["n"] == n_ok and seen["hot"] == "tr", ("zonen beim ziehen", seen, n_ok)
    assert t.eff("log") == "tr", ("eingerastet", t.info())
    t.check("nach-ziehen")
    b = page.locator("#vh-opp-log .vh-opp-ttl").bounding_box()
    page.mouse.move(b["x"] + 10, b["y"] + 5)
    page.mouse.down()
    page.mouse.move(40, page.viewport_size["height"] / 2, steps=6)
    page.keyboard.press("Escape")
    page.mouse.up()
    time.sleep(0.4)
    assert t.eff("log") == "tr" and not page.evaluate("() => document.documentElement.classList.contains('vh-dock-drag')"), ("escape", t.info())
    t.check("nach-escape")

    # Mitschrift: Griff + Menü, links andocken (wenn angeboten), Platz unten wird frei
    t.place("board", "tr")
    page.click("#vh-dock-wbtn")
    t.wait("() => !document.getElementById('vh-dock-wmenu').hidden")
    wm = page.evaluate("() => [...document.querySelectorAll('#vh-dock-wmenu .vh-dock-b')].map(b => [b.dataset.z, b.disabled, b.getAttribute('aria-label')])")
    assert [x[0] for x in wm] == ["mid", "l", "tr", "br", None] and wm[0][2] == "Andocken: Mitte unten" \
        and wm[4][2] == "Anordnung zurücksetzen", ("menü", wm)
    wz = next((z for z, dis, _ in wm if z in ("l", "br") and not dis), None)
    if wz is None:
        page.keyboard.press("Escape")
        t.log.append((t.tag, "mitschrift", "keine Seitenzone mit Mindestmaß, bleibt Mitte unten", wm, []))
        tr = page.evaluate(TR_JS)
    else:
        page.click(f"#vh-dock-wmenu .vh-dock-b[data-z='{wz}']")
        t.wait("(z) => window.vhDock.info().wrapZone === z", arg=wz)
        t.settle()
        tr = page.evaluate(TR_JS)
        assert tr and tr["visible"] and tr["pinned"], ("neueste Nachricht sichtbar (#266)", tr)
        g = t.check(f"mitschrift-{wz}")
        assert g["wrapDocked"], g
        inf = t.info()
        if inf["zones"]["b"]["ok"]:
            t.place("log", "b")
        page.click("#btn-vh-dec")
        t.wait("() => !document.getElementById('vh-opp-dec').hidden")
        t.settle()
        t.check("verteilt")
        t.shot("5-verteilt")
        # Gate-Pill (#246) als Hindernis: liegt sie unter dem Ring, beginnt Zone "unten" darunter
        if t.info()["zones"]["b"]["ok"]:
            stub = page.evaluate(GATE_JS)
            page.evaluate("() => window.vhDock.layout()")
            t.settle()
            g = t.check("gate")
            gb = g["obst"]["gate"]
            zb = t.info()["zones"]["b"]
            assert gb and (not zb["ok"] or zb["box"][1] >= gb[3] + 10 - 1), ("zone unten unter der Gate-Pill", gb, zb)
            t.log.append((t.tag, "gate" + (" (Platzhalter, Lage wie #246)" if stub else ""), [round(x) for x in gb], zb, []))
            t.shot("5b-gate")
            page.evaluate("() => { ['vh-join-gate', 'vh-join-gate-hint'].forEach(id => { const e = document.getElementById(id); if (e && e.dataset.stub) e.remove(); }); window.vhDock.layout(); }")
            t.settle()
        # Sprache (#258): Board per delta.ui zu und wieder auf, es kommt in seiner Zone zurück
        before = t.eff("board")
        peers.run(peers.send(mo.CLAUDE, "delta.ui", {"panel": "board", "open": False}))
        t.wait("() => document.getElementById('vh-opp-board').hidden")
        peers.run(peers.send(mo.CLAUDE, "delta.ui", {"panel": "board", "open": True}))
        t.wait("() => !document.getElementById('vh-opp-board').hidden")
        t.settle()
        assert t.eff("board") == before, ("sprache: zone", before, t.info())
        t.check("sprache")
        # per Ziehen zurück nach "Mitte unten", dann per Ziehen wieder an den Rand. Vorher das Log aus
        # "unten" holen: kehrt die Mitschrift zurück, schrumpft "unten", und Verdrängen wird abgelehnt
        if t.eff("log") == "b":
            t.place("log", "tr")
        f = page.evaluate("() => window.vhDock.targets('wrap').find(x => x.z === 'mid')")
        _drag(page, "#vh-dock-wbtn", (f["l"] + f["w"] / 2, f["t"] + f["h"] / 2))
        t.wait("() => window.vhDock.info().wrapZone === 'mid'")
        t.settle()
        t.check("mitschrift-zurueck")
        tr = page.evaluate(TR_JS)
        assert tr and tr["visible"] and tr["pinned"], ("neueste Nachricht nach dem Zurück (#266)", tr)
        _drag(page, "#vh-dock-wbtn", _target_center(page, "wrap", wz))
        t.wait("(z) => window.vhDock.info().wrapZone === z", arg=wz)
        t.settle()
        tr = page.evaluate(TR_JS)
        assert tr["visible"] and tr["pinned"], ("neueste Nachricht nach erneutem Andocken (#266)", tr)
        t.check("mitschrift-wieder-" + wz)
        # Reload behält die Zonen
        st0, eff0 = page.evaluate("() => window.vhDock.state()"), t.info()["eff"]
        sl._join(page, base)
        mo._wait(page, "() => !document.getElementById('btn-vh-board').hidden", 10000)
        t.wait("() => window.vhDock.info() && !document.getElementById('vh-opp-log').hidden", 8000)
        time.sleep(1.0)
        st1, inf1 = page.evaluate("() => window.vhDock.state()"), t.info()
        assert st1 == st0 and inf1["eff"] == eff0 and inf1["wrapZone"] == wz, ("reload", st0, eff0, st1, inf1)
        t.check("reload")
        t.shot("6-reload")
        if big:
            # Resize groß -> klein: Zonen fallen weg, Standard greift, Wahl bleibt
            page.set_viewport_size({"width": 1024, "height": 768})
            time.sleep(1.2)
            g = t.check("resize-1024")
            assert page.evaluate("() => window.vhDock.state()") == st1, "gemerkte Wahl bleibt"
            t.shot("7-resize-1024")
            t.log.append((t.tag, "resize-1024", g["info"]["eff"], g["info"]["wrapZone"], []))
            # noch kleiner (800 x 600, noch Desktop): Zonen fallen weg, Standard bzw. Knopf greift
            page.set_viewport_size({"width": 800, "height": 600})
            time.sleep(1.2)
            g = t.check("resize-800")
            inf = t.info()
            # Was in einer weggefallenen Zone lag, fällt zurück; alles andere bleibt, wo es war
            for k in ("board", "log", "dec"):
                z = st1[k]
                gone = z in inf["zones"] and not inf["zones"][z]["ok"]
                if gone:
                    assert inf["eff"].get(k) != z, ("800: weggefallene Zone noch belegt", k, st1, inf)
            for k in ("board", "log"):
                parked = inf["eff"].get(k) is None
                cls = page.evaluate("(k) => [document.getElementById('btn-vh-' + k).classList.contains('vh-dock-parked'),"
                                    " getComputedStyle(document.getElementById('vh-opp-' + k)).display]", k)
                assert cls == ([True, "none"] if parked else [False, "block"]), ("800: zusammengeklappt", k, inf, cls)
                assert parked or inf["zones"][inf["eff"][k]]["ok"] or inf["eff"][k] in ("tr", "br"), ("800: Zone", k, inf)
            assert page.evaluate("() => window.vhDock.state()") == st1, "800: gemerkte Wahl bleibt"
            t.shot("7-resize-800")
            t.log.append((t.tag, "resize-800", inf["eff"], inf["wrapZone"], inf["zones"]))
            page.set_viewport_size({"width": t.vw, "height": t.vh})
            time.sleep(1.2)
            inf2 = t.info()
            assert inf2["eff"] == eff0 and inf2["wrapZone"] == wz, ("zurück groß", eff0, inf2)
            t.check("resize-zurueck")
    t.log.append((t.tag, "mitschrift-neueste", tr, None, []))


def _one(browser, base, lk_url, w, h, d) -> tuple[str, list]:
    peers = sl.Peers(lk_url)
    ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": w, "height": h})
    page = ctx.new_page()
    errors: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    mo._route(page, lk_url)
    t = T(page, d, str(w), peers)
    t.vw, t.vh = w, h
    try:
        _desktop(page, base, peers, t, big=w >= 1440)
        errs = [e for e in errors if "favicon" not in e]
        assert not errs, ("console", errs[:5])
        return "", t.log
    except Exception as e:  # noqa: BLE001
        t.shot("FAIL")
        return f"{e!r} | console={errors[:3]}", t.log
    finally:
        ctx.close()
        peers.run(peers.close())


def run(shot_dir: str | None) -> int:
    proc, lk_url, tmp = mo._start_lk()
    srv, base = mo._serve(lk_url)
    results, table = [], []
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
            for w, h in ((1024, 768), (1280, 800), (1440, 900), (1920, 1080)):
                err, log = _one(browser, base, lk_url, w, h, shot_dir)
                table += log
                results.append((f"{w}x{h}", not err, err or "standard/zonen/stapeln/ziehen/mitschrift/sprache/reload"
                                + ("/resize" if w >= 1440 else "") + " ok, 0 px Überlappung, 0 Console-Errors"))
            browser.close()
    finally:
        srv.shutdown()
        proc.terminate()
        import shutil

        shutil.rmtree(tmp, ignore_errors=True)
    print("Bounding-Box-Protokoll (Schritt, Boxen l/t/r/b, Zonen, Überlappungen):")
    for row in table:
        print("  ", *row)
    for tag, good, detail in results:
        print(f"{'PASS' if good else 'FAIL'} {tag}: {detail}")
    return 0 if all(r[1] for r in results) else 1


if __name__ == "__main__":
    d = sys.argv[1] if len(sys.argv) > 1 else None
    if d:
        Path(d).mkdir(parents=True, exist_ok=True)
    sys.exit(run(d))
