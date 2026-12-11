"""Call-Sprache im laufenden Call umschalten (langswitch.py, Bug 17.10.2026 orbit-solid-quartz-J4PQ).

Symptom: Raum startete Englisch, Inhaber stellte im Call auf Deutsch um, Delta sagte "call
language switched to German", aber STT hörte weiter Englisch, Bridge-Agenten bekamen weiter
"Speak English in this call" und ein Rejoin blieb Englisch. Ursache: es gab keinen
Umschaltpfad (lang.py "ein laufender Call schaltet nie um", Worker las vh.lang einmal), und
ein Rejoin schrieb per CreateRoom die Anlage-Sprache zurück (LiveKit roomallocator.go
übernimmt req.Metadata auch für bestehende Räume).

Abgedeckt: Erkennung, Metadaten-Merge, LangSwitch (einmal je Wechsel, letzter Stand),
Worker-Ende-zu-Ende (Paket + Sprachbefehl -> STT/TTS/Prompt/Bestätigung/Kontext), Bridge
next type context (Raum-Metadaten erst nach dem Connect, wie im echten SDK), Rejoin.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from agent import bridge, context, langswitch
from agent import lang as call_lang
from agent.langswitch import LangSwitch, confirm_sentence, merge_metadata, parse_lang

from .test_bridge import FakePart, FakeRoom, _env, live_server  # noqa: F401
from .test_operators_said_e2e import Worker, _rest_join, _sess

# ----- Erkennung ------------------------------------------------------------------------


@pytest.mark.parametrize("text,lang", [
    ("Sprich Deutsch", "de"),
    ("Sprich bitte wieder Deutsch", "de"),
    ("stell auf Englisch um", "en"),
    ("Switch to German", "de"),
    ("speak english please", "en"),
    ("Let's talk in English", "en"),
    ("change the language to german", "de"),
    # Review 17.10.: höfliche Bitten (Deepgram setzt "?"), "lass uns", "mach weiter"
    ("Kannst du bitte Englisch sprechen?", "en"),
    ("Can you speak English, please?", "en"),
    ("Could we switch to German?", "de"),
    ("Können wir bitte auf Deutsch umstellen?", "de"),
    ("Lass uns Englisch sprechen.", "en"),
    ("Okay, gut, sprich Deutsch.", "de"),
    ("Let's continue in German", "de"),
    ("mach auf Deutsch weiter", "de"),
    # keine Befehle
    ("Sprichst du Deutsch?", None),
    ("Auf Englisch bitte", None),                 # Antwort auf eine Rückfrage des Agenten
    ("in english please", None),
    ("Kannst du die Mail auf Englisch schreiben?", None),
    ("Can you translate this to German?", None),
    ("Kannst du Deutsch?", None),
    ("Wie heißt das auf Englisch?", None),
    ("Englisch ist schwer", None),
    ("Deutsch", None),
    ("I want to learn German", None),
    ("Sprich Deutsch oder Englisch", None),       # zwei Sprachen: nicht raten
    ("Schreib die Mail auf Englisch und schick sie an Max", None),   # Auftrag, kein Umschalten
    ("", None),
    (None, None),
])
def test_parse_lang(text, lang):
    assert parse_lang(text) == lang


def test_confirm_sentence_in_new_language():
    assert confirm_sentence("de") == "Okay, ab jetzt sprechen wir Deutsch."
    assert confirm_sentence("en") == "Okay, from now on we speak English."


def test_merge_metadata_keeps_other_keys_and_writes_german_explicitly():
    assert json.loads(merge_metadata('{"vh.lang":"en","vh.ac":1}', "de")) == {"vh.lang": "de", "vh.ac": 1}
    assert json.loads(merge_metadata("", "en")) == {"vh.lang": "en"}
    assert json.loads(merge_metadata("kaputt", "de")) == {"vh.lang": "de"}
    # Positivkontrolle: Deutsch steht ausdrücklich drin, from_room_metadata liest es
    assert call_lang.from_room_metadata(merge_metadata('{"vh.lang":"en"}', "de")) == "de"


# ----- LangSwitch -----------------------------------------------------------------------

class _Room:
    def __init__(self, metadata: str = "") -> None:
        self.metadata = metadata
        self.handlers: dict[str, list] = {}

    def on(self, ev, cb=None):
        self.handlers.setdefault(ev, []).append(cb)
        return cb

    def emit(self, ev, *args):
        for cb in self.handlers.get(ev, []):
            cb(*args)


def _switch(room: _Room, *, fail: bool = False):
    applied: list[str] = []
    written: list[str] = []

    async def write(meta: str) -> None:
        if fail:
            raise RuntimeError("twirp 401")
        written.append(meta)
        old, room.metadata = room.metadata, meta
        room.emit("room_metadata_changed", old, meta)

    async def apply(lang: str) -> None:
        applied.append(lang)

    ls = LangSwitch(room, write=write, apply=apply)
    room.on("room_metadata_changed", ls.on_metadata)
    return ls, applied, written


def test_switch_writes_metadata_and_applies_once():
    room = _Room('{"vh.lang":"en","vh.ac":1}')

    async def go():
        ls, applied, written = _switch(room)
        assert ls.applied == "en"
        assert await ls.request("de", "ui") is True
        await asyncio.sleep(0.01)  # Ereignis-Task
        assert await ls.request("de", "ui") is True  # gleiche Sprache: nichts mehr
        await asyncio.sleep(0.01)
        return ls, applied, written

    ls, applied, written = asyncio.run(go())
    assert written == ['{"vh.lang":"de","vh.ac":1}']
    assert applied == ["de"]
    assert ls.applied == "de"


def test_switch_failure_reports_false_and_applies_nothing():
    room = _Room('{"vh.lang":"en"}')

    async def go():
        ls, applied, _w = _switch(room, fail=True)
        return await ls.request("de", "ui"), applied

    ok, applied = asyncio.run(go())
    assert ok is False and applied == []
    assert call_lang.from_room_metadata(room.metadata) == "en"


def test_switch_follows_metadata_changed_by_someone_else_latest_wins():
    room = _Room('{"vh.lang":"en"}')

    async def go():
        _ls, applied, _w = _switch(room)
        for lang in ("de", "en", "de"):   # drei schnelle Wechsel, z. B. zweiter Worker/Browser
            old, room.metadata = room.metadata, json.dumps({"vh.lang": lang})
            room.emit("room_metadata_changed", old, room.metadata)
        await asyncio.sleep(0.05)
        return applied

    applied = asyncio.run(go())
    assert applied[-1] == "de"
    assert all(a != b for a, b in zip(applied, applied[1:], strict=False))  # nie zweimal dasselbe


def test_invalid_language_is_rejected():
    room = _Room("")

    async def go():
        ls, applied, written = _switch(room)
        return await ls.request("fr", "ui"), applied, written

    assert asyncio.run(go()) == (False, [], [])


# ----- Stimme / Operator-Stimmen ----------------------------------------------------------

def test_switch_voice_sets_stt_language_and_full_tts_voice(monkeypatch):
    from agent import voice

    monkeypatch.delenv("VOICEHOOK_TTS_VOICE", raising=False)
    monkeypatch.delenv("VOICEHOOK_LANGUAGE", raising=False)
    stt, tts = MagicMock(), MagicMock()
    call_lang.set_current("en")
    voice.switch_voice(stt, tts, "en")
    stt.update_options.assert_called_with(language="en")
    tts.update_options.assert_called_with(voice_name="en-US-Chirp3-HD-Charon", language="en-US")
    call_lang.set_current("de")
    voice.switch_voice(stt, tts, "de")
    stt.update_options.assert_called_with(language="de")
    tts.update_options.assert_called_with(voice_name="de-DE-Chirp3-HD-Charon", language="de-DE")


def test_operator_voices_keep_their_speaker_in_the_new_language():
    from agent.opvoice import OperatorVoices

    built: list[str] = []
    v = OperatorVoices(tts_factory=lambda name: built.append(name) or object(), warm=False,
                       delta="de-DE-Chirp3-HD-Charon")
    v.assign("op-1", "Leda")
    assert v.voice_for("op-1") == "de-DE-Chirp3-HD-Leda"
    v.relang("en-US-Chirp3-HD-Charon")
    assert v.voice_for("op-1") == "en-US-Chirp3-HD-Leda"
    assert "en-US-Chirp3-HD-Leda" in built
    # Wunsch aus vh.voice bleibt de-DE (HTTP-Prozess): die neue Stimme bleibt trotzdem
    v.sync({"op-1": "de-DE-Chirp3-HD-Leda"})
    assert v.voice_for("op-1") == "en-US-Chirp3-HD-Leda"


# ----- Kontext ohne Join-Pflichten ------------------------------------------------------

def test_context_block_for_switch_has_no_first_actions():
    b = context.block(lang="de", mode="normal", surface="http", switch=True)
    assert b["lang"] == "de" and b["first_actions"] == []
    assert b["instructions"].startswith("Sprich in diesem Call Deutsch.")
    assert "first_actions" not in b["instructions"]
    # Positivkontrolle: der Join-Block hat sie
    j = context.block(lang="de", mode="normal", surface="http")
    assert j["first_actions"] and "first_actions" in j["instructions"]


# ----- Worker Ende zu Ende --------------------------------------------------------------

class _Em:
    def __init__(self):
        self.handlers: dict[str, list] = {}

    def on(self, event, fn=None):
        if fn is None:
            return lambda f: self.on(event, f)
        self.handlers.setdefault(event, []).append(fn)
        return fn

    def emit(self, event, *args):
        for fn in self.handlers.get(event, []):
            fn(*args)


def _worker(monkeypatch, metadata: str):
    """entrypoint mit Fake-Raum (Sprache aus metadata), Mensch + CLI-Operator im Raum."""
    import agent.worker as w
    from agent import freetier

    monkeypatch.delenv("VOICEHOOK_PIPELINE", raising=False)
    monkeypatch.delenv("VOICEHOOK_TTS_VOICE", raising=False)
    monkeypatch.delenv("VOICEHOOK_LANGUAGE", raising=False)
    monkeypatch.setenv("VOICEHOOK_STT_GATE", "0")
    freetier.register_room("r1", "normal", [], exempt=True)
    session = _Em()
    session.start = AsyncMock()
    session.aclose = AsyncMock()
    session.stt, session.tts = MagicMock(), MagicMock()
    session.say = MagicMock()
    monkeypatch.setattr(w, "build_session", lambda **_: session)
    monkeypatch.setattr(w, "warm_tts", lambda *_: None)
    room = _Em()
    room.name = "r1"
    room.metadata = metadata
    human = SimpleNamespace(identity="gast-abc", kind=0, attributes={}, name="Inhaber")
    op = SimpleNamespace(identity="cli-op-1", kind=0, name="opencode",
                         attributes={"vh.role": "agent", "vh.name": "opencode"})
    room.remote_participants = {human.identity: human, op.identity: op}
    room.local_participant = SimpleNamespace(identity="voice-ai", publish_data=AsyncMock())
    writes: list[str] = []

    async def update_room_metadata(req):
        writes.append(req.metadata)
        old, room.metadata = room.metadata, req.metadata
        room.emit("room_metadata_changed", old, req.metadata)

    ctx = SimpleNamespace(connect=AsyncMock(), room=room, job=SimpleNamespace(id="j1"),
                          shutdown=MagicMock(), delete_room=AsyncMock(),
                          api=SimpleNamespace(room=SimpleNamespace(update_room_metadata=update_room_metadata)))
    return w, ctx, session, room, human, op, writes


def _published(room, topic):
    return [(json.loads(c.kwargs["payload"]), c.kwargs.get("destination_identities"))
            for c in room.local_participant.publish_data.call_args_list if c.kwargs.get("topic") == topic]


def test_worker_ui_toggle_switches_stt_tts_prompt_and_context(monkeypatch):
    monkeypatch.setenv("VOICEHOOK_SOLO_DEFAULT", "0")  # Mehr-Agenten-Verhalten (solo.py Opt-out)
    w, ctx, session, room, human, op, writes = _worker(monkeypatch, '{"vh.lang":"en"}')

    async def go():
        await w.entrypoint(ctx)
        agent = session.start.call_args.kwargs["agent"]
        assert call_lang.current() == "en"
        assert "English" in agent.instructions or "english" in agent.instructions.lower()
        room.local_participant.publish_data.reset_mock()
        pkt = SimpleNamespace(topic=langswitch.TOPIC_LANG, participant=human,
                              data=json.dumps({"lang": "de"}).encode())
        room.emit("data_received", pkt)
        for _ in range(20):
            await asyncio.sleep(0.01)
        return agent

    agent = asyncio.run(go())
    assert writes == ['{"vh.lang":"de"}']                       # Raum-Metadaten (Rejoin, Bridge)
    assert call_lang.current() == "de"
    session.stt.update_options.assert_called_with(language="de")
    session.tts.update_options.assert_called_with(voice_name="de-DE-Chirp3-HD-Charon", language="de-DE")
    session.say.assert_called_with("Okay, ab jetzt sprechen wir Deutsch.", allow_interruptions=True)
    assert agent.instructions == agent.instructions and "Deutsch" in agent.instructions
    ctxs = _published(room, "operator.context")
    assert ctxs and ctxs[-1][1] == [op.identity]
    blk = ctxs[-1][0]["context"]
    assert blk["lang"] == "de" and blk["first_actions"] == []   # kein zweiter Gruß
    langs = _published(room, langswitch.TOPIC_LANG)
    assert langs and langs[-1][0]["lang"] == "de" and langs[-1][1] == [human.identity]


def test_worker_ignores_lang_packet_from_operator(monkeypatch):
    w, ctx, session, room, _human, op, writes = _worker(monkeypatch, '{"vh.lang":"en"}')

    async def go():
        await w.entrypoint(ctx)
        room.emit("data_received", SimpleNamespace(topic=langswitch.TOPIC_LANG, participant=op,
                                                   data=b'{"lang":"de"}'))
        for _ in range(10):
            await asyncio.sleep(0.01)

    asyncio.run(go())
    assert writes == [] and call_lang.current() == "en"
    session.stt.update_options.assert_not_called()


def test_worker_voice_command_switches_and_is_not_an_llm_turn(monkeypatch):
    from livekit.agents import StopResponse

    w, ctx, session, room, _human, _op, writes = _worker(monkeypatch, '{"vh.lang":"en"}')

    async def go():
        await w.entrypoint(ctx)
        agent = session.start.call_args.kwargs["agent"]
        msg = SimpleNamespace(text_content="Delta, sprich bitte Deutsch")
        with pytest.raises(StopResponse):
            await agent.on_user_turn_completed(None, msg)
        for _ in range(20):
            await asyncio.sleep(0.01)
        # Positivkontrolle: normaler Satz geht weiter ans LLM (keine StopResponse)
        await agent.on_user_turn_completed(None, SimpleNamespace(text_content="Wie spät ist es"))

    asyncio.run(go())
    assert writes == ['{"vh.lang":"de"}'] and call_lang.current() == "de"
    session.stt.update_options.assert_called_with(language="de")


def test_worker_lang_command_transcript_goes_to_humans_only(monkeypatch):
    w, ctx, session, room, human, op, _writes = _worker(monkeypatch, '{"vh.lang":"en"}')

    async def go():
        await w.entrypoint(ctx)
        room.local_participant.publish_data.reset_mock()
        session.emit("user_input_transcribed", SimpleNamespace(transcript="switch to German", is_final=True,
                                                               item_id="i1"))
        session.emit("user_input_transcribed", SimpleNamespace(transcript="build the page", is_final=True,
                                                               item_id="i2"))
        await asyncio.sleep(0.02)
        session.start.call_args.kwargs["agent"].operator_user_turn()  # livekit-Turn-Ende (#391)
        await asyncio.sleep(0.02)

    asyncio.run(go())
    tr = _published(room, "transcript")
    cmd = [d for p, d in tr if p.get("text") == "switch to German"]
    task = [d for p, d in tr if p.get("text") == "build the page"]
    assert cmd and all(d == [human.identity] for d in cmd)   # Agent bekommt den Befehl nicht
    # Positivkontrolle: der Auftrag geht an den Menschen sofort und an den Agenten am Turn-Ende
    # (#391: Operatoren bekommen den Nutzer-Turn als EINE Nachricht am livekit-Turn-Ende)
    assert [human.identity] in task and [op.identity] in task, task


def test_worker_live_voice_command_switches_metadata_without_fixed_sentence(monkeypatch):
    w, ctx, session, room, human, op, writes = _worker(monkeypatch, '{"vh.lang":"de"}')
    monkeypatch.setenv("VOICEHOOK_PIPELINE", "live")

    async def go():
        await w.entrypoint(ctx)
        agent = session.start.call_args.kwargs["agent"]
        room.local_participant.publish_data.reset_mock()
        session.emit("user_input_transcribed", SimpleNamespace(transcript="Can you speak English, please?",
                                                               is_final=True, item_id="i1"))
        for _ in range(20):
            await asyncio.sleep(0.01)
        return agent

    agent = asyncio.run(go())
    assert writes == ['{"vh.lang":"en"}'] and call_lang.current() == "en"
    session.say.assert_not_called()                       # Gemini antwortet selbst
    turns = [m.text_content for m in agent.chat_ctx.items if getattr(m, "role", "") == "user"]
    assert any("The call language is now English" in (t or "") for t in turns)
    assert not any("Confirm it" in (t or "") for t in turns)   # schon beantwortet: still
    blk = _published(room, "operator.context")[-1][0]["context"]
    assert blk["lang"] == "en" and blk["mode"] == "live" and blk["first_actions"] == []
    assert _published(room, langswitch.TOPIC_LANG)[-1][0]["lang"] == "en"


# ----- Bridge / MCP: next type context ----------------------------------------------------

@pytest.fixture
def en_world(monkeypatch):
    monkeypatch.setenv("VH_BRIDGE_EGRESS_NETS", "127.0.0.0/8")
    monkeypatch.setattr(bridge, "DRAINING", False)
    human = FakePart("gast-mensch", kind=0)
    human.name = "Inhaber"
    FakeRoom.peers = [FakePart("voice-ai-1", kind=4), human]

    async def connect(self, url, token, options=None):  # echtes SDK: Metadaten erst beim Connect
        self.connected_with = (url, token)
        self.metadata = '{"vh.lang":"en"}'
    monkeypatch.setattr(FakeRoom, "connect", connect)
    return Worker()


def test_bridge_english_room_switch_to_german_reaches_next(live_server, en_world):  # noqa: F811
    async def go():
        async with httpx.AsyncClient(base_url=live_server, timeout=10) as c:
            hb, b = await _rest_join(c, "opencode", "m")
            s = _sess(hb)
            assert bridge.room_lang(s.room) == "en"   # Metadaten erst nach dem Connect

            def _switch(lang):
                old, s.room.metadata = s.room.metadata, json.dumps({"vh.lang": lang})
                s.room.emit("room_metadata_changed", old, s.room.metadata)
            s.loop.call_soon_threadsafe(_switch, "de")
            r = (await c.get("/api/bridge/next", headers=b, params={"timeout": 3})).json()
            s.loop.call_soon_threadsafe(_switch, "de")   # gleiche Sprache: kein zweites Ereignis
            r2 = (await c.get("/api/bridge/next", headers=b, params={"timeout": 0.5})).json()
            stale = bridge.lang_line(bridge.room_lang(s.room))
            return r, r2, stale
    r, r2, stale = asyncio.run(go())
    assert r["type"] == "context" and r["context"]["lang"] == "de"
    assert r["context"]["instructions"].startswith("Sprich in diesem Call Deutsch.")
    assert r["context"]["first_actions"] == []
    assert r2["type"] == "timeout"
    assert stale == "Sprich in diesem Call Deutsch."   # stale_error-Zeile folgt dem Raum


# ----- Rejoin -----------------------------------------------------------------------------

def test_rejoin_does_not_overwrite_switched_language(monkeypatch):
    from agent import server as srv

    srv._set_room_lang("rj-room", "en")             # Anlage-Sprache Englisch
    first = srv._create_room_body("rj-room", exists=False)
    assert json.loads(first["metadata"]) == {"vh.lang": "en"}   # Positivkontrolle: Anlage
    again = srv._create_room_body("rj-room", exists=True)
    assert "metadata" not in again                  # Rejoin: Metadaten (im Call umgestellt) bleiben


def test_ensure_room_checks_existence_before_create(monkeypatch):
    """Echte _ensure_room (conftest stubbt sie): ListRooms mit roomList-Recht, dann
    CreateRoom ohne Metadaten, weil der Raum schon läuft."""
    import base64

    monkeypatch.setenv("LIVEKIT_API_KEY", "k")
    monkeypatch.setenv("LIVEKIT_API_SECRET", "s")
    _srv_mod._set_room_lang("ex-room", "en")
    calls: list[tuple[str, dict, dict]] = []

    class _Resp:
        def __init__(self, body: bytes) -> None:
            self.body = body

        def read(self):
            return self.body

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def urlopen(req, timeout=0):
        method = req.full_url.rsplit("/", 1)[-1]
        tok = req.headers["Authorization"].split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(tok + "=" * (-len(tok) % 4)))
        calls.append((method, json.loads(req.data), claims["video"]))
        if method == "ListRooms":
            rooms = [{"name": "ex-room"}] if exists else []
            return _Resp(json.dumps({"rooms": rooms}).encode())
        return _Resp(b"{}")

    monkeypatch.setattr(_srv_mod.urllib.request, "urlopen", urlopen)
    exists = True
    _REAL_ENSURE("ex-room")
    assert [c[0] for c in calls] == ["ListRooms", "CreateRoom"]
    assert calls[0][1] == {"names": ["ex-room"]} and calls[0][2].get("roomList") is True
    assert "metadata" not in calls[1][1]
    # Positivkontrolle: neuer Raum bekommt die Anlage-Sprache
    calls.clear()
    exists = False
    _REAL_ENSURE("ex-room")
    assert json.loads(calls[1][1]["metadata"]) == {"vh.lang": "en"}


from agent import server as _srv_mod  # noqa: E402

_REAL_ENSURE = _srv_mod._ensure_room   # beim Import, vor dem autouse-Stub aus conftest


def test_worker_ui_toggle_sends_ready_only_after_stt_tts_switched(monkeypatch):
    """Produktentscheidung 28.10.: die Seite sperrt Eingabe + zeigt "Ich wechsle gerade die Sprache ...",
    bis der Worker {lang, ready:true} schickt. ready erst, wenn STT UND Stimme umgestellt sind;
    nie für die alte Sprache."""
    w, ctx, session, room, human, _op, _writes = _worker(monkeypatch, '{"vh.lang":"en"}')
    seen: list[tuple[dict, bool, bool]] = []

    async def go():
        await w.entrypoint(ctx)
        room.local_participant.publish_data.reset_mock()

        async def spy(**kw):
            if kw.get("topic") == langswitch.TOPIC_LANG:
                seen.append((json.loads(kw["payload"]), session.stt.update_options.called,
                             session.tts.update_options.called))

        room.local_participant.publish_data.side_effect = spy
        room.emit("data_received", SimpleNamespace(topic=langswitch.TOPIC_LANG, participant=human,
                                                   data=json.dumps({"lang": "de"}).encode()))
        for _ in range(20):
            await asyncio.sleep(0.01)

    asyncio.run(go())
    ready = [s for s in seen if s[0].get("ready") is True]
    assert ready, seen
    assert all(s[0]["lang"] == "de" and s[1] and s[2] for s in ready), ready
    assert not [s for s in seen if s[0].get("ready") and s[0]["lang"] != "de"]
