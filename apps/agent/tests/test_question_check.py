"""Sicherheitsnetz gegen versteckte Fragen (question_check.py, Produktentscheidung 20.10.2026): Vorfilter,
Rückfrage an den meldenden Agenten, "keine Frage" und decide stoppen, nach 90 s Entwurf
"automatisch erkannt", nur Menschen beantworten ihn, Budget/Rate-Limit, Modellfehler still,
keine Inhalte im Log. Fake-Modell und Fake-Uhr, kein Netz."""

from __future__ import annotations

import asyncio
import json
import logging
from types import SimpleNamespace

import pytest

from agent import bridge, decisions
from agent import question_check as qc
from agent.decisions import Hub

from .test_bridge import FakePacket, _env, _h, _join, _wait, client  # noqa: F401  (Fixtures)
from .test_decide_bridge import _vote, worker  # noqa: F401  (Fixture)


@pytest.fixture(autouse=True)
def _multi_agent_opt_out(monkeypatch):
    monkeypatch.setenv("VOICEHOOK_SOLO_DEFAULT", "0")


# ---- Vorfilter ----------------------------------------------------------------------- #
@pytest.mark.parametrize("text", [
    "Soll ich den PR mergen?",
    "wartet auf deine Freigabe für den Deploy",
    "Brauche OK für die Migration",
    "Freigabe? Dann deploye ich",
    "waiting for approval to push",
    "shall I run the migration now",
    "Need your decision on the pricing table",
    "12:03:11 note: blocked on your answer about the DNS record",
    "Bitte bestätigen: Prod-DB anfassen",
    "Let me know which option you prefer",
])
def test_prefilter_positive(text):
    assert qc.prefilter(text)


@pytest.mark.parametrize("text", [
    "Tests laufen",
    "Bash: pytest -q agent/tests",
    "12:03:11 Edit: decisions.py",
    "PR #536 gemergt, Deploy grün",
    "Baue Sicherheitsnetz, ca. 60 Min",
    "Read: REFERENCE.md",
    "Bash: curl -s https://api.example.com/v1/items?limit=5",
    "Grep: foo|bar?",
    "Fetched https://ai.google.dev/pricing?hl=de",
    "Regex `a?b` ersetzt",
    "ok",
    "",
])
def test_prefilter_negative(text):
    assert not qc.prefilter(text)


def test_question_from_takes_question_sentence_and_caps_length():
    assert qc.question_from("Tests grün. Soll ich mergen? Danach Deploy.") == "Tests grün. Soll ich mergen?"
    long = "Soll ich " + "sehr " * 60 + "lange Dinge tun?"
    q = qc.question_from(long)
    assert len(q) <= decisions.QUESTION_MAX and q.endswith("...")


def test_parse_answer():
    assert qc.parse_answer("YES") is True and qc.parse_answer(" no.") is False
    assert qc.parse_answer("Ja") is True and qc.parse_answer("vielleicht") is None


# ---- Fakes --------------------------------------------------------------------------- #
class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


class FakeModel:
    def __init__(self, answer: bool | None = True, exc: Exception | None = None, delay: float = 0.0) -> None:
        self.answer, self.exc, self.delay = answer, exc, delay
        self.calls: list[str] = []

    async def __call__(self, text: str) -> bool | None:
        self.calls.append(text)
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.exc:
            raise self.exc
        return self.answer


class FakeLP:
    def __init__(self) -> None:
        self.sent: list[tuple[str, dict, list[str]]] = []
        self.rpc: dict = {}

    async def publish_data(self, payload: bytes, topic: str = "", reliable: bool = True,
                           destination_identities: list[str] | None = None) -> None:
        self.sent.append((topic, json.loads(payload.decode()), list(destination_identities or [])))

    def register_rpc_method(self, name: str, fn) -> None:  # noqa: ANN001
        self.rpc[name] = fn


def _peer(identity: str, *, agent: bool = False, name: str = "") -> SimpleNamespace:
    attrs = {"vh.role": "agent", "vh.name": name or identity} if agent else {}
    return SimpleNamespace(identity=identity, name=name or identity, attributes=attrs, kind=0)


