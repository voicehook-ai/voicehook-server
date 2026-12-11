"""Decision Board (decisions.py, Produktentscheidung 10.10.2026): Grenzen, Rechte, Mehr-Menschen-Logik,
Replay, Sprachmuster DE/EN (positiv und negativ), keine Inhalte im Log."""

from __future__ import annotations

import asyncio
import json
import logging
from types import SimpleNamespace

import pytest

from agent import decisions as dm
from agent import lang as call_lang
from agent.decisions import Board, DecisionError, Hub, parse_voice


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def _board() -> tuple[Board, Clock]:
    c = Clock()
    return Board(clock=c, wall=lambda: 1_760_000_000.0 + c.t), c


def _new(b: Board, op: str = "op-a", **kw) -> dict:
    req = {"question": "Kurz oder lang?", **kw}
    _it, out, _ = b.apply(op, "dev2", req)
    return out


# ----- Grenzen ---------------------------------------------------------------

def test_numbers_are_running_and_stable():
    b, _ = _board()
    a, c = _new(b), _new(b, question="Schnell oder gründlich?", options=["kurz", "lang"], recommend=0)
    assert (a["number"], c["number"]) == (1, 2)
    b.apply("op-a", "dev2", {"id": a["id"], "delete": True})
    assert _new(b)["number"] == 3                      # Nummern werden nie neu vergeben
    assert b.items[c["id"]].number == 2


@pytest.mark.parametrize("req,detail", [
    ({"question": "x" * 161}, "max 160 characters (got 161)"),
    ({"question": "  "}, "question: required"),
    ({}, "question: required"),
    ({"question": "q", "options": ["nur eine"]}, "2-3 entries (got 1)"),
    ({"question": "q", "options": ["a", "b", "c", "d"]}, "2-3 entries (got 4)"),
    ({"question": "q", "options": ["a", "y" * 41]}, "options[1]: max 40 characters (got 41)"),
    ({"question": "q", "options": ["a", ""]}, "options[1]"),
    ({"question": "q", "recommend": 0}, "recommend: needs options"),
    ({"question": "q", "options": ["a", "b"], "recommend": 2}, "index 0-1 (got 2)"),
    ({"question": "q", "options": ["a", "b"], "recommend": True}, "recommend: index"),
])
def test_too_long_or_invalid_is_422_never_cut(req, detail):
    b, _ = _board()
    with pytest.raises(DecisionError) as e:
        b.apply("op-a", "dev2", req)
    assert e.value.status == 422 and detail in e.value.detail
    assert not b.items


def test_exactly_at_limits_is_accepted_unchanged():
    b, _ = _board()
    q, o = "q" * 160, ["o" * 40, "p" * 40, "r" * 40]
    out = _new(b, question=q, options=o, recommend=2)
    it = b.items[out["id"]]
    assert it.question == q and it.options == o and it.recommend == 2


def test_no_fixed_open_limit_per_agent_or_call():
    """Keine feste Höchstzahl (Produktentscheidung 23.10.): 12 je Agent und 40 im Call werden angenommen."""
    b, _ = _board()
    for i in range(12):
        _new(b, "op-a", question=f"Frage {i} an A?")
    for op in ("op-b", "op-c"):
        for i in range(14):
            _new(b, op, question=f"Frage {i} an {op}?")
    assert len(b.open_items()) == 40 and len(b.open_items("op-a")) == 12


def test_history_has_no_cap_by_default():
    """Stille Caps (Produktentscheidung 10.11.): ohne bewussten Deckel bleibt jede entschiedene Karte im Verlauf."""
    assert dm.HISTORY_MAX is None
    b, _ = _board()
    ids = []
    for _ in range(120):
        out = _new(b)
        b.decide(out["id"], "no", None, "h1", "Inhaber", "click")
        ids.append(out["id"])
    _it, _out, dropped = b.apply("op-a", "dev2", {"question": "neu"})
    assert dropped == [] and all(i in b.items for i in ids)


def test_history_is_capped_oldest_first(monkeypatch):
    monkeypatch.setattr(dm, "HISTORY_MAX", 50)   # bewusster Deckel per Env VOICEHOOK_DECISION_HISTORY_MAX
    b, _ = _board()
    ids = []
    for _ in range(dm.HISTORY_MAX + 3):
        out = _new(b)
        b.decide(out["id"], "no", None, "h1", "Inhaber", "click")
        ids.append(out["id"])
    _it, _out, dropped = b.apply("op-a", "dev2", {"question": "neu"})
    assert dropped == [ids[2]]                       # je Anlegen fällt das älteste weg
    assert not any(i in b.items for i in ids[:3]) and all(i in b.items for i in ids[3:])
    assert len([i for i in b.items.values() if i.state == "decided"]) == dm.HISTORY_MAX


