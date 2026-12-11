"""Delta lehnt nie ab (Live-Bug Produktentscheidung 19.10.2026, Solo-Call mit Claude Code: Delta sagte, es
"kann das nicht"). Jede Bitte, die Delta nicht aus Status/Wissen beantwortet, geht an den
Agenten ("Ich prüfe das gerade."), ohne Agent: gemerkt, kommt zur KI. Nie "kann ich nicht",
nie eine behauptete eigene Erledigung (Regel 1 bleibt)."""

from __future__ import annotations

import re
from types import SimpleNamespace

import pytest

from agent import bridge, core, guide
from agent import lang as call_lang
from agent import solo as solo_mode
from agent.delta_turn import ROUTE_LINE, ROUTE_LINE_EN, route_line, routed_to_agent
from agent.outfilter import invented_kinds

# Was Delta nie sagen darf, auch nicht als Beispielsatz im Prompt (erste Person / Absage)
REFUSAL = re.compile(
    r"kann ich nicht|kann das nicht|das geht nicht|nicht möglich|habe? keinen zugriff|"
    r"was du nicht kannst|i can'?t do|i cannot|i can'?t help|not possible|"
    r"i (?:don'?t|do not) have access|i have no access|what you cannot do|"
    r"frag am besten|best ask", re.IGNORECASE)
ROUTE_RULE_DE = "Lehne nie ab"
ROUTE_RULE_EN = "Never refuse"


@pytest.fixture
def lang(monkeypatch):
    def set_(code: str) -> None:
        monkeypatch.setattr(call_lang, "_current", code)
    return set_


def _cores(lang, monkeypatch) -> dict[str, str]:  # noqa: ANN001
    out = {}
    for code in ("de", "en"):
        lang(code)
        monkeypatch.setattr(solo_mode, "first_person", lambda: False)
        out[f"normal-{code}"] = core.core_normal("Claude Code", visual=False)
        out[f"live-{code}"] = core.core_live("Claude Code")
        monkeypatch.setattr(solo_mode, "first_person", lambda: True)
        out[f"solo-{code}"] = core.core_normal("Claude Code", visual=False)
    return out


def test_every_core_has_routing_rule_and_no_refusal(lang, monkeypatch):  # noqa: ANN001
    for key, text in _cores(lang, monkeypatch).items():
        de = key.endswith("-de")
        assert (ROUTE_RULE_DE if de else ROUTE_RULE_EN) in text, key
        if key.startswith("live"):
            assert (ROUTE_LINE if de else ROUTE_LINE_EN) in text, key
        else:   # 23.10. (deltaroute.py): Normal/Solo reichen mit ask_agent weiter, der Satz kommt vom Werkzeug
            assert "ask_agent" in text, key
        assert not REFUSAL.search(text), (key, REFUSAL.search(text))
        # Regel 1 bleibt: nie behaupten, selbst etwas erledigt zu haben
        assert ("Erfinde nichts" if de else "make anything up") in text, key
        assert ("Behaupte nie Handlungen" if de else "Never claim actions") in text, key


def test_non_solo_cores_route_to_the_agent(lang, monkeypatch):  # noqa: ANN001
    cores = _cores(lang, monkeypatch)
    assert "in keiner Quelle steht, erledigt Claude Code" in cores["live-de"]
    assert "is handled by Claude Code" in cores["live-en"]
    # Normal (23.10., deltaroute.py): an den Zuständigen per ask_agent, Agent oder Helfer
    assert "in keiner Quelle stehen oder bei denen du unsicher bist, gibst du mit ask_agent" in cores["normal-de"]
    assert "go with ask_agent to the one responsible" in cores["normal-en"]


