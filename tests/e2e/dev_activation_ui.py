"""E2E (headless Chromium, Fake-LiveKit und /api-Stubs wie delta_button.py): Aktivierung für Entwickler.

Funnel 18.10. (UTC): utm_source=github 48 Landings, 4 call_started, 0 invite_copied, 0 agent_joined;
Entwickler klickten "Talk to Delta" statt "Add your AI". Neu bei Dev-Herkunft (utm_source github,
mcpso, mcpregistry, aitmpl, seit 07.12. auch cursor-plugins, claude-plugins, glama, smithery, pulsemcp,
pypi, opencode, cursor, skill, llms, awesome-* oder ?for=dev):
  1. "Add your AI" ist der Hauptknopf (Optik und Platz von "Talk to Delta" getauscht).
  2. Einladungs-Panel: Tabs Claude Code | Codex | opencode | Other je mit Einzeiler (alle in einer Zeile, sonst scrollbar) zum Kopieren,
     darunter unverändert die Einladungszeile.
  3. Kopieren meldet POST /api/funnel/event {room, stage: "setup", tab} einmal je Raum und Tab.
  4. Statuszeile "Waiting for your AI …" mit Countdown, danach Hilfe-Satz; weg, sobald ein Agent im Raum ist.
Seit Paket B (Conversion 22.10.) ist "Add your AI" für ALLE Besucher der Hauptknopf: auch ohne
Dev-Herkunft vorn und mit der Optik, die "Talk to Delta" in VH_OLD_WEB (Stand vor Paket B) trägt
(und umgekehrt). Ohne Dev-Herkunft steht im Panel statt des Einrichtungs-Blocks ein kleiner
Link an derselben Stelle (seit 26.11.); ein Klick klappt den Block auf, ohne Countdown und Hilfe.
Je 320 / 390 (schmales Fenster, Layout A; echte Handys zeigen seit Paket A die Handy-Weiche,
siehe mobile_gate.py) und 1280; 1280 zusätzlich englisch. 0 Console-Errors, keine
horizontale Scrollbar, nichts im Panel läuft über.

Lauf: VH_OLD_WEB=/pfad/zu/main/web python3 tests/e2e/dev_activation_ui.py   (Exit 0 = grün)
      ohne VH_OLD_WEB entfällt nur der Pixelvergleich der Knöpfe ohne Dev-Herkunft.
Screenshots: VH_SHOTS=/verzeichnis (optional).
"""

from __future__ import annotations

import http.server
import json
import os
import sys
import threading
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
import chip_row_axis as axis  # noqa: E402  (_join: externer Agent tritt bei)
import delta_button as base  # noqa: E402  (Server, Fake-LiveKit, /api-Stubs)

SHOTS = os.environ.get("VH_SHOTS")
OLD_WEB = os.environ.get("VH_OLD_WEB")
MCP = "https://voicehook.ai/mcp"
TABS = {
    "claude": f"claude mcp add --transport http voicehook {MCP}",
    "codex": f"codex mcp add voicehook --url {MCP}",
    "opencode": json.dumps({"$schema": "https://opencode.ai/config.json",
                            "mcp": {"voicehook": {"type": "remote", "url": MCP, "enabled": True}}},
                           separators=(",", ":")),
    "other": json.dumps({"mcpServers": {"voicehook": {"url": MCP}}}, separators=(",", ":")),
}
base.API.setdefault("/api/invite-room", {**base.API["/api/host-call"], "invite_url": f"http://x/r/{base.SLUG}"})

BTN_JS = """() => {
  const f = (id) => { const e = document.getElementById(id); if (!e || e.hidden) return null;
    const r = e.getBoundingClientRect(), c = getComputedStyle(e);
    return { l: Math.round(r.left), t: Math.round(r.top), w: Math.round(r.width), h: Math.round(r.height),
             bg: c.backgroundColor, bd: c.borderTopColor, fg: c.color, fw: c.fontWeight, fs: c.fontSize, sh: c.boxShadow }; };
  return { dev: document.documentElement.classList.contains('vh-dev'), phone: document.documentElement.classList.contains('vh-phone'),
           delta: f('btn-vh-delta'), call: f('btn-vh-call'),
           hscroll: document.documentElement.scrollWidth > document.documentElement.clientWidth };
}"""

