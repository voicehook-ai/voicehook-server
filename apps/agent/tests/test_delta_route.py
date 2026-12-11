"""Delta reicht weiter, wenn er etwas nicht weiß oder nicht kann (deltaroute.py, Produktentscheidung 23.10.2026).

Live-Befund lucid-vivid-nova-Z3WT: Delta direkt angesprochen -> wake none, niemand geweckt, Delta
antwortete selbst; dreimal verwarf der Ausgabefilter "ich leite weiter" (kein Werkzeug dafür).
Geprüft: Haltung im Prompt, Zuständigkeiten im Kontext, ask_agent weckt genau den Richtigen
(Agent bzw. Helfer-Inbox) mit Frage und Gesprächsabschnitt, decision_unclear mit "was unklar ist".
Jeweils mit Positivkontrolle (der Falsche wird nicht geweckt, ohne Parameter wie bisher)."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from livekit.agents import llm as lk_llm

from agent import addressing, bridge, deltaroute
from agent import decisions as dm
from agent import lang as call_lang
from agent import solo as solo_mode
from agent.core import core_normal
from agent.delta_tools import make_tools


@pytest.fixture(autouse=True)
def _de(monkeypatch):  # noqa: ANN001
    monkeypatch.setattr(call_lang, "_current", "de")


# ----- Prompt: Haltung --------------------------------------------------------------------------
def test_prompt_has_honesty_and_route_tool(monkeypatch):  # noqa: ANN001
    de = core_normal("Router")
    assert "Grenzen deines Wissens" in de and "ask_agent" in de and "nie raten" in de
    assert "Ich prüfe das gerade." not in de.split("\n3.")[0]      # alter Satz ohne Wirkung ist weg
    assert "niemanden für ask_agent" in de                         # Wartesatz nur ohne Zuständigen
    assert "Daraus antwortest du selbst" in de                    # stärken, nicht dumm machen
    monkeypatch.setattr(call_lang, "_current", "en")
    en = core_normal("Router")
    assert "limits of what you know" in en and "ask_agent" in en and "never guess" in en
    assert "From these you answer yourself" in en
    monkeypatch.setattr(solo_mode, "first_person", lambda: True)
    assert "ask_agent" in core_normal("Router") and "never guess" in core_normal("Router")
    monkeypatch.setattr(call_lang, "_current", "de")
    assert "ask_agent" in core_normal("Router") and "nie raten" in core_normal("Router")


# ----- Kontext: Zuständigkeiten -----------------------------------------------------------------
def test_responsibility_rows_carry_project_work_and_faq():
    board = {"doing": "baut den Deepgram-Fix", "open": ["Finalize bei Pause", "Tests"],
             "meta": [{"kind": "doing", "item": "Deepgram-Fix",
                       "faq": [{"q": "Wann ist der Fix live?", "a": "nach CI"}]}]}
    row = deltaroute.responsibility_row("jev-dev2", "helper", board, "Voicehook", en=False)
    assert row.startswith("Helfer jev-dev2: Projekt Voicehook")
    assert "arbeitet an: baut den Deepgram-Fix" in row and "offen: Finalize bei Pause, Tests" in row
    assert "vorbereitete Antworten zu: Wann ist der Fix live?" in row
    block = deltaroute.responsibility_block([row, "Agent Router: Projekt Voicehook."], en=False)
    assert block.startswith(" Wer zuständig ist") and "jev-dev2" in block and "Router" in block
    assert deltaroute.responsibility_block([], en=False) == ""          # Positivkontrolle: leer
    hb = deltaroute.responsibility_block([], en=False, helpers_by_project={"Voicehook": ["jev-dev2", "S07"],
                                                                           "Produkt": ["se-refill"]})
    assert "Voicehook: jev-dev2, S07; Produkt: se-refill." in hb and "Helfer jev-dev2" not in hb


# ----- Gesprächsabschnitt -----------------------------------------------------------------------
LINES = [("Inhaber", "Wie ist das Wetter?"), ("Delta", "Sonnig."),
         ("Inhaber", "Jetzt zum Deepgram-Fix: läuft der schon auf Prod?"), ("Delta", "Der Helfer baut ihn."),
         ("Inhaber", "Und wann genau ist er live?")]


def test_excerpt_from_topic_start_or_last_exchange():
    part = deltaroute.excerpt(LINES, "zum Deepgram-Fix")
    assert part == LINES[2:]                                             # ab Themenwechsel
    assert deltaroute.excerpt(LINES, None) == LINES[-2:]                 # Frage + Bezugs-Äußerung
    assert deltaroute.excerpt(LINES, "gibt es nicht") == LINES[-2:]      # nicht gefunden: dito
    short = deltaroute.excerpt(LINES, "Wetter", limit=80)
    assert short[-1] == LINES[-1] and len(short) < len(LINES)            # Älteste fallen zuerst
    assert deltaroute.USER_TURN_MAX == bridge.USER_TURN_MAX


def test_pick_target():
    agents = {"router-1": "Router"}
    helpers = [{"name": "jev-dev2", "key": "mac: jev-dev2", "op": "router-1"}]
    assert deltaroute.pick_target("jev-dev2", agents, helpers) == ("router-1", helpers[0])
    assert deltaroute.pick_target("Router", agents, helpers) == ("router-1", None)
    assert deltaroute.pick_target("dev2", agents, helpers) == ("router-1", helpers[0])   # Teilname
    assert deltaroute.pick_target("Copilot", agents, helpers) == ["Router", "jev-dev2"]  # unbekannt
    assert deltaroute.pick_target(None, agents, []) == ("router-1", None)
    # Ziel falsch geschrieben bzw. leer, Name steht eindeutig in der Frage (Live-Eval 23.10.)
    q = "Warum war der CI-Lauf von jev-dev2 gestern rot?"
    assert deltaroute.pick_target(None, agents, helpers, q) == ("router-1", helpers[0])
    assert deltaroute.pick_target("jevi-dev2", agents, helpers, q) == ("router-1", helpers[0])
    assert deltaroute.pick_target("jevi-dev2", agents, helpers, "Warum rot?") == ["Router", "jev-dev2"]
    assert deltaroute.pick_target("Helfer jev-dev2", agents, helpers) == ("router-1", helpers[0])
    assert deltaroute.pick_target(None, agents, helpers, "Ist genug Speicher frei?") == ("router-1", None)
    two = {"router-1": "Router", "cop-1": "Copilot"}
    assert deltaroute.pick_target(None, two, helpers, "Ist genug Speicher frei?") == ["Router", "Copilot", "jev-dev2"]


# ----- Zustellung: Agent ------------------------------------------------------------------------
def _session(identity: str, *, data_channel: bool = False) -> SimpleNamespace:
    return SimpleNamespace(identity=identity, label=identity, data_channel=data_channel,
                           room=SimpleNamespace(remote_participants={}))


def test_route_payload_wakes_only_the_agent():
    p = deltaroute.route_payload(op="router-1", label="Router", question="Wann ist der Fix live?",
                                 why="Router kennt den Deploy", part=LINES[-2:], helper=None, en=False)
    assert p["routed_by_delta"] and p["final"] and p["role"] == "user"
    assert p["wake"] == {"scope": "agents", "ids": ["router-1"], "helper": ""}
    assert "Wann ist der Fix live?" in p["text"] and "Und wann genau ist er live?" in p["text"]
    assert p["delta_route"]["excerpt"][-1] == {"who": "Inhaber", "text": "Und wann genau ist er live?"}
    mine = bridge.address_fields(_session("router-1"), p["text"], payload=p)
    assert mine["addressed_to_you"] is True and mine["routed_by_delta"] is True and mine["wake_you"]
    other = bridge.address_fields(_session("copilot-1"), p["text"], payload=p)
    assert other["addressed_to_you"] is False and "routed_by_delta" not in other   # Positivkontrolle
    assert addressing.wakes_data_channel(p, "router-1") is True                     # DC-Weiche weckt
    assert addressing.wakes_data_channel(p, "copilot-1") is False
    ev = bridge.user_turn_event(p)
    assert ev["delta_route"]["question"] == "Wann ist der Fix live?"


def test_route_payload_helper_goes_to_its_inbox():
    h = {"name": "jev-dev2", "key": "mac: jev-dev2", "op": "router-1"}
    p = deltaroute.route_payload(op="router-1", label="jev-dev2", question="Wann ist der Fix live?",
                                 why=None, part=LINES[-2:], helper=h, en=False)
    assert p["to_kind"] == "helper" and p["wake"] == {"scope": "helper", "ids": ["router-1"],
                                                      "helper": "mac: jev-dev2"}
    s = bridge.Session.__new__(bridge.Session)
    s.relay_inbox = {}
    s.relay_inbox_put = lambda key, ev: s.relay_inbox.setdefault(key, []).append(ev)
    s.relay_helper_key = lambda name, key, op: key if name == "jev-dev2" else None
    assert s.relay_user_turn(p) == "mac: jev-dev2"
    got = s.relay_inbox["mac: jev-dev2"][-1]
    assert got["type"] == "user_turn" and "Wann ist der Fix live?" in got["text"]
    assert [e["text"] for e in got["delta_route"]["excerpt"]] == ["Der Helfer baut ihn.", "Und wann genau ist er live?"]
    q = dict(p, to=["anderer"], to_key="mac: anderer")                  # Positivkontrolle
    assert s.relay_user_turn(q) is None


# ----- Werkzeug ask_agent über den Relay (gemockter Tool-Call) ----------------------------------
async def _relay(owner: bool, transport: str | None = None):  # noqa: ANN202
    from unittest.mock import AsyncMock, MagicMock

    from agent.relay import RelayAgent, build_relay_handlers
    from agent.tests.test_status_takt import CL, Clock, TaktSession

    room = MagicMock()
    room.local_participant.publish_data = AsyncMock()
    attrs = {"vh.role": "agent", "vh.name": "Claude", **({"vh.owner_agent": "1"} if owner else {}),
             **({"vh.transport": transport} if transport else {})}
    room.remote_participants = {CL: SimpleNamespace(identity=CL, name=CL, attributes=attrs)}
    agent = RelayAgent(instructions="x", speakers=None)
    agent.update_instructions = AsyncMock()
    agent._test_room = room
    session = TaktSession()
    session.agent_state = "listening"
    h = build_relay_handlers(session, agent, room=room, say_quiet=0.01, hold_s=30, clock=Clock())
    await h.on_agent_presence(True, "Claude", operators=[CL])
    return agent, h, CL


def _talk(agent, lines) -> None:  # noqa: ANN001
    for role, text in lines:
        agent._chat_ctx.items.append(lk_llm.ChatMessage(role=role, content=[text]))


TALK = (("user", "Jetzt zum Deploy: ist 0.25 schon draußen?"), ("assistant", "Claude baut noch."),
        ("user", "Und wann ist es auf PyPI?"))


@pytest.mark.asyncio
async def test_ask_agent_tool_publishes_to_responsible_agent():
    agent, _h, CL = await _relay(owner=True)
    _talk(agent, TALK)
    tools = {t.id: t for t in make_tools({"agent": agent})}
    out = await tools["ask_agent"](question="Wann ist 0.25 auf PyPI?", to="Claude", why="baut das Release",
                                   topic_start="Jetzt zum Deploy")
    assert out == "Gebe ich an Claude weiter."
    pub = agent_room_published(agent)
    assert len(pub) == 1
    payload, kw = pub[0]
    assert kw["topic"] == "transcript" and kw["destination_identities"] == [CL]
    assert payload["routed_by_delta"] and payload["addressed_ids"] == [CL]
    assert [e["text"] for e in payload["delta_route"]["excerpt"]] == [t for _r, t in TALK]   # eigener Agent
    assert payload["delta_route"]["why"] == "baut das Release"
    # unbekanntes Ziel: nichts gesendet, Delta bekommt die gültigen Namen (Positivkontrolle)
    out = await tools["ask_agent"](question="x?", to="Copilot")
    assert out.startswith("Kein eindeutiges Ziel") and "Claude" in out
    assert len(agent_room_published(agent)) == 1


@pytest.mark.asyncio
async def test_guest_agent_gets_no_excerpt_and_only_when_named():
    """Karte 39: Gast (kein vh.owner_agent="1") bekommt nie Gesprächsinhalt; nur die Frage, und nur
    wenn der Nutzer ihn ausdrücklich nennt. Fehlt das Attribut, gilt jeder als Gast."""
    agent, _h, _cl = await _relay(owner=False)
    _talk(agent, TALK)
    tools = {t.id: t for t in make_tools({"agent": agent})}
    out = await tools["ask_agent"](question="Wann ist 0.25 auf PyPI?", to="Claude", why="baut das Release",
                                   topic_start="Jetzt zum Deploy")
    assert out.startswith("Nicht gesendet") and agent_room_published(agent) == []
    _talk(agent, (("user", "Claude, wann ist 0.25 auf PyPI?"),))         # ausdrücklich an Claude
    out = await tools["ask_agent"](question="Wann ist 0.25 auf PyPI?", to="Claude", why="baut das Release",
                                   topic_start="Jetzt zum Deploy")
    assert out == "Gebe ich an Claude weiter."
    (payload, _kw), = agent_room_published(agent)
    assert payload["delta_route"]["excerpt"] == [] and "why" not in payload["delta_route"]
    assert "Jetzt zum Deploy" not in payload["text"] and "Claude baut noch" not in payload["text"]
    assert "Wann ist 0.25 auf PyPI?" in payload["text"]


@pytest.mark.asyncio
async def test_owner_check_for_helpers_needs_both_flags():
    agent, h, CL = await _relay(owner=True)
    assert agent.operator_target_is_owner(CL) is True
    await h.on_status(SimpleNamespace(data=json.dumps({"sub": "mac: jev-dev2", "doing": "x"}).encode(),
                                      participant=SimpleNamespace(identity=CL)))
    assert agent.operator_target_is_owner(CL, "mac: jev-dev2") is False       # Helfer ohne Markierung
    await h.on_status(SimpleNamespace(data=json.dumps({"sub": "mac: jev-dev2", "doing": "x",
                                                       "owner_agent": "1"}).encode(),
                                      participant=SimpleNamespace(identity=CL)))
    # selbst gemeldetes Board-Feld zählt nie (Helfer könnte sich sonst selbst zum eigenen erklären)
    assert agent.operator_target_is_owner(CL, "mac: jev-dev2") is False
    guest, _h2, cl2 = await _relay(owner=False)
    assert guest.operator_target_is_owner(cl2) is False                      # Positivkontrolle: Gast
    assert guest.operator_target_is_owner(None) is False


def agent_room_published(agent) -> list[tuple[dict, dict]]:  # noqa: ANN001
    room = agent._test_room
    out = []
    for c in room.local_participant.publish_data.await_args_list:
        if c.kwargs.get("topic") == "transcript" and c.kwargs.get("destination_identities"):
            out.append((json.loads(c.kwargs["payload"].decode()), c.kwargs))
    return out


def test_tool_list_has_ask_agent():
    assert [t.id for t in make_tools({})][:3] == ["ui", "decision_unclear", "ask_agent"]


# ----- decision_unclear mit "was unklar ist" ----------------------------------------------------
@pytest.mark.asyncio
async def test_unclear_with_what_reaches_author_and_without_stays_as_before():
    from agent.tests.test_decisions import _PEERS, _hub, _rpc

    hub, lp = _hub(*_PEERS.values())
    out = await _rpc(hub, "dev2-bridge", {"question": "Release jetzt?", "sender": "mac: wt-cli"})
    n = out["number"]
    await hub.unclear(n, "inhaber", what="Welches Release ist gemeint?",
                      excerpt=[("Inhaber", "Nummer eins, welches Release?")])
    ev = [o for t, o, _d in lp.sent if t == dm.TOPIC_EVENT][-1]
    assert ev["unclear_what"] == "Welches Release ist gemeint?"
    assert ev["excerpt"] == [{"who": "Inhaber", "text": "Nummer eins, welches Release?"}]
    assert "Unklar ist: Welches Release ist gemeint?" in ev["answer"]
    nxt = bridge.decision_event(ev)
    assert nxt["unclear_what"] == "Welches Release ist gemeint?" and "Unklar ist" in nxt["text"]
    s = bridge.Session.__new__(bridge.Session)
    s.relay_meta = {}
    hd = s.helper_decision_event("mac: wt-cli", nxt)
    assert hd["unclear_what"] == "Welches Release ist gemeint?" and hd["excerpt"]
    # ohne what: wie bisher (Positivkontrolle)
    await hub.unclear(n, "inhaber")
    ev = [o for t, o, _d in lp.sent if t == dm.TOPIC_EVENT][-1]
    assert ev["answer"] == "Inhaber versteht #1 nicht, bitte einfacher neu stellen."
    assert "unclear_what" not in ev and "excerpt" not in ev


@pytest.mark.asyncio
async def test_unclear_tool_passes_what():
    seen = []

    async def _unclear(n, what=None, topic_start=None):  # noqa: ANN001, ANN202
        seen.append((n, what, topic_start))
        return "ok"
    agent = SimpleNamespace(operator_decision_unclear=_unclear)
    tools = {t.id: t for t in make_tools({"agent": agent})}
    assert await tools["decision_unclear"](number=2, what="welches Release", topic_start="Nummer zwei") == "ok"
    assert await tools["decision_unclear"](number=3) == "ok"
    assert seen == [(2, "welches Release", "Nummer zwei"), (3, None, None)]


def test_ask_line_passes_output_filters():
    """Der Satz nach dem Weiterreichen darf nicht im Ausgabefilter hängen bleiben (Live: dreimal
    invented:forward verworfen) und ist kein gedrosselter Wartesatz. Seit 05.11. "Gebe ich an X
    weiter." (Inhaber): geht durch, weil ask_agent ihn eben zurückgegeben hat (handoff_ok)."""
    from agent.conversation import says_cannot, says_no_info
    from agent.core import is_wait_line
    from agent.outfilter import SpeechFilter, invented_kinds

    for en in (False, True):
        line = deltaroute.ask_line("jev-dev2", en)
        assert "jev-dev2" in line
        assert not says_cannot(line) and not says_no_info(line)
        assert not is_wait_line(line)
        f = SpeechFilter(allow_wait=lambda: False, on_wait=lambda: None, on_content=lambda: None,
                         handoff_ok=lambda s, line=line: s == line)
        assert (f.feed(line + " ") + f.flush()).strip() == line
    assert invented_kinds("Ich leite das an jev-dev2 weiter.")          # Positivkontrolle


