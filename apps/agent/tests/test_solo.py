"""Ein-Agent-Modus (solo.py, Produktentscheidung 17.10.2026): Default an, Opt-out solo=false.

Positivkontrolle: jeder Test prüft den Solo-Pfad UND den Pfad ohne Solo (bisheriges
Verhalten) bzw. ist ohne die Änderung rot (Modul solo fehlt, kein vh.solo, kein 409)."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from fastapi import HTTPException
from livekit.agents import llm

from agent import agent_call, bridge, solo
from agent import server as srv
from agent.core import FirstLine, core_normal, wait_line
from agent.relay import DEFAULT_PERSONA, RelayAgent, build_relay_handlers


def _on(present: bool = True) -> None:
    solo.set_current(True)
    solo.set_present(present)


# ===== Flag: Default, Env, Raum-Metadaten =============================================
def test_flag_default_on_env_off_and_explicit(monkeypatch):
    # Produktentscheidung 18.10., 20:15: "IMMER! ist die antwort" -> Räume ohne Flag sind Solo-Räume.
    monkeypatch.delenv("VOICEHOOK_SOLO_DEFAULT", raising=False)
    assert solo.from_room_metadata("") is True                  # Raum ohne Schlüssel: an
    assert solo.from_room_metadata('{"vh.lang":"en"}') is True
    assert solo.from_room_metadata("kaputt") is True
    assert solo.from_room_metadata('{"vh.solo":1}') is True
    assert solo.from_room_metadata('{"vh.solo":0}') is False    # create_call(solo=false) gewinnt
    monkeypatch.setenv("VOICEHOOK_SOLO_DEFAULT", "")
    assert solo.from_room_metadata("") is True                  # leer = an
    monkeypatch.setenv("VOICEHOOK_SOLO_DEFAULT", "0")           # Positivkontrolle: Env schaltet ab
    assert solo.from_room_metadata("") is False
    assert solo.from_room_metadata('{"vh.solo":1}') is True     # ausdrücklich an gewinnt
    for off in ("false", "off", "no", " OFF "):
        monkeypatch.setenv("VOICEHOOK_SOLO_DEFAULT", off)
        assert solo.default_on() is False
    monkeypatch.setenv("VOICEHOOK_SOLO_DEFAULT", "1")
    assert solo.from_room_metadata("") is True


def test_first_person_needs_solo_and_agent():
    assert solo.first_person() is False
    solo.set_current(True)
    assert solo.first_person() is False      # Agent noch nicht da: Delta ist Delta
    solo.set_present(True)
    assert solo.first_person() is True
    solo.set_current(False)
    assert solo.first_person() is False


def test_create_room_body_writes_flag_only_when_given():
    srv._ROOM_SOLO.pop("r-a", None)
    assert "metadata" not in srv._create_room_body("r-a")       # Default: nichts (wie bisher)
    srv._set_room_solo("r-a", False)
    assert json.loads(srv._create_room_body("r-a")["metadata"]) == {"vh.solo": 0}
    srv._set_room_solo("r-a", True)
    assert json.loads(srv._create_room_body("r-a")["metadata"]) == {"vh.solo": 1}
    assert "metadata" not in srv._create_room_body("r-a", exists=True)  # Rejoin: nie Metadaten
    srv._ROOM_SOLO.pop("r-a", None)


def test_room_is_solo_resolution(monkeypatch):
    monkeypatch.setattr(srv, "_lk_room_metadata", lambda room: None)
    monkeypatch.delenv("VOICEHOOK_SOLO_DEFAULT", raising=False)
    assert srv._room_is_solo("r-unknown") is True               # ohne Flag: Default an
    monkeypatch.setenv("VOICEHOOK_SOLO_DEFAULT", "0")
    assert srv._room_is_solo("r-unknown") is False              # Env schaltet ab
    monkeypatch.setattr(srv, "_lk_room_metadata", lambda room: '{"vh.solo":1}')
    assert srv._room_is_solo("r-unknown") is True               # Metadaten vor Env-Default
    srv._set_room_solo("r-x", False)
    assert srv._room_is_solo("r-x") is False                    # Angabe bei der Anlage zuerst
    srv._ROOM_SOLO.pop("r-x", None)


# ===== Ein Agent je Call: CLI-Token und Bridge/MCP ====================================
def test_solo_room_has_no_agent_gate_and_same_bridge_cap():
    """Produktentscheidung 20.10.: Solo-Räume nehmen weitere Agenten auf (jeder mit eigener Stimme), es gibt
    keine Solo-Sperre mehr (früher 409 SOLO_TAKEN); Bridge-Kapazität wie im Mehr-Agenten-Raum."""
    assert not hasattr(srv, "_solo_agent_gate") and not hasattr(bridge, "SOLO_TAKEN")
    reg = bridge.Registry()
    assert not hasattr(reg, "solo_error")
    reg.pending.append(("room-s", "1.2.3.4"))
    assert bridge.MAX_SESSIONS_PER_ROOM == 4
    assert reg.capacity_error("room-s", "5.6.7.8") is None       # 1 < 4: zweiter Agent frei


def test_bridge_join_second_agent_in_solo_room_not_409(monkeypatch):
    from agent import bridge_routes

    monkeypatch.setattr(srv, "_room_is_solo", lambda room: True)
    monkeypatch.setattr(bridge_routes, "verify_invite",
                        lambda inv, room: SimpleNamespace(valid=True, kind="std", reason=""))
    monkeypatch.setattr(bridge.REGISTRY, "pending", [("blau-tiger-wald-AB12", "9.9.9.9")])
    req = bridge_routes.JoinRequest(invite_url="https://voicehook.ai/r/blau-tiger-wald-AB12?invite=x.y",
                                    label="Codex", model="m")
    try:
        asyncio.run(bridge_routes.join_session(req, "1.1.1.1"))
    except HTTPException as e:  # andere Fehler (kein LiveKit im Test) sind erlaubt, nur kein 409
        assert e.status_code != 409, e.detail
    except Exception:  # noqa: BLE001,S110  (Testumgebung ohne LiveKit)
        pass


# ===== create_call: Flag in der agent_call-Zeile =====================================
def test_agent_call_solo_flag_roundtrip_and_migration(tmp_path, monkeypatch):
    monkeypatch.setenv("VOICEHOOK_STATE_DIR", str(tmp_path))
    old = sqlite3.connect(str(tmp_path / "agent_calls.sqlite"))   # Datei von vorher, ohne Spalte
    old.execute("CREATE TABLE agent_calls (room TEXT PRIMARY KEY, lang TEXT NOT NULL DEFAULT 'de', "
                "created_at REAL NOT NULL, expires_at REAL NOT NULL, opened_at REAL)")
    old.close()
    agent_call.create("r-off", "de", solo=False)
    agent_call.create("r-on", "de", solo=True)
    agent_call.create("r-def", "de")
    assert agent_call.solo_flag("r-off") is False
    assert agent_call.solo_flag("r-on") is True
    assert agent_call.solo_flag("r-def") is None                 # Default des Servers
    assert agent_call.solo_flag("r-none") is None


def test_mcp_create_call_and_join_params(monkeypatch):
    from agent import mcp_server

    tools = {t.name: t for t in asyncio.run(mcp_server.build().list_tools())}
    sp = tools["create_call"].input_schema["properties"]["solo"]
    assert sp.get("default") is None and "409" not in sp["description"]  # Solo: mehrere Agenten erlaubt
    assert "own voice" in sp["description"]
    assert "voice" in tools["join"].input_schema["properties"]
    seen = {}
    monkeypatch.setattr(mcp_server.agent_call, "rate_error", lambda ip, trusted: None)
    monkeypatch.setattr(mcp_server.agent_call, "create",
                        lambda room, lang, solo=None, creator=None: seen.setdefault("solo", solo) or 0.0)
    monkeypatch.setattr(mcp_server.agent_call, "link", lambda room, lang, role: "u")
    mcp_server._create_call("1.1.1.1", "de", False)
    assert seen["solo"] is False


# ===== Ich-Form und Grounding im Prompt ===============================================
def test_core_solo_first_person_and_grounding_rule():
    normal = core_normal("Claude")
    assert normal.startswith("Du bist Delta") and "Ich-Form" not in normal  # Positivkontrolle
    _on()
    t = core_normal("Claude", "Inhaber")
    assert t.startswith("Du bist Claude, die Stimme in diesem Call. Der Nutzer heißt Inhaber.")
    assert "Ich-Form" in t and "Delta" not in t
    assert "Inhalt nur aus deinen Kanälen: Status, Arbeitsprotokoll und Entscheidungen" in t
    assert "kein eigenes Wissen" in t and "dritten Person über dich" in t
    from agent import lang

    lang.set_current("en")
    t = core_normal("dev2")
    assert t.startswith("You are dev2,") and "first person" in t and "Delta" not in t
    assert "Content only from your channels: the status, the work log and the decisions" in t


def test_solo_wait_line_first_person():
    assert wait_line("Claude") == "Moment, Claude schaut."
    _on()
    assert wait_line("Claude") == "Moment, ich schau kurz."
    from agent.core import is_wait_line

    assert is_wait_line(wait_line("Claude"))   # Wartesatz-Erkennung greift weiter


def _drain(fl: FirstLine, text: str) -> str:
    return fl.feed(text) + fl.flush()


def test_mark_guard_strips_mark_in_solo_instead_of_replacing():
    assert _drain(FirstLine("[Claude]", "Moment."), "[Claude] Ich baue den Login.") == "Moment."
    out = _drain(FirstLine("[Claude]", "Moment.", strip_mark=True), "[Claude] Ich baue den Login.")
    assert out == "Ich baue den Login."


def _pkt(payload, ident="claude-1"):
    return SimpleNamespace(data=json.dumps(payload).encode(),
                           participant=SimpleNamespace(identity=ident, attributes={}))


def _handlers():
    agent = RelayAgent(instructions=DEFAULT_PERSONA, speakers=None)
    agent.update_instructions = AsyncMock()
    h = build_relay_handlers(MagicMock(), agent, clock=lambda: 1000.0, status_interval_s=0.0,
                             activity_interval=0.0)
    return agent, h


def _last(agent) -> str:
    return agent.update_instructions.await_args.args[0]


async def _settle():
    for _ in range(5):
        await asyncio.sleep(0)


def test_solo_prompt_has_no_third_person_and_no_persona_knowledge():
    async def go(solo_on: bool):
        solo.set_current(solo_on)
        agent, h = _handlers()
        await h.on_agent_presence(True, "Claude")
        await h.on_persona(SimpleNamespace(data=json.dumps({"text": "Wir verkaufen Kaffee."}).encode()))
        await h.on_status(_pkt({"doing": "baue den Login", "open": ["Tests"]}))
        await h.on_activity(_pkt({"lines": ["12:00 Edit: Fix im Router"]}))
        return _last(agent)

    normal = asyncio.run(go(False))
    # 23.10.: Board-/Feed-Regel einmal im festen Kopf statt je Agent im Block (snapshot_rules)
    third = ("Von anderen Agenten und Helfern sprichst du immer in der dritten Person",
             "Status von Claude: macht gerade: baue den Login")
    assert all(x in normal for x in third) and "Wir verkaufen Kaffee" in normal   # Positivkontrolle
    t = asyncio.run(go(True))
    assert not any(x in t for x in third) and "Delta" not in t
    assert "Wir verkaufen Kaffee" not in t and "voicehook.ai" not in t       # kein eigenes Wissen
    assert "Dein Status (neu, noch nicht vorgelesen" in t and "baue den Login" in t
    assert "Dein Arbeitsprotokoll" in t and "Fix im Router" in t


def test_read_once_board_item_activity_line_and_decision():
    async def go():
        _on(False)
        agent, h = _handlers()
        h.set_decisions(lambda: [("d1", 1, "Soll ich deployen?", ["ja", "nein"])])
        await h.on_agent_presence(True, "Claude")
        await h.on_status(_pkt({"doing": "baue den Login", "open": ["Tests schreiben"]}))
        await h.on_activity(_pkt({"lines": ["12:00 Edit: Fix im Router"]}))
        before = _last(agent)
        agent.solo_read()                  # Delta hat den Status vorgelesen
        await _settle()
        after = _last(agent)
        # neues Board: alter Eintrag bleibt gelesen, neuer kommt
        await h.on_status(_pkt({"doing": "baue den Login", "open": ["Tests schreiben", "Deploy"]}))
        await h.on_activity(_pkt({"lines": ["12:00 Edit: Fix im Router", "12:05 Bash: Tests grün"]}))
        newer = _last(agent)
        return before, after, newer

    before, after, newer = asyncio.run(go())
    # ReadOnce steuert nur das Ansagen, nie die Sichtbarkeit (Live-Bug 21.10., awareness.py):
    # Vorgelesenes wandert von "neu" nach "schon erzählt" bzw. "schon angesagt"
    for item in ("baue den Login", "Tests schreiben", "Fix im Router", "Soll ich deployen"):
        assert item in before, item                                    # Positivkontrolle
        assert item in after, item
        assert item in newer, item
    assert "Dein Status (neu" in before and "Dein Status (neu" not in after
    assert "Dein Arbeitsprotokoll (neue Zeilen" not in after
    known = after.split("Schon erzählt, gilt weiter")[1]
    assert "baue den Login" in known and "Fix im Router" in known
    assert "Offen, neu, noch nicht angesagt: Nummer 1" in before
    assert "Offen, schon angesagt, weiter offen: Nummer 1" in after
    new_part = newer.split("Schon erzählt, gilt weiter")[0]
    assert "Deploy" in new_part and "Tests grün" in new_part
    assert "Tests schreiben" not in new_part and "Fix im Router" not in new_part


def test_read_once_off_without_solo():
    async def go():
        agent, h = _handlers()
        await h.on_agent_presence(True, "Claude")
        await h.on_status(_pkt({"doing": "baue den Login"}))
        agent.solo_read()
        await _settle()
        await h.on_status(_pkt({"doing": "baue den Login"}))
        return _last(agent)

    assert "baue den Login" in asyncio.run(go())   # ohne Solo: Status bleibt wie bisher


def test_takt_announcement_marks_item_read():
    async def go():
        _on(False)
        agent, h = _handlers()
        await h.on_agent_presence(True, "Claude")
        await h.on_status(_pkt({"doing": "baue den Login"}))
        assert "baue den Login" in _last(agent)
        instr = h.fresh_update("claude-1")     # Delta sagt den frischen Stand
        await _settle()
        return instr, _last(agent)

    instr, last = asyncio.run(go())
    assert instr and "Ich-Form" in instr and "dritten Person" not in instr
    assert "Dein Status (neu" not in last                     # angesagt: nicht mehr neu
    assert "baue den Login" in last.split("Schon erzählt, gilt weiter")[1]   # aber weiter Wissen


def test_status_answer_triggers_read_marking_only_for_status_question():
    async def run(question: str) -> int:
        _on()
        agent = RelayAgent(instructions="x", speakers=None)
        n = []
        agent.solo_read = lambda: n.append(1)

        async def stream():
            yield "Ich baue gerade den Login."

        items = [llm.ChatMessage(role="user", content=[question])]
        async for _ in agent._clean_stream(stream(), items):
            pass
        return len(n)

    assert asyncio.run(run("Was machst du gerade?")) == 1
    assert asyncio.run(run("Wie spät ist es?")) == 0     # Positivkontrolle
    from agent.board import is_status_question

    solo.reset()
    assert not is_status_question("Was machst du gerade?")   # ohne Solo wie bisher


def test_voice_follows_agent_only_in_solo(monkeypatch):
    monkeypatch.setenv("VOICEHOOK_OPERATOR_OWN_VOICES", "1")   # alter Weg: Wunsch des Agenten zählt
    tts = MagicMock()
    own = "de-DE-Chirp3-HD-Charon"
    assert solo.call_voice("de-DE-Chirp3-HD-Leda", None, own) == "de-DE-Chirp3-HD-Leda"
    assert solo.call_voice(None, None, own) == own                            # vor dem Agenten
    assert solo.call_voice(None, "de-DE-Chirp3-HD-Leda", own) == "de-DE-Chirp3-HD-Leda"  # Agent weg: bleibt
    cur = solo.apply_voice(tts, "de-DE-Chirp3-HD-Leda", None)
    tts.update_options.assert_called_once_with(voice_name="de-DE-Chirp3-HD-Leda", language="de-DE")
    assert solo.apply_voice(tts, "de-DE-Chirp3-HD-Leda", cur) == cur
    assert tts.update_options.call_count == 1                                 # keine Doppelumstellung


# ===== Streaming (Solo): jedes Ereignis einzeln, einmal gesprochen, nur in Pausen ========
class _Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def _stream_handlers(clock):
    session = MagicMock()
    session.agent_state, session.user_state = "listening", "listening"
    agent = RelayAgent(instructions=DEFAULT_PERSONA, speakers=None)
    agent.update_instructions = AsyncMock()
    h = build_relay_handlers(session, agent, clock=clock)   # Default-Rate-Limits (5 s / Board)
    return session, agent, h


async def _five_fast_events(h):
    await h.on_agent_presence(True, "Claude")
    lines = []
    for i in range(5):                                   # 5 Ereignisse in derselben Sekunde
        lines.append(f"12:0{i} Edit: Schritt {i}")
        await h.on_activity(_pkt({"lines": list(lines)}))


def _spoken(session) -> list[str]:
    return [c.kwargs.get("instructions", "") for c in session.generate_reply.call_args_list]


def test_stream_five_fast_events_none_lost_and_spoken_once():
    async def go():
        _on(False)
        clock = _Clock()
        session, agent, h = _stream_handlers(clock)
        await _five_fast_events(h)
        queued = [t for _k, t in h.solo_stream()]
        h.status_takt_tick()                 # Start der Takt-Uhr, Pause noch zu kurz
        clock.t += 30.0
        h.status_takt_tick()                 # Pause: EINE Ansage mit allen fünf
        clock.t += 30.0
        h.status_takt_tick()                 # nichts Neues: still
        await _settle()
        return queued, _spoken(session), h.solo_stream(), _last(agent)

    queued, spoken, rest, last = asyncio.run(go())
    assert len(queued) == 5 and all(f"Schritt {i}" in " ".join(queued) for i in range(5))
    assert len(spoken) == 1 and all(f"Schritt {i}" in spoken[0] for i in range(5))
    assert "Ich-Form" in spoken[0] and rest == []
    # danach gelesen: nicht mehr als neu, aber weiter Wissen (Live-Bug 21.10., awareness.known_block)
    assert "Dein Arbeitsprotokoll (neue Zeilen" not in last
    assert "Schritt 0" in last.split("Schon erzählt, gilt weiter")[1]


def test_stream_non_solo_keeps_rate_limit_and_no_stream():
    async def go():
        clock = _Clock()
        session, agent, h = _stream_handlers(clock)
        await _five_fast_events(h)
        n_updates = agent.update_instructions.await_count
        return h.solo_stream(), n_updates

    rest, n = asyncio.run(go())
    assert rest == []                                    # Positivkontrolle: ohne Solo kein Stream
    assert n == 2                                        # Presence + erstes Feed-Update, Rest gedrosselt


def test_stream_silent_while_user_speaks_then_speaks():
    async def go():
        _on(False)
        clock = _Clock()
        session, agent, h = _stream_handlers(clock)
        await _five_fast_events(h)
        h.status_takt_tick()
        clock.t += 60.0                      # Default-Takt 1 Min (Produktentscheidung 19.10.)
        session.user_state = "speaking"
        h.status_takt_tick()
        during = len(_spoken(session))
        session.user_state = "listening"
        h.status_takt_tick()
        return during, len(_spoken(session))

    during, after = asyncio.run(go())
    assert during == 0 and after == 1


def test_stream_operator_say_preempts_and_is_not_duplicated():
    async def go():
        _on(False)
        clock = _Clock()
        session, agent, h = _stream_handlers(clock)
        say_handle = MagicMock()
        say_handle.done.return_value = False          # say läuft noch
        session.say.return_value = say_handle
        await h.on_agent_presence(True, "Claude")
        await h.on_activity(_pkt({"lines": ["12:00 Edit: Login-Redirect repariert"]}))
        await h.on_activity(_pkt({"lines": ["12:00 Edit: Login-Redirect repariert",
                                            "12:01 Bash: Tests laufen"]}))
        await h.on_say(_pkt({"text": "Ich habe den Login-Redirect repariert."}))
        queued = [t for _k, t in h.solo_stream()]
        h.status_takt_tick()
        clock.t += 30.0
        h.status_takt_tick()               # say steht in der Queue bzw. spricht: kein Stream
        during = list(_spoken(session))
        say_handle.done.return_value = True           # say fertig
        clock.t += 30.0
        h.status_takt_tick()
        return queued, during, _spoken(session), session.say.call_count

    queued, during, after, says = asyncio.run(go())
    assert queued == ["12:01 Tests laufen"]       # vom say abgedeckt: raus; ohne Tool-Namen
    assert during == []                                  # say hat Vorrang
    assert len(after) == 1 and "Tests laufen" in after[0] and "Login-Redirect" not in after[0]


def test_read_once_fremde_boards_eigener_schluessel():
    """Live 28.10.: Board-Eintrag einer anderen Session ("Lautheit angleichen") las Delta ~7x vor.
    Fremde Boards laufen jetzt mit eigenem Schlüssel durch ReadOnce."""
    from agent.solo import ReadOnce

    r = ReadOnce()
    b = {"doing": "Lautheit angleichen", "open": ["Proben prüfen"], "done": []}
    assert r.board(b, "selfhost")["doing"] == "Lautheit angleichen"
    r.mark_board(b, "selfhost")
    assert r.board(b, "selfhost") is None                     # gelesen: kein Block mehr
    assert r.board({**b, "doing": "Lautheit fertig"}, "selfhost")["doing"] == "Lautheit fertig"   # geändert: neu
    # Positivkontrolle: gleicher Text beim eigenen Board (anderer Schlüssel) gilt noch als neu
    assert r.board(b)["doing"] == "Lautheit angleichen"
