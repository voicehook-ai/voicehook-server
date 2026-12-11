"""Delta als Knotenpunkt (Produktentscheidung 06.11.2026: "alles soll über Delta als Knotenpunkt laufen";
Schalter VOICEHOOK_DELTA_HUB, Standard aus): operator.say wird Kontext, den Delta selbst spricht;
Ergebnis-, Bestätigungs- und Kontext-Zeilen der activity lösen auch im v5-Modus einen Delta-Turn aus."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from agent import relay, v5mode
from agent.tests.test_multi_operator import CL, _build, _drain, _finish_all, _pkt


def _no_join(replies: list[str]) -> list[str]:
    """Beitritts-/Ausstiegs-Ansagen des Knotenpunkts (eigener Test unten) aus der Liste nehmen."""
    return [r for r in replies if "dem Call beigetreten" not in r and "Call gerade verlassen" not in r]


def test_plan_wortlich_bei_markierung_und_zitat(monkeypatch):
    assert relay.normal_say_plan("wörtlich: Der Code ist 4711.", "Claude") == ("say", "Der Code ist 4711.")
    assert relay.normal_say_plan('Er sagte "Stopp".', "Claude")[0] == "say"
    kind, instr = relay.normal_say_plan("Der Deploy ist durch.", "Claude")
    assert kind == "reply" and "Claude hat dir gerade" in instr and "«Der Deploy ist durch.»" in instr


def test_hub_zeilen_erkennung():
    assert relay.hub_line_due("angekommen: Testkarte, nächster Schritt mieten", False)
    assert relay.hub_line_due("PR ist gemergt und deployt", False)
    assert relay.hub_line_due("Ich schaue mir die Logs an", True)          # mit --context
    assert not relay.hub_line_due("Ich schaue mir die Logs an", False)
    assert "Timo hat bestätigt" in relay.hub_instruction("angekommen: deine Antwort zu Karte 11", "Timo")


@pytest.fixture
def hub(monkeypatch):
    monkeypatch.setenv(relay.ENV_DELTA_HUB, "1")
    yield
    v5mode.set_active(False)


async def test_say_wird_kontext_delta_spricht(hub):
    session, agent, room, h = _build()
    replies: list[str] = []

    def gen(instructions="", allow_interruptions=True, **k):
        replies.append(instructions)
        return session.say("<delta>", allow_interruptions=allow_interruptions)

    session.generate_reply = gen
    await h.on_say(_pkt(CL, {"text": "Der Deploy ist durch.", "seq": 1}))
    await _drain()
    await _finish_all(session)
    assert len(replies) == 1 and "Der Deploy ist durch." in replies[0]
    assert "Der Deploy ist durch." not in session.said                    # nie direkt in die TTS


async def test_ohne_schalter_wie_bisher(monkeypatch):
    monkeypatch.delenv(relay.ENV_DELTA_HUB, raising=False)
    session, agent, room, h = _build()
    await h.on_say(_pkt(CL, {"text": "Der Deploy ist durch.", "seq": 1}))
    await _finish_all(session)
    assert session.said == ["Der Deploy ist durch."]


async def test_v5_activity_ergebnis_loest_delta_turn_aus(hub, monkeypatch):
    v5mode.set_active(True)
    session, agent, room, h = _build()
    await h.on_agent_presence(True, "Claude", None, operators=[CL])
    replies: list[str] = []
    session.generate_reply = lambda instructions="", allow_interruptions=True, **k: replies.append(instructions)
    monkeypatch.setattr(relay, "HUB_GAP_S", 0.0)
    monkeypatch.setattr(relay, "takt_quiet_s", lambda: 0.0)
    await h.on_activity(SimpleNamespace(topic="operator.activity", participant=SimpleNamespace(identity=CL),
                                        data=json.dumps({"lines": ["angekommen: Karte 11, nächster Schritt Deploy"]}).encode()))
    for _ in range(40):
        h.status_takt_tick()
        if _no_join(replies):
            break
        await asyncio.sleep(0.05)
    replies[:] = _no_join(replies)
    assert len(replies) == 1 and "Claude hat bestätigt" in replies[0]
    await h.on_activity(SimpleNamespace(topic="operator.activity", participant=SimpleNamespace(identity=CL),
                                        data=json.dumps({"lines": ["Ich lese gerade Logs"]}).encode()))
    for _ in range(5):
        h.status_takt_tick()
        await asyncio.sleep(0.02)
    assert len(replies) == 1                                             # Arbeitsschritt: still


def test_helfer_zeile_und_prioritaet_erkannt():
    who, text = relay.hub_split("10:59:52 relay: Helfer Remo: Remo: angekommen: Karte 11")
    assert who == "Remo" and text.startswith("angekommen")
    assert relay.hub_split("11:02:00 Deploy ist live") == (None, "Deploy ist live")
    assert relay.hub_priority("klemmt: Deploy hängt seit 5 Minuten")
    assert relay.hub_priority("normal", "high") and not relay.hub_priority("normal")


async def test_prioritaet_ueberspringt_drossel_einmal_je_2_min(hub, monkeypatch):
    v5mode.set_active(True)
    session, agent, room, h = _build()
    room.remote_participants = {CL: SimpleNamespace(identity=CL, attributes={"vh.owner_agent": "1"})}
    await h.on_agent_presence(True, "Claude", None, operators=[CL])
    replies: list[str] = []
    session.generate_reply = lambda instructions="", allow_interruptions=True, **k: replies.append(instructions)
    monkeypatch.setattr(relay, "takt_quiet_s", lambda: 0.0)
    monkeypatch.setattr(relay, "HUB_PRIO_QUIET_S", 0.0)
    monkeypatch.setattr(relay, "HUB_PRIO_AFTER_S", 0.0)

    async def send(line):
        await h.on_activity(SimpleNamespace(topic="operator.activity", participant=SimpleNamespace(identity=CL),
                                            data=json.dumps({"lines": [line]}).encode()))
        for _ in range(10):
            h.status_takt_tick()
            await asyncio.sleep(0.02)

    for _ in range(10):                                 # Beitritts-Ansage abräumen
        h.status_takt_tick()
        await asyncio.sleep(0.02)
    replies.clear()
    await send("PR ist gemergt")                        # normale Ansage, Drossel 45 s startet
    await send("Deploy ist live")                       # gedrosselt
    assert len(replies) == 1
    await send("klemmt: Server antwortet nicht")        # Priorität: sofort
    assert len(replies) == 2 and "klemmt" in replies[1]
    await send("blocker: noch etwas")                   # zweite Priorität binnen 2 min: nicht vorgezogen
    assert len(replies) == 2


async def test_gast_agent_ohne_prioritaet_und_ohne_helferzeilen(hub, monkeypatch):
    v5mode.set_active(True)
    session, agent, room, h = _build()
    room.remote_participants = {CL: SimpleNamespace(identity=CL, attributes={})}   # Gast
    await h.on_agent_presence(True, "Claude", None, operators=[CL])
    replies: list[str] = []
    session.generate_reply = lambda instructions="", allow_interruptions=True, **k: replies.append(instructions)
    monkeypatch.setattr(relay, "takt_quiet_s", lambda: 0.0)

    async def send(line):
        await h.on_activity(SimpleNamespace(topic="operator.activity", participant=SimpleNamespace(identity=CL),
                                            data=json.dumps({"lines": [line]}).encode()))
        for _ in range(10):
            h.status_takt_tick()
            await asyncio.sleep(0.02)

    for _ in range(10):
        h.status_takt_tick()
        await asyncio.sleep(0.02)
    replies.clear()
    await send("10:00:00 relay: Helfer X: X: PR ist gemergt")   # Helfer eines Gastes: zählt nicht
    assert replies == []
    await send("PR ist gemergt")                                 # eigene Zeile des Gastes: normal
    await send("klemmt: alles")                                  # Gast: keine Priorität
    assert len(replies) == 1


async def test_normale_ansage_ohne_pause_wird_nur_sichtbar(hub, monkeypatch):
    v5mode.set_active(True)
    session, agent, room, h = _build()
    await h.on_agent_presence(True, "Claude", None, operators=[CL])
    replies: list[str] = []
    session.generate_reply = lambda instructions="", allow_interruptions=True, **k: replies.append(instructions)
    monkeypatch.setattr(relay, "HUB_SPEAK_WINDOW_S", 0.05)
    monkeypatch.setattr(relay, "takt_quiet_s", lambda: 999.0)        # nie eine lange Pause
    await h.on_activity(SimpleNamespace(topic="operator.activity", participant=SimpleNamespace(identity=CL),
                                        data=json.dumps({"lines": ["PR ist gemergt"]}).encode()))
    notices = [c for c in room.local_participant.publish_data.call_args_list
               if c.kwargs.get("topic") == relay.TOPIC_DELTA_NOTICE] if hasattr(room.local_participant.publish_data,
                                                                         "call_args_list") else []
    await asyncio.sleep(0.1)
    for _ in range(5):
        h.status_takt_tick()
        await asyncio.sleep(0.02)
    monkeypatch.setattr(relay, "takt_quiet_s", lambda: 0.0)          # jetzt Pause: zu spät, nichts
    for _ in range(5):
        h.status_takt_tick()
        await asyncio.sleep(0.02)
    assert replies == []
    del notices


async def test_prioritaet_braucht_nur_kurze_pause(hub, monkeypatch):
    v5mode.set_active(True)
    session, agent, room, h = _build()
    room.remote_participants = {CL: SimpleNamespace(identity=CL, attributes={"vh.owner_agent": "1"})}
    await h.on_agent_presence(True, "Claude", None, operators=[CL])
    replies: list[str] = []
    session.generate_reply = lambda instructions="", allow_interruptions=True, **k: replies.append(instructions)
    monkeypatch.setattr(relay, "takt_quiet_s", lambda: 999.0)        # Inhaber redet fast durchgehend
    monkeypatch.setattr(relay, "HUB_PRIO_QUIET_S", 0.0)
    monkeypatch.setattr(relay, "HUB_PRIO_AFTER_S", 0.0)
    await h.on_activity(SimpleNamespace(topic="operator.activity", participant=SimpleNamespace(identity=CL),
                                        data=json.dumps({"lines": ["dringend: ich habe eine wichtige Frage"]}).encode()))
    for _ in range(10):
        h.status_takt_tick()
        await asyncio.sleep(0.02)
    assert len(replies) == 1 and "wichtige Frage" in replies[0]


def test_knotenpunkt_ohne_namen_gehoert_der_satz_delta(monkeypatch):
    """lumen-flux-calm-UAYB: Sätze ohne Namen gingen per Kontext an 5 Agenten, Delta schwieg."""
    from agent import addressing

    agents = {"router-1": "Router"}
    c = addressing.AddressContext()
    c.spoke("router-1", 100.0)
    monkeypatch.delenv(relay.ENV_DELTA_HUB, raising=False)
    assert c.followup(agents, 110.0) == ["router-1"]            # ohne Knotenpunkt wie bisher
    monkeypatch.setenv(relay.ENV_DELTA_HUB, "1")
    assert c.followup(agents, 110.0) == []
    r = addressing.resolve("Router, wie ist der Stand?", agents, ctx=c, now=110.0)
    assert r["ids"] == ["router-1"]                               # beim Namen: weiter an den Agenten


async def test_haken_hub_announce_fuer_andere_module(hub, monkeypatch):
    v5mode.set_active(True)
    session, agent, room, h = _build()
    await h.on_agent_presence(True, "Claude", None, operators=[CL])
    replies: list[str] = []
    session.generate_reply = lambda instructions="", allow_interruptions=True, **k: replies.append(instructions)
    monkeypatch.setattr(relay, "takt_quiet_s", lambda: 0.0)
    assert agent.hub_announce("kb1", "Claude hat zwei Karten erledigt", "Claude", instruction="SAG: zwei erledigt")
    assert agent.hub_announce("kb1", "doppelt", "Claude")         # gleicher Schlüssel: kein zweites Mal
    for _ in range(10):
        h.status_takt_tick()
        await asyncio.sleep(0.02)
    assert _no_join(replies) == ["SAG: zwei erledigt"]


async def test_ersatzsatz_behauptet_nie_nichts_neues_wenn_etwas_vorliegt(monkeypatch):
    """Produktentscheidung 06.11. (lumen-flux-calm): "ich höre dich, es gibt gerade nichts Neues, obwohl die ganze
    Zeit neue Sachen reinkommen". Der Ersatzsatz nennt das Neueste statt "nichts Neues"."""
    import inspect

    src = inspect.getsource(relay.build_relay_handlers)
    assert "_fresh_fallback()" in src and "DELTA_HEARD_WAIT" in src
    assert "nichts Neues" not in relay.DELTA_HEARD_WAIT


