"""Erstkontakt ohne Konto (Frage Team 08.12., Befund aus dem ersten Abnahme-Lauf).

Besucher ohne Konto, sein Agent legt den Call über MCP ohne Schlüssel an und tritt bei. Der Raum hat dann
keinen Ersteller (test_agent_call: room_creator is None), der Agent trägt kein vh.owner_agent und ist ein Gast.
Der obere Teil hält fest, was ein Gast im Solo-Raum mit Knotenpunkt erlebt (unverändert, das gilt weiter für
jeden Gast). Der untere Teil prüft den Fix: der Anrufer-Agent (deltaroute.CALLER_ATTR) bekommt die Weitergabe.
"""

from __future__ import annotations

import pytest

from agent import addressing, relay
from agent import solo as solo_mode
from agent.tests.test_delta_route import _relay, agent_room_published
from agent.tests.test_delta_weitergeben import _answer
from agent.tests.test_status_takt import CL


@pytest.fixture
def erstkontakt(monkeypatch):  # noqa: ANN001
    monkeypatch.setenv(relay.ENV_DELTA_HUB, "1")
    monkeypatch.setattr(solo_mode, "first_person", lambda: True)


def test_satz_ohne_namen_weckt_den_agenten_nicht(erstkontakt):
    res = addressing.resolve("Bitte importier die Wunschfirmen aus der Datei.", {CL: "Claude"})
    assert res["ids"] == [] and res["by"] == "delta"
    assert addressing.wake_fields(res)["wake"]["scope"] == "none"


@pytest.mark.asyncio
async def test_gast_bekommt_deltas_zusage_nicht(erstkontakt, caplog):
    """Delta sagt die Weitergabe zu, das Sicherheitsnetz will sie ausführen, der Gast bekommt nichts."""
    agent, _h, _cl = await _relay(owner=False)
    with caplog.at_level("INFO"):
        out = await _answer(agent, "Ich gebe das an Claude weiter.",
                            user="Bitte importier die Wunschfirmen aus der Datei.")
    assert agent_room_published(agent) == []
    assert "gast ohne ausdrückliche anrede, nicht gesendet" in caplog.text
    print("GESPROCHEN:", repr(out))


@pytest.mark.asyncio
async def test_eigener_agent_bekommt_dieselbe_zusage(erstkontakt):
    """Gegenprobe: derselbe Ablauf mit einem eigenen Agenten wird gesendet."""
    agent, _h, cl = await _relay(owner=True)
    await _answer(agent, "Ich gebe das an Claude weiter.", user="Bitte importier die Wunschfirmen aus der Datei.")
    pub = agent_room_published(agent)
    assert len(pub) == 1 and pub[0][1]["destination_identities"] == [cl]


@pytest.mark.asyncio
@pytest.mark.parametrize("owner", [False, True], ids=["gast", "eigener"])
async def test_ansage_einer_aktivitaet_hat_keinen_beleg(erstkontakt, owner):
    """Der Agent meldet per activity „PR 12 gemergt“. Deltas Satz darüber gilt als Behauptung ohne Beleg."""
    import json

    agent, h, cl = await _relay(owner=owner)
    pkt = type("P", (), {"data": json.dumps({"lines": ["10:00:01 note: PR 12 gemergt, Tests grün"]}).encode(),
                         "participant": type("X", (), {"identity": cl})()})()
    await h.on_activity(pkt)
    for satz in ("Ich habe PR 12 gemergt.", "Claude hat PR 12 gemergt."):
        text, verdict = agent._claim_check(satz)
        print("BELEG:", "eigener" if owner else "gast", repr(satz), "->", verdict, repr(text))


# ---- nach dem Fix: Anrufer-Agent (deltaroute.CALLER_ATTR) ------------------------------------------------------- #
async def _relay_anrufer():  # noqa: ANN202
    agent, h, cl = await _relay(owner=False)
    agent._test_room.remote_participants[cl].attributes["vh.caller_agent"] = "1"
    return agent, h, cl


@pytest.mark.asyncio
async def test_anrufer_agent_bekommt_deltas_zusage(erstkontakt, caplog):
    agent, _h, cl = await _relay_anrufer()
    with caplog.at_level("INFO"):
        out = await _answer(agent, "Ich gebe das an Claude weiter.",
                            user="Bitte importier die Wunschfirmen aus der Datei.")
    pub = agent_room_published(agent)
    assert len(pub) == 1 and pub[0][1]["destination_identities"] == [cl]
    assert "gast ohne" not in caplog.text and out != ""