# ----- Rechte ----------------------------------------------------------------

def test_only_the_creator_may_change_or_delete():
    b, _ = _board()
    out = _new(b, options=["a", "b"])
    for req in ({"id": out["id"], "question": "fremd"}, {"id": out["id"], "delete": True}):
        with pytest.raises(DecisionError) as e:
            b.apply("op-other", "x", req)
        assert e.value.status == 403
    assert b.items[out["id"]].question == "Kurz oder lang?"
    it, res, _ = b.apply("op-a", "dev2", {"id": out["id"], "question": "Neu?", "recommend": 1})
    assert res == {"id": out["id"], "number": 1, "rev": 2} and it.question == "Neu?" and it.recommend == 1
    _it, res, dropped = b.apply("op-a", "dev2", {"id": out["id"], "delete": True})
    assert res["deleted"] and dropped == [out["id"]] and not b.items


def test_change_only_while_open_and_unknown_is_404():
    b, _ = _board()
    out = _new(b)
    b.decide(out["id"], "yes", None, "h1", "Inhaber", "click")
    with pytest.raises(DecisionError) as e:
        b.apply("op-a", "dev2", {"id": out["id"], "question": "zu spät"})
    assert e.value.status == 409
    for bad in ("d00000000", "nope"):
        with pytest.raises(DecisionError) as e:
            b.apply("op-a", "dev2", {"id": bad, "delete": True})
        assert e.value.status == 404


def test_update_options_drops_dangling_recommend():
    b, _ = _board()
    out = _new(b, options=["a", "b", "c"], recommend=2)
    it, _, _ = b.apply("op-a", "dev2", {"id": out["id"], "options": ["x", "y"]})
    assert it.options == ["x", "y"] and it.recommend is None
    it, _, _ = b.apply("op-a", "dev2", {"id": out["id"], "options": []})
    assert it.options == []


# ----- mehrere Menschen ------------------------------------------------------

def test_first_human_wins_others_see_taken():
    b, _ = _board()
    out = _new(b, options=["a", "b"])
    it, kind = b.decide(out["id"], "option", 1, "h1", "Inhaber", "click")
    assert kind == "decided" and it.by == "Inhaber" and it.option == 1
    it, kind = b.decide(out["id"], "option", 0, "h2", "Anna", "click")
    assert kind == "taken" and it.by == "Inhaber" and it.verdict == "option"


def test_same_human_may_change_within_10s_then_fixed():
    b, c = _board()
    out = _new(b)
    b.decide(out["id"], "yes", None, "h1", "Inhaber", "click")
    c.t += 9.5
    it, kind = b.decide(out["id"], "no", None, "h1", "Inhaber", "click")
    assert kind == "changed" and it.verdict == "no"
    assert b.decide(out["id"], "no", None, "h1", "Inhaber", "click")[1] == "same"
    c.t += 1.0                                                   # 10,5 s nach der Entscheidung
    assert b.decide(out["id"], "yes", None, "h1", "Inhaber", "click")[1] == "taken"
    assert [i.id for i in b.expire_locks()] == [out["id"]] and b.items[out["id"]].locked


def test_agent_say_or_update_after_decision_fixes_it():
    b, _ = _board()
    out, other = _new(b, "op-a"), _new(b, "op-b")
    b.decide(out["id"], "yes", None, "h1", "Inhaber", "click")
    b.decide(other["id"], "yes", None, "h1", "Inhaber", "click")
    assert [i.id for i in b.lock_for("op-a")] == [out["id"]]      # nur die des Sprechers
    assert b.decide(out["id"], "no", None, "h1", "Inhaber", "click")[1] == "taken"
    assert b.decide(other["id"], "no", None, "h1", "Inhaber", "click")[1] == "changed"


def test_invalid_votes_have_no_effect():
    b, _ = _board()
    out = _new(b, options=["a", "b"])
    assert b.decide(out["id"], "maybe", None, "h1", "O", "click")[1] == "invalid"
    assert b.decide(out["id"], "yes", None, "h1", "O", "click")[1] == "invalid"   # Optionsfrage: kein ja/nein
    assert b.decide(out["id"], "other", None, "h1", "O", "voice", "x" * 201)[1] == "invalid"
    assert b.decide(out["id"], "other", None, "h1", "O", "voice", "  ")[1] == "invalid"
    assert b.decide(out["id"], "option", 2, "h1", "O", "click")[1] == "invalid"
    assert b.decide(out["id"], "option", True, "h1", "O", "click")[1] == "invalid"
    assert b.decide("dffffffff", "yes", None, "h1", "O", "click") == (None, "unknown")
    assert b.items[out["id"]].state == "open"


# ----- Sprache ---------------------------------------------------------------

