"""E2E Join-Moment und kompakte Mitschrift (Produktentscheidung 08.10.2026, Aufnahme join.mov).

Befund im Video: Claude sprach ~11 s, bevor sein Chip kam; die Einladung klappte erst mit dem
Chip ein (Chip wartete auf das erste operator.alive, Takt 10 s). Und "normal" (kompakt) füllte
den ganzen Bildschirm, weil ein vor dem Call aufgeklapptes Modus-Detail (Normal/Live) das
Panel im Call weiter wachsen ließ (body.vh-wrap-grow), obwohl die Modus-Zeile im Call
unsichtbar ist.

Je Viewport 1280 und 390 (schmales Desktop-Fenster), gemockter LiveKit-Raum:
  join      Operator tritt bei, OHNE Audio-Track und OHNE Lebenszeichen -> Chip < 500 ms
            sichtbar ("verbindet": Desktop-Chip mit ruhigem Delta, seit Punkt 13 ohne Ladekreis;
            Handy-Stapel weiter mit Ladekreis am Avatar), Einladung im selben Moment eingeklappt
  label     "Claude" (vh.name; seit #249 "[Emoji ]Label" statt Name · Modell), nicht abgeschnitten
  alive     erstes operator.alive -> Ladekreis weg, Chip-Breite springt nicht (<= 2 px)
  modes     Modus-Detail vor dem Call offen; Mitschrift-Knopf schaltet normal -> Vollbild ->
            minimiert -> normal; normal = kompakt (Panelhöhe = --vh-wrap-h), Plus-Pill überall,
            seit #263 auch mit Agent im Call
  grace     zweiter Operator ohne Lebenszeichen: Chip sofort ("DeepSeek"), nach der
            Frist (> 20 s) weg; der lebende bleibt
  model     vhModelPretty: claude-opus-5-5, claude-sonnet-5-5, claude-haiku-4-5-20251001,
            deepseek-v4, gemini-2.5-flash, v3, unbekannt
0 Console-Errors.

Lauf: python3 tests/e2e/join_chip_ui.py                 (Exit 0 = grün)
      VH_WEB=/pfad/zu/main/web python3 tests/e2e/join_chip_ui.py   (Gegenprobe: main ROT)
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
OP = "claude-devbox-eb67"
OP2 = "deepseek-box-77aa"
base.API["/api/invite-room"] = {"token": "t", "url": "wss://rtc.test", "room": base.SLUG, "identity": "host-x"}
base.API["/api/live/status"] = {"available": True}
base.API["/api/live/voices"] = {"voices": ["Charon"], "default": "Charon"}

MODEL_CASES = {
    ("claude-opus-5-5", "Claude"): "Opus 5.5",
    ("claude-sonnet-5-5", "Claude"): "Sonnet 5.5",
    ("claude-haiku-4-5-20251001", "Claude"): "Haiku 4.5",
    ("deepseek-v4", "DeepSeek"): "V4",
    ("gemini-2.5-flash", "Gemini"): "2.5 Flash",
    ("gemini-2.5-flash", "Claude"): "Gemini 2.5 Flash",
    ("v3", "DeepSeek"): "V3",
    ("my-model_x9", "Agent"): "my-model_x9",
}

# Operator beitreten lassen und per rAF messen, wann Chip sichtbar und Einladung weg ist.
JOIN_JS = """([id, name, model]) => new Promise((res) => {
  const room = window.lkRoom;
  const p = { identity: id, name, attributes: { 'vh.role': 'agent', 'vh.name': name, 'vh.model': model },
              kind: 'STANDARD', trackPublications: new Map(), audioTrackPublications: new Map() };
  const chipOf = () => document.querySelector(`#vh-presence .vh-pres-chip[data-op="${id}"]`);
  const banner = document.getElementById('vh-invite-banner');
  const t0 = performance.now(); let chip = null, inv = null;
  room.remoteParticipants.set(id, p); room.numParticipants = room.remoteParticipants.size + 1;
  room.emit('ParticipantConnected', p);
  const tick = () => {
    const now = performance.now() - t0, c = chipOf();
    if (chip == null && c && getComputedStyle(c).display !== 'none') chip = now;
    if (inv == null && getComputedStyle(banner).display === 'none') inv = now;
    if ((chip != null && inv != null) || now > 3000) return res({ chip, inv });
    requestAnimationFrame(tick);
  };
  tick();
})"""

CHIP_JS = """(id) => { const c = document.querySelector(`#vh-presence .vh-pres-chip[data-op="${id}"]`);
  if (!c) return { shown: false };
  const l = c.querySelector('.vh-pres-label'), r = c.getBoundingClientRect(), sp = c.querySelector('.vh-pres-spin');
  return { shown: getComputedStyle(c).display !== 'none', connecting: c.classList.contains('connecting'),
           spin: !!sp && getComputedStyle(sp).display !== 'none', label: l.textContent,
           dlt: (d => !!d && getComputedStyle(d).display !== 'none' && d.getBoundingClientRect().width > 0)(c.querySelector('.vh-pres-dot')),
           cut: l.scrollWidth > l.clientWidth + 1, w: r.width, title: c.title }; }"""

STATE_JS = """() => { const w = document.getElementById('vh-transcript-wrap').getBoundingClientRect();
  const t = document.getElementById('vh-transcript'), p = document.getElementById('vh-pres-plus');
  const b = document.body.classList;
  return { st: b.contains('vh-transcript-expanded') ? 'expanded' : b.contains('vh-transcript-min') ? 'min' : 'bottom',
           wrapH: Math.round(w.height), wrapTop: Math.round(w.top),
           varH: parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--vh-wrap-h')),
           trShown: getComputedStyle(t).display !== 'none', trH: Math.round(t.getBoundingClientRect().height),
           atEnd: t.scrollHeight - t.scrollTop - t.clientHeight < 4,
           plus: !!p && !p.hidden && getComputedStyle(p).display !== 'none' && p.getClientRects().length > 0,
           mode: !!document.getElementById('vh-tr-mode') && document.getElementById('vh-tr-mode').getClientRects().length > 0,
           vh: innerHeight }; }"""


def _alive(page, op, alive=True):
    page.evaluate("""([op, alive]) => { const p = window.lkRoom.remoteParticipants.get(op) || { identity: op };
      window.lkRoom.emit('DataReceived', new TextEncoder().encode(JSON.stringify({ alive, ts: Date.now() / 1000, idle_s: 1 })),
                         p, 0, 'operator.alive'); }""", [op, alive])


def _shot(page, name):
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=os.path.join(SHOTS, name + ".png"))


STACK_JS = """() => { const s = document.getElementById('vhm-stack');
  return s ? { n: s.querySelectorAll('.vhm-av').length, spin: s.querySelectorAll('.vhm-av.joining').length,
               label: s.getAttribute('aria-label') || '' } : null; }"""

# Handy: Teilnehmer-Stapel oben rechts statt Chip-Reihe; gemessen wird der neue Avatar.
JOIN_PHONE_JS = JOIN_JS.replace(
    "const chipOf = () => document.querySelector(`#vh-presence .vh-pres-chip[data-op=\"${id}\"]`);",
    "const n0 = document.querySelectorAll('#vhm-stack .vhm-av').length;"
).replace(
    "if (chip == null && c && getComputedStyle(c).display !== 'none') chip = now;",
    "if (chip == null && document.querySelectorAll('#vhm-stack .vhm-av').length > n0) chip = now;"
).replace("const now = performance.now() - t0, c = chipOf();", "const now = performance.now() - t0;")

TRANSCRIPT_JS = """() => { for (let i = 0; i < 30; i++) window.lkRoom.emit('DataReceived', new TextEncoder().encode(
    JSON.stringify({ role: i % 2 ? 'user' : 'agent', text: 'Zeile ' + i + ' mit etwas Text, der länger ist als ein paar Worte.' })),
    window.lkRoom.remoteParticipants.get('agent-AJ_test1'), 0, 'transcript'); }"""


def _cycle(page, w, label, plus_want):
    """Fensterknöpfe der Mitschrift: normal -> Vollbild (Vergrößern) -> minimiert (Minimieren) -> normal (Wiederherstellen); Zustände messen."""
    seen = {"bottom": page.evaluate(STATE_JS)}
    assert seen["bottom"]["st"] == "bottom", seen["bottom"]
    _shot(page, f"{w}-{label}-normal")
    last = None
    for want in ("expanded", "min", "bottom"):
        page.click("#vh-tr-mode" if want == "expanded" else "#vh-tr-min")
        page.wait_for_timeout(350)
        last = page.evaluate(STATE_JS)
        assert last["st"] == want, f"{label}: Knopf schaltet nach {last['st']}, erwartet {want}"
        if want != "bottom":
            seen[want] = last
            _shot(page, f"{w}-{label}-{want}")
    for k, v in seen.items():
        assert v["plus"] == plus_want, f"{label}: Plus-Pill {'fehlt' if plus_want else 'sichtbar'} in {k}: {v}"
    assert last["wrapH"] == seen["bottom"]["wrapH"], f"{label}: zurück auf normal {last['wrapH']} != {seen['bottom']['wrapH']}"
    return seen


def run(browser, srv_base: str, w: int, h: int, phone: bool) -> list[tuple[str, bool, str]]:
    tag = f"{w}px" + ("/handy" if phone else "")
    args = {"viewport": {"width": w, "height": h}}
    if phone:
        args.update({"device_scale_factor": 3, "is_mobile": True, "has_touch": True})
    ctx = browser.new_context(locale="de-DE", permissions=["microphone", "clipboard-read", "clipboard-write"], **args)
    ctx.add_init_script("try { localStorage.setItem('vh-seen-v1', '1'); localStorage.setItem('vh-tr-mode-v1', 'bottom'); } catch (_) {}")
    base._route(ctx, {"logged_in": True})
    page = ctx.new_page()
    errors: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    out: list[tuple[str, bool, str]] = []
    step = "load"
    try:
        page.goto(srv_base + "/")
        page.wait_for_function("() => window.vhMeReady === true", timeout=10000)
        time.sleep(0.5)
        assert page.evaluate("() => document.documentElement.classList.contains('vh-phone')") == phone, "Layout falsch erkannt"
        # Wie im Video: Modus "Normal" vor dem Call angeklickt -> Preis/Vorteile offen.
        page.evaluate("() => document.querySelector('.vh-seg[data-mode=normal]').click()")
        page.wait_for_function("() => document.body.classList.contains('vh-wrap-grow')", timeout=3000)

        step = "call"
        page.evaluate("() => document.getElementById('btn-vh-call').click()" if phone
                      else "() => document.getElementById('vh-pres-plus').click()")
        page.wait_for_function("() => window.lkRoom && window.lkRoom.state === 'connected'", timeout=10000)
        page.evaluate("() => window.lkRoom._agentJoin('agent-AJ_test1')")
        if phone:
            page.evaluate("() => document.getElementById('vh-pres-add').click()")  # im Call: Einladung zeigen
        page.wait_for_function("() => { const b = document.getElementById('vh-invite-banner');"
                               " return !!b && !b.hidden && getComputedStyle(b).display !== 'none'; }", timeout=5000)
        page.evaluate(TRANSCRIPT_JS)
        time.sleep(0.4)
        grow = page.evaluate("() => document.body.classList.contains('vh-wrap-grow')")
        out.append((f"{tag}/grow", not grow, "vh-wrap-grow im Call " + ("AKTIV (Modus-Detail ist im Call unsichtbar)" if grow else "aus")))
        _shot(page, f"{w}-0-invite")
        if not phone:
            step = "modes-ohne-ki"
            _cycle(page, w, "a-ohne-ki", plus_want=True)
            out.append((f"{tag}/modes-ohne-ki", True, "normal->Vollbild->minimiert->normal, Plus-Pill in allen drei"))

        step = "join"
        m = page.evaluate(JOIN_PHONE_JS if phone else JOIN_JS, [OP, "Claude", "claude-opus-5-5"])
        c1 = page.evaluate(CHIP_JS, OP)
        bad = []
        if m["chip"] is None or m["chip"] >= 500:
            bad.append(f"Chip erst nach {m['chip']} ms (Soll < 500)")
        if m["inv"] is None or m["inv"] >= 500:
            bad.append(f"Einladung erst nach {m['inv']} ms eingeklappt (Soll < 500)")
        # "Im selben Moment": beide per rAF gemessen; headless unter Last liegen Frames bis ~100 ms
        # auseinander (Lauf 10.10.: 55 ms vs. 3 ms auf 390), darum 120 ms Toleranz statt 50.
        if not bad and abs(m["chip"] - m["inv"]) > 120:
            bad.append(f"Chip {m['chip']:.0f} ms und Einklappen {m['inv']:.0f} ms nicht gleichzeitig")
        if not c1.get("connecting"):
            bad.append("verbindet-Zustand fehlt")
        if c1.get("label") != "Claude" or "Claude" not in c1.get("title", ""):   # #249: Label statt Name · Modell
            bad.append(f"Label/Tooltip {c1.get('label')!r}")
        if phone:
            st = page.evaluate(STACK_JS)
            if not (st["spin"] == 1 and "Claude" in st["label"]):
                bad.append(f"Stapel {st}")
        elif not (c1.get("shown") and not c1.get("spin") and c1.get("dlt") and not c1.get("cut")):
            # Punkt 13 (Produktentscheidung 10.10.): kein Ladekreis mehr am Chip, auch beim Verbinden das ruhige Delta
            bad.append(f"Chip {c1}")
        _shot(page, f"{w}-1-join")
        out.append((f"{tag}/join", not bad, "; ".join(bad) or (
            f"Chip nach {m['chip']:.0f} ms, Einladung eingeklappt nach {m['inv']:.0f} ms, verbindet (Delta, kein Ladekreis), Label {c1['label']!r}"
            + ("" if phone else f" ({c1['w']:.0f} px)"))))

        step = "alive"
        _alive(page, OP)
        page.wait_for_timeout(200)
        c2 = page.evaluate(CHIP_JS, OP)
        assert not c2["connecting"], f"nach alive: {c2}"
        if phone:
            st = page.evaluate(STACK_JS)
            assert st["spin"] == 0 and "Claude" in st["label"], f"Stapel nach alive {st}"
            out.append((f"{tag}/alive", True, f"Ladekreis weg, Stapel {st['label']!r}"))
        else:
            assert c2["shown"] and not c2["spin"], f"nach alive: {c2}"
            assert not c1.get("shown") or abs(c2["w"] - c1["w"]) <= 2, f"Chip-Breite springt {c1['w']:.1f} -> {c2['w']:.1f}"
            out.append((f"{tag}/alive", True, f"Ladekreis weg, Breite {c1['w']:.1f} -> {c2['w']:.1f} px"))

        if not phone:
            step = "modes-mit-ki"
            seen = _cycle(page, w, "b-mit-ki", plus_want=True)   # Pill "+" immer, auch mit Agent (#263)
            b, mn, ex = seen["bottom"], seen["min"], seen["expanded"]
            assert b["trShown"] and b["trH"] > 40, f"normal ohne Mitschrift: {b}"
            assert b["atEnd"], f"normal nach dem Einklappen nicht am Ende der Mitschrift: {b}"
            assert abs(b["wrapH"] - b["varH"]) <= 2, \
                f"normal nicht kompakt: Panel {b['wrapH']} px, Soll {b['varH']:.0f} px (--vh-wrap-h)"
            assert not mn["trShown"] and mn["wrapH"] < b["wrapH"], f"minimiert: {mn}"
            assert ex["wrapH"] > b["wrapH"] * 2, f"Vollbild: {ex}"
            out.append((f"{tag}/modes-mit-ki", True, f"normal {b['wrapH']} px (= --vh-wrap-h {b['varH']:.0f}), "
                                                     f"Vollbild {ex['wrapH']} px, minimiert {mn['wrapH']} px"))

        step = "grace"
        m2 = page.evaluate(JOIN_PHONE_JS if phone else JOIN_JS, [OP2, "DeepSeek", "deepseek-v4"])
        assert m2["chip"] is not None and m2["chip"] < 500, f"zweiter Chip erst nach {m2['chip']} ms"
        c3 = page.evaluate(CHIP_JS, OP2)
        assert c3["label"] == "DeepSeek" and c3["connecting"], c3
        page.evaluate("() => { const o = Date.now.bind(Date); Date.now = () => o() + 25000; }")
        _alive(page, OP)
        page.wait_for_function(f"() => {{ const c = document.querySelector('#vh-presence .vh-pres-chip[data-op=\"{OP2}\"]');"
                               " return !c || getComputedStyle(c).display === 'none'; }", timeout=5000)
        assert page.evaluate(CHIP_JS, OP)["shown"], "lebender Operator verschwunden"
        out.append((f"{tag}/grace", True, "ohne Lebenszeichen sofort sichtbar, nach Frist weg; lebender bleibt"))

        step = "model"
        bad = []
        for (mdl, nm), want in MODEL_CASES.items():
            got = page.evaluate("([m, n]) => window.vhModelPretty(m, n)", [mdl, nm])
            if got != want:
                bad.append(f"{mdl}/{nm}: {got!r} != {want!r}")
        assert not bad, "; ".join(bad)
        out.append((f"{tag}/model", True, f"{len(MODEL_CASES)} Fälle"))

        assert not errors, f"Console-Errors: {errors}"
        out.append((f"{tag}/console", True, "0 Console-Errors"))
    except Exception as e:  # noqa: BLE001
        out.append((f"{tag}/{step}", False, f"{e} | console={errors[:3]}"))
    finally:
        ctx.close()
    return out


def main() -> int:
    srv, srv_base = base._serve()
    res: list[tuple[str, bool, str]] = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        for w, h, phone in ((1280, 800, False), (390, 844, True)):
            res += run(browser, srv_base, w, h, phone)
        browser.close()
    srv.shutdown()
    for name, ok, detail in res:
        print(f"{'PASS' if ok else 'FAIL'} {name}: {detail}")
    return 0 if all(r[1] for r in res) else 1


if __name__ == "__main__":
    sys.exit(main())