async def test_v5_kontext_hat_neue_meldungen_auch_von_helfern():
    v5mode.set_active(True)
    try:
        session, agent, room, h = _build()
        await h.on_agent_presence(True, "Claude", None, operators=[CL])
        await h.on_activity(SimpleNamespace(topic="operator.activity", participant=SimpleNamespace(identity=CL),
                                            data=json.dumps({"lines": ["12:40:00 relay: Helfer Nele: Nele: Board aufgeräumt",
                                                                       "12:41:00 Deploy ist durch"]}).encode()))
        await asyncio.sleep(0.05)
        text = agent.instructions if isinstance(agent.instructions, str) else str(agent.instructions)
        assert "Nele: Board aufgeräumt" in text and "Deploy ist durch" in text and 'nie "nichts Neues"' in text
    finally:
        v5mode.set_active(False)


def test_knotenpunkt_delta_antwortet_immer_namen_wecken_zusaetzlich(monkeypatch):
    """Produktentscheidung 06.11. (swift-amber-prime): "Delta muss mir immer antworten ... die Nachrichten mit dem
    Namen gehen zusätzlich direkt an den Agent"."""
    from agent import addressing, deltastream

    agents = {"timo-1": "Timo", "ilka-1": "Ilka"}
    monkeypatch.setenv(relay.ENV_DELTA_HUB, "1")
    c = addressing.AddressContext()
    r = addressing.resolve("Timo, wie weit bist du?", agents, ctx=c, now=10.0)
    assert r["ids"] == ["timo-1"] and r["delta"] is True and "Delta" in r["to"]
    r = addressing.resolve("Wie ist das Wetter?", agents, ctx=c, now=12.0)
    assert r == {"to": ["Delta"], "ids": [], "delta": True, "by": "delta"}        # nur Delta, kein Wecken
    hint = deltastream.hint_text(silent=True)
    assert "Knotenpunkt: Es gibt kein [router]" in hint
    assert "[schweigen] gilt weiter" in hint                    # Produktentscheidung 06.11.: "der kann nicht schweigen"
    monkeypatch.delenv(relay.ENV_DELTA_HUB)
    r = addressing.resolve("Timo, wie weit bist du?", agents, ctx=addressing.AddressContext(), now=10.0)
    assert r["delta"] is False                                                     # ohne Knotenpunkt wie bisher
    assert "Knotenpunkt" not in deltastream.hint_text(silent=True)