@pytest.mark.parametrize("text,number,verdict,option", [
    ("Daumen hoch für zwei", 2, "up", None),
    ("Daumen runter für Nummer 3.", 3, "down", None),
    ("Nummer drei Option B", 3, "option", 1),
    ("Nummer 1, nein", 1, "down", None),
    ("Ja für Nummer zwei", 2, "up", None),
    ("Okay, Option C für drei, danke", 3, "option", 2),
    ("Nummer einundzwanzig Daumen hoch", 21, "up", None),
    ("thumbs up for two", 2, "up", None),
    ("number one, no", 1, "down", None),
    ("Number 2: yes!", 2, "up", None),
    ("thumbs down for number 4 please", 4, "down", None),
    ("number twenty-one option A", 21, "option", 0),
    ("Daumen hoch", None, "up", None),
    ("thumbs down", None, "down", None),
    ("Option B", None, "option", 1),
])
def test_voice_patterns_positive(text, number, verdict, option):
    assert parse_voice(text) == dm.VoiceCmd(number, verdict, option)


@pytest.mark.parametrize("text", [
    "ja", "nein", "yes", "no", "ja für zwei", "no for two", "Ja, für zwei Personen bitte",
    "Ich finde Daumen hoch für zwei gut", "Was ist Nummer zwei?", "number two",
    "Daumen hoch für alle", "Gib mir Option B und dann Nummer drei", "Wie weit bist du?",
    "thumbs up, great job everyone", "nummer zwei ist gut", "", "eigene Antwort",
    "Das ist meine Antwort auf alles", "my answer is no",
])
def test_voice_patterns_negative(text):
    assert parse_voice(text) is None


class Sent(list):
    def topics(self, topic: str) -> list[tuple[dict, list[str]]]:
        return [(o, d) for t, o, d in self if t == topic]


class FakeLP:
    def __init__(self, identity: str = "voice-ai") -> None:
        self.identity = identity
        self.sent = Sent()
        self.rpc: dict = {}

    async def publish_data(self, payload: bytes, topic: str = "", reliable: bool = True,
                           destination_identities: list[str] | None = None) -> None:
        self.sent.append((topic, json.loads(payload.decode()), list(destination_identities or [])))

    def register_rpc_method(self, name: str, fn) -> None:  # noqa: ANN001
        self.rpc[name] = fn


def _peer(identity: str, *, agent: bool = False, name: str = "") -> SimpleNamespace:
    attrs = {"vh.role": "agent", "vh.name": name} if agent else {}
    return SimpleNamespace(identity=identity, name=name or identity, attributes=attrs, kind=0)


def _hub(*peers: SimpleNamespace) -> tuple[Hub, FakeLP]:
    lp = FakeLP()
    room = SimpleNamespace(local_participant=lp, remote_participants={p.identity: p for p in peers})
    hub = Hub(room, is_human=lambda p: not (p.attributes or {}).get("vh.role"),
              is_operator=lambda p: (p.attributes or {}).get("vh.role") == "agent",
              human_label=lambda p: p.name if p.name != p.identity else None,
              agent_label=lambda p: p.attributes.get("vh.name") or p.identity)
    assert hub.register() and dm.RPC_METHOD in lp.rpc
    return hub, lp


async def _rpc(hub: Hub, caller: str, req: dict) -> dict:
    return json.loads(await hub.rpc(SimpleNamespace(caller_identity=caller, payload=json.dumps(req))))


def _vote(who: str, obj: dict) -> SimpleNamespace:
    return SimpleNamespace(participant=_PEERS[who], data=json.dumps(obj).encode())


_PEERS = {"inhaber": _peer("inhaber", name="Inhaber"), "anna": _peer("anna", name="Anna"),
          "dev2": _peer("dev2-bridge", agent=True, name="dev2"),
          "claude": _peer("claude-x", agent=True, name="Claude")}


