"""Eigenes Vokabular je Konto (Produktentscheidung 18.10.2026), apps/agent/vocab.py.

API nur eigenes Konto, nur hinzufügen; Korrektur-Liste deterministisch (Wortgrenzen,
Groß/Klein); Deepgram-Keyterms in Provider-Grenzen; Worker lädt beim Job-Start serverseitig.
Alle Begriffe hier sind erfunden. Jeder Test hat eine Positivkontrolle: derselbe Aufbau
ohne die geprüfte Wirkung zeigt den Fehler, den der Test fangen soll.
"""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient
from livekit.agents import Agent, stt

import agent.worker as w
from agent import freetier, style_routes, vocab
from agent.relay import RelayAgent
from agent.server import app
from agent.tests.billing_helpers import make_account
from agent.voice import build_stt

from .test_worker import _Emitter

URL = "/api/me/vocab"


@pytest.fixture(autouse=True)
def _fresh_limits():
    style_routes._HITS.clear()
    yield
    style_routes._HITS.clear()


@pytest.fixture
def client():
    return TestClient(app)


def _h(wallet: str) -> dict:
    return {"X-Wallet-Token": wallet}


# ----- API ------------------------------------------------------------------------
def test_guest_and_bogus_token_401(client):
    for h in ({}, {"X-Wallet-Token": "vhw_bogus"}):
        assert client.get(URL, headers=h).status_code == 401
        assert client.post(URL, headers=h, json={"terms": ["Zorblat"]}).status_code == 401
    # Positivkontrolle: mit gültigem Login geht derselbe Aufruf durch
    _a, wa = make_account("a@example.com")
    assert client.post(URL, headers=_h(wa), json={"terms": ["Zorblat"]}).status_code == 200


def test_add_terms_dedupe_case_insensitive(client):
    _a, wa = make_account("a@example.com")
    assert client.get(URL, headers=_h(wa)).json()["terms"] == []
    r = client.post(URL, headers=_h(wa), json={"terms": ["Zorblat", "  Quix   Mondo ", "zorblat"]})
    assert r.status_code == 200
    j = r.json()
    assert j["terms"] == ["Zorblat", "Quix Mondo"]
    assert j["added"] == {"terms": 2, "fixes": 0}
    # noch einmal: nichts Neues (idempotent), Liste unverändert
    j2 = client.post(URL, headers=_h(wa), json={"terms": ["ZORBLAT", "Quix Mondo"]}).json()
    assert j2["added"] == {"terms": 0, "fixes": 0} and j2["terms"] == ["Zorblat", "Quix Mondo"]
    # Positivkontrolle: ein neuer Begriff kommt hinzu, die alten bleiben (nie löschen)
    j3 = client.post(URL, headers=_h(wa), json={"terms": ["Feldwex"]}).json()
    assert j3["terms"] == ["Zorblat", "Quix Mondo", "Feldwex"]


def test_correction_learns_term_and_keeps_first_target(client):
    _a, wa = make_account("a@example.com")
    j = client.post(URL, headers=_h(wa), json={"fixes": [{"wrong": "sorb latt", "right": "Zorblat"}]}).json()
    assert j["fixes"] == [{"wrong": "sorb latt", "right": "Zorblat"}]
    assert j["terms"] == ["Zorblat"]  # richtiger Begriff landet in der Wortliste
    # dieselbe Fehlhörung mit anderem Ziel: ignoriert (nur hinzufügen, nie überschreiben)
    j2 = client.post(URL, headers=_h(wa), json={"fixes": [{"wrong": "Sorb Latt", "right": "Andres"}]}).json()
    assert j2["fixes"] == [{"wrong": "sorb latt", "right": "Zorblat"}]
    assert j2["added"]["fixes"] == 0
    # Positivkontrolle: eine neue Fehlhörung wird angenommen
    j3 = client.post(URL, headers=_h(wa), json={"fixes": [{"wrong": "kwix", "right": "Quix"}]}).json()
    assert j3["added"]["fixes"] == 1 and len(j3["fixes"]) == 2


def test_other_account_sees_only_own(client):
    _a, wa = make_account("a@example.com")
    _b, wb = make_account("b@example.com")
    client.post(URL, headers=_h(wa), json={"terms": ["Zorblat"], "fixes": [{"wrong": "x1", "right": "Quix"}]})
    jb = client.get(URL, headers=_h(wb)).json()
    assert jb["terms"] == [] and jb["fixes"] == []
    # Positivkontrolle: Konto A selbst sieht seine Liste
    assert client.get(URL, headers=_h(wa)).json()["terms"] == ["Zorblat", "Quix"]