INHABER = _peer("inhaber", name="Inhaber")
DEV2 = _peer("dev2-bridge", agent=True, name="dev2")


def _setup(model: FakeModel | None = None, **kw):
    lp = FakeLP()
    room = SimpleNamespace(local_participant=lp, remote_participants={p.identity: p for p in (INHABER, DEV2)})
    hub = Hub(room, is_human=lambda p: not (p.attributes or {}).get("vh.role"),
              is_operator=lambda p: (p.attributes or {}).get("vh.role") == "agent",
              human_label=lambda p: p.name if p.name != p.identity else None,
              agent_label=lambda p: p.attributes.get("vh.name") or p.identity)
    hub.register()
    clock = Clock()
    sent: list[tuple[str, dict]] = []

    async def send(op: str, payload: dict) -> bool:
        sent.append((op, payload))
        return True

    async def draft(p):  # noqa: ANN001, ANN202
        return await hub.create_auto(p.op, p.sender, **qc.draft_fields(p))

    net = qc.Net(classify=model or FakeModel(), send=send, draft=draft,
                 has_open=hub.board.has_open_from, known=hub.board.questions_from,
                 topics=hub.board.topics_from, clock=clock, stable_s=kw.pop("stable_s", 0.0),
                 min_gap_s=kw.pop("min_gap_s", 0.0), **kw)
    hub.on_agent_decide = net.on_decide
    spoken: list = []
    hub.on_auto = lambda it: spoken.append(qc.announce_sentence(it.who(), it.number))
    return SimpleNamespace(net=net, hub=hub, lp=lp, clock=clock, sent=sent, spoken=spoken)


def _status(**board) -> bytes:
    return json.dumps({"doing": "", "open": [], "done": [], **board}).encode()


async def _rpc(hub: Hub, caller: str, req: dict) -> dict:
    return json.loads(await hub.rpc(SimpleNamespace(caller_identity=caller, payload=json.dumps(req))))


# ---- Ereignis an den Agenten -------------------------------------------------------- #
def test_hit_sends_question_check_only_to_reporting_agent_and_dedupes_heartbeat():
    async def go():
        x = _setup()
        assert x.net.on_packet("operator.status", "dev2-bridge", _status(doing="Soll ich mergen?")) == 1
        await x.net.drain()
        assert len(x.sent) == 1
        op, ev = x.sent[0]
        assert op == "dev2-bridge" and ev["type"] == "question_check" and ev["id"].startswith("q")
        assert ev["quote"] == "Soll ich mergen?" and ev["wait_s"] == 90 and "decide" in ev["text"]
        assert "sender" not in ev
        # Herzschlag: dasselbe Board noch zweimal -> keine neue Prüfung
        for _ in range(2):
            assert x.net.on_packet("operator.status", "dev2-bridge", _status(doing="Soll ich mergen?")) == 0
        await x.net.drain()
        assert len(x.net.classify.calls) == 1 and len(x.sent) == 1
    asyncio.run(go())


def test_prefilter_negative_never_calls_model():
    async def go():
        x = _setup()
        x.net.on_packet("operator.status", "dev2-bridge", _status(doing="Tests laufen", open=["Doku"]))
        x.net.on_packet("operator.activity", "dev2-bridge",
                        json.dumps({"lines": ["10:00:01 Bash: pytest", "10:00:02 Edit: x.py"]}).encode())
        await x.net.drain()
        assert x.net.classify.calls == [] and x.sent == []
    asyncio.run(go())


def test_model_no_sends_nothing():
    async def go():
        x = _setup(FakeModel(answer=False))
        x.net.on_packet("operator.status", "dev2-bridge", _status(doing="Was fehlt noch? Ich prüfe es selbst."))
        await x.net.drain()
        assert len(x.net.classify.calls) == 1 and x.sent == []
        x.clock.t += 200
        assert await x.net.sweep() == 0 and not x.hub.board.items
    asyncio.run(go())


