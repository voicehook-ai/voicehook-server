#!/usr/bin/env python3
"""Browser-Beleg CSRF auf POST /api/checkout (Produktentscheidung 06.10.). Zero cost, offline.

Echter Server (agent.server:app per uvicorn auf 127.0.0.1, Stripe-Aufruf gemockt und
gezählt) und echtes Chromium. Das Opfer ist auf dem voicehook-Origin angemeldet
(Wallet-Token in localStorage, wie /login es ablegt) und öffnet eine fremde Seite auf
einem anderen Origin und einer anderen Site (echter zweiter Server
http://localhost:<port2>/evil.html gegen http://127.0.0.1:<port>; beide Loopback, damit
Chromiums Local-Network-Schutz die einfachen Anfragen nicht schon vorher abfängt und
der Test leer bliebe). Die versucht, für das Opfer einen Checkout auszulösen:

  1. fetch no-cors POST (text/plain, credentials include)  -> einfache Anfrage, kein Token
  2. fetch cors POST mit X-Wallet-Token-Header             -> Preflight, vom Browser geblockt
  3. HTML-Formular POST (auto-submit)                       -> einfache Anfrage, kein Token
  4. localStorage des voicehook-Origins lesen               -> fremder Origin sieht nichts

Erwartung: kein einziger Stripe-Aufruf, keine 200 auf /api/checkout vom fremden Origin.
Positivkontrolle: dieselbe Anfrage von der voicehook-Seite mit Token -> 200, 1 Aufruf.

Läuft mit dem Projekt-venv (fastapi, uvicorn) plus Playwright:
  PYTHONPATH=apps:<site-packages mit playwright> python tests/e2e/topup_csrf.py
"""
import http.server
import os
import socket
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, "..", "..", "apps")))

s = socket.socket()
s.bind(("127.0.0.1", 0))
PORT = s.getsockname()[1]
s.close()
BASE = f"http://127.0.0.1:{PORT}"
s = socket.socket()
s.bind(("127.0.0.1", 0))
EVIL_PORT = s.getsockname()[1]
s.close()
EVIL_URL = f"http://localhost:{EVIL_PORT}/evil.html"
os.environ.update({
    "VOICEHOOK_STATE_DIR": tempfile.mkdtemp(prefix="vh-csrf-"), "STRIPE_SECRET_KEY": "sk_test_dummy",
    "STRIPE_WEBHOOK_SECRET": "whsec_dummy", "VOICEHOOK_PUBLIC_URL": BASE, "INVITE_SECRET": "x",
    "DEEPGRAM_API_KEY": "x", "GOOGLE_API_KEY": "x",
})

import uvicorn  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

from agent.billing import db, stripe_api  # noqa: E402
from agent.server import app  # noqa: E402

CREATED, SEEN = [], []
stripe_api.create_checkout_session = lambda p, **_: (CREATED.append(p) or
                                                     {"id": f"cs_csrf_{len(CREATED)}", "url": "https://checkout.stripe.test/x"})


@app.middleware("http")
async def _record(request, call_next):
    resp = await call_next(request)
    if request.url.path == "/api/checkout":
        SEEN.append((request.method, request.headers.get("origin", ""),
                     bool(request.headers.get("x-wallet-token")), resp.status_code))
    return resp


fails = []


def check(ok, msg):
    print(f"  {'PASS' if ok else 'FAIL'}  {msg}", flush=True)
    if not ok:
        fails.append(msg)


EVIL = """<!doctype html><title>evil</title><body>
<iframe name="sink" style="display:none"></iframe>
<form id="f" method="POST" action="BASE/api/checkout" target="sink" enctype="text/plain">
<input name='{"amount_eur":20,"x":"' value='"}'></form>
<script>
window.results = {};
(async () => {
  try { const r = await fetch('BASE/api/checkout', { method:'POST', mode:'no-cors', credentials:'include',
          headers:{ 'Content-Type':'text/plain' }, body:'{"amount_eur":20}' });
        window.results.nocors = r.type; } catch (e) { window.results.nocors = 'error'; }
  try { const r = await fetch('BASE/api/checkout', { method:'POST', credentials:'include',
          headers:{ 'Content-Type':'application/json', 'X-Wallet-Token':'vhw_guess' }, body:'{"amount_eur":20}' });
        window.results.cors = 'status ' + r.status; } catch (e) { window.results.cors = 'blocked'; }
  window.results.storage = localStorage.getItem('vh-wallet-v1');
  document.getElementById('f').submit();
  setTimeout(() => { window.results.done = true; }, 1500);
})();
</script></body>""".replace("BASE", BASE)


def main():
    _acc, wallet = db.login_verified_email("opfer@example.com")
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=PORT, log_level="warning"))
    threading.Thread(target=srv.run, daemon=True).start()
    while not srv.started:
        time.sleep(0.05)

    class Evil(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            body = EVIL.encode()
            self.send_response(200)
            self.send_header("content-type", "text/html; charset=utf-8")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    evil_srv = http.server.ThreadingHTTPServer(("127.0.0.1", EVIL_PORT), Evil)
    threading.Thread(target=evil_srv.serve_forever, daemon=True).start()
    try:
        with sync_playwright() as p:
            b = p.chromium.launch()
            ctx = b.new_context()
            # Bewusst KEIN ctx.route: mit aktivem Routing beantwortet Playwright CORS-Preflights
            # selbst, dann käme der Header-POST am Browser-Schutz vorbei (verfälschter Test).
            victim = ctx.new_page()
            victim.goto(BASE + "/api/billing/config")                 # voicehook-Origin
            victim.evaluate("t => localStorage.setItem('vh-wallet-v1', t)", wallet)
            print(f"\n== Angriff von {EVIL_URL} (Opfer auf {BASE} angemeldet)")
            evil = ctx.new_page()
            evil.goto(EVIL_URL)
            evil.wait_for_function("() => window.results && window.results.done", timeout=15000)
            res = evil.evaluate("window.results")
            print("  evil page results:", res, flush=True)
            check(res["cors"] == "blocked", f"fetch mit X-Wallet-Token-Header vom Browser geblockt ({res['cors']})")
            check(res["storage"] is None, "fremder Origin liest das Wallet-Token nicht (localStorage je Origin)")
            check(CREATED == [], f"kein Stripe-Checkout ausgelöst ({len(CREATED)})")
            posts = [x for x in SEEN if x[0] == "POST" and x[1].startswith("http://localhost")]
            check(posts and all(not tok and st in (401, 422) for _m, _o, tok, st in posts),
                  f"einfache POSTs kamen ohne Token an und scheiterten {posts}")
            check(not any(x[0] == "POST" and x[2] for x in SEEN),
                  "kein POST mit Token-Header erreichte den Server (Preflight blockiert)")
            print("\n== Positivkontrolle: voicehook-Seite selbst, mit Token")
            st = victim.evaluate("""async t => (await fetch('/api/checkout', { method:'POST',
                headers:{ 'Content-Type':'application/json', 'X-Wallet-Token':t },
                body: JSON.stringify({ amount_eur: 20 }) })).status""", wallet)
            check(st == 200 and len(CREATED) == 1, f"gleicher Origin mit Token -> {st}, Aufrufe {len(CREATED)}")
            b.close()
    finally:
        srv.should_exit = True
        evil_srv.shutdown()
    print(f"\n{'ALL PASS' if not fails else f'{len(fails)} FAIL'}  (Server sah: {SEEN})", flush=True)
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