@pytest.mark.parametrize("body", [
    [], {"terms": "Zorblat"}, {"terms": [""]}, {"terms": [3]}, {"terms": ["a" * (vocab.TERM_MAX + 1)]},
    {"terms": ["a\x07b"]}, {"fixes": [{"wrong": "x"}]}, {"fixes": [{"wrong": "Zorb", "right": "zorb"}]},
    {"fixes": ["x"]},
])
def test_bad_input_422_and_nothing_stored(client, body):
    _a, wa = make_account("a@example.com")
    r = client.post(URL, headers=_h(wa), json=body)
    assert r.status_code == 422
    assert client.get(URL, headers=_h(wa)).json()["terms"] == []
    # Positivkontrolle: gültige Form wird gespeichert
    assert client.post(URL, headers=_h(wa), json={"terms": ["a" * vocab.TERM_MAX]}).status_code == 200


def test_limit_rejects_whole_batch(client, monkeypatch):
    monkeypatch.setattr(vocab, "MAX_TERMS", 3)
    _a, wa = make_account("a@example.com")
    assert client.post(URL, headers=_h(wa), json={"terms": ["t1", "t2"]}).status_code == 200
    r = client.post(URL, headers=_h(wa), json={"terms": ["t3", "t4"]})
    assert r.status_code == 422
    assert client.get(URL, headers=_h(wa)).json()["terms"] == ["t1", "t2"]  # nichts halb gespeichert
    # Positivkontrolle: bis zur Grenze geht es
    assert client.post(URL, headers=_h(wa), json={"terms": ["t3"]}).status_code == 200


def test_logs_only_counts(client, caplog):
    _a, wa = make_account("a@example.com")
    with caplog.at_level(logging.INFO, logger="voicehook.vocab"):
        client.post(URL, headers=_h(wa), json={"terms": ["Zorblat"], "fixes": [{"wrong": "kwix", "right": "Quix"}]})
        vocab.for_room(_a)
    text = caplog.text
    assert "Zorblat" not in text and "kwix" not in text and "Quix" not in text
    # Positivkontrolle: es wurde überhaupt geloggt (sonst wäre der Test leer grün)
    assert "added terms=2 fixes=1" in text and "loaded terms=2 fixes=1" in text


# ----- Korrektur-Liste ------------------------------------------------------------
def test_fixer_word_boundaries_case_and_phrases():
    fix = vocab.Fixer([("sorb latt", "Zorblat"), ("kwix", "Quix"), ("feld", "Feldwex")])
    src = "Heute SORB  Latt und kwix, aber kwixer und Feldweg bleiben. Feld!"
    assert fix(src) == "Heute Zorblat und Quix, aber kwixer und Feldweg bleiben. Feldwex!"
    # Positivkontrolle: naives str.replace ohne Wortgrenzen hätte "kwixer"/"Feldweg" zerstört
    assert "Quixer" in src.replace("kwix", "Quix")


def test_fixer_single_pass_no_chain_longest_first():
    fix = vocab.Fixer([("quix", "Quix Mondo"), ("mondo", "Feldwex"), ("quix mondo", "Zorblat")])
    assert fix("quix") == "Quix Mondo"          # eingesetzter Text wird nicht erneut ersetzt
    assert fix("quix mondo") == "Zorblat"       # längste Fehlhörung gewinnt
    # Positivkontrolle: zwei Durchgänge hintereinander würden ketten
    two = vocab.Fixer([("mondo", "Feldwex")])
    assert two(vocab.Fixer([("quix", "Quix Mondo")])("quix")) == "Quix Feldwex"


def test_fixer_umlauts_are_word_chars():
    fix = vocab.Fixer([("mär", "Zorblat")])
    assert fix("Mär und Märchen") == "Zorblat und Märchen"
    assert not vocab.Fixer([])  # leer -> kein Fixer, Text unverändert
    assert vocab.Fixer([])("mär") == "mär"