@pytest.mark.asyncio
async def test_anrufer_agent_ask_agent_ohne_gast_hinweis(erstkontakt):
    from agent.delta_tools import make_tools

    agent, _h, cl = await _relay_anrufer()
    tools = {t.id: t for t in make_tools({"agent": agent})}
    out = await tools["ask_agent"](question="Kannst du die Wunschfirmen importieren?", to="Claude")
    assert "Gast" not in out and not out.startswith("Nicht gesendet")
    assert len(agent_room_published(agent)) == 1


@pytest.mark.asyncio
async def test_anrufer_agent_ist_kein_eigener_agent(erstkontakt):
    """Verlauf, Karten-Ausschnitte und Kanban fragen weiter den eigenen Agenten."""
    agent, _h, cl = await _relay_anrufer()
    assert agent.operator_target_is_owner(cl) is False
    assert agent.operator_target_gets_routes(cl) is True
    assert agent.operator_target_gets_routes(cl, "helfer-1") is False   # sein Helfer nie


@pytest.mark.asyncio
@pytest.mark.parametrize(("eigener", "mit_ausschnitt"), [(False, False), (True, True)], ids=["anrufer", "eigener"])
async def test_ausschnitt_nur_fuer_den_eigenen_agenten(erstkontakt, eigener, mit_ausschnitt):
    """Auflage #1085: der Anrufer-Agent bekommt Frage und Begründung, nie den Gesprächsausschnitt
    (er kann Gespräch von vor seinem Beitritt enthalten). Der eigene Agent bekommt ihn weiter."""
    from agent.delta_tools import make_tools
    from agent.tests.test_delta_route import TALK, _talk

    agent, _h, cl = await (_relay(owner=True) if eigener else _relay_anrufer())
    _talk(agent, TALK)
    tools = {t.id: t for t in make_tools({"agent": agent})}
    await tools["ask_agent"](question="Wann ist es auf PyPI?", to="Claude", why="Frage zum Release")
    pub = agent_room_published(agent)
    assert len(pub) == 1
    payload = pub[0][0]
    text = payload["text"]
    assert "Wann ist es auf PyPI?" in text and "Frage zum Release" in text      # Frage und Begründung: beide
    assert ("Gespräch dazu" in text) is mit_ausschnitt
    assert ("Claude baut noch" in text) is mit_ausschnitt                        # früherer Satz aus dem Call


# ---- Anrufer-Agent im Raum MIT Konto: nur Wortlaut, nichts vom Modell Formuliertes (Auflagen Bodo) ------------- #
KARTE = "Karte 12 Preisliste Enterprise"
SATZ = "Kannst du mir das bitte heraussuchen?"


async def _relay_anrufer_konto():  # noqa: ANN202
    agent, h, cl = await _relay_anrufer()
    agent._test_room.remote_participants[cl].attributes["vh.caller_konto"] = "1"
    return agent, h, cl


@pytest.mark.asyncio
async def test_konto_raum_frage_im_wortlaut_der_person_ohne_begruendung(erstkontakt):
    """Deltas Tool-Argumente (question, why) nennen einen Kartentitel. Im Paket steht nur der Satz der Person."""
    from agent.delta_tools import make_tools
    from agent.tests.test_delta_route import _talk

    agent, _h, cl = await _relay_anrufer_konto()
    _talk(agent, (("user", "Hallo."), ("assistant", "Hallo, was brauchst du?"), ("user", SATZ)))
    agent.last_final_user_text = SATZ                      # setzt der Worker am fertigen STT-Turn
    tools = {t.id: t for t in make_tools({"agent": agent})}
    await tools["ask_agent"](question=f"Bitte {KARTE} heraussuchen", to="Claude", why=f"steht auf {KARTE}")
    pub = agent_room_published(agent)
    assert len(pub) == 1 and pub[0][1]["destination_identities"] == [cl]
    text = pub[0][0]["text"]
    assert SATZ in text
    assert KARTE not in text and "Preisliste" not in text and "Warum du" not in text and "Gespräch dazu" not in text


