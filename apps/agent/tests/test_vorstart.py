"""Vorstart (vorstart.py): LLM-Anfrage bei Beginn der Stille vorziehen, Commit und Ton bleiben bei der Freigabe.

Repro-first je Pflicht:
  1. Start bei Beginn der Stille, Commit erst nach der Mindeststille (Ton nie früher als bisher).
  2. Weitersprechen / neues fertiges Stück / Turn zu: verworfen, nichts übernommen.
  3. Höchstens ein Vorstart je Stille; mit Vorlauf erst kurz vor der Freigabe (Denkpause).
  4. llm_node übernimmt nur die exakt gleiche Anfrage (Relay, Positivkontrolle + abweichender Kontext).
  5. Schalter aus: alter Weg.
Synthetische Texte, keine Kundendaten.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import logging
import re
from pathlib import Path

import pytest
from livekit.agents import Agent, llm

from agent import deltastream as dstream
from agent import lang as call_lang
from agent import vorstart
from agent.deltastream import DeltaStream
from agent.vorstart import Vorstart

ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture(autouse=True)
def _env(monkeypatch):  # noqa: ANN001, ANN202
    monkeypatch.setattr(call_lang, "_current", "de")
    monkeypatch.setenv(vorstart.ENV, "1")      # Standard ist AUS (Review #1159); die Tests prüfen den Vorstart
    monkeypatch.delenv(vorstart.ENV_LEAD, raising=False)
    monkeypatch.setenv(dstream.ENV_MIN_SILENCE, "0.3")
    monkeypatch.setenv(dstream.ENV_THINK_PAUSE, "0")


def _strom(**kw):  # noqa: ANN003, ANN202
    seen = {"commits": [], "vs": [], "drop": []}
    s = DeltaStream(commit=lambda: seen["commits"].append(asyncio.get_running_loop().time()),
                    redecide=lambda: None, agent_speaking=lambda: False, **kw)
    s.vorstart_fn = lambda: seen["vs"].append(asyncio.get_running_loop().time())
    s.vorstart_drop = seen["drop"].append
    return s, seen


async def _satz(s, text: str = "Wie spät ist es?") -> float:  # noqa: ANN001
    s.on_user_state(speaking=True)
    s.on_transcript(final=True, text=text)
    s.on_user_state(speaking=False)          # Stille beginnt
    return asyncio.get_running_loop().time()


# ----- 1. Zeitpunkt: Anfrage sofort, Commit wie bisher -----
async def test_vorstart_bei_stille_commit_erst_nach_mindeststille():
    s, seen = _strom()
    t0 = await _satz(s)
    assert len(seen["vs"]) == 1 and seen["vs"][0] - t0 < 0.05     # Anfrage sofort bei Beginn der Stille
    assert seen["commits"] == []                                   # Commit (und damit Ton) noch nicht
    await asyncio.sleep(0.4)
    assert len(seen["commits"]) == 1 and seen["commits"][0] - t0 >= 0.29   # Freigabe unverändert nach 0,3 s


async def test_ohne_vorstart_gleicher_commit_zeitpunkt(monkeypatch):  # Positivkontrolle: Schalter aus
    monkeypatch.setenv(vorstart.ENV, "off")
    s, seen = _strom()
    t0 = await _satz(s)
    await asyncio.sleep(0.4)
    assert seen["vs"] == [] and len(seen["commits"]) == 1 and seen["commits"][0] - t0 >= 0.29


# ----- 2. Verwerfen -----
async def test_weitersprechen_verwirft_und_kein_commit():
    s, seen = _strom()
    await _satz(s)
    seen["drop"].clear()                      # Aufrufe vor dem Vorstart sind ohne Wirkung (nichts aktiv)
    await asyncio.sleep(0.1)
    s.on_user_state(speaking=True)            # spricht weiter, bevor die Mindeststille um ist
    assert seen["drop"] == ["spricht"]
    await asyncio.sleep(0.4)
    assert seen["commits"] == []              # nichts freigegeben, nichts hörbar


async def test_neues_fertiges_stueck_verwirft():
    s, seen = _strom()
    await _satz(s)
    seen["drop"].clear()
    s.on_transcript(final=True, text="Und das Wetter?")   # Nachzügler-Final in der Stille
    assert seen["drop"] == ["text"]


async def test_turn_zu_verwirft():
    s, seen = _strom()
    await _satz(s)
    s.close("befehl")                         # fester Befehl schließt den Turn
    assert "turn_zu" in seen["drop"]


# ----- 3. Höchstens einmal je Stille, Vorlauf -----
async def test_hoechstens_ein_vorstart_je_stille():
    s, seen = _strom()
    await _satz(s)
    s._act("stille")                          # zweites Update in derselben Stille
    s._act("stille")
    assert len(seen["vs"]) == 1
    s.on_user_state(speaking=True)            # neue Stille: neuer Vorstart erlaubt
    s.on_transcript(final=True, text="Noch was.")
    s.on_user_state(speaking=False)
    assert len(seen["vs"]) == 2


async def test_vorlauf_startet_erst_kurz_vor_der_freigabe(monkeypatch):
    monkeypatch.setenv(dstream.ENV_MIN_SILENCE, "0.5")
    monkeypatch.setenv(vorstart.ENV_LEAD, "0.2")
    s, seen = _strom()
    t0 = await _satz(s)
    assert seen["vs"] == []
    await asyncio.sleep(0.4)
    assert len(seen["vs"]) == 1 and 0.25 <= seen["vs"][0] - t0 < 0.4   # 0,5 - 0,2 = 0,3 s nach Beginn
    await asyncio.sleep(0.2)
    assert len(seen["commits"]) == 1


async def test_kein_vorstart_mit_offenem_interim_oder_finalize():
    s, seen = _strom()
    s.on_user_state(speaking=True)
    s.on_transcript(final=True, text="Wie spät")
    s.on_transcript(final=False, text="ist es")   # Interim offen: Commit wartet auf livekit, Text unklar
    s.on_user_state(speaking=False)
    assert seen["vs"] == []
    s2, seen2 = _strom(flush=lambda: True)        # Finalize angefragt: erst mit dem letzten Stück
    s2.on_user_state(speaking=True)
    s2.on_transcript(final=False, text="Wie spät")
    s2.on_user_state(speaking=False)
    assert seen2["vs"] == []
    s2.on_transcript(final=True, text="Wie spät ist es?")
    assert len(seen2["vs"]) == 1


# ----- Vorstart-Objekt -----
async def _gen(chunks, closed, gate=None):  # noqa: ANN001, ANN202
    try:
        for i, c in enumerate(chunks):
            if gate is not None and i == 1:
                await gate.wait()
            yield c
    finally:
        closed.append(1)


async def test_take_gleiche_anfrage_liefert_puffer_und_rest(caplog):
    caplog.set_level(logging.INFO, logger="voicehook.vorstart")
    vs, closed, gate = Vorstart(), [], asyncio.Event()
    assert vs.start(("fp",), lambda: _gen(["[antwort] Es ", "ist zwölf."], closed, gate))
    await asyncio.sleep(0.05)
    got = vs.take(("fp",))
    assert got is not None and not vs.active
    first = await got.__anext__()
    gate.set()
    rest = [c async for c in got]
    assert [first, *rest] == ["[antwort] Es ", "ist zwölf."] and closed == [1]
    assert "[vorstart] genutzt gewinn_ms=" in caplog.text


async def test_take_anderer_kontext_verwirft_und_schliesst(caplog):
    caplog.set_level(logging.INFO, logger="voicehook.vorstart")
    vs, closed, gate = Vorstart(), [], asyncio.Event()
    vs.start(("a",), lambda: _gen(["x", "y"], closed, gate))
    await asyncio.sleep(0.01)
    assert vs.take(("b",)) is None and not vs.active
    await asyncio.sleep(0.01)                 # verworfen: sofort abgebrochen, Strom geschlossen, ohne gate
    assert closed == [1] and "verworfen grund=kontext" in caplog.text


async def test_ttl_gibt_frei(monkeypatch):
    monkeypatch.setattr(vorstart, "VORSTART_TTL_S", 0.05)
    vs, closed = Vorstart(), []
    vs.start(("a",), lambda: _gen(["x", "y"], closed, asyncio.Event()))
    await asyncio.sleep(0.1)
    assert not vs.active and closed == [1] and vs.dropped == 1


async def test_fehler_im_vorstart_erreicht_den_uebernehmer():
    async def kaputt():  # noqa: ANN202
        yield "[antwort] a"
        raise RuntimeError("netz")

    vs = Vorstart()
    vs.start(("a",), kaputt)
    await asyncio.sleep(0.01)
    got = vs.take(("a",))
    with pytest.raises(RuntimeError):
        [c async for c in got]


def test_lead_wert_mit_grenzen(monkeypatch):
    monkeypatch.delenv(vorstart.ENV_LEAD, raising=False)
    assert vorstart.lead_s() == 0.8
    for bad in ("x", "-1", "99"):
        monkeypatch.setenv(vorstart.ENV_LEAD, bad)
        assert vorstart.lead_s() == 0.8


# ----- 4. Relay: Übernahme nur bei exakt gleicher Anfrage -----
def _relay(monkeypatch):  # noqa: ANN001, ANN202
    from agent.tests.test_deltastream import _relay_ds

    _s, agent, ds, seen, _f = _relay_ds()
    calls: list = []

    async def fake_llm_node(_agent, ctx, _tools, _ms):  # noqa: ANN001, ANN202
        calls.append(list(ctx.items))
        yield "[antwort] Es ist zwölf."

    monkeypatch.setattr(Agent.default, "llm_node", fake_llm_node)
    agent.vorstart = Vorstart()
    agent._vs_args = (agent.bound_tools([]), None)
    return agent, ds, seen, calls


async def _real_turn(agent, ds, seen, user: str) -> str:  # noqa: ANN001
    ds.on_transcript(final=True)
    seen["commits"][-1].done_()
    ctx = agent.chat_ctx.copy()
    msg = ctx.add_message(role="user", content=user)
    ds.mark(msg)
    got = [c async for c in agent.llm_node(ctx, [], None)]
    return "".join(c if isinstance(c, str) else (c.delta.content or "") for c in got)


async def test_relay_gleiche_anfrage_wird_uebernommen(monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    agent, ds, seen, calls = _relay(monkeypatch)
    agent.pending_user_text = lambda: "Wie spät ist es?"
    assert agent.delta_prefetch() is True
    await asyncio.sleep(0.01)
    assert len(calls) == 1                                    # vorgezogene Anfrage läuft
    text = await _real_turn(agent, ds, seen, "Wie spät ist es?")
    assert text == "Es ist zwölf." and len(calls) == 1        # übernommen, keine zweite Anfrage
    assert "[vorstart] genutzt" in caplog.text and seen["closed"] == 1


async def test_relay_anderer_text_frische_anfrage(monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    agent, ds, seen, calls = _relay(monkeypatch)
    agent.pending_user_text = lambda: "Wie spät ist es?"
    agent.delta_prefetch()
    await asyncio.sleep(0.01)
    text = await _real_turn(agent, ds, seen, "Wie spät ist es in Tokio?")   # Commit nahm anderen Text
    assert text == "Es ist zwölf." and len(calls) == 2                       # frisch gefragt
    assert "verworfen grund=kontext" in caplog.text
    assert calls[1][-2].text_content == "Wie spät ist es in Tokio?" or any(
        getattr(i, "text_content", None) == "Wie spät ist es in Tokio?" for i in calls[1])


async def test_relay_kein_vorstart_bei_wartendem_abbruch(monkeypatch):
    agent, _ds, _seen, calls = _relay(monkeypatch)
    agent.pending_user_text = lambda: "Wie spät ist es?"
    agent.barge_pending = lambda: True        # Unterbrechungs-Kontext würde beim Aufruf verbraucht
    assert agent.delta_prefetch() is False and calls == []


# ----- erster_ton (#1163): übernommener Vorstart meldet quelle=vorstart, frische Anfrage quelle=llm -----
def _erster_ton(ds, caplog) -> str:  # noqa: ANN001
    import time

    ds.spoke_end = time.monotonic()
    ds.on_agent_state(speaking=True)
    return re.search(r"erster_ton quelle=(\w+)", caplog.text).group(1)


async def test_relay_genutzt_meldet_erster_ton_vorstart(monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    agent, ds, seen, calls = _relay(monkeypatch)
    agent.pending_user_text = lambda: "Wie spät ist es?"
    assert agent.delta_prefetch() is True
    await asyncio.sleep(0.01)
    await _real_turn(agent, ds, seen, "Wie spät ist es?")
    assert len(calls) == 1 and "[vorstart] genutzt" in caplog.text
    assert _erster_ton(ds, caplog) == "vorstart"


async def test_relay_frische_anfrage_meldet_erster_ton_llm(monkeypatch, caplog):  # Positivkontrolle
    caplog.set_level(logging.INFO)
    agent, ds, seen, calls = _relay(monkeypatch)
    agent.pending_user_text = lambda: "Wie spät ist es?"
    agent.delta_prefetch()
    await asyncio.sleep(0.01)
    await _real_turn(agent, ds, seen, "Wie spät ist es in Tokio?")
    assert len(calls) == 2 and "verworfen grund=kontext" in caplog.text
    assert _erster_ton(ds, caplog) == "llm"


# ----- own_mark (#1155): fälliger Unterbrechungsmarker ändert den Kontext -> Vorstart nie übernehmen -----
async def test_relay_own_mark_verwirft_vorstart(monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    agent, ds, seen, calls = _relay(monkeypatch)
    agent.pending_user_text = lambda: "Wie spät ist es?"
    assert agent.delta_prefetch() is True
    await asyncio.sleep(0.01)
    agent.own_mark = lambda _said="": "[Unterbrechung] zuletzt gesagt: Punkt eins."   # beim Aufruf fällig
    text = await _real_turn(agent, ds, seen, "Wie spät ist es?")
    assert text == "Es ist zwölf." and len(calls) == 2                     # frisch gefragt, mit Marker
    assert "verworfen grund=own_mark" in caplog.text and "[vorstart] genutzt" not in caplog.text
    assert _erster_ton(ds, caplog) == "llm"


async def test_relay_kein_vorstart_bei_faelligem_own_mark(monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    agent, _ds, _seen, calls = _relay(monkeypatch)
    agent.pending_user_text = lambda: "Wie spät ist es?"
    agent.own_mark_pending = lambda: True     # VAD-Start in Deltas eigener Ausgabe wartet auf den Aufruf
    assert agent.delta_prefetch() is False and calls == []
    assert "[vorstart] aus grund=own_mark" in caplog.text


# ----- Review #1159 (Kopf d128002f): Blocker 1–5 -----
# 1. Zombie-Strom: übernommen, aber nie gelesen (Consumer wartet in _after_operator, Person unterbricht)
async def test_genommen_nie_gelesen_bricht_nach_ttl_ab(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="voicehook.vorstart")
    monkeypatch.setattr(vorstart, "VORSTART_TTL_S", 0.05)
    vs, closed, gate, fresh = Vorstart(), [], asyncio.Event(), []

    async def _fresh():  # noqa: ANN202
        fresh.append(1)
        yield "[antwort] frisch"

    vs.start(("fp",), lambda: _gen(["[antwort] a", "b", "c", "d", "e"], closed, gate))
    await asyncio.sleep(0.01)
    got = vs.take(("fp",), fresh=_fresh)
    assert got is not None
    await asyncio.sleep(0.1)                  # niemand liest: TTL läuft nach take weiter
    assert closed == [1]                      # Anfrage abgebrochen, bevor sie zu Ende lief
    gate.set()
    await asyncio.sleep(0.01)
    assert "verworfen grund=nie_gelesen nach_take=ja" in caplog.text and "genutzt gewinn" not in caplog.text
    assert [c async for c in got] == ["[antwort] frisch"] and fresh == [1]   # liest er doch: frisch wie bisher


async def test_genommen_ungelesen_unterbrechen_bricht_ab(caplog):
    caplog.set_level(logging.INFO, logger="voicehook.vorstart")
    vs, closed, gate = Vorstart(), [], asyncio.Event()
    vs.start(("fp",), lambda: _gen(["[antwort] a", "b", "c"], closed, gate))
    await asyncio.sleep(0.01)
    got = vs.take(("fp",), fresh=None)
    vs.drop("spricht")                        # Person spricht wieder, Strom wartet noch ungelesen
    await asyncio.sleep(0.01)
    assert closed == [1] and "verworfen grund=spricht nach_take=ja" in caplog.text
    assert (vs.used, vs.dropped) == (0, 1)
    gate.set()
    assert [c async for c in got] == []       # ohne Ersatz: nichts, nie die abgebrochene Antwort


async def test_genommen_und_gelesen_bleibt_bei_verwerfen(caplog):  # Positivkontrolle: laufende Antwort unberührt
    caplog.set_level(logging.INFO, logger="voicehook.vorstart")
    vs, closed, gate = Vorstart(), [], asyncio.Event()
    vs.start(("fp",), lambda: _gen(["[antwort] a", "b"], closed, gate))
    await asyncio.sleep(0.01)
    got = vs.take(("fp",))
    first = await got.__anext__()
    vs.drop("spricht")
    gate.set()
    assert [first, *[c async for c in got]] == ["[antwort] a", "b"] and "nach_take=ja" not in caplog.text


# 2. Standard AUS
def test_vorstart_standard_aus(monkeypatch):
    monkeypatch.delenv(vorstart.ENV, raising=False)
    assert vorstart.enabled() is False
    for on in ("1", "on", "an", "true"):
        monkeypatch.setenv(vorstart.ENV, on)
        assert vorstart.enabled() is True


async def test_ohne_env_kein_vorstart(monkeypatch):
    monkeypatch.delenv(vorstart.ENV, raising=False)
    s, seen = _strom()
    t0 = await _satz(s)
    await asyncio.sleep(0.4)
    assert seen["vs"] == [] and len(seen["commits"]) == 1 and seen["commits"][0] - t0 >= 0.29


# 3. Kundengeld: über den echten Abrechnungspfad (worker._on_metrics -> _book_metric -> Wallet)
def _wallet_call(monkeypatch, scenario):  # noqa: ANN001, ANN202
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock

    import agent.worker as w

    from .test_worker import _Emitter

    monkeypatch.delenv("VOICEHOOK_PIPELINE", raising=False)
    monkeypatch.setenv("VOICEHOOK_STT_GATE", "0")
    session = _Emitter()
    session.start, session.aclose = AsyncMock(), AsyncMock()
    session.say = MagicMock(return_value=SimpleNamespace(wait_for_playout=AsyncMock()))
    session.generate_reply = MagicMock(return_value=SimpleNamespace(wait_for_playout=AsyncMock()))
    monkeypatch.setattr(w, "build_session", lambda **_: session)
    r = _Emitter()
    r.name, r.remote_participants = "r1", {}
    r.local_participant = SimpleNamespace(identity="voice-ai", publish_data=AsyncMock())
    ctx = SimpleNamespace(connect=AsyncMock(), room=r, job=SimpleNamespace(id="j1"),
                          shutdown=MagicMock(), delete_room=AsyncMock())

    async def _go():  # noqa: ANN202
        await w.entrypoint(ctx)
        await scenario(session)

    asyncio.run(_go())


def _llm_metric(cancelled: bool):  # noqa: ANN202
    from livekit.agents.metrics import LLMMetrics

    return LLMMetrics(label="g", request_id="r", timestamp=0.0, duration=1.0, ttft=0.1, cancelled=cancelled,
                      completion_tokens=50, prompt_tokens=20000, prompt_cached_tokens=0, total_tokens=20050,
                      tokens_per_second=0.0)


def _livekit_like_stream(session, metrics):  # noqa: ANN001, ANN202
    """Wie livekit: der Strom legt seinen Metrik-Task beim Anlegen an (im Pump-Task, Kontext-Kopie) und meldet die
    LLMMetrics später, hier einmal vor und einmal nach dem Verwerfen bzw. der Übernahme."""
    from types import SimpleNamespace

    async def _emit():  # noqa: ANN202
        for delay, m in metrics:
            await asyncio.sleep(delay)
            session.emit("metrics_collected", SimpleNamespace(metrics=m))

    async def _s():  # noqa: ANN202
        asyncio.get_running_loop().create_task(_emit())
        yield "[antwort] x"
        await asyncio.sleep(1)

    return _s()


def _paid():  # noqa: ANN202
    from agent.billing import db

    from .billing_helpers import paid_account

    acc = paid_account(1000, session_id="cs_vs")[0]
    db.bind_room("r1", acc, "normal")
    return acc


def test_verworfener_vorstart_bucht_nie_aufs_wallet(monkeypatch, caplog):
    from agent.billing import db

    caplog.set_level(logging.INFO)
    acc = _paid()

    async def _scenario(session):  # noqa: ANN001, ANN202
        vs = Vorstart()
        vs.start(("fp",), lambda: _livekit_like_stream(session, [(0.0, _llm_metric(False)),
                                                                 (0.05, _llm_metric(True))]))
        await asyncio.sleep(0.02)             # erste Metrik kommt, solange der Vorstart offen ist
        vs.drop("spricht")
        await asyncio.sleep(0.1)              # zweite Metrik (cancelled) nach dem Verwerfen

    _wallet_call(monkeypatch, _scenario)
    assert db.balance_ueur(acc) == 10_000_000                       # kein Cent von der Person
    assert caplog.text.count("[vorstart] nicht_berechnet grund=spricht in=20000 cache=0 out=50") == 2
    assert "[llm-cost]" not in caplog.text


def test_uebernommener_vorstart_wird_wie_jeder_aufruf_gebucht(monkeypatch, caplog):  # Positivkontrolle
    from agent.billing import db

    caplog.set_level(logging.INFO)
    acc = _paid()

    async def _scenario(session):  # noqa: ANN001, ANN202
        vs = Vorstart()
        vs.start(("fp",), lambda: _livekit_like_stream(session, [(0.0, _llm_metric(False))]))
        await asyncio.sleep(0.02)             # Metrik zurückgehalten, solange offen
        got = vs.take(("fp",))                # Übernahme: ersetzt den normalen Aufruf, jetzt gebucht
        await got.__anext__()
        await got.aclose()
        await asyncio.sleep(0.01)

    _wallet_call(monkeypatch, _scenario)
    assert db.balance_ueur(acc) < 10_000_000 and caplog.text.count("[llm-cost]") == 1   # genau eine (vorstart)
    assert "nicht_berechnet" not in caplog.text


# Review/Ilka (Kopf 7120a523): genommen, aber ungelesen verworfen -> nie gebucht, nie doppelt
def test_genommen_ungelesen_verworfen_bucht_nie(monkeypatch, caplog):
    from agent.billing import db

    caplog.set_level(logging.INFO)
    acc = _paid()

    async def _scenario(session):  # noqa: ANN001, ANN202
        vs = Vorstart()
        vs.start(("fp",), lambda: _livekit_like_stream(session, [(0.0, _llm_metric(False)),
                                                                 (0.03, _llm_metric(True))]))
        await asyncio.sleep(0.02)             # erste Metrik da, solange offen
        got = vs.take(("fp",))                # genommen ...
        await asyncio.sleep(0.03)             # zweite Metrik kommt, genommen und noch ungelesen
        vs.drop("spricht")                    # ... und vor dem ersten Lesen verworfen
        await asyncio.sleep(0.01)
        assert [c async for c in got] == []   # ohne Ersatz-Anfrage: nichts

    _wallet_call(monkeypatch, _scenario)
    assert db.balance_ueur(acc) == 10_000_000
    assert caplog.text.count("[vorstart] nicht_berechnet grund=spricht") == 2 and "[llm-cost]" not in caplog.text


def test_genommen_ttl_dann_gelesen_bucht_genau_einmal_fresh(monkeypatch, caplog):
    from agent.billing import db

    caplog.set_level(logging.INFO)
    monkeypatch.setattr(vorstart, "VORSTART_TTL_S", 0.05)
    acc = _paid()
    booked: list = []

    async def _scenario(session):  # noqa: ANN001, ANN202
        from types import SimpleNamespace

        async def _fresh():  # noqa: ANN202   frische Ersatzanfrage: Metrik im Task des Lesers, ohne Vorstart-Lauf
            booked.append("fresh")
            session.emit("metrics_collected", SimpleNamespace(metrics=_llm_metric(False)))
            yield "[antwort] frisch"

        vs = Vorstart()
        vs.start(("fp",), lambda: _livekit_like_stream(session, [(0.0, _llm_metric(False))]))
        await asyncio.sleep(0.02)
        got = vs.take(("fp",), fresh=_fresh)
        await asyncio.sleep(0.1)              # Consumer wartet (z. B. _after_operator 12 s > TTL): nie_gelesen
        assert [c async for c in got] == ["[antwort] frisch"]
        await asyncio.sleep(0.01)

    _wallet_call(monkeypatch, _scenario)
    assert booked == ["fresh"] and caplog.text.count("[llm-cost]") == 1          # genau eine Buchung
    assert "nicht_berechnet grund=nie_gelesen" in caplog.text and db.balance_ueur(acc) < 10_000_000


def test_buchungsfehler_sichtbar(caplog):   # Nit Bodo: nie still verschluckt, nur Typ
    caplog.set_level(logging.INFO, logger="voicehook.vorstart")

    def _kaputt(_m) -> None:  # noqa: ANN001
        raise ValueError("geheim")

    vorstart._book(object(), _kaputt)
    assert "[vorstart] buchung fehler=ValueError" in caplog.text and "geheim" not in caplog.text


def test_intercept_fehler_bucht_trotzdem(monkeypatch):   # Nit Ilka: Rückfall auf Buchen
    from agent.billing import db

    acc = _paid()

    def _kaputt(_m, _b):  # noqa: ANN001, ANN202
        raise RuntimeError("x")

    monkeypatch.setattr(vorstart, "intercept", _kaputt)

    async def _scenario(session):  # noqa: ANN001, ANN202
        from types import SimpleNamespace

        session.emit("metrics_collected", SimpleNamespace(metrics=_llm_metric(False)))
        await asyncio.sleep(0)

    _wallet_call(monkeypatch, _scenario)
    assert db.balance_ueur(acc) < 10_000_000


# 4. Nachbau ohne Nebenwirkung auf den Schnappschuss
async def test_prefetch_verstellt_schnappschuss_nicht(monkeypatch):
    agent, _ds, _seen, _calls = _relay(monkeypatch)
    agent.pending_user_text = lambda: "Wie spät ist es?"
    agent.snapshot, agent.snapshot_anchor, agent.snapshot_force = None, "anker-1", True
    assert agent.delta_prefetch() is True
    agent.vorstart.drop("spricht")
    assert (agent.snapshot, agent.snapshot_anchor, agent.snapshot_force) == (None, "anker-1", True)


# 5. Äquivalenz über livekits echten Pfad: Nachricht wie AgentActivity._user_turn_completed_task, dann
#    on_user_turn_completed auf der Kopie, insert, llm_node
async def test_relay_echter_pfad_kontext_identisch(monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    agent, ds, seen, calls = _relay(monkeypatch)
    agent.pending_user_text = lambda: "Wie spät ist es?"
    assert agent.delta_prefetch() is True
    await asyncio.sleep(0.01)
    ds.on_transcript(final=True)
    seen["commits"][-1].done_()
    msg = llm.ChatMessage(role="user", content=["Wie spät ist es?"], transcript_confidence=0.93)
    turn_ctx = agent.chat_ctx.copy()
    await agent.on_user_turn_completed(turn_ctx, new_message=msg)
    turn_ctx.insert(msg)
    got = [c async for c in agent.llm_node(turn_ctx, [], None)]
    text = "".join(c if isinstance(c, str) else (c.delta.content or "") for c in got)
    assert text == "Es ist zwölf." and len(calls) == 1               # übernommen, keine zweite Anfrage
    assert "[vorstart] genutzt" in caplog.text and "kontext_fehl=0" in caplog.text


async def test_fehler_im_vorstart_plant_den_commit_trotzdem(monkeypatch):   # Nit deltastream: D2 nie riskieren
    def _kaputt() -> float:
        raise RuntimeError("x")

    monkeypatch.setattr(vorstart, "lead_s", _kaputt)
    s, seen = _strom()
    t0 = await _satz(s)
    await asyncio.sleep(0.4)
    assert len(seen["commits"]) == 1 and seen["commits"][0] - t0 >= 0.29


async def test_spaeter_vorstart_prueft_laufenden_aufruf_neu(monkeypatch):   # Nit deltastream: _go prüft neu
    monkeypatch.setenv(vorstart.ENV_LEAD, "0.1")
    s, seen = _strom()
    await _satz(s)                            # Vorstart erst 0,1 s vor der Freigabe (nach 0,2 s)
    s.inflight = 7                            # inzwischen läuft ein Aufruf
    await asyncio.sleep(0.25)
    assert seen["vs"] == []


def test_fingerprint_enthaelt_werkzeug_schema():   # Nit: gleicher Name, anderes Schema = andere Anfrage
    from livekit.agents import function_tool

    @function_tool(name="karte", description="Karte zeigen")
    async def a(titel: str) -> str:
        return titel

    @function_tool(name="karte", description="Karte zeigen")
    async def b(titel: str, farbe: str) -> str:
        return titel + farbe

    assert vorstart.fingerprint([], [a], None) == vorstart.fingerprint([], [a], None)
    assert vorstart.fingerprint([], [a], None) != vorstart.fingerprint([], [b], None)


def test_pin_private_livekit_felder_fuer_wartenden_text():   # Nit worker.py: private Felder, an die Version gebunden
    import inspect

    from livekit.agents import __version__ as lk_version
    from livekit.agents.voice import agent_activity, audio_recognition

    assert lk_version == "1.8.11"
    assert '"livekit-agents==1.8.11"' in (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert "self._audio_recognition" in inspect.getsource(agent_activity.AgentActivity)
    assert "self._audio_transcript" in inspect.getsource(audio_recognition.AudioRecognition)


# ----- Verbrauch messen (Team 10.12.): Tokens aus der usage in jeder verworfen-/genutzt-Zeile -----
def _usage_chunk(prompt: int, cached: int, out: int):  # noqa: ANN202
    return llm.ChatChunk(id="u", usage=llm.CompletionUsage(prompt_tokens=prompt, prompt_cached_tokens=cached,
                                                            completion_tokens=out, total_tokens=prompt + out))


_ZAEHLER = r"gestartet=\d+ genutzt=\d+ verworfen=\d+ kontext_fehl=\d+$"
_VERWORFEN = re.compile(r"\[vorstart\] verworfen grund=\w+ nach_take=(ja|nein) nach_ms=\d+ antwort_da=(ja|nein) "
                        r"prompt_tok_est=(\d+|-) out_chunks=\d+ " + _ZAEHLER)
_GENUTZT = re.compile(r"\[vorstart\] genutzt gewinn_ms=\d+ vorlauf_ms=\d+ prompt_tok=(\d+|-) cache_tok=(\d+|-) "
                      r"out_tok=(\d+|-) " + _ZAEHLER)


async def test_verworfen_bricht_sofort_ab_und_loggt_schaetzung(caplog):
    """Einwand Koordination 10.12.: kein Zu-Ende-Lesen (das erzeugte genau die Ausgabe-Kosten). Sofort abbrechen,
    Zeile sofort, mit lokaler Zählung der Anfrage und den bis dahin empfangenen Stücken."""
    caplog.set_level(logging.INFO, logger="voicehook.vorstart")
    vs, closed, gate = Vorstart(), [], asyncio.Event()
    vs.start((("ctx",) * 200, (), "None"), lambda: _gen(["[antwort] Es ist", _usage_chunk(12600, 7000, 9)], closed, gate))
    await asyncio.sleep(0.01)
    vs.drop("spricht")
    line = next(r.getMessage() for r in caplog.records if "verworfen" in r.getMessage())   # sofort, ohne gate
    assert _VERWORFEN.match(line) and "out_chunks=1" in line
    est = int(re.search(r"prompt_tok_est=(\d+)", line).group(1))
    assert est == len(repr(("ctx",) * 200)) // 4
    await asyncio.sleep(0.01)
    assert closed == [1]                      # Strom geschlossen, das usage-Stück kam nie
    gate.set()
    await asyncio.sleep(0.01)
    assert sum("verworfen" in r.getMessage() for r in caplog.records) == 1


async def test_genutzt_zeile_tokens_am_stromende(caplog):
    caplog.set_level(logging.INFO, logger="voicehook.vorstart")
    vs, closed = Vorstart(), []
    vs.start(("a",), lambda: _gen(["[antwort] Zwölf.", _usage_chunk(12000, 11000, 4)], closed))
    await asyncio.sleep(0.01)
    got = [c async for c in vs.take(("a",))]
    assert len(got) == 2
    line = next(r.getMessage() for r in caplog.records if "genutzt" in r.getMessage())
    assert _GENUTZT.match(line) and "prompt_tok=12000 cache_tok=11000 out_tok=4" in line


async def test_genutzt_ohne_usage_strich(caplog):
    caplog.set_level(logging.INFO, logger="voicehook.vorstart")
    vs = Vorstart()
    vs.start(("a",), lambda: _gen(["[antwort] x"], []))
    await asyncio.sleep(0.01)
    _ = [c async for c in vs.take(("a",))]
    line = next(r.getMessage() for r in caplog.records if "genutzt" in r.getMessage())
    assert _GENUTZT.match(line) and "prompt_tok=- cache_tok=- out_tok=-" in line


def _kosten():  # noqa: ANN202
    spec = importlib.util.spec_from_file_location("vorstart_kosten", ROOT / "scripts" / "vorstart_kosten.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_kostenskript_zaehlt_nur_json_je_raum_und_tag():
    k = _kosten()

    def j(msg: str, room: str = "r1", ts: str = "2026-12-11T10:00:00") -> str:
        return json.dumps({"message": msg, "timestamp": ts, "job_id": "j", "room": room})

    v = ("[vorstart] verworfen grund=spricht nach_ms=300 antwort_da=ja prompt_tok_est=9000 out_chunks=2 "
         "gestartet=1 genutzt=0 verworfen=1")
    g = ("[vorstart] genutzt gewinn_ms={g} vorlauf_ms=900 prompt_tok={p} cache_tok=11000 out_tok=8 gestartet=2 "
         "genutzt=1 verworfen=2")
    lines = [
        j("[vorstart] start nr=1"), "[vorstart] start nr=1",            # Textzeile zählt nicht doppelt
        j(v), j(v.replace("out_chunks=2", "out_chunks=0")),
        j(g.format(g=650, p=12000)), j(g.format(g=700, p=13000)), j(g.format(g=900, p=14000)),
        j("[delta-stream] entscheidung=antwort aufruf=1 stille=ja satzzeichen=ja"),
        j(v, room="r2", ts="2026-12-12T09:00:00"),                    # Raum ohne genutzt: lokale Zählung
    ]
    res = k.count(lines)
    c = res[("r1", "2026-12-11")]
    assert (c["start"], c["verworfen"], c["genutzt"], c["antworten"], c["out_chunks"]) == (1, 2, 3, 1, 2)
    assert c["gains"] == [650, 700, 900] and (c["prompt_tok"], c["out_tok"]) == (39000, 24)
    assert k.drop_prompt_estimate(c) == (2 * 13000, "median_genutzt")    # Median der genutzten im selben Raum
    assert k.drop_prompt_estimate(res[("r2", "2026-12-12")]) == (9000, "lokal")
    assert k.eur(c, 0.1, 0.4) == pytest.approx((26000 * 0.1 + 2 * 0.4) / 1e6)
    assert k.verdict(c) == "an"                  # genau 2,0 Zusatz je Turn, Gewinn p50 700 ms: bleibt an


def test_abschaltregel_ilka():
    k = _kosten()
    base = k._new()
    assert k.verdict({**base, "verworfen": 5, "antworten": 2, "gains": [800]}) == "AUS (zusatz_je_turn > 2,0)"
    assert k.verdict({**base, "verworfen": 1, "antworten": 2, "gains": [150, 190, 600]}) == "AUS (gewinn_p50 < 200 ms)"
    assert k.verdict({**base, "verworfen": 1, "antworten": 2, "gains": [150, 250, 600]}) == "an"


def test_kostenskript_echte_usage_und_trefferquote():   # Review #1159, Punkte 3 und 5
    k = _kosten()

    def j(msg: str) -> str:
        return json.dumps({"message": msg, "timestamp": "2026-12-11T10:00:00", "room": "r1"})

    z = "gestartet=1 genutzt=1 verworfen=1 kontext_fehl=1"
    lines = [j(f"[vorstart] verworfen grund=kontext nach_take=nein nach_ms=1 antwort_da=ja prompt_tok_est=9 "
               f"out_chunks=1 {z}"),
             j(f"[vorstart] verworfen grund=spricht nach_take=ja nach_ms=1 antwort_da=ja prompt_tok_est=9 "
               f"out_chunks=0 {z}"),
             j("[vorstart] nicht_berechnet grund=kontext in=20000 cache=1000 out=7 abgebrochen=ja"),
             j(f"[vorstart] genutzt gewinn_ms=500 vorlauf_ms=900 prompt_tok=1 cache_tok=0 out_tok=1 {z}")]
    c = k.count(lines)[("r1", "2026-12-11")]
    assert (c["kontext"], c["echt_n"], c["echt_in"], c["echt_cache"], c["echt_out"]) == (1, 1, 20000, 1000, 7)
    assert k.trefferquote(c) == "0.50" and "trefferquote=0.50" in k._row("x", c, None)
