"""Stimme im Standardmodus aus dem Burger-Menü (Produktentscheidung 19.10.2026 live), apps/agent/deltavoice.py.

Auswahl (Reihenfolge, Favoriten, keine gesperrten), Prüfung der Wahl, Wirkung im Call
(Normal: Deltas Stimme, Operator weicht aus; Solo: die EINE Stimme des Calls, schlägt den
Wunsch des Agenten, ab dem nächsten Satz ohne Reconnect), Sprachwechsel behält den Sprecher,
Konto-Speicher (GET/PUT /api/me/voice) und die festen Hörproben je Stimme und Sprache.
Jeder Test hat eine Positivkontrolle.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from agent import deltavoice, solo, style_routes
from agent import lang as call_lang
from agent.opvoice import BLOCKED_VOICES, FAVORITE_VOICES, OperatorVoices
from agent.server import app
from agent.tests.billing_helpers import make_account
from agent.voice import session_voice

DELTA = "de-DE-Chirp3-HD-Charon"
WEB = Path(__file__).resolve().parents[3] / "web"


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    monkeypatch.delenv("VOICEHOOK_TTS_VOICE", raising=False)
    deltavoice.set_chosen(None)
    call_lang.set_current("de")
    style_routes._HITS.clear()
    yield
    deltavoice.set_chosen(None)
    call_lang.set_current("de")
    style_routes._HITS.clear()


class _TTS:
    """Google-TTS-Ersatz: update_options stellt die Stimme um, zählt Aufrufe (kein Reconnect)."""

    def __init__(self, voice: str) -> None:
        self.voice, self.updates = voice, 0

    def on(self, *_a) -> None:  # noqa: ANN002
        pass

    def update_options(self, *, voice_name: str, language: str) -> None:
        assert language == voice_name[:5]  # Google: Sprache muss zum Stimmnamen passen
        self.voice, self.updates = voice_name, self.updates + 1


def _voices() -> tuple[OperatorVoices, _TTS]:
    v = OperatorVoices(tts_factory=_TTS, warm=False, delta=DELTA)
    tts = _TTS(DELTA)
    v.default_tts = tts
    return v, tts


# ----- Auswahl und Prüfung ---------------------------------------------------------------
def test_choices_order_default_favorites_no_blocked():
    c = deltavoice.choices()
    assert c[0] == "Charon"                              # Deltas Standard zuerst
    assert tuple(c[1:4]) == FAVORITE_VOICES               # Favoriten oben
    assert not BLOCKED_VOICES & set(c)                    # gesperrte fehlen
    assert len(c) == len(set(c)) == 26
    # Positivkontrolle: anderer Standard steht vorn, Favoriten bleiben direkt dahinter
    c2 = deltavoice.choices("Puck")
    assert c2[0] == "Puck" and tuple(c2[1:4]) == FAVORITE_VOICES and c2.count("Puck") == 1


def test_parse_validates():
    assert deltavoice.parse("leda") == "Leda"
    assert deltavoice.parse(" ZEPHYR ") == "Zephyr"
    assert deltavoice.parse("") == "" and deltavoice.parse(None) == ""      # Standard
    for bad in ("Fenrir", "Aoede", "Despina", "Sulafat", "Bogus", "de-DE-Chirp3-HD-Leda", 7, ["Leda"], "x" * 50):
        assert deltavoice.parse(bad) is None, bad


def test_page_list_matches_choices():
    import re

    html = (WEB / "voice.html").read_text(encoding="utf-8")
    m = re.search(r"const VH_SV_VOICES = \[([^\]]*)\];", html)
    favs = re.search(r"const VH_SV_FAVS = \[([^\]]*)\];", html)
    assert m and favs
    page = [x.strip().strip("'") for x in m.group(1).split(",")]
    assert page == deltavoice.choices()                   # Seite = SSOT opvoice/deltavoice
    assert [x.strip().strip("'") for x in favs.group(1).split(",")] == list(FAVORITE_VOICES)
    assert "vhSvDefault = 'Charon'" in html and deltavoice.default_short() == "Charon"
    # Positivkontrolle: eine gesperrte Stimme in der Seite fiele auf
    assert not BLOCKED_VOICES & set(page)


# ----- Wirkung im Call ---------------------------------------------------------------------
def test_session_voice_follows_pick_and_language():
    assert session_voice() == DELTA
    deltavoice.set_chosen("Leda")
    assert session_voice() == "de-DE-Chirp3-HD-Leda"
    call_lang.set_current("en")                            # Sprachwechsel im Call: gleicher Sprecher
    assert session_voice() == "en-US-Chirp3-HD-Leda"
    # Positivkontrolle: Standard gewählt -> wieder Charon
    deltavoice.set_chosen("Charon")
    assert deltavoice.chosen() is None and session_voice() == "en-US-Chirp3-HD-Charon"


def test_normal_pick_switches_delta_without_reconnect(monkeypatch):
    monkeypatch.setattr(solo, "is_solo", lambda: False)
    voices, tts = _voices()
    voices.assign("claude-1")                              # erster Agent bekommt Leda
    assert voices.voice_for("claude-1") == "de-DE-Chirp3-HD-Leda"
    cur = deltavoice.apply_pick("Leda", voices, tts, None, solo=False)
    assert cur == tts.voice == voices.delta == "de-DE-Chirp3-HD-Leda"
    assert tts.updates == 1                                # update_options, keine neue TTS
    assert voices.voice_for("claude-1") == "de-DE-Chirp3-HD-Zephyr"   # weicht aus, nie Deltas
    # Positivkontrolle: zurück auf Standard -> Charon, der Agent behält Zephyr
    cur = deltavoice.apply_pick("", voices, tts, cur, solo=False)
    assert cur == tts.voice == DELTA and voices.voice_for("claude-1") == "de-DE-Chirp3-HD-Zephyr"


def test_solo_pick_is_call_voice_and_beats_agent_wish(monkeypatch):
    monkeypatch.setenv("VOICEHOOK_OPERATOR_OWN_VOICES", "1")   # alter Weg: Wunsch des Agenten zählt
    monkeypatch.setattr(solo, "is_solo", lambda: True)
    voices, tts = _voices()
    voices.assign("claude-1", wish="Puck")                 # Agent wünscht Puck
    cur = solo.apply_voice(tts, solo.call_voice(voices.voice_for("claude-1"), None, voices.delta), DELTA)
    assert cur == "de-DE-Chirp3-HD-Puck"
    cur = deltavoice.apply_pick("Orus", voices, tts, cur, solo=True, agent="claude-1")
    assert cur == tts.voice == "de-DE-Chirp3-HD-Orus"      # Wahl des Menschen gilt
    # spätere Sync (worker._solo_voice mit pick) bleibt bei der Wahl, auch gegen den Wunsch
    want = solo.call_voice(voices.voice_for("claude-1"), cur, voices.delta,
                           pick=voices.delta if deltavoice.chosen() else None)
    assert want == "de-DE-Chirp3-HD-Orus"
    # Solo-Ausgabe läuft über die Session-TTS (eine Stimme für alles)
    assert voices.tts_for("claude-1") is tts
    # Positivkontrolle: Standard -> wieder die Stimme ohne Wahl (Wunsch des Agenten)
    cur = deltavoice.apply_pick("", voices, tts, cur, solo=True, agent="claude-1")
    assert cur == tts.voice == "de-DE-Chirp3-HD-Puck"


def test_solo_pick_without_agent_and_call_voice_pick(monkeypatch):
    monkeypatch.setenv("VOICEHOOK_OPERATOR_OWN_VOICES", "1")   # alter Weg: Wunsch des Agenten zählt
    assert solo.call_voice(None, None, DELTA, pick="de-DE-Chirp3-HD-Leda") == "de-DE-Chirp3-HD-Leda"
    assert solo.call_voice("de-DE-Chirp3-HD-Puck", None, DELTA) == "de-DE-Chirp3-HD-Puck"  # ohne Wahl wie bisher
    voices, tts = _voices()
    assert deltavoice.apply_pick("Kore", voices, tts, None, solo=True) == "de-DE-Chirp3-HD-Kore"
    # Positivkontrolle: gleiche Wahl noch einmal stellt nichts um
    n = tts.updates
    deltavoice.apply_pick("Kore", voices, tts, tts.voice, solo=True)
    assert tts.updates == n


def test_worker_routes_topic_only_for_humans():
    src = (Path(__file__).resolve().parents[1] / "worker.py").read_text(encoding="utf-8")
    assert "packet.topic == deltavoice.TOPIC_VOICE" in src and "deltavoice.apply_pick(" in src
    i = src.index("def _on_voice_packet")
    body = src[i:src.index("@ctx.room.on(\"data_received\")", i)]
    # Live (Gemini Realtime, rt) hat eigene Auswahl, nur Menschen; Live mit v5-Kette wie Normal
    assert "if rt or voices is None" in body and "_is_h(" in body
    assert deltavoice.TOPIC_VOICE == "delta.voice"


# ----- Konto ---------------------------------------------------------------------------
def test_account_get_put():
    c = TestClient(app)
    assert c.get("/api/me/voice").status_code == 401
    assert c.put("/api/me/voice", json={"voice": "Leda"}).status_code == 401
    _a, wa = make_account("v@example.com")
    h = {"X-Wallet-Token": wa}
    assert c.get("/api/me/voice", headers=h).json() == {"voice": ""}
    assert c.put("/api/me/voice", headers=h, json={"voice": "leda"}).json() == {"voice": "Leda"}
    assert c.get("/api/me/voice", headers=h).json() == {"voice": "Leda"}
    assert c.put("/api/me/voice", headers=h, json={"voice": "Fenrir"}).status_code == 422   # gesperrt
    assert c.put("/api/me/voice", headers=h, json={"voice": "Nope"}).status_code == 422
    assert c.get("/api/me/voice", headers=h).json() == {"voice": "Leda"}                    # unverändert
    # Positivkontrolle: Standard löscht, anderes Konto sieht nichts
    assert c.put("/api/me/voice", headers=h, json={"voice": "Charon"}).json() == {"voice": ""}
    assert c.get("/api/me/voice", headers=h).json() == {"voice": ""}
    _b, wb = make_account("w@example.com")
    c.put("/api/me/voice", headers=h, json={"voice": "Orus"})
    assert c.get("/api/me/voice", headers={"X-Wallet-Token": wb}).json() == {"voice": ""}


# ----- Hörproben -----------------------------------------------------------------------
def test_preview_clip_for_every_choice_and_language():
    missing = [f"{lg}/{v}.mp3" for lg in ("de", "en") for v in deltavoice.choices()
               if not (WEB / "audio" / "voices" / lg / f"{v}.mp3").is_file()
               or (WEB / "audio" / "voices" / lg / f"{v}.mp3").stat().st_size < 1000]
    assert not missing, missing
    # Positivkontrolle: gesperrte haben keinen Clip (nicht in der Auswahl)
    assert not any((WEB / "audio" / "voices" / "de" / f"{b}.mp3").exists() for b in BLOCKED_VOICES)


def test_page_preview_is_local_only():
    html = (WEB / "voice.html").read_text(encoding="utf-8")
    i = html.index("function vhSvPreview(")
    body = html[i:html.index("function vhSvRender(", i)]
    assert "new Audio('/audio/voices/'" in body
    assert "publishData" not in body and "publishTrack" not in body   # nie in den Call
    assert "topic: 'delta.voice'" in html
