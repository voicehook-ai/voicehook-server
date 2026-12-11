"""v5-Verhalten (Produktentscheidung 05.11.: "wie v5 plus die Fähigkeiten von v4, aber nicht alles vorliest, sondern
wie v5 + stumme Anzeigen"; "der Auto-Turn ist Quatsch, das hatte v5 nicht mehr").

Positivkontrolle: jeder Verhaltens-Test läuft auch mit v5 aus und zeigt dort das bisherige Verhalten
(Ansage, v4-Kern, 1 s Stille), damit ein grüner v5-Lauf nicht nur ein toter Pfad ist."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from agent import deltastream, v5graph, v5mode
from agent import solo as solo_mode
from agent.core import compose, core_normal
from agent.relay import DEFAULT_PERSONA, RelayAgent, build_relay_handlers

from .test_entscheidungsrunde import DEV2, INHABER, _agenda, _cards, _hub, _tick


class _Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def _pkt(payload: dict, ident: str = "claude-1") -> SimpleNamespace:
    return SimpleNamespace(data=json.dumps(payload).encode(),
                           participant=SimpleNamespace(identity=ident, attributes={}))


def _handlers(clock):
    session = MagicMock()
    session.agent_state, session.user_state = "listening", "listening"
    agent = RelayAgent(instructions=DEFAULT_PERSONA, speakers=None)
    agent.update_instructions = AsyncMock()
    h = build_relay_handlers(session, agent, clock=clock)
    return session, agent, h


def _speech(session) -> int:
    return session.say.call_count + session.generate_reply.call_count


async def _settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0)


async def _events_without_human(h, clock, agent=None):
    """Board, Aktivität und eine neue Entscheidung, kein Mensch sagt etwas; dann lange Pausen."""
    h.set_decisions(lambda: [("d1", 1, "Soll ich deployen?", ["ja", "nein"])])
    await h.on_agent_presence(True, "Claude")
    await h.on_status(_pkt({"doing": "baue den Login", "open": ["Tests schreiben"]}))
    for i in range(3):
        await h.on_activity(_pkt({"lines": [f"12:0{j} Edit: Schritt {j}" for j in range(i + 1)]}))
    await h.decisions_changed()
    for _ in range(8):   # Takt, Solo-Stream, Board-Leerlauf, noch-dran, Merkliste: alles fällig
        clock.t += 90.0
        h.status_takt_tick()
        await _settle()


# ----- 1. Kein Auto-Turn: Ereignis ohne menschlichen Turn erzeugt keine Delta-Sprache -----------


def test_v5_events_without_human_turn_no_delta_speech_but_context_updates():
    async def go(v5: bool, solo: bool):
        v5mode.set_active(v5)
        solo_mode.set_current(solo)
        solo_mode.set_present(True)
        clock = _Clock()
        session, agent, h = _handlers(clock)
        await _events_without_human(h, clock)
        return _speech(session), agent.update_instructions.await_count

    for solo in (True, False):
        spoken, pushed = asyncio.run(go(True, solo))
        assert spoken == 0, f"solo={solo}"     # v5: nichts gesprochen
        assert pushed > 0                       # Kontext (und damit die Anzeige-Daten) läuft weiter
    spoken, _ = asyncio.run(go(False, True))
    assert spoken > 0                           # Positivkontrolle: v4 sagt es an (Solo-Stream)


def test_v5_human_question_still_answered_and_operator_say_audible():
    """Delta antwortet weiter auf den Menschen (normaler Turn, kein Gate im llm_node), operator say
    bleibt hörbar: der Agent-Sprechweg (operator.say) läuft mit v5 unverändert."""
    async def go():
        v5mode.set_active(True)
        clock = _Clock()
        session, agent, h = _handlers(clock)
        await h.on_agent_presence(True, "Claude")
        await h.on_say(_pkt({"text": "Der Login ist fertig.", "seq": 1}))
        await _settle()
        return session

    session = asyncio.run(go())
    said = [c.args[0] if c.args else c.kwargs.get("text") for c in session.say.call_args_list]
    assert any("Der Login ist fertig" in (s or "") for s in said)


def test_v5_agenda_no_idle_round_but_display_goes_out():
    async def go(v5: bool):
        v5mode.set_active(v5)
        hub, lp, _spk, clk = _hub(INHABER, DEV2)
        await _cards(hub, [{"question": "Punkt eins freigeben?"}])
        a, said = _agenda(hub, clk, busy=lambda: False)
        for _ in range(6):
            await _tick(a, clk, 30.0)
        return said, [t for t, _p, _d in lp.sent]

    said, topics = asyncio.run(go(True))
    assert said == []                            # v5: keine Karte von selbst angesagt
    assert topics                                # Entscheidungs-Anzeige geht weiter raus
    said, _ = asyncio.run(go(False))
    assert said and said[0].startswith("Karte 1 ")   # Positivkontrolle: v4-Leerlauf fragt


def test_v5_agenda_round_started_by_human_still_works():
    async def go():
        v5mode.set_active(True)
        hub, _lp, _spk, clk = _hub(INHABER, DEV2)
        await _cards(hub, [{"question": "Punkt eins freigeben?"}])
        a, said = _agenda(hub, clk, busy=lambda: False)
        a.start()   # der Mensch sagt "wir gehen die Fragen durch"
        await _tick(a, clk, 1.0)
        return said

    assert any(s.startswith("Karte 1 ") for s in asyncio.run(go()))


def test_blocks_only_with_v5():
    assert v5mode.blocks("x") is False
    v5mode.set_active(True)
    assert v5mode.blocks("x") is True


# ----- 2. Persona: v5-Kopf statt v4-Kern, Schicht 2 kompakt -------------------------------------


async def _instructions(v5: bool, solo: bool = False) -> str:
    v5mode.set_active(v5)
    solo_mode.set_current(solo)
    solo_mode.set_present(True)
    clock = _Clock()
    _session, agent, h = _handlers(clock)
    h.set_decisions(lambda: [("d1", 7, "Soll ich deployen?", ["ja", "nein"])])
    await h.on_agent_presence(True, "Claude")
    await h.on_status(_pkt({"doing": "baue den Login", "open": ["Tests schreiben"],
                            "done": ["Router repariert"],
                            "faq": [{"q": "Wann fertig?", "a": "in zehn Minuten"}]}))
    await h.on_activity(_pkt({"lines": ["12:00 Edit: Fix im Router"]}))
    await h.decisions_changed()
    await _settle()
    return agent.update_instructions.await_args.args[0]


def test_v5_instructions_head_is_v5_and_much_smaller():
    v4 = asyncio.run(_instructions(False))
    v5 = asyncio.run(_instructions(True))
    assert core_normal("Claude").split("\n", 1)[0] in v4 and "[V5-KONTEXT]" not in v4   # Positivkontrolle
    head = v5.split("[[vh-dynamic]]", 1)[0]
    assert head.startswith("Du bist Delta") and "[V5-KONTEXT]" in head and "[V4-ANBINDUNG]" in head
    assert "Regeln zum Schnappschuss" not in v5 and "Status von Claude" not in v5
    assert "ask_agent" in head and "decide_answer" in head            # Agenten-Anbindung bleibt
    assert len(v5) < len(v4) / 2, (len(v4), len(v5))


def test_v5_layer2_one_row_per_entry_with_status_age_link():
    v5 = asyncio.run(_instructions(True))
    snap = v5.split("[[vh-dynamic]]", 1)[1]
    assert v5graph.V5_LAYER2_HEAD in snap
    rows = [r for r in snap.splitlines() if r.startswith("- ")]
    assert "- Claude: baue den Login | macht gerade | gerade | -" in rows
    assert "- Claude: Tests schreiben | offen | gerade | -" in rows
    assert "- Claude: Router repariert | erledigt | gerade | -" in rows
    assert any(r.startswith("- Entscheidung 7: Soll ich deployen? | wartet auf die Person") for r in rows)
    assert "in zehn Minuten" not in snap     # keine FAQ-Texte, nur die Zeile


def test_v5_solo_head_first_person():
    v5 = asyncio.run(_instructions(True, solo=True))
    assert v5.startswith("Du bist Claude") and "Ich-Form" in v5


def test_v5_core_rules_no_readout_and_decisions_only_on_request():
    head = compose(v5graph.v5_core("Claude"))
    assert "nur als Antwort auf die Person" in head and "nie einzeln ansagen" in head
    assert "nur auf Nachfrage" in head


def test_stable_graph_block_without_duplicate_system():
    g = v5graph.RoomGraph(system_in_head=True)
    assert v5graph.SYSTEM not in g.stable_block() and "FESTER TEIL" in g.stable_block()
    assert v5graph.SYSTEM in v5graph.RoomGraph().stable_block()       # bisheriger Weg unverändert


# ----- 3. Graph-Schreiber -----------------------------------------------------------------------

# Antwort von gemini-3.5-flash-lite (05.11., echter Lauf mit den Zeilen unten, gekürzt), Uhrzeiten
# beim Abspielen auf die Person-Zeile gesetzt
_MODEL_REPLY = {
    "upsert": [
        {"id": "auftrag_bilder", "schicht": "plan", "typ": "auftrag", "label": "Bilder der Landingpage verkleinern",
         "info": "Der Agent soll zuerst die Bilder verkleinern.", "beleg": "@P2"},
        {"id": "agent", "schicht": "jetzt", "typ": "agent", "label": "Agent hinter dem Call",
         "info": "Claude baut gerade den Login, Tests sind offen."},
        {"id": "f_bilder", "schicht": "prognose", "typ": "frage", "label": "Erwartet: Sind die Bilder schon kleiner?",
         "info": "Antwort: Stand steht beim Agenten."},
    ],
    "remove": ["f_was"],
    "edges_add": [{"von": "auftrag_bilder", "rel": "betrifft", "zu": "person"}],
    "edges_remove": [], "notiz": None,
}


def test_graph_writer_takes_change_from_real_speech_and_agent_state():
    async def go():
        v5mode.set_active(True)
        g = v5graph.RoomGraph(system_in_head=True)
        calls: list[str] = []

        async def ask(system: str, user: str):
            calls.append(user)
            p2 = next(line for line in user.splitlines() if " Person: " in line and "Bilder" in line)[:8]
            return json.loads(json.dumps(_MODEL_REPLY).replace("@P2", p2))

        m = v5graph.Maintainer(g, ask, room="t", min_s=0, min_words=0)
        # Raum prime-onyx-lucid-H4S9 ab 02:19: nur Deltas eigene Ansagen -> früher je Lauf events=1 changed=0
        m.note("Delta", "Kurz zum Stand: Claude baut gerade den Login.")
        await m.tick()
        assert calls == []                      # nur Delta: kein Modell-Lauf (nichts kann daraus folgen)
        # stiller Kanal über die Relay: Board des Agenten
        clock = _Clock()
        _s, agent, h = _handlers(clock)
        agent.v5_note = m.note
        await h.on_agent_presence(True, "Claude")
        await h.on_status(_pkt({"doing": "baue den Login", "open": ["Tests schreiben"]}))
        await h.on_status(_pkt({"doing": "baue den Login", "open": ["Tests schreiben"]}))   # gleich: einmal
        m.note("Person", "Hallo, ich will heute die Landingpage für das Kletterprojekt fertig machen.")
        m.note("Delta", "Klar. Was fehlt denn noch an der Landingpage?")
        m.note("Person", "Die Bilder sind zu groß. Lass den Agenten zuerst die Bilder verkleinern.")
        await m.tick()
        return g, calls

    g, calls = asyncio.run(go())
    assert len(calls) == 1
    tail = calls[0].split("NEUE EREIGNISSE:", 1)[1]
    assert tail.count("Agenten-Stand Claude: macht gerade: baue den Login | offen: Tests schreiben") == 1
    assert "Kurz zum Stand" in tail           # Deltas Satz von vorher geht mit
    ids = {n["id"]: n for n in g.g["nodes"]}
    assert "auftrag_bilder" in ids and ids["agent"]["info"].startswith("Claude baut gerade")
    assert "f_was" not in ids and g.g["stand"] != "start"


def test_relay_feeds_graph_only_with_v5():
    async def go(v5: bool):
        v5mode.set_active(v5)
        clock = _Clock()
        _s, agent, h = _handlers(clock)
        got: list = []
        agent.v5_note = lambda who, text: got.append((who, text))
        await h.on_agent_presence(True, "Claude")
        await h.on_status(_pkt({"doing": "baue den Login"}))
        await h.on_activity(_pkt({"lines": ["12:00 Edit: Fix im Router"]}))
        h.set_decisions(lambda: [("d1", 3, "Soll ich deployen?", ["ja", "nein"])])
        await h.decisions_changed()
        return got

    got = asyncio.run(go(True))
    whos = [w for w, _ in got]
    assert "Agenten-Stand Claude" in whos and "Agenten-Stand Entscheidungen" in whos
    assert any("Karte 3: Soll ich deployen?" in t for _, t in got)
    assert asyncio.run(go(False)) == []        # v5 aus: nichts


def test_layer2_link_from_entry_object():
    out = v5graph.layer2([("Claude", {"open": [{"text": "Karte A", "url": "https://example.org/k/1"}]}, None)])
    assert "- Claude: Karte A | offen | - | https://example.org/k/1" in out
    assert v5graph.layer2([]) == ""


def test_events_builders():
    assert v5graph.board_event({"doing": "x", "open": ["a", {"text": "b"}], "done": ["c"]}) == \
        "macht gerade: x | offen: a; b | erledigt: c"
    assert v5graph.decisions_event([]) == "keine offenen Entscheidungen"


# ----- 4. Satzende ------------------------------------------------------------------------------


def test_v5_shorter_silence_and_commit_timeout(monkeypatch):
    monkeypatch.delenv("VOICEHOOK_DELTA_MIN_SILENCE_S", raising=False)
    assert deltastream.min_silence_s() == 1.0           # v4 unverändert
    v5mode.set_active(True)
    assert deltastream.min_silence_s() == 0.3
    assert v5mode.commit_timeout_s() == 0.6
    monkeypatch.setenv("VOICEHOOK_V5_MIN_SILENCE_S", "0.5")
    monkeypatch.setenv("VOICEHOOK_V5_COMMIT_TIMEOUT_S", "kaputt")
    assert deltastream.min_silence_s() == 0.5 and v5mode.commit_timeout_s() == 0.6
    monkeypatch.setenv("VOICEHOOK_V5_COMMIT_TIMEOUT_S", "0.8")
    assert v5mode.commit_timeout_s() == 0.8


def test_v5_turn_decided_after_short_silence():
    """Delta-Strom: Final da, Stille beginnt -> Commit nach v5mode.min_silence_s statt 1 s."""
    async def go(v5: bool) -> float:
        v5mode.set_active(v5)
        loop = asyncio.get_running_loop()
        done = loop.create_future()
        t0 = loop.time()

        def commit():
            if not done.done():
                done.set_result(loop.time() - t0)

        ds = deltastream.DeltaStream(commit=commit, redecide=lambda: None, agent_speaking=lambda: False)
        ds.on_user_state(speaking=True)
        ds.on_transcript(final=True)
        ds.on_user_state(speaking=False)
        return await asyncio.wait_for(done, 3.0)

    assert asyncio.run(go(True)) < 0.6
    assert asyncio.run(go(False)) >= 0.95                # Positivkontrolle: v4 wartet 1 s


def _fake_recognition(last_final_ago: float):
    """Minimaler Zustand für livekits echtes AudioRecognition._commit_user_turn (1.8.11)."""
    import time as _time

    hooks = SimpleNamespace(on_final_transcript=lambda ev: None,
                            retrieve_chat_ctx=lambda: SimpleNamespace(copy=lambda: None))
    return SimpleNamespace(
        _stt=object(), _closing=asyncio.Event(), _last_final_transcript_time=_time.time() - last_final_ago,
        _final_transcript_received=asyncio.Event(), _sample_rate=None, _push_audio=lambda f: None,
        _audio_interim_transcript="", _audio_transcript="Lass den Agenten zuerst", _hooks=hooks,
        _run_eou_detection=lambda *a, **k: None, _user_turn_committed=False, _commit_user_turn_atask=None,
        _stt_pipeline=None, _stt_flush_requested=None)   # livekit 1.8.11: STT-Pipeline statt _stt allein


def test_late_final_within_commit_timeout_lands_in_same_turn():
    """Review PR 818: ein spätes Final (0,45 s nach dem Commit) gehört mit v5mode.commit_timeout_s()
    (0,6 s) noch in denselben Turn; mit 0,3 s wäre es abgeschnitten (Gegenprobe). livekits Commit
    wartet nur, bis das Final da ist, nicht die volle Zeit."""
    from livekit.agents.voice.audio_recognition import AudioRecognition

    async def go(timeout: float) -> tuple[str, float]:
        rec = _fake_recognition(last_final_ago=1.0)   # letztes Final älter als 0,5 s: livekit wartet

        async def late_final():
            await asyncio.sleep(0.45)
            rec._audio_transcript += " die Bilder verkleinern."
            rec._final_transcript_received.set()

        loop = asyncio.get_running_loop()
        t0 = loop.time()
        task = asyncio.create_task(late_final())
        text = await AudioRecognition._commit_user_turn(rec, audio_detached=False, transcript_timeout=timeout)
        took = loop.time() - t0
        await task
        return text, took

    v5mode.set_active(True)
    text, took = asyncio.run(go(v5mode.commit_timeout_s()))
    assert text.endswith("die Bilder verkleinern.") and took < 0.58   # sofort beim Final, nicht 0,6 s
    text, _ = asyncio.run(go(0.3))
    assert not text.endswith("verkleinern.")                         # Gegenprobe: 0,3 s schneidet ab


def test_fresh_final_commit_does_not_wait():
    """Liegt das Final höchstens 0,5 s zurück, macht livekit sofort weiter (kein Nachwarten)."""
    from livekit.agents.voice.audio_recognition import AudioRecognition

    async def go() -> float:
        rec = _fake_recognition(last_final_ago=0.1)
        loop = asyncio.get_running_loop()
        t0 = loop.time()
        await AudioRecognition._commit_user_turn(rec, audio_detached=False, transcript_timeout=0.6)
        return loop.time() - t0

    assert asyncio.run(go()) < 0.1


def test_v5_after_answer_next_card_not_read_but_shown():
    async def go(v5: bool):
        v5mode.set_active(v5)
        hub, lp, spk, clk = _hub(INHABER, DEV2)
        await _cards(hub, [{"question": "Punkt eins freigeben?"}, {"question": "Punkt zwei freigeben?"}])
        a, said = _agenda(hub, clk, busy=lambda: False)
        a.start()                                    # der Mensch beginnt die Runde
        await _tick(a, clk, 1.0)
        first = list(said)
        a.on_decided(hub.board.by_number(1), speak=False)   # Antwort per Klick
        for _ in range(4):
            await _tick(a, clk, 10.0)
        return first, said[len(first):], hub.board.by_number(2).state, len(lp.sent)

    first, after, state2, sent = asyncio.run(go(True))
    assert first and first[0].startswith("Karte 1 ")
    assert not any(s.startswith("Karte 2 ") for s in after)   # v5: nächste Karte nicht vorgelesen
    assert state2 == "open" and sent > 0                     # sie bleibt offen und angezeigt
    _f, after, _s, _n = asyncio.run(go(False))
    assert any(s.startswith("Karte 2 ") for s in after)       # Positivkontrolle: v4 liest sie vor


def test_v5_layer2_error_never_costs_the_turn(monkeypatch):
    async def go():
        v5mode.set_active(True)
        clock = _Clock()
        _s, agent, h = _handlers(clock)
        await h.on_agent_presence(True, "Claude")
        monkeypatch.setattr(v5graph, "layer2", lambda *a, **k: 1 / 0)
        await h.on_status(_pkt({"doing": "baue den Login"}))
        await _settle()
        return agent.update_instructions.await_args.args[0]

    text = asyncio.run(go())
    assert "[V4-ANBINDUNG]" in text and v5graph.V5_LAYER2_HEAD not in text
