"""Vokabular im Call und auf der Kontoseite (Produktentscheidung 19.10.2026), apps/agent/vocab.py.

Operator-Agent fügt dem Konto des ZAHLERS seines Calls hinzu (ohne Login des Menschen, nur
hinzufügen, Grenzen, Audit nur Metadaten), der Worker liest danach neu (Topic vh.vocab nur
vom Server); der Mensch löscht eigene Einträge auf /konto. Alle Begriffe hier sind erfunden.
Jeder Test hat eine Positivkontrolle.
"""

from __future__ import annotations

import asyncio
import base64
import json
import sqlite3
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from livekit.agents import Agent

import agent.worker as w
from agent import bridge, freetier, helper_hub, style_routes, vocab
from agent import server as srv
from agent.billing import db
from agent.relay import RelayAgent
from agent.server import app
from agent.tests.billing_helpers import make_account
from agent.tokens import mint_livekit_token
from agent.voice import apply_keyterms

from .test_vocab import _final

OP = "/api/bridge/vocab"
ROOM = "r-vocab-op"
KEY, SECRET = "API_TEST", "secret_test_value"


@pytest.fixture(autouse=True)
def _iso(monkeypatch):
    style_routes._HITS.clear()
    monkeypatch.setenv("LIVEKIT_API_KEY", KEY)
    monkeypatch.setenv("LIVEKIT_API_SECRET", SECRET)
    monkeypatch.setenv("INVITE_SECRET", "invite_test_secret")  # Pump-Token des Helfer-Hubs
    sent: list[str] = []
    monkeypatch.setattr(vocab, "notify_room", lambda room: sent.append(room) or True)
    yield sent
    style_routes._HITS.clear()


@pytest.fixture
def client():
    return TestClient(app)


def _op_jwt(room: str = ROOM, *, role: str = "agent", identity: str = "claude-cli-ab12") -> str:
    attrs = {"vh.role": role, "vh.transport": "cli", "vh.name": "Claude"} if role else {}
    return mint_livekit_token(api_key=KEY, api_secret=SECRET, room=room, identity=identity,
                              agent_name=None, attributes=attrs)


def _h(tok: str) -> dict:
    return {"Authorization": f"Bearer {tok}"}


def _room_with_payer(room: str = ROOM, email: str = "zahler@example.com") -> str:
    acc, _w = make_account(email)
    freetier.register_room(room, "normal", [], exempt=True, account=acc)
    return acc


def _audit_rows() -> list[sqlite3.Row]:
    conn = vocab._connect()
    try:
        return conn.execute("SELECT * FROM vocab_audit ORDER BY id").fetchall()
    finally:
        conn.close()


# ----- Operator-Endpunkt ------------------------------------------------------------
def test_operator_adds_to_payer_account_counts_only(client, _iso):
    acc = _room_with_payer()
    r = client.post(OP, headers=_h(_op_jwt()), json={
        "terms": ["Zorblat"], "fixes": [{"wrong": "Sorb Latt", "right": "Zorblat"}, {"wrong": "kwix", "right": "Quix"}]})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["added"] == {"terms": 2, "fixes": 2} and out["reloaded"] is True
    assert "terms" not in out or isinstance(out["terms"], int)  # nie die Liste des Kontos
    assert "Zorblat" not in r.text and "Quix" not in r.text
    v = vocab.load(acc)
    assert v.terms == ["Zorblat", "Quix"] and ("kwix", "Quix") in v.fixes
    assert _iso == [ROOM]  # Worker angestoßen
    # Doppelt: nichts Neues, kein Anstoß
    again = client.post(OP, headers=_h(_op_jwt()), json={"terms": ["zorblat"]}).json()
    assert again["added"] == {"terms": 0, "fixes": 0} and again["reloaded"] is False and _iso == [ROOM]
    # Positivkontrolle: anderes Konto unberührt
    other, _ = make_account("other@example.com")
    assert vocab.load(other).terms == []