# ----- Kürzen nie mitten im Wort (Produktentscheidung 23.10.) -----------------------------------------------
def test_cut_words_never_mid_word():
    from agent.activity import LINE_MAX, _clean
    from agent.textfix import cut_words

    text = "Sinnvoll unterscheiden, ob eine normale Frage Denkbudget braucht oder nicht " * 4
    words = set(text.replace(",", " ").split())
    for out, n in ((cut_words(text, 120), 120), (_clean(text), LINE_MAX)):
        assert len(out) <= n and out.endswith("…")
        assert text.startswith(out[:-1])                               # nur hinten gekürzt
        assert all(w in words for w in out[:-1].replace(",", " ").split())   # nur ganze Wörter
    assert text[:120][-1] != " "                                       # Positivkontrolle: [:120] träfe mitten ins Wort
    assert text[:120].split()[-1] not in words
    assert cut_words("kurz", 120) == "kurz"


JOIN = "[System] Nina · claude-opus-5-5 (Agent) ist dem Call beigetreten. Nicht vorlesen, nicht darauf antworten."


@pytest.mark.parametrize("q", [JOIN, "  [System] Bodo (Agent) hat den Call verlassen."])
def test_systemzeile_ist_keine_frage(q):
    assert deltaroute.system_line_rule(q) == "marker"


