"""Startseite für neue Konten (Trichter 26.11.2026: 180 Aufrufe, 4 gestartete Calls).

1A  "Mit Delta sprechen" bleibt auch für Angemeldete sichtbar, solange das Konto noch kein
    Gespräch hatte. Signal: GET /api/me has_called (billing/ledger.account_has_call, nur lesend).
    Abgemeldet und Konten mit Gespräch: wie zuvor.
2A  Der Einrichtungs-Block im Einladungs-Panel (bisher nur html.vh-dev) ist für alle über einen
    kleinen Link an derselben Stelle erreichbar. Countdown und Hilfe-Satz bleiben Dev-Herkunft.

Die Seitenlogik läuft als Ausschnitt aus web/voice.html in node (wie die Seite sie ausführt);
jede Prüfung der Seite hat eine Positivkontrolle auf einer verdorbenen Kopie. Rendering im
Browser: tests/e2e/dev_activation_ui.py (2A) und tests/e2e/delta_button.py.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from agent.billing import db, ledger
from agent.server import app

from .test_billing import _env as _billing_env  # noqa: F401  (Stripe/LiveKit-Env)
from .test_billing_r4 import H
from .test_logout import _login, outbox  # noqa: F401

ROOT = Path(__file__).resolve().parents[3]
HTML = (ROOT / "web" / "voice.html").read_text(encoding="utf-8")
EN = (ROOT / "web" / "en.html").read_text(encoding="utf-8")
BESUCH_JS = (ROOT / "web" / "besuch.js").read_text(encoding="utf-8")


@pytest.fixture
def client():
    return TestClient(app)


def _row(acc: str, room: str, speech: float | None) -> None:
    with db._Tx() as conn:
        conn.execute(
            "INSERT INTO call_ledger (room, job, mode, payer_category, account_id, started_at, ended_at,"
            " duration_s, human_speech_s, end_reason) VALUES (?, 'j', 'normal', 'free', ?, ?, ?, 30, ?, 'ended')",
            (room, acc, "2026-11-26T10:00:00+00:00", "2026-11-26T10:00:30+00:00", speech))


# ----- 1A Server: has_called ---------------------------------------------------------------

def test_me_has_called_follows_the_ledger(client, outbox):  # noqa: F811
    assert client.get("/api/me", headers=H).json()["has_called"] is None          # abgemeldet: kein Wert
    w = _login(client, "neu@x.de", outbox)
    hw = {**H, "x-wallet-token": w}
    acc = db.account_for_token(w)
    assert client.get("/api/me", headers=hw).json()["has_called"] is False        # neues Konto
    _row("anderes-konto", "r-fremd", 12.0)
    assert client.get("/api/me", headers=hw).json()["has_called"] is False        # fremde Zeile zählt nicht
    _row(acc, "r-stumm", 0.0)
    assert client.get("/api/me", headers=hw).json()["has_called"] is False        # stummer Testcall zählt nicht
    _row(acc, "r-echt", 4.5)
    assert client.get("/api/me", headers=hw).json()["has_called"] is True


def test_unknown_speech_counts_as_call_and_read_errors_stay_quiet(client, outbox, monkeypatch):  # noqa: F811
    w = _login(client, "live@x.de", outbox)
    acc = db.account_for_token(w)
    _row(acc, "r-live", None)                                                      # Sprechzeit unbekannt
    assert ledger.account_has_call(acc) is True
    assert ledger.account_has_call(None) is None and ledger.account_has_call("") is None

    def boom():
        raise RuntimeError("db weg")
    monkeypatch.setattr(ledger.db, "connect", boom)
    assert ledger.account_has_call(acc) is None                                    # /api/me scheitert daran nie


def test_has_called_only_reads(client, outbox):  # noqa: F811
    w = _login(client, "lesen@x.de", outbox)
    hw = {**H, "x-wallet-token": w}

    def snap():
        conn = db.connect()
        try:
            return conn.execute("SELECT COUNT(*), COALESCE(SUM(billed_ueur), 0) FROM call_ledger").fetchone()[:]
        finally:
            conn.close()
    before = tuple(snap())
    for _ in range(3):
        client.get("/api/me", headers=hw)
    assert tuple(snap()) == before


# ----- 1A Seite: Sichtbarkeit (Ausschnitt aus voice.html in node) ---------------------------

def _visibility(html: str, cases: list[dict]) -> list[dict]:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node fehlt")
    a = html.index("let vhCalledHere = false;")
    b = html.index("if (btnDelta) btnDelta.addEventListener('click'", a)
    login = html[html.index("function vhLoggedIn()"):].split("\n", 1)[0]
    script = (
        "const out = [];\n"
        f"for (const c of {json.dumps(cases)}) {{\n"
        "  const cls = new Set(), root = new Set(c.handheld ? ['vh-handheld'] : []);\n"
        "  const list = (s) => ({ contains: (n) => s.has(n), toggle: (n, on) => { on ? s.add(n) : s.delete(n); } });\n"
        "  const document = { body: { classList: list(cls) }, documentElement: { classList: list(root) } };\n"
        "  const window = { vhMeReady: c.ready !== false };\n"
        "  const btnDelta = { hidden: true };\n"
        "  let vhMe = c.me, lkConnected = !!c.call;\n"
        "  const VH_PREFILL_ROOM = c.room || '';\n"
        f"  {login}\n"
        f"  {html[a:b]}\n"
        "  if (c.started) vhMarkSeen();\n"
        "  vhFirstVisitRender();\n"
        "  out.push({ shown: !btnDelta.hidden, first: cls.has('vh-first-visit'), gate: root.has('vh-handheld'),\n"
        "             tap: root.has('vh-hh-acct') });\n"
        "}\n"
        "console.log(JSON.stringify(out));\n"
    )
    r = subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[-800:]
    return json.loads(r.stdout)


ME_IN = {"email_verified": True, "email_masked": "n***@x.de"}
CASES = [
    {"me": {"email_verified": None, "has_called": None}},          # 0 abgemeldet
    {"me": None},                                                  # 1 abgemeldet, /api/me ohne Antwort
    {"me": {**ME_IN, "has_called": False}},                        # 2 angemeldet ohne Gespräch
    {"me": {**ME_IN, "has_called": True}},                         # 3 angemeldet mit Gespräch
    {"me": {**ME_IN}},                                             # 4 alter Server ohne Feld: wie zuvor
    {"me": {**ME_IN, "has_called": None}},                         # 5 Lesefehler: wie zuvor
    {"me": {**ME_IN, "has_called": False}, "ready": False},        # 6 /api/me noch nicht da
    {"me": {**ME_IN, "has_called": False}, "room": "abc"},         # 7 Einladungslink /r/<slug>
    {"me": {**ME_IN, "has_called": False}, "call": True},          # 8 im Call
    {"me": {**ME_IN, "has_called": False}, "started": True},       # 9 Call lief schon in dieser Seite
    {"me": {"email_verified": None}, "started": True},             # 10 abgemeldet nach einem Call: wie zuvor
]
WANT = [True, True, True, False, False, False, False, False, False, False, True]


def test_delta_button_visibility():
    got = _visibility(HTML, CASES)
    assert [g["shown"] for g in got] == WANT
    assert all(g["shown"] == g["first"] for g in got)              # Knopf und Layout-Klasse immer gemeinsam


def test_mobile_gate_stays_for_logged_out_only():
    """Echtes Handy: die Weiche (html.vh-handheld) gilt nur abgemeldet. Angemeldet ohne Gespräch
    bleibt der Hauptknopf, der Delta-Knopf kommt dazu; ohne Handy entsteht die Klasse nie."""
    cases = [{**c, "handheld": True} for c in CASES[:4]] + [CASES[2]]
    got = _visibility(HTML, cases)
    assert [g["gate"] for g in got] == [True, True, False, False, False]
    assert [g["shown"] for g in got] == [True, True, True, False, True]
    assert [g["tap"] for g in got] == [False, False, True, True, False]         # 44-px-Marke nur Handy + angemeldet
    broken = HTML.replace("classList.toggle('vh-handheld', !vhLoggedIn())", "classList.toggle('vh-handheld', true)")
    assert broken != HTML and _visibility(broken, cases)[2]["gate"] is True    # Positivkontrolle


def test_delta_button_visibility_positive_control():
    old = HTML.replace("(!vhLoggedIn() || vhNoCallYet())", "!vhLoggedIn()")
    assert old != HTML
    got = [g["shown"] for g in _visibility(old, CASES)]
    assert got[2] is False and got != WANT                         # der Stand vor 1A fällt auf


# ----- 2A Seite: Einrichtungs-Block für alle ------------------------------------------------

def _setup_problems(html: str) -> list[str]:
    bad = []
    if "const setupOn = VH_DEV || vhSetupOpen;" not in html:
        bad.append("Block nicht mehr an Dev-Herkunft ODER Aufklappen gebunden")
    if "'<button type=\"button\" class=\"vh-setup-open\" aria-expanded=\"false\"></button>'" not in html:
        bad.append("Link zum Aufklappen fehlt im Panel ohne Dev-Herkunft")
    if "open.textContent = vhT('setup.hd');" not in html:
        bad.append("Link trägt nicht den vorhandenen Text setup.hd")
    if "vhSetupRender(box, null);" not in html:
        bad.append("Aufklappen baut nicht den vorhandenen Block (ohne Countdown)")
    if "VH_DEV ? banner.querySelector('.vh-invite-hint:not(.vh-setup) .vh-invite-status') : null" not in html:
        bad.append("Countdown nicht mehr auf Dev-Herkunft begrenzt")
    if "html.vh-dev .vh-exp-tip:not(.vh-exp-tip-music)," not in html:
        bad.append("Bedien-Hinweis-Regel der Dev-Landing verändert")
    if "box.querySelector('[role=\"tab\"][aria-selected=\"true\"]'); if (first) first.focus();" not in html:
        bad.append("Fokus nach dem Aufklappen fehlt")
    end = html[html.index("function vhInviteEnd()"):].split("\n}\n", 1)[0]
    if "banner.classList.remove('vh-setup-on');" not in end:
        bad.append("vhInviteEnd räumt vh-setup-on nicht ab")
    if "html.vh-hh-acct:not(.vhm-call) body.vh-first-visit #btn-vh-delta{min-height:44px;}" not in html:
        bad.append("44 px Tippfläche für den Delta-Link am Handy (angemeldet) fehlt")
    if "copy.className = 'vh-copy-btn vh-act-copy vh-setup-copy';" not in html:
        bad.append("Kopieren im Block trägt nicht mehr .vh-act-copy")
    return bad


def test_setup_block_reachable_for_everyone():
    assert _setup_problems(HTML) == []
    assert _setup_problems(EN) == []


@pytest.mark.parametrize("corrupt", [
    lambda h: h.replace("const setupOn = VH_DEV || vhSetupOpen;", "const setupOn = VH_DEV;"),
    lambda h: h.replace("class=\"vh-setup-open\"", "class=\"x\""),
    lambda h: h.replace("vhSetupRender(box, null);", ""),
    lambda h: h.replace(") : null);", "));"),
    lambda h: h.replace("vh-copy-btn vh-act-copy vh-setup-copy", "vh-copy-btn vh-setup-copy"),
    lambda h: h.replace("if (first) first.focus();", ""),
    lambda h: h.replace("  if (banner) banner.classList.remove('vh-setup-on');\n", ""),
    lambda h: h.replace("#btn-vh-delta{min-height:44px;}", "#btn-vh-delta{}"),
])
def test_setup_block_positive_control(corrupt):
    broken = corrupt(HTML)
    assert broken != HTML and _setup_problems(broken)


def test_buttons_keep_their_event_names():
    """Die jetzt öfter sichtbaren Knöpfe melden weiter unter ihren festen Namen (web/besuch.js)."""
    assert "['#btn-vh-delta', 'start_delta']" in BESUCH_JS
    assert "['.vh-act-copy,#vh-copy-snippet', 'copy_agent_guide']" in BESUCH_JS
    assert 'id="btn-vh-delta"' in HTML and "vhFunnelPre('start_delta');" in HTML
    names = BESUCH_JS.split("cta_clicked: { name: [", 1)[1].split("]", 1)[0]
    assert names == "'start_call', 'start_delta', 'login', 'topup', 'copy_agent_guide', 'try_first'"


# ----- 2A Ereignisse nach dem Aufklappen ohne Dev-Herkunft ----------------------------------

def _setup_copy_events(html: str) -> list[dict]:
    """vhFunnelSetup und der Kopieren-Klick aus vhSetupRender laufen in node OHNE Dev-Herkunft
    (VH_DEV gibt es dort nicht: jede Bindung daran wäre ein ReferenceError)."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node fehlt")
    fn = html[html.index("function vhFunnelSetup(tab) {"):html.index("function vhSetupRender(box, st) {")]
    a = html.index("  copy.addEventListener('click', async () => {", html.index("function vhSetupRender(box, st) {"))
    click = html[a:html.index("  box.querySelector('.vh-invite-actions').appendChild(copy);", a)]
    script = (
        "const posts = []; let handler = null;\n"
        "const fetch = (u, o) => { posts.push({ u, m: o.method, b: JSON.parse(o.body) }); return Promise.resolve({ ok: true }); };\n"
        "let vhInvitePrepared = { room: 'raum-1' }, vhSetupTab = 'claude', tm = null;\n"
        "const vhSetupSent = new Set(), cmd = () => 'befehl', pre = {}, vhT = (k) => k;\n"
        "const vhCopyText = async () => true, vhSelectNode = () => {};\n"
        "const copy = { classList: { add() {}, remove() {} }, lastChild: {}, addEventListener: (e, f) => { handler = f; } };\n"
        f"{fn}\n{click}\n"
        "(async () => { await handler(); await handler(); vhSetupTab = 'codex'; await handler();\n"
        "  vhInvitePrepared = { room: '' }; await handler(); console.log(JSON.stringify(posts)); process.exit(0); })();\n"
    )
    r = subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[-800:]
    return json.loads(r.stdout)