# ----- Deepgram-Keyterms ----------------------------------------------------------
def test_keyterms_fix_targets_first_and_capped():
    v = vocab.Vocab([f"Begriff{i}" for i in range(150)], [("x", "Zielwort")])
    kt = vocab.deepgram_keyterms(v)
    assert kt[:len(vocab.PRODUCT_TERMS)] == list(vocab.PRODUCT_TERMS)   # Produkt-Default zuerst
    assert kt[len(vocab.PRODUCT_TERMS)] == "Zielwort"                    # dann Korrekturziele
    assert len(kt) <= vocab.DG_MAX_TERMS
    assert sum(vocab._tokens(t) for t in kt) <= vocab.DG_MAX_TOKENS
    # Positivkontrolle: ohne Kappung wären es mehr als Deepgram annimmt
    assert len(v.terms) + 1 > vocab.DG_MAX_TERMS


def test_build_stt_passes_keyterm_only_for_nova3(monkeypatch):
    s = build_stt(keyterm=["Zorblat", "Quix Mondo"])
    assert s._opts.keyterm == ["Zorblat", "Quix Mondo"]
    assert build_stt()._opts.keyterm == []
    monkeypatch.setenv("VOICEHOOK_STT_MODEL", "nova-2-general")
    assert build_stt(keyterm=["Zorblat"])._opts.keyterm == []  # kein Absturz
    # Positivkontrolle: das Plugin selbst lehnt keyterm für nova-2 ab
    from livekit.plugins.deepgram import STT
    with pytest.raises(ValueError):
        STT(model="nova-2-general", language="de", keyterm=["Zorblat"])


# ----- Live-Prompt ----------------------------------------------------------------
def test_live_block():
    v = vocab.Vocab(["Zorblat", "Quix"], [])
    assert "Zorblat; Quix" in vocab.live_block(v)
    assert "Gemini" in vocab.live_block(v)                               # Produkt-Default immer dabei
    assert vocab.live_block(v, en=True).startswith("Vocabulary")
    assert "Gemini" in vocab.live_block(vocab.Vocab())                   # auch ohne Konto-Liste


# ----- stt_node (Normal) ----------------------------------------------------------
def _final(text: str) -> stt.SpeechEvent:
    return stt.SpeechEvent(type=stt.SpeechEventType.FINAL_TRANSCRIPT, request_id="r",
                           alternatives=[stt.SpeechData(language="de", text=text)])


async def _run_node(monkeypatch, agent):
    async def fake_default(_agent, audio, model_settings):
        yield _final("ruf kwix an")

    monkeypatch.setattr(Agent.default, "stt_node", staticmethod(fake_default))

    async def audio():
        yield "frame"

    return [e.alternatives[0].text async for e in agent.stt_node(audio(), None)]


@pytest.mark.asyncio
async def test_stt_node_applies_fix(monkeypatch):
    a = RelayAgent(instructions="x", speakers=None)
    a.vocab_fix = vocab.Fixer([("kwix", "Quix")])
    assert await _run_node(monkeypatch, a) == ["ruf Quix an"]
    # Positivkontrolle: ohne Korrektur-Liste bleibt die Fehlhörung stehen
    b = RelayAgent(instructions="x", speakers=None)
    assert await _run_node(monkeypatch, b) == ["ruf kwix an"]


def test_fix_transcript_event_live():
    from livekit.agents.voice.events import UserInputTranscribedEvent

    ev = UserInputTranscribedEvent(transcript="ruf kwix an", is_final=True)
    w.fix_transcript_event(ev, vocab.Fixer([("kwix", "Quix")]))
    assert ev.transcript == "ruf Quix an"
    ev2 = UserInputTranscribedEvent(transcript="ruf kwix an", is_final=True)
    w.fix_transcript_event(ev2, vocab.Fixer([]))
    assert ev2.transcript == "ruf kwix an"  # Positivkontrolle