def test_systemzeile_ohne_marker_nur_bei_treffer_im_verlauf():
    q = "Nina · claude-opus-5-5 (Agent) ist dem Call beigetreten."
    assert deltaroute.system_line_rule(q) is None                       # ohne Verlauf: durchlassen
    assert deltaroute.system_line_rule(q, [JOIN]) == "ctx_match"
    assert deltaroute.system_line_rule("Was macht Nina gerade?", [JOIN]) is None


@pytest.mark.parametrize("q", ["Ich hab noch keine Karte mit dem Link, kannst du das prüfen?",
                               # Messung 11.11. (echte Call-Zeile, Inhaber) und Review #929
                               "Jemand hat den Call verlassen, steht hier.", "Warum hat Bodo den Call verlassen?",
                               "Bodo hat den Call verlassen, kannst du ihm die Zusammenfassung schicken?",
                               "Ist Nina dem Call beigetreten?", "Die Zahlen bitte nicht vorlesen, schick sie mir als Karte.",
                               "[Kontext] ist mein Wort, schau mal", "Do not read it out, just send it."])
def test_echte_frage_ist_keine_systemzeile(q):
    assert not deltaroute.is_system_line(q, [JOIN])


@pytest.mark.asyncio
async def test_systemzeile_wird_nicht_weitergegeben(caplog):
    """Live 10.11. (calm-lucid-cobalt-JP8W, Nina): Delta gab eine Beitritts-Systemzeile als Frage der Person weiter."""
    agent, _h, _cl = await _relay(owner=True)
    tools = {t.id: t for t in make_tools({"agent": agent})}
    with caplog.at_level("INFO"):
        out = await tools["ask_agent"](question="[System] Nina (Agent) ist dem Call beigetreten. Nicht vorlesen.",
                                       to="Claude")
    assert out.startswith("Nicht gesendet: Das ist eine Systemzeile") and "formuliere sie neu" in out
    assert agent_room_published(agent) == []
    assert "regel=marker" in caplog.text and "anzahl=1" in caplog.text


