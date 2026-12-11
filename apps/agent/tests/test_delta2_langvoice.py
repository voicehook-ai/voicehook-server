"""Delta 2, Block 2: Call-Sprache (delta.lang) und Stimme (delta.voice) im laufenden Call (delta2/langvoice.py)."""

from __future__ import annotations

import asyncio
import inspect
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from agent import deltavoice
from agent import lang as call_lang
from agent.delta2 import langvoice as lv
from agent.delta2.agent import Delta2
from agent.delta2.state import CallState
from agent.delta2.worker import is_human


@pytest.fixture(autouse=True)
def _reset():
    call_lang.set_current("de")
    deltavoice.set_chosen(None)
    yield
    call_lang.set_current("de")
    deltavoice.set_chosen(None)


def _human(ident="gast-1", **attrs):  # noqa: ANN001, ANN202
    return SimpleNamespace(identity=ident, kind=0, attributes=dict(attrs), name=ident)


def _agent(ident="claude-1"):  # noqa: ANN001, ANN202
    return SimpleNamespace(identity=ident, kind=0, attributes={"vh.role": "agent", "vh.owner_agent": "1"}, name="Timo")


class _Room:
    def __init__(self, *people, metadata: str = "") -> None:
        self.metadata = metadata
        self.remote_participants = {p.identity: p for p in people}


class _Rig:
    def __init__(self, *people, metadata: str = "") -> None:
        self.room = _Room(*people, metadata=metadata)
        self.sent: list[tuple[str, dict, list | None]] = []
        self.metas: list[str] = []
        self.persisted: list[tuple[str, dict]] = []

        async def publish(topic, payload, to=None):  # noqa: ANN001, ANN202
            self.sent.append((topic, payload, to))
            return True

        async def write_meta(meta):  # noqa: ANN001, ANN202
            self.metas.append(meta)
            self.room.metadata = meta   # LiveKit-Echo: die lokale Kopie ist sofort neu

        async def persist(p, attrs):  # noqa: ANN001, ANN202
            self.persisted.append((p.identity, attrs))

        self.lv = lv.LangVoice(self.room, publish=publish, write_meta=write_meta, persist=persist, is_human=is_human)
        self.session = MagicMock()
        self.agent = MagicMock()

        async def set_lang(en):  # noqa: ANN001, ANN202
            self.agent.en = en

        self.agent.set_lang = set_lang
        self.lv.attach(self.session, self.agent)


def _pkt(p, topic, body):  # noqa: ANN001, ANN202
    return SimpleNamespace(participant=p, topic=topic, data=json.dumps(body).encode())


# ---- Sprache ----
async def test_umschalter_vom_menschen_stellt_alles_um_und_meldet_bereit():
    h = _human()
    r = _Rig(h)
    await r.lv.on_lang_packet(_pkt(h, lv.TOPIC_LANG, {"lang": "en"}))
    assert json.loads(r.metas[-1])["vh.lang"] == "en"
    assert call_lang.current() == "en"
    r.session.stt.update_options.assert_called_with(language="en")
    assert r.session.tts.update_options.call_args.kwargs["language"] == "en-US"
    assert r.agent.en is True
    assert r.session.say.call_args[0][0] == "Okay, from now on we speak English."
    assert ("delta.lang", {"lang": "en", "via": "switch", "ready": True}, ["gast-1"]) in r.sent
    assert r.sent[-1] == ("delta.lang", {"lang": "en", "via": "ack", "ready": True}, ["gast-1"])


async def test_umschalter_vom_agenten_wird_ignoriert():
    a = _agent()
    r = _Rig(_human(), a)
    await r.lv.on_lang_packet(_pkt(a, lv.TOPIC_LANG, {"lang": "en"}))
    assert r.metas == [] and r.sent == [] and call_lang.current() == "de"


async def test_get_meldet_den_stand_nur_dem_fragenden():
    h, h2 = _human(), _human("gast-2")
    r = _Rig(h, h2)
    await r.lv.on_lang_packet(_pkt(h, lv.TOPIC_LANG, {"get": True}))
    assert r.sent == [("delta.lang", {"lang": "de", "via": ""}, ["gast-1"])] and r.metas == []


async def test_schreiben_scheitert_seite_bekommt_failed():
    h = _human()
    r = _Rig(h)

    async def boom(_m):  # noqa: ANN001, ANN202
        raise RuntimeError("x")

    r.lv.switch._write = boom
    await r.lv.on_lang_packet(_pkt(h, lv.TOPIC_LANG, {"lang": "en"}))
    assert r.sent == [("delta.lang", {"lang": "de", "via": "failed"}, ["gast-1"])]
    assert call_lang.current() == "de"