def test_hub_rpc_click_event_only_to_creator_and_replay():
    async def go():
        hub, lp = _hub(*_PEERS.values())
        a = await _rpc(hub, "dev2-bridge", {"question": "Kurz?", "options": ["kurz", "lang"], "recommend": 0})
        b = await _rpc(hub, "claude-x", {"question": "Deploy?"})
        assert a.pop("warnings")  # warnings: context/faq fehlen (entrymeta.py, CLI 0.21.4)
        assert a == {"ok": True, "id": a["id"], "number": 1, "rev": 1} and b["number"] == 2
        # fremder Agent darf nicht ändern; Mensch darf gar nicht anlegen
        assert (await _rpc(hub, "claude-x", {"id": a["id"], "delete": True}))["status"] == 403
        assert (await _rpc(hub, "inhaber", {"question": "x"}))["status"] == 403
        assert (await _rpc(hub, "dev2-bridge", {"question": "x" * 161}))["status"] == 422
        ups = lp.sent.topics(dm.TOPIC_STATE)
        assert all(sorted(d) == ["anna", "inhaber"] for _o, d in ups)   # nur an Menschen
        lp.sent.clear()
        await hub.on_vote(_vote("inhaber", {"id": a["id"], "verdict": "option", "option": 1}))
        await hub.on_vote(_vote("anna", {"id": a["id"], "verdict": "option", "option": 0}))  # zu spät
        await hub.on_vote(_vote("dev2", {"id": b["id"], "verdict": "yes"}))        # Agent: ignoriert
        await hub.on_vote(_vote("inhaber", {"id": b["id"], "verdict": "other", "text": "   "}))  # leer: ungültig
        ev = lp.sent.topics(dm.TOPIC_EVENT)
        assert len(ev) == 1
        e, dest = ev[0]
        assert dest == ["dev2-bridge"]                                  # weckt nur den Anleger
        assert {k: e[k] for k in ("type", "id", "number", "verdict", "option", "by")} == {
            "type": "decision", "id": a["id"], "number": 1, "verdict": "option", "option": 1, "by": "Inhaber"}
        anna = [o for o, d in lp.sent.topics(dm.TOPIC_STATE) if d == ["anna"]]
        assert anna and anna[-1]["item"]["by"] == "Inhaber"            # Anna sieht den echten Stand
        assert hub.board.items[b["id"]].state == "open"
        lp.sent.clear()
        assert await hub.replay_to("anna") == 2
        rep = lp.sent.topics(dm.TOPIC_STATE)
        assert [o["op"] for o, _ in rep] == ["reset", "upsert", "upsert"]
        assert [o["item"]["n"] for o, _ in rep[1:]] == [1, 2] and all(d == ["anna"] for _o, d in rep)
        assert rep[1][0]["item"]["state"] == "decided" and rep[2][0]["item"]["q"] == "Deploy?"
        lp.sent.clear()
        await hub.on_vote(_vote("inhaber", {"get": True}))
        assert [o["op"] for o, d in lp.sent.topics(dm.TOPIC_STATE) if d == ["inhaber"]][0] == "reset"
    asyncio.run(go())


def test_hub_click_own_answer_text():
    """Textfeld an der Karte (Produktentscheidung 19.10.): other + Text per Klick entscheidet, auch bei Optionsfragen;
    leer oder über 200 Zeichen bleibt ohne Wirkung."""
    async def go():
        hub, lp = _hub(*_PEERS.values())
        a = await _rpc(hub, "dev2-bridge", {"question": "Farbe?", "options": ["Rot", "Grün"]})
        await hub.on_vote(_vote("inhaber", {"id": a["id"], "verdict": "other", "text": "x" * 201}))
        await hub.on_vote(_vote("inhaber", {"id": a["id"], "verdict": "other"}))
        assert hub.board.items[a["id"]].state == "open" and not lp.sent.topics(dm.TOPIC_EVENT)
        await hub.on_vote(_vote("inhaber", {"id": a["id"], "verdict": "other", "text": "  lieber   Blau "}))
        ev = lp.sent.topics(dm.TOPIC_EVENT)
        assert len(ev) == 1 and ev[0][1] == ["dev2-bridge"]
        assert ev[0][0]["verdict"] == "other" and ev[0][0]["answer"] == "lieber Blau"
        up = [o["item"] for o, _ in lp.sent.topics(dm.TOPIC_STATE) if o.get("op") == "upsert"]
        assert up[-1]["verdict"] == "other" and up[-1]["text"] == "lieber Blau"
    asyncio.run(go())


def test_hub_change_answer_later_only_same_human():
    """"Antwort ändern" an der Karte (Produktentscheidung 19.10.): change: true geht auch nach dem Festwerden durch, als
    geänderte Antwort an die fragende Session; ein anderer Mensch darf das nicht."""
    async def go():
        hub, lp = _hub(*_PEERS.values())
        a = await _rpc(hub, "dev2-bridge", {"question": "Deploy?"})
        await hub.on_vote(_vote("inhaber", {"id": a["id"], "verdict": "yes"}))
        hub.on_operator_packet("operator.say", "dev2-bridge")   # fest
        await asyncio.sleep(0)
        await hub.on_vote(_vote("inhaber", {"id": a["id"], "verdict": "no"}))                    # ohne change: fest
        await hub.on_vote(_vote("anna", {"id": a["id"], "verdict": "no", "change": True}))     # anderer Mensch
        assert len(lp.sent.topics(dm.TOPIC_EVENT)) == 1 and hub.board.items[a["id"]].verdict == "yes"
        await hub.on_vote(_vote("inhaber", {"id": a["id"], "verdict": "no", "change": True}))
        evs = [o for o, _ in lp.sent.topics(dm.TOPIC_EVENT)]
        assert [(e["verdict"], e.get("changed", False)) for e in evs] == [("yes", False), ("no", True)]
        assert "(changed)" in evs[-1]["text"]
    asyncio.run(go())