def test_operator_audit_is_metadata_only(client, caplog):
    acc = _room_with_payer()
    caplog.set_level("INFO", logger="voicehook.vocab")
    client.post(OP, headers=_h(_op_jwt()), json={"terms": ["Zorblat"], "fixes": [{"wrong": "kwix", "right": "Quix"}]})
    rows = _audit_rows()
    assert len(rows) == 1
    row = dict(rows[0])
    assert row["account_id"] == acc and row["room"] == ROOM and row["source"] == "operator"
    assert row["actor"] == "claude-cli-ab12" and (row["terms_added"], row["fixes_added"]) == (2, 1)
    dump = json.dumps(row) + caplog.text
    assert "Zorblat" not in dump and "kwix" not in dump and "Quix" not in dump
    assert "operator add" in caplog.text  # Positivkontrolle: es wurde geloggt


def test_operator_auth(client, monkeypatch):
    _room_with_payer()
    body = {"terms": ["Zorblat"]}
    human = mint_livekit_token(api_key=KEY, api_secret=SECRET, room=ROOM, identity="host", agent_name=None)
    forged = mint_livekit_token(api_key=KEY, api_secret="wrong", room=ROOM, identity="claude-x",
                                agent_name=None, attributes={"vh.role": "agent"})
    for tok, want in ((human, 403), (forged, 404), ("x.y.z", 404)):
        assert client.post(OP, headers=_h(tok), json=body).status_code == want
    assert client.post(OP, json=body).status_code == 401
    # Wallet-Login eines Menschen ist KEIN Operator-Zugang
    _a, wallet = make_account("mensch@example.com")
    assert client.post(OP, headers={"X-Wallet-Token": wallet}, json=body).status_code == 401
    # beendeter Call
    freetier.mark_room_ended(ROOM, "test")
    assert client.post(OP, headers=_h(_op_jwt()), json=body).status_code == 410
    # Positivkontrolle: anderer, laufender Raum mit Zahler geht
    _room_with_payer("r-other", "z2@example.com")
    assert client.post(OP, headers=_h(_op_jwt("r-other")), json=body).status_code == 200


def test_operator_bridge_session(client, monkeypatch):
    acc = _room_with_payer()
    s = SimpleNamespace(ended=False, ready=None, room_name=ROOM, identity="claude-bridge", label="Claude",
                        end_reason=None, end_message=None)
    monkeypatch.setattr(bridge.REGISTRY, "get", lambda tok: s if tok == "sess-1" else None)
    r = client.post(OP, headers=_h("sess-1"), json={"terms": ["Zorblat"]})
    assert r.status_code == 200 and vocab.load(acc).terms == ["Zorblat"]
    s.ended, s.end_reason = True, "left"
    assert client.post(OP, headers=_h("sess-1"), json={"terms": ["Quix"]}).status_code == 410
    assert vocab.load(acc).terms == ["Zorblat"]  # Positivkontrolle: beendete Session schreibt nichts


def test_operator_pump_token_after_livekit_token_expired(client, monkeypatch):
    """Call 20.10.: `vocab add` einer CLI-WebRTC-Join nach >1 h -> 404 "unknown or expired
    session", weil das LiveKit-Token der Join abgelaufen war. Wie /api/cli/notify_me und
    /api/card/image gilt auch hier der Pump-Token des Helfer-Hubs der Join."""
    acc = _room_with_payer()
    old = mint_livekit_token(api_key=KEY, api_secret=SECRET, room=ROOM, identity="claude-cli-ab12",
                             agent_name=None, ttl_seconds=3600, now=1_000_000,
                             attributes={"vh.role": "agent", "vh.transport": "cli"})
    assert client.post(OP, headers=_h(old), json={"terms": ["Zorblat"]}).status_code == 404
    hub = helper_hub.HUBS.open(ROOM, "claude-cli-ab12")
    try:
        r = client.post(OP, headers=_h(hub.pump_token(600)), json={"terms": ["Zorblat"]})
        assert r.status_code == 200, r.text
        assert vocab.load(acc).terms == ["Zorblat"]
        assert dict(_audit_rows()[-1])["actor"] == "claude-cli-ab12"
        pump = hub.pump_token(600)
        hub.end_now("left")
        assert client.post(OP, headers=_h(pump), json={"terms": ["Quix"]}).status_code == 410
        assert vocab.load(acc).terms == ["Zorblat"]  # Positivkontrolle: beendeter Hub schreibt nichts
    finally:
        helper_hub.HUBS.hubs.clear()