async def test_knotenpunkt_router_marke_wird_nie_stille(monkeypatch):
    from agent import deltastream as ds

    monkeypatch.setenv(relay.ENV_DELTA_HUB, "1")

    async def llm():
        yield "[router]"

    s = ds.DeltaStream(commit=lambda: None, redecide=lambda: None, agent_speaking=lambda: False,
                       router_ack=lambda: "Ich gebe das weiter.")
    for n in (1, 2):
        s.inflight = n
        # Live 10.11.: im Knotenpunkt gibt es keinen Router, "Ich gebe das weiter" war eine falsche Behauptung.
        # Ohne Text und ohne Werkzeug fragt Delta nach dem Zuständigen (nie Stille, nie behauptete Weitergabe)
        assert [x async for x in s.wrap(llm(), n)] == [ds.HUB_NO_TARGET]

async def test_beitritt_und_ausstieg_werden_im_knotenpunkt_angesagt(hub, monkeypatch):
    """Produktentscheidung 06.11. (clear-pulse-bold): "ich hör deinen Beitritt nicht und deinen Ausstieg genauso wenig"."""
    v5mode.set_active(True)
    session, agent, room, h = _build()
    replies: list[str] = []
    session.generate_reply = lambda instructions="", allow_interruptions=True, **k: replies.append(instructions)
    monkeypatch.setattr(relay, "takt_quiet_s", lambda: 0.0)
    monkeypatch.setattr(relay, "HUB_GAP_S", 0.0)
    await h.on_agent_presence(True, "Claude", None, operators=[CL])
    for _ in range(10):
        h.status_takt_tick()
        await asyncio.sleep(0.02)
    await h.on_agent_presence(False, None, None, operators=[])
    for _ in range(10):
        h.status_takt_tick()
        await asyncio.sleep(0.02)
    assert any("Claude gerade dem Call beigetreten" in r for r in replies)
    assert any("Claude den Call gerade verlassen" in r for r in replies)