@pytest.mark.asyncio
async def test_gast_plus_beitrittszeile_nicht_gesendet():
    """Review #929 (2): die Beitrittszeile zählte als letzter Satz der Person und nannte den Gast,
    damit war die Gast-Sperre umgehbar."""
    agent, _h, _cl = await _relay(owner=False)
    _talk(agent, (("user", "Wie weit ist der Export?"),
                  ("user", "[System] Claude (Agent) ist dem Call beigetreten. Nicht vorlesen, nicht darauf antworten.")))
    tools = {t.id: t for t in make_tools({"agent": agent})}
    out = await tools["ask_agent"](question="Wie weit ist der Export?", to="Claude")
    assert out.startswith("Nicht gesendet: Claude ist ein Gast-Agent") and agent_room_published(agent) == []


def test_weitergabe_text_je_empfaenger():
    t = deltaroute.route_text("Wie weit ist der Deploy?", None, [], en=False)
    assert "tell-delta" in t and "per say" not in t                      # eigener CLI-Agent
    t = deltaroute.route_text("Wie weit ist der Deploy?", None, [], en=False, tell=False)
    assert "per say" in t and "tell-delta" not in t                      # Gast, MCP, Bridge


@pytest.mark.asyncio
async def test_gast_bekommt_say_text():
    agent, _h, _cl = await _relay(owner=False)
    _talk(agent, (("user", "Claude, wie weit ist der Export?"),))
    tools = {t.id: t for t in make_tools({"agent": agent})}
    assert await tools["ask_agent"](question="Wie weit ist der Export?", to="Claude") == "Gebe ich an Claude weiter."
    (payload, _kw), = agent_room_published(agent)
    assert "per say" in payload["text"] and "tell-delta" not in payload["text"]


