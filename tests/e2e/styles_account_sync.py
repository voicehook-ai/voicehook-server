"""E2E (headless Chromium, ECHTER Server): Meine Styles am Konto + geteilte Styles.

Produktentscheidung 08.10.: eigene Styles ("live", "wild") lagen nur im localStorage des Laptops und
kamen nie auf dem Handy an. Der echte FastAPI-Server (apps/agent, SQLite im Temp-Ordner)
liefert /api/* und web/ aus; angemeldet wird über denselben Weg wie Magic-Link/Google
(db.login_verified_email), das Wallet-Token steht im localStorage wie nach dem Login.

  A  1280 Desktop, angemeldet, hat schon einen eigenen Style ("laptop alt", Inhabers Form mit
     Akku/HD/Partikelzahl): vor dem ersten Abgleich liegt eine unveränderte Kopie unter
     vh-my-styles-v1.bak-<datum> (Regel 1). Legt "live" und "wild" über das Panel an.
  B  390 Handy (Touch), gleiches Konto, leerer localStorage: sieht "laptop alt", "live",
     "wild" unter Meine Styles und erreicht "wild" per Wischen. Vorbelegungen gehen nicht
     zum Server. Löscht "wild" -> nach dem Abgleich auch auf A weg, "laptop alt" bleibt.
  Teilen: A teilt "live" (Umbenennen-Menü -> Teilen, Link in der Zwischenablage, Toast).
     B (angemeldet) und G (Gast, 390) öffnen den Link: Vorschau am Ring, ohne Klick nichts
     übernommen; "Übernehmen" -> Kopie "live (2)" (Namenskonflikt; Gast ohne eigenes "live":
     Kopie "live"), nichts ersetzt; bei B
     auch im Konto (A sieht sie nach dem Abgleich).
  Gast: kein Aufruf von /api/me/styles, Verhalten wie bisher.
  100er-Grenze: 100 Styles, Speichern -> Hinweis "100", letzte Kachel per Scrollen erreichbar.
0 Console-Errors.

Lauf: vhvenv/bin/python tests/e2e/styles_account_sync.py   (Exit 0 = grün)
      VH_SHOTS=/verzeichnis (Screenshots)  VH_OUT=/datei.json (Messwerte)
      VH_WEB=/pfad/zu/main/web VH_EXPECT=main  (Gegenprobe: main ist rot)
"""

from __future__ import annotations

import json
import os
import socket
import sys
import tempfile
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
WEB = Path(os.environ.get("VH_WEB") or REPO / "web")
EXPECT_MAIN = os.environ.get("VH_EXPECT") == "main"
SHOTS = os.environ.get("VH_SHOTS")
OUT = os.environ.get("VH_OUT")

os.environ["VOICEHOOK_STATE_DIR"] = tempfile.mkdtemp(prefix="vh-e2e-styles-")
sys.path.insert(0, str(REPO / "apps"))

import uvicorn  # noqa: E402
from fastapi.responses import FileResponse  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

from agent.billing import db  # noqa: E402
from agent.server import app  # noqa: E402

GL_ARGS = ["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"]
PHONE = {"viewport": {"width": 390, "height": 844}, "screen": {"width": 390, "height": 844},
         "is_mobile": True, "has_touch": True, "device_scale_factor": 3,
         "user_agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
                       "(KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"}
DESK = {"viewport": {"width": 1280, "height": 800}}
SEED_IDS = set()


@app.get("/{path:path}", include_in_schema=False)
def _static(path: str):  # noqa: ANN201  wie Caddy: try_files {path} /voice.html
    f = (WEB / path).resolve()
    if path and f.is_file() and WEB.resolve() in f.parents:
        return FileResponse(f)
    return FileResponse(WEB / "voice.html")


def _serve() -> str:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=srv.run, daemon=True).start()
    for _ in range(100):
        if srv.started:
            break
        time.sleep(0.05)
    return f"http://127.0.0.1:{port}"


def _shot(page, name: str) -> str | None:
    if not SHOTS:
        return None
    Path(SHOTS).mkdir(parents=True, exist_ok=True)
    p = str(Path(SHOTS) / f"{name}.png")
    page.screenshot(path=p)
    return p