PANEL_JS = """() => {
  const b = document.getElementById('vh-invite-banner');
  const vis = (e) => !!e && e.getClientRects().length > 0 && getComputedStyle(e).display !== 'none';
  const setup = b && b.querySelector('.vh-setup');
  const st = b && b.querySelector('.vh-invite-hint:not(.vh-setup) .vh-invite-status');
  const help = b && b.querySelector('.vh-setup-help');
  const over = [];
  if (b && vis(b)) {
    const br = b.getBoundingClientRect();
    b.querySelectorAll('*').forEach((e) => { if (!vis(e) || e.closest('.vh-setup-tabs > *')) return; const r = e.getBoundingClientRect();   // Tabs: Zeile scrollt
      if (r.width && (r.left < br.left - 0.5 || r.right > br.right + 0.5)) over.push((e.className || e.tagName) + ' ' + Math.round(r.left) + '-' + Math.round(r.right));
      if (e.scrollWidth > e.clientWidth + 1 && getComputedStyle(e).overflowX !== 'auto' && !['PRE'].includes(e.tagName)
          && getComputedStyle(e).textOverflow !== 'ellipsis') over.push('scroll ' + (e.className || e.tagName)); });
    if (br.left < -0.5 || br.right > innerWidth + 0.5) over.push('banner ' + Math.round(br.left) + '-' + Math.round(br.right));
    const bar = document.getElementById('vh-bottom-bar');   // Panel darf nicht unter die Knopfleiste laufen
    if (bar && vis(bar)) { const r = bar.getBoundingClientRect(); if (br.bottom > r.top + 0.5) over.push('unter Leiste ' + Math.round(br.bottom) + '>' + Math.round(r.top)); }
  }
  return { shown: vis(b), setup: !!setup, setupShown: vis(setup),
           tabs: setup ? [...setup.querySelectorAll('[role=tab]')].map((t) => [t.dataset.tab, t.textContent, t.getAttribute('aria-selected')]) : [],
           tops: setup ? [...setup.querySelectorAll('[role=tab]')].map((t) => Math.round(t.getBoundingClientRect().top)) : [],
           note: setup && vis(setup.querySelector('.vh-setup-note')) ? setup.querySelector('.vh-setup-note').textContent : null,
           cmd: setup ? (setup.querySelector('#vh-setup-cmd') || {}).textContent : null,
           hd: b ? [...b.querySelectorAll('.hd')].map((h) => h.textContent) : [],
           msg: (document.getElementById('vh-invite-msg') || {}).textContent || '',
           status: st ? st.textContent : null, help: vis(help) ? help.textContent : null, over,
           hscroll: document.documentElement.scrollWidth > document.documentElement.clientWidth };
}"""


TIP_JS = """() => {
  const on = (e) => !!e && e.classList.contains('on') && getComputedStyle(e).display !== 'none' && e.getClientRects().length > 0;
  const box = (e) => e.getBoundingClientRect();
  const cut = (a, b) => { const x = box(a), y = box(b); return x.left < y.right && y.left < x.right && x.top < y.bottom && y.top < x.bottom; };
  const ctl = [...document.querySelectorAll('.vh-exp-tip:not(.vh-exp-tip-music)')].find(on) || null;
  const mus = [...document.querySelectorAll('.vh-exp-tip-music')].find(on) || null;
  const msg = document.getElementById('vh-invite-msg');
  const msgOn = !!msg && msg.getClientRects().length > 0;
  const ctlEl = document.querySelector('.vh-exp-tip:not(.vh-exp-tip-music)');
  return { ctl: !!ctl, ctlText: ctl ? ctl.textContent : '', music: !!mus,
           ctlCss: !!ctlEl && getComputedStyle(ctlEl).display !== 'none',   // nicht per CSS ausgeblendet (wartet ggf. auf den Musik-Tipp)
           cutMsg: !!(ctl && msgOn && cut(ctl, msg)), cutMusic: !!(ctl && mus && cut(ctl, mus)) };
}"""


def _tip_ok(page, tag: str) -> str:
    t = page.evaluate(TIP_JS)
    assert not t["cutMsg"] and not t["cutMusic"], f"{tag}: Bedien-Hinweis überlappt {t}"
    return t