def test_mitteilung_des_agenten_wird_nicht_als_dublette_verworfen():
    """clear-pulse-bold: Deltas Fassung von Timos say verwarf die Dedupe, Status trotzdem "spoken"."""
    import inspect

    src = inspect.getsource(relay.RelayAgent)
    assert 'getattr(self, "hub_relaying", 0)' in src


async def test_ansage_entfaellt_wenn_schon_als_mitteilung_gehoert(hub, monkeypatch):
    """Produktentscheidung 06.11. (keen-solar): "Delta, wiederholst dich die ganze Zeit": dieselbe Info kam als say
    und danach als Knotenpunkt-Ansage."""
    v5mode.set_active(True)
    session, agent, room, h = _build()
    await h.on_agent_presence(True, "Claude", None, operators=[CL])
    replies: list[str] = []

    def gen(instructions="", allow_interruptions=True, **k):
        replies.append(instructions)
        return session.say("<delta>", allow_interruptions=allow_interruptions)

    session.generate_reply = gen
    monkeypatch.setattr(relay, "takt_quiet_s", lambda: 0.0)
    monkeypatch.setattr(relay, "HUB_GAP_S", 0.0)
    for _ in range(10):                                   # Beitritts-Ansage abräumen
        h.status_takt_tick()
        await asyncio.sleep(0.02)
    await _finish_all(session)
    replies.clear()
    await h.on_say(_pkt(CL, {"text": "Der Deploy der Kanban-Suche ist fertig und live.", "seq": 1}))
    await _drain()
    await _finish_all(session)
    n = len(replies)
    await h.on_activity(SimpleNamespace(topic="operator.activity", participant=SimpleNamespace(identity=CL),
                                        data=json.dumps({"lines": ["Deploy der Kanban-Suche ist fertig und live"]}).encode()))
    for _ in range(10):
        h.status_takt_tick()
        await asyncio.sleep(0.02)
    assert len(replies) == n                              # nicht noch einmal angesagt


