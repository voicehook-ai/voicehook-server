"""Datenschutz im Call (Produktentscheidung 22.10.2026, Live-Call vom Handy): web/call-privacy.js + Verdrahtung in voice.html.

Fälle der Logik in tests/js/call_privacy.test.cjs (node --test). Hier zusätzlich die Verdrahtung:
  - pagehide/freeze: eigenes Auflegen nur mit ?bgpause=1 (Produktentscheidung 15.11., wie vor #607 trennt beim echten
    Verlassen livekit-client selbst); Rückkehr baut neu auf und holt das Mikro (tests/js/bg_keepalive.test.cjs)
  - Seite unsichtbar: Standard Mikro bleibt an (Produktentscheidung 15.11.); nur mit ?bgpause=1 Mikro-Spur enabled=false
    UND Veröffentlichung stumm, Frist zum Auflegen
  - Mikro-Anfrage mit Frist (hängender In-App-Browser), Anleitung je Browser, In-App-Variante
  - zweiter Tab: Browser-ID + BroadcastChannel, alter Tab stumm (Mikro und Ton), Hierher holen
  - Texte DE und EN vollständig, ohne Gedankenstriche
E2E (echter lokaler LiveKit, headless): tests/e2e/mic_privacy_ui.py.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
WEB = ROOT / "web"
JS_TEST = Path(__file__).parent / "js" / "call_privacy.test.cjs"
BG_TEST = Path(__file__).parent / "js" / "bg_keepalive.test.cjs"
KEYS = ("mic.inapp", "mic.share", "mic.retry", "mic.how.ios-safari", "mic.how.ios-app", "mic.how.android",
        "mic.how.chrome", "mic.how.safari", "mic.how.firefox", "mic.how.other", "mic.how.inapp",
        "bg.paused", "bg.title", "bg.ask", "bg.resume", "bg.hangup", "bg.ended", "tab.other", "tab.take", "mute.paused",
        "mute.reacq")


def _src(name: str = "voice.html") -> str:
    return (WEB / name).read_text()


def _body(src: str, start: str, end: str) -> str:
    i = src.index(start)
    return src[i:src.index(end, i)]


def test_call_privacy_js():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node fehlt")
    r = subprocess.run([node, "--test", str(JS_TEST)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout[-4000:] + r.stderr[-2000:]
    assert "# fail 0" in r.stdout or "ℹ fail 0" in r.stdout


@pytest.mark.parametrize("page", ["voice.html", "en.html"])
def test_script_loaded(page):
    assert '<script src="/call-privacy.js"></script>' in _src(page)


def test_pagehide_and_freeze_end_call_only_with_bgpause():
    src = _src()
    assert "window.addEventListener('pagehide', vhPageGone);" in src
    assert "document.addEventListener('freeze', vhPageGone);" in src
    body = _body(src, "function vhPageGone()", "window.addEventListener('pagehide'")
    assert "if (!lkRoom || !VH_BG_PAUSE) return;" in body       # Produktentscheidung 15.11.: nur mit ?bgpause=1
    assert "vhMicTrackStop(lkRoom)" in body and "vhEndCall(false)" in body
    stop = _body(src, "function vhMicTrackStop(", "function vhMuteBtnSync(")
    assert "t.enabled = false; t.stop();" in stop


def test_hidden_pauses_track_and_publication():
    src = _src()
    hold = _body(src, "function vhMicHoldOn(", "async function vhMicHoldOff(")
    assert "vhMicTrackOff(room)" in hold                       # sofort, synchron
    assert "setMicrophoneEnabled(false)" in hold               # Veröffentlichung stumm (stopMicTrackOnMute)
    off = _body(src, "function vhMicTrackOff(", "function vhMicTrackStop(")
    assert "t.enabled = false" in off
    vis = _body(src, "document.addEventListener('visibilitychange', () => {\n  if (!vhBg", "// Mit ?bgpause=1 (altes Verhalten")
    assert "vhBg.hidden()" in vis and "vhBg.visible()" in vis
    assert "stopMicTrackOnMute: true" in src


def test_mic_comes_back_only_after_click():
    """Rückkehr zeigt nur die Karte; vhMicHoldOff (Mikro an) hängt an Knopf bzw. Mikro-Knopf."""
    src = _src()
    ret = _body(src, "  onReturn: () => {", "async function vhBgResume()")
    assert "vhMicHoldOff" not in ret and "vhMicStart" not in ret and "vhBgResume" in ret
    toggle = _body(src, "async function vhMuteToggle()", "if (btnMute) btnMute.addEventListener('click', vhMuteToggle);")
    assert "vhMicHold === 'tab'" in toggle and "vhMicHold === 'bg'" in toggle
    start = _body(src, "async function vhMicStart(room)", "async function vhMicAllow()")
    assert "if (vhMicHold) return false;" in start


def test_bg_pause_only_mobile_and_configurable():
    """Geräteerkennung bleibt (Diagnose), steuert die Pause aber nicht mehr (Produktentscheidung 15.11.)."""
    src = _src()
    assert re.search(r"const VH_BG_MOBILE = !!\(VHP && \(VH_PHONE \|\| VHP\.isMobile\(", src)
    assert "mobile: VH_BG_MOBILE" in src
    hang = _body(src, "function vhBgHangupMs()", "function vhGumTimeoutMs()")
    assert "window.VH_BG_HANGUP_MS" in hang and "'bgsec'" in hang


def test_bg_default_mic_stays_on_optin_bgpause():
    """Produktentscheidung 15.11.: Tab im Hintergrund lässt das Mikro an und legt nicht auf. Die alte Pause
    (Mikro aus, Auflegen nach Frist) nur mit ?bgpause=1. Tab-Übernahme bleibt."""
    src = _src()
    m = re.search(r"const VH_BG_PAUSE = (.+);\n", src)
    assert m, "VH_BG_PAUSE fehlt"
    expr = m[1]
    assert "get('bgpause') === '1'" in expr                     # nur ausdrücklich per URL
    assert "isMobile" not in expr and "VH_PHONE" not in expr and "VH_BG_MOBILE" not in expr
    # alle Wege in die Pause hängen an VH_BG_PAUSE: Start der Wache und visibilitychange
    vis = _body(src, "document.addEventListener('visibilitychange', () => {\n  if (!vhBg", "// Mit ?bgpause=1 (altes Verhalten")
    assert "if (!vhBg || !VH_BG_PAUSE || !lkConnected) return;" in vis
    start = _body(src, "function vhGuardStart(room)", "function vhGuardStop()")
    assert "if (vhBg && VH_BG_PAUSE && !vhBg.state().active)" in start
    assert start.count("vhBg.hidden()") == 1
    assert src.count("vhBg.hidden()") == 2 and src.count("vhBg.start()") == 1
    assert "vhMicHoldOn('bg')" in _body(src, "  onPause: () => {", "  onHangup: () => {")
    assert src.count("vhMicHoldOn('bg')") == 1
    # pagehide/freeze: eigenes Auflegen nur mit ?bgpause=1; livekit-Standard (disconnectOnPageLeave) unangetastet
    assert "if (!lkRoom || !VH_BG_PAUSE) return;" in _body(src, "function vhPageGone()", "window.addEventListener('pagehide'")
    assert "disconnectOnPageLeave:" not in src and "removeEventListener('freeze'" not in src
    # zweiter Tab übernimmt (unabhängig von VH_BG_PAUSE)
    assert "if (vhTabs && vhTabs.state().room !== name) vhTabs.claim(name);" in start
    assert "VH_BG_PAUSE" not in _body(src, "const vhTabs = VHP ? VHP.tabGuard({", "function vhGuardStart(")


def test_gum_timeout_and_help():
    src = _src()
    start = _body(src, "async function vhMicStart(room)", "async function vhMicAllow()")
    assert "window.vhPrivacy.withTimeout(req, vhGumTimeoutMs()" in start
    blocked = _body(src, "function vhMicBlockedSet(on)", "function vhMicRoomUrl()")
    assert "vhToastHow(vhT('mic.how.' + VH_MIC_HELP))" in blocked
    assert "if (VH_INAPP)" in blocked and "vhT('mic.inapp')" in blocked and "navigator.share" in blocked


def test_second_tab_mutes_mic_and_sound():
    src = _src()
    y = _body(src, "  onYield: () => {", "async function vhTabTake()")
    assert "vhMicHoldOn('tab')" in y and "vhSpeakerOff = true" in y and "vhSpeakerApply()" in y and "vhTabCard()" in y
    take = _body(src, "async function vhTabTake()", "function vhGuardStart(")
    assert "vhTabs.reclaim()" in take and "vhMicHoldOff()" in take
    assert "VHP.browserId(localStorage)" in src and "new BroadcastChannel(VHP.CHANNEL)" in src
    assert "vhGuardStop()" in _body(src, "function vhEndCall(fromEvent)", "vhRejoinStop();")


def test_texts_de_en_no_dashes():
    src = _src()
    de = src[src.index("    de: {"):src.index("    en: {")]
    en = src[src.index("    en: {"):]
    for k in KEYS:
        for name, block in (("de", de), ("en", en)):
            m = re.search(r"'" + re.escape(k) + r"': '((?:[^'\\]|\\.)*)'", block)
            assert m, f"{k} fehlt ({name})"
            assert "–" not in m[1] and "—" not in m[1], f"Gedankenstrich in {k} ({name})"
    assert "Mikro pausiert, Tab im Hintergrund." in de
    assert "Call läuft in einem anderen Fenster. Hierher holen?" in de
    assert "Weiter im Call?" in de


def test_mic_blocked_prefix_kept():
    """Der bestehende Hinweis bleibt (mic_denied.py prüft den Anfang), In-App ebenfalls mit demselben Anfang."""
    src = _src()
    assert "'mic.blocked': 'Mikrofon blockiert." in src and "'mic.inapp': 'Mikrofon blockiert." in src
    assert "'mic.inapp': 'Microphone blocked." in src


def test_no_content_logging():
    js = (WEB / "call-privacy.js").read_text()
    assert "console." not in js
    block = _body(_src(), "// ── Datenschutz im Call (Produktentscheidung 22.10.", "window.vhPrivacyState")
    assert "console." not in block



@pytest.mark.parametrize("page", ["voice.html", "en.html"])
def test_bg_keepalive_js(page):
    """Produktentscheidung 15.11.: Hintergrund/freeze trennt nicht, Rückkehr baut neu auf und holt das Mikro.
    Echte Verdrahtung aus der Seite + call-privacy.js in node (tests/js/bg_keepalive.test.cjs)."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node fehlt")
    import os
    r = subprocess.run([node, "--test", str(BG_TEST)], capture_output=True, text=True, timeout=60,
                       env={**os.environ, "VH_PAGE": page})
    assert r.returncode == 0, r.stdout[-4000:] + r.stderr[-2000:]
    assert "# fail 0" in r.stdout or "ℹ fail 0" in r.stdout