def test_guide_without_agent_never_refuses(lang):  # noqa: ANN001
    for code, text, noted in (("de", guide.VOICEHOOK_GUIDE, "Hab ich mir gemerkt, deine KI bekommt das"),
                              ("en", guide.VOICEHOOK_GUIDE_EN, "Got it, your AI will get this")):
        lang(code)
        assert noted in text
        assert not REFUSAL.search(text), (code, REFUSAL.search(text))
        assert not invented_kinds(noted), code  # Ausgabefilter verwirft den Satz nicht


def test_route_line_is_one_holding_line_and_no_invented_action(lang):  # noqa: ANN001
    for code in ("de", "en"):
        lang(code)
        line = route_line()
        assert core.is_wait_line(line), line
        assert not invented_kinds(line), line
        assert not REFUSAL.search(line)


@pytest.mark.parametrize(("text", "routed"), [
    ("Delta, deploy die App bitte.", True),
    ("Data, build the login page.", True),
    ("Hey Delta, schreib den Test.", True),
    ("Delta, was macht Claude gerade?", False),          # Frage: Delta antwortet aus dem Status
    ("Data, keep me updated on board and activity.", False),   # Takt, Delta selbst
    ("Delta, zeig mir das Statusboard.", False),          # Panel, Delta selbst
    ("Deploy die App bitte.", False),                     # keine Anrede an Delta
])
def test_routed_to_agent(text, routed):  # noqa: ANN001
    assert routed_to_agent(text) is routed


def _session(label: str = "Claude Code") -> SimpleNamespace:
    return SimpleNamespace(label=label, identity="cc-1", room=SimpleNamespace(remote_participants={}))


def test_bridge_marks_routed_request_for_the_agent():
    s = _session()
    got = bridge.address_fields(s, "Delta, deploy die App bitte.")
    assert got["addressed_to"] == ["Delta"]
    assert got["addressed_to_you"] is True and got["routed_by_delta"] is True
    q = bridge.address_fields(s, "Delta, was macht Claude Code gerade?")
    assert q["addressed_to_you"] is False and "routed_by_delta" not in q
    own = bridge.address_fields(s, "Claude Code, deploy die App.")
    assert own["addressed_to_you"] is True and "routed_by_delta" not in own
    op = bridge.address_fields(s, "Delta, deploy die App bitte.", operator_line=True)
    assert "routed_by_delta" not in op  # Agenten-Zeilen an Delta werden nie umgeleitet


# ----- Live-Call 20.10.2026 (Inhaber): Delta sagte trotzdem "den Kontext kann ich nicht ..." -----
# Die Prompt-Regel allein reichte nicht: (1) Bitten wie lesen, laden, öffnen deckte Regel 2
# nicht ausdrücklich ab und gingen nicht an den Agenten, (2) kein Code fing die Absage ab
# (Normal nur "keine Informationen", Live gar nichts), (3) Guide "gibt es für dich nicht" und
# Werkzeug-Rückgaben ("Not possible right now.") lieferten die Absage mit.
from agent import alive, delta_tools, live  # noqa: E402
from agent.conversation import says_cannot  # noqa: E402
from agent.outfilter import SpeechFilter  # noqa: E402

READ_LOAD_DE = "wie etwas lesen, laden oder öffnen"
READ_LOAD_EN = "like reading, loading or opening something"


def _all_prompts(lang, monkeypatch) -> dict[str, str]:  # noqa: ANN001
    out = dict(_cores(lang, monkeypatch))
    for code in ("de", "en"):
        lang(code)
        monkeypatch.setattr(solo_mode, "first_person", lambda: False)
        out[f"normal-noname-{code}"] = core.core_normal(None, visual=False)
        out[f"live-noname-{code}"] = core.core_live(None)
        out[f"joined-{code}"] = live.live_agent_joined_user("Claude Code")
        monkeypatch.setattr(solo_mode, "first_person", lambda: True)
        out[f"solo-noname-{code}"] = core.core_normal(None, visual=False)
    return out