class Touch:
    def __init__(self, ctx, page):
        self.cdp = ctx.new_cdp_session(page)

    def _ev(self, typ, pts):
        tps = [{"x": x, "y": y, "id": k, "radiusX": 4, "radiusY": 4, "force": 1} for k, (x, y) in enumerate(pts)]
        self.cdp.send("Input.dispatchTouchEvent", {"type": typ, "touchPoints": tps})

    def swipe(self, x, y, dx, dy, steps=10):
        self._ev("touchStart", [(x, y)])
        for k in range(1, steps + 1):
            time.sleep(0.012)
            self._ev("touchMove", [(x + dx * k / steps, y + dy * k / steps)])
        self._ev("touchEnd", [])
        time.sleep(0.3)


RING_JS = """() => { const cv = document.querySelector('body > canvas'), cb = cv.getBoundingClientRect(), r = vhRingScreen();
  const W = innerWidth, H = innerHeight;
  const q = { l: cb.left + r.left / W * cb.width, r: cb.left + r.right / W * cb.width, t: cb.top + r.top / H * cb.height, b: cb.top + r.bottom / H * cb.height };
  return { x: q.l + (q.r - q.l) * 0.13, y: q.t + (q.b - q.t) * 0.5 }; }"""

MY_JS = """() => ({ names: window.vhMyStyles.load().items.map(i => i.name), ids: window.vhMyStyles.load().items.map(i => i.id),
  tiles: [...document.querySelectorAll('#vh-dp-my .vh-dp-sw')].map(b => b.title) })"""


def _ctx(browser, args: dict, wallet: str | None, ls: dict | None = None):
    ctx = browser.new_context(locale="de-DE", **args)
    init = {"vh-seen-v1": "1", "vh-swipe-hint-v1": "1"}
    if wallet:
        init["vh-wallet-v1"] = wallet
    init.update(ls or {})
    # nur beim ersten Laden setzen (sonst überschreibt jeder Reload den Stand)
    ctx.add_init_script("(() => { if (sessionStorage.getItem('__vhinit')) return; sessionStorage.setItem('__vhinit', '1');"
                        f" const d = {json.dumps(init)}; for (const k in d) localStorage.setItem(k, d[k]); }})()")
    page = ctx.new_page()
    errs: list[str] = []
    page.on("console", lambda m: errs.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errs.append(str(e)))
    reqs: list[str] = []
    page.on("request", lambda r: reqs.append(r.method + " " + r.url.split("/", 3)[-1]) if "/api/" in r.url else None)
    return ctx, page, errs, reqs


def _load(page, url: str) -> None:
    page.goto(url)
    page.wait_for_function("() => window.vhRingPerf && window.vhRingPerf.n > 10 && window.vhMeReady && window.vhMyStyles",
                           timeout=30000)
    time.sleep(0.6)


def _sync(page) -> None:
    """Abgleich jetzt (wie Fokus/Seitenaufruf) und warten, bis er durch ist."""
    if EXPECT_MAIN:
        return
    page.evaluate("() => window.vhStyleSyncNow && window.vhStyleSyncNow()")
    time.sleep(1.5)


def _open_panel(page) -> None:
    if page.evaluate("() => document.getElementById('vh-design-panel').hidden"):
        page.evaluate("() => document.getElementById('btn-vh-design').click()")
    time.sleep(0.4)


def _click(page, sel: str) -> None:
    page.evaluate("(s) => document.querySelector(s).click()", sel)


def _save_style(page, name: str) -> None:
    _click(page, "#vh-dp-save")
    time.sleep(0.2)
    page.fill("#vh-dp-name", name)
    _click(page, "#vh-dp-edit-ok")
    time.sleep(0.3)


def _tile_sel(page, name: str, sid: str | None = None) -> str | None:
    """Kachel nach ID (eindeutig) oder Name; Vorbelegungen heißen teils gleich ("live", "wild")."""
    i = page.evaluate("([n, id]) => [...document.querySelectorAll('#vh-dp-my .vh-dp-my')].findIndex(w => {"
                      " const b = w.querySelector('.vh-dp-sw'); return id ? b.dataset.my === id : b.title === n; })", [name, sid])
    return None if i < 0 else f"#vh-dp-my .vh-dp-my:nth-child({i + 1})"