def test_helper_board_and_helper_line_carry_sender():
    async def go():
        x = _setup()
        x.net.on_packet("operator.status", "dev2-bridge",
                        json.dumps({"sub": "Mac: Produkt To-dos", "doing": "wartet auf Freigabe für Deploy",
                                    "open": [], "done": []}).encode())
        await x.net.drain()
        x.net.on_packet("operator.activity", "dev2-bridge", json.dumps(
            {"lines": ["10:00:03 relay: Helfer Mac: Ring-Test: brauche OK für Prod-Migration"]}).encode())
        await x.net.drain()
        senders = [ev.get("sender") for _op, ev in x.sent]
        assert senders == ["Mac: Produkt To-dos", "Mac: Ring-Test"]
        assert all(op == "dev2-bridge" for op, _ev in x.sent)
    asyncio.run(go())


# ---- Reaktion des Agenten ----------------------------------------------------------- #
def test_no_question_confirmation_stops_draft():
    async def go():
        x = _setup()
        x.net.on_packet("operator.status", "dev2-bridge", _status(doing="Soll ich mergen?"))
        await x.net.drain()
        qid = x.sent[0][1]["id"]
        assert x.net.rpc_answer("claude-x", {"id": qid, "no_question": True})["status"] == 403
        assert x.net.rpc_answer("dev2-bridge", {"id": "q00000000", "no_question": True})["status"] == 404
        assert x.net.rpc_answer("dev2-bridge", {"id": qid})["status"] == 422
        assert x.net.rpc_answer("dev2-bridge", {"id": qid, "no_question": True}) == {
            "ok": True, "id": qid, "no_question": True}
        x.clock.t += 91
        assert await x.net.sweep() == 0 and not x.hub.board.items
    asyncio.run(go())


def test_no_question_packet_from_cli_stops_draft():
    async def go():
        x = _setup()
        x.net.on_packet("operator.status", "dev2-bridge", _status(doing="Soll ich mergen?"))
        await x.net.drain()
        qid = x.sent[0][1]["id"]
        x.net.on_packet(qc.TOPIC_CHECK, "dev2-bridge", json.dumps({"id": qid, "no_question": True}).encode())
        x.clock.t += 91
        assert await x.net.sweep() == 0
    asyncio.run(go())


def test_decide_by_same_agent_stops_draft_other_agent_does_not():
    async def go():
        x = _setup()
        x.hub.room.remote_participants["claude-x"] = _peer("claude-x", agent=True, name="Claude")
        x.net.on_packet("operator.status", "dev2-bridge", _status(doing="Soll ich mergen?"))
        await x.net.drain()   # ein Modellaufruf gleichzeitig (Rate-Limit)
        x.net.on_packet("operator.status", "claude-x", _status(doing="waiting for your approval to deploy"))
        await x.net.drain()
        assert len(x.sent) == 2
        assert (await _rpc(x.hub, "dev2-bridge", {"question": "Mergen?"}))["ok"] is True
        x.clock.t += 91
        assert await x.net.sweep() == 1
        auto = [i for i in x.hub.board.items.values() if i.auto]
        assert len(auto) == 1 and auto[0].op == "claude-x"
    asyncio.run(go())


def test_decide_during_model_call_sends_no_question_check():
    async def go():
        x = _setup(FakeModel(delay=0.05))
        x.net.on_packet("operator.status", "dev2-bridge", _status(doing="Soll ich mergen?"))
        assert (await _rpc(x.hub, "dev2-bridge", {"question": "Mergen?"}))["ok"] is True
        await x.net.drain()
        assert len(x.net.classify.calls) == 1 and x.sent == [] and x.net.pending == {}
    asyncio.run(go())


def test_open_decision_of_reporter_skips_check():
    async def go():
        x = _setup()
        await _rpc(x.hub, "dev2-bridge", {"question": "Mergen?"})
        x.net.on_packet("operator.status", "dev2-bridge", _status(doing="wartet auf deine Entscheidung #1"))
        await x.net.drain()
        assert x.net.classify.calls == [] and x.sent == []
    asyncio.run(go())