def test_every_prompt_routes_requests_delta_cannot_do_itself(lang, monkeypatch):  # noqa: ANN001
    for key, text in _all_prompts(lang, monkeypatch).items():
        de = key.endswith("-de")
        assert (READ_LOAD_DE if de else READ_LOAD_EN) in text, key
        assert not REFUSAL.search(text), (key, REFUSAL.search(text))
        assert not says_cannot(text), key
        assert "gebe ich weiter" not in text.lower(), key


def test_guide_never_says_features_do_not_exist(lang):  # noqa: ANN001
    assert "gibt es für dich nicht" not in guide.VOICEHOOK_GUIDE
    assert "do not exist for you" not in guide.VOICEHOOK_GUIDE_EN
    for code in ("de", "en"):
        lang(code)
        joined = live.live_agent_joined_user("Claude Code")
        assert "Claude Code" in joined and ("erledigt jetzt" in joined or "now handled by" in joined)


@pytest.mark.parametrize("sentence", [
    "Den Kontext kann ich nicht laden.", "Darauf habe ich keinen Zugriff.",
    "Das kann ich leider nicht.", "Ich kann die Datei leider nicht öffnen.",
    "Das ist leider nicht möglich.", "I can't access that.", "I cannot open files.",
    "I don’t have access to your files.", "I'm not able to read that.", "That's not possible.",
])
def test_refusal_becomes_route_line(sentence, lang):  # noqa: ANN001
    lang("en" if sentence[:2] in ("I ", "I'", "Th") else "de")
    assert says_cannot(sentence), sentence
    waited = []
    f = SpeechFilter(allow_wait=lambda: False, on_wait=lambda: waited.append(1), on_content=lambda: None,
                     allow_route=lambda: True)
    assert (f.feed(sentence + " ") + f.flush()).strip() == route_line() and waited
    f2 = SpeechFilter(allow_wait=lambda: False, on_wait=lambda: None, on_content=lambda: None,
                      allow_route=lambda: False)                      # gedrosselt: still, nie Absage
    assert (f2.feed(sentence + " ") + f2.flush()).strip() == ""


@pytest.mark.parametrize("sentence", [
    "Claude kann das gerade nicht deployen, weil die CI rot ist.",   # Status über den Agenten
    "Claude hat keinen Zugriff auf die Datenbank, er fragt gleich nach.",
    "Ich prüfe das gerade.", "I'm checking that right now.", "Moment, Claude schaut nach.",
    "Ich kann dich gerade schlecht hören.", "I can't hear you well right now.",
    "Der Deploy ist laut Status nicht möglich, solange die CI rot ist.",
])
def test_status_statements_untouched(sentence):  # noqa: ANN001
    assert not says_cannot(sentence), sentence
    f = SpeechFilter(allow_wait=lambda: True, on_wait=lambda: None, on_content=lambda: None,
                     allow_route=lambda: True)
    assert (f.feed(sentence + " ") + f.flush()).strip() == sentence


@pytest.mark.parametrize(("text", "routed"), [
    ("Delta, lies mal den Kontext.", True),
    ("Delta, kannst du die Datei öffnen?", True),
    ("Delta, lade den Kontext von gestern.", True),
    ("Data, can you load the context?", True),
    ("Data, read the README.", True),
    ("Delta, was steht im Status?", False),                  # Quelle: Delta antwortet selbst
    ("Delta, lies den Status vor.", False),
    ("Delta, zeig mir das Statusboard.", False),
])
def test_read_load_open_requests_route_to_agent(text, routed):  # noqa: ANN001
    assert routed_to_agent(text) is routed, text


def test_bridge_routes_read_request_to_agent():
    got = bridge.address_fields(_session(), "Delta, lies mal den Kontext.")
    assert got["addressed_to_you"] is True and got["routed_by_delta"] is True