def test_hub_change_sends_second_event_until_agent_speaks():
    async def go():
        hub, lp = _hub(*_PEERS.values())
        a = await _rpc(hub, "dev2-bridge", {"question": "Kurz?"})
        await hub.on_vote(_vote("inhaber", {"id": a["id"], "verdict": "yes"}))
        await hub.on_vote(_vote("inhaber", {"id": a["id"], "verdict": "no"}))
        evs = [o for o, _ in lp.sent.topics(dm.TOPIC_EVENT)]
        assert [(e["verdict"], e.get("changed", False)) for e in evs] == [("yes", False), ("no", True)]
        hub.on_operator_packet("operator.say", "dev2-bridge")
        await asyncio.sleep(0)
        await hub.on_vote(_vote("inhaber", {"id": a["id"], "verdict": "yes"}))
        assert len(lp.sent.topics(dm.TOPIC_EVENT)) == 2                 # fest nach say
        locked = [o["item"] for o, _ in lp.sent.topics(dm.TOPIC_STATE) if o.get("op") == "upsert"]
        assert locked[-1]["locked"] is True and locked[-1]["verdict"] == "no"
    asyncio.run(go())


@pytest.fixture
def de():
    call_lang.set_current("de")
    yield
    call_lang.set_current("de")


def test_voice_decides_confirms_with_label_and_only_wakes_creator(de):
    async def go():
        hub, lp = _hub(_PEERS["inhaber"], _PEERS["dev2"], _PEERS["claude"])
        a = await _rpc(hub, "dev2-bridge", {"question": "Kurz?", "options": ["kurz", "lang"]})
        b = await _rpc(hub, "claude-x", {"question": "Deploy?"})
        assert hub.is_voice_command("Daumen hoch für zwei")
        assert not hub.is_voice_command("Wie weit bist du?")
        assert hub.voice("Daumen hoch") is None    # ohne Nummer und ohne vorgelesene Karte: kein Befehl (P1 23.10.)
        assert not lp.sent.topics(dm.TOPIC_EVENT)
        assert hub.voice("Daumen hoch für zwei") == "Nummer 2 für Claude: ja, sag zurück, falls nicht."
        assert hub.voice("Nummer eins Option B") == "Nummer 1 für dev2: Option B, sag zurück, falls nicht."
        await asyncio.sleep(0.01)
        evs = lp.sent.topics(dm.TOPIC_EVENT)
        assert [(e["number"], e["verdict"], d) for e, d in evs] == [
            (2, "yes", ["claude-x"]), (1, "option", ["dev2-bridge"])]
        assert all(e["by"] == "Inhaber" for e, _ in evs)
        assert hub.voice("Nummer 7 ja") == "Nummer 7 gibt es nicht."
        assert hub.voice("Nummer 1 Option D") == "Nummer 1 hat keine Option D."
        assert hub.voice("Nummer 1 Option E") == "Nummer 1 hat keine Option E."
        assert hub.voice("Wie weit bist du?") is None
        assert hub.board.items[b["id"]].via == "voice" and hub.board.items[a["id"]].option == 1
    asyncio.run(go())


def test_voice_english_and_no_items_means_normal_turn():
    call_lang.set_current("en")
    try:
        async def go():
            hub, _lp = _hub(_PEERS["inhaber"], _PEERS["dev2"])
            assert hub.voice("thumbs up for one") is None             # kein Board: normaler Turn
            assert not hub.is_voice_command("thumbs up")
            await _rpc(hub, "dev2-bridge", {"question": "Ship it?"})
            assert hub.voice("number one, no") == "Number 1 for dev2: no, tell me if that's wrong."
            assert hub.voice("thumbs up for one") == "Number 1 for dev2: yes, tell me if that's wrong."   # gleicher Mensch, < 10 s
            hub.board.lock_for("dev2-bridge")
            assert hub.voice("thumbs down for one") == "Number 1 is already decided: yes."
        asyncio.run(go())
    finally:
        call_lang.set_current("de")


