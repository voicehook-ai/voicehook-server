"""Live-Bug 21.10.2026 (Raum vivid-ivory-spark-JSZ3): nach Neuimport eines frischen Helfer-
Credentials (gleicher helper_name) konnten Helfer ihre eigenen alten Fragen nicht mehr
löschen (Filter + CRM 10 Fragen, voicehook-dev 6), 403 "only the agent that created this
decision may change or delete it"; mit dem Limit je Call war das Board voll.

Ursache: decisions.Board.apply prüfte Besitz je (op, sender) mit sender = "<Token-Label>:
<from>". Neues Credential = anderes Label, MCP -> CLI = andere op. Fix: Besitz folgt dem
Helfer (helper_ident = Session-Name) innerhalb des Calls. Positivkontrolle: Credential
eines anderen Calls bleibt 403, fremder Helfer bleibt 403."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from agent.tokens import mint_relay_token, verify_relay_token

from .test_bridge import _env, _h, _wait  # noqa: F401  (_env: Fixture)
from .test_decide_bridge import WorkerSim, _vote
from .test_helper_access import (  # noqa: F401  (Fixtures)
    _cli_hub,
    _cli_worker,
    _helper_decide,
    _iso,
    _serve_decide,
    client,
)


def _decide(client, w, tok, pump, body):  # noqa: F811
    th, res = _helper_decide(client, tok, body)
    _serve_decide(client, w, pump)
    th.join(5)
    return res[0]


def test_new_credential_same_helper_deletes_its_old_questions(client, monkeypatch):  # noqa: F811
    w = WorkerSim()
    _cli_worker(w)
    out, keys = _cli_hub(client, monkeypatch, label="devbox")
    ids = [_decide(client, w, out["token"], keys["pump"], {"from": "voicehook-dev", "question": f"Q{i}?"}).json()["id"]
           for i in range(2)]
    # frisches Credential desselben Calls, anderes Label (helper-import auf anderem Rechner)
    fresh = client.post("/api/helper/credential", headers=_h(keys["pump"]), json={"label": "laptop-01"}).json()["token"]
    r = _decide(client, w, fresh, keys["pump"], {"from": "voicehook-dev", "id": ids[0], "delete": True})
    assert r.status_code == 200 and r.json()["deleted"] is True
    # fremder Helfer mit dem frischen Credential: weiter 403
    r = _decide(client, w, fresh, keys["pump"], {"from": "Filter + CRM", "id": ids[1], "delete": True})
    assert r.status_code == 403
    assert list(w.hub.board.items) == [ids[1]]


def test_credential_of_another_call_is_403(client, monkeypatch):  # noqa: F811
    _out, keys = _cli_hub(client, monkeypatch)
    v = verify_relay_token(_out["token"])
    foreign = mint_relay_token("other-room-X1Y2", v.exp, v.sid, "devbox")
    r = client.post("/api/activity/relay/decide", headers=_h(foreign),
                    json={"from": "voicehook-dev", "id": "d00000000", "delete": True})
    assert r.status_code == 403


def test_answer_to_old_question_reaches_new_credential(client, monkeypatch):  # noqa: F811
    """Ergänzung 21.10. ("Features und Bugs" #30): Frage mit Credential A, Wechsel auf B
    (gleicher helper_name, anderes Label), Klick-Antwort kommt bei relay/next von B an.
    Ein anderer Helfer sieht sie nicht."""
    w = WorkerSim()
    _cli_worker(w)
    out, keys = _cli_hub(client, monkeypatch, label="devbox")
    did = _decide(client, w, out["token"], keys["pump"], {"from": "Features und Bugs", "question": "Q?", "options": ["a", "b"]}).json()["id"]
    fresh = client.post("/api/helper/credential", headers=_h(keys["pump"]), json={"label": "laptop-01"}).json()["token"]
    s = SimpleNamespace(loop=client.portal.call(asyncio.get_running_loop))
    _vote(w, s, did, "option", 0)
    _wait(lambda: any(t == "operator.decision" for t, _o, _d in w.sent))
    _t, ev, _dest = next(x for x in w.sent if x[0] == "operator.decision")
    assert client.post("/api/helper/pump/answer", headers=_h(keys["pump"]),
                       json={"sender": ev["sender"], "event": ev}).status_code == 200
    other = client.get("/api/activity/relay/next", headers=_h(fresh), params={"from": "Andere", "timeout": 0}).json()
    assert other == {"events": []}
    got = client.get("/api/activity/relay/next", headers=_h(fresh),
                     params={"from": "Features und Bugs", "timeout": 0}).json()["events"]
    assert [(e["id"], e["verdict"]) for e in got] == [(did, "option")]