@pytest.mark.asyncio
async def test_tool_returns_and_fixed_lines_never_refuse(lang, monkeypatch):  # noqa: ANN001
    ui_tool, unclear_tool, *_rest = delta_tools.make_tools({})   # ohne Agent: Rückgabe wird gesprochen
    for code in ("de", "en"):
        lang(code)
        for out in (await ui_tool(cmd="layout"), await unclear_tool(number=1)):
            assert not says_cannot(out) and not REFUSAL.search(out), out
            assert not invented_kinds(out), out
        monkeypatch.setattr(solo_mode, "first_person", lambda: True)
        line = alive.unreachable_sentence("Claude Code")
        assert not says_cannot(line) and not REFUSAL.search(line), line


# ----- Live: Gemini spricht direkt, kein Satzfilter. Absage -> abbrechen, Haltesatz -----
async def _stream(chunks):  # noqa: ANN001, ANN202
    for c in chunks:
        yield c


def _live_agent():  # noqa: ANN202
    from unittest.mock import AsyncMock  # noqa: PLC0415

    from agent.relay import RelayAgent, build_relay_handlers  # noqa: PLC0415
    from agent.tests.test_say_queue import FakeSession, _room  # noqa: PLC0415

    session = FakeSession()
    agent = RelayAgent(instructions="x")
    agent.update_chat_ctx = AsyncMock()
    agent.update_instructions = AsyncMock()
    h = build_relay_handlers(session, agent, room=_room(), live=True)
    return session, agent, h


@pytest.mark.asyncio
async def test_live_refusal_is_cut_and_replaced(lang, caplog):  # noqa: ANN001
    import asyncio  # noqa: PLC0415

    from agent.tests.test_say_queue import FakeHandle  # noqa: PLC0415

    lang("de")
    session, agent, h = _live_agent()
    await h.on_agent_presence(True, "Claude Code")
    hits = []
    orig = agent.on_refusal
    agent.on_refusal = lambda: (hits.append(1), orig())
    delta = FakeHandle("...")
    session.agent_state, session.current_speech = "speaking", delta
    caplog.set_level("INFO")
    out = [c async for c in agent.transcription_node(
        _stream(["Den Kontext ", "kann ich leider ", "nicht laden. ", "Das kann ich nicht."]), None)]
    await asyncio.sleep(0)
    assert hits == [1]                                     # einmal je Antwort
    assert delta.interrupted is True
    assert "[refusal-guard]" in caplog.text and "Kontext" not in caplog.text  # nur Metadaten
    assert out  # Mitschrift läuft weiter


@pytest.mark.asyncio
async def test_live_normal_speech_not_cut(lang):  # noqa: ANN001
    from agent.tests.test_say_queue import FakeHandle  # noqa: PLC0415

    lang("de")
    session, agent, h = _live_agent()
    await h.on_agent_presence(True, "Claude Code")
    hits = []
    agent.on_refusal = lambda: hits.append(1)
    delta = FakeHandle("...")
    session.agent_state, session.current_speech = "speaking", delta
    _ = [c async for c in agent.transcription_node(_stream(["Claude baut gerade ", "den Fix."]), None)]
    assert hits == [] and delta.interrupted is False


def test_solo_first_person_status_is_not_a_refusal():
    """Review #517: in Solo ist "ich" der Agent; "Ich kann noch nicht mergen, die CI ist rot." ist
    ein ehrlicher Stand und wird nie durch den Haltesatz ersetzt. Normal-Modus: wird ersetzt."""
    from agent.outfilter import SpeechFilter

    line = "Ich kann noch nicht mergen, weil die CI rot ist."

    def run(solo: bool) -> str:
        f = SpeechFilter(allow_wait=lambda: True, on_wait=lambda: None, on_content=lambda: None,
                         allow_route=lambda: True, solo=lambda: solo)
        return f.feed(line) + f.flush()

    assert run(True).strip() == line
    assert "mergen" not in run(False)   # Positivkontrolle: im Normal-Modus greift die Absage-Sperre
