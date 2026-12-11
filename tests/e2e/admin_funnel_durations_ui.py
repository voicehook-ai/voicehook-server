"""E2E (headless Chromium): Admin-Seite /admin-funnel.html zeigt den Block "durations" aus
GET /api/admin/funnel als Tabelle (23.10., Inhaber Variante A).

Die Testdaten kommen aus dem echten Rechenweg: Räume werden in einem leeren Temp-State über
funnel_store angelegt (Landing-Abstand, Stufen, Login), admin_funnel.durations() rechnet, die
Antwort wird für /api/admin/funnel ausgeliefert. Geprüft: Schlüssel nur als Bearer-Header (nie in
URL, Cookie oder Storage), 6 Übergangszeilen mit Werten, Quellen-Filter, kein horizontaler
Überlauf, 0 Console-Errors, bei 1280 und 390 px. Screenshots nach ~/shots/karten/
funnel-dauer-1280.png und -390.png (< 300 KB).
Lauf: uv run -q --extra dev --with playwright python tests/e2e/admin_funnel_durations_ui.py
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
import time
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "apps"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import call_end_ui as h  # noqa: E402  (lokaler Static-Server auf web/)

OUT = Path(os.environ.get("VH_SHOT_DIR", str(Path.home() / "shots" / "karten")))
KEY = "e2e-admin-key"
DAY = date(2026, 10, 22)


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t, UTC).isoformat()


def _testdata() -> dict:
    """Erfundene Räume (keine Prod-Daten) durch den echten Rechenweg."""
    state = Path(tempfile.mkdtemp(prefix="vh-e2e-funnel-"))
    os.environ["VOICEHOOK_STATE_DIR"] = str(state)
    from agent import admin_funnel, funnel_store  # noqa: PLC0415

    t0 = datetime(DAY.year, DAY.month, DAY.day, 9, tzinfo=UTC).timestamp()
    plan = [  # Quelle, Landing-Abstand s, Einladung s, Agent s, Call-Dauer s, Login s, Aufladung s
        ("reddit", 35, 70, 150, 400, 600, 1400), ("reddit", 80, 45, 300, 90, None, None),
        ("reddit", 140, None, None, None, None, None), ("reddit", 55, 120, None, None, None, None),
        ("github", 20, 40, 95, 900, 1200, None), ("github", 65, 90, 260, 30, None, None),
        ("github", 25, 30, 80, 300, None, None), ("direct", 300, None, None, None, None, None),
        ("direct", 120, 200, 420, 200, None, None), ("create-call", None, None, 15, 240, None, None),
        ("create-call", None, None, 25, 50, None, None), ("x", 45, None, None, None, None, None),
    ]
    free, ledger, accounts, topups = [], [], [], []
    for i, (src, land, inv, agent, call, login, topup) in enumerate(plan):
        room = f"e2e-room-{i:02d}"
        t = t0 + i * 1800 - (i % 3) * 86400
        funnel_store.label(room, src, "", device="desktop", landing_s=land, now=t)
        free.append((room, "normal", f"k{i}", t, 0, None))
        if inv is not None:
            funnel_store.mark(room, "invite", now=t + inv)
        if agent is not None:
            funnel_store.mark(room, "agent", now=t + agent)
        if call is not None:
            ledger.append((room, f"j{i}", None, _iso(t + 3), float(call)))
        if login is not None:
            acc = f"acc_e2e_{i}"
            accounts.append((acc, f"{i}@example.org", _iso(t + login - 20), _iso(t + login - 20)))
            funnel_store.mark_login(room, acc, account_created=t + login - 20, now=t + login)
            if topup is not None:   # beim Bezahlen dem Raum zugeordnet (Stufe topup am Raum)
                funnel_store.mark(room, "topup", now=t + topup)
    funnel_store.count_unassigned("topup", now=t0 + 600)   # Aufladung ohne Raum
    f = sqlite3.connect(state / "freetier.sqlite")
    f.execute("CREATE TABLE free_rooms (room TEXT PRIMARY KEY, mode TEXT, keys TEXT, created_at REAL,"
              " exempt INTEGER DEFAULT 0, account TEXT)")
    f.executemany("INSERT INTO free_rooms VALUES (?, ?, ?, ?, ?, ?)", free)
    f.commit()
    f.close()
    b = sqlite3.connect(state / "billing.sqlite")
    b.executescript("CREATE TABLE accounts (id TEXT PRIMARY KEY, email TEXT, created_at TEXT, email_verified_at TEXT);"
                    "CREATE TABLE oauth_identities (provider TEXT, subject TEXT, email TEXT);"
                    "CREATE TABLE room_wallets (room TEXT PRIMARY KEY, account_id TEXT, created_at TEXT);"
                    "CREATE TABLE stripe_sessions (session_id TEXT PRIMARY KEY, account_id TEXT, amount_cents INTEGER,"
                    " processed_at TEXT);"
                    "CREATE TABLE call_ledger (id INTEGER PRIMARY KEY, room TEXT, job TEXT, account_id TEXT,"
                    " started_at TEXT, duration_s REAL);")
    b.executemany("INSERT INTO accounts VALUES (?, ?, ?, ?)", accounts)
    b.executemany("INSERT INTO stripe_sessions VALUES (?, ?, ?, ?)", topups)
    b.executemany("INSERT INTO call_ledger (room, job, account_id, started_at, duration_s) VALUES (?, ?, ?, ?, ?)",
                  ledger)
    b.commit()
    b.close()
    now = datetime(DAY.year, DAY.month, DAY.day, 23, tzinfo=UTC).timestamp() + 3600
    land = {"reddit": 31, "github": 12, "direct": 18, "x": 4}
    days = {(DAY - timedelta(days=i)).isoformat() for i in range(7)}
    dur = admin_funnel.durations(DAY, now, 7, land, days)
    return {"day": DAY.isoformat(), "durations": dur}


STORE_JS = """() => { const all = [];
  for (const s of [localStorage, sessionStorage]) for (let i = 0; i < s.length; i++) all.push(s.key(i) + '=' + s.getItem(s.key(i)));
  return { store: all.join('|'), cookie: document.cookie, url: location.href }; }"""


def run_case(browser, base: str, w: int, payload: dict) -> tuple[str, bool, str]:
    mob = w <= 640
    ctx = browser.new_context(viewport={"width": w, "height": 900}, is_mobile=mob, has_touch=mob,
                              device_scale_factor=1)
    page = ctx.new_page()
    errors: list[str] = []
    seen: list[dict] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))

    def api(route):
        url = route.request.url
        seen.append({"url": url, "auth": route.request.headers.get("authorization", "")})
        if "/api/admin/funnel" in url:
            if route.request.headers.get("authorization") != f"Bearer {KEY}":
                return route.fulfill(status=401, body='{"detail":"unauthorized"}', content_type="application/json")
            return route.fulfill(status=200, body=json.dumps(payload), content_type="application/json")
        return route.fulfill(status=404, body="{}", content_type="application/json")
    page.route("**/api/**", api)
    try:
        page.goto(base + "/admin-funnel.html")
        page.fill("#key", "falsch")
        page.click("#go")
        page.wait_for_function("() => document.getElementById('msg').textContent.includes('ungültig')", timeout=5000)
        errors.clear()   # die 401 eben war gewollt (falscher Schlüssel), ab hier zählt jeder Fehler
        page.fill("#key", KEY)
        page.fill("#day", DAY.isoformat())
        page.click("#go")
        page.wait_for_function("() => !document.getElementById('res').hidden", timeout=5000)
        rows = page.eval_on_selector_all("#rows tr", "els => els.map(e => e.innerText)")
        assert len(rows) == 6, rows
        assert "Landing" in rows[0] and "Aufladung" in rows[5], rows
        assert all("%" in r for r in rows), rows
        q = [s for s in seen if "/api/admin/funnel" in s["url"]][-1]
        assert KEY not in q["url"] and "dur_days=7" in q["url"] and f"day={DAY.isoformat()}" in q["url"], q
        opts = page.eval_on_selector_all("#src option", "els => els.map(e => e.value)")
        assert "reddit" in opts and "github" in opts, opts
        assert "nicht zugeordnet: 1" in page.inner_text("#meta"), page.inner_text("#meta")
        note = page.inner_text("#order-note")
        assert "nicht streng hintereinander" in note and "keine Dauer" in note, note
        page.select_option("#src", "reddit")
        assert "Quelle reddit" in page.inner_text("#meta")
        page.select_option("#src", "")
        st = page.evaluate(STORE_JS)
        assert KEY not in st["store"] and KEY not in st["cookie"] and KEY not in st["url"], st
        ov = page.evaluate("() => [document.documentElement.scrollWidth, window.innerWidth]")
        assert ov[0] <= ov[1], f"horizontaler Überlauf {ov}"
        boxes = page.eval_on_selector_all(".panel, #tbl", "els => els.map(e => e.getBoundingClientRect().right)")
        assert max(boxes) <= w, f"Panel ragt raus {boxes}"
        page.fill("#key", "")   # Schlüssel nicht im Screenshot
        OUT.mkdir(parents=True, exist_ok=True)
        shot = OUT / f"funnel-dauer-{w}.png"
        page.screenshot(path=str(shot), full_page=True)
        kb = shot.stat().st_size / 1024
        if kb >= 300:   # Verlaufshintergrund bläht PNG auf: auf 256 Farben reduzieren (Pillow)
            from PIL import Image  # noqa: PLC0415
            Image.open(shot).convert("RGB").quantize(256).save(shot, optimize=True)
            kb = shot.stat().st_size / 1024
        assert kb < 300, f"Screenshot {kb:.0f} KB"
        assert not errors, f"Console-Errors {errors[:5]}"
        return (str(w), True, f"6 Zeilen, Filter ok, kein Überlauf, {kb:.0f} KB -> {shot}")
    except Exception as e:  # noqa: BLE001
        return (str(w), False, f"{e!r}"[:500] + f" | console={errors[:3]}")
    finally:
        ctx.close()


def run() -> int:
    payload = _testdata()
    srv, base = h._serve()
    res = []
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        for w in (1280, 390):
            res.append(run_case(b, base, w, payload))
        b.close()
    srv.shutdown()
    for n, ok, d in res:
        print(f"{'OK  ' if ok else 'FAIL'} {n}: {d}")
    ok = all(r[1] for r in res)
    print("GRÜN" if ok else "ROT")
    return 0 if ok else 1


if __name__ == "__main__":
    t = time.time()
    rc = run()
    print(f"{time.time() - t:.1f} s")
    sys.exit(rc)