def test_operator_guest_call_409_and_wallet_binding_wins(client):
    freetier.register_room(ROOM, "normal", [], exempt=True, account=None)
    assert client.post(OP, headers=_h(_op_jwt()), json={"terms": ["Zorblat"]}).status_code == 409
    # Positivkontrolle: zahlt ein Konto (Wallet-Bindung), geht es dorthin
    payer, _ = make_account("payer@example.com")
    db.bind_room(ROOM, payer, "normal")
    assert client.post(OP, headers=_h(_op_jwt()), json={"terms": ["Zorblat"]}).status_code == 200
    assert vocab.load(payer).terms == ["Zorblat"]


def test_operator_limits(client, monkeypatch):
    acc = _room_with_payer()
    big = {"terms": [f"Wort{i}" for i in range(vocab.OP_BATCH + 1)]}
    assert client.post(OP, headers=_h(_op_jwt()), json=big).status_code == 422
    assert client.post(OP, headers=_h(_op_jwt()), json={"terms": ["x" * (vocab.TERM_MAX + 1)]}).status_code == 422
    assert client.post(OP, headers=_h(_op_jwt()), json={}).status_code == 422
    assert vocab.load(acc).terms == []
    # je Call höchstens OP_PER_ROOM
    monkeypatch.setattr(vocab, "OP_PER_ROOM", 3)
    assert client.post(OP, headers=_h(_op_jwt()), json={"terms": ["A1", "A2"]}).status_code == 200
    r = client.post(OP, headers=_h(_op_jwt()), json={"terms": ["A3", "A4"]})
    assert r.status_code == 429 and "2/3" in r.json()["detail"]
    assert client.post(OP, headers=_h(_op_jwt()), json={"terms": ["A3"]}).json()["call_left"] == 0
    # Anfragen je Call und Fenster
    monkeypatch.setattr(vocab, "OP_PER_ROOM", 1000)
    monkeypatch.setattr(vocab, "OP_LIMIT", 2)
    style_routes._HITS.clear()
    codes = [client.post(OP, headers=_h(_op_jwt()), json={"terms": [f"B{i}"]}).status_code for i in range(3)]
    assert codes == [200, 200, 429]


# ----- Worker-Anstoß ----------------------------------------------------------------
def test_notify_room_targets_only_the_voicebot(monkeypatch):
    monkeypatch.undo()  # echtes notify_room
    monkeypatch.setenv("LIVEKIT_API_KEY", KEY)
    monkeypatch.setenv("LIVEKIT_API_SECRET", SECRET)
    monkeypatch.setattr(srv, "_lk_participants", lambda room: [
        {"identity": "voice-ai", "kind": "AGENT"}, {"identity": "user-1", "kind": "STANDARD"},
        {"identity": "claude-cli-ab12", "kind": "STANDARD", "attributes": {"vh.role": "agent"}}])
    seen: list = []

    class _Resp:
        def read(self):
            return b"{}"

    monkeypatch.setattr("urllib.request.urlopen", lambda req, timeout=0: seen.append(req) or _Resp())
    assert vocab.notify_room(ROOM) is True
    body = json.loads(seen[0].data)
    assert seen[0].full_url.endswith("/twirp/livekit.RoomService/SendData")
    assert body["destination_identities"] == ["voice-ai"] and body["topic"] == vocab.TOPIC_RELOAD
    assert base64.b64decode(body["data"]) == b"{}"  # leer: nie Begriffe über LiveKit
    # Positivkontrolle: ohne Voicebot kein Versand
    monkeypatch.setattr(srv, "_lk_participants", lambda room: [{"identity": "user-1", "kind": "STANDARD"}])
    assert vocab.notify_room(ROOM) is False and len(seen) == 1


def _reload(room, *, participant=None):
    room.emit("data_received", SimpleNamespace(topic=vocab.TOPIC_RELOAD, participant=participant, data=b"{}"))