def test_no_content_in_logs(caplog, de):
    secret_q, secret_o, secret_name = "Geheimprojekt Zebra starten?", "Variante Kolibri", "Inhaber"
    caplog.set_level(logging.DEBUG)

    async def go():
        hub, _lp = _hub(*_PEERS.values())
        a = await _rpc(hub, "dev2-bridge", {"question": secret_q, "options": [secret_o, "Nein danke"]})
        await _rpc(hub, "dev2-bridge", {"id": a["id"], "question": secret_q + " jetzt"})
        await _rpc(hub, "claude-x", {"id": a["id"], "delete": True})
        await _rpc(hub, "dev2-bridge", {"question": secret_q * 6})
        await hub.on_vote(_vote("inhaber", {"id": a["id"], "verdict": "option", "option": 0}))
        hub.voice("Nummer eins Option B")
        hub.voice("Daumen hoch")
        await asyncio.sleep(0.01)
    asyncio.run(go())
    logs = caplog.text + " ".join(str(r.args) for r in caplog.records)
    assert "[decide]" in caplog.text                                   # Positivkontrolle: es wird geloggt
    for s in (secret_q, "Zebra", secret_o, "Kolibri", secret_name, "Nein danke"):
        assert s not in logs, s


# ----- Delta: Entscheidungs-Turn ohne LLM-Antwort (RelayAgent-Haken) --------------

def test_relay_hook_decision_turn_stops_llm_and_keeps_utterance():
    from unittest.mock import MagicMock

    from livekit.agents import StopResponse

    from agent.relay import RelayAgent

    async def go():
        agent = RelayAgent(instructions="x", speakers=None)
        seen: list[str] = []
        agent.operator_decision = lambda t: (seen.append(t), t.startswith("Daumen"))[1]
        msg = MagicMock()
        msg.text_content = "Daumen hoch für zwei"
        with pytest.raises(StopResponse):
            await agent.on_user_turn_completed(MagicMock(), new_message=msg)
        assert agent._chat_ctx.items[-1] is msg and seen == ["Daumen hoch für zwei"]
        other = MagicMock()
        other.text_content = "Wie weit bist du?"
        await agent.on_user_turn_completed(MagicMock(), new_message=other)   # normaler Turn: LLM antwortet
    asyncio.run(go())


# ----- Panel per Sprache (delta.ui, uivoice.py) -------------------------------------

@pytest.mark.parametrize("text,want", [
    ("zeig die Entscheidungen", [("decisions", True)]),
    ("Entscheidungen schließen", [("decisions", False)]),
    ("show decisions", [("decisions", True)]),
    ("open the decision board", [("decisions", True)]),
    ("hide the decisions", [("decisions", False)]),
    ("zeig Board und Entscheidungen", [("board", True), ("decisions", True)]),
    ("zeig beide", [("board", True), ("log", True)]),            # beide = Board und Log wie bisher
    ("zeig mir das Statusboard", [("board", True)]),
    ("Die Entscheidungen sind gut", None),
    ("Daumen hoch für zwei", None),
])
def test_ui_voice_knows_the_decisions_panel(text, want, de):
    from agent.uivoice import parse_ui

    assert parse_ui(text) == want


def test_ui_voice_confirms_decisions_in_plural(de):
    from agent.uivoice import confirm_ui

    assert confirm_ui([("decisions", True)]) == "Entscheidungen sind offen."
    assert confirm_ui([("decisions", False)]) == "Entscheidungen sind zu."
    assert confirm_ui([("board", True), ("log", True)]) == "Ich öffne Board und Log."
    call_lang.set_current("en")
    assert confirm_ui([("decisions", True)]) == "Decisions are open."
    assert confirm_ui([("board", False)]) == "Status board is closed."


def test_browser_accepts_decisions_panel():
    from pathlib import Path

    html = (Path(__file__).resolve().parents[3] / "web" / "voice.html").read_text()
    assert "const VH_UI_PANELS = ['board', 'log', 'cards', 'decisions', 'ring'];" in html
    assert "'ui.ok.decisions.1'" in html and "if (which === 'decisions') which = 'dec';" in html


# ----- Ja/Nein als Default, Optionen, eigene Antwort (Produktentscheidung 10.10., Umbau) ------------

@pytest.mark.parametrize("text,number,answer", [
    ("Nummer zwei, eigene Antwort: lieber morgen früh.", 2, "lieber morgen früh."),
    ("Nummer 2 eigene Antwort lieber morgen", 2, "lieber morgen"),
    ("Okay, Nummer drei, meine Antwort: Nimm Grau, nicht Teal!", 3, "Nimm Grau, nicht Teal!"),
    ("number two, my answer: tomorrow, after the review", 2, "tomorrow, after the review"),
    ("Number one, own answer - ship it Friday", 1, "ship it Friday"),
    ("Eigene Antwort für Nummer zwei: lieber morgen", 2, "lieber morgen"),
    ("my answer for number 4: not now", 4, "not now"),
    ("Eigene Antwort: lieber morgen", None, "lieber morgen"),
])
def test_voice_own_answer_keeps_the_text(text, number, answer):
    assert parse_voice(text) == dm.VoiceCmd(number, "other", None, answer)


