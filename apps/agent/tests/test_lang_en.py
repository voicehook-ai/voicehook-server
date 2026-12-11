"""Call-Sprache Englisch im Normal-Modus (Produktentscheidung 09.10.2026, lang.py).

1. Deutsch bleibt byte-gleich: Hash-Schnappschuss aller festen Sätze und Prompts, erzeugt
   auf main 418a060 (vor der Änderung). Jede Abweichung im deutschen Text ist ein Fehler.
2. Englisch: Raum-Metadaten -> Worker-Sprache, STT/TTS, Prompts, feste Sätze, Erkennung.
3. Gegenprobe: in englischen Texten steht kein deutsches Wort aus dem Kern.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime

import pytest

from agent import (
    activity,
    alive,
    board,
    bridge,
    clock,
    core,
    guide,
    history,
    lang,
    opvoice,
    relay,
    stalestand,
    statustakt,
    userstop,
    voice,
)
from agent import participants as pp
from agent import server as srv
from agent import worker as w

B = {"doing": "baut den Login", "open": ["Tests"], "done": ["Setup"],
     "faq": [{"q": "Wann fertig", "a": "heute"}]}
P = [("i1", "Inhaber", "Mensch"), ("i2", "Claude · opus", "Agent"),
     ("i3", "ein Mensch ohne Namen", "Mensch")]


def _texts() -> dict[str, str]:
    st, ss = statustakt, stalestand
    return {
        "core_normal_none": core.core_normal(None),
        "core_normal_claude_user": core.core_normal("Claude", "Inhaber"),
        "core_live": core.core_live("Claude"), "compose": core.compose("K", "R", "S"),
        "persona_block": core.persona_block("Fakt.", "Claude"),
        "wait_line": core.wait_line(None) + core.wait_line("Claude"),
        "turn_wait": repr(core.turn_wait_line("hallo", ["Claude", "Hermes"], None)),
        "guide": guide.VOICEHOOK_GUIDE, "refs": repr(guide.agent_refs(None)),
        "handoff": guide.handoff_rule(None) + guide.handoff_rule("Claude"),
        "default_persona": relay.DEFAULT_PERSONA, "operator_persona": relay.operator_persona("Claude"),
        "agent_role": relay.agent_role(None), "stale_note": relay.board_stale_note("Claude", 4),
        "stop_ack": relay.STOP_ACK, "low": relay.LOW_BALANCE_ANNOUNCEMENT,
        "takt_q": st.question("Claude"), "takt_confirm": repr(st.CONFIRM),
        "takt_say": st.say_instruction("doing", "baut X", "Claude") + st.say_instruction("activity", "x", None),
        "stale_s": ss.stale_sentence("Claude", 1, "Claude baut") + ss.stale_sentence(None, 3),
        "stale_i": ss.stale_instruction("Claude", 4, "edit file"),
        "unreach": alive.unreachable_sentence(None) + alive.unreachable_block("Claude"),
        "board": board.board_block(B, "Claude") + str(board.status_sentence(B, "Claude")),
        "activity": activity.activity_block(["a", "b"], "Claude"),
        "people": pp.participants_block(P) + pp.participants_block([]) + pp.join_event("Claude", "Agent")
        + pp.leave_event("Inhaber", "Mensch"),
        "clock": clock.now_block(datetime(2026, 10, 9, 12, 0, tzinfo=UTC)), "summary": history.SUMMARY_PROMPT,
        "announce": w.MAX_CALL_ANNOUNCEMENT + w.LIVE_BUDGET_ANNOUNCEMENT + w.WALLET_EMPTY_ANNOUNCEMENT
        + w.FREE_LIMIT_ANNOUNCEMENT,
        "idle": bridge.DEFAULT_IDLE_SAY,
    }


# sha256[:16] je Text, erzeugt auf main 418a060 (vor lang.py)
# Kern-Hashes (core_*, *_persona) neu am 10.10.2026: "Nenn dich nur Delta." im Kern (Inhaber).
# core_normal_*, *_persona neu am 18.10.2026: Regel 9 (vh.visual-Marken, visual.PROMPT_RULE), Inhaber "angehen".
# core_normal_*, *_persona neu am 06.11.2026: Weitergabe-Regel nennt send_transcript (Verlauf an Agenten, Inhaber).
# core_*, *_persona neu am 10.11.2026: ORDINAL_RULE (Inhaber "viertens schreiben"), Zahlen-Regel nur noch einmal.
DE_SNAPSHOT_MAIN = {
    "core_normal_none": "ec03136082df1826",  # 05.11.: Anrede neutral (anrede.py raus); 05.11.: Weitergabe-Regel vorn (Inhaber, test_delta_weitergeben.py); 27.10.: Regel 2 ohne Gesprächsfragen (Telefon-Bein); 23.10.: kein Bruchstück-Echo (ember-vivid-spark); 23.10.: Regel 2/3 ask_agent, nie raten (deltaroute.py); 20.10.: Systemprompt nie vorlesen (test_prompt_leak.py)
    "core_normal_claude_user": "e419a0a11febd064",  # 05.11.: Anrede neutral (anrede.py raus); 05.11.: Weitergabe-Regel vorn (Inhaber, test_delta_weitergeben.py); 27.10.: Regel 2 ohne Gesprächsfragen (Telefon-Bein); 23.10.: kein Bruchstück-Echo (ember-vivid-spark); 23.10.: Regel 2/3 ask_agent, nie raten (deltaroute.py); 20.10.: Systemprompt nie vorlesen (test_prompt_leak.py)
    "core_live": "149829c404250677",  # 10.11.: Bestätigung natürlich, nie steifes Verstanden (Inhaber, #940); 05.11.: Anrede neutral (anrede.py raus); 27.10.: Regel 2 ohne Gesprächsfragen (Telefon-Bein); 23.10.: kein Bruchstück-Echo (ember-vivid-spark); 22.10.: Zahlen-Regel (P1); 21.10.: nur echte Aufträge bestätigen, nie Echo (turnack.py)
    "compose": "8bb768f176e55f9e",
    "persona_block": "8e69789b39c72308",
    "wait_line": "26a12b062fc76e3b",
    "turn_wait": "ad02dc85e92ce5d9",
    "guide": "d44363bc3e39de11",  # 07.12.: "Was voicehook ist" beginnt mit der Leitstelle (Produktentscheidung 27.11.); 24.10.: Knopf "In 30 s mit deinem Agenten sprechen" (landing_funnel_ui.py); 19.10.: nie ablehnen, Bitte an den Agenten (test_delta_never_refuses.py)
    "refs": "5c71a64777d0dac9",
    "handoff": "a6f2ecef10204a31",
    "default_persona": "00f697087cb210f0",  # 07.12.: Leitfaden mit Leitstellen-Satz; 05.11.: Anrede neutral (anrede.py raus); 05.11.: Weitergabe-Regel vorn (Inhaber, test_delta_weitergeben.py); 27.10.: Regel 2 ohne Gesprächsfragen (Telefon-Bein); 23.10.: kein Bruchstück-Echo; 24.10.: Knopfname im Guide; 23.10.: Regel 2/3 ask_agent, nie raten (deltaroute.py); 20.10.: Systemprompt nie vorlesen (test_prompt_leak.py)
    "operator_persona": "c93c8669c23657f3",  # 05.11.: Anrede neutral (anrede.py raus); 05.11.: Weitergabe-Regel vorn (Inhaber, test_delta_weitergeben.py); 27.10.: Regel 2 ohne Gesprächsfragen (Telefon-Bein); 23.10.: kein Bruchstück-Echo; 23.10.: Regel 2/3 ask_agent, nie raten (deltaroute.py); 20.10.: Systemprompt nie vorlesen (test_prompt_leak.py)
    "agent_role": "246480bfb3f464e6",
    "stale_note": "cb45a87dd5503fc1",
    "stop_ack": "dae124448d15e8fa",
    "low": "dccabb51cd39ccde",
    "takt_q": "61115a59e2cebf5c",
    "takt_confirm": "f8fb5cf8c573b1e8",
    "takt_say": "c9c0be0737eeed52",  # 19.10. abends: in Worten des Nutzers, keine internen Schritte (statustakt.USER_TERMS)
    "stale_s": "52115f5a59e881f8",
    "stale_i": "089c4f4b0e5de538",
    "unreach": "db57772ae477af78",
    "board": "288fee840a6ae9b0",  # 18.10.: Regel "nur erledigt ist fertig" (test_grounding_done.py)
    "activity": "daa676d8ec3259cf",
    "people": "b525c5880396dd7f",  # 05.11.: Anrede neutral (anrede.py raus); 27.10.: Regel 2 ohne Gesprächsfragen / Kanal in der Teilnehmerliste (Telefon-Bein);
    "clock": "34234516fcfed660",  # 20.10.: Zeitzeile nur Wissen, nie vorlesen (test_prompt_leak.py)
    "summary": "2b1e2260f7a1ac77",   # 23.10. Auto-Compact: strukturiert (Entscheidungen, Offen, Fakten, Zuständig)
    "announce": "f5198938136d33ea",
    "idle": "7960fd9635ad53e0"
}


def _h(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()[:16]


# ----- 1 Deutsch unverändert -------------------------------------------------------------
def test_deutsch_ist_byte_gleich_wie_main():
    got = {k: _h(v) for k, v in _texts().items()}
    assert got == DE_SNAPSHOT_MAIN


def test_deutsch_auch_ueber_die_neuen_funktionen():
    assert relay.default_persona() is relay.DEFAULT_PERSONA
    assert relay.stop_ack() == relay.STOP_ACK
    assert relay.low_balance_announcement() == relay.LOW_BALANCE_ANNOUNCEMENT
    assert statustakt.confirm("aus") == statustakt.CONFIRM["aus"]
    assert guide.voicehook_guide() == guide.VOICEHOOK_GUIDE
    assert w.announcement(w.WALLET_EMPTY_ANNOUNCEMENT) == w.WALLET_EMPTY_ANNOUNCEMENT
    assert voice.session_voice() == "de-DE-Chirp3-HD-Charon"


def test_gegenprobe_snapshot_erkennt_aenderung():
    """Positivkontrolle: der Schnappschuss schlägt an, sobald Englisch aktiv ist."""
    lang.set_current("en")
    got = {k: _h(v) for k, v in _texts().items()}
    assert got["core_normal_none"] != DE_SNAPSHOT_MAIN["core_normal_none"]
    assert got["takt_q"] != DE_SNAPSHOT_MAIN["takt_q"]


# ----- 2 Plumbing --------------------------------------------------------------------------
@pytest.mark.parametrize("raw,want", [("en", "en"), ("en-US", "en"), ("EN_gb", "en"), ("de-AT", "de"),
                                      ("fr", None), ("", None), (None, None), (3, None)])
def test_normalize(raw, want):
    assert lang.normalize(raw) == want


def test_raum_metadaten_roundtrip():
    assert lang.room_metadata("en") == '{"vh.lang":"en"}'
    assert lang.room_metadata("de") == "" and lang.room_metadata("xx") == ""
    assert lang.from_room_metadata('{"vh.lang":"en"}') == "en"
    for bad in ("", "{", "[]", '{"vh.lang":"fr"}', None):
        assert lang.from_room_metadata(bad) == "de"


class _Room:
    def __init__(self, metadata: str = "") -> None:
        self.metadata = metadata


def test_worker_liest_sprache_aus_raum():
    assert w.room_lang(_Room('{"vh.lang":"en"}')) == "en"
    assert w.room_lang(_Room("")) == "de"
    assert w.room_lang(object()) == "de"


def test_create_room_body_traegt_sprache_nur_bei_englisch():
    srv._ROOM_LANG.clear()
    assert srv._create_room_body("r-de") == {"name": "r-de", "departureTimeout": srv._departure_timeout_s()}
    srv._set_room_lang("r-de", "de")
    assert srv._create_room_body("r-de") == {"name": "r-de", "departureTimeout": srv._departure_timeout_s()}
    srv._set_room_lang("r-en", "en-US")
    assert srv._create_room_body("r-en") == {"name": "r-en", "departureTimeout": srv._departure_timeout_s(), "metadata": '{"vh.lang":"en"}'}
    srv._ROOM_LANG.clear()


@pytest.fixture
def client(monkeypatch):
    from fastapi.testclient import TestClient

    monkeypatch.setenv("INVITE_SECRET", "test-secret-do-not-use")
    monkeypatch.setenv("LIVEKIT_API_KEY", "API_TEST")
    monkeypatch.setenv("LIVEKIT_API_SECRET", "secret_test_value")
    monkeypatch.setattr(srv, "_ensure_agent_dispatched", lambda *a, **k: None)
    created: list[dict] = []
    monkeypatch.setattr(srv, "_ensure_room", lambda room: created.append(srv._create_room_body(room)))
    srv._ROOM_LANG.clear()
    with TestClient(srv.app) as c:
        c.created = created
        yield c
    srv._ROOM_LANG.clear()


@pytest.mark.parametrize("path", ["/api/host-call", "/api/invite-room"])
def test_host_call_und_invite_room_legen_englischen_raum_an(client, path):
    r = client.post(path, json={"identity": "host-1", "lang": "en"}, headers={"x-forwarded-for": "10.9.0.1"})
    assert r.status_code == 200, r.text
    assert client.created[-1] == {"name": r.json()["room"], "departureTimeout": srv._departure_timeout_s(), "metadata": '{"vh.lang":"en"}'}


@pytest.mark.parametrize("body", [{}, {"lang": "de"}, {"lang": "klingon"}])
def test_ohne_englisch_raum_wie_bisher(client, body):
    r = client.post("/api/host-call", json={"identity": "host-1", **body}, headers={"x-forwarded-for": "10.9.0.2"})
    assert r.status_code == 200, r.text
    assert client.created[-1] == {"name": r.json()["room"], "departureTimeout": srv._departure_timeout_s()}


# ----- STT / TTS / Stimmen -----------------------------------------------------------------
def test_stt_und_tts_englisch():
    lang.set_current("en")
    assert voice.build_stt()._opts.language == "en"
    tts = voice.build_tts()
    assert tts._opts.voice.name == "en-US-Chirp3-HD-Charon"  # Delta bleibt männlich (Charon)
    assert tts._opts.voice.language_code == "en-US"


def test_stt_env_override_gilt_nur_fuer_deutsch(monkeypatch):
    monkeypatch.setenv("VOICEHOOK_LANGUAGE", "de")
    lang.set_current("en")
    assert voice.build_stt()._opts.language == "en"


def test_operator_stimmen_englisch_gleiche_rangfolge_und_sperrliste():
    lang.set_current("en")
    assert opvoice.delta_voice() == "en-US-Chirp3-HD-Charon"
    v = opvoice.OperatorVoices(tts_factory=lambda v: object(), warm=False)
    assert [v.assign(f"op{i}") for i in range(3)] == [
        "en-US-Chirp3-HD-Leda", "en-US-Chirp3-HD-Zephyr", "en-US-Chirp3-HD-Orus"]
    assert opvoice.normalize_voice("puck") == "en-US-Chirp3-HD-Puck"
    assert opvoice.normalize_voice("de-DE-Chirp3-HD-Puck") is None  # andere Sprache: ungültig
    many = opvoice.OperatorVoices(tts_factory=lambda v: object(), warm=False)
    got = {many.assign(f"x{i}") for i in range(40)}
    assert not any(b in g for g in got for b in opvoice.BLOCKED_VOICES)
    assert "en-US-Chirp3-HD-Charon" not in got


def test_tts_voice_for_nur_chirp3():
    assert lang.tts_voice_for("de-DE-Chirp3-HD-Kore", "en") == "en-US-Chirp3-HD-Kore"
    assert lang.tts_voice_for("de-DE-Wavenet-B", "en") == "de-DE-Wavenet-B"
    assert lang.tts_voice_for("en-US-Chirp3-HD-Kore", "de") == "en-US-Chirp3-HD-Kore"


# ----- Englische Texte -----------------------------------------------------------------------
_GERMAN = re.compile(r"[äöüß]|\b(?:und|nicht|der|die|das|Nutzer|gerade|Moment,|Wartesatz|ich|du)\b")


def _en_texts() -> dict[str, str]:
    lang.set_current("en")
    t = _texts()
    for k in ("guide", "default_persona", "stop_ack", "low", "takt_confirm", "summary", "announce", "idle"):
        t.pop(k)  # Konstanten bleiben deutsch, die Laufzeit-Funktionen liefern Englisch
    t.update({
        "guide_en": guide.voicehook_guide(), "default_persona_en": relay.default_persona(),
        "stop_ack_en": relay.stop_ack(), "low_en": relay.low_balance_announcement(),
        "confirm_en": " ".join(statustakt.confirm(m) for m in statustakt.MODES),
        "announce_en": " ".join(w.announcement(a) for a in w.ANNOUNCEMENTS_EN),
        "summary_en": history.SUMMARY_PROMPT_EN, "idle_en": bridge.DEFAULT_IDLE_SAY_EN,
        "wait_hint": relay.with_wait_hint([], "One moment, Claude is checking.")[0].text_content,
        "neutral": core.neutral_wait_line(),
    })
    return t


def test_englische_texte_ohne_deutsch():
    for key, text in _en_texts().items():
        clean = text.replace("Fakt.", "").replace("baut den Login", "").replace("Wann fertig", "")
        clean = clean.replace("heute", "").replace("baut X", "").replace("Claude baut", "")
        clean = clean.replace("ein Mensch ohne Namen", "")
        assert not _GERMAN.search(clean), (key, _GERMAN.search(clean), text[:200])


def test_englischer_kern_und_werksrolle():
    lang.set_current("en")
    k = core.core_normal("Claude", "Inhaber")
    assert k.startswith("You are Delta, the voice in this call. The user's name is Inhaber.")
    assert "One moment, Claude is checking." in k and "[Claude]" in k
    assert relay.default_persona().endswith(core.CORE_ANCHOR_EN)
    assert "Talk to your agent in 30 s" in relay.default_persona()
    assert guide.agent_refs(None)["nom"] == "your agent"
    assert core.wait_line(None) == "One moment, your agent is checking."


def test_englische_feste_saetze():
    lang.set_current("en")
    assert statustakt.question("Claude") == (
        "How often should I tell you what Claude is doing in the background: every 15 seconds, every minute, "
        "every five minutes, only when something happens, or not at all?")
    assert statustakt.confirm("minute") == "Alright, from now on a short update every minute."
    assert stalestand.stale_sentence("Claude", 4, "Claude is building the login") == (
        "Claude has not reported a status for 4 minutes, the last update was: Claude is building the login.")
    assert alive.unreachable_sentence("Claude") == "Claude is not reachable right now."
    assert w.announcement(w.FREE_LIMIT_ANNOUNCEMENT).startswith("Your free usage for today")
    assert clock.now_block(datetime(2026, 10, 9, 12, 0, tzinfo=UTC)) == (
        "Current date and time (Europe/Berlin): Friday, October 9, 2026, 14:00." + clock.NOW_NOTE_EN)
    assert "(human in the browser)" in pp.participants_block(P) and "a person without a name" in pp.participants_block(P)


# ----- Erkennung (Code, kein LLM) ------------------------------------------------------------
@pytest.mark.parametrize("text,mode", [
    ("every minute", "minute"), ("Every five minutes please", "5min"), ("every 5 minutes", "5min"),
    ("only when something happens", "ereignis"), ("whenever something changes", "ereignis"),
    ("updates off", "aus"), ("turn off the updates", "aus"), ("no updates", "aus"),
    ("In five minutes I'll be back", None), ("I have every reason to be happy", None),
])
def test_takt_erkennung_englisch(text, mode):
    assert statustakt.parse_takt(text) == mode


@pytest.mark.parametrize("text,mode", [("not at all", "aus"), ("off", "aus"), ("never", "aus"), ("five", "5min")])
def test_takt_knappe_antwort_englisch(text, mode):
    assert statustakt.parse_takt(text, answer=True) == mode


@pytest.mark.parametrize("text,want", [
    ("done", "short"), ("stop", "short"), ("that's enough", "short"), ("never mind", "short"),
    ("okay thanks", "short"), ("that will do", "short"),
    ("Is it done?", None), ("We have enough time for this", None), ("don't stop", None),
])
def test_stopp_englisch(text, want):
    assert userstop.stop_intent(text) == want


@pytest.mark.parametrize("text,want", [
    ("what is Claude doing", True), ("what's it working on right now", True),
    ("how far along is it", True), ("any update?", True), ("give me the status", True),
    ("please update the readme", False), ("what is the weather like", False),
])
def test_statusfrage_englisch(text, want):
    assert board.is_status_question(text) is want


@pytest.mark.parametrize("line,want", [
    ("One moment, Claude is checking.", True), ("Just a second.", True), ("Hold on.", True),
    ("One moment, let me check.", True), ("Second, the build is green.", False),
    ("Claude finished the login an hour ago.", False),
])
def test_wartesatz_englisch(line, want):
    assert core.is_wait_line(line) is want


def test_dedupe_stopwoerter_englisch():
    lang.set_current("en")
    assert relay._stems("this would have been there") == set()
    assert relay._stems("deploy finished successfully") == {"deplo", "finis", "succe"}


def test_bridge_raumsprache():
    assert bridge.room_lang(_Room('{"vh.lang":"en"}')) == "en"
    assert bridge.room_lang(_Room()) == "de"


def test_metadaten_sind_json():
    json.loads(lang.room_metadata("en"))


# ----- Worker-Job: Sprache aus dem Raum vor dem Bau der Session ---------------------------
def test_worker_job_englischer_raum(monkeypatch):
    from . import test_worker as tw

    seen: dict = {}
    orig = w.RelayAgent

    class _Cap(orig):
        def __init__(self, *a, **k):
            seen.setdefault("instructions", k.get("instructions"))
            super().__init__(*a, **k)

    monkeypatch.setattr(w, "RelayAgent", _Cap)
    monkeypatch.setattr(tw._Emitter, "metadata", '{"vh.lang":"en"}', raising=False)
    tw._run_entrypoint_with_metrics(monkeypatch, live_mode=False, metrics=[])
    assert lang.current() == "en"
    assert seen["instructions"] == relay.default_persona()
    assert seen["instructions"].startswith("You are Delta")


def test_worker_job_deutscher_raum_bleibt_deutsch_live_folgt_dem_raum(monkeypatch):
    """10.10.: Live sprach im EN-Raum fest Deutsch (worker setzte DE, Kern beim Import)."""
    from . import test_worker as tw

    tw._run_entrypoint_with_metrics(monkeypatch, live_mode=False, metrics=[])
    assert lang.current() == "de"
    tw._run_entrypoint_with_metrics(monkeypatch, live_mode=True, metrics=[])
    assert lang.current() == "de"
    seen: dict = {}
    orig = w.RelayAgent

    class _Cap(orig):
        def __init__(self, *a, **k):
            seen.setdefault("instructions", k.get("instructions"))
            super().__init__(*a, **k)

    monkeypatch.setattr(w, "RelayAgent", _Cap)
    monkeypatch.setattr(tw._Emitter, "metadata", '{"vh.lang":"en"}', raising=False)
    tw._run_entrypoint_with_metrics(monkeypatch, live_mode=True, metrics=[])
    assert lang.current() == "en"
    assert seen["instructions"].startswith("You are Delta") and "Deutsch" not in seen["instructions"][:200]


def test_live_turns_folgen_der_call_sprache():
    from agent import live

    lang.set_current("de")
    de = [live.live_base_instructions(), live.live_agent_joined_user("Claude"), live.live_agent_left_user(),
          live.live_say_user_input("Hallo"), live.live_say_user_input("wörtlich: Hallo"),
          live.live_say_retry_user_input("Hallo"), live.live_say_context_user("Hallo"),
          live.live_say_rest_user_input("Hallo Welt", "Hallo"), live.live_persona_user("Wissen"),
          live.live_status_user(None), live.live_activity_user(None)]
    assert de[2] == live.LIVE_AGENT_LEFT_USER and de[3] == live.LIVE_SAY_USER.format(text="Hallo")
    assert de[0].startswith("Du bist Delta")
    lang.set_current("en")
    en = [live.live_base_instructions(), live.live_agent_joined_user("Claude"), live.live_agent_left_user(),
          live.live_say_user_input("Hello"), live.live_say_user_input("verbatim: Hello"),
          live.live_say_retry_user_input("Hello"), live.live_say_context_user("Hello"),
          live.live_say_rest_user_input("Hello world", "Hello"), live.live_persona_user("Knowledge"),
          live.live_status_user(None), live.live_activity_user(None)]
    assert en[0].startswith("You are Delta")
    assert en[4] == live.LIVE_SAY_VERBATIM_USER_EN.format(text="Hello")  # EN-Präfix erkannt, entfernt
    assert live.live_say_user_input("word for word: Hi") == live.LIVE_SAY_VERBATIM_USER_EN.format(text="Hi")
    assert live.live_say_user_input('he said "hi"') == live.LIVE_SAY_VERBATIM_USER_EN.format(text='he said "hi"')
    for t in en:  # keine deutschen Steuerwörter in EN-Turns
        assert not any(wd in t for wd in ("Sprich", "Nicht vorlesen", "Werksrolle", "wörtlich", "Aussage:")), t
    assert live.is_no_speech("<no speech detected>") and not live.is_no_speech("no")


def test_live_room_traegt_call_sprache(client):
    """/api/live-room setzt die Call-Sprache wie host-call (vorher fehlte _set_room_lang)."""
    r = client.post("/api/live-room", json={"identity": "h", "lang": "en"}, headers={"x-forwarded-for": "10.9.0.9"})
    assert r.status_code == 200, r.text
    assert json.loads(client.created[-1]["metadata"])["vh.lang"] == "en"


def test_invite_url_traegt_lang_nur_bei_englisch(client):
    r = client.post("/api/host-call", json={"identity": "h", "lang": "en"}, headers={"x-forwarded-for": "10.9.0.3"})
    assert r.json()["invite_url"].endswith("&lang=en")
    r = client.post("/api/invite-room", json={"identity": "h"}, headers={"x-forwarded-for": "10.9.0.4"})
    assert "lang=" not in r.json()["invite_url"]


def test_stt_ohne_deepgram_modellverbesserung():
    """Datenschutz (privacy.html §14): Audio nie für Deepgrams Modellverbesserung (mip_opt_out)."""
    assert voice.build_stt()._opts.mip_opt_out is True