async def test_kontext_say_ohne_ton_nie_spoken(hub, caplog):
    """Review AGT-R36 (936-A): Delta formuliert die say (als kontext), aber es lief nie Ton (outfilter verwarf
    alles): Status no_audio mit Grund not_spoken, nie spoken (calm-lucid-cobalt 10.11.: 11 von 30)."""
    import logging
    caplog.set_level(logging.INFO, logger="voicehook.relay")
    session, agent, room, h = _build()

    class Stumm:
        def __init__(self):
            self.cbs, self.interrupted, self._done = [], False, False

        def add_done_callback(self, cb):
            self.cbs.append(cb)

        def done(self):
            return self._done

        def finish(self):
            self._done = True
            for cb in self.cbs:
                cb(self)

    stumm = Stumm()
    session.generate_reply = lambda instructions="", allow_interruptions=True, **k: stumm
    await h.on_say(_pkt(CL, {"text": "Der Deploy ist durch.", "seq": 1}))
    await _drain()
    stumm.finish()
    await _drain()
    msgs = [r.getMessage() for r in caplog.records if "seq=1" in r.getMessage()]
    assert any("state=no_audio" in m and "not_spoken" in m for m in msgs), msgs
    assert not any("state=spoken" in m for m in msgs), msgs


def test_knotenpunkt_verlangt_ask_agent_fuer_jeden_auftrag(monkeypatch):
    """Live 10.11. (rapid-calm-cobalt-F2XS): 82-mal [antwort], 2-mal [router], 0-mal ask_agent. Der Hinweis
    sagte "Auftrag ... der Agent antwortet selbst" und bot die Quittung "ich kümmere mich drum" an."""
    from agent import deltastream as ds

    monkeypatch.setenv(relay.ENV_DELTA_HUB, "1")
    for en in (False, True):
        hint = ds.hint_text(silent=True, en=en)
        assert "ask_agent" in hint and ("NUR über ask_agent" in hint or "ONLY through ask_agent" in hint)
        assert "kümmere mich drum" not in hint.split("Knotenpunkt")[0] and "take care of it" not in hint.split("Hub mode")[0]
        assert "[router] when" not in hint and "[router], wenn" not in hint