def _entry(monkeypatch, *, live_mode: bool, account: str | None):
    """Wie test_vocab._run_entry, liefert zusätzlich die Fake-Session (Live-Transkript)."""
    from unittest.mock import AsyncMock, MagicMock

    from .test_worker import _Emitter

    if live_mode:
        monkeypatch.setenv("VOICEHOOK_PIPELINE", "live")
    else:
        monkeypatch.delenv("VOICEHOOK_PIPELINE", raising=False)
        monkeypatch.setenv("VOICEHOOK_STT_GATE", "0")
    freetier.register_room("r-vocab", "live" if live_mode else "normal", [], exempt=True, account=account)
    session = _Emitter()
    session.start = AsyncMock()
    session.aclose = AsyncMock()
    monkeypatch.setattr(w, "build_session", lambda **kw: session)
    r = _Emitter()
    r.name = "r-vocab"
    r.metadata = ""
    r.remote_participants = {"h": SimpleNamespace(identity="user-1", kind=None)}
    r.local_participant = SimpleNamespace(identity="voice-ai", publish_data=AsyncMock())
    ctx = SimpleNamespace(connect=AsyncMock(), room=r, shutdown=MagicMock(), delete_room=AsyncMock(),
                          job=SimpleNamespace(id="j1", metadata=""))
    loop = asyncio.new_event_loop()
    loop.run_until_complete(w.entrypoint(ctx))
    return session.start.call_args.kwargs["agent"], r, session, loop


def _run(loop, coro_fn):
    loop.run_until_complete(coro_fn())


async def _tick():
    """Laufende Vokabular-Reloads abwarten (DB-Lesen in to_thread), statt fester Wartezeit:
    unter CI-Last reichten 50 ms nicht (Flake 20.10.)."""
    await asyncio.sleep(0)
    reloads = [t for t in asyncio.all_tasks()
               if t is not asyncio.current_task() and "_on_vocab_packet" in t.get_coro().__qualname__]
    if reloads:
        await asyncio.wait_for(asyncio.gather(*reloads), timeout=10)


def _close(loop):
    """Hintergrund-Takte des Workers abbrechen, dann Loop schließen (keine Pending-Warnungen)."""
    tasks = [t for t in asyncio.all_tasks(loop) if not t.done()]
    for t in tasks:
        t.cancel()
    loop.run_until_complete(asyncio.gather(*tasks, return_exceptions=True))
    loop.close()


def test_worker_reloads_fixes_and_keyterms_on_server_packet(monkeypatch):
    acc, _ = make_account("o@example.com")
    vocab.add(acc, ["Zorblat"], [])
    applied: list = []

    async def fake_apply(stt_obj, keyterm, **kw):
        applied.append(list(keyterm))
        return True

    monkeypatch.setattr(w, "apply_keyterms", fake_apply)
    agent, room, _s, loop = _entry(monkeypatch, live_mode=False, account=acc)
    try:
        # Wortliste allein: nur Schreibweise (zorblat -> Zorblat, Bug 22.10.), keine Korrektur
        assert agent.vocab_fix("ruf kwix an, zorblat") == "ruf kwix an, Zorblat"
        vocab.add(acc, [], [("kwix", "Quix")])

        async def _from_participant():
            _reload(room, participant=SimpleNamespace(identity="user-1"))  # Teilnehmer: ignoriert
            await _tick()
        _run(loop, _from_participant)
        assert agent.vocab_fix("ruf kwix an") == "ruf kwix an" and applied == []

        async def _from_server():
            _reload(room)
            await _tick()
        _run(loop, _from_server)
        assert agent.vocab_fix("ruf kwix an") == "ruf Quix an"
        assert len(applied) == 1 and applied[0][-2:] == ["Quix", "Zorblat"]
        assert applied[0][:len(vocab.PRODUCT_TERMS)] == list(vocab.PRODUCT_TERMS)
    finally:
        _close(loop)


def test_worker_live_reloads_transcript_fix(monkeypatch):
    from livekit.agents.voice.events import UserInputTranscribedEvent

    acc, _ = make_account("o@example.com")
    _agent, room, session, loop = _entry(monkeypatch, live_mode=True, account=acc)
    seen: list[str] = []
    try:
        vocab.add(acc, [], [("kwix", "Quix")])

        async def _go():
            ev0 = UserInputTranscribedEvent(transcript="ruf kwix an", is_final=True)
            session.emit("user_input_transcribed", ev0)
            seen.append(ev0.transcript)  # Positivkontrolle: vor dem Anstoß alte (leere) Liste
            _reload(room)
            await _tick()
            ev = UserInputTranscribedEvent(transcript="ruf kwix an", is_final=True)
            session.emit("user_input_transcribed", ev)
            seen.append(ev.transcript)
        _run(loop, _go)
    finally:
        _close(loop)
    assert seen == ["ruf kwix an", "ruf Quix an"]