def test_yes_no_default_options_and_own_answer_by_voice(de):
    async def go():
        hub, lp = _hub(_PEERS["inhaber"], _PEERS["dev2"], _PEERS["claude"])
        yn = await _rpc(hub, "dev2-bridge", {"question": "Deploy?"})                       # 1: Ja/Nein
        rec = await _rpc(hub, "dev2-bridge", {"question": "Farbe?", "options": ["Teal", "Grau"], "recommend": 1})  # 2
        norec = await _rpc(hub, "claude-x", {"question": "Wann?", "options": ["heute", "morgen", "übermorgen"]})  # 3
        free = await _rpc(hub, "claude-x", {"question": "Name?"})                            # 4
        # Daumen hoch bei Optionsfrage = Empfehlung (konkret bestätigt); ohne Empfehlung: Rückfrage;
        # runter = die Option, die wie Nein/Später/Abbrechen lautet (Produktentscheidung 23.10.), sonst Rückfrage
        assert hub.voice("Daumen hoch für zwei") == "Karte 2: Option B, Grau, gesetzt, sag zurück, falls nicht."
        assert hub.voice("Daumen hoch für drei") == "Welche Option für Nummer 3? A, B oder C, oder eine eigene Antwort."
        assert hub.voice("Daumen runter für drei") == "Welche Option für Nummer 3? A, B oder C, oder eine eigene Antwort."
        assert hub.voice("Nummer eins Option A") == "Nummer 1 hat keine Optionen, sag ja oder nein."
        assert hub.voice("Nummer eins nein") == "Nummer 1 für dev2: nein, sag zurück, falls nicht."
        assert hub.voice("Nummer vier, eigene Antwort: " + "x" * 201).startswith("Die Antwort ist zu lang")
        assert hub.voice("Nummer vier, eigene Antwort: Projekt Zebra") == "Nummer 4 für Claude: eigene Antwort übermittelt, sag zurück, falls nicht."
        assert hub.voice("Nummer drei, eigene Antwort: nächste Woche") == "Nummer 3 für Claude: eigene Antwort übermittelt, sag zurück, falls nicht."
        await asyncio.sleep(0.01)
        evs = {e["number"]: (e, d) for e, d in lp.sent.topics(dm.TOPIC_EVENT)}
        assert evs[1][0]["verdict"] == "no" and "option" not in evs[1][0] and evs[1][1] == ["dev2-bridge"]
        assert evs[2][0]["verdict"] == "option" and evs[2][0]["option"] == 1
        e4, d4 = evs[4]
        assert e4["verdict"] == "other" and e4["answer"] == "Projekt Zebra" and d4 == ["claude-x"]
        assert "other: Projekt Zebra" in e4["text"]                        # Zeile für die CLI
        assert evs[3][0]["answer"] == "nächste Woche"
        up = [o["item"] for o, _d in lp.sent.topics(dm.TOPIC_STATE) if o.get("item", {}).get("id") == free["id"]]
        assert up[-1]["verdict"] == "other" and up[-1]["text"] == "Projekt Zebra"
        assert {yn["number"], rec["number"], norec["number"]} == {1, 2, 3}
    asyncio.run(go())


def test_bridge_event_carries_own_answer_as_text():
    from agent.bridge import decision_event

    ev = decision_event({"type": "decision", "id": "d1", "number": 4, "verdict": "other",
                         "answer": "Projekt Zebra", "by": "Inhaber", "text": "decision #4 other: ..."})
    assert ev["verdict"] == "other" and ev["text"] == "Projekt Zebra" and "answer" not in ev
    ev = decision_event({"type": "decision", "id": "d1", "number": 1, "verdict": "yes", "by": "O",
                         "text": "decision #1 yes by O"})
    assert "text" not in ev and ev["verdict"] == "yes"


def test_own_answer_never_in_logs(caplog, de):
    caplog.set_level(logging.DEBUG)

    async def go():
        hub, _lp = _hub(*_PEERS.values())
        await _rpc(hub, "dev2-bridge", {"question": "Codename?"})
        hub.voice("Nummer eins, eigene Antwort: Unternehmen Seepferdchen")
        hub.voice("Nummer eins, eigene Antwort: " + "Walross " * 30)
        await asyncio.sleep(0.01)
    asyncio.run(go())
    logs = caplog.text + " ".join(str(r.args) for r in caplog.records)
    assert "[decide]" in logs and "Seepferdchen" not in logs and "Walross" not in logs and "Codename" not in logs