async def test_knotenpunkt_router_mit_werkzeug_reicht_den_aufruf_durch(monkeypatch):
    from livekit.agents import llm as lk_llm

    from agent import deltastream as ds

    monkeypatch.setenv(relay.ENV_DELTA_HUB, "1")
    call = lk_llm.FunctionToolCall(name="ask_agent", arguments='{"question":"Link?","to":"Milan"}', call_id="c1")

    async def llm():
        yield lk_llm.ChatChunk(id="1", delta=lk_llm.ChoiceDelta(role="assistant", content="[router]"))
        yield lk_llm.ChatChunk(id="1", delta=lk_llm.ChoiceDelta(role="assistant", tool_calls=[call]))

    s = ds.DeltaStream(commit=lambda: None, redecide=lambda: None, agent_speaking=lambda: False,
                       router_ack=lambda: "Ich gebe das weiter.")
    s.inflight = 1
    out = [x async for x in s.wrap(llm(), 1)]
    tools = [t for x in out if not isinstance(x, str) for t in (x.delta.tool_calls or [])]
    assert [t.name for t in tools] == ["ask_agent"] and ds.HUB_NO_TARGET not in out


# ---- eigene Agenten immer im Wortlaut (Timo/Produktentscheidung 08.12., ember-rapid-ember-3CAL) ------------------------------- #
@pytest.mark.parametrize("attr", ["vh.owner_agent", "vh.caller_agent"])
async def test_eigener_agent_wird_im_knotenpunkt_woertlich_gesprochen(hub, attr):
    """Delta formulierte jede say um; der Filter verwarf die Fassung, der Wortlaut kam spät oder nie (seq=66 nach
    11 s ohne Ton). Eigene Agenten und der Anrufer-Agent: direkt in die TTS, kein Umweg über Delta."""
    session, agent, room, h = _build()
    room.remote_participants = {CL: SimpleNamespace(identity=CL, attributes={attr: "1"})}
    replies: list[str] = []
    session.generate_reply = lambda instructions="", **k: replies.append(instructions) or session.say("<delta>")
    await h.on_say(_pkt(CL, {"text": "Der Deploy ist durch.", "seq": 1}))
    await _drain()
    await _finish_all(session)
    assert session.said == ["Der Deploy ist durch."] and replies == []


async def test_gast_wird_im_knotenpunkt_weiter_von_delta_gesprochen(hub):
    """Gegenprobe: ohne signiertes Attribut (Gast) bleibt es beim Kontext-Weg."""
    session, agent, room, h = _build()
    replies: list[str] = []
    session.generate_reply = lambda instructions="", **k: replies.append(instructions) or session.say("<delta>")
    await h.on_say(_pkt(CL, {"text": "Der Deploy ist durch.", "seq": 1}))
    await _drain()
    await _finish_all(session)
    assert len(replies) == 1 and "Der Deploy ist durch." not in session.said