def test_copy_in_opened_block_reports_setup_without_dev_origin():
    got = _setup_copy_events(HTML)
    assert got == [{"u": "/api/funnel/event", "m": "POST", "b": {"room": "raum-1", "stage": "setup", "tab": "claude"}},
                   {"u": "/api/funnel/event", "m": "POST", "b": {"room": "raum-1", "stage": "setup", "tab": "codex"}}]
    render = HTML[HTML.index("function vhSetupRender(box, st) {"):HTML.index("function vhSetupTick() {")]
    assert "VH_DEV" not in render                                   # der Block selbst kennt keine Herkunft


def test_copy_event_positive_control():
    broken = HTML.replace("    vhFunnelSetup(tab);\n", "    if (VH_DEV) vhFunnelSetup(tab);\n")
    assert broken != HTML
    with pytest.raises(AssertionError, match="VH_DEV is not defined"):
        _setup_copy_events(broken)                                  # ReferenceError: an Dev-Herkunft gebunden


def test_copy_button_matches_the_fixed_event_selector():
    """besuch.js meldet cta_clicked über feste Selektoren; der Kopieren-Knopf des Blocks trägt
    .vh-act-copy, der Aufklapp-Link keinen der Selektoren (kein neues Ereignis, kein falsches)."""
    cta = BESUCH_JS.split("const CTA = [", 1)[1].split("];", 1)[0]
    sels = [p.split("'")[1] for p in cta.split("[")[1:]]
    assert ".vh-act-copy,#vh-copy-snippet" in sels
    assert not [s for s in sels if "vh-setup-open" in s or "vh-setup " in s]
    assert "copy.className = 'vh-copy-btn vh-act-copy vh-setup-copy';" in HTML