def test_by_label_name_then_user_then_guest_then_person(de):
    hub, _lp = _hub(_peer("gast-ab12"), _peer("dev2-bridge", agent=True, name="dev2"))
    assert hub.label_for_human("gast-ab12") == "Gast"                      # nie die Identität
    hub.room.remote_participants["dev2-bridge"].attributes["vh.user"] = "Inhaber"
    assert hub.label_for_human("gast-ab12") == "Inhaber"                    # Name, den der Agent meldet
    hub.room.remote_participants["gast-cd34"] = _peer("gast-cd34")
    assert hub.label_for_human("gast-ab12") == "Gast"                      # zwei Menschen: nicht raten
    hub.room.remote_participants["anna-x"] = _peer("anna-x", name="Anna")
    assert hub.label_for_human("anna-x") == "Anna"
    hub.room.remote_participants["host-1"] = _peer("host-1")
    assert hub.label_for_human("host-1") == "Gast"                         # Gastgeber ohne Namen (Produktentscheidung 10.10.)
    call_lang.set_current("en")
    assert hub.label_for_human("gast-cd34") == "Guest" and hub.label_for_human("host-1") == "Guest"


# ----- Helfer-Besitz folgt dem Helfer (Produktentscheidung 21.10., Raum vivid-ivory-spark-JSZ3) ----------

def test_new_credential_same_helper_takes_over_its_questions():
    """Live: nach Neuimport (neues Label im Token, Router von MCP auf CLI = neue Identität)
    403 "only the agent that created" für die eigenen alten Fragen. Jetzt: gleicher Helfer
    (Session-Name) übernimmt, Antworten gehen an den neuen Weg."""
    b, _ = _board()
    old = [b.apply("op-mcp", "Router", {"question": f"Q{i}?", "sender": "devbox: voicehook-dev"})[1]
           for i in range(3)]
    other = b.apply("op-mcp", "Router", {"question": "Fremd?", "sender": "devbox: Filter + CRM"})[1]
    _it, res, dropped = b.apply("op-cli", "Router", {"id": old[0]["id"], "delete": True,
                                                     "sender": "laptop-01: voicehook-dev"})
    assert res["deleted"] and dropped == [old[0]["id"]]
    it, _res, _ = b.apply("op-cli", "Router", {"id": old[1]["id"], "question": "Neu?",
                                               "sender": "laptop-01: voicehook-dev"})
    assert it.question == "Neu?"
    # alle offenen Fragen dieses Helfers folgen ihm (Antwort-Ziel), fremde bleiben, wo sie sind
    assert {(i.op, i.sender) for i in b.items.values() if i.id != other["id"]} == {
        ("op-cli", "laptop-01: voicehook-dev")}
    assert (b.items[other["id"]].op, b.items[other["id"]].sender) == ("op-mcp", "devbox: Filter + CRM")


def test_other_helper_and_main_agent_still_403():
    """Positivkontrolle: anderer Helfer, der Haupt-Agent selbst (ohne sender) und ein Helfer
    mit leerem Session-Teil dürfen eine Helfer-Frage weiter nicht ändern oder löschen."""
    b, _ = _board()
    out = b.apply("op-a", "Router", {"question": "Q?", "sender": "devbox: voicehook-dev"})[1]
    for op, sender in (("op-a", "devbox: Filter + CRM"), ("op-a", None), ("op-b", None),
                       ("op-b", "devbox: voicehook-devX")):
        req = {"id": out["id"], "delete": True, **({"sender": sender} if sender else {})}
        with pytest.raises(DecisionError) as e:
            b.apply(op, "x", req)
        assert e.value.status == 403
    assert b.items[out["id"]].sender == "devbox: voicehook-dev"


def test_speichern_ueber_2mb_behaelt_offene_und_neueste(monkeypatch):
    """Review #910: über callstate.MAX_BYTES wurde gar nichts gespeichert (nach Neustart auch die offenen
    Fragen weg). Jetzt: offene immer, entschiedene von der neuesten an, Rest gezählt (archived)."""
    from agent import callstate

    monkeypatch.setattr(callstate, "MAX_BYTES", 60_000)
    b, c = _board()
    ids = []
    for i in range(80):
        out = _new(b, question=f"Frage {i}?", context="x" * 900)
        ids.append(out["id"])
        c.t += 1
    for did in ids[:70]:                                  # 70 entschieden, 10 offen
        b.decide(did, "yes", None, "oli", "Inhaber", "click")
        c.t += 1
    d = b.to_dict()
    assert len(json.dumps(d, ensure_ascii=False, separators=(",", ":"))) <= callstate.MAX_BYTES
    kept = {x["id"] for x in d["items"]}
    assert set(ids[70:]) <= kept                           # alle offenen behalten
    assert ids[69] in kept and ids[0] not in kept          # neueste entschiedene vor den ältesten
    assert d["archived"] == b.archived == 80 - len(kept) > 0
    n = Board(clock=c, wall=lambda: 1_760_000_000.0 + c.t)
    assert n.load_dict(d) == len(kept)