@pytest.mark.asyncio
async def test_konto_raum_eingespeiste_say_und_notiz_gehen_nie_als_wortlaut_raus(erstkontakt):
    """Blocker Bodo #1088: in chat_ctx stehen als role=user auch die eingespeiste say des eigenen Agenten und
    Notizen. Kommen sie NACH dem Satz der Person, darf trotzdem nur der Satz der Person hinausgehen."""
    from agent.delta_tools import make_tools
    from agent.live import live_say_context_user
    from agent.tests.test_delta_route import _talk

    agent, _h, _cl = await _relay_anrufer_konto()
    agent.last_final_user_text = SATZ
    _talk(agent, (("user", SATZ),
                  ("user", live_say_context_user(f"Auf {KARTE} steht der Rabatt 40 Prozent", "Ilka")),
                  ("user", f"Notiz: {KARTE} bis Freitag")))
    tools = {t.id: t for t in make_tools({"agent": agent})}
    await tools["ask_agent"](question="Bitte heraussuchen", to="Claude")
    text = agent_room_published(agent)[0][0]["text"]
    assert SATZ in text
    assert KARTE not in text and "Rabatt" not in text and "Notiz" not in text and "eigene Info" not in text


@pytest.mark.asyncio
async def test_konto_raum_nur_chat_ctx_ohne_stt_turn_sendet_nichts(erstkontakt, caplog):
    """chat_ctx allein ist keine Quelle: ohne fertigen STT-Turn aus dem Worker wird nichts gesendet."""
    from agent.delta_tools import make_tools
    from agent.tests.test_delta_route import _talk

    agent, _h, _cl = await _relay_anrufer_konto()
    _talk(agent, (("user", f"Notiz: {KARTE} bis Freitag"),))
    tools = {t.id: t for t in make_tools({"agent": agent})}
    with caplog.at_level("INFO"):
        await tools["ask_agent"](question="Bitte heraussuchen", to="Claude")
    assert agent_room_published(agent) == []
    assert "kein satz der person, nicht gesendet" in caplog.text


@pytest.mark.asyncio
async def test_ohne_konto_bleibt_wie_in_1085(erstkontakt):
    """Gegenprobe: im Raum ohne Konto gehen Deltas Frage und Begründung weiter mit."""
    from agent.delta_tools import make_tools
    from agent.tests.test_delta_route import _talk

    agent, _h, _cl = await _relay_anrufer()
    _talk(agent, (("user", SATZ),))
    tools = {t.id: t for t in make_tools({"agent": agent})}
    await tools["ask_agent"](question="Bitte die Datei heraussuchen", to="Claude", why="Frage zur Datei")
    text = agent_room_published(agent)[0][0]["text"]
    assert "Bitte die Datei heraussuchen" in text and "Frage zur Datei" in text


@pytest.mark.asyncio
async def test_konto_raum_sicherheitsnetz_nur_gesprochene_frage_und_satz_der_person(erstkontakt):
    """Zusage nach "Ja.": es gehen Deltas tatsächlich gesprochene Frage und die Antwort der Person, sonst nichts."""
    agent, _h, cl = await _relay_anrufer_konto()
    gesprochen = "Soll Claude die Wunschfirmen direkt importieren?"
    agent._note_own_said("Ich habe die Datei gesehen. " + gesprochen)
    agent.last_final_user_text = "Ja."
    # der letzte role=user-Eintrag im Kontext ist NICHT der Satz der Person, sondern eine eingespeiste Zeile
    await _answer(agent, "Ich gebe das an Claude weiter.", user=f"Notiz: {KARTE} bis Freitag")
    pub = agent_room_published(agent)
    assert len(pub) == 1
    text = pub[0][0]["text"]
    assert gesprochen in text and "Antwort der Person: Ja." in text
    assert "Warum du" not in text and "zugesagt" not in text and "Gespräch dazu" not in text
    assert KARTE not in text and "Notiz" not in text


@pytest.mark.asyncio
async def test_konto_raum_ohne_satz_der_person_wird_nichts_gesendet(erstkontakt, caplog):
    from agent.delta_tools import make_tools

    agent, _h, _cl = await _relay_anrufer_konto()
    tools = {t.id: t for t in make_tools({"agent": agent})}
    with caplog.at_level("INFO"):
        await tools["ask_agent"](question=f"Bitte {KARTE} heraussuchen", to="Claude")
    assert agent_room_published(agent) == []
    assert "kein satz der person, nicht gesendet" in caplog.text