# ---- 90 s: Entwurf ------------------------------------------------------------------- #
def test_after_90s_draft_marked_auto_with_original_as_context_and_delta_announces():
    async def go():
        x = _setup()
        x.net.on_packet("operator.status", "dev2-bridge",
                        _status(doing="PR grün. Soll ich mergen und deployen?"))
        await x.net.drain()
        x.clock.t += 89
        assert await x.net.sweep() == 0
        x.clock.t += 1
        assert await x.net.sweep() == 1
        assert await x.net.sweep() == 0                                   # nur einmal
        (it,) = x.hub.board.items.values()
        assert it.auto and it.state == "open" and it.options == [] and it.op == "dev2-bridge"
        assert it.question == "PR grün. Soll ich mergen und deployen?"
        assert "Automatisch erkannt" in it.context and "PR grün. Soll ich mergen und deployen?" in it.context
        pub = it.public()
        assert pub["auto"] is True
        ups = [o for t, o, _d in x.lp.sent if t == decisions.TOPIC_STATE and o.get("op") == "upsert"]
        assert ups and ups[-1]["item"]["auto"] is True
        assert x.spoken == ["dev2 wartet vielleicht auf dich. Ich habe die Frage als Nummer 1 aufs Board "
                            "gelegt, automatisch erkannt."]
        # nach dem Entwurf: "keine Frage" kommt zu spät
        qid = x.sent[0][1]["id"]
        assert x.net.rpc_answer("dev2-bridge", {"id": qid, "no_question": True})["status"] == 409
    asyncio.run(go())


def test_agent_cannot_answer_change_or_delete_draft_human_can():
    async def go():
        x = _setup()
        x.net.on_packet("operator.status", "dev2-bridge",
                        json.dumps({"sub": "Mac: Produkt To-dos", "doing": "brauche OK für Deploy",
                                    "open": [], "done": []}).encode())
        await x.net.drain()
        x.clock.t += 90
        await x.net.sweep()
        (it,) = x.hub.board.items.values()
        for req in ({"id": it.id, "delete": True, "sender": "Mac: Produkt To-dos"},
                    {"id": it.id, "question": "Anders?", "sender": "Mac: Produkt To-dos"},
                    {"id": it.id, "delete": True}):
            out = await _rpc(x.hub, "dev2-bridge", req)
            assert out["ok"] is False and out["status"] == 403, out
        # Agent "klickt": verworfen, Item bleibt offen
        await x.hub.on_vote(SimpleNamespace(participant=DEV2,
                                            data=json.dumps({"id": it.id, "verdict": "yes"}).encode()))
        assert it.state == "open"
        # Mensch klickt: entschieden, Ereignis an den meldenden Agenten mit sender + auto
        await x.hub.on_vote(SimpleNamespace(participant=INHABER,
                                            data=json.dumps({"id": it.id, "verdict": "no"}).encode()))
        assert it.state == "decided" and it.verdict == "no" and it.by == "Inhaber"
        evs = [(o, d) for t, o, d in x.lp.sent if t == decisions.TOPIC_EVENT]
        assert len(evs) == 1
        ev, dest = evs[0]
        assert dest == ["dev2-bridge"] and ev["verdict"] == "no" and ev["auto"] is True
        assert ev["sender"] == "Mac: Produkt To-dos"
    asyncio.run(go())


def test_human_answers_draft_by_voice():
    async def go():
        x = _setup()
        x.net.on_packet("operator.status", "dev2-bridge", _status(doing="Soll ich mergen?"))
        await x.net.drain()
        x.clock.t += 90
        await x.net.sweep()
        sentence = x.hub.voice("Nummer eins ja", speaker="inhaber")
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        (it,) = x.hub.board.items.values()
        assert sentence and it.state == "decided" and it.verdict == "yes" and it.via == "voice"
    asyncio.run(go())


