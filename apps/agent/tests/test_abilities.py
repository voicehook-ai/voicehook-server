"""Fähigkeiten der Teilnehmer ab erster Erwähnung merken (Live-Call bold-pulse-onyx-YD5F, 27.10.2026).

Router steuerte Inhabers Chrome (RunPod, Zapmail, Lemlist geöffnet), Delta sagte "kein Browser-Zugriff",
"DeepSeek arbeitet direkt im Browser" und "Ich schaue kurz nach der Zwischenablage"."""
from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent import callstate
from agent import lang as call_lang
from agent.abilities import AbilityLog
from agent.claimcheck import ACCESS_REFUSAL, EvidenceLog, check
from agent.outfilter import SpeechFilter
from agent.relay import RelayAgent
from agent.tests.test_activity_attribution import LABELS, A, _live_agent, _pkt, _three_ops

ROUTER = "Router"
OPEN = "Öffne RunPod in Inhabers Chrome"


@pytest.fixture(autouse=True)
def _de(monkeypatch):  # noqa: ANN001, ANN202
    monkeypatch.setattr(call_lang, "_current", "de")


def _log(*texts: str) -> AbilityLog:
    log = AbilityLog()
    for t in texts:
        log.note(ROUTER, t)
    return log


# ----- Erkennen ------------------------------------------------------------------------------

@pytest.mark.parametrize("text,kind", [
    (OPEN, "browser"), ("Zapmail im Browser geöffnet", "browser"), ("Claude in Chrome: Tab gewechselt", "browser"),
    ("Opening Lemlist in Chrome", "browser"), ("per SSH auf devbox deployt", "ssh"),
    ("PR #12 gemergt", "code"), ("call_me ausgelöst", "phone"), ("Zwischenablage gelesen", "clipboard"),
])
def test_erkennt_faehigkeit(text, kind):
    log = _log(text)
    assert kind in {e["kind"] for e in log.entries()}


def test_positivkontrolle_kein_treffer_ohne_aktion():
    log = _log("Browser-Rendering-Bug im Frontend analysiert", "Tests laufen", "Ergebnis zusammengefasst")
    assert len(log) == 0


def test_ssh_host_und_einmalig():
    log = _log("per SSH auf devbox deployt", "SSH auf devbox: Logs gelesen")
    ssh = [e for e in log.entries() if e["kind"] == "ssh"]
    assert len(ssh) == 1 and ssh[0]["de"] == "hat SSH auf devbox"


def test_explizite_faehigkeiten():
    log = AbilityLog()
    assert log.note_explicit("Helfer X", ["hat SSH auf devbox", "kann Mails senden"]) == 2
    assert "Helfer X: hat SSH auf devbox, kann Mails senden." in log.block(en=False)


def test_block_de_en_mit_selbstbeschreibung():
    log = _log(OPEN)
    de, en = log.block(en=False), log.block(en=True)
    assert "Router: steuert den Browser (Chrome)" in de and "KEINEN Browser, KEINE Zwischenablage" in de
    assert "nie \"niemand hat Zugriff\"" in de and "Teilnehmerliste" in de
    assert "Router: controls the user's browser" in en and "NO browser, NO clipboard" in en
    assert AbilityLog().block(en=False) == ""


# ----- Persistenz ----------------------------------------------------------------------------

def test_persistenz_ueber_callstate():
    room = "abil-room-1"
    a = AbilityLog()
    a.on_persist = lambda snap: callstate.save(room, "abilities", snap())
    a.note(ROUTER, OPEN)
    b = AbilityLog()
    assert b.restore(callstate.load(room, "abilities")) == 1
    assert b.block(en=False) == a.block(en=False)
    assert b.restore(callstate.load(room, "abilities")) == 0      # idempotent


# ----- Kontext: bleibt nach dem Verlauf ------------------------------------------------------

@pytest.mark.asyncio
async def test_block_im_kontext_nach_vielen_turns():
    agent = RelayAgent(instructions="x", speakers=None)
    agent.update_instructions = AsyncMock()
    h, clock, _s = await _three_ops(agent)
    await h.on_activity(_pkt(A, [OPEN]))
    for i in range(12):                       # Feed wird ersetzt, die Zeile ist weg
        clock.t += 10
        await h.on_activity(_pkt(A, [f"07:3{i % 10}:00 Bash: Tests {i} laufen lassen"]))
    instr = agent.update_instructions.await_args.args[0]
    assert OPEN not in instr
    assert "Fähigkeiten im Call" in instr and f"{LABELS[A]}: steuert den Browser (Chrome)" in instr


@pytest.mark.asyncio
async def test_say_und_live_turn():
    agent = _live_agent()
    agent.abilities = AbilityLog()
    h, clock, _s = await _three_ops(agent, live=True)
    pkt = SimpleNamespace(data=json.dumps({"text": "Ich öffne gleich Zapbox in deinem Chrome."}).encode(),
                          participant=SimpleNamespace(identity=A))
    await h.on_say(pkt)
    import asyncio
    await asyncio.sleep(0.05)
    texts = [str(getattr(i, "content", "")) for i in agent.chat_ctx.items]
    assert any("Fähigkeiten im Call" in t and LABELS[A] in t for t in texts)


# ----- claimcheck ----------------------------------------------------------------------------