def test_sprachbefehl_nur_als_kurzer_befehl():
    assert lv.lang_cmd("Delta, sprich bitte Englisch") == "en"
    assert lv.lang_cmd("switch to German") == "de"
    assert lv.lang_cmd("Sprichst du Englisch?") is None
    assert lv.lang_cmd("Auf Englisch bitte") is None
    assert lv.lang_cmd("Wie heißt das auf Englisch?") is None


async def test_sprachbefehl_schaltet_und_gleiche_sprache_nur_fester_satz():
    r = _Rig(_human())
    assert r.lv.voice_command("sprich Deutsch") is True       # schon Deutsch: nur der feste Satz
    assert r.metas == [] and r.session.say.call_args[0][0] == "Okay, ab jetzt sprechen wir Deutsch."
    assert r.lv.voice_command("Sprichst du Englisch?") is False
    assert r.lv.voice_command("switch to English") is True
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert call_lang.current() == "en" and r.agent.en is True


async def test_agent_sprachbefehl_ohne_modellaufruf_satz_bleibt_im_verlauf():
    from livekit.agents.llm import ChatContext, ChatMessage, StopResponse

    async def route(to, q):  # noqa: ANN001, ANN202
        return None

    a = Delta2(CallState(), route, lang_voice=lambda t: t == "sprich Englisch")
    sess = MagicMock()
    msg = ChatMessage(role="user", content=["sprich Englisch"])
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(Delta2, "session", property(lambda self: sess))
        with pytest.raises(StopResponse):
            await a.on_user_turn_completed(ChatContext(), msg)
        assert msg in a.chat_ctx.items
        ctx = ChatContext()
        await a.on_user_turn_completed(ctx, ChatMessage(role="user", content=["Was macht Timo?"]))   # normaler Turn
        assert ctx.items   # Lageblock angehängt, kein StopResponse


async def test_agent_sprachbefehl_fehler_gibt_normalen_turn():
    from livekit.agents.llm import ChatContext, ChatMessage

    async def route(to, q):  # noqa: ANN001, ANN202
        return None

    def boom(_t):  # noqa: ANN001, ANN202
        raise RuntimeError("x")

    a = Delta2(CallState(), route, lang_voice=boom)
    ctx = ChatContext()
    await a.on_user_turn_completed(ctx, ChatMessage(role="user", content=["sprich Englisch"]))
    assert ctx.items


async def test_agent_set_lang_stellt_kern_und_feste_saetze_um():
    from agent.delta2.prompt import core

    async def route(to, q):  # noqa: ANN001, ANN202
        return None

    a = Delta2(CallState(), route)
    await a.set_lang(True)
    assert a.instructions == core(True) and a._en is True


# ---- Stimme ----
async def test_stimmwahl_vom_menschen_stellt_tts_um_quittiert_und_merkt():
    h = _human()
    r = _Rig(h)
    r.lv.on_voice_packet(_pkt(h, lv.TOPIC_VOICE, {"voice": "leda"}))
    await asyncio.sleep(0)
    r.session.tts.update_options.assert_called_with(voice_name="de-DE-Chirp3-HD-Leda", language="de-DE")
    assert deltavoice.chosen() == "Leda"
    assert ("delta.voice.ack", {"voice": "leda", "ok": True}, ["gast-1"]) in r.sent
    assert r.persisted == [("gast-1", {deltavoice.ATTR: "Leda"})]


async def test_stimme_ueberlebt_sprachwechsel():
    h = _human()
    r = _Rig(h)
    r.lv.on_voice_packet(_pkt(h, lv.TOPIC_VOICE, {"voice": "Leda"}))
    await r.lv.on_lang_packet(_pkt(h, lv.TOPIC_LANG, {"lang": "en"}))
    assert r.session.tts.update_options.call_args.kwargs["voice_name"] == "en-US-Chirp3-HD-Leda"


async def test_ungueltige_stimme_sichtbar_abgelehnt_agent_ignoriert():
    h, a = _human(), _agent()
    r = _Rig(h, a)
    r.lv.on_voice_packet(_pkt(h, lv.TOPIC_VOICE, {"voice": "Gibtsnicht"}))
    r.lv.on_voice_packet(_pkt(a, lv.TOPIC_VOICE, {"voice": "Leda"}))
    await asyncio.sleep(0)
    assert r.sent == [("delta.voice.ack", {"voice": "Gibtsnicht", "ok": False}, ["gast-1"])]
    r.session.tts.update_options.assert_not_called()
    assert deltavoice.chosen() is None and r.persisted == []