def test_draft_persists_and_restores_auto_flag():
    x = _setup()
    it = x.hub.board.create_auto("dev2-bridge", "dev2", None, "Mergen?", "ctx")
    b = decisions.Board()
    b.load_dict(json.loads(json.dumps(x.hub.board.to_dict())))
    assert b.items[it.id].auto is True


# ---- Kosten: Budget, Rate-Limit, Fehler ---------------------------------------------- #
def test_rate_limit_per_call_and_call_budget():
    async def go():
        x = _setup(min_gap_s=5.0, per_call=2)
        assert x.net.on_packet("operator.status", "dev2-bridge", _status(doing="Soll ich A?")) == 1
        await x.net.drain()
        # innerhalb von 5 s: nicht geprüft und nicht gemerkt (die Wiederholung darf später)
        assert x.net.on_packet("operator.status", "dev2-bridge", _status(doing="Soll ich B?")) == 0
        x.clock.t += 5
        assert x.net.on_packet("operator.status", "dev2-bridge", _status(doing="Soll ich B?")) == 1
        await x.net.drain()
        x.clock.t += 5
        assert x.net.on_packet("operator.status", "dev2-bridge", _status(doing="Soll ich C?")) == 0  # Budget
        await x.net.drain()
        assert len(x.net.classify.calls) == 2
    asyncio.run(go())


def test_day_budget_file_limits_and_fails_closed(tmp_path):
    p = tmp_path / "qc.json"
    d = qc.DayBudget(2, path=p, now=lambda: 1_760_000_000.0)
    assert d.take() and d.take() and not d.take()
    assert qc.DayBudget(2, path=p, now=lambda: 1_760_000_000.0 + 86400).take()   # neuer Tag
    p.write_text("{kaputt")
    assert not qc.DayBudget(5, path=p).take()                                   # fail-closed
    assert not qc.DayBudget(0, path=tmp_path / "x.json").take()


def test_day_budget_exhausted_no_model_call(tmp_path):
    async def go():
        x = _setup(day=qc.DayBudget(0, path=tmp_path / "b.json"))
        x.net.on_packet("operator.status", "dev2-bridge", _status(doing="Soll ich mergen?"))
        await x.net.drain()
        assert x.net.classify.calls == [] and x.sent == []
    asyncio.run(go())


@pytest.mark.parametrize("model", [FakeModel(exc=RuntimeError("quota")), FakeModel(answer=None),
                                   FakeModel(delay=1.0)])
def test_model_error_timeout_or_unclear_is_silent(model):
    async def go():
        x = _setup(model, timeout_s=0.05)
        x.net.on_packet("operator.status", "dev2-bridge", _status(doing="Soll ich mergen?"))
        await x.net.drain()
        assert x.sent == []
        x.clock.t += 200
        assert await x.net.sweep() == 0 and not x.hub.board.items
    asyncio.run(go())


def test_no_model_means_off():
    async def go():
        x = _setup()
        x.net.classify = None
        assert x.net.on_packet("operator.status", "dev2-bridge", _status(doing="Soll ich mergen?")) == 0
    asyncio.run(go())


def test_logs_only_metadata(caplog):
    caplog.set_level(logging.DEBUG)

    async def go():
        x = _setup()
        x.net.on_packet("operator.status", "dev2-bridge", _status(doing="Soll Projekt Flamingo live gehen?"))
        await x.net.drain()
        x.clock.t += 90
        await x.net.sweep()
    asyncio.run(go())
    assert "[qcheck]" in caplog.text
    text = caplog.text + " ".join(str(r.args) for r in caplog.records)
    assert "Flamingo" not in text