@pytest.mark.parametrize("said", [
    "Wir haben keinen Browser-Zugriff.", "Ich kann nicht auf den Browser zugreifen.",
    "Niemand hat Zugriff auf den Browser.", "Es gibt keinen Zugriff auf den Browser.",
    "Keiner kann auf den Browser zugreifen.", "Da haben wir leider kein Zugriff auf Chrome.",
])
def test_live_fall_absage_wird_faehigkeit(said):
    assert ACCESS_REFUSAL.search(said)
    out, kind = check(said, EvidenceLog(), abilities=_log(OPEN))
    assert kind == "ability" and out == "Laut Router: er steuert deinen Browser (Chrome)."


def test_en_absage():
    out, kind = check("No one has access to the browser.", EvidenceLog(), en=True, abilities=_log(OPEN))
    assert kind == "ability" and out == "According to Router: it controls your browser (Chrome)."


def test_quelle_adelt_absage_nie():
    ev = EvidenceLog()
    ev.add(ROUTER, "Browser geöffnet")      # Beleg mit gleichem Stamm
    out, kind = check("Wir haben keinen Browser-Zugriff.", ev, abilities=_log(OPEN))
    assert kind == "ability" and "keinen" not in out


def test_positivkontrolle_ohne_faehigkeit_frage_ich_nach():
    ev = EvidenceLog()
    ev.add(ROUTER, "Schritt gestartet")
    out, kind = check("Wir haben keinen Browser-Zugriff.", ev, abilities=AbilityLog())
    assert kind == "refusal" and out == "Das frage ich bei Router nach."
    out, kind = check("Wir haben keinen Browser-Zugriff.", ev, abilities=_log("SSH auf devbox deployt"))
    assert kind == "refusal"        # andere Fähigkeit, anderes Thema


def test_positivkontrolle_delta_ueber_sich_bleibt():
    for s in ("Ich selbst kann keine Tabs öffnen, das macht der Router.",
              "Ich habe keinen Zugriff darauf, das macht der Router."):
        assert check(s, EvidenceLog(), abilities=_log(OPEN)) == (s, "ok")


def test_eigene_handlung_zwischenablage():
    s = "Ich schaue kurz nach der Zwischenablage."
    out, kind = check(s, EvidenceLog(), abilities=_log(OPEN, "Zwischenablage gelesen"))
    assert kind == "ability" and out == "Das kann ich selbst nicht, das macht Router."
    ev = EvidenceLog()
    ev.add("Claude devbox", "x")
    out, kind = check(s, ev, abilities=AbilityLog())
    assert kind == "refusal" and out == "Das frage ich bei Claude devbox nach."


def test_unbekannter_teilnehmer_wird_ersetzt_oder_faellt_weg():
    s = "DeepSeek arbeitet direkt im Browser, während ich dein Gesprächspartner bin."
    out, kind = check(s, EvidenceLog(), abilities=_log(OPEN), people=["Inhaber", "Router"])
    assert kind == "name" and out.startswith("Router arbeitet direkt im Browser") and "DeepSeek" not in out
    assert check(s, EvidenceLog(), abilities=AbilityLog(), people=["Inhaber", "Router"]) == ("", "name")


def test_positivkontrollen_bleiben():
    ab = _log(OPEN)
    # "Der Router öffnet das gleich" ist seit Inhabers Regel vom 09.11. eine unbelegte Tat (test_claimcheck);
    # eine Fähigkeitsaussage bleibt
    for s in ("Der Router kann das in deinem Browser öffnen.", "Ich schaue aufs Board.",
              "Ich schaue kurz nach, was der Router im Browser macht."):
        assert check(s, EvidenceLog(), abilities=ab, people=["Router"]) == (s, "ok")
    # Arbeitsstand braucht seit 09.11. (Nele, cobalt-vector-bright-WUN5) einen Beleg: hier Claudes Meldung
    s = "Claude arbeitet gerade daran."
    ev = EvidenceLog()
    ev.add("Claude", "Edit: Filter für leere Aktivitäten")
    assert check(s, ev, abilities=ab, people=["Claude · Opus 5.5"]) == (s, "ok")
    assert check(s, ev, abilities=ab, people=None) == (s, "ok")
    assert check(s, EvidenceLog(), abilities=ab, people=None)[1] == "unbacked"


def test_ausgabefilter_ersetzt_im_stream():
    ab = _log(OPEN)
    f = SpeechFilter(allow_wait=lambda: False, on_wait=lambda: None, on_content=lambda: None,
                     solo=lambda: False, claims=lambda x: check(x, EvidenceLog(), abilities=ab, people=["Router"]))
    out = f.feed("Wir haben keinen Browser-Zugriff. DeepSeek ist im Browser. ") + f.flush()
    assert "Laut Router: er steuert deinen Browser (Chrome)." in out and "DeepSeek" not in out
    assert "keinen" not in out
    f2 = SpeechFilter(allow_wait=lambda: False, on_wait=lambda: None, on_content=lambda: None,
                      solo=lambda: False, claims=lambda x: check(x, EvidenceLog(), people=["Router"]))
    assert (f2.feed("DeepSeek ist da. ") + f2.flush()).strip() == ""


def test_model_in_participant_label_is_not_an_invented_name():
    # Router meldet model=Opus 5.5 (Token-Log 27.10.) -> Label "Router · Opus 5.5": Opus ist bekannt
    from agent.claimcheck import EvidenceLog, check

    out, kind = check("Der Router mit Opus 5.5 ist im Call.", EvidenceLog(), people=["Router · Opus 5.5"])
    assert kind != "name" and "Opus" in out
    out, kind = check("DeepSeek arbeitet direkt im Browser.", EvidenceLog(), people=["Router · Opus 5.5"])
    assert kind == "name"
