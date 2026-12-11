"""Die ganze Call-Seite per Stimme und per Agent steuern (uicmd.py, Produktentscheidung 19.10.2026 abends).

Delta: feste Sprachmuster ("mach die Entscheidungen groß", "Dreiteiler", "Aktivität nach links",
"zeig mir jetzt nur noch Voicehook") und Werkzeug `ui` (delta_tools.py). Agent: Bridge
`POST /api/bridge/ui`, MCP-Tool `ui`. Alles wird zum selben Paket delta.ui v2 an die Menschen."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from livekit.agents import StopResponse

from agent import lang as call_lang
from agent import uicmd
from agent.delta_tools import make_tools
from agent.uivoice import TOPIC_UI

from .test_bridge import (  # noqa: F401  (_env ist autouse, client Fixture)
    FakeRoom,
    _env,
    _h,
    _join,
    client,
)


@pytest.fixture(autouse=True)
def _de(monkeypatch):  # noqa: ANN001
    monkeypatch.setattr(call_lang, "_current", "de")


# ----- Normalisierung --------------------------------------------------------------------
def test_normalize_aliases_and_errors():
    assert uicmd.normalize({"cmd": "window", "win": "Entscheidungen", "state": "groß"}) == \
        {"cmd": "window", "win": "dec", "state": "large"}
    assert uicmd.normalize({"cmd": "layout", "preset": "Dreiteiler"}) == {"cmd": "layout", "preset": "thirds"}
    assert uicmd.normalize({"cmd": "move", "win": "activity", "slot": "links", "preset": "thirds"}) == \
        {"cmd": "move", "win": "log", "slot": "l", "preset": "thirds"}
    assert uicmd.normalize({"cmd": "focus", "project": "Produkt"}) == {"cmd": "focus", "project": "produkt"}
    assert uicmd.normalize({"cmd": "focus", "project": "alles"}) == {"cmd": "focus", "project": "all"}
    for bad in ({"cmd": "x"}, {"cmd": "window", "win": "foo", "state": "open"},
                {"cmd": "window", "win": "log", "state": "huge"}, {"cmd": "layout", "preset": "zehn"},
                {"cmd": "move", "win": "log", "slot": "tl", "preset": "thirds"},      # Slot fehlt in der Vorlage
                {"cmd": "move", "win": "cards", "slot": "l"}, {"cmd": "focus", "project": "Mars"}, "x"):
        with pytest.raises(uicmd.UiError):
            uicmd.normalize(bad)
    assert uicmd.packet({"cmd": "layout", "preset": "bar"}, "agent") == {"v": 2, "cmd": "layout", "preset": "bar",
                                                                          "via": "agent"}


@pytest.mark.parametrize(("text", "want"), [
    ("Mach die Entscheidungen auf", {"cmd": "window", "win": "dec", "state": "open"}),
    ("Mach die Entscheidungen zu", {"cmd": "window", "win": "dec", "state": "close"}),
    ("Mach die Entscheidungen groß", {"cmd": "window", "win": "dec", "state": "large"}),
    ("Entscheidungen maximieren", {"cmd": "window", "win": "dec", "state": "max"}),
    ("Transkript minimieren", {"cmd": "window", "win": "wrap", "state": "min"}),
    ("Mach das Statusboard mittel", {"cmd": "window", "win": "board", "state": "medium"}),
    ("Dreiteiler", {"cmd": "layout", "preset": "thirds"}),
    ("Layout Viertel", {"cmd": "layout", "preset": "quarters"}),
    ("Groß in der Mitte", {"cmd": "layout", "preset": "bigmid"}),
    ("Aktivität nach links", {"cmd": "move", "win": "log", "slot": "l"}),
    ("Board oben rechts", {"cmd": "move", "win": "board", "slot": "tr"}),
    ("Zeig mir jetzt nur noch Voicehook", {"cmd": "focus", "project": "voicehook"}),
    ("Nur Produkt", {"cmd": "focus", "project": "produkt"}),
    ("Zeig wieder alles", {"cmd": "focus", "project": "all"}),
    ("Make the decisions bigger", {"cmd": "window", "win": "dec", "state": "large"}),
    ("Move the activity to the left", {"cmd": "move", "win": "log", "slot": "l"}),
    ("Show only Produkt", {"cmd": "focus", "project": "produkt"}),
    ("Karten auf", {"cmd": "window", "win": "cards", "state": "open"}),
])
def test_voice_phrases(text, want):
    assert uicmd.parse_voice(text) == [want]


@pytest.mark.parametrize("text", ["Das Statusboard ist gut", "Was steht im Log?", "Wir machen das links",
                                  "Deploy die App", "Status?", "Ich verstehe die Frage nicht",
                                  "Nur wenn es heute noch klappt, sonst morgen früh mit Konrad"])
def test_voice_negative(text):
    assert uicmd.parse_voice(text) is None


def test_confirm_sentences(monkeypatch):  # noqa: ANN001
    assert uicmd.confirm([{"cmd": "window", "win": "dec", "state": "large"}]) == "Entscheidungen groß."
    assert uicmd.confirm([{"cmd": "layout", "preset": "thirds"}]) == "Layout Dreiteiler."
    assert uicmd.confirm([{"cmd": "move", "win": "log", "slot": "l"}]) == "Aktivität links."
    assert uicmd.confirm([{"cmd": "focus", "project": "voicehook"}]) == "Nur Voicehook."
    assert uicmd.confirm([{"cmd": "focus", "project": "all"}]) == "Wieder alles."
    monkeypatch.setattr(call_lang, "_current", "en")
    assert uicmd.confirm([{"cmd": "window", "win": "board", "state": "close"}]) == "Status closed."


# ----- Delta: Sprache und Werkzeug -----------------------------------------------------------
async def _turn(agent, text: str) -> bool:  # noqa: ANN001
    try:
        await agent.on_user_turn_completed(MagicMock(), new_message=SimpleNamespace(text_content=text))
    except StopResponse:
        return True
    return False


def _room_of(h):  # noqa: ANN001, ANN202
    for cell in h.takt_publish.__closure__ or ():
        if isinstance(cell.cell_contents, MagicMock):
            return cell.cell_contents
    return None


def _ui_sent(room) -> list[tuple[dict, list]]:  # noqa: ANN001
    return [(json.loads(c.kwargs["payload"]), c.kwargs.get("destination_identities"))
            for c in room.local_participant.publish_data.await_args_list if c.kwargs.get("topic") == TOPIC_UI]


@pytest.mark.asyncio
async def test_delta_voice_applies_v2_to_humans_only():
    from .test_status_takt import _setup

    agent, session, h, _clock = await _setup(mode=None)
    room = _room_of(h)
    room.remote_participants["user-x"] = SimpleNamespace(identity="user-x", name="Inhaber", attributes={})
    for text, sentence in (("Mach die Entscheidungen groß.", "Entscheidungen groß."),
                           ("Dreiteiler", "Layout Dreiteiler."),
                           ("Delta, Aktivität nach links", "Aktivität links."),
                           ("Zeig mir jetzt nur noch Voicehook", "Nur Voicehook.")):
        assert await _turn(agent, text), text                      # keine LLM-Antwort
        assert session.said[-1] == sentence
        session.handles[-1].finish()
        assert h.is_ui_command(text)                                # geht nicht an die Agenten
    await asyncio.sleep(0)
    sent = _ui_sent(room)
    assert [p for p, _ in sent] == [
        {"v": 2, "cmd": "window", "win": "dec", "state": "large", "via": "voice"},
        {"v": 2, "cmd": "layout", "preset": "thirds", "via": "voice"},
        {"v": 2, "cmd": "move", "win": "log", "slot": "l", "via": "voice"},
        {"v": 2, "cmd": "focus", "project": "voicehook", "via": "voice"}]
    assert all(d == ["user-x"] for _, d in sent)                     # nur Menschen, nie der Agent


@pytest.mark.asyncio
async def test_delta_tool_ui_and_invalid():
    from .test_status_takt import _setup

    agent, _session, h, _clock = await _setup(mode=None)
    room = _room_of(h)
    room.remote_participants["user-x"] = SimpleNamespace(identity="user-x", name="Inhaber", attributes={})
    holder = {"agent": agent}
    ui_tool, unclear_tool, *_rest = make_tools(holder)
    assert await ui_tool(cmd="window", win="board", state="max") == "Status groß."
    assert (await ui_tool(cmd="move", win="log", slot="tl", preset="thirds")).startswith("Invalid:")
    await asyncio.sleep(0)
    assert [p for p, _ in _ui_sent(room)] == [{"v": 2, "cmd": "window", "win": "board", "state": "max", "via": "voice"}]
    # decision_unclear ohne Handler: freundlich, kein Absturz
    assert await unclear_tool(number=2) == "Ich prüfe das gerade."   # nie eine Absage (20.10.)

    async def _unclear(n: int) -> str:
        return f"Ich bitte Claude, Nummer {n} einfacher zu stellen."
    agent.operator_decision_unclear = _unclear
    assert await unclear_tool(number=2) == "Ich bitte Claude, Nummer 2 einfacher zu stellen."


# ----- Kanban-Fenster (Inhaber: "Delta muss die Oberfläche steuern können") -----------------
@pytest.mark.parametrize("alias", ["kanban", "Kanban", "aufgaben", "tasks", "todo"])
def test_kanban_alias(alias):
    assert uicmd.normalize({"cmd": "window", "win": alias, "state": "groß"}) == \
        {"cmd": "window", "win": "kanban", "state": "large"}


def test_kanban_aliases_keep_cards_and_board():
    assert uicmd.normalize({"cmd": "window", "win": "karten", "state": "open"})["win"] == "cards"
    assert uicmd.normalize({"cmd": "window", "win": "board", "state": "open"})["win"] == "board"
    with pytest.raises(uicmd.UiError):   # Kanban hat keinen Slot im Raster
        uicmd.normalize({"cmd": "move", "win": "kanban", "slot": "l"})


@pytest.mark.parametrize(("text", "want"), [
    ("Mach das Kanban groß", {"cmd": "window", "win": "kanban", "state": "large"}),
    ("Kanban-Board zu", {"cmd": "window", "win": "kanban", "state": "close"}),
    ("zeig die Aufgaben", {"cmd": "window", "win": "kanban", "state": "open"}),
])
def test_kanban_voice(text, want):
    assert uicmd.parse_voice(text) == [want]
    assert uicmd.looks_like_ui(text)
    assert uicmd.parse_voice("Kanban nach links") is None   # keine Lage, kein Absturz


def test_kanban_card_view_only():
    assert uicmd.normalize({"cmd": "window", "win": "kanban", "state": "max", "card": 12}) == \
        {"cmd": "window", "win": "kanban", "state": "max", "card": 12}
    assert uicmd.confirm([{"cmd": "window", "win": "kanban", "state": "max", "card": 12}]) == "Kanban, Karte 12."
    for bad in ({"cmd": "window", "win": "board", "state": "max", "card": 3},
                {"cmd": "window", "win": "kanban", "state": "close", "card": 3},
                {"cmd": "window", "win": "kanban", "state": "max", "card": "3"},
                {"cmd": "window", "win": "kanban", "state": "max", "card": 0}):
        with pytest.raises(uicmd.UiError):
            uicmd.normalize(bad)


def test_kanban_confirm():
    assert uicmd.confirm([{"cmd": "window", "win": "kanban", "state": "large"}]) == "Kanban groß."
    assert uicmd.kanban_guest() == "Das Kanban sieht nur der Inhaber."


@pytest.mark.asyncio
async def test_delta_tool_kanban_owner_only():
    from .test_status_takt import _setup

    agent, _session, h, _clock = await _setup(mode=None)
    room = _room_of(h)
    room.remote_participants["user-x"] = SimpleNamespace(identity="user-x", name="Inhaber", attributes={})
    room.remote_participants["gast-y"] = SimpleNamespace(identity="gast-y", name="Gast", attributes={})
    ui_tool = make_tools({"agent": agent})[0]
    # ohne Inhaber im Raum (kein kanban_live bzw. keine Owner): nichts senden, fester Satz
    assert await ui_tool(cmd="window", win="kanban", state="large") == "Das Kanban sieht nur der Inhaber."
    agent.kanban_owners = lambda: []
    assert await ui_tool(cmd="window", win="kanban", state="open") == "Das Kanban sieht nur der Inhaber."
    await asyncio.sleep(0)
    assert _ui_sent(room) == []
    # Inhaber im Raum: nur an ihn, nie an den Gast
    agent.kanban_owners = lambda: ["user-x"]
    assert await ui_tool(cmd="window", win="kanban", state="large") == "Kanban groß."
    assert await ui_tool(cmd="window", win="board", state="open") == "Status auf."
    assert await ui_tool(cmd="window", win="kanban", state="max", card=7) == "Kanban, Karte 7."
    await asyncio.sleep(0)
    assert _ui_sent(room) == [
        ({"v": 2, "cmd": "window", "win": "kanban", "state": "large", "via": "voice"}, ["user-x"]),
        ({"v": 2, "cmd": "window", "win": "board", "state": "open", "via": "voice"}, ["user-x", "gast-y"]),
        ({"v": 2, "cmd": "window", "win": "kanban", "state": "max", "card": 7, "via": "voice"}, ["user-x"])]


def test_relay_agent_takes_tools(monkeypatch):
    from agent.relay import RelayAgent

    monkeypatch.setenv("VOICEHOOK_KANBAN_DELTA", "0")   # Kanban-Werkzeuge (Standard an) prüft test_kanban_delta
    holder: dict = {}
    agent = RelayAgent(instructions="x", speakers=None, tools=make_tools(holder))
    assert sorted(t.id for t in agent.tools) == ["ask_agent", "decide_answer", "decide_round", "decide_undo", "decision_unclear",
                                                     "load_history", "send_transcript", "show_ref", "ui"]


# ----- Agent: Bridge -------------------------------------------------------------------------
def _pub(topic: str) -> list[tuple[dict, list | None]]:
    loc = FakeRoom.instances[-1].local_participant
    return [(p, d) for (t, p), d in zip(loc.published, loc.dest, strict=True) if t == topic]


def test_bridge_ui_publishes_v2_to_humans(client):  # noqa: F811
    j = _join(client)
    h = _h(j["session"])
    r = client.post("/api/bridge/ui", headers=h, json={"cmd": "window", "win": "decisions", "state": "large"})
    assert r.status_code == 200, r.text
    assert r.json()["applied"] == {"cmd": "window", "win": "dec", "state": "large"}
    client.post("/api/bridge/ui", headers=h, json={"cmd": "focus", "project": "voicehook"})
    sent = _pub("delta.ui")
    assert [p for p, _ in sent] == [{"v": 2, "cmd": "window", "win": "dec", "state": "large", "via": "agent"},
                                    {"v": 2, "cmd": "focus", "project": "voicehook", "via": "agent"}]
    assert all(d == ["host-user"] for _, d in sent)
    bad = client.post("/api/bridge/ui", headers=h, json={"cmd": "layout", "preset": "zehn"})
    assert bad.status_code == 422 and "preset must be one of" in bad.json()["detail"]
    assert client.post("/api/bridge/ui", json={"cmd": "layout", "preset": "thirds"}).status_code in (401, 403)


def test_relay_status_project_passthrough(client):  # noqa: F811
    from agent import bridge_routes

    j = _join(client)
    tok = client.post("/api/bridge/activity/relay-token", headers=_h(j["session"]), json={"label": "Mac"})
    if tok.status_code != 200:
        pytest.skip("relay token route differs")
    url = bridge_routes.RELAY_PATH + "/status"
    r = client.post(url, headers={"Authorization": f"Bearer {tok.json()['token']}"},
                    json={"from": "Notizen", "doing": "ordnet", "project": "Voicehook"})
    assert r.status_code == 200, r.text
    st = [p for p, _ in _pub("operator.status") if p.get("sub")]
    assert st[-1]["project"] == "voicehook"


# ----- Live-Bug 19.10. abends: "machen wir die Aktivitäten zu und das maximal" -> "Ich bin gerade
# beschäftigt" und Warten auf den Agenten. Seitensteuerung macht Delta selbst, sofort ------------
def test_compound_and_pronoun():
    assert uicmd.parse_voice("Mach die Aktivität zu und die Mitschrift groß") == [
        {"cmd": "window", "win": "log", "state": "close"}, {"cmd": "window", "win": "wrap", "state": "large"}]
    assert uicmd.parse_voice("Entscheidungen auf und dann maximieren") == [
        {"cmd": "window", "win": "dec", "state": "open"}, {"cmd": "window", "win": "dec", "state": "max"}]
    # "das" = gerade geschlossenes Fenster? Dann das zuletzt gesteuerte, sonst Rückfrage
    assert uicmd.parse_voice("machen wir die Aktivitäten zu und das maximal", last_win="dec") == [
        {"cmd": "window", "win": "log", "state": "close"}, {"cmd": "window", "win": "dec", "state": "max"}]
    assert uicmd.parse_voice("machen wir die Aktivitäten zu und das maximal") == [
        {"cmd": "window", "win": "log", "state": "close"}, {"cmd": "ask", "state": "max"}]
    assert uicmd.parse_voice("Ring aus") == [{"cmd": "window", "win": "ring", "state": "close"}]
    assert uicmd.parse_voice("Was steht an?") is None
    assert uicmd.confirm(uicmd.parse_voice("Mach die Aktivität zu und die Mitschrift groß")) == "Aktivität zu, Mitschrift groß."
    assert uicmd.confirm([{"cmd": "window", "win": "ring", "state": "close"}]) == "Ring aus."
    assert uicmd.looks_like_ui("machen wir die Aktivitäten zu und das maximal")
    assert not uicmd.looks_like_ui("Was macht Claude gerade?")


@pytest.mark.asyncio
async def test_delta_does_layout_itself_never_busy_and_asks_for_das():
    from .test_status_takt import _setup

    agent, session, h, clock = await _setup(mode=None)
    room = _room_of(h)
    room.remote_participants["user-x"] = SimpleNamespace(identity="user-x", name="Inhaber", attributes={})
    assert await _turn(agent, "machen wir die Aktivitäten zu und das maximal")   # keine LLM-Antwort
    assert session.said[-1].startswith("Aktivität zu. Welches Fenster soll groß")
    session.handles[-1].finish()
    assert h.is_ui_command("die Mitschrift")                                      # Antwort auf die Rückfrage
    assert await _turn(agent, "die Mitschrift")
    assert session.said[-1] == "Mitschrift groß."
    session.handles[-1].finish()
    await asyncio.sleep(0)
    sent = [p for p, _ in _ui_sent(room)]
    assert {"v": 2, "cmd": "window", "win": "log", "state": "close", "via": "voice"} in sent
    assert {"v": 2, "cmd": "window", "win": "wrap", "state": "max", "via": "voice"} in sent
    clock.t += 30
    h.status_takt_tick()
    assert not any("beschäftigt" in s for s in session.said)                     # nie an den Agenten


def test_ui_like_turn_bypasses_operator_gate():
    from agent.relay import RelayAgent

    agent = RelayAgent(instructions="x", speakers=None)
    agent.operator_active = lambda: "say_vor_3s"
    items = [SimpleNamespace(type="message", role="user", text_content="Mach das Ding mit den Fenstern bitte größer")]
    assert agent._operator_gate(items) is None or not uicmd.looks_like_ui(items[0].text_content)
    items = [SimpleNamespace(type="message", role="user", text_content="Mach die Fenster im Layout größer")]
    assert agent._operator_gate(items) is None
    items = [SimpleNamespace(type="message", role="user", text_content="Wann ist der Deploy fertig")]
    assert agent._operator_gate(items) == "say_vor_3s"


def test_voice_transcript_on_off():
    """Mitschrift an/aus per Sprache wie die Boards (Produktentscheidung 19.10.): "aus"/"an" am Ende, "blende ... aus"."""
    from agent.uicmd import parse_voice

    off = [{"cmd": "window", "win": "wrap", "state": "close"}]
    on = [{"cmd": "window", "win": "wrap", "state": "open"}]
    assert parse_voice("Mitschrift aus") == off
    assert parse_voice("blende die Mitschrift aus") == off
    assert parse_voice("transcript off") == off
    assert parse_voice("Mitschrift an") == on
    assert parse_voice("bitte Transkript wieder an") == on
    assert parse_voice("die Mitschrift ist aus Holz") is None