# ---- Bridge / Relay (HTTP) ----------------------------------------------------------- #
@pytest.fixture
def qworker(worker):  # noqa: F811
    """WorkerSim mit Sicherheitsnetz: RPC_CHECK geht an ein Net, Ereignisse als Paket an die Session."""
    clock = Clock()

    async def send(op: str, payload: dict) -> bool:
        await worker.room.local_participant.publish_data(
            json.dumps(payload).encode(), topic=qc.TOPIC_CHECK, destination_identities=[op])
        return True

    async def draft(p):  # noqa: ANN001, ANN202
        return await worker.hub.create_auto(p.op, p.sender, **qc.draft_fields(p))

    net = qc.Net(classify=FakeModel(), send=send, draft=draft, clock=clock, min_gap_s=0.0, stable_s=0.0)
    worker.net, worker.clock = net, clock
    worker.hub.on_agent_decide = net.on_decide
    orig = worker.rpc

    async def rpc(caller: str, method: str, payload: str) -> str:
        if method == qc.RPC_CHECK:
            return json.dumps(net.rpc_answer(caller, json.loads(payload)))
        return await orig(caller, method, payload)
    worker.rpc = rpc
    return worker


def _ask(w, s, text: str, sub: str | None = None) -> str:  # noqa: ANN001
    raw = {"doing": text, "open": [], "done": [], **({"sub": sub} if sub else {})}
    fut = asyncio.run_coroutine_threadsafe(_offer(w.net, s.identity, raw), s.loop)
    fut.result(timeout=3)
    return ""


async def _offer(net: qc.Net, op: str, raw: dict) -> None:
    net.on_packet("operator.status", op, json.dumps(raw).encode())
    await net.drain()


def test_rest_question_check_event_in_next_and_no_question_route(client, qworker):  # noqa: F811
    j = _join(client, name="dev2", identity="dev2-bridge")
    s = bridge.REGISTRY.get(j["session"])
    _ask(qworker, s, "Soll ich mergen?")
    n = client.get("/api/bridge/next?timeout=3", headers=_h(j["session"])).json()
    assert n["type"] == "question_check" and n["quote"] == "Soll ich mergen?" and n["wait_s"] == 90
    qid = n["id"]
    r = client.post("/api/bridge/question_check", headers=_h(j["session"]), json={"id": "q00000000"})
    assert r.status_code == 404
    r = client.post("/api/bridge/question_check", headers=_h(j["session"]), json={"id": qid, "no_question": False})
    assert r.status_code == 422
    r = client.post("/api/bridge/question_check", headers=_h(j["session"]), json={"id": qid})
    assert r.status_code == 200 and r.json() == {"ok": True, "id": qid, "no_question": True}
    qworker.clock.t += 91
    assert asyncio.run_coroutine_threadsafe(qworker.net.sweep(), s.loop).result(3) == 0


def test_rest_decide_no_question_field_and_draft_after_wait(client, qworker):  # noqa: F811
    j = _join(client, name="dev2", identity="dev2-bridge")
    s = bridge.REGISTRY.get(j["session"])
    _ask(qworker, s, "Soll ich A?")
    a = client.get("/api/bridge/next?timeout=3", headers=_h(j["session"])).json()
    r = client.post("/api/bridge/decide", headers=_h(j["session"]), json={"no_question": a["id"], "question": "x"})
    assert r.status_code == 422
    r = client.post("/api/bridge/decide", headers=_h(j["session"]), json={"no_question": a["id"]})
    assert r.status_code == 200 and r.json()["no_question"] is True
    qworker.clock.t += 10
    _ask(qworker, s, "wartet auf deine Freigabe für B")
    b = client.get("/api/bridge/next?timeout=3", headers=_h(j["session"])).json()
    assert b["type"] == "question_check"
    qworker.clock.t += 91
    assert asyncio.run_coroutine_threadsafe(qworker.net.sweep(), s.loop).result(3) == 1
    (it,) = [i for i in qworker.hub.board.items.values() if i.auto]
    r = client.post("/api/bridge/decide", headers=_h(j["session"]), json={"id": it.id, "delete": True})
    assert r.status_code == 403 and "only a human" in r.json()["detail"]
    _vote(qworker, s, it.id, "yes")
    n = client.get("/api/bridge/next?timeout=3", headers=_h(j["session"])).json()
    assert n["type"] == "decision" and n["verdict"] == "yes" and n["auto"] is True