def _old_server():
    if not OLD_WEB:
        return None, None

    class H(base._H):
        def __init__(self, *a, **k):
            http.server.SimpleHTTPRequestHandler.__init__(self, *a, directory=OLD_WEB, **k)
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


def _wait(fn, limit_s: float = 5.0, what: str = ""):  # noqa: ANN202
    t0 = time.monotonic()
    last = None
    while time.monotonic() - t0 < limit_s:
        last = fn()
        if last:
            return last
        time.sleep(0.05)
    raise AssertionError(f"Timeout: {what} (zuletzt {last})")


def _ctx_args(w: int) -> dict:
    if w <= 480:
        # Schmales Fenster ohne Touch (Layout A über max-width). Echte Handys (html.vh-handheld)
        # sehen seit Paket A (22.10.) statt "Add your AI" die Handy-Weiche: tests/e2e/mobile_gate.py.
        return {"viewport": {"width": w, "height": 640 if w == 320 else 844}, "device_scale_factor": 2,
                "user_agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
                              "Chrome/130.0.0.0 Safari/537.36"}
    return {"viewport": {"width": w, "height": 860}, "device_scale_factor": 1}


def _open(browser, srv: str, w: int, query: str, lang: str = "de", wait_s: float | None = None):  # noqa: ANN202
    ctx = browser.new_context(locale="de-DE" if lang == "de" else "en-US",
                              permissions=["microphone", "clipboard-read", "clipboard-write"], **_ctx_args(w))
    init = "try { localStorage.setItem('vh-theme-v1', 'dark'); localStorage.setItem('vh-seen-v1', '1');"
    init += f" localStorage.setItem('vh.lang', '{lang}'); }} catch (_) {{}}"
    if wait_s is not None:
        init += f" window.VH_SETUP_WAIT_S = {wait_s};"
    ctx.add_init_script(init)
    base._route(ctx, {"logged_in": False})
    events: list[dict] = []

    def on_ev(route):  # noqa: ANN001  (Request abfangen wie funnel_source_ui.py; Server antwortet 204)
        if route.request.method == "POST":
            try:
                events.append(json.loads(route.request.post_data or "{}"))
            except ValueError:
                events.append({})
        return route.fulfill(status=204, body="")
    page = ctx.new_page()
    page.route("**/api/funnel/event", on_ev)
    errors: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(srv + "/" + query)
    page.wait_for_function("() => window.vhMeReady === true", timeout=10000)
    _wait(lambda: page.evaluate("() => { const b = document.getElementById('btn-vh-delta'); return b && !b.hidden; }"),
          what="Delta-Knopf sichtbar")
    time.sleep(0.8)   # Farbübergänge der Knöpfe (.25 s) abwarten
    return ctx, page, events, errors


def _shot(page, name: str) -> None:
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(SHOTS) / f"{name}.png"))


def _first(a: dict, b: dict, phone: bool) -> bool:
    """a steht vor b: Handy übereinander (oben), Desktop nebeneinander (links)."""
    return a["t"] + a["h"] <= b["t"] + 0.5 if phone else a["l"] + a["w"] <= b["l"] + 0.5