@pytest.mark.asyncio
@pytest.mark.parametrize("transport,tell", [("cli", True), ("bridge", False), ("mcp", False), (None, False)])
async def test_antwortweg_nach_signiertem_transport(transport, tell):
    """Review #929: tell-delta nur bei vh.transport=cli (vom Server signiert). Eigener Bridge-Agent mit
    eigener Identität (ohne "-bridge-") und MCP bekommen say."""
    agent, _h, _cl = await _relay(owner=True, transport=transport)
    tools = {t.id: t for t in make_tools({"agent": agent})}
    assert await tools["ask_agent"](question="Wie weit ist der Export?", to="Claude") == "Gebe ich an Claude weiter."
    (payload, _kw), = agent_room_published(agent)
    assert ("tell-delta" in payload["text"]) is tell and ("per say" in payload["text"]) is (not tell)


@pytest.mark.asyncio
@pytest.mark.parametrize("attrs,want", [({"vh.owner": "1"}, True), ({"vh.name": "Inhaber"}, False)])
async def test_weitergabe_traegt_speaker_owner_aus_signiertem_attribut(attrs, want):
    """#928 (Nina/Team 10.11.): Kunden-Agenten nehmen eine Weitergabe nur vom Besitzer an. Delta schreibt
    speaker_owner aus dem signierten vh.owner des sprechenden Menschen, nie aus Name; sonst false."""
    from unittest.mock import AsyncMock, MagicMock

    from agent.relay import RelayAgent, build_relay_handlers
    from agent.tests.test_status_takt import CL, Clock, TaktSession

    room = MagicMock()
    room.local_participant.publish_data = AsyncMock()
    room.remote_participants = {CL: SimpleNamespace(identity=CL, name=CL, attributes={
        "vh.role": "agent", "vh.name": "Claude", "vh.owner_agent": "1"})}
    agent = RelayAgent(instructions="x", speakers=None)
    agent.update_instructions = AsyncMock()
    agent._test_room = room
    session = TaktSession()
    session.agent_state = "listening"
    session._room_io = SimpleNamespace(linked_participant=SimpleNamespace(identity="oli", attributes=attrs))
    # Review #928 (5): Wert kommt aus dem letzten finalen Nutzer-Turn (Worker), nicht vom Teilnehmer
    agent.last_final_speaker_owner = want
    h = build_relay_handlers(session, agent, room=room, say_quiet=0.01, hold_s=30, clock=Clock())
    await h.on_agent_presence(True, "Claude", operators=[CL])
    _talk(agent, TALK)
    tools = {t.id: t for t in make_tools({"agent": agent})}
    out = await tools["ask_agent"](question="Wann ist 0.25 auf PyPI?", to="Claude", why="baut", topic_start="Jetzt")
    assert out == "Gebe ich an Claude weiter."
    payload, _kw = agent_room_published(agent)[-1]
    assert payload["speaker_owner"] is want
    agent.last_final_speaker_owner = False      # Teilnehmer trägt vh.owner, letzter Turn war aber kein Besitzer
    await tools["ask_agent"](question="Wann ist 0.25 auf PyPI?", to="Claude", why="baut", topic_start="Jetzt")
    assert agent_room_published(agent)[-1][0]["speaker_owner"] is False


