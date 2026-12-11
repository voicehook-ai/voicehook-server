"""E2E Handy im Call, Variante B (Inhaber 09./10.12.2026): Wisch-Seiten, Kopf, Entscheidungsblatt.

Harness wie window_layout_ui.py (Fake-LiveKit im Browser, kein Server, kein Prod-Call): ein Operator,
fünf offene Entscheidungen, Mitschrift-Zeilen, ein Kanban mit vier Spalten. Geprüft bei 390 x 844
(DE dunkel, Touch, DPR 3):

  b         im Call html.vhb; Kopf (Titel, Mikro, Ton, Auflegen, ⋯) oben, Tab-Leiste unten,
            alte Kopfzeile, untere Knopfleiste, Kosten-Zeile und "Nicht zu Wort gekommen" weg
  pager     ein waagerechter Scroller mit scroll-snap x mandatory und overscroll-behavior-x contain,
            Seiten = [Mitschrift, Kanban-Spalte 1..n], jede Seite so breit wie der Bildschirm
  tabs      Tab Kanban -> Spalte 1, Punkt 2 -> Spalte 2, Wischen (scrollLeft) -> Titel und Punkt folgen,
            role tablist/tab, aria-selected, aria-current am aktiven Punkt
  select    Text in der Mitschrift ist markierbar (user-select, Range), auch nach Kanban und zurück
  dec       Entscheidung als Blatt mit großen Knöpfen: "Ja" -> delta.decide am Worker
  peek      Tippen im eigenen Feld, neue Entscheidung kommt: Fokus und Entwurf bleiben
  more      ⋯ öffnet das Menü mit Wer ist da, Status, Log, Sprache, Projekt; der + (KI hinzufügen) steht im Kopf
  end       Auflegen braucht zwei Tipps: erster Tipp nur "Auflegen?", Call läuft weiter
  back      Zurück (Rand-Wisch) im Call: Dialog "Call verlassen?", Seite bleibt, Bleiben schließt ihn
  store     zuletzt gewählte Seite in sessionStorage
  cap       100 Karten mehr in einer Spalte: 30 sichtbar plus Knopf "30 weitere zeigen · n ausgeblendet"
  ring      Hintergrund-Ring zentral, Durchmesser = Bildschirmhöhe, halbe Auflösung (Pixeldichte <= Skalierung),
            ca. 10 fps still; Tastatur offen -> angehalten
  kipp      Orientierung eingespeist: Neigung im WebGL des Lab-Rings (api.kipp), iframe ungedreht (kein Rechteck),
            rAF steht eingeschwungen, Schalter "Ring kippen" im Menü
  glas      Text-Kontrast >= 4,5:1, Symbole >= 3:1, hell und dunkel, schlimmster Fall über weißem/schwarzem Ring-Pixel
  desktop   1280 x 800: keine B-Klasse, keine B-Fläche sichtbar
0 Console-Errors (lokale /api-404 getrennt gezählt).

Lauf: python3 tests/e2e/mobile_pager_b.py [shot_dir]   (Exit 0 = grün)
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))
from kanban_panel_ui import STATES, WORKER, _cards, _kb  # noqa: E402
from operator_alive_ui import _route, _serve  # noqa: E402
from panel_max_ui import _data, _dec  # noqa: E402
from window_layout_ui import _setup  # noqa: E402

SPY = """() => { window.__pub = []; const lp = window.lkRoom.localParticipant, f = lp.publishData;
  lp.publishData = async (d, o) => { try { window.__pub.push({ topic: (o || {}).topic, obj: JSON.parse(new TextDecoder().decode(d)) }); } catch (_) {} return f.call(lp, d, o); }; }"""
STATE = """() => { const vis = (e) => !!e && getComputedStyle(e).display !== 'none' && getComputedStyle(e).visibility !== 'hidden' && e.getBoundingClientRect().width > 0;
  const p = document.getElementById('vhb-pager'), cs = getComputedStyle(p);
  const dots = [...document.querySelectorAll('#vhb-dots .vhb-dot')];
  return { b: document.documentElement.classList.contains('vhb'), st: window.vhbState(),
    t1: document.getElementById('vhb-t1').textContent, t2: document.getElementById('vhb-t2').textContent,
    snap: cs.scrollSnapType, osx: cs.overscrollBehaviorX, sw: p.scrollWidth, cw: p.clientWidth, sl: Math.round(p.scrollLeft),
    dots: dots.length, cur: dots.findIndex(d => d.getAttribute('aria-current') === 'true'),
    tablist: document.getElementById('vhb-tabs').getAttribute('role'),
    tabs: [...document.querySelectorAll('#vhb-tabs .vhb-tab')].map(t => [t.getAttribute('role'), t.getAttribute('aria-selected')]),
    hidden: ['vhm-head', 'vh-bottom-bar', 'tagline', 'vh-unsaid', 'label'].filter(id => vis(document.getElementById(id))),
    top: ['vhb-plus', 'vhb-mute', 'vhb-spk', 'vhb-end', 'vhb-more'].map(id => vis(document.getElementById(id))),
    tr: document.getElementById('vh-transcript').parentElement.id, kb: document.getElementById('vh-opp-kanban').parentElement.id,
    store: (() => { try { return sessionStorage.getItem('vh-bpage-v1'); } catch (_) { return null; } })() }; }"""
INV = """() => { const b = document.getElementById('vh-invite-banner'), p = document.getElementById('vhb-plus');
  return { card: !!b && b.getClientRects().length > 0 && getComputedStyle(b).display !== 'none', plus: !!p && p.getClientRects().length > 0,
    pulse: !!p && p.classList.contains('vhb-pulse'), r32: document.getElementById('vh-transcript-wrap').classList.contains('vh-agent-in') }; }"""
SELECT = """() => { const t = [...document.querySelectorAll('#vh-transcript .vh-tr-txt, #vh-transcript .vh-tr-row')].pop();
  if (!t) return { ok: false, why: 'keine Zeile' };
  const r = t.getBoundingClientRect(), hit = document.elementFromPoint(r.left + 20, r.top + r.height / 2);
  const s = getSelection(); s.removeAllRanges(); const g = document.createRange(); g.selectNodeContents(t); s.addRange(g);
  const txt = s.toString(); s.removeAllRanges();
  return { ok: txt.length > 5 && getComputedStyle(t).userSelect !== 'none' && !!hit && t.contains(hit) || hit === t,
    us: getComputedStyle(t).userSelect, hit: hit ? hit.className : null, len: txt.length }; }"""


# Kontrast Text gegen Glasfläche, schlimmster Fall: die halbtransparente Fläche liegt über einem weißen bzw. schwarzen
# Ring-Pixel (Blur nicht eingerechnet, der mittelt nur). Je Element die nächste Fläche mit Hintergrund nach oben.
CONTRAST = """(sel) => { const P = (c) => { const v = (c.match(/[\\d.]+/g) || []).map(Number); if (c.startsWith('color(')) { for (let i = 0; i < 3; i++) v[i] *= 255; } return v; };
  const lin = (v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); };
  const L = (r, g, b) => 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b);
  const over = (f, bg) => { const a = f[3] ?? 1; return [0, 1, 2].map(i => f[i] * a + bg[i] * (1 - a)); };
  let worst = 99, at = null;
  for (const el of document.querySelectorAll(sel)) {
    if (!el.getBoundingClientRect().width || !el.textContent.trim() || el.closest('.vh-tr-ts, .vh-tr-row.system')) continue;   // Uhrzeit, Systemhinweis: bewusst gedämpft (bestehend)
    const fg = P(getComputedStyle(el).color); let n = el, bgc = null;
    while (n && n !== document.body) { const c = P(getComputedStyle(n).backgroundColor); if (c.length && (c[3] ?? 1) > 0.05) { bgc = c; break; } n = n.parentElement; }
    if (!bgc) continue;
    for (const ring of [[255, 255, 255], [0, 0, 0]]) {
      const bg = over(bgc, ring), f = over(fg, bg), a = L(...f), b = L(...bg);
      const cr = (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
      if (cr < worst) { worst = cr; at = el.className + ' ' + el.textContent.trim().slice(0, 30); }
    }
  }
  return { worst: Math.round(worst * 100) / 100, at }; }"""
TEXT_SEL = ("#vh-transcript .vh-tr-row, #vh-transcript .vh-tr-row *, #vhb-p-kb .vh-kb-t, #vhb-p-kb .vh-dec-q, #vhb-t1, "
            "#vhb-dec .vhb-dq, #vhb-dec .vhb-db")
ICON_SEL = "#vhb-tabs .vhb-tab, #vhb-top .vhb-rb, #vhb-more"   # Symbole: WCAG 1.4.11, mindestens 3:1


def _settle(page, ms: int = 450) -> None:
    page.wait_for_timeout(ms)


def run(shot_dir: str | None) -> int:
    srv, base = _serve()
    rows: list[tuple[str, bool, str]] = []

    def ck(name: str, ok: bool, detail: str = "") -> None:
        rows.append((name, bool(ok), str(detail)[:400]))

    def shot(page, name: str) -> None:
        if shot_dir:
            page.screenshot(path=str(Path(shot_dir) / f"b-{name}.png"))

    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": 390, "height": 844},
                                  has_touch=True, is_mobile=True, device_scale_factor=3)
        # frischer Besucher wie am iPhone: keine Voreinstellung, damit der Standard-Look greift (vh-look-v1 8, Experimental
        # p:marble violett-weiß, LILA-STANDARD 29.10.). Eine Voreinstellung (z. B. vh-mode-v1) überspringt diesen Standard.
        ctx.add_init_script("try { if (!sessionStorage.getItem('vhx-b')) { sessionStorage.setItem('vhx-b','1'); localStorage.clear(); } } catch (_) {}")
        page = ctx.new_page()
        errs: list[str] = []
        nf = [0]

        def on_console(m):
            if m.type != "error":
                return
            if "404" in m.text:
                nf[0] += 1
            else:
                errs.append(m.text)
        page.on("console", on_console)
        page.on("pageerror", lambda e: errs.append(str(e)))
        _route(page)
        _setup(page, base)
        page.evaluate(SPY)
        now = time.time()
        lines = [("user", "Kannst du mir kurz sagen, was gerade im Board offen ist?"),
                 ("agent", "Zwei Sachen warten auf dich: die Begrüßungsmail und der Ring-PR. Der Rest läuft."),
                 ("user", "Dann zuerst die Mail. Was steht da drin?"),
                 ("agent", "Drei Absätze, Begrüßung, kurze Anleitung zum ersten Call und ein Link zum Konto."),
                 ("user", "Gut, schick sie an die drei Testkonten."),
                 ("agent", "Mache ich, sobald du unten auf Ja tippst.")]
        for role, text in lines:
            _data(page, "transcript", {"role": role, "text": text}, sender=WORKER)
        _kb(page, {"op": "reset", "cards": _cards(now), "states": STATES})
        page.wait_for_function("() => window.vhbState && window.vhbState().on && window.vhbState().n >= 3", timeout=10000)
        _settle(page, 900)

        s = page.evaluate(STATE)
        ck("b an im Call", s["b"] and s["tr"] == "vhb-p-tr" and s["kb"] == "vhb-p-kb", s)
        ck("b alte Flächen weg", not s["hidden"], s["hidden"])
        ck("b Kopf vollständig", all(s["top"]), s["top"])
        ck("pager scroll-snap x mandatory, overscroll contain", s["snap"].startswith("x mandatory") and s["osx"] == "contain", s)
        ck("pager Seiten = 1 + Spalten", s["sw"] == s["cw"] * (1 + s["st"]["n"]) and s["dots"] == s["st"]["n"], s)
        ck("tabs aria", s["tablist"] == "tablist" and all(r == "tab" for r, _ in s["tabs"]) and s["tabs"][0][1] == "true", s["tabs"])
        sel0 = page.evaluate(SELECT)
        ck("select Mitschrift markierbar", sel0["ok"], sel0)
        page.evaluate("() => { const d = document.getElementById('vhb-dec'); if (d && d.classList.contains('vhb-open')) d.querySelector('.vhb-dpk').click(); }")
        _settle(page)
        shot(page, "1-mitschrift")

        page.locator('#vhb-tabs [data-p="kb"]').tap()
        _settle(page, 700)
        s = page.evaluate(STATE)
        ck("tabs Kanban -> Spalte 1", s["st"]["idx"] == 1 and s["cur"] == 0 and s["tabs"][1][1] == "true" and "Spalte 1 von" in s["t2"], s)
        shot(page, "2-kanban-spalte1")
        page.locator('#vhb-dots .vhb-dot[data-i="2"]').tap()
        page.wait_for_function("() => window.vhbState().idx === 2", timeout=5000)   # glattes Scrollen dauert unter Last länger
        _settle(page, 400)
        s = page.evaluate(STATE)
        ck("tabs Punkt 2 -> Spalte 2", s["st"]["idx"] == 2 and s["cur"] == 1 and "Spalte 2 von" in s["t2"], s)
        shot(page, "3-kanban-spalte2")
        page.evaluate("() => { const p = document.getElementById('vhb-pager'); p.scrollLeft = p.clientWidth * 3; }")
        _settle(page, 700)
        s = page.evaluate(STATE)
        ck("tabs Wischen -> Spalte 3", s["st"]["idx"] == 3 and s["cur"] == 2, s)
        ck("store sessionStorage", (s["store"] or "").startswith("kb:"), s["store"])
        page.locator('#vhb-tabs [data-p="tr"]').tap()
        _settle(page, 700)
        s = page.evaluate(STATE)
        sel1 = page.evaluate(SELECT)
        ck("select nach Kanban und zurück", s["st"]["idx"] == 0 and sel1["ok"], [s["st"], sel1])
        inv = page.evaluate(INV)
        ck("einladung weg bei verbundenem Agent, + sichtbar ohne Puls", not inv["card"] and inv["plus"] and not inv["pulse"], inv)
        shot(page, "b-agent-karte-weg")
        ck("store Mitschrift", s["store"] == "tr", s["store"])

        # Entscheidung als Blatt
        page.locator("#vhb-dec .vhb-dpk").tap()
        _settle(page)
        d = page.evaluate("() => { const b = document.getElementById('vhb-dec'); return { open: b.classList.contains('vhb-open'),"
                          " q: b.querySelector('.vhb-dq').textContent, btns: [...b.querySelectorAll('.vhb-db')].map(x => [x.textContent, Math.round(x.getBoundingClientRect().height)]),"
                          " own: !b.querySelector('form').hidden, tabs: document.getElementById('vhb-tabs').getBoundingClientRect().top, bot: b.getBoundingClientRect().bottom }; }")
        ck("dec Blatt offen, große Knöpfe", d["open"] and len(d["btns"]) >= 2 and all(h >= 52 for _, h in d["btns"]) and d["own"] and d["bot"] <= d["tabs"], d)
        shot(page, "4-entscheidung")
        page.evaluate("() => window.__pub = []")
        page.locator("#vhb-dec .vhb-db").first.tap()
        _settle(page, 6000)   # decisions.js merkt die Antwort 5 s vor (Rückgängig), dann geht sie raus
        pub = page.evaluate("() => window.__pub.filter(p => p.topic === 'delta.decide').map(p => p.obj)")
        ck("dec Ja -> delta.decide", any(p.get("id") == "d1" for p in pub), pub)

        # Peek: tippen, neue Entscheidung kommt, Fokus bleibt
        page.evaluate("() => { const d = document.getElementById('vhb-dec'); if (!d.classList.contains('vhb-open')) d.querySelector('.vhb-dpk').click(); }")
        _settle(page)
        inp = page.locator("#vhb-dec form input")
        inp.tap()
        inp.type("Lieber erst morgen", delay=5)
        _dec(page, {"op": "claude-devbox-eb67", "agent": "Claude Code", "options": [], "state": "open", "id": "d9", "n": 9,
                    "q": "Neue Frage während des Tippens?", "created": time.time()})
        _settle(page, 1200)
        pk = page.evaluate("() => { const a = document.activeElement; return { focus: !!a && a.closest('#vhb-dec') !== null && a.tagName === 'INPUT', val: a ? a.value : null, st: window.vhbState() }; }")
        ck("peek Fokus und Entwurf bleiben", pk["focus"] and pk["val"] == "Lieber erst morgen", pk)
        page.evaluate("() => { document.activeElement.value = ''; document.activeElement.blur(); }")
        _settle(page)

        # Menü ⋯
        page.locator("#vhb-more").tap()
        _settle(page, 600)
        m = page.evaluate("() => { const s = document.getElementById('vhm-more'); const v = (e) => !!e && getComputedStyle(e).display !== 'none' && e.getBoundingClientRect().height > 0;"
                          " return { on: s.classList.contains('on'), items: [...s.querySelectorAll('#vhb-msec .vhm-li')].filter(v).map(b => b.textContent),"
                          " proj: v(document.querySelector('#vhb-msec #vh-topnotes')) }; }")
        ck("more Menü mit Wer ist da und Projekt, + nicht im Menü", m["on"] and not any("KI hinzufügen" in x for x in m["items"]) and any("Wer ist da" in x for x in m["items"]), m)
        shot(page, "5-mehr")
        page.keyboard.press("Escape")
        _settle(page, 500)

        # Auflegen mit zweitem Tipp
        page.locator("#vhb-end").tap()
        _settle(page, 300)
        e1 = page.evaluate("() => ({ arm: window.vhbState().arm, call: document.getElementById('btn-vh-call').classList.contains('on'), txt: document.getElementById('vhb-end').textContent })")
        ck("end erster Tipp nur Rückfrage", e1["arm"] and e1["call"] and "Auflegen?" in e1["txt"], e1)
        shot(page, "6-auflegen-rueckfrage")
        page.wait_for_timeout(3300)
        ck("end Rückfrage verfällt", not page.evaluate("() => window.vhbState().arm"))

        # Zurück im Call
        page.evaluate("() => history.back()")
        _settle(page, 900)
        bk = page.evaluate("() => ({ dlg: !document.getElementById('vhb-leave').hidden, url: location.pathname, call: document.getElementById('btn-vh-call').classList.contains('on'),"
                           " h: document.querySelector('#vhb-leave h2').textContent })")
        ck("back Dialog statt Verlassen", bk["dlg"] and bk["call"] and "/r/" in bk["url"] and "verlassen" in bk["h"], bk)
        shot(page, "7-zurueck-dialog")
        page.locator('#vhb-leave [data-a="stay"]').tap()
        _settle(page)
        ck("back Bleiben schließt", page.evaluate("() => document.getElementById('vhb-leave').hidden && document.getElementById('btn-vh-call').classList.contains('on')"))

        # Kanban-Begrenzung am Handy
        many = _cards(now) + [dict(_cards(now)[0], nr=2000 + i, title=f"Massenkarte {i}", topic_key=f"m{i}", state="beauftragt",
                                   updated_at=now - i, marks=[]) for i in range(100)]
        _kb(page, {"op": "reset", "cards": many, "states": STATES})
        _settle(page, 1500)
        cap = page.evaluate("() => { const l = document.querySelector('#vh-opp-kanban .vh-kb-list[data-col=\"beauftragt\"]');"
                            " const mb = l && l.querySelector('.vh-kb-moreb'); return { n: l ? l.querySelectorAll(':scope > .vh-kb-card, :scope > .vh-kb-grp').length : -1, more: mb ? mb.textContent : null }; }")
        tot = sum(1 for c in many if c["state"] == "beauftragt")
        ck("cap 30 plus sichtbarer Rest", cap["more"] is not None and f"{tot - 30} ausgeblendet" in cap["more"] and cap["n"] == 30, [tot, cap])
        page.evaluate("() => document.querySelector('#vh-opp-kanban .vh-kb-moreb').click()")
        _settle(page, 600)
        cap2 = page.evaluate("() => { const mb = document.querySelector('#vh-opp-kanban .vh-kb-list[data-col=\"beauftragt\"] .vh-kb-moreb'); return mb ? mb.textContent : null; }")
        ck("cap weitere zeigen", cap2 is not None and f"{tot - 60} ausgeblendet" in cap2, cap2)

        # Ring hält an, solange Kanban-Seite oder Log offen ist, und läuft auf der Mitschrift wieder (Gate 10.12., R3)
        page.evaluate("() => window.vhbGo(1)")
        _settle(page, 900)
        on_kb = page.evaluate("() => window.vhExpShouldRun()")
        page.evaluate("() => window.vhbOppTab && window.vhbOppTab('log')")
        _settle(page, 500)
        on_log = page.evaluate("() => window.vhExpShouldRun()")
        page.evaluate("() => { const x = document.querySelector('#vhb-ovh [data-a=\"x\"]'); if (x) x.click(); window.vhbGo(0); }")
        _settle(page, 900)
        on_tr = page.evaluate("() => window.vhExpShouldRun()")
        ck("ring hält bei Kanban und Log an, läuft auf der Mitschrift", not on_kb and not on_log and on_tr, [on_kb, on_log, on_tr])
        # 500-ms-Takt ohne Änderung liest kein Layout (Akku, Gate 10.12.): B-layout() läuft nicht, A misst in B nicht
        _settle(page, 1200)
        page.evaluate("""() => { const P = Element.prototype, c = window.__rd = { n: 0 };
          for (const m of ['getBoundingClientRect', 'getClientRects']) { const o = P[m]; P[m] = function () { c.n++; return o.apply(this, arguments); }; }
          for (const g of ['clientWidth', 'clientHeight', 'offsetHeight', 'offsetWidth']) {
            const d = Object.getOwnPropertyDescriptor(g.startsWith('client') ? Element.prototype : HTMLElement.prototype, g);
            Object.defineProperty(g.startsWith('client') ? Element.prototype : HTMLElement.prototype, g, { configurable: true, get() { c.n++; return d.get.call(this); } }); }
          window.__ln0 = window.vhbState().ln; }""")
        page.wait_for_timeout(2600)   # fünf Takte
        idle = page.evaluate("() => ({ ln: window.vhbState().ln - window.__ln0, reads: window.__rd.n })")
        ck("takt ohne Änderung: B-layout 0x", idle["ln"] == 0, idle)
        print(f"Takt ohne Änderung: {idle}")
        # Höhen ändern sich ohne Klassenwechsel am Kopf (zweizeilig), an der Wrap (Agent tritt bei: vh-agent-in + Inhalt) und an
        # den Tabs: ResizeObserver setzt --vhb-top/--vhb-bot nach, nichts überlappt (Review Team 10.12.)
        grow = page.evaluate("""async () => { const st = document.createElement('style'); st.id = '__grow';
          st.textContent = '#vhb-top{padding-bottom:44px !important} #vh-transcript-wrap{min-height:96px !important} #vhb-tabs{padding-top:18px !important}';
          document.head.appendChild(st); const w = document.getElementById('vh-transcript-wrap'), had = w.classList.contains('vh-agent-in'); w.classList.add('vh-agent-in');
          await new Promise(r => setTimeout(r, 400));
          const R = (id) => { const e = document.getElementById(id), r = e.getBoundingClientRect(); return { t: Math.round(r.top), b: Math.round(r.bottom), h: Math.round(r.height) }; };
          const o = { top: R('vhb-top'), pager: R('vhb-pager'), wrap: R('vh-transcript-wrap'), tabs: R('vhb-tabs') };
          o.ok = o.top.b <= o.pager.t && o.pager.b <= (o.wrap.h > 2 ? o.wrap.t : o.tabs.t) && (o.wrap.h <= 2 || o.wrap.b <= o.tabs.t);
          st.remove(); if (!had) w.classList.remove('vh-agent-in'); return o; }""")
        ck("höhe ohne Klassenwechsel: Kopf, Inhalt, Tabs überlappen nicht", grow["ok"], grow)
        _settle(page, 600)
        # Hintergrund-Ring = Lab-Ring (Experimental, Stil life), zentral, Bildschirmhöhe, halbe Auflösung, 10 fps still
        page.wait_for_function("() => { const f = document.getElementById('vh-exp-ring'); return f && f.contentWindow.__lab && f.contentWindow.__lab.api; }", timeout=20000)
        page.wait_for_timeout(2500)
        rg = page.evaluate("""() => { const f = document.getElementById('vh-exp-ring'), a = f.contentWindow.__lab.api, fit = window.vhExpFit();
          return { fit, ih: innerHeight, half: a.bgHalf ? a.bgHalf(true) : null, perf: a.perf(), cap: window.vhExpCapMs(),
            z: getComputedStyle(f).zIndex, run: window.vhExpShouldRun(), stored: localStorage.getItem('vh-exp-ring-v1') }; }""")
        ck("ring Lab-Ring zentral auf Bildschirmhöhe", rg["fit"]["d"] == rg["ih"] and abs(rg["fit"]["cy"] - rg["ih"] / 2) < 1 and rg["z"] == "-1", rg)
        ck("ring halbe Auflösung, 10 fps still", rg["half"] and rg["half"]["on"] and rg["half"]["dpr"] <= 1.0 and rg["cap"] > 90 and rg["perf"]["fps"] < 14, rg)
        st = page.evaluate("() => { const a = document.getElementById('vh-exp-ring').contentWindow.__lab.api; let s = null;"
                           " try { s = JSON.parse(localStorage.getItem('vh-exp-p-v1') || 'null'); } catch (_) {} return { lab: a.get('style'), saved: s && s.style }; }")
        ck("ring gespeicherter bzw. Standard-Stil gilt im Call", bool(st["saved"]) and st["lab"] == st["saved"], st)
        print(f"Ring-Stil im Call: {st}")
        gl = page.evaluate("() => ['vhb-top', 'vhb-tabs', 'vhb-dec'].map(id => [id, getComputedStyle(document.getElementById(id)).backdropFilter"
                           " || getComputedStyle(document.getElementById(id)).webkitBackdropFilter, getComputedStyle(document.getElementById(id)).backgroundColor,"
                           " document.documentElement.classList.contains('vhb-matte')])")
        ck("glas Blur aktiv (nicht matt)", all("blur" in (b or "") and not m for _, b, _c, m in gl), gl)
        print(f"Glas: {gl}")
        page.locator("#vhb-dec .vhb-dpk").tap() if not page.evaluate("() => document.getElementById('vhb-dec').classList.contains('vhb-open')") else None
        page.locator("#vhb-dec form input").tap()
        page.evaluate("() => { document.documentElement.classList.add('vhb-kbd'); }")   # Tastatur (headless ohne echte Tastatur)
        ck("ring Tastatur offen hält an", page.evaluate("() => !window.vhExpShouldRun()"))
        page.evaluate("() => { document.activeElement.blur(); document.documentElement.classList.remove('vhb-kbd'); }")
        _settle(page)
        if shot_dir:
            page.evaluate("() => window.vhbGo(0)")
            _settle(page)
            shot(page, "9-dunkel-mitschrift")
        # Kippen: Sensor einspeisen (headless ohne Gyroskop), Neigung geht ins WebGL des Lab-Rings, iframe bleibt ungedreht
        page.evaluate("() => { window.vhKipp._start(); window.vhKipp._feed({ alpha: 0, beta: 10, gamma: 0 }); }")
        page.wait_for_timeout(200)
        page.evaluate("() => window.vhKipp._feed({ alpha: 20, beta: 55, gamma: 30 })")
        page.wait_for_timeout(1500)
        kp = page.evaluate("() => { const f = document.getElementById('vh-exp-ring'); return { st: window.vhKipp.state(), tf: getComputedStyle(f).transform,"
                           " rig: f.contentWindow.__lab.api.get ? null : null }; }")
        tilt = abs(kp["st"]["ex"]) + abs(kp["st"]["ey"]) + abs(kp["st"]["ez"])
        ck("kipp Neigung im WebGL, iframe ungedreht", kp["st"]["on"] and tilt > 0.3 and kp["tf"] == "none", kp)
        shot(page, "12-gekippt")
        page.wait_for_timeout(7000)   # Öl: Zeitkonstante 0,45 s; headless unter Last weniger Bilder
        ck("kipp rAF steht eingeschwungen", not page.evaluate("() => window.vhKipp.state().raf"), page.evaluate("() => window.vhKipp.state()"))
        page.locator("#vhb-more").tap()
        _settle(page, 500)
        kt = page.evaluate("() => { const b = document.querySelector('#vhb-msec [data-a=\"kipp\"]'); return b ? [b.textContent, b.getAttribute('aria-checked')] : null; }")
        ck("kipp Schalter im Menü", bool(kt) and "Ring kippen" in kt[0], kt)
        page.keyboard.press("Escape")
        _settle(page)
        for theme in ("dunkel", "hell"):
            page.evaluate("(l) => document.body.classList.toggle('theme-light', l)", theme == "hell")
            _settle(page, 1800)   # Knöpfe haben transition: all 0.2s, unter Last länger
            c = page.evaluate(CONTRAST, TEXT_SEL)
            ci = page.evaluate(CONTRAST, ICON_SEL)
            ck(f"glas Text-Kontrast >= 4.5 ({theme})", c["worst"] >= 4.5, c)
            ck(f"glas Symbol-Kontrast >= 3 ({theme})", ci["worst"] >= 3, ci)
            print(f"Kontrast {theme}: Text schlechtester Wert {c['worst']} ({c['at']}), Symbole {ci['worst']} ({ci['at']})")
        page.evaluate("() => document.body.classList.remove('theme-light')")
        if shot_dir:
            page.evaluate("() => document.body.classList.add('theme-light')")
            _settle(page, 800)
            shot(page, "10-hell-mitschrift")
            page.evaluate("() => window.vhbGo(2)")
            _settle(page, 800)
            shot(page, "11-hell-kanban")
            page.evaluate("() => document.body.classList.remove('theme-light')")
        inv = page.evaluate(INV)   # spät im Lauf: operator.alive aus dem Setup ist längst > 20 s alt
        ck("einladung bleibt weg bei veraltetem alive (Inhabers Fall)", not inv["card"], inv)
        page.evaluate("() => document.getElementById('vhb-plus').click()")
        _settle(page, 600)
        inv2 = page.evaluate(INV)
        x = page.evaluate("() => { const x = document.querySelector('#vh-invite-banner .vhb-inv-x'); return !!x && x.getClientRects().length > 0; }")
        ck("+ holt Karte, Karte hat ✕", inv2["card"] and x, [inv2, x])
        page.evaluate("() => { const t = document.getElementById('vh-tuo-toast'); if (t) t.hidden = true; }")
        shot(page, "b-plus-karte-x")
        page.locator("#vh-invite-banner .vhb-inv-x").tap()
        _settle(page, 900)
        inv3 = page.evaluate(INV)
        key = page.evaluate("() => { try { return sessionStorage.getItem(window.vhbInvKey()); } catch (_) { return null; } }")
        ck("✕ blendet aus, sessionStorage pro Raum", not inv3["card"] and key == "off", [inv3, key])
        # Zurück -> "Auflegen und verlassen": legt auf UND verlässt die Call-Seite (Review Team 10.12.)
        page.evaluate("() => history.back()")
        _settle(page, 900)
        ck("leave Dialog offen", page.evaluate("() => !document.getElementById('vhb-leave').hidden"))
        page.keyboard.press("Tab")
        page.keyboard.press("Tab")
        page.keyboard.press("Tab")
        trap = page.evaluate("() => !!document.activeElement.closest('#vhb-leave')")
        ck("leave Tab-Falle im Dialog", trap, page.evaluate("() => document.activeElement.outerHTML.slice(0, 80)"))
        page.locator('#vhb-leave [data-a="leave"]').tap()
        try:
            page.wait_for_function("() => !location.pathname.startsWith('/r/')", timeout=6000)
            left = page.evaluate("() => location.href")
        except Exception as e:  # noqa: BLE001
            left = f"blieb auf {page.url} ({e!r:.60})"
        ck("leave verlässt die Call-Seite", "/r/" not in left, left)
        ctx.close()

        # Desktop unverändert
        dctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": 1280, "height": 800})
        dpage = dctx.new_page()
        dpage.on("console", on_console)
        dpage.on("pageerror", lambda e: errs.append(str(e)))
        _route(dpage)
        _setup(dpage, base)
        _settle(dpage, 1200)
        dk = dpage.evaluate("() => ({ b: document.documentElement.classList.contains('vhb'), phone: document.documentElement.classList.contains('vh-phone'),"
                            " vis: ['vhb-top', 'vhb-pager', 'vhb-tabs', 'vhb-dec'].filter(id => { const e = document.getElementById(id); return e && getComputedStyle(e).display !== 'none'; }) })")
        ck("desktop ohne B", not dk["b"] and not dk["phone"] and not dk["vis"], dk)
        if shot_dir:
            dpage.screenshot(path=str(Path(shot_dir) / "b-desktop-1280.png"))
        dctx.close()
        browser.close()
    srv.shutdown()
    ck("0 Console-Errors", not errs, f"{errs[:3]} ({nf[0]} lokale /api-404)")
    for name, good, detail in rows:
        print(f"{'PASS' if good else 'FAIL'} {name}: {'' if good else detail}")
    return 0 if all(r[1] for r in rows) else 1


if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else "/tmp/vh-mobile-b"
    Path(out).mkdir(parents=True, exist_ok=True)
    sys.exit(run(out))