def case_plain(browser, srv: str, old: str | None, w: int) -> tuple[str, bool, str]:
    tag = f"{w}/ohne-utm"
    ctx, page, events, errors = _open(browser, srv, w, "")
    try:
        now = page.evaluate(BTN_JS)
        assert not now["dev"], "vh-dev ohne Dev-Herkunft"
        assert not now["hscroll"], "horizontale Scrollbar"
        assert _first(now["call"], now["delta"], now["phone"]), f"'Add your AI' nicht vorn {now}"
        note = "Add your AI vorn"
        if old:
            octx, opage, _e, oerr = _open(browser, old, w, "")
            try:
                was = opage.evaluate(BTN_JS)
                assert _first(was["delta"], was["call"], was["phone"]), f"Positivkontrolle: im alten Stand Delta nicht vorn {was}"
                for k in ("bg", "bd", "fg", "fw", "fs", "sh", "h"):   # Optik getauscht gegenüber dem alten Stand
                    assert now["call"][k] == was["delta"][k], f"Call-Knopf {k}: {now['call'][k]} != Delta alt {was['delta'][k]}"
                    assert now["delta"][k] == was["call"][k], f"Delta-Knopf {k}: {now['delta'][k]} != Call alt {was['call'][k]}"
                assert not oerr, f"Console-Errors main {oerr[:3]}"
            finally:
                octx.close()
            note += ", Optik gegenüber altem Stand getauscht (Farben, Schrift, Höhe)"
        t = _tip_ok(page, f"{tag}/landing")   # kein Schnitt mehr (exp_tip_overlap.py prüft die ganze Phase)
        assert t["ctlCss"] and (t["ctl"] or t["music"]), f"Bedien-Hinweis ohne Dev-Herkunft auf der Landing weg {t}"   # Positivkontrolle
        note += ", Hinweis " + ("sichtbar" if t["ctl"] else "wartet auf Musik-Tipp")
        _shot(page, f"{w}-ohne-utm-a-landing")
        page.evaluate("() => document.getElementById('btn-vh-call').click()")
        page.wait_for_function("() => window.lkRoom && window.lkRoom.state === 'connected'", timeout=10000)
        time.sleep(0.8)
        p = page.evaluate(PANEL_JS)
        assert p["shown"] and not p["setup"], f"Panel ohne Dev-Herkunft verändert {p}"
        assert not p["over"] and not p["hscroll"], f"Überlauf {p['over']}"
        assert not _tip_ok(page, f"{tag}/panel")["ctl"], "Bedien-Hinweis über offenem Panel"
        assert not [e for e in events if e.get("stage") == "setup"], f"setup-Stufe ohne Dev-Herkunft {events}"
        _shot(page, f"{w}-ohne-utm-b-panel")
        # Seit 26.11.: kleiner Link an der Stelle des Blocks klappt ihn auf (ohne Countdown, ohne Hilfe-Satz).
        link = page.evaluate("() => { const o = document.querySelector('#vh-invite-banner .vh-setup-open');"
                             " return o && o.getClientRects().length && o.getAttribute('aria-expanded') === 'false' ? o.textContent : null; }")
        assert link == "Einmalig: voicehook bei deiner KI hinzufügen", f"Link zum Einrichtungs-Block: {link!r}"
        page.evaluate("() => { const t = document.getElementById('vh-tuo-toast'); if (t) t.hidden = true; }")
        page.click("#vh-invite-banner .vh-setup-open")
        q = _wait(lambda: (x := page.evaluate(PANEL_JS))["setupShown"] and x, what="Einrichtungs-Block nach Klick")
        assert [t[0] for t in q["tabs"]] == ["claude", "codex", "opencode", "other"] and q["cmd"] == TABS["claude"], q
        assert q["status"] and ":0" not in q["status"] and not q["help"], f"Countdown ohne Dev-Herkunft {q['status']!r}"
        assert not q["over"] and not q["hscroll"], f"Überlauf nach Aufklappen {q['over']}"
        assert not page.evaluate("() => !!document.querySelector('#vh-invite-banner .vh-setup-open')"), "Link nach Aufklappen noch da"
        assert page.evaluate("() => { const a = document.activeElement; return !!a && a.getAttribute('role') === 'tab' && a.dataset.tab === 'claude'; }"), \
            "Fokus nach dem Aufklappen nicht auf dem ersten Tab"
        n0 = len(events)
        page.click(".vh-setup .vh-setup-copy")
        _wait(lambda n0=n0: page.wait_for_timeout(50) or len(events) > n0, what="setup-Event ohne Dev-Herkunft")
        assert events[-1] == {"room": base.SLUG, "stage": "setup", "tab": "claude"}, events[-1]
        page.wait_for_timeout(2500)
        q = page.evaluate(PANEL_JS)
        assert ":" not in q["status"] and not q["help"], f"Countdown ohne Dev-Herkunft {q['status']!r}"
        _shot(page, f"{w}-ohne-utm-c-anleitung")
        assert not errors, f"Console-Errors {errors[:5]}"
        return (tag, True, note + "; Panel: Link, Klick öffnet den Einrichtungs-Block ohne Countdown")
    except Exception as e:  # noqa: BLE001
        return (tag, False, f"{e!r}"[:700] + f" | console={errors[:3]}")
    finally:
        ctx.close()


