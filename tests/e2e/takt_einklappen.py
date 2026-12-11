"""E2E (echter livekit-server, echte relay-Handler): Regler "Delta gibt Statusupdates:"
eingeklappt (Produktentscheidung 10.10.2026, Handy-Test LEXL: die Karte nahm über der Mitschrift viel Platz).

Je 320/390/1280, DE und EN, hell und dunkel:
  start    eingeklappt: Chip "Updates: Nur auf Frage" (EN "Updates: On question") mit Pfeil,
           Stufen unsichtbar
  open     Antippen klappt auf (aria-expanded), Stufen sichtbar; Höhe gemessen (Ersparnis)
  choose   "Alle 5 Min": Bestätigung, Worker 5min, nach der 6-s-Bestätigung wieder eingeklappt,
           Chip "Updates: Alle 5 Min"
  voice    Sprache "Alle zehn Minuten": bleibt eingeklappt, Bestätigung sichtbar, Chip
           "Updates: Alle 10 Min"
  reload   eingeklappt mit gemerktem Wert
  layout   keine Überlappung mit Chip-Reihe, Plus-Pill, Mitschrift, Steuerleiste; im Viewport
0 Console-Errors.

Lauf: python3 tests/e2e/takt_einklappen.py [shot_dir]   (Exit 0 = grün)
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import status_takt_regler_ui as base  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

mo = base.mo
CHIP = {"de": {"ask": "Updates: Nur auf Frage", "5min": "Updates: Alle 5 Min", "10": "Updates: Alle 10 Min"},
        "en": {"ask": "Updates: On question", "5min": "Updates: Every 5 min", "10": "Updates: Every 10 min"}}
VOICE10 = {"de": "Alle zehn Minuten, bitte.", "en": "Every ten minutes, please."}
OK10 = {"de": "Gemerkt: Delta gibt jetzt alle 10 Min Statusupdates.", "en": "Saved: Delta now gives status updates every 10 min."}

STATE = """() => { const r = document.getElementById('vh-takt'), c = document.getElementById('vh-takt-chip'),
  g = document.getElementById('vh-takt-seg'), ok = document.getElementById('vh-takt-ok');
  const box = (e) => { if (!e || e.hidden || getComputedStyle(e).display === 'none') return null; const b = e.getBoundingClientRect();
    return b.width ? { l: b.left, r: b.right, t: b.top, b: b.bottom, h: b.height } : null; };
  return { min: r.classList.contains('vh-takt-min'), chip: c.querySelector('.vh-takt-chip-t').textContent, aria: c.getAttribute('aria-expanded'),
           chipBox: box(c), segBox: box(g), rowBox: box(r), okBox: box(ok), ok: ok && !ok.hidden ? ok.textContent : null,
           svg: !!c.querySelector('svg'),
           others: { pres: box(document.getElementById('vh-presence')), plus: box(document.getElementById('vh-pres-plus')),
                     add: box(document.getElementById('vh-pres-add')), tr: box(document.getElementById('vh-transcript')),
                     ts: box(document.getElementById('vhm-ts')), bar: box(document.getElementById('vh-bottom-bar')) },
           vw: innerWidth, vh: innerHeight }; }"""


def _inter(a, b) -> bool:  # noqa: ANN001
    return bool(a and b and min(a["r"], b["r"]) - max(a["l"], b["l"]) > 0.5 and min(a["b"], b["b"]) - max(a["t"], b["t"]) > 0.5)


def _layout(s: dict, tag: str) -> None:
    for k in ("chipBox", "segBox", "okBox"):
        x = s[k]
        if not x:
            continue
        assert x["l"] >= 0 and x["r"] <= s["vw"] + 0.5 and x["t"] >= 0 and x["b"] <= s["vh"], f"{tag}: {k} außerhalb {x}"
        for n, o in s["others"].items():
            assert not _inter(x, o), f"{tag}: {k} überlappt {n} {x} {o}"


def _wait(fn, limit: float = 8.0, what: str = ""):  # noqa: ANN202
    t0 = time.time()
    last = None
    while time.time() - t0 < limit:
        last = fn()
        if last:
            return last
        time.sleep(0.1)
    raise AssertionError(f"Timeout: {what} (zuletzt {last})")


def _one(browser, srv_base, lk_url, lang, theme, w, h, shot_dir) -> tuple[str, float | None]:
    tag = f"{lang}_{theme}_{w}"
    phone = w < 700
    ctx = browser.new_context(permissions=["microphone"], locale="en-US" if lang == "en" else "de-DE",
                              viewport={"width": w, "height": h}, device_scale_factor=2,
                              **({"is_mobile": True, "has_touch": True} if phone else {}))
    ctx.add_init_script(f"try {{ localStorage.setItem('vh-theme-v1', '{theme}'); localStorage.setItem('vh-seen-v1', '1');"
                        " localStorage.removeItem('vh-takt-v1'); } catch (_) {}")
    page = ctx.new_page()
    errors: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    mo._route(page, lk_url)
    shot = (lambda n: page.screenshot(path=os.path.join(shot_dir, f"{tag}_{n}.png"))) if shot_dir else (lambda n: None)
    peers = base.Peers(lk_url)
    from agent import lang as call_lang
    call_lang.set_current(lang)
    saving = None
    try:
        base._open(page, srv_base, lang)
        peers.run(peers.join_worker())
        peers.run(peers.join_claude())
        base._shown(page, "Agent da")
        time.sleep(0.8)
        s = page.evaluate(STATE)
        assert s["min"] and s["aria"] == "false" and s["segBox"] is None and s["svg"], f"{tag}: Start nicht eingeklappt {s}"
        assert s["chip"] == CHIP[lang]["ask"], f"{tag}: Chip {s['chip']!r}"
        _layout(s, tag + " start")
        h_min = s["rowBox"]["h"]
        shot("1_eingeklappt")
        # open
        page.click("#vh-takt-chip")
        s = _wait(lambda: (x := page.evaluate(STATE))["segBox"] and x, what=f"{tag}: aufgeklappt")
        time.sleep(0.3)
        s = page.evaluate(STATE)
        assert not s["min"] and s["aria"] == "true", f"{tag}: aria {s}"
        _layout(s, tag + " offen")
        h_open = s["rowBox"]["h"]
        saving = h_open - h_min
        shot("2_aufgeklappt")
        # choose
        page.click('#vh-takt-seg [data-takt="5min"]')
        _wait(lambda: peers._takt_state()["stage"] == "5min", what=f"{tag}: Worker 5min")
        assert page.evaluate(STATE)["ok"], f"{tag}: keine Bestätigung"
        shot("3_gewaehlt_bestaetigung")
        s = _wait(lambda: (x := page.evaluate(STATE))["min"] and x, limit=8, what=f"{tag}: nach 6 s wieder eingeklappt")
        assert s["chip"] == CHIP[lang]["5min"], f"{tag}: Chip nach Wahl {s['chip']!r}"
        _layout(s, tag + " zu")
        # voice
        peers.run(peers.voice(VOICE10[lang]))
        s = _wait(lambda: (x := page.evaluate(STATE))["chip"] == CHIP[lang]["10"] and x, what=f"{tag}: Chip nach Sprache")
        assert s["min"] and s["ok"] == OK10[lang], f"{tag}: eingeklappt + Bestätigung {s['min']} {s['ok']!r}"
        _layout(s, tag + " sprache")
        shot("4_sprache_eingeklappt")
        # reload
        base._open(page, srv_base, lang)
        base._shown(page, "Reload")
        s = _wait(lambda: (x := page.evaluate(STATE))["chip"] == CHIP[lang]["10"] and x, what=f"{tag}: Reload Chip")
        assert s["min"], f"{tag}: nach Reload nicht eingeklappt"
        shot("5_reload")
        assert not errors, f"{tag}: Console-Errors {errors[:5]}"
        return f"{tag}: eingeklappt {h_min:.0f} px, offen {h_open:.0f} px, Ersparnis {saving:.0f} px", saving
    finally:
        peers.run(peers.close())
        ctx.close()


def run(shot_dir: str | None) -> int:
    proc, lk_url, tmp = mo._start_lk()
    srv, srv_base = base._serve()
    results = []
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
            for w, h in ((320, 640), (390, 844), (1280, 800)):
                for lang in ("de", "en"):
                    for theme in ("dark", "light"):
                        try:
                            note, _sv = _one(browser, srv_base, lk_url, lang, theme, w, h, shot_dir)
                            results.append((f"{lang} {theme} {w}", True, note))
                        except Exception as e:  # noqa: BLE001
                            results.append((f"{lang} {theme} {w}", False, repr(e)[:500]))
            browser.close()
    finally:
        srv.shutdown()
        proc.terminate()
        shutil.rmtree(tmp, ignore_errors=True)
    for name, good, detail in results:
        print(f"{'PASS' if good else 'FAIL'} {name}: {detail}")
    print(json.dumps({"pass": sum(r[1] for r in results), "total": len(results)}))
    return 0 if all(r[1] for r in results) else 1


if __name__ == "__main__":
    d = sys.argv[1] if len(sys.argv) > 1 else None
    if d:
        Path(d).mkdir(parents=True, exist_ok=True)
    sys.exit(run(d))