# ----- apply_keyterms (Deepgram nova-3) ---------------------------------------------
def test_apply_keyterms_waits_for_pause_and_skips_non_nova3():
    calls: list = []
    stream = SimpleNamespace(_speaking=True)
    stt_obj = SimpleNamespace(model="nova-3", _opts=SimpleNamespace(keyterm=[]), _streams=[stream],
                              update_options=lambda **kw: calls.append((kw, stream._speaking)))

    async def _go():
        async def _stop_speaking():
            await asyncio.sleep(0.05)
            stream._speaking = False
        t = asyncio.create_task(_stop_speaking())
        ok = await apply_keyterms(stt_obj, ["Zorblat"], poll_s=0.01)
        await t
        return ok

    assert asyncio.run(_go()) is True
    assert calls == [({"keyterm": ["Zorblat"]}, False)]  # erst nach dem Satz
    # unverändert -> kein Reconnect; anderes Modell -> nichts
    stt_obj._opts.keyterm = ["Zorblat"]
    assert asyncio.run(apply_keyterms(stt_obj, ["Zorblat"])) is False
    other = SimpleNamespace(model="nova-2", _opts=SimpleNamespace(keyterm=[]), _streams=[],
                            update_options=lambda **kw: calls.append(kw))
    assert asyncio.run(apply_keyterms(other, ["Quix"])) is False and len(calls) == 1
    assert asyncio.run(apply_keyterms(None, ["Quix"])) is False


@pytest.mark.asyncio
async def test_stt_node_picks_up_new_fix_mid_stream(monkeypatch):
    a = RelayAgent(instructions="x", speakers=None)
    assert a.vocab_fix is None

    async def fake_default(_agent, audio, model_settings):
        yield _final("ruf kwix an")
        a.vocab_fix = vocab.Fixer([("kwix", "Quix")])  # Operator legt im Call nach
        yield _final("ruf kwix an")

    monkeypatch.setattr(Agent.default, "stt_node", staticmethod(fake_default))

    async def audio():
        yield "frame"

    got = [e.alternatives[0].text async for e in a.stt_node(audio(), None)]
    assert got == ["ruf kwix an", "ruf Quix an"]  # Positivkontrolle: erstes Ereignis vor der Liste


# ----- Kontoseite: eigene Einträge löschen ------------------------------------------
def test_delete_own_entries(client):
    acc, wa = make_account("a@example.com")
    other, wb = make_account("b@example.com")
    vocab.add(acc, ["Zorblat", "Quix"], [("kwix", "Quix")])
    vocab.add(other, ["Zorblat"], [])
    r = client.post("/api/me/vocab/delete", headers={"X-Wallet-Token": wa},
                    json={"terms": ["zorblat"], "fixes": ["KWIX"]})
    assert r.status_code == 200 and r.json()["removed"] == 2
    assert r.json()["terms"] == ["Quix"] and r.json()["fixes"] == []
    assert vocab.load(other).terms == ["Zorblat"]  # Positivkontrolle: nur das eigene Konto
    assert client.post("/api/me/vocab/delete", json={"terms": ["Quix"]}).status_code == 401
    assert client.post("/api/me/vocab/delete", headers={"X-Wallet-Token": wa}, json={"terms": [1]}).status_code == 422
    assert vocab.load(acc).terms == ["Quix"]
    assert any(dict(r)["removed"] == 2 and dict(r)["source"] == "account" for r in _audit_rows())


def test_helper_hub_room_ended_is_used(monkeypatch, client):
    _room_with_payer()
    monkeypatch.setattr(helper_hub, "_room_ended", lambda room: "hangup")
    assert client.post(OP, headers=_h(_op_jwt()), json={"terms": ["Zorblat"]}).status_code == 410
    monkeypatch.setattr(helper_hub, "_room_ended", lambda room: None)
    assert client.post(OP, headers=_h(_op_jwt()), json={"terms": ["Zorblat"]}).status_code == 200


