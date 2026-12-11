"""vh.visual (visual.py): Marken im LLM-Stream, Vertrag v1, Operator-Felder, Prompt-Regel.

Delta beginnt jede Antwort mit [emo:X][uemo:Y] und optional [shape:Z]. Die Marken dürfen
nie in TTS oder Transkript landen, auch nicht über Chunk-Grenzen; kaputte Marken werden
verworfen, fehlende ergeben kein Paket. Server sendet erst den Nutzer-Turn, dann Deltas.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from livekit.agents import Agent, llm

from agent.core import core_live, core_normal
from agent.relay import RelayAgent, build_relay_handlers
from agent.tests.test_say_queue import FakeSession
from agent.visual import (
    EMOTIONS,
    PROMPT_RULE,
    SHAPES,
    TOPIC_VISUAL,
    TagStripper,
    normalize_emotion,
    normalize_shape,
    strip_tags,
    turn_payloads,
    visual_payload,
)


def _feed(pieces: list[str]) -> tuple[str, dict]:
    t = TagStripper()
    out = "".join(t.feed(p) for p in pieces) + t.flush()
    return out, t.tags


# ----- Marken entfernen ----------------------------------------------------------------
@pytest.mark.parametrize("pieces,text,tags", [
    (["[emo:joy][uemo:curious] Klar, geht."], " Klar, geht.", {"emo": "joy", "uemo": "curious"}),
    (["[emo:calm][uemo:sad][shape:check]Ja."], "Ja.", {"emo": "calm", "uemo": "sad", "shape": "check"}),
    # Chunk-Grenzen mitten in der Marke, auch zeichenweise
    (["[e", "mo:jo", "y][ue", "mo:", "neutral]", "[sha", "pe:split3]", " Erst A, dann B."],
     " Erst A, dann B.", {"emo": "joy", "uemo": "neutral", "shape": "split3"}),
    (list("[emo:excited][uemo:joy]Wow."), "Wow.", {"emo": "excited", "uemo": "joy"}),
    # Marke fehlt: Text unverändert, keine Marken
    (["Moment, Claude schaut."], "Moment, Claude schaut.", {}),
    # andere Klammern laufen durch (Agenten-Markierung, Zitat)
    (["[Claude] Hallo [Test] ok"], "[Claude] Hallo [Test] ok", {}),
    (["[", "Claude] Hallo"], "[Claude] Hallo", {}),
    (["[[emo:joy]x"], "[x", {"emo": "joy"}),
    # Großschreibung
    (["[EMO:Joy]Hi"], "Hi", {"emo": "joy"}),
    # Marke mitten im Text wird auch entfernt
    (["Gut. [shape:check] Fertig."], "Gut.  Fertig.", {"shape": "check"}),
    # erste Marke je Art gilt
    (["[emo:joy][emo:sad]A"], "A", {"emo": "joy"}),
])
def test_strip_tags_stream(pieces, text, tags):
    out, got = _feed(pieces)
    assert out == text
    assert got == tags
    assert "[emo" not in out and "[uemo" not in out and "[shape" not in out


@pytest.mark.parametrize("pieces,text", [
    (["[emo:joy Hallo du"], " Hallo du"),             # kein ] : Marke weg, Text bleibt
    (["[emo:", "jo", "y, klar"], ", klar"),
    (["[emo:joy"], ""),                                # Streamende in der Marke
    (["[shape:"], ""),
    (["[sha"], ""),                                    # angefangene Marke am Ende
    (["[emo:" + "x" * 40 + "] Text"], " Text"),      # zu lang: verworfen
    (["[emo:joy\nHallo"], "\nHallo"),
])
def test_broken_tag_never_spoken(pieces, text):
    out, _tags = _feed(pieces)
    assert out == text
    assert "emo:" not in out and "shape:" not in out


def test_unknown_label_dropped_but_stripped():
    out, tags = strip_tags("[emo:wuetend][shape:stern]Na gut.")
    assert out == "Na gut."
    assert turn_payloads(tags) == []


def test_decided_only_after_real_text():
    t = TagStripper()
    t.feed("[emo:joy]")
    assert not t.decided
    t.feed("[uemo:calm]")
    assert not t.decided
    t.feed(" ")
    assert not t.decided
    t.feed("Ja")
    assert t.decided


# ----- Vertrag v1 ----------------------------------------------------------------------
def test_payload_shape_and_order():
    p = turn_payloads({"emo": "joy", "uemo": "frustrated", "shape": "check"},
                      user_turn="u1", delta_turn="d1")
    assert [x["speaker"] for x in p] == ["user", "delta"]
    assert p[0] == {"v": 1, "turn": "u1", "speaker": "user",
                    "emotion": {"label": "frustrated", "valence": -0.7, "arousal": 0.8},
                    "shape": None}
    assert p[1]["emotion"]["label"] == "joy" and -1 <= p[1]["emotion"]["valence"] <= 1
    assert p[1]["shape"] == {"type": "preset", "name": "check", "hold_ms": 2500}
    json.dumps(p)  # serialisierbar


def test_payload_without_tags_is_empty_and_partial():
    assert turn_payloads({}) == []
    p = turn_payloads({"uemo": "sad"})
    assert len(p) == 1 and p[0]["speaker"] == "user"
    p = turn_payloads({"shape": "loop"})
    assert len(p) == 1 and p[0]["emotion"]["label"] == "neutral" and p[0]["shape"]["name"] == "loop"


def test_turn_ids_unique():
    ids = {turn_payloads({"emo": "joy"})[0]["turn"] for _ in range(50)}
    assert len(ids) == 50


@pytest.mark.parametrize("raw,want", [
    ("joy", {"label": "joy", "valence": 0.8, "arousal": 0.6}),
    ({"label": "SAD", "valence": -5, "arousal": 3}, {"label": "sad", "valence": -1.0, "arousal": 1.0}),
    ({"label": "calm", "valence": "x", "arousal": None}, {"label": "calm", "valence": 0.4, "arousal": 0.2}),
    ({"label": "calm", "valence": float("nan")}, {"label": "calm", "valence": 0.4, "arousal": 0.2}),
    ("wut", None), (None, None), (42, None), ({"valence": 1}, None),
])
def test_normalize_emotion(raw, want):
    assert normalize_emotion(raw) == want


@pytest.mark.parametrize("raw,want", [
    ("check", {"type": "preset", "name": "check", "hold_ms": 2500}),
    ({"type": "preset", "name": "heart", "hold_ms": 100}, {"type": "preset", "name": "heart", "hold_ms": 800}),
    ({"name": "bolt", "hold_ms": 99999}, {"type": "preset", "name": "bolt", "hold_ms": 8000}),
    ({"name": "bolt", "hold_ms": 8000}, {"type": "preset", "name": "bolt", "hold_ms": 8000}),
    ({"type": "svg", "name": "check"}, None), ("stern", None), (None, None),
    # frei: Polygon, geklemmt auf 0..1, hold bis 8000
    ({"type": "polygon", "points": [[0.2, 0.9], [0.2, -3], [0.8, 0.4]], "closed": True, "hold_ms": 9000},
     {"type": "polygon", "points": [[0.2, 0.9], [0.2, 0.0], [0.8, 0.4]], "closed": True, "hold_ms": 8000}),
    ({"type": "polygon", "points": [[0.1, 0.1], [0.9, 0.9]]},
     {"type": "polygon", "points": [[0.1, 0.1], [0.9, 0.9]], "closed": False, "hold_ms": 2500}),
    ({"type": "polygon", "points": [[0.1, 0.1]]}, None),                      # zu wenig Punkte
    ({"type": "polygon", "points": [[0.1, "x"], [0.2, 0.2]]}, None),          # keine Zahl
    ({"type": "polygon", "points": [[0.1, True], [0.2, 0.2]]}, None),
    ({"type": "polygon", "points": [[0.1, 0.2, 0.3], [0.2, 0.2]]}, None),
    ({"type": "polygon", "points": [[0.1, float("inf")], [0.2, 0.2]]}, None),
    # SVG-Pfad: nur M L Q C Z, neu geschrieben, geklemmt
    ({"type": "path", "d": "M0.1,0.9 L0.5 0.1 L 0.9,0.9 Z", "hold_ms": 3000},
     {"type": "path", "d": "M 0.1 0.9 L 0.5 0.1 L 0.9 0.9 Z", "hold_ms": 3000}),
    ({"type": "path", "d": "M0 0 Q0.5 1.5 1 0 C 0.2 0.2 0.8 0.8 0.5 0.5"},
     {"type": "path", "d": "M 0 0 Q 0.5 1 1 0 C 0.2 0.2 0.8 0.8 0.5 0.5", "hold_ms": 2500}),
    ({"type": "path", "d": "M0 0 0.5 0.5"}, {"type": "path", "d": "M 0 0 L 0.5 0.5", "hold_ms": 2500}),
    ({"type": "path", "d": "M0 0 A 1 1 0 0 1 1 1"}, None),                     # A nicht erlaubt
    ({"type": "path", "d": "m0 0 l1 1"}, None),                                # relativ nicht erlaubt
    ({"type": "path", "d": "L0 0 L1 1"}, None),                                # muss mit M beginnen
    ({"type": "path", "d": "M0 0 L1"}, None),                                  # unvollständig
    ({"type": "path", "d": "M0 0 Z 1"}, None),
    ({"type": "path", "d": "<script>"}, None),
    ({"type": "path", "d": ""}, None),
])
def test_normalize_shape(raw, want):
    assert normalize_shape(raw) == want


def test_contract_lists_complete():
    assert list(EMOTIONS) == ["neutral", "joy", "calm", "curious", "excited", "concerned",
                              "frustrated", "sad"]
    assert SHAPES == ("arrow_up", "arrow_right", "check", "cross", "question", "loop", "split3",
                      "scale", "heart", "bolt", "one", "two", "three")
    p = visual_payload("t", "delta", None, None)
    assert p["emotion"]["label"] == "neutral" and p["shape"] is None


# ----- Prompt-Regel ---------------------------------------------------------------------
def test_prompt_rule_budget():
    # Mehrkosten je Antwort: diese Regel (Prompt) + ~10 Ausgabe-Tokens für die Marken
    assert len(PROMPT_RULE) <= 450
    assert all(e in PROMPT_RULE for e in EMOTIONS) and all(s in PROMPT_RULE for s in SHAPES)


def test_rule_only_in_normal_core_and_switchable(monkeypatch):
    assert "[emo:X][uemo:Y]" in core_normal("Claude")
    assert "[emo:" not in core_live("Claude")
    monkeypatch.setenv("VOICEHOOK_VISUAL_TAGS", "0")
    assert "[emo:" not in core_normal("Claude")
    assert core_normal("Claude") == core_normal("Claude", visual=False)


# ----- Stream-Pfad (RelayAgent.llm_node): Marken weg vor TTS/Transkript, Pakete raus ----
def _room() -> MagicMock:
    room = MagicMock()
    room.local_participant.publish_data = AsyncMock()
    return room


def _visuals(room: MagicMock) -> list[dict]:
    return [json.loads(c.kwargs["payload"].decode())
            for c in room.local_participant.publish_data.await_args_list
            if c.kwargs.get("topic") == TOPIC_VISUAL]


async def _run(monkeypatch, pieces) -> tuple[str, list[dict]]:  # noqa: ANN001
    agent, room = RelayAgent(instructions="x", speakers=None), _room()
    build_relay_handlers(FakeSession(), agent, room=room)

    async def fake_llm_node(_agent, ctx, _tools, _ms):  # noqa: ANN001
        for p in pieces:
            yield p

    monkeypatch.setattr(Agent.default, "llm_node", fake_llm_node)
    ctx = llm.ChatContext.empty()
    ctx.add_message(role="user", content="Wie läuft das?")
    out = [c async for c in agent.llm_node(ctx, [], None)]
    for _ in range(5):
        await asyncio.sleep(0)
    text = "".join(c if isinstance(c, str) else (c.delta.content or "") for c in out)
    return text, _visuals(room)


async def test_stream_strips_and_emits_user_then_delta(monkeypatch):
    text, vis = await _run(monkeypatch, [
        "[emo:ca", "lm][uemo:frus",
        llm.ChatChunk(id="1", delta=llm.ChoiceDelta(role="assistant", content="trated][shape:split3]Erst")),
        " A, dann B.",
    ])
    assert text == "Erst A, dann B."
    assert [(v["speaker"], v["emotion"]["label"]) for v in vis] == [("user", "frustrated"), ("delta", "calm")]
    assert vis[1]["shape"]["name"] == "split3" and vis[0]["shape"] is None
    assert vis[0]["turn"] != vis[1]["turn"]


async def test_stream_without_tags_unchanged_no_visual(monkeypatch):
    text, vis = await _run(monkeypatch, ["Ein Satz. ", "Zweiter Satz."])
    assert text == "Ein Satz. Zweiter Satz."
    assert vis == []


async def test_stream_wait_line_after_tags_still_capped(monkeypatch):
    # FirstLine/Wartesatz-Drossel sehen den Text ohne Marken: mit Marken genau wie ohne
    plain, _ = await _run(monkeypatch, ["Moment, Claude schaut.\nNoch was."])
    text, vis = await _run(monkeypatch, ["[emo:neutral][uemo:curious]Moment, Claude schaut.\nNoch was."])
    assert text == plain and "Noch was" not in text
    assert [v["speaker"] for v in vis] == ["user", "delta"]


async def test_stream_broken_tag_not_spoken(monkeypatch):
    text, vis = await _run(monkeypatch, ["[emo:joy Klar."])
    assert text == " Klar." or text == "Klar."
    assert "emo" not in text and vis == []


async def test_stream_tags_only_emits_on_end(monkeypatch):
    text, vis = await _run(monkeypatch, ["[emo:sad][uemo:sad]"])
    assert text == ""
    assert [v["speaker"] for v in vis] == ["user", "delta"]


# ----- Operator: emotion/shape in operator.say durchreichen ------------------------------
def _pkt(who: str, payload: dict):  # noqa: ANN202
    p = MagicMock()
    p.data = json.dumps(payload).encode()
    p.participant = SimpleNamespace(identity=who)
    return p


async def test_operator_say_passes_emotion_and_shape():
    session, agent, room = FakeSession(), RelayAgent(instructions="x", speakers=None), _room()
    h = build_relay_handlers(session, agent, room=room, say_quiet=0.0)
    await h.on_say(_pkt("claude-1", {"text": "Ja, läuft.", "emotion": {"label": "joy", "arousal": 0.7},
                                     "shape": {"type": "preset", "name": "check", "hold_ms": 1500}}))
    for _ in range(5):
        await asyncio.sleep(0)
    vis = _visuals(room)
    assert len(vis) == 1
    assert vis[0]["speaker"] == "claude-1" and vis[0]["emotion"]["label"] == "joy"
    assert vis[0]["emotion"]["arousal"] == 0.7 and vis[0]["shape"]["hold_ms"] == 1500
    assert session.said == ["Ja, läuft."]


async def test_operator_say_without_fields_or_invalid_sends_nothing():
    session, agent, room = FakeSession(), RelayAgent(instructions="x", speakers=None), _room()
    h = build_relay_handlers(session, agent, room=room, say_quiet=0.0)
    await h.on_say(_pkt("claude-1", {"text": "Eins."}))
    await h.on_say(_pkt("claude-1", {"text": "Zwei.", "emotion": "wut", "shape": "stern"}))
    for _ in range(5):
        await asyncio.sleep(0)
    assert _visuals(room) == []


# ----- Lexikon (Browser, web/voice.html) ------------------------------------------------
# Live-Modus und Operator-Sätze ohne Angabe: Wortliste im Browser. Der Block wird aus
# voice.html geschnitten und mit node ausgeführt (CI ohne node: übersprungen).
_LEX_CASES = [
    ("Super, das freut mich!", "joy"),
    ("Great, thanks a lot!", "joy"),
    ("Okay, alles gut, kein Problem.", "calm"),
    ("Warum ist das so?", "curious"),
    ("Is it?", "curious"),
    ("Wow, das ist ja krass!", "excited"),
    ("Hoffentlich geht das gut, ich bin besorgt.", "concerned"),
    ("Das nervt, geht schon wieder nicht.", "frustrated"),
    ("This is broken and not working.", "frustrated"),
    ("Leider hat das nicht geklappt, schade.", "sad"),
    ("Morgen um zehn.", "neutral"),
    ("", "neutral"),
]


def _lexicon_js() -> str:
    from pathlib import Path

    html = (Path(__file__).resolve().parents[3] / "web" / "voice.html").read_text(encoding="utf-8")
    a = html.index("const VH_EMO_DEFAULT = {")
    b = html.index("};", a) + 2
    c = html.index("const VH_EMO_LEX = {")
    d = html.index("\nconst VH_EMO_REST_MS", c)   # Lexikon endet vor dem Lab-Glue (vh.visual im Experimental-Ring)
    return html[a:b] + "\n" + html[c:d]


def test_browser_lexicon():
    import shutil
    import subprocess

    node = shutil.which("node")
    if not node:
        pytest.skip("node fehlt")
    js = _lexicon_js() + "\nconst cases = " + json.dumps(_LEX_CASES) + ";\n" + \
        "console.log(JSON.stringify(cases.map(([t]) => vhEmoLexicon(t))));"
    out = json.loads(subprocess.run([node, "-e", js], capture_output=True, text=True, check=True).stdout)
    assert [o["label"] for o in out] == [w for _t, w in _LEX_CASES]
    for o in out:
        assert -1 <= o["valence"] <= 1 and 0 <= o["arousal"] <= 1
        assert o["label"] in EMOTIONS
    # Ausrufezeichen heben arousal
    assert out[0]["arousal"] > EMOTIONS["joy"][1]


# ----- Freie Formen: multi, label, Grenzen ------------------------------------------------
def test_multi_with_label_and_preset():
    sh = normalize_shape({"type": "multi", "hold_ms": 4000, "label": "Haus und Weg", "items": [
        {"type": "polygon", "points": [[0.2, 0.9], [0.2, 0.5], [0.5, 0.2], [0.8, 0.5], [0.8, 0.9]], "closed": True},
        {"type": "path", "d": "M0.85 0.95 Q 0.9 0.7 0.98 0.6"},
        "arrow_right"]})
    assert sh["type"] == "multi" and sh["hold_ms"] == 4000 and sh["label"] == "Haus und Weg"
    assert [i["type"] for i in sh["items"]] == ["polygon", "path", "preset"]
    assert "hold_ms" not in sh["items"][0]


@pytest.mark.parametrize("raw", [
    {"type": "multi", "items": []},
    {"type": "multi", "items": ["check"] * 13},                                # max 12 Teilformen
    {"type": "multi", "items": [{"type": "multi", "items": ["check"]}]},       # nicht verschachtelt
    {"type": "multi", "items": ["check", {"type": "polygon", "points": [[0, 0]]}]},  # eine kaputt: alles weg
    {"type": "polygon", "points": [[0.5, 0.5]] * 401},                         # > 400 Punkte
    {"type": "multi", "items": [{"type": "polygon", "points": [[0.5, 0.5]] * 210}] * 2},  # zusammen > 400
    {"type": "path", "d": "M0 0" + " L0.5 0.5" * 250},                         # > 2 KB
    {"type": "polygon", "points": [[0.5, 0.5]] * 10, "pad": "x" * 13000},    # > 12 KB JSON
])
def test_free_shape_limits(raw):
    assert normalize_shape(raw) is None


def test_point_limit_exactly_400_ok():
    pts = [[k / 399, 0.5] for k in range(400)]
    sh = normalize_shape({"type": "polygon", "points": [[round(x, 4), y] for x, y in pts]})
    assert sh is not None and len(sh["points"]) == 400


def test_chart_five_paths_ok():
    """Produktentscheidung 19.10.: Balkendiagramm aus 5 Pfaden (Achsen, 3 Balken, Trendlinie) scheiterte an max 4."""
    chart = {"type": "multi", "label": "Umsatz", "items": [
        {"type": "path", "d": "M0.1 0.1 L0.1 0.9 L0.9 0.9"},
        {"type": "path", "d": "M0.2 0.9 L0.2 0.6 L0.3 0.6 L0.3 0.9"},
        {"type": "path", "d": "M0.45 0.9 L0.45 0.45 L0.55 0.45 L0.55 0.9"},
        {"type": "path", "d": "M0.7 0.9 L0.7 0.3 L0.8 0.3 L0.8 0.9"},
        {"type": "path", "d": "M0.15 0.7 L0.5 0.5 L0.85 0.25"},
    ]}
    sh = normalize_shape(chart)
    assert sh is not None and len(sh["items"]) == 5 and sh["label"] == "Umsatz"
    assert normalize_shape({"type": "multi", "items": ["check"] * 12}) is not None


@pytest.mark.parametrize("label,want", [
    ("Ablauf", "Ablauf"), ("  zwei   Worte ", "zwei Worte"), ("x" * 40, "x" * 24),
    ("<b>fett</b>", "bfett/b"), ("Ja\u2705", "Ja"), ("\x00\x1b", None), (42, None),
])
def test_label_sanitized(label, want):
    sh = normalize_shape({"type": "preset", "name": "check", "label": label})
    assert sh.get("label") == want


def test_unknown_fields_dropped():
    sh = normalize_shape({"type": "polygon", "points": [[0, 0], [1, 1]], "onload": "x", "color": "red"})
    assert set(sh) == {"type", "points", "closed", "hold_ms"}


def test_shape_limiter():
    from agent.visual import ShapeLimiter

    t = {"now": 100.0}
    lim = ShapeLimiter(clock=lambda: t["now"])
    assert lim.allow("claude") and not lim.allow("claude")
    assert lim.allow("deepseek")                  # je Operator
    t["now"] += 1.9
    assert not lim.allow("claude")
    t["now"] += 0.2
    assert lim.allow("claude")


async def test_operator_visual_topic_and_rate_limit():
    from agent.relay import TOPIC_OP_VISUAL, topic_dispatch

    session, agent, room = FakeSession(), RelayAgent(instructions="x", speakers=None), _room()
    t = {"now": 10.0}
    h = build_relay_handlers(session, agent, room=room, say_quiet=0.0, clock=lambda: t["now"])
    assert topic_dispatch(h)[TOPIC_OP_VISUAL] is h.on_op_visual
    house = {"type": "polygon", "points": [[0.2, 0.9], [0.2, 0.5], [0.5, 0.2], [0.8, 0.5], [0.8, 0.9]],
             "closed": True, "label": "Haus"}
    await h.on_op_visual(_pkt("claude-1", {"shape": house, "emotion": "calm"}))
    await h.on_op_visual(_pkt("claude-1", {"shape": "check"}))           # < 2 s: Form verworfen
    await h.on_op_visual(_pkt("claude-1", {"shape": "check", "emotion": "joy"}))  # Emotion bleibt
    await h.on_op_visual(_pkt("claude-1", {"shape": {"type": "path", "d": "A"}}))  # ungültig: nichts
    t["now"] += 2.1
    await h.on_op_visual(_pkt("claude-1", {"shape": "check"}))
    await h.on_say(_pkt("claude-1", {"text": "Und so.", "shape": "loop"}))   # say zählt mit
    for _ in range(5):
        await asyncio.sleep(0)
    vis = _visuals(room)
    assert [(v["speaker"], v["shape"] and v["shape"]["type"], v["emotion"]["label"]) for v in vis] == [
        ("claude-1", "polygon", "calm"), ("claude-1", None, "joy"), ("claude-1", "preset", "neutral")]
    assert vis[0]["shape"]["label"] == "Haus"
    assert session.said == ["Und so."]                                         # Sprache trotzdem


async def test_operator_visual_never_breaks_on_garbage():
    session, agent, room = FakeSession(), RelayAgent(instructions="x", speakers=None), _room()
    h = build_relay_handlers(session, agent, room=room, say_quiet=0.0)
    p = MagicMock()
    p.data = b"\xff\xfe nicht json"
    p.participant = SimpleNamespace(identity="x")
    await h.on_op_visual(p)
    await h.on_op_visual(_pkt("x", {"shape": [1, 2, 3], "emotion": {"label": 5}}))
    assert _visuals(room) == []
