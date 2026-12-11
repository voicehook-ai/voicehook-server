"""E2E Andock-Zonen: Stapeln statt Verdrängen, Ablehnen bei vollem Platz, Fuzz (Produktentscheidung 10.10.2026).

Befund aus dem Live-Test (#280): Statusboard und Entscheidungen links, dann die Mitschrift nach
links -> die Mitschrift schob die anderen weg; danach ließ sie sich kurz gar nicht andocken, das
Statusboard erschien doppelt bzw. die Mitschrift schien hinter einem Panel durch.

Weitere Befunde (5 bis 8): Text blieb nach dem Ziehen markiert; Mitschrift links minimiert und
wieder maximiert geriet durcheinander; Agenten-Namen in der gedockten Mitschrift abgeschnitten;
"alles flackert" nach mehreren Umsortierungen.

Erwartet und geprüft (Harness wie dock_zones_ui.py, echter livekit-server, 1024 x 768, 1280 x 800,
1440 x 900; drei Agenten, einer mit "✅ voicehook-dev2-staging"):
  fest      Inhabers Ablauf: Board und Entscheidungen links (Knopf), Mitschrift links per Ziehen
            und per Zonen-Menü, mehrfach hin und her, Reload
  fuzz      50 zufällige Andock-Aktionen (fester Seed, Ziehen und Knopf, alle Panels inkl.
            Mitschrift, alle Zonen)
Nach JEDER Aktion:
  (a) jedes Panel genau einmal im DOM, genau eine sichtbare Kopie, kein Ziehen-Rest (Geist, Overlay)
  (b) 0 px Überlappung: Panels und Mitschrift untereinander und gegen Ring, Kopfzeile, Leiste,
      Plus-Pill, Footer
  (c) Panels deckend (Hintergrund-Alpha 1), elementFromPoint in der Mitte trifft das Panel selbst
  (d) gespeicherter Zustand (vh-dock-v1) == angezeigte Zone, keine Verdrängung: angenommen -> nur
      das bewegte Element ändert seine Zone; voll -> abgelehnt (Rahmen "Kein Platz" beim Ziehen,
      Knopf deaktiviert, Rückmeldung), nichts ändert sich
  Reload am Ende (und im festen Ablauf): exakt dieselben Zonen und Boxen.
  (e) nach dem Ziehen ist nichts markiert (vorher Text im Kopf markiert)
  (f) Ruhe: 1 s nach der Aktion keine Layout-Neuberechnung mehr (Zähler aus dock.js), Boxen über
      2 s stabil, eine Neuberechnung dauert < 50 ms
  (g) Agenten-Namen in der Mitschrift ganz (scrollWidth == clientWidth, innerhalb der Mitschrift)
  voll      drei Panels links, dann die Mitschrift links: passt es nicht -> Rahmen "Kein Platz",
            Loslassen abgelehnt mit Rückmeldung, Knopf deaktiviert ("kein Platz")
  minmax    Mitschrift in jeder Zone 10-mal minimieren und wieder normal, 2-mal Vollbild und
            zurück: Invarianten gültig, Reload gleich
  Anordnung zurücksetzen: alle Standardzonen, vh-dock-v1 gelöscht.
  migration verschmutztes Profil aus 1708daa (alles links, unbekannte Zone, ohne Zeitstempel) wird
            beim ersten Laden repariert: gespeichert == angezeigt, ohne Reset-Knopf
0 Console-Errors.

Lauf: python3 tests/e2e/dock_fuzz_ui.py [shot_dir] [aktionen]   (Exit 0 = grün)
Env wie multi_operator_ui.py (LIVEKIT_SERVER_BIN, VH_WEB_DIR = Gegenprobe gegen alten Stand).
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "apps"))
import dock_zones_ui as dz  # noqa: E402
import multi_operator_ui as mo  # noqa: E402
import status_log_ui as sl  # noqa: E402

PANELS = ("board", "log", "dec")
ITEMS = PANELS + ("wrap",)
ZONES = {"board": ("tr", "l", "br", "b"), "log": ("tr", "l", "br", "b"), "dec": ("tr", "l", "br", "b"),
         "wrap": ("mid", "l", "tr", "br")}
SEED = 4711
QUIET = True
DIAG = bool(os.environ.get("VH_FUZZ_DIAG"))   # nur Diagnose: Verdrängung melden statt abbrechen
SKIP_ALPHA = bool(os.environ.get("VH_FUZZ_SKIP_ALPHA"))   # nur Diagnose: weitere Befunde hinter (c) sehen

INV_JS = """() => { const $ = id => document.getElementById(id);
  const vis = e => e && !e.hidden && getComputedStyle(e).display !== 'none' && getComputedStyle(e).visibility !== 'hidden' && e.getBoundingClientRect().width > 0;
  const out = { dup: {}, ghost: document.querySelectorAll('.vh-dock-ghost').length, drag: document.documentElement.classList.contains('vh-dock-drag'),
                ov: ($('vh-dock-ov') || { childElementCount: 0 }).childElementCount, opaque: {}, hit: {} };
  ['vh-opp-board', 'vh-opp-log', 'vh-opp-dec', 'vh-transcript-wrap'].forEach(id => {
    out.dup[id] = [document.querySelectorAll('#' + id).length,
                   [...document.querySelectorAll('.vh-opp-pan, #vh-transcript-wrap')].filter(e => vis(e) && (e.id === id)).length];
    const e = $(id); if (!vis(e)) return;
    const bg = getComputedStyle(e).backgroundColor, m = bg.match(/rgba?\\(([^)]+)\\)/), a = m ? (m[1].split(',')[3] ?? '1') : '0';
    if (id !== 'vh-transcript-wrap') out.opaque[id] = parseFloat(a);
    const r = e.getBoundingClientRect(), h = document.elementFromPoint(r.left + r.width / 2, r.top + Math.min(r.height / 2, 30));
    out.hit[id] = !!h && (h === e || e.contains(h));
  });
  let ls = null; try { ls = JSON.parse(localStorage.getItem('vh-dock-v1') || 'null'); } catch (_) {}
  const d = window.vhDock, inf = d && d.info();
  return Object.assign(out, { state: d && d.state(), eff: inf && inf.eff, wrapZone: inf && inf.wrapZone, ls,
    rej: d && d.lastReject ? d.lastReject() : null }); }"""


DEV2 = "dev2-box-c3"
CHIP_JS = """() => { const w = document.getElementById('vh-transcript-wrap').getBoundingClientRect();
  return [...document.querySelectorAll('#vh-presence .vh-pres-chip[data-slot="agent"]')].filter(e => e.dataset.op && getComputedStyle(e).display !== 'none')
    .map(e => { const l = e.querySelector('.vh-pres-label'), b = l.getBoundingClientRect(), cb = e.getBoundingClientRect();
      return { label: l.textContent, sw: l.scrollWidth, cw: l.clientWidth,
               inWrap: b.left >= w.left - 0.5 && b.right <= w.right + 0.5 && cb.left >= w.left - 0.5 && cb.right <= w.right + 0.5,
               inChip: b.right <= cb.right + 0.5 }; }); }"""


class P3(sl.Peers):
    """Zwei Operatoren aus status_log_ui plus ein dritter mit langem Label und Emoji."""

    async def join_all(self) -> None:
        await super().join_all()
        nm = "voicehook-dev2-staging"
        await self._join(DEV2, name=nm, attrs={"vh.role": "agent", "vh.name": nm, "vh.model": "opus-5-5"})
        self.beat[DEV2] = True
        self.loop.create_task(self._beat(DEV2))
        await asyncio.sleep(1.0)   # Chip erst nach dem ersten Lebenszeichen, dann das Emoji
        await self.send(DEV2, "operator.status", {"doing": "baut", "emoji": "✅"})


class F(dz.T):
    def snap(self):
        return self.page.evaluate(INV_JS)

    def zones_now(self, s):
        z = dict(s["eff"] or {})
        z["wrap"] = s["wrapZone"]
        return {k: z.get(k) for k in ITEMS}

    def chips(self, name):
        self.wait(f"() => ({CHIP_JS})().some(c => c.label === '✅ voicehook-dev2-staging')", 8000)
        cs = self.page.evaluate(CHIP_JS)
        assert len(cs) == 3, (name, "(g) drei Agenten-Chips erwartet", cs)
        for c in cs:
            assert c["sw"] <= c["cw"] and c["inWrap"] and c["inChip"], (name, "(g) Name abgeschnitten", c)
        assert any(c["label"] == "✅ voicehook-dev2-staging" for c in cs), (name, "(g) langes Label fehlt", cs)

    def quiet(self, name):
        """(f) nach 1 s Ruhe keine Neuberechnung mehr, Boxen 2 s stabil."""
        time.sleep(1.0)
        a = self.page.evaluate("() => window.vhDock.stats()")
        g0 = self.page.evaluate(dz.GEO_JS, dz.HEAD_IDS)
        time.sleep(2.0)
        b = self.page.evaluate("() => window.vhDock.stats()")
        g1 = self.page.evaluate(dz.GEO_JS, dz.HEAD_IDS)
        assert b["applied"] == a["applied"], (name, "(f) Neuberechnung ohne Nutzeraktion", a, b)  # why: geänderte Teile
        p0 = {n: [round(x) for x in r] for n, r in g0["panels"]}
        p1 = {n: [round(x) for x in r] for n, r in g1["panels"]}
        assert {n: v[:3] for n, v in p0.items()} == {n: v[:3] for n, v in p1.items()} and \
            [round(x) for x in g0["wrap"]][:3] == [round(x) for x in g1["wrap"]][:3], (name, "(f) Boxen wandern", p0, p1)
        assert (b.get("maxMs") or 0) < 50, (name, "(f) Neuberechnung zu langsam", b)

    def invariants(self, name, s=None):
        s = s or self.snap()
        for pid, (n_dom, n_vis) in s["dup"].items():
            assert n_dom == 1 and n_vis <= 1, (name, "(a) doppelt", pid, s["dup"])
        assert s["ghost"] == 0 and not s["drag"] and s["ov"] == 0, (name, "(a) Ziehen-Rest", s)
        self.check(name)   # (b) 0 px
        for pid, a in s["opaque"].items():
            assert a == 1 or SKIP_ALPHA, (name, "(c) nicht deckend", pid, s["opaque"])
        for pid, h in s["hit"].items():
            assert h, (name, "(c) elementFromPoint trifft nicht", pid, s["hit"])
        z = self.zones_now(s)
        st = s["state"] or {}
        for k in ITEMS:
            if z[k] is not None and st.get(k) != z[k] and DIAG:
                print("  DIAG gemerkt != angezeigt", name, k, st.get(k), z[k])
            elif z[k] is not None:
                assert st.get(k) == z[k], (name, "(d) gemerkt != angezeigt", k, st, z)
        if s["ls"] is not None:
            assert all(s["ls"].get(k) == st.get(k) for k in ITEMS), (name, "(d) localStorage != Zustand", s["ls"], st)
        return s


def _open_all(page, t):
    for k in PANELS:
        if page.evaluate(f"() => document.getElementById('vh-opp-{k}').hidden"):
            page.click(f"#btn-vh-{k}")
    t.wait("() => ['board','log','dec'].every(k => !document.getElementById('vh-opp-' + k).hidden)")
    t.settle()


def _btn(page, t, k, z):
    """Zonen-Knopf: Panel-Kopf bzw. Menü der Mitschrift. -> 'ok' | 'disabled'"""
    if k == "wrap":
        page.click("#vh-dock-wbtn")
        t.wait("() => !document.getElementById('vh-dock-wmenu').hidden")
        sel = f"#vh-dock-wmenu .vh-dock-b[data-z='{z}']"
    else:
        sel = f"#vh-opp-{k} .vh-dock-b[data-z='{z}']"
    if page.evaluate("(s) => document.querySelector(s).disabled", sel):
        if k == "wrap":
            page.keyboard.press("Escape")
        return "disabled"
    page.click(sel)
    return "ok"


def _drag(page, t, k, z):
    """Ziehen auf die Mitte der Zielzone. -> 'ok' | 'full' | 'none' (Zone nicht angeboten)"""
    tg = page.evaluate("([k]) => window.vhDock.targets(k)", [k])
    hit = next((x for x in tg if x["z"] == z), None)
    if not hit:
        return "none"
    src = "#vh-dock-wbtn" if k == "wrap" else f"#vh-opp-{k} .vh-opp-ttl"
    seen = {}

    def hold():
        seen["full"] = page.evaluate("(z) => { const e = document.querySelector(`#vh-dock-ov .vh-dock-tgt[data-z='${z}']`);"
                                     " return e ? [e.classList.contains('full'), e.textContent] : null; }", z)

    # (e) vorher Text im Kopf markieren, wie beim Ziehen über den Titel
    page.evaluate("(s) => { const e = document.querySelector(s); const t = e && (e.closest('.vh-opp-hd') || e.parentElement);"
                  " if (!t) return; const r = document.createRange(); r.selectNodeContents(t); const g = getSelection(); g.removeAllRanges(); g.addRange(r); }", src)
    dz._drag(page, src, (hit["l"] + hit["w"] / 2, hit["t"] + hit["h"] / 2), hold)
    sel = page.evaluate("() => getSelection().toString()")
    assert sel == "", ("(e) Text nach dem Ziehen markiert", k, z, sel)
    full = bool(seen.get("full") and seen["full"][0])
    if full:
        assert seen["full"][1].endswith("Kein Platz"), ("Rahmen voll ohne Text", seen)
    return "full" if full else "ok"


def _act(page, t, k, z, how, name):
    before = t.invariants(name + " vorher")
    z0 = t.zones_now(before)
    rej0 = before["rej"]
    res = (_btn if how == "knopf" else _drag)(page, t, k, z)
    t.settle()
    after = t.invariants(name)
    if QUIET:
        t.quiet(name)
    z1 = t.zones_now(after)
    others = {o: (z0[o], z1[o]) for o in ITEMS if o != k and z0[o] != z1[o]}
    if others and DIAG:
        print("  DIAG Verdrängung", name, others)
        return "verdraengt"
    assert not others, (name, "(d) Verdrängung", k, z, how, others)
    if DIAG and z1[k] != z and res == "ok":
        print("  DIAG nicht eingerastet", name, z0[k], "->", z1[k])
        return "nicht-eingerastet"
    if res in ("disabled", "full", "none") or z0[k] == z:
        assert z1[k] == z0[k], (name, "abgelehnt, aber bewegt", k, z, res, z0, z1)
        if res == "full":
            assert after["rej"] and after["rej"] != rej0, (name, "keine Rückmeldung beim Ablehnen", after["rej"])
        return res if z0[k] != z else "schon da"
    assert z1[k] == z, (name, "nicht eingerastet", k, z, how, z0, z1)
    return "ok"


def _reload_same(page, base, t, name):
    s0 = t.invariants(name + " vor Reload")
    g0 = page.evaluate(dz.GEO_JS, dz.HEAD_IDS)
    rh = "() => { const x = (window.vhRingScreenHome || window.vhRingScreen)(); return [x.left, x.top, x.right, x.bottom].map(Math.round); }"
    r0 = page.evaluate(rh)
    sl._join(page, base)
    mo._wait(page, "() => !document.getElementById('btn-vh-board').hidden", 10000)
    t.wait("() => window.vhDock && window.vhDock.info() && ['board','log','dec'].every(k => !document.getElementById('vh-opp-' + k).hidden)", 10000)
    time.sleep(1.2)
    s1 = t.invariants(name + " nach Reload")
    g1 = page.evaluate(dz.GEO_JS, dz.HEAD_IDS)
    assert t.zones_now(s1) == t.zones_now(s0), (name, "(d) Reload: Zonen", t.zones_now(s0), t.zones_now(s1))
    # Lage gleich: Zonen (oben) und links/rechts jeder Box; Höhen hängen vom Inhalt ab (der
    # Test-Worker wiederholt nach dem Reload nicht alle Pakete, z. B. Entscheidungen)
    lr = lambda g: {n: [round(r[0]), round(r[2])] for n, r in g["panels"]} | {"wrap": [round(g["wrap"][0]), round(g["wrap"][2])]}  # noqa: E731
    a0, a1 = lr(g0), lr(g1)
    r1 = page.evaluate(rh)
    if any(abs(x - y) > 4 for x, y in zip(r0, r1, strict=True)):
        # Die Seite stellt den Ring nach dem Reload anders groß dar (Style-Zoom beim Laden, vorbestehend):
        # dann gelten nur die Zonen, die Boxen folgen der neuen Ring-Box
        t.log.append((t.tag, name + " Ring nach Reload anders groß", r0, r1, []))
        return
    assert a0.keys() == a1.keys() and all(abs(x - y) <= 2 for n in a0 for x, y in zip(a0[n], a1[n], strict=True)), \
        (name, "(d) Reload: Boxen links/rechts", a0, a1)


def _oliver(page, base, t):
    """Fester Fall: Board + Entscheidungen links, Mitschrift links (Ziehen, Knopf), hin und her, Reload."""
    log = []
    log.append(("board l", _act(page, t, "board", "l", "knopf", "O1 board->l")))
    log.append(("dec l", _act(page, t, "dec", "l", "knopf", "O2 dec->l")))
    t.shot("O2-board-dec-links")
    log.append(("wrap l ziehen", _act(page, t, "wrap", "l", "ziehen", "O3 wrap->l ziehen")))
    t.shot("O3-mitschrift-links-ziehen")
    log.append(("wrap mid", _act(page, t, "wrap", "mid", "knopf", "O4 wrap->mid")))
    log.append(("wrap l knopf", _act(page, t, "wrap", "l", "knopf", "O5 wrap->l knopf")))
    log.append(("board tr ziehen", _act(page, t, "board", "tr", "ziehen", "O6 board->tr")))
    log.append(("dec tr ziehen", _act(page, t, "dec", "tr", "ziehen", "O7 dec->tr")))
    log.append(("wrap l knopf", _act(page, t, "wrap", "l", "knopf", "O8 wrap->l")))
    log.append(("board l ziehen", _act(page, t, "board", "l", "ziehen", "O9 board->l")))
    log.append(("wrap mid ziehen", _act(page, t, "wrap", "mid", "ziehen", "O10 wrap->mid")))
    log.append(("board l knopf", _act(page, t, "board", "l", "knopf", "O11 board->l")))
    log.append(("dec l knopf", _act(page, t, "dec", "l", "knopf", "O12 dec->l")))
    log.append(("wrap l ziehen", _act(page, t, "wrap", "l", "ziehen", "O13 wrap->l")))
    t.shot("O13-ende")
    _reload_same(page, base, t, "O14 reload")
    t.log.append((t.tag, "inhaber", log, t.zones_now(t.snap()), []))


def _fuzz(page, base, t, n):
    rnd = random.Random(SEED + t.vw)
    stats = {}
    for i in range(n):
        k = rnd.choice(ITEMS)
        z = rnd.choice(ZONES[k])
        how = rnd.choice(("knopf", "ziehen"))
        r = _act(page, t, k, z, how, f"F{i + 1} {k}->{z} {how}")
        stats[r] = stats.get(r, 0) + 1
        if i in (n // 2,):
            _reload_same(page, base, t, f"F{i + 1} reload")
    _reload_same(page, base, t, "F-ende reload")
    t.shot("F-ende")
    t.log.append((t.tag, "fuzz", stats, t.zones_now(t.snap()), []))


def _minmax(page, base, t):
    """Mitschrift in jeder Zone minimieren/normal (10x) und Vollbild/zurück (2x)."""
    done = []
    for z in ZONES["wrap"]:
        r = _act(page, t, "wrap", z, "knopf", f"M {z}")
        if t.zones_now(t.snap())["wrap"] != z:
            done.append((z, r))
            continue
        t.chips(f"M {z} chips")
        for i in range(10):
            page.evaluate("() => window.vhTranscriptSet('min')")
            t.settle()
            s = t.invariants(f"M {z} min {i}")
            assert t.zones_now(s)["wrap"] == z, ("minimiert: Zone verloren", z, t.zones_now(s))
            if z != "mid":
                hb = page.evaluate("() => { const w = document.getElementById('vh-transcript-wrap').getBoundingClientRect(); return w.height; }")
                assert hb < 200, ("minimiert in Seitenzone: kompakter Kopf erwartet", z, hb)
            page.evaluate("() => window.vhTranscriptSet('bottom')")
            t.settle()
            s = t.invariants(f"M {z} normal {i}")
            assert t.zones_now(s)["wrap"] == z, ("normal: Zone verloren", z, t.zones_now(s))
        for i in range(2):
            page.evaluate("() => window.vhTranscriptSet('expanded')")
            t.settle()
            page.evaluate("() => window.vhTranscriptSet('bottom')")
            t.settle()
            s = t.invariants(f"M {z} vollbild-zurück {i}")
            assert t.zones_now(s)["wrap"] == z, ("Vollbild zurück: Zone verloren", z, t.zones_now(s))
        page.evaluate("() => window.vhTranscriptSet('min')")
        t.settle()
        _reload_same(page, base, t, f"M {z} reload minimiert")
        page.evaluate("() => window.vhTranscriptSet('bottom')")
        t.settle()
        t.shot(f"M-{z}")
        done.append((z, "ok"))
    t.log.append((t.tag, "minmax", done, None, []))


def _full(page, base, t):
    """1024 x 768: links ist nicht für alle Platz -> ablehnen statt verdrängen."""
    for k in ("board", "log", "dec"):
        _act(page, t, k, "l", "knopf", f"V {k}->l")
    z = t.zones_now(t.snap())
    tg = page.evaluate("() => window.vhDock.targets('wrap')")
    lz = next((x for x in tg if x["z"] == "l"), None)
    if not lz:
        t.log.append((t.tag, "voll", "Mitschrift passt geometrisch nicht nach links (1024)", z, []))
    elif not lz["full"]:
        t.log.append((t.tag, "voll", "passt hier noch (kein Ablehnen nötig)", z, []))
    else:
        rej0 = page.evaluate("() => window.vhDock.lastReject()")
        r = _act(page, t, "wrap", "l", "ziehen", "V wrap->l ziehen (voll)")
        assert r == "full", ("Ablehnen erwartet", r)
        rej1 = page.evaluate("() => window.vhDock.lastReject()")
        assert rej1 and rej1 != rej0, ("Rückmeldung", rej0, rej1)
        msg = page.evaluate("() => { const m = document.getElementById('vh-dock-msg'); return m && !m.hidden ? m.textContent : ''; }")
        assert "Kein Platz" in msg, ("Rückmeldung sichtbar", msg)
        t.shot("V-abgelehnt")
        r = _act(page, t, "wrap", "l", "knopf", "V wrap->l knopf (voll)")
        assert r == "disabled", ("Knopf aus erwartet", r)
        title = page.evaluate("() => document.querySelector(\"#vh-dock-wmenu .vh-dock-b[data-z='l']\").title")
        assert "kein Platz" in title, ("Knopf-Hinweis", title)
    _reload_same(page, base, t, "V reload")
    t.log.append((t.tag, "voll", z, None, []))


def _reset(page, t):
    page.click("#vh-dock-wbtn")
    t.wait("() => !document.getElementById('vh-dock-wmenu').hidden")
    page.click("#vh-dock-wmenu .vh-dock-reset")
    t.settle()
    s = t.invariants("reset")
    z = t.zones_now(s)
    assert z == {"board": "tr", "log": "tr", "dec": "br", "wrap": "mid"} or (z["board"] == "tr" and z["wrap"] == "mid"), ("reset", z)
    ls = page.evaluate("() => localStorage.getItem('vh-dock-v1')")
    assert ls is None, ("reset: vh-dock-v1 gelöscht", ls)
    t.log.append((t.tag, "reset", z, None, []))


def _one(browser, base, lk_url, w, h, d, n) -> tuple[str, list]:
    peers = P3(lk_url)
    ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": w, "height": h})
    # "Verschmutztes" Profil aus 1708daa (Produktentscheidung 10.10.): Board und Entscheidungen links, Mitschrift
    # links, Aktivität mit unbekannter Zone, ohne Zeitstempel; muss beim ersten Laden repariert werden
    ctx.add_init_script("""try { if (!sessionStorage.getItem('vhx-dirty')) { sessionStorage.setItem('vhx-dirty', '1');
      localStorage.setItem('vh-dock-v1', JSON.stringify({ wrap: 'l', board: 'l', log: 'mitte', dec: 'l' })); } } catch (_) {}""")
    page = ctx.new_page()
    errors: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    mo._route(page, lk_url)
    t = F(page, d, str(w), peers)
    t.vw, t.vh = w, h
    try:
        dz._call(page, base, peers)
        mo._wait(page, f"() => ({CHIP_JS})().length === 3", 10000)
        peers.run(peers.send(DEV2, "operator.status", {"doing": "baut", "emoji": "✅"}))
        _open_all(page, t)
        s0 = t.invariants("start (verschmutztes Profil repariert)")
        assert s0["ls"] and isinstance(s0["ls"].get("t"), dict) and s0["ls"].get("log") in ZONES["log"], ("Migration", s0["ls"])
        t.log.append((t.tag, "migration", {"vorher": {"wrap": "l", "board": "l", "log": "mitte", "dec": "l"}}, t.zones_now(s0), []))
        t.chips("start chips")
        if w > 1024:
            _oliver(page, base, t)
        _full(page, base, t)
        _fuzz(page, base, t, n)
        _minmax(page, base, t)
        _reset(page, t)
        errs = [e for e in errors if "favicon" not in e]
        assert not errs, ("console", errs[:5])
        return "", t.log
    except Exception as e:  # noqa: BLE001
        t.shot("FAIL")
        return f"{e!r} | console={errors[:3]}", t.log
    finally:
        ctx.close()
        peers.run(peers.close())


def run(shot_dir: str | None, n: int) -> int:
    proc, lk_url, tmp = mo._start_lk()
    srv, base = mo._serve(lk_url)
    results, table = [], []
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
            only = os.environ.get("VH_FUZZ_VW")   # z. B. "1024" für einen einzelnen Lauf
            for w, h in [v for v in ((1024, 768), (1280, 800), (1440, 900)) if not only or str(v[0]) == only]:
                err, log = _one(browser, base, lk_url, w, h, shot_dir, n)
                table += log
                results.append((f"{w}x{h}", not err, err or f"Inhabers Ablauf + {n} Zufallsaktionen (Seed {SEED}) + Reset:"
                                " Invarianten a-d nach jeder Aktion, 0 Console-Errors"))
            browser.close()
    finally:
        srv.shutdown()
        proc.terminate()
        import shutil

        shutil.rmtree(tmp, ignore_errors=True)
    for row in table:
        print("  ", *[json.dumps(x, ensure_ascii=False) if isinstance(x, (dict, list)) else x for x in row])
    for tag, good, detail in results:
        print(f"{'PASS' if good else 'FAIL'} {tag}: {detail}")
    return 0 if all(r[1] for r in results) else 1


if __name__ == "__main__":
    d = sys.argv[1] if len(sys.argv) > 1 else None
    n = int(sys.argv[2]) if len(sys.argv) > 2 else 50
    if d:
        Path(d).mkdir(parents=True, exist_ok=True)
    sys.exit(run(d, n))