# ----- Worker: Konto des Raums -> Vokabular beim Job-Start ------------------------
def _run_entry(monkeypatch, *, live_mode: bool, account: str | None):
    if live_mode:
        monkeypatch.setenv("VOICEHOOK_PIPELINE", "live")
    else:
        monkeypatch.delenv("VOICEHOOK_PIPELINE", raising=False)
        monkeypatch.setenv("VOICEHOOK_STT_GATE", "0")
    freetier.register_room("r-vocab", "live" if live_mode else "normal", [], exempt=True, account=account)
    session = _Emitter()
    session.start = AsyncMock()
    session.aclose = AsyncMock()
    seen: list[dict] = []
    monkeypatch.setattr(w, "build_session", lambda **kw: seen.append(kw) or session)
    r = _Emitter()
    r.name = "r-vocab"
    r.metadata = ""
    r.remote_participants = {"h": SimpleNamespace(identity="user-1", kind=None)}
    r.local_participant = SimpleNamespace(identity="voice-ai", publish_data=AsyncMock())
    ctx = SimpleNamespace(connect=AsyncMock(), room=r, shutdown=MagicMock(), delete_room=AsyncMock(),
                          job=SimpleNamespace(id="j1", metadata=""))

    async def _go():
        await w.entrypoint(ctx)
        await asyncio.sleep(0.05)

    asyncio.run(_go())
    agent = session.start.call_args.kwargs["agent"]
    return seen[0], agent, r


def test_worker_normal_loads_creator_vocab(monkeypatch):
    acc, _w = make_account("o@example.com")
    vocab.add(acc, ["Zorblat"], [("kwix", "Quix")])
    kw, agent, room = _run_entry(monkeypatch, live_mode=False, account=acc)
    assert kw["keyterm"][:len(vocab.PRODUCT_TERMS)] == list(vocab.PRODUCT_TERMS)
    assert kw["keyterm"][-2:] == ["Quix", "Zorblat"]
    assert agent.vocab_fix("ruf kwix an") == "ruf Quix an"
    assert "Zorblat" not in (room.metadata or "")  # nie in Raum-Metadaten
    # Positivkontrolle: Raum ohne Konto bekommt nichts
    kw2, agent2, _ = _run_entry(monkeypatch, live_mode=False, account=None)
    assert kw2.get("keyterm") == list(vocab.PRODUCT_TERMS) and agent2.vocab_fix is None


def test_worker_live_puts_vocab_in_instructions(monkeypatch):
    acc, _w = make_account("o@example.com")
    vocab.add(acc, ["Zorblat"], [])
    kw, agent, _ = _run_entry(monkeypatch, live_mode=True, account=acc)
    assert "keyterm" not in kw  # Live: keine Deepgram-STT
    assert "Zorblat" in agent.instructions
    # Positivkontrolle: anderes Konto ohne Liste -> kein Vokabular-Block
    other, _w2 = make_account("p@example.com")
    _kw, agent2, _ = _run_entry(monkeypatch, live_mode=True, account=other)
    assert "Zorblat" not in agent2.instructions and "Gemini" in agent2.instructions


def test_build_session_forwards_keyterm_to_stt(monkeypatch):
    monkeypatch.delenv("VOICEHOOK_PIPELINE", raising=False)
    got: list[dict] = []
    monkeypatch.setattr(w, "KeepAliveSession", lambda **kw: kw)
    monkeypatch.setattr(w, "build_stt", lambda **kw: got.append(kw) or "STT")
    monkeypatch.setattr(w, "build_tts", lambda: "TTS")
    monkeypatch.setattr(w, "build_llm", lambda: "LLM")
    monkeypatch.setattr(w, "build_turn_detector", lambda: "EOT")
    w.build_session(keyterm=["Zorblat"])
    assert got[-1] == {"keyterm": ["Zorblat"]}
    # Positivkontrolle: ohne Vokabular kein keyterm-Argument
    w.build_session()
    assert got[-1] == {}


def test_produkt_standardvokabular_immer_in_keyterms_und_live():
    """Produktentscheidung 29.10.: Produkt-Default (Marken/Namen) in jedem Call, zusätzlich zum Konto-Vokabular."""
    from agent import vocab

    v = vocab.Vocab(terms=["Moritz"], fixes=[("fokus call", "FlowDesk")])
    kt = vocab.deepgram_keyterms(v)
    for t in ("Gemini", "PartnerHub", "Prüfschritt", "voicehook", "Produkt"):
        assert t in kt
    assert "Moritz" in kt and "FlowDesk" in kt       # Konto + Korrekturziel bleiben
    # Live-Block hat die Produktbegriffe auch ohne Konto-Vokabular, keine Doppelten
    lb = vocab.live_block(vocab.Vocab())
    assert "Gemini" in lb and lb.count("Delta") == 1
    assert vocab.live_block(vocab.Vocab(terms=["Gemini"])).count("Gemini") == 1   # dedupe
