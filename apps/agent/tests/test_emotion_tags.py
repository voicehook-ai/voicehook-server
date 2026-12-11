"""Live-Call 19.10.2026: Delta sprach "neutral neutral" hörbar aus.

Im agent_said-Strom stand "[neutral][neutral] Moment, ich schau kurz." Ursache: das LLM
setzt die Marken aus Regel 9 (visual.PROMPT_RULE, `[emo:X][uemo:Y]`) gelegentlich ohne
Schlüssel, also `[neutral][neutral]` (emo und uemo, daher doppelt). visual.TagStripper
kannte nur `[emo:..]`, `[uemo:..]`, `[shape:..]`; nackte Marken liefen zu TTS und Transkript.
"""
from __future__ import annotations

import asyncio

import pytest
from livekit.agents.voice.transcription.text_transforms import _apply_text_transforms

from agent import ttsflush
from agent.tests.test_visual import _run
from agent.visual import TagStripper, strip_tags, tts_tag_filter


def _feed(pieces):  # noqa: ANN001, ANN202
    t = TagStripper()
    out = "".join(t.feed(p) for p in pieces) + t.flush()
    return out, t.tags


@pytest.mark.parametrize("pieces,text,tags", [
    # Live-Fund wörtlich
    (["[neutral][neutral] Moment, ich schau kurz."], " Moment, ich schau kurz.",
     {"emo": "neutral", "uemo": "neutral"}),
    (["[neutral][neutral] Ich zähle gerade."], " Ich zähle gerade.", {"emo": "neutral", "uemo": "neutral"}),
    # zeichenweise und mit Chunk-Grenzen
    (list("[neutral][curious]Ja."), "Ja.", {"emo": "neutral", "uemo": "curious"}),
    (["[neu", "tral][jo", "y] Klar."], " Klar.", {"emo": "neutral", "uemo": "joy"}),
    # gemischt mit echter Marke: erste je Art gilt
    (["[emo:calm][neutral] Gut."], " Gut.", {"emo": "calm", "uemo": "neutral"}),
    # nackte Form-Marke
    (["[calm][sad][check] Ja."], " Ja.", {"emo": "calm", "uemo": "sad", "shape": "check"}),
    # unbekanntes kleingeschriebenes Wort am Antwortanfang: weg, ohne Wirkung
    (["[nachdenklich] Hm, gute Frage."], " Hm, gute Frage.", {}),
    # bekannte Stimmung mitten im Text: weg
    (["Gut. [neutral] Weiter."], "Gut.  Weiter.", {}),
    # angefangene nackte Marke am Streamende vor jedem Text: weg
    (["[neutr"], "", {}),
])
def test_bare_tags_never_spoken(pieces, text, tags):
    out, got = _feed(pieces)
    assert out == text
    assert got == tags
    assert "neutral" not in out


@pytest.mark.parametrize("text", [
    "[Claude] Hallo [Test] ok",          # Agenten-Markierung, groß
    "Siehe Punkt [a] und [b].",          # kleine Klammern mitten im Text bleiben
    "Wert [42] ok",
    "Ende mit [offen",
])
def test_other_brackets_unchanged(text):
    out, tags = strip_tags(text)
    assert out == text
    assert tags == {}


async def test_stream_bare_tags_stripped_and_ring_gets_emotion(monkeypatch):
    """LLM-Pfad (Füllsatz, Antwort, Takt laufen alle durch RelayAgent._clean_stream):
    kein Tag in TTS/Transkript, der Kringel bekommt die Emotion trotzdem."""
    text, vis = await _run(monkeypatch, ["[neutral][neu", "tral] Ich zähle gerade die Punkte."])
    assert "[" not in text and "neutral" not in text
    assert text.strip() == "Ich zähle gerade die Punkte."
    assert [(v["speaker"], v["emotion"]["label"]) for v in vis] == [("user", "neutral"), ("delta", "neutral")]


async def test_stream_wait_line_with_bare_tags_like_plain(monkeypatch):
    """Wartesatz mit nackten Marken: genau wie ohne Marken (Drossel sieht sauberen Text)."""
    plain, _ = await _run(monkeypatch, ["Moment, ich schau kurz.\nNoch was."])
    text, _ = await _run(monkeypatch, ["[neutral][neutral] Moment, ich schau kurz.\nNoch was."])
    assert text.strip() == plain.strip() and "neutral" not in text


async def test_stream_regular_tags_ring_unchanged(monkeypatch):
    text, vis = await _run(monkeypatch, ["[emo:joy][uemo:curious] Klar."])
    assert text.strip() == "Klar."
    assert [(v["speaker"], v["emotion"]["label"]) for v in vis] == [("user", "curious"), ("delta", "joy")]


async def _through(chunks: list[str]) -> str:
    async def _gen():  # noqa: ANN202
        for c in chunks:
            yield c
    return "".join([c async for c in _apply_text_transforms(_gen(), [tts_tag_filter])])


@pytest.mark.parametrize("chunks,want", [
    (["[neutral][neutral] Moment, ich schau kurz."], " Moment, ich schau kurz."),
    (["[emo:joy]", "[uemo:sad] Hallo"], " Hallo"),
    (["Hallo ", "Welt."], "Hallo Welt."),
    (["[Claude] sagt ok"], "[Claude] sagt ok"),
])
async def test_tts_transform_backstop(chunks, want):
    """Zentrale Sperre vor JEDEM TTS-Pfad (session.say: operator.say, Begrüßung,
    Backchannel, Ansagen; opvoice nutzt dieselben Transforms)."""
    assert await _through(chunks) == want


def test_session_has_tag_filter_before_tts(monkeypatch):
    import agent.worker as w
    monkeypatch.delenv("VOICEHOOK_PIPELINE", raising=False)
    for k in ("build_stt", "build_tts", "build_llm"):
        monkeypatch.setattr(w, k, lambda: None)

    async def _build():  # noqa: ANN202
        return w.build_session()

    s = asyncio.run(_build())
    tr = list(s.options.tts_text_transforms)
    assert [t for t in tr if t is not ttsflush.sentence_spacer][:3] == [tts_tag_filter, "filter_markdown", "filter_emoji"]  # livekit-Defaults bleiben