def _server_items(acc: str) -> list[dict]:
    from agent import style_routes

    return style_routes.load(acc)[0]


def main() -> int:
    global SEED_IDS
    srv = _serve()
    acc, wa = db.login_verified_email("inhaber@example.org")
    _acc2, wb = db.login_verified_email("inhaber@example.org")
    assert acc == _acc2
    seeds = (WEB / "default-styles.js").read_text()
    SEED_IDS = {s["id"] for s in json.loads(seeds.split("=", 1)[1].strip().rstrip(";"))["items"]}
    o: dict = {"checks": {}, "shots": []}
    ok = o["checks"]

    laptop_old = {"id": "olvlaptop1", "name": "laptop alt", "t": 1791000000000, "pal": "fire", "palette": None,
                  "vals": {"size": "0.12", "brightness": "1.3"}, "n": 3500, "zoom": None, "hd": True,
                  "akku": "ultra", "akkuCustom": False, "img": ""}
    raw_a = json.dumps({"v": 1, "items": [laptop_old]})

    with sync_playwright() as p:
        browser = p.chromium.launch(args=GL_ARGS)
        # ----- A: Laptop, angemeldet, eigener Style schon da -----
        ca, pa, ea, ra = _ctx(browser, DESK, wa, {"vh-my-styles-v1": raw_a, "vh-my-seed-v1": "1"})
        ca.grant_permissions(["clipboard-read", "clipboard-write"], origin=srv)
        _load(pa, srv + "/")
        _sync(pa)
        day = datetime.now(UTC).strftime("%Y-%m-%d")
        bak = pa.evaluate("(k) => localStorage.getItem(k)", f"vh-my-styles-v1.bak-{day}")
        ok["r1_backup_unchanged"] = bak == raw_a
        ok["a_first_upload"] = [i["id"] for i in _server_items(acc)] == ["olvlaptop1"]
        _open_panel(pa)
        _save_style(pa, "live")
        _save_style(pa, "wild")
        time.sleep(2.5)  # entprellter PUT
        names_srv = [i["name"] for i in _server_items(acc) if not i.get("del")]
        ids_srv = {i["name"]: i["id"] for i in _server_items(acc) if not i.get("del")}
        ok["a_live_wild_on_server"] = names_srv == ["laptop alt", "live", "wild"]
        o["shots"].append(_shot(pa, "A-1280-panel"))

        # ----- B: Handy, gleiches Konto, leerer localStorage -----
        cb, pb, eb, rb = _ctx(browser, PHONE, wb)
        _load(pb, srv + "/")
        _sync(pb)
        mb = pb.evaluate(MY_JS)
        ok["b_sees_all"] = all(n in mb["names"] for n in ("laptop alt", "live", "wild"))
        ok["b_seeds_not_uploaded"] = not (SEED_IDS & {i["id"] for i in _server_items(acc)})
        _open_panel(pb)
        pb.evaluate("() => document.getElementById('vh-dp-my').scrollIntoView({ block: 'center' })")
        time.sleep(0.3)
        ok["b_tiles"] = all(n in mb["tiles"] for n in ("laptop alt", "live", "wild"))
        o["shots"].append(_shot(pb, "B-390-panel"))
        # Wischen erreicht "wild": vorherige Kachel wählen, Panel zu, einmal nach links wischen
        idx = pb.evaluate("(i) => [...document.querySelectorAll('#vh-design-panel .vh-dp-sw')].filter(b => !b.hidden && b.dataset.pal).findIndex(b => b.dataset.my === i)", ids_srv.get("wild"))
        if idx > 0:
            pb.evaluate("(i) => [...document.querySelectorAll('#vh-design-panel .vh-dp-sw')].filter(b => !b.hidden && b.dataset.pal)[i].click()", idx - 1)
            time.sleep(0.3)
            pb.evaluate("() => document.getElementById('vh-dp-close').click()")
            time.sleep(0.3)
            ring = pb.evaluate(RING_JS)
            Touch(cb, pb).swipe(ring["x"], ring["y"], -120, 4)
            time.sleep(0.4)
            sw = pb.evaluate("() => (document.getElementById('vh-swipe-name') || {}).textContent || ''")
            act = pb.evaluate("() => window.vhStyleState().palette")
            ok["b_swipe_reaches_wild"] = sw.startswith("wild") and pb.evaluate(
                "(i) => { const b = document.querySelector('#vh-dp-my .vh-dp-sw.on'); return !!b && b.dataset.my === i; }", ids_srv.get("wild"))
            o["swipe_palette"] = act
            o["swipe_name"] = sw
            o["shots"].append(_shot(pb, "B-390-swipe-wild"))
        else:
            ok["b_swipe_reaches_wild"] = False
        # Löschen auf B
        _open_panel(pb)
        sel = _tile_sel(pb, "wild", ids_srv.get("wild"))
        if sel:
            _click(pb, sel + " .vh-dp-my-x")
            _click(pb, "#vh-dp-edit-ok")
        time.sleep(2.5)
        _sync(pa)
        ma = pa.evaluate(MY_JS)
        ok["delete_on_b_gone_on_a"] = ids_srv.get("wild") not in ma["ids"] and "wild" not in ma["tiles"]
        ok["delete_tombstone_on_server"] = any(i.get("del") and i["id"] == ids_srv.get("wild") for i in _server_items(acc))
        ok["a_keeps_rest"] = "laptop alt" in ma["names"] and "live" in ma["names"]

        # ----- Teilen auf A -----
        _open_panel(pa)
        sel = _tile_sel(pa, "live", ids_srv.get("live"))
        share_url = None
        if sel and not EXPECT_MAIN:
            _click(pa, sel + " .vh-dp-my-r")
            time.sleep(0.2)
            ok["share_btn_in_rename_menu"] = pa.evaluate("() => { const b = document.getElementById('vh-dp-edit-share'); return !!b && !b.hidden && b.getBoundingClientRect().width > 0; }")
            o["shots"].append(_shot(pa, "A-1280-share-menu"))
            _click(pa, "#vh-dp-edit-share")
            time.sleep(1.2)
            share_url = pa.evaluate("() => window.vhStyleShareLast || null")
            clip = pa.evaluate("() => navigator.clipboard.readText().catch(() => '')")
            toast = pa.evaluate("() => { const t = document.getElementById('vh-tuo-toast'); return t && !t.hidden ? t.textContent : ''; }")
            ok["share_clipboard"] = bool(share_url) and clip == share_url
            ok["share_toast"] = "Zwischenablage" in toast
            o["share_url"] = share_url
            o["shots"].append(_shot(pa, "A-1280-share-toast"))
        else:
            ok["share_btn_in_rename_menu"] = ok["share_clipboard"] = ok["share_toast"] = False

        def open_shared(page, label):
            names0 = page.evaluate(MY_JS)["names"]
            n0 = len(names0)
            # Namenskonflikt nur, wenn hier schon ein "live" liegt (Gast: seit 08.10. keine
            # Vorbelegung mehr unter Meine Styles, die 12 Styles sind eingebaut)
            want = "live (2)" if "live" in names0 else "live"
            page.goto(share_url)
            page.wait_for_function("() => window.vhRingPerf && window.vhRingPerf.n > 10 && window.vhMyStyles", timeout=30000)
            time.sleep(1.2)
            res = {"url_clean": "style=" not in page.url,
                   "toast": page.evaluate("() => { const t = document.getElementById('vh-tuo-toast'); return t && !t.hidden ? t.textContent : ''; }"),
                   "palette": page.evaluate("() => window.vhStyleState().palette"),
                   "not_auto": len(page.evaluate(MY_JS)["names"]) == n0}
            o["shots"].append(_shot(page, f"{label}-shared-preview"))
            page.evaluate("() => document.querySelector('#vh-tuo-toast .vh-toast-act').click()")
            time.sleep(0.5)
            m = page.evaluate(MY_JS)
            res["taken"] = len(m["names"]) == n0 + 1 and m["names"][-1] == want
            res["kept_live"] = "live" in m["names"]
            o["shots"].append(_shot(page, f"{label}-shared-taken"))
            return res

        if share_url:
            # B angemeldet
            rb_res = open_shared(pb, "B-390")
            ok["b_share_preview"] = rb_res["url_clean"] and "live" in rb_res["toast"]
            o["b_share"] = rb_res
            ok["b_share_not_auto"] = rb_res["not_auto"]
            ok["b_share_taken_suffix"] = rb_res["taken"] and rb_res["kept_live"]
            time.sleep(2.5)
            ok["b_share_in_account"] = "live (2)" in [i.get("name") for i in _server_items(acc)]
            _sync(pa)
            ok["a_sees_shared_copy"] = "live (2)" in pa.evaluate(MY_JS)["names"]
            # G Gast
            cg, pg, eg, rg = _ctx(browser, PHONE, None)
            _load(pg, srv + "/")
            rg_res = open_shared(pg, "G-390")
            o["g_share"] = rg_res
            ok["g_share_not_auto"] = rg_res["not_auto"]
            ok["g_share_taken_suffix"] = rg_res["taken"] and rg_res["kept_live"]   # Gast: Kopie "live", nichts ersetzt
            time.sleep(1.5)
            ok["g_no_account_calls"] = not any("api/me/styles" in r for r in rg)
            o["g_requests"] = sorted(set(rg))
            ok["g_console_clean"] = not eg
            o["console_g"] = eg
            cg.close()
        else:
            for k in ("b_share_preview", "b_share_not_auto", "b_share_taken_suffix", "b_share_in_account",
                      "a_sees_shared_copy", "g_share_not_auto", "g_share_taken_suffix", "g_no_account_calls"):
                ok[k] = False

        # ----- 100er-Grenze (Gast, nichts geht zum Server) -----
        hundred = {"v": 1, "items": [{"id": f"h{i:03d}", "name": f"s{i}", "t": 1, "pal": "ice", "palette": None,
                                      "vals": {"size": "0.155"}, "img": ""} for i in range(100)]}
        ch, ph, eh, rh = _ctx(browser, PHONE, None, {"vh-my-styles-v1": json.dumps(hundred), "vh-my-seed-v1": "1"})
        _load(ph, srv + "/")
        _open_panel(ph)
        n_tiles = ph.evaluate("() => document.querySelectorAll('#vh-dp-my .vh-dp-sw').length")
        ph.evaluate("() => { const t = [...document.querySelectorAll('#vh-dp-my .vh-dp-sw')]; t[t.length - 1].scrollIntoView({ block: 'center' }); }")
        time.sleep(0.4)
        last_vis = ph.evaluate("""() => { const t = [...document.querySelectorAll('#vh-dp-my .vh-dp-sw')], b = t[t.length - 1];
          const r = b.getBoundingClientRect(), p = document.getElementById('vh-design-panel').getBoundingClientRect();
          const el = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
          return r.top >= p.top - 1 && r.bottom <= p.bottom + 1 && !!el && b.contains(el); }""")
        o["shots"].append(_shot(ph, "H-390-tile-100"))
        ok["limit_100_all_tiles"] = n_tiles == 100 and last_vis
        ch.close()
        # angemeldet mit 100: Hinweis "100"
        acc3, w3 = db.login_verified_email("voll@example.org")
        c3, p3, e3, r3 = _ctx(browser, DESK, w3, {"vh-my-styles-v1": json.dumps(hundred), "vh-my-seed-v1": "1"})
        _load(p3, srv + "/")
        _sync(p3)
        _open_panel(p3)
        _click(p3, "#vh-dp-save")
        time.sleep(0.3)
        note = p3.evaluate("() => { const n = document.getElementById('vh-dp-note'); return n && !n.hidden ? n.textContent : ''; }")
        ok["limit_100_note"] = "100" in note
        ok["limit_100_synced"] = len([i for i in _server_items(acc3) if not i.get("del")]) == 100
        o["shots"].append(_shot(p3, "H-1280-full-note"))
        c3.close()

        ok["console_a"] = not ea
        ok["console_b"] = not eb
        o["console_a"], o["console_b"] = ea, eb
        ca.close()
        cb.close()
        browser.close()

    o["shots"] = [s for s in o["shots"] if s]
    if OUT:
        Path(OUT).write_text(json.dumps(o, indent=2, ensure_ascii=False))
    print(json.dumps(o, indent=2, ensure_ascii=False))
    green = all(ok.values())
    if EXPECT_MAIN:
        print("EXPECT_MAIN: rot erwartet ->", "ROT (wie erwartet)" if not green else "GRÜN (unerwartet)")
        return 0 if not green else 1
    return 0 if green else 1


if __name__ == "__main__":
    sys.exit(main())