def test_relay_helper_gets_question_check_in_inbox_and_can_confirm(client, qworker):  # noqa: F811
    j = _join(client, name="dev2", identity="dev2-bridge")
    r = client.post("/api/bridge/activity/relay-token", headers=_h(j["session"]), json={"label": "Mac"})
    tok = r.json()["token"]
    s = bridge.REGISTRY.get(j["session"])
    _ask(qworker, s, "brauche OK für Deploy", sub="Mac: Produkt To-dos")
    _wait(lambda: s.relay_inbox.get("Mac: Produkt To-dos"))
    own = client.get("/api/bridge/next?timeout=0.3", headers=_h(j["session"])).json()
    assert own["type"] != "question_check"                        # nie ins eigene next
    got = client.get("/api/activity/relay/next", headers=_h(tok),
                     params={"from": "Produkt To-dos", "timeout": 0}).json()["events"]
    assert len(got) == 1 and got[0]["type"] == "question_check"
    qid = got[0]["id"]
    r = client.post("/api/activity/relay/question_check", headers=_h(tok), json={"from": "Andere", "id": qid})
    assert r.status_code == 403
    r = client.post("/api/activity/relay/decide", headers=_h(tok), json={"from": "Produkt To-dos", "no_question": qid})
    assert r.status_code == 200, r.text
    qworker.clock.t += 91
    assert asyncio.run_coroutine_threadsafe(qworker.net.sweep(), s.loop).result(3) == 0


def test_bridge_ignores_question_check_from_non_worker(client, qworker):  # noqa: F811
    """Nur der Worker (kind agent) darf ein question_check zustellen, kein anderer Agent."""
    j = _join(client, name="dev2", identity="dev2-bridge")
    s = bridge.REGISTRY.get(j["session"])
    fake = {"type": "question_check", "id": "q12345678", "quote": "x", "wait_s": 90, "text": "t"}
    s.loop.call_soon_threadsafe(lambda: s.room.emit("data_received", FakePacket(qc.TOPIC_CHECK, fake, "claude-x")))
    n = client.get("/api/bridge/next?timeout=0.5", headers=_h(j["session"])).json()
    assert n["type"] != "question_check"
    s.loop.call_soon_threadsafe(lambda: s.room.emit("data_received", FakePacket(qc.TOPIC_CHECK, fake, "voice-ai-1")))
    n = client.get("/api/bridge/next?timeout=3", headers=_h(j["session"])).json()
    assert n["type"] == "question_check" and n["id"] == "q12345678"


# ---- Worker-Anbindung ---------------------------------------------------------------- #
def test_worker_builds_net_only_with_key_and_switch(monkeypatch):
    from agent import worker as wk

    x = _setup()
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    assert wk._build_qnet(x.hub.room, x.hub, None, False) is None
    monkeypatch.setenv("GOOGLE_API_KEY", "test")
    monkeypatch.setenv("VOICEHOOK_QCHECK", "off")
    assert wk._build_qnet(x.hub.room, x.hub, None, False) is None
    monkeypatch.setenv("VOICEHOOK_QCHECK", "on")
    monkeypatch.setenv("VOICEHOOK_QCHECK_WAIT_S", "30")
    monkeypatch.setattr(qc, "gemini_classifier", lambda model=None: FakeModel())
    net = wk._build_qnet(x.hub.room, x.hub, None, False)
    assert isinstance(net, qc.Net) and net.wait_s == 30.0
    assert qc.RPC_CHECK in x.lp.rpc and x.hub.on_agent_decide == net.on_decide


def test_default_model_is_flash_lite(monkeypatch):
    monkeypatch.delenv("VOICEHOOK_QCHECK_MODEL", raising=False)
    assert qc.model_name() == "gemini-2.5-flash-lite"
    monkeypatch.setenv("VOICEHOOK_QCHECK_MODEL", "gemini-3.1-flash-lite")
    assert qc.model_name() == "gemini-3.1-flash-lite"