async def test_eigene_stimme_in_delta2_sichtbar_abgelehnt(monkeypatch):
    h = _human()
    r = _Rig(h)
    monkeypatch.setattr(lv.deltavoice, "parse", lambda raw: "self-anna")
    monkeypatch.setattr(lv.selfhost_tts, "is_short", lambda s: str(s).startswith("self-"))
    r.lv.on_voice_packet(_pkt(h, lv.TOPIC_VOICE, {"voice": "self-anna"}))
    await asyncio.sleep(0)
    assert r.sent == [("delta.voice.ack", {"voice": "self-anna", "ok": False}, ["gast-1"])]
    r.session.tts.update_options.assert_not_called()


async def test_tts_fehler_quittiert_ok_false():
    h = _human()
    r = _Rig(h)
    r.session.tts.update_options.side_effect = RuntimeError("x")
    r.lv.on_voice_packet(_pkt(h, lv.TOPIC_VOICE, {"voice": "Leda"}))
    await asyncio.sleep(0)
    assert r.sent == [("delta.voice.ack", {"voice": "Leda", "ok": False}, ["gast-1"])]


def test_wahl_aus_attribut_beim_start_und_bei_aenderung():
    h = _human(**{deltavoice.ATTR: "Leda"})
    r = _Rig(h)
    r.lv.sync_voice()
    assert deltavoice.chosen() == "Leda"
    r.session.tts.update_options.assert_called_with(voice_name="de-DE-Chirp3-HD-Leda", language="de-DE")
    r.session.tts.update_options.reset_mock()
    r.lv.sync_voice()                                  # unverändert: nichts tun
    r.session.tts.update_options.assert_not_called()


# ---- Verdrahtung im Worker ----
def test_worker_liest_raumsprache_und_verdrahtet_sprache_und_stimme():
    from agent.delta2 import worker

    src = inspect.getsource(worker.entrypoint)
    assert "call_lang.set_current(call_lang.from_room_metadata(" in src
    assert src.index("call_lang.set_current(") < src.index("voice.build_stt()")
    assert src.index("langvoice.sync_voice()") < src.index("voice.build_tts()")   # gemerkte Stimme schon im Gruß
    assert 'room.on("room_metadata_changed", langvoice.switch.on_metadata)' in src
    assert "lang_voice=_voice_cmd" in src and "langvoice.voice_command(text)" in src and "en=call_lang.is_en()" in src
    # Seite -> Worker vor der Agenten-Prüfung (Menschen stehen nicht in st.agents)
    assert src.index("topic == TOPIC_LANG") < src.index("sender not in st.agents")
    assert src.index("topic == TOPIC_VOICE") < src.index("sender not in st.agents")
    assert worker.GREETING_EN
    # nach #984: Gruß nur, wenn jemand zuhört, dann in der Call-Sprache; Rück-Satz und Karten in der Call-Sprache
    assert src.index("if st.silent():") < src.index("GREETING_EN if call_lang.is_en() else GREETING")
    assert "prompt.return_line(back, en=call_lang.is_en())" in src
    assert "prompt.card_line(cards)" not in src


async def test_sprachbefehl_gescheitert_fester_satz_in_alter_sprache():
    """Review #985 P1: StopResponse ist schon gefallen; scheitert das Schreiben, darf es nicht still bleiben."""
    r = _Rig(_human())

    async def boom(_m):  # noqa: ANN001, ANN202
        raise RuntimeError("x")

    r.lv.switch._write = boom
    assert r.lv.voice_command("switch to English") is True
    for _ in range(3):
        await asyncio.sleep(0)
    assert call_lang.current() == "de"
    assert r.session.say.call_args[0][0] == lv.failed_sentence("de")
    assert "Sprache konnte ich gerade nicht umstellen" in lv.failed_sentence("de")
    assert "couldn't switch" in lv.failed_sentence("en")


async def test_sprachbefehl_erfolg_kein_fehlersatz():
    r = _Rig(_human())
    assert r.lv.voice_command("switch to English") is True
    for _ in range(3):
        await asyncio.sleep(0)
    said = [c[0][0] for c in r.session.say.call_args_list]
    assert said == ["Okay, from now on we speak English."]