def case_dev(browser, srv: str, w: int, query: str, lang: str, plain: dict | None) -> tuple[str, bool, str]:
    tag = f"{w}/{lang}/{query}"
    ctx, page, events, errors = _open(browser, srv, w, query, lang, wait_s=4)
    name = f"{w}-{lang}-{query.strip('?').replace('=', '-').replace('&', '-')}"
    notes = []
    try:
        now = page.evaluate(BTN_JS)
        assert now["dev"], "vh-dev fehlt"
        assert not now["hscroll"], "horizontale Scrollbar"
        assert _first(now["call"], now["delta"], now["phone"]), f"'Add your AI' nicht vorn {now}"
        if plain:   # Optik getauscht: Call trägt die Delta-Optik von vorher und umgekehrt
            for k in ("bg", "bd", "fg", "fw", "fs", "sh", "h"):
                assert now["call"][k] == plain["delta"][k], f"Call-Knopf {k}: {now['call'][k]} != Delta vorher {plain['delta'][k]}"
                assert now["delta"][k] == plain["call"][k], f"Delta-Knopf {k}: {now['delta'][k]} != Call vorher {plain['call'][k]}"
            notes.append("Optik getauscht (Farben, Schrift, Höhe)")
        assert not _tip_ok(page, f"{tag}/landing")["ctl"], "Bedien-Hinweis auf Dev-Landing sichtbar"
        _shot(page, f"{name}-a-landing")
        page.evaluate("() => navigator.clipboard.writeText('')")
        page.click("#btn-vh-call")
        page.wait_for_function("() => window.lkRoom && window.lkRoom.state === 'connected'", timeout=10000)
        page.evaluate("() => { const t = document.getElementById('vh-tuo-toast'); if (t) t.hidden = true; }")
        p = _wait(lambda: (x := page.evaluate(PANEL_JS))["setupShown"] and x, what="Einrichtungs-Block sichtbar")
        assert [t[0] for t in p["tabs"]] == ["claude", "codex", "opencode", "other"], p["tabs"]
        want_lbl = ["Claude Code", "Codex", "opencode", "Other" if lang == "en" else "Andere"]
        assert [t[1] for t in p["tabs"]] == want_lbl, p["tabs"]
        assert p["tabs"][0][2] == "true" and p["cmd"] == TABS["claude"], p
        hd_want = ("Once: add voicehook to your AI", "Copied. Paste this into your AI:") if lang == "en" else \
                  ("Einmalig: voicehook bei deiner KI hinzufügen", "Kopiert. Füg das bei deiner KI ein:")
        assert tuple(p["hd"]) == hd_want, p["hd"]
        assert ("Could you please join my voice call" if lang == "en" else "Kannst du bitte meinem Voice-Call") in p["msg"], p["msg"]
        wait_word = "Waiting for your AI" if lang == "en" else "Warte auf deine KI"
        assert p["status"] and wait_word in p["status"] and ":0" in p["status"], f"Countdown fehlt {p['status']!r}"
        assert not p["help"], "Hilfe zu früh"
        assert not p["over"] and not p["hscroll"], f"Überlauf {p['over']}"
        assert len(set(p["tops"])) == 1, f"Tabs nicht in einer Zeile {p['tops']}"
        assert not _tip_ok(page, f"{tag}/panel")["ctl"], "Bedien-Hinweis über offenem Panel"
        notes.append(f"Status {p['status']!r}")
        _shot(page, f"{name}-b-panel")
        for k in ("codex", "opencode", "other", "claude"):
            page.click(f".vh-setup [data-tab='{k}']")
            q = page.evaluate(PANEL_JS)
            assert q["cmd"] == TABS[k] and dict((t[0], t[2]) for t in q["tabs"])[k] == "true", q
            assert not q["over"] and not q["hscroll"], f"Überlauf bei {k}: {q['over']}"
            assert len(set(q["tops"])) == 1, f"Tabs nicht in einer Zeile bei {k}: {q['tops']}"
            assert (q["note"] == "in opencode.json") == (k == "opencode"), f"Ort-Hinweis bei {k}: {q['note']!r}"
            n0 = len(events)
            page.click(".vh-setup .vh-setup-copy")
            _wait(lambda k=k: page.evaluate("() => navigator.clipboard.readText()") == TABS[k], what=f"Zwischenablage {k}")
            # page.wait_for_timeout statt sleep: nur so laufen die Route-Handler (Sync-API) weiter
            _wait(lambda n0=n0: page.wait_for_timeout(50) or len(events) > n0, what=f"setup-Event {k}")
            assert events[-1] == {"room": base.SLUG, "stage": "setup", "tab": k}, events[-1]
            if k == "opencode":
                _shot(page, f"{name}-c-tab-opencode")
        page.click(".vh-setup .vh-setup-copy")   # zweites Kopieren desselben Tabs: kein zweites Event
        page.wait_for_timeout(600)
        setup_ev = [e for e in events if e.get("stage") == "setup"]
        assert len(setup_ev) == 4, f"setup je Tab einmal erwartet: {setup_ev}"
        notes.append("4 Tabs, Kopieren = Zwischenablage + 1 setup-Event je Tab")
        # Einladungszeile darunter weiter kopierbar (bestehender Knopf)
        page.click(".vh-invite-hint:not(.vh-setup) .vh-act-copy")
        _wait(lambda: "/r/" in page.evaluate("() => navigator.clipboard.readText()"), what="Einladung kopiert")
        h = _wait(lambda: (x := page.evaluate(PANEL_JS))["help"] and x, limit_s=6, what="Hilfe nach Ablauf")
        assert ("Restart your agent" if lang == "en" else "Starte deine KI") in h["help"], h["help"]
        assert ":0" not in h["status"], f"Countdown nach Ablauf noch da {h['status']!r}"
        assert not h["over"] and not h["hscroll"], f"Überlauf mit Hilfe {h['over']}"
        notes.append("Hilfe nach Ablauf")
        _shot(page, f"{name}-d-help")
        axis._join(page, "claude-mbp-ab12", "Claude", "opus-5-5")
        _wait(lambda: not page.evaluate(PANEL_JS)["shown"], what="Panel weg nach Agent-Beitritt")
        time.sleep(1.2)
        assert page.evaluate("() => !document.querySelector('#vh-invite-banner .vh-setup') || "
                             "getComputedStyle(document.getElementById('vh-invite-banner')).display === 'none'")
        pill = page.evaluate("() => { const p = document.getElementById(document.documentElement.classList.contains('vh-phone') ? 'vh-pres-add' : 'vh-pres-plus');"
                             " return !!p && p.getClientRects().length > 0; }")
        if not now["phone"]:
            assert pill, "Plus-Pill nach Agent-Beitritt nicht sichtbar"
        notes.append("Agent da: Hinweis weg")
        _shot(page, f"{name}-e-agent")
        assert not errors, f"Console-Errors {errors[:5]}"
        return (tag, True, "; ".join(notes))
    except Exception as e:  # noqa: BLE001
        return (tag, False, f"{e!r}"[:900] + f" | console={errors[:3]}")
    finally:
        ctx.close()