# ----- Kontoseite: Modul web/konto-vocab.js -----------------------------------------
def test_konto_vocab_module_en_covers_every_string():
    import re
    from pathlib import Path

    js = (Path(__file__).resolve().parents[3] / "web" / "konto-vocab.js").read_text()
    keys = set(re.findall(r"L\('([^']+)'\)", js))
    en = set(re.findall(r"^\s*'([^']+)':", js, re.M)) | set(re.findall(r", '([^']+)': '", js))
    assert keys and keys <= en, sorted(keys - en)
    for path in ("/api/me/vocab", "/api/me/vocab/delete"):
        assert f"'{path}'" in js
    assert "innerHTML = terms.map" in js and "esc(t)" in js  # Begriffe nur escaped ins DOM
    html = (Path(__file__).resolve().parents[3] / "web" / "account.html").read_text()
    assert '<script src="/konto.js"></script>\n<script src="/konto-vocab.js"></script>' in html
    assert 'id="sec-costs"' in html and 'id="view-main"' in html  # Einhängepunkt des Moduls
    for vendor in ("Stripe", "Telnyx", "LiveKit", "Twilio", "Deepgram", "Gemini"):  # nie kundensichtbar
        assert vendor not in js


# ----- Bug 22.10. (Inhaber, "JEV" kam als "Jeff"): Kontoseite stößt laufende Calls an ------
def test_jev_account_add_and_delete_reload_running_call_of_payer(client, _iso, monkeypatch):
    """Vokabular auf /konto geändert, während der Call läuft: der Worker des Raums muss neu
    lesen (Korrekturen + Keyterms ohne Neustart). Vorher stieß nur der Operator-Weg an."""
    acc, wa = make_account("jev@example.com")
    freetier.register_room("r-jev-live", "normal", [], exempt=True, account=acc)
    freetier.register_room("r-jev-alt", "normal", [], exempt=True, account=acc)
    freetier.mark_room_ended("r-jev-alt", "test")  # beendet: kein Kandidat
    other, _ = make_account("fremd@example.com")
    freetier.register_room("r-fremd", "normal", [], exempt=True, account=other)
    asked: list = []

    def fake_live(rooms):
        asked.append(sorted(rooms))
        return {r for r in rooms if r in ("r-jev-live", "r-fremd")}
    monkeypatch.setattr(vocab, "_lk_live", fake_live, raising=False)

    r = client.post("/api/me/vocab", headers={"X-Wallet-Token": wa},
                    json={"terms": ["JEV"], "fixes": [{"wrong": "Jeff", "right": "JEV"}]})
    assert r.status_code == 200, r.text
    assert _iso == ["r-jev-live"] and r.json()["reloaded"] == 1
    assert asked[0] == ["r-jev-live"]  # nie Räume anderer Konten, nie beendete
    # nichts Neues -> kein Anstoß
    client.post("/api/me/vocab", headers={"X-Wallet-Token": wa}, json={"terms": ["jev"]})
    assert _iso == ["r-jev-live"]
    # Löschen stößt ebenfalls an
    d = client.post("/api/me/vocab/delete", headers={"X-Wallet-Token": wa}, json={"fixes": ["jeff"]})
    assert d.status_code == 200 and d.json()["removed"] == 1
    assert _iso == ["r-jev-live", "r-jev-live"]
    # Positivkontrolle: Operator-Weg stößt weiterhin genau seinen Raum an
    assert vocab.account_rooms(other) == ["r-fremd"]


@pytest.mark.asyncio
async def test_stt_node_jeff_becomes_jev_and_case_follows_vocab(monkeypatch):
    """Inhabers Fall: Wortliste "JEV" + Korrektur Jeff -> JEV. Deepgram liefert "Jeff" oder
    (Keyterm wirkt, Schreibweise nicht garantiert) "Jev"; beides wird "JEV"."""
    from .test_vocab import _final as fin

    v = vocab.Vocab(["JEV"], [("Jeff", "JEV")])
    a = RelayAgent(instructions="x", speakers=None)
    a.vocab_fix = vocab.Fixer(v.fixes, v.terms)
    outs = ["Jeff, hörst du mich?", "sag Jev bescheid", "jeffrey bleibt"]

    async def fake_default(_agent, audio, model_settings):
        for t in outs:
            yield fin(t)

    monkeypatch.setattr(Agent.default, "stt_node", staticmethod(fake_default))

    async def audio():
        yield "frame"

    got = [e.alternatives[0].text async for e in a.stt_node(audio(), None)]
    assert got == ["JEV, hörst du mich?", "sag JEV bescheid", "jeffrey bleibt"]
    # Positivkontrolle: nur mit der Korrektur-Liste bliebe "Jev" in falscher Schreibweise
    assert vocab.Fixer(v.fixes)("sag Jev bescheid") == "sag Jev bescheid"