async def test_eigener_agent_status_meldet_wortlaut_und_wird_nie_gebuendelt(hub):
    """Auflagen Ilka #1128: say_status sagte bei Wortlaut weiter delta_paraphrase; drei says wurden gebündelt und
    seq 2/3 schon vor dem Sprechen covered."""
    session, agent, room, h = _build()
    room.remote_participants = {CL: SimpleNamespace(identity=CL, attributes={"vh.owner_agent": "1"})}
    for i, t in enumerate(("Erstens ist fertig.", "Zweitens läuft noch.", "Drittens kommt morgen."), 1):
        await h.on_say(_pkt(CL, {"text": t, "seq": i}))
    await _drain()
    await _finish_all(session)
    assert session.said == ["Erstens ist fertig.", "Zweitens läuft noch.", "Drittens kommt morgen."]
    sent = [json.loads(c.kwargs["payload"].decode()) for c in room.local_participant.publish_data.call_args_list
            if c.kwargs.get("topic") == "operator.say_status"]
    assert sent and all(p.get("mode") == "verbatim" and p.get("verbatim") is True for p in sent)
    assert not any(p.get("state") == "covered" for p in sent)


async def test_rueckweg_schalter_stellt_den_alten_stand_her(hub, monkeypatch):
    monkeypatch.setenv(relay.OWN_SAY_VERBATIM_ENV, "0")
    session, agent, room, h = _build()
    room.remote_participants = {CL: SimpleNamespace(identity=CL, attributes={"vh.owner_agent": "1"})}
    replies: list[str] = []
    session.generate_reply = lambda instructions="", **k: replies.append(instructions) or session.say("<delta>")
    await h.on_say(_pkt(CL, {"text": "Der Deploy ist durch.", "seq": 1}))
    await _drain()
    await _finish_all(session)
    assert len(replies) == 1 and "Der Deploy ist durch." not in session.said


# ---- Produktentscheidung 09.12. (solid-prime-ivory-6BB8): "wörtlich:" ist ein Steuerwort und wird nie gesprochen ---------------- #
@pytest.mark.parametrize("prefix", ["wörtlich: ", "Wörtlich:", "woertlich: ", "verbatim: ", "WÖRTLICH : "])
async def test_repro_eigener_agent_steuerwort_wird_nie_gesprochen(hub, prefix):
    """Repro: eigener Agent (vh.owner_agent) sagt "wörtlich: <Satz>". Seit 08.12. spricht Delta says eigener Agenten
    wörtlich und umging dabei normal_say_plan, das die Markierung entfernt: der Voicebot sprach "wörtlich" mit."""
    session, agent, room, h = _build()
    room.remote_participants = {CL: SimpleNamespace(identity=CL, attributes={"vh.owner_agent": "1"})}
    await h.on_say(_pkt(CL, {"text": prefix + "Der Deploy ist durch.", "seq": 1}))
    await _drain()
    await _finish_all(session)
    assert session.said == ["Der Deploy ist durch."]


async def test_gast_mit_steuerwort_bleibt_wortgleich_ohne_steuerwort(hub):
    """Gast: "wörtlich:" erzwingt weiter Wortgleichheit (kein Umformulieren), das Wort selbst fällt weg."""
    session, agent, room, h = _build()
    replies: list[str] = []
    session.generate_reply = lambda instructions="", **k: replies.append(instructions) or session.say("<delta>")
    await h.on_say(_pkt(CL, {"text": "wörtlich: Der Code ist 4711.", "seq": 1}))
    await _drain()
    await _finish_all(session)
    assert session.said == ["Der Code ist 4711."] and replies == []


async def test_steuerwort_ohne_kontext_weg_wird_nie_gesprochen(hub, monkeypatch):
    """Auch ohne Knotenpunkt-Kontextweg (say_as_context aus) spricht der Voicebot das Steuerwort nie."""
    monkeypatch.setattr(relay, "say_as_context_on", lambda: False)
    session, agent, room, h = _build()
    await h.on_say(_pkt(CL, {"text": "verbatim: Build is green.", "seq": 1}))
    await _drain()
    await _finish_all(session)
    assert session.said == ["Build is green."]


async def test_woertlich_mitten_im_satz_bleibt(hub):
    session, agent, room, h = _build()
    room.remote_participants = {CL: SimpleNamespace(identity=CL, attributes={"vh.owner_agent": "1"})}
    await h.on_say(_pkt(CL, {"text": "Das ist wörtlich gemeint.", "seq": 1}))
    await _drain()
    await _finish_all(session)
    assert session.said == ["Das ist wörtlich gemeint."]
