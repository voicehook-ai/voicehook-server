"""E2E (headless Chromium): Chip-Reihe der Call-Karte unter dem Ring (Produktentscheidung 07.10.).

  1. Leeres Transkript ohne Platzhalter ("Transkript: starte einen Call ..." weg, DE und EN).
  2. Chip "+ Füge deine KI dem Call hinzu" (EN "+ Add your AI to the call") in der Chip-Reihe,
     sanft pulsierender Glow. Schmal (<= 480 px) eigene Zeile über der Chip-Reihe, volle Breite,
     voller Text; erst bei 320 px kurz ("+ Deine KI hinzufügen" / "+ Add your AI"). Handy-Layout A
     (Chip-Reihe aus): eigene Zeile oben im Dock, volle Breite.
     Sichtbar, solange kein Operator-Agent da ist, aber nur wenn kein sichtbarer Knopf denselben
     Einladen-Ablauf auslöst (Entscheidung 07.10.): vor dem Call steht "Deine KI hinzufügen"
     (angemeldet und abgemeldet) -> Chip aus; im Call (Hauptknopf = Auflegen) -> Chip da.
     Klick = derselbe Ablauf wie "Agent einladen" (vor dem Call: #btn-vh-call, im Call:
     Einladen-Knopf kopiert das Schnipsel).
  Pill "+" (Produktentscheidung 07.10., ersetzt Punkt 2 auf dem Desktop): in der Chip-Reihe zwischen Delta-Chip
     und Mitschrift-Knopf eine gestrichelte Agenten-Pill mit pulsierendem "+" in der Agent-Sprecherfarbe
     (--vh-senior-ink, wie der Agent-Chip), Höhe wie die anderen Chips, aria-label/title
     "Weitere KI oder Mensch einladen". Sichtbar vor dem Call und im Call, solange kein Operator-Agent da ist;
     tritt einer bei, steht sein Chip davor und die Pill bleibt rechts daneben (Produktentscheidung 10.10.). Klick vor dem Call = #btn-vh-call (Raum anlegen),
     im Call = derselbe Raum: Einladungstext in die Zwischenablage, Einladung eingeblendet, Toast
     "Link in der Zwischenablage – füge einen weiteren Teilnehmer oder eine KI hinzu." Die KI-Zeile (#vh-pres-add) bleibt
     nur im Handy-Layout A.
  Zusatz 07.10.: Hauptknopf heißt "Deine KI hinzufügen" / "Add your AI", Zweck-Hinweis neu
  ("Sprich mit deiner KI. ..." / "Talk to your AI. ...").
  3. Delta-Chip ohne Text: nur ∆ mit je einer geraden Linie links und rechts auf halber Höhe,
     aria-label "Delta", title bleibt, Sprecher-Hervorhebung (.speak) wirkt weiter.
     Im Call Farbe/Deckkraft wie der Text des Chips "Du", Striche >= 1,5 px, Linien >= 10 px,
     Kontrast Linie gegen Chip-Grund >= 4.5:1 (Pixel aus dem Screenshot).

Je Viewport 1280 / 700 / 390 / 320 und je Theme dark / light, /api/* gemockt, livekit-client gefakt:
  fresh   frischer Load vor dem Call
  call    Klick auf den KI-Chip -> Call läuft, Einladung (Banner) offen, Chip bleibt;
          zweiter Klick im Call -> Einladen-Knopf meldet "kopiert"
  agent   Operator-Agent tritt bei (vh.role=agent + operator.alive) -> KI-Chip weg;
          Delta spricht -> Delta-Chip .speak
Gemessen: Chip-Reihe einzeilig, nichts ragt aus Reihe oder Viewport, Linien-y = Delta-Mitte ±1 px.
390 und 320 laufen als schmales Desktop-Fenster (Chip-Reihe sichtbar) und mit Handy-Emulation
(Layout A: keine Chip-Reihe, KI-Chip als volle Zeile im Dock; Reihen-Messung entfällt dort).
0 Console-Errors überall.

Lauf: python3 tests/e2e/chips_add_ai.py            (Exit 0 = grün)
      VH_WEB=/pfad/zu/main/web python3 tests/e2e/chips_add_ai.py   (Positivkontrolle: main ROT)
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
AGENT = "claude-mbp-ab12"
base.API["/api/invite-room"] = {"token": "t", "url": "wss://rtc.test", "room": base.SLUG, "identity": "host-x"}

ROW_JS = """() => {
  const row = document.getElementById('vh-presence'); const rr = row.getBoundingClientRect();
  const flat = [...row.children].flatMap(e => e.classList.contains('vh-pres-r') ? [...e.children] : [e]);
  const kids = flat.filter(e => getComputedStyle(e).display !== 'none' && !e.hidden)
    .map(e => { const r = e.getBoundingClientRect(); return { id: e.id || e.dataset.slot, l: r.left, r: r.right, t: r.top, b: r.bottom }; });
  return { row: { l: rr.left, r: rr.right, t: rr.top, b: rr.bottom, sw: row.scrollWidth, cw: row.clientWidth },
           vw: innerWidth, kids };
}"""

DELTA_JS = """() => {
  const c = document.querySelector('#vh-presence .vh-pres-chip[data-slot="voice-ai"]');
  const svg = c.querySelector('svg'); const ps = svg.querySelectorAll('path');
  const box = (e) => { const r = e.getBoundingClientRect(); return { l: r.left, r: r.right, t: r.top, b: r.bottom, cy: (r.top + r.bottom) / 2 }; };
  const lbl = c.querySelector('.vh-pres-label');
  const dot = c.querySelector('.vh-pres-dot');
  return { aria: c.getAttribute('aria-label'), title: c.title, text: c.innerText.trim(),
           lblShown: !!lbl && getComputedStyle(lbl).display !== 'none',
           chip: box(c), left: box(ps[0]), tri: box(ps[1]), right: box(ps[2]),
           cap: getComputedStyle(ps[0]).strokeLinecap, speak: c.classList.contains('speak'),
           filter: getComputedStyle(dot).filter, stroke: getComputedStyle(ps[0]).stroke,
           triStroke: getComputedStyle(ps[1]).stroke, sw: [...ps].map(x => getComputedStyle(x).strokeWidth),
           op: [getComputedStyle(c).opacity, getComputedStyle(dot).opacity],
           du: (() => { const u = document.querySelector('#vh-presence .vh-pres-chip[data-slot="user"]');
                        return { color: getComputedStyle(u.querySelector('.vh-pres-label')).color, op: getComputedStyle(u).opacity }; })(),
           dpr: devicePixelRatio };
}"""


def _add_state(page) -> dict:
    return page.evaluate("""() => { const b = document.getElementById('vh-pres-add');
      if (!b) return { exists: false };
      const st = getComputedStyle(b); const r = b.getBoundingClientRect();
      return { exists: true, shown: !b.hidden && st.display !== 'none' && r.width > 0, text: b.innerText.trim(),
               anim: st.animationName, shadow: st.boxShadow, h: r.height }; }""")


PLUS_JS = """() => {
  const p = document.getElementById('vh-pres-plus'); const row = document.getElementById('vh-presence');
  if (!p) return { exists: false };
  const box = (e) => { const r = e.getBoundingClientRect(); return { l: r.left, r: r.right, t: r.top, b: r.bottom, h: r.height, w: r.width }; };
  const vis = (e) => !e.hidden && getComputedStyle(e).display !== 'none' && e.getBoundingClientRect().width > 0;
  const probe = document.createElement('span'); probe.style.color = 'var(--vh-senior-ink)'; row.appendChild(probe);
  const ink = getComputedStyle(probe).color; probe.remove();
  const st = getComputedStyle(p); const svg = p.querySelector('svg');
  const kids = [...row.children].flatMap(e => e.classList.contains('vh-pres-r') ? [...e.children] : [e])
    .filter(vis).map(e => e.id || e.dataset.slot);
  const chip = (s) => row.querySelector('.vh-pres-chip[data-slot="' + s + '"]');
  const ag = [...row.querySelectorAll('.vh-pres-chip[data-slot="agent"]')].filter(vis);
  return { exists: true, shown: vis(p), box: box(p), svg: box(svg), aria: p.getAttribute('aria-label'), title: p.title,
           tag: p.tagName, tab: p.tabIndex, color: st.color, ink, bstyle: st.borderTopStyle, bcolor: st.borderTopColor,
           anim: getComputedStyle(svg).animationName, kids, user: box(chip('user')), delta: box(chip('voice-ai')),
           agent: ag.length ? box(ag[0]) : null, tr: box(document.getElementById('vh-tr-ctl')), dpr: devicePixelRatio };
}"""
PLUS_ARIA = {"de": "Weitere KI oder Mensch einladen", "en": "Invite another AI or person"}
TOAST_OK = {"de": "Link in der Zwischenablage – füge einen weiteren Teilnehmer oder eine KI hinzu.", "en": "Link copied – add another person or an AI."}


def _rgb(css: str) -> tuple[int, int, int]:
    """rgb()/rgba() oder color(srgb r g b [/ a]) -> 0..255."""
    import re
    if css.startswith("color(srgb"):
        v = [float(x) for x in re.findall(r"[\d.]+", css)[:3]]
        return tuple(round(x * 255) for x in v)  # type: ignore[return-value]
    v = [float(x) for x in re.findall(r"[\d.]+", css)[:3]]
    return tuple(round(x) for x in v)  # type: ignore[return-value]


def _plus_ok(page, tag: str, lang: str) -> tuple[str, dict]:
    """Pill + sichtbar, Lage, Höhe, Barrierefreiheit, Farbe (berechnet und Pixel)."""
    from io import BytesIO

    from PIL import Image
    p = page.evaluate(PLUS_JS)
    assert p.get("exists") and p["shown"], f"{tag}: Pill + fehlt {p}"
    assert p["tag"] == "BUTTON" and p["tab"] == 0, f"{tag}: Pill nicht tastaturbedienbar {p['tag']}/{p['tab']}"
    assert p["aria"] == PLUS_ARIA[lang] and p["title"] == PLUS_ARIA[lang], f"{tag}: aria/title {p['aria']!r}/{p['title']!r}"
    k = p["kids"]
    i = k.index("vh-pres-plus")
    assert k[i - 1] in ("voice-ai", "agent") and k[i + 1] == "vh-tr-ctl", f"{tag}: Reihenfolge {k}"
    b, d, u, tr = p["box"], p["delta"], p["user"], p["tr"]
    assert b["l"] > d["r"] and tr["l"] > b["r"], f"{tag}: Pill nicht zwischen Delta und Mitschrift {p}"
    assert abs(b["h"] - u["h"]) <= 0.5 and abs(b["h"] - d["h"]) <= 0.5, f"{tag}: Höhe Pill {b['h']} vs Du {u['h']} / Delta {d['h']}"
    assert p["color"] == p["ink"], f"{tag}: Pill-Farbe {p['color']} != Agent-Sprecherfarbe {p['ink']}"
    assert p["bstyle"] == "dashed", f"{tag}: Rand {p['bstyle']}"
    reduced = page.evaluate("matchMedia('(prefers-reduced-motion: reduce)').matches")
    assert p["anim"] == ("none" if reduced else "vh-plus-pulse"), f"{tag}: Puls {p['anim']} (reduced={reduced})"
    ink = _rgb(p["ink"])
    assert _rgb(p["bcolor"]) == ink, f"{tag}: Randfarbe {p['bcolor']} nicht aus {p['ink']}"
    # Pixel: Puls auf Vollton anhalten, dann Kreuzmitte und Randstriche messen
    page.evaluate("() => document.getAnimations().forEach(a => { if (a.animationName === 'vh-plus-pulse') { a.pause(); a.currentTime = 0; } })")
    page.mouse.move(2, 2)
    img = Image.open(BytesIO(page.screenshot())).convert("RGB")
    page.evaluate("() => document.getAnimations().forEach(a => { if (a.animationName === 'vh-plus-pulse') a.play(); })")
    z = p["dpr"]
    sv = p["svg"]
    cx, cy = int((sv["l"] + sv["r"]) / 2 * z), int((sv["t"] + sv["b"]) / 2 * z)
    dist = lambda a, c: max(abs(x - y) for x, y in zip(a, c, strict=True))  # noqa: E731
    plus_px = min((img.getpixel((cx + dx, cy + dy)) for dx in (-1, 0, 1) for dy in (-1, 0, 1)), key=lambda q: dist(q, ink))
    assert dist(plus_px, ink) <= 12, f"{tag}: + Pixel {plus_px} != Agent-Farbe {ink}"
    y_line, y_in = int((b["t"] + 0.5) * z), int((b["t"] + 2.5) * z)
    xs = range(int((b["l"] + 12) * z), int((b["r"] - 12) * z))
    devs = []
    for x in xs:
        bg, px = img.getpixel((x, y_in)), img.getpixel((x, y_line))
        want = tuple(round(0.7 * c + 0.3 * g) for c, g in zip(ink, bg, strict=True))
        devs.append((dist(px, bg), dist(px, want), px, want))
    on = [x for x in devs if x[0] > 25]
    off = [x for x in devs if x[0] <= 6]
    assert on and off, f"{tag}: Rand nicht gestrichelt (an {len(on)}, aus {len(off)})"
    worst = max(on, key=lambda x: x[1])
    assert worst[1] <= 22, f"{tag}: Randstrich {worst[2]} != 70 % Agent-Farbe {worst[3]}"
    return (f"Pill {b['w']:.1f}x{b['h']:.1f} (Du {u['h']:.1f}, Delta {d['h']:.1f}), x {b['l']:.1f}..{b['r']:.1f} zwischen "
            f"Delta ..{d['r']:.1f} und Mitschrift {tr['l']:.1f}.., Farbe {p['ink']} = + Pixel {plus_px}, "
            f"Rand dashed {len(on)}/{len(devs)} px Strich, Abw. max {worst[1]}, Puls {p['anim']}"), p


def _clip(page) -> str:
    return page.evaluate("() => navigator.clipboard.readText()")


def _toast_ok(page, tag: str, lang: str) -> None:
    js = "() => { const t = document.getElementById('vh-tuo-toast'); return !t.hidden && t.getClientRects().length > 0 ? t.innerText.trim() : null; }"
    try:
        _wait(page, lambda: page.evaluate(js) == TOAST_OK[lang], what=f"{tag}: Toast")
    except AssertionError:
        raise AssertionError(f"{tag}: Toast {page.evaluate(js)!r} statt {TOAST_OK[lang]!r}") from None


def _row_ok(page, tag: str) -> str:
    g = page.evaluate(ROW_JS)
    row, kids = g["row"], g["kids"]
    assert kids, f"{tag}: Chip-Reihe leer"
    add = next((k for k in kids if k["id"] == "vh-pres-add"), None)
    own = ""
    if add and g["vw"] <= 480:  # eigene Zeile über den Chips, volle Breite der Reihe
        kids = [k for k in kids if k is not add]
        assert abs(add["l"] - row["l"]) <= 1 and abs(add["r"] - row["r"]) <= 1, f"{tag}: KI-Chip nicht volle Breite {add} {row}"
        assert all(add["b"] <= k["t"] + 0.5 for k in kids), f"{tag}: KI-Chip nicht über der Chip-Reihe {add} {kids}"
        own = f"; KI-Chip eigene Zeile {add['r'] - add['l']:.1f} px breit (Reihe {row['r'] - row['l']:.1f})"
    assert row["sw"] <= row["cw"] + 1, f"{tag}: Reihe läuft über (scrollWidth {row['sw']} > {row['cw']})"
    # Pill "+" darf mit Agenten in der rechten Spalte umbrechen (Produktentscheidung 10.10.: immer sichtbar;
    # bei 320 passt sie nicht neben den Agenten-Chip), alles andere bleibt einzeilig
    first_t = min(k["t"] for k in kids)
    kids = [k for k in kids if not (k["id"] == "vh-pres-plus" and k["t"] > first_t + 1
                                    and any(x["id"] == "agent" for x in kids))]
    tops = {round(k["t"]) for k in kids}
    mids = [(k["t"] + k["b"]) / 2 for k in kids]
    assert max(mids) - min(mids) <= 1.5, f"{tag}: Umbruch (Mitten {mids})"
    for k in kids:
        assert k["l"] >= row["l"] - 0.5 and k["r"] <= row["r"] + 0.5, f"{tag}: {k['id']} ragt aus der Reihe {k} {row}"
        assert k["l"] >= 0 and k["r"] <= g["vw"] + 0.5, f"{tag}: {k['id']} außerhalb Viewport {k}"
    span = (min(k["l"] for k in kids), max(k["r"] for k in kids))
    return f"Reihe {len(kids)} Elemente, x {span[0]:.1f}..{span[1]:.1f} von {g['vw']}, 1 Zeile (tops {sorted(tops)}){own}"


def _delta_ok(page, tag: str) -> tuple[str, dict]:
    d = page.evaluate(DELTA_JS)
    assert d["aria"] == "Delta", f"{tag}: aria-label {d['aria']!r}"
    assert d["title"], f"{tag}: title fehlt"
    assert d["text"] == "", f"{tag}: Delta-Chip zeigt Text {d['text']!r}"
    assert not d["lblShown"], f"{tag}: Delta-Label sichtbar"
    assert d["cap"] == "butt", f"{tag}: Linienende {d['cap']} statt butt"
    dl, dr = d["left"]["cy"] - d["tri"]["cy"], d["right"]["cy"] - d["tri"]["cy"]
    assert abs(dl) <= 1 and abs(dr) <= 1, f"{tag}: Linien nicht mittig (links {dl:+.2f}, rechts {dr:+.2f})"
    assert d["left"]["r"] <= d["tri"]["l"] + d["tri"]["r"] - d["tri"]["l"] and d["left"]["l"] < d["tri"]["l"], f"{tag}: linke Linie {d}"
    assert d["right"]["r"] > d["tri"]["r"], f"{tag}: rechte Linie {d}"
    assert d["left"]["l"] >= d["chip"]["l"] and d["right"]["r"] <= d["chip"]["r"], f"{tag}: Linien ragen aus dem Chip"
    ll, lr = d["left"]["r"] - d["left"]["l"], d["right"]["r"] - d["right"]["l"]
    assert ll >= 9.9 and lr >= 9.9, f"{tag}: Linien zu kurz ({ll:.2f}/{lr:.2f} px, Soll >= 10)"
    assert all(float(w.rstrip("px")) >= 1.5 for w in d["sw"]), f"{tag}: Strichstärke {d['sw']}"
    return (f"Delta-Mitte y={d['tri']['cy']:.2f}, Linien {dl:+.2f}/{dr:+.2f} px, je {ll:.2f}/{lr:.2f} px lang, "
            f"Strich {d['sw'][0]}, Chip {d['chip']['r'] - d['chip']['l']:.1f}x{d['chip']['b'] - d['chip']['t']:.1f}"), d


def _lum(rgb) -> float:
    def ch(v):
        v = v / 255
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    r, g, b = rgb[:3]
    return 0.2126 * ch(r) + 0.7152 * ch(g) + 0.0722 * ch(b)


def _contrast(a, b) -> float:
    la, lb = sorted((_lum(a), _lum(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def _delta_color_ok(page, tag: str) -> str:
    """Im Call, Delta spricht nicht: Farbe/Deckkraft wie Chip "Du", Kontrast Linie vs. Chip-Grund >= 4.5:1."""
    from io import BytesIO

    from PIL import Image
    d = page.evaluate(DELTA_JS)
    assert not d["speak"], f"{tag}: Delta spricht schon"
    assert d["stroke"] == d["du"]["color"] and d["triStroke"] == d["du"]["color"], \
        f"{tag}: Delta {d['stroke']} / {d['triStroke']} != Du-Text {d['du']['color']}"
    assert d["op"] == ["1", "1"] and d["du"]["op"] == "1", f"{tag}: Deckkraft Delta {d['op']} Du {d['du']['op']}"
    img = Image.open(BytesIO(page.screenshot())).convert("RGB")
    k = d["dpr"]
    best = 0.0
    for side in ("left", "right"):
        bx = d[side]
        x, y = int((bx["l"] + bx["r"]) / 2 * k), int(d["tri"]["cy"] * k)
        bg = img.getpixel((x, int((d["chip"]["t"] + 3.5) * k)))
        line = max((img.getpixel((x + dx, y + dy)) for dx in (-1, 0, 1) for dy in (-1, 0, 1)), key=lambda p: _contrast(p, bg))
        c = _contrast(line, bg)
        assert c >= 4.5, f"{tag}: Kontrast {side} {c:.2f}:1 < 4.5 (Linie {line}, Grund {bg})"
        best = c if not best else min(best, c)
    return f"Delta/Linien {d['stroke']} = Du-Text, Deckkraft 1, Kontrast min {best:.1f}:1"


def _empty_ok(page, tag: str) -> None:
    t = page.evaluate("""() => { const e = document.getElementById('vh-transcript-empty');
      const tr = document.getElementById('vh-transcript');
      return { txt: e ? e.textContent : null, shown: !!e && getComputedStyle(e).display !== 'none',
               all: tr ? tr.innerText : '' }; }""")
    assert not t["txt"], f"{tag}: Platzhalter-Text {t['txt']!r}"
    assert not t["shown"], f"{tag}: leerer Platzhalter nimmt Platz ein"
    assert "starte einen Call" not in t["all"] and "start a call" not in t["all"], f"{tag}: Platzhalter im Transkript"


PURPOSE = {"de": "Sprich mit deiner KI. Füge sie dem Call hinzu, dann hört sie zu und antwortet dir per Stimme.",
           "en": "Talk to your AI. Add it to the call, then it listens and answers you by voice."}
CALL = {"de": "In 30 s mit deinem Agenten sprechen", "en": "Talk to your agent in 30 s"}


def _texts_ok(page, tag: str, lang: str) -> None:
    t = page.evaluate("""() => ({ p: (document.querySelector('#vh-purpose p') || {}).textContent || '',
      x: !!document.getElementById('vh-purpose-x'),
      c: (document.querySelector('#btn-vh-call .lbl') || {}).textContent || '' })""")
    assert t["p"].strip() == PURPOSE[lang], f"{tag}: Zweck-Hinweis {t['p']!r}"
    assert t["x"], f"{tag}: Schließen-Knopf fehlt"
    assert t["c"].strip() == CALL[lang], f"{tag}: Hauptknopf {t['c']!r}"


def _phone(page, tag: str, name: str, lang: str, errors: list, logged_in: bool = True) -> list[tuple[str, bool, str]]:
    """Layout A: KI-Chip als eigene volle Zeile oben im Dock, Chip-Reihe bleibt aus."""
    def geo():
        return page.evaluate("""() => { const b = document.getElementById('vh-pres-add'); const w = document.getElementById('vh-transcript-wrap');
          const r = b.getBoundingClientRect(), wr = w.getBoundingClientRect(); const st = getComputedStyle(b);
          const sib = [...w.children].filter(e => e !== b && getComputedStyle(e).display !== 'none' && e.getBoundingClientRect().height > 0);
          const first = sib.length ? sib.map(e => e.getBoundingClientRect().top).reduce((a, c) => Math.min(a, c)) : null;
          return { inWrap: b.parentNode === w, shown: !b.hidden && st.display !== 'none' && r.width > 0, l: r.left, r: r.right, t: r.top, b: r.bottom,
                   wl: wr.left, wr: wr.right, vw: innerWidth, text: b.innerText.trim(), anim: st.animationName, first,
                   presHidden: getComputedStyle(document.getElementById('vh-presence')).display === 'none' }; }""")
    g = geo()
    assert not page.evaluate("() => { const p = document.getElementById('vh-pres-plus'); return !!p && p.getClientRects().length > 0; }"), \
        f"{tag}: Pill + im Handy-Layout sichtbar"
    # vor dem Call: Knopf "Deine KI hinzufügen" sichtbar (an- und abgemeldet) -> Chip aus; erst im Call
    assert not g["shown"], f"{tag}: KI-Chip vor dem Call doppelt zum Knopf {g}"
    _shot(page, f"{name}-a-fresh")
    if SHOTS and "-dark-de-handy-" in name and g["vw"] in (390, 320):
        page.screenshot(path=str(Path(SHOTS) / f"clarity-{g['vw']}-{'angemeldet' if logged_in else 'abgemeldet'}.png"))
    page.click("#btn-vh-call")
    page.wait_for_function("() => window.lkRoom && window.lkRoom.state === 'connected'", timeout=10000)
    time.sleep(0.6)
    g = geo()
    want = ("+ Deine KI hinzufügen" if lang == "de" else "+ Add your AI") if g["vw"] <= 360 else \
           ("+ Füge deine KI dem Call hinzu" if lang == "de" else "+ Add your AI to the call")
    assert g["inWrap"] and g["shown"], f"{tag}: KI-Chip fehlt im Dock {g}"
    assert g["text"] == want, f"{tag}: KI-Chip-Text {g['text']!r} statt {want!r}"
    assert abs(g["l"] - g["wl"]) <= 1 and abs(g["r"] - g["wr"]) <= 1, f"{tag}: KI-Chip nicht volle Breite {g}"
    assert g["b"] - g["t"] >= 44 - 0.5, f"{tag}: Touch-Ziel {g['b'] - g['t']:.1f} px < 44"
    assert g["first"] is None or g["b"] <= g["first"] + 0.5, f"{tag}: KI-Chip nicht oberste Zeile {g}"
    assert g["l"] >= 0 and g["r"] <= g["vw"] + 0.5 and g["presHidden"], f"{tag}: Layout {g}"
    msg = f"im Call Dock-Zeile {g['r'] - g['l']:.1f}x{g['b'] - g['t']:.1f} px von {g['vw']}, Text {g['text']!r}, oberste Zeile"
    page.click("#vh-pres-add")  # im Call: Einladen-Knopf (Schnipsel kopieren), nicht Auflegen
    _wait(page, lambda: page.evaluate("() => document.getElementById('vh-invite-btn').classList.contains('copied')"),
          what="Klick auf KI-Zeile im Call ohne Wirkung")
    assert page.evaluate("() => window.lkRoom.state === 'connected'"), "Klick im Call hat aufgelegt"
    _empty_ok(page, f"{tag}/call")
    assert geo()["shown"], f"{tag}: KI-Chip im Call ohne Agent weg"
    _shot(page, f"{name}-b-call")
    _join_agent(page)
    _wait(page, lambda: not geo()["shown"], what="KI-Chip bleibt nach Agent-Beitritt (Handy)")
    time.sleep(0.4)
    _shot(page, f"{name}-c-agent")
    assert not errors, f"Console-Errors: {errors}"
    return [(f"{tag}/layout-a", True, f"vor dem Call aus; {msg}; Klick -> Schnipsel kopiert; weg nach Agent-Beitritt")]


def _shot(page, name: str) -> None:
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(SHOTS) / f"{name}.png"))


def _join_agent(page) -> None:
    page.evaluate("""(id) => { const r = window.lkRoom;
      const p = { identity: id, name: 'Claude', attributes: { 'vh.role': 'agent', 'vh.name': 'Claude', 'vh.model': 'opus-5-5' },
                  kind: 'STANDARD', trackPublications: new Map(), audioTrackPublications: new Map() };
      r.remoteParticipants.set(id, p); r.numParticipants = r.remoteParticipants.size + 1;
      r.emit('ParticipantConnected', p);
      r.emit('DataReceived', new TextEncoder().encode(JSON.stringify({ alive: true })), p, 0, 'operator.alive'); }""", AGENT)


def _wait(page, fn, limit_s: float = 4.0, what: str = "") -> None:
    t0 = time.monotonic()
    while time.monotonic() - t0 < limit_s:
        if fn():
            return
        time.sleep(0.05)
    raise AssertionError(f"Timeout: {what}")


def run(browser, srv_base: str, label: str, ctx_args: dict, theme: str, lang: str, resize: dict | None,
        phone: bool, logged_in: bool = True) -> list[tuple[str, bool, str]]:
    tag = f"{label}/{theme}/{lang}" + ("/handy" if phone else "") + ("" if logged_in else "/abgemeldet")
    ctx = browser.new_context(locale="de-DE" if lang == "de" else "en-US",
                              permissions=["microphone", "clipboard-read", "clipboard-write"], **ctx_args)
    ctx.add_init_script(f"try {{ localStorage.setItem('vh-theme-v1', '{theme}'); localStorage.setItem('vh-seen-v1', '1');"
                        " } catch (_) {}")
    base._route(ctx, {"logged_in": logged_in})
    hits: list[str] = []
    ctx.on("request", lambda r: hits.append(r.url.split("?")[0].rsplit("/", 2)[-1]) if "/api/invite-room" in r.url else None)
    page = ctx.new_page()
    errors: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    out: list[tuple[str, bool, str]] = []
    step = "load"
    try:
        page.goto(srv_base + "/")
        page.wait_for_function("() => window.vhMeReady === true", timeout=10000)
        if resize:
            page.set_viewport_size(resize)
        time.sleep(0.6)
        name = f"{label}-{theme}-{lang}" + ("-handy" if phone else "") + ("-angemeldet" if logged_in else "-abgemeldet")

        step = "fresh"
        _empty_ok(page, tag)
        _texts_ok(page, tag, lang)
        if phone:
            return _phone(page, tag, name, lang, errors, logged_in)
        a = _add_state(page)
        assert a.get("exists"), "KI-Chip fehlt"
        first = page.evaluate("() => document.body.classList.contains('vh-first-visit')")
        assert first == (not logged_in), f"vh-first-visit={first} bei angemeldet={logged_in}"
        # Desktop: die Pill + ersetzt die KI-Zeile; vor dem Call schon da.
        # Regression (Produktentscheidung 07.10.): die Pill bleibt sichtbar, AUCH wenn unten "Deine KI hinzufügen"
        # steht. Die #179-Regel "aus, wenn Knopf sichtbar" gilt nur für die Handy-Zeile.
        assert not a["shown"], f"KI-Zeile auf dem Desktop sichtbar: {a}"
        assert page.evaluate("() => { const c = document.getElementById('btn-vh-call');"
                             " return c.getClientRects().length > 0 && !c.classList.contains('on'); }"), \
            f"{tag}: Knopf Deine KI hinzufügen vor dem Call nicht sichtbar"
        assert page.evaluate(PLUS_JS)["shown"], f"{tag}: Pill + vor dem Call verschwunden (Knopf Deine KI hinzufügen sichtbar)"
        pmsg, _ = _plus_ok(page, f"{tag}/fresh", lang)
        row = _row_ok(page, f"{tag}/fresh")
        dmsg, _ = _delta_ok(page, f"{tag}/fresh")
        _shot(page, f"{name}-a-fresh")
        out.append((f"{tag}/fresh", True, f"KI-Zeile aus; {pmsg}; {row}; {dmsg}"))

        step = "call"
        page.evaluate("() => navigator.clipboard.writeText('')")
        page.focus("#vh-pres-plus")
        page.keyboard.press("Enter")  # Tastatur: Enter auf der Pill
        page.wait_for_function("() => window.lkRoom && window.lkRoom.state === 'connected'", timeout=10000)
        _wait(page, lambda: page.evaluate("() => { const b = document.getElementById('vh-invite-banner');"
                                          " return !!b && !b.hidden && !!b.querySelector('#vh-invite-msg'); }"),
              what="Einladung (Banner) nach Start")
        assert hits, "Start hat /api/invite-room nicht aufgerufen"
        assert page.evaluate("() => document.getElementById('btn-vh-call').classList.contains('on')"), "Call-Knopf nicht im Call"
        _toast_ok(page, f"{tag}/call", lang)
        msg = page.evaluate("() => document.getElementById('vh-invite-msg').textContent")
        clip = _clip(page)
        assert clip == msg and f"/r/{base.SLUG}" in clip and "Skill:" in clip, f"Zwischenablage {clip!r} != Einladung {msg!r}"
        time.sleep(0.5)
        _shot(page, f"{name}-b-call-toast")
        assert not _add_state(page)["shown"], "KI-Zeile im Call auf dem Desktop sichtbar"
        pmsg, _ = _plus_ok(page, f"{tag}/call", lang)
        _empty_ok(page, f"{tag}/call")
        row = _row_ok(page, f"{tag}/call")
        cmsg = _delta_color_ok(page, f"{tag}/call")
        # zweiter Klick im Call: derselbe Raum, kein neuer, nicht Auflegen
        n_hits = len(hits)
        page.evaluate("() => { navigator.clipboard.writeText(''); document.getElementById('vh-tuo-toast').hidden = true; }")
        page.click("#vh-pres-plus")
        _toast_ok(page, f"{tag}/call2", lang)
        _wait(page, lambda: _clip(page) == msg, what="Zwischenablage nach Klick im Call")
        assert len(hits) == n_hits, "Klick im Call hat einen neuen Raum angelegt"
        assert page.evaluate("() => window.lkRoom.state === 'connected'"), "Klick im Call hat aufgelegt"
        assert page.evaluate("() => !document.getElementById('vh-invite-banner').hidden"), "Einladung im Call nicht eingeblendet"
        # Zwischenablage blockiert: Toast mit Knopf "Kopieren"; Klick darauf kopiert und meldet Erfolg
        page.evaluate("""() => { const c = navigator.clipboard; window.__vhWT = c.writeText.bind(c);
          c.writeText = () => Promise.reject(new DOMException('blocked', 'NotAllowedError'));
          window.__vhEC = document.execCommand; document.execCommand = () => false;
          document.getElementById('vh-tuo-toast').hidden = true; }""")
        page.click("#vh-pres-plus")
        _wait(page, lambda: page.evaluate("() => !!document.querySelector('#vh-tuo-toast:not([hidden]) .vh-toast-act')"),
              what="Toast ohne Kopieren-Knopf bei blockierter Zwischenablage")
        act = page.evaluate("() => document.querySelector('#vh-tuo-toast .vh-toast-act').textContent")
        assert act == {"de": "Kopieren", "en": "Copy"}[lang], f"{tag}: Toast-Knopf {act!r}"
        _shot(page, f"{name}-b-call-blocked")
        page.evaluate("() => { navigator.clipboard.writeText = window.__vhWT; document.execCommand = window.__vhEC;"
                      " navigator.clipboard.writeText(''); }")
        page.click("#vh-tuo-toast .vh-toast-act")
        _toast_ok(page, f"{tag}/blocked-copy", lang)
        _wait(page, lambda: _clip(page) == msg, what="Kopieren-Knopf im Toast kopiert nicht")
        _shot(page, f"{name}-b-call")
        out.append((f"{tag}/call", True, f"Blockiert -> Toast-Knopf {act!r} kopiert; Enter auf Pill -> /api/invite-room, Einladung offen, Toast, Zwischenablage = Einladung "
                    f"({len(clip)} Zeichen); Klick im Call -> gleicher Raum, Zwischenablage + Toast; {pmsg}; {cmsg}; {row}"))
        return _agent_step(page, tag, name, out, errors)
    except Exception as e:  # noqa: BLE001
        out.append((f"{tag}/{step}", False, f"{e} | console={errors}"))
    finally:
        ctx.close()
    return out


def _agent_step(page, tag, name, out, errors):
    before = page.evaluate(PLUS_JS)["box"]
    _join_agent(page)
    _wait(page, lambda: page.evaluate("() => { const c = document.querySelector('#vh-presence .vh-pres-chip[data-slot=\"agent\"]');"
                                      " return getComputedStyle(c).display !== 'none'; }"), what="Agent-Chip nicht sichtbar")
    assert not _add_state(page)["shown"], "KI-Zeile nach Agent-Beitritt sichtbar"
    p = page.evaluate(PLUS_JS)
    ag = p["agent"]
    # Regel 10.10. (Inhaber): Pill bleibt, direkt rechts neben dem Agenten-Chip (weitere einladen)
    assert p["shown"], "Pill + nach Agent-Beitritt verschwunden"
    k = p["kids"]
    assert ag and k[k.index("vh-tr-ctl") - 1] == "vh-pres-plus" and k[k.index("vh-pres-plus") - 1] == "agent" \
        and k[k.index("agent") - 1] == "voice-ai", f"Reihenfolge nach Beitritt {k}"
    # schmal (320/390 als Desktop-Fenster): passt die Pill nicht mehr neben den Chip, bricht sie
    # in der rechten Spalte in die nächste Zeile um (direkt darunter)
    beside = ag["r"] <= p["box"]["l"] and p["box"]["t"] < ag["b"]
    below = p["box"]["t"] >= ag["b"] - 0.5 and abs(p["box"]["l"] - ag["l"]) <= 0.5
    assert p["delta"]["r"] < ag["l"] and (beside or below) and p["box"]["r"] < p["tr"]["l"], \
        f"Agent-Chip/Pill nicht zwischen Delta und Mitschrift {p}"
    assert abs(ag["h"] - before["h"]) <= 0.5, f"Höhe Agent-Chip {ag['h']} != Pill {before['h']}"
    swap = (f"Agent-Chip {ag['w']:.1f}x{ag['h']:.1f}, Pill bleibt rechts daneben")
    assert page.evaluate("() => window.lkRoom._agentJoin('agent-AJ_d1') && true")
    page.evaluate("() => { const r = window.lkRoom; r.emit('ActiveSpeakersChanged', [r.remoteParticipants.get('agent-AJ_d1')]); }")
    time.sleep(0.4)
    dmsg, d = _delta_ok(page, f"{tag}/agent")
    assert d["speak"], "Delta-Chip ohne .speak, obwohl Delta spricht"
    assert "drop-shadow" in d["filter"], f"Delta-Glow fehlt: {d['filter']}"
    assert d["stroke"] == d["triStroke"], f"Linienfarbe {d['stroke']} != Delta {d['triStroke']}"
    row = _row_ok(page, f"{tag}/agent")
    _shot(page, f"{name}-c-agent")
    assert not errors, f"Console-Errors: {errors}"
    out.append((f"{tag}/agent", True, f"{swap}, Delta .speak (Glow, Linien in Sprecherfarbe {d['stroke']}); {dmsg}; {row}"))
    return out


def main() -> int:
    srv, srv_base = base._serve()
    phone = {"device_scale_factor": 3, "is_mobile": True, "has_touch": True,
             "user_agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
                           "(KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"}
    desk = {"viewport": {"width": 1280, "height": 800}, "device_scale_factor": 2}
    results = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        for theme in ("dark", "light"):
            for lang in ("de", "en"):
                results += run(browser, srv_base, "1280", desk, theme, lang, None, False)
                # 700: schmales Desktop-Fenster (Chip-Reihe sichtbar)
                results += run(browser, srv_base, "700", desk, theme, lang, {"width": 700, "height": 800}, False)
            # 390/320 als schmales Desktop-Fenster: beim Laden breit (kein Layout A), dann schmal gezogen
            results += run(browser, srv_base, "390", desk, theme, "de", {"width": 390, "height": 844}, False)
            results += run(browser, srv_base, "320", desk, theme, "de", {"width": 320, "height": 640}, False)
            results += run(browser, srv_base, "390", {"viewport": {"width": 390, "height": 844}, **phone}, theme, "de", None, True)
            results += run(browser, srv_base, "320", {"viewport": {"width": 320, "height": 640}, **phone}, theme, "de", None, True)
        results += run(browser, srv_base, "320", desk, "dark", "en", {"width": 320, "height": 640}, False)
        results += run(browser, srv_base, "390", {"viewport": {"width": 390, "height": 844}, **phone}, "dark", "en", None, True)
        results += run(browser, srv_base, "1280", {**desk, "reduced_motion": "reduce"}, "dark", "de", None, False, False)
        # abgemeldet: zusätzlich "Mit Delta sprechen"; "Deine KI hinzufügen" bleibt sichtbar -> Chip auch hier aus
        for theme in ("dark", "light"):
            results += run(browser, srv_base, "1280", desk, theme, "de", None, False, False)
            # idle nach frischem Laden, abgemeldet, schmales Desktop-Fenster: Pill + muss da sein
            results += run(browser, srv_base, "700", desk, theme, "de", {"width": 700, "height": 800}, False, False)
            results += run(browser, srv_base, "390", {"viewport": {"width": 390, "height": 844}, **phone}, theme, "de", None, True, False)
            results += run(browser, srv_base, "320", {"viewport": {"width": 320, "height": 640}, **phone}, theme, "de", None, True, False)
        results += run(browser, srv_base, "320", desk, "dark", "de", {"width": 320, "height": 640}, False, False)
        browser.close()
    srv.shutdown()
    ok = all(r[1] for r in results)
    for name, good, detail in results:
        print(f"{'PASS' if good else 'FAIL'} {name}: {detail}")
    print("GRUEN" if ok else "ROT")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