def main() -> int:
    srv, srv_base = base._serve()
    osrv, old_base = _old_server()
    res = []
    with sync_playwright() as pw:
        b = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        for w in (320, 390, 1280):
            res.append(case_plain(b, srv_base, old_base, w))
            plain = None   # Vergleichsbasis nur der alte Stand (vor Paket B), sonst entfällt der Optik-Vergleich
            if old_base:
                ctx, page, _e, _err = _open(b, old_base, w, "")
                plain = page.evaluate(BTN_JS)
                ctx.close()
            res.append(case_dev(b, srv_base, w, "?utm_source=github", "de", plain))
            res.append(case_dev(b, srv_base, w, "?for=dev", "de", plain))
        res.append(case_dev(b, srv_base, 1280, "?utm_source=GitHub&utm_campaign=readme", "en", None))
        res.append(case_dev(b, srv_base, 390, "?utm_source=mcpso", "en", None))
        res.append(case_dev(b, srv_base, 1280, "?utm_source=awesome-remote-mcp", "de", None))   # 07.12.: awesome-* und
        res.append(case_dev(b, srv_base, 320, "?utm_source=cursor-plugins", "en", None))        # neuere Verzeichnisse
        b.close()
    srv.shutdown()
    if osrv:
        osrv.shutdown()
    for n, ok, d in res:
        print(f"{'PASS' if ok else 'FAIL'} {n}: {d}")
    ok = all(r[1] for r in res)
    print(json.dumps({"pass": sum(r[1] for r in res), "total": len(res)}))
    print("GRUEN" if ok else "ROT")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