# ----- Gast ohne Namensnennung: einmal der Hinweis, nie wieder das Angebot (Live 04.12., ember-vivid-solid-MZFD) -----
# Mitschrift: Delta "Soll ich Ilka fragen, ...?" / Inhaber "Ja, bitte." / nicht gesendet / Delta fragt erneut.
SCHLEIFE_0412 = (("user", "Was ist der eigentliche Bottleneck, den wir für Entwickler lösen müssen?"),
                 ("assistant", "Wollen wir Claude fragen, wie er das größte Bottleneck für Entwickler einschätzt?"),
                 ("user", "Ja, bitte."))


@pytest.mark.asyncio
async def test_gast_ohne_namen_hinweis_statt_angebot(caplog):
    agent, _h, _cl = await _relay(owner=False)
    _talk(agent, SCHLEIFE_0412)
    tools = {t.id: t for t in make_tools({"agent": agent})}
    with caplog.at_level("INFO"):
        out = await tools["ask_agent"](question="Was ist das größte Bottleneck für Entwickler?", to="Claude")
    assert agent_room_published(agent) == []                              # Sperre bleibt hart
    assert out.startswith("Nicht gesendet: Claude ist ein Gast-Agent")
    assert "Biete nie wieder an, Claude zu fragen" in out and "ein Ja ohne den Namen scheitert genauso" in out
    assert '"Claude ist als Gast im Call. Sprich Claude direkt mit Namen an, dann kommt deine Frage an."' in out
    assert "hinweis=erstmals anzahl=1" in caplog.text
    # zweites "Ja" ohne Namen: weiter nicht gesendet, Satz nicht wiederholen, Angebots-Verbot bleibt
    _talk(agent, (("assistant", "Claude ist als Gast im Call."), ("user", "Ja, mach das bitte.")))
    with caplog.at_level("INFO"):
        out2 = await tools["ask_agent"](question="Was ist das größte Bottleneck für Entwickler?", to="Claude")
    assert agent_room_published(agent) == []
    assert "Biete nie wieder an, Claude zu fragen" in out2 and "wiederhole das nicht" in out2
    assert "ist als Gast im Call. Sprich" not in out2
    assert "hinweis=schon gesagt anzahl=2" in caplog.text


@pytest.mark.asyncio
async def test_gast_mit_namen_wird_weiter_gesendet():
    agent, _h, CL = await _relay(owner=False)
    _talk(agent, SCHLEIFE_0412 + (("user", "Claude, was ist das größte Bottleneck für Entwickler?"),))
    tools = {t.id: t for t in make_tools({"agent": agent})}
    out = await tools["ask_agent"](question="Was ist das größte Bottleneck für Entwickler?", to="Claude")
    pub = agent_room_published(agent)
    assert not out.startswith("Nicht gesendet") and len(pub) == 1
    assert pub[0][1]["destination_identities"] == [CL]


def test_gast_hinweis_englisch_und_vorname():
    t = deltaroute.guest_hint("[R] 🛡️ Bodo · Head of Infrastructure", en=True)
    assert t.startswith("Not sent: [R] 🛡️ Bodo · Head of Infrastructure is a guest agent")
    assert "Never offer or ask again whether you should ask Bodo" in t
    assert '"Bodo is in the call as a guest. Address Bodo directly by name and your question gets there."' in t
    again = deltaroute.guest_hint("Bodo", en=True, again=True)
    assert "do not repeat that" in again and "in the call as a guest" not in again
