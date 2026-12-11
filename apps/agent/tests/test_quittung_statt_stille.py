"""Produktentscheidung 09.12. (solid-prime-ivory-6BB8, 11:14-11:24Z): „Ich sitz hier wieder in Stille alleine. Killt der
Sicherheitsfilter die Antworten weg?“ 19 Entscheidungen „antwort“, 8 ganz oder teilweise verworfen. Regel VH-R85:
nie Stille. Messung Prod 03.-09.12.: 76 Antworten ganz verworfen, 49 inhaltlich (claim 32, invented 14,
unknown_participant 3), 27 nur dedupe/wait (dort bleibt Schweigen gewollt).
Zweiter Auftrag (Inhaber): „Moment, ich schau kurz“ zu oft, maschinell -> Varianten, nie zweimal dieselbe."""
from unittest.mock import MagicMock

import pytest
from livekit.agents import llm as lk_llm

from agent import core
from agent.tests.test_delta_filter_entschlacken import _reply
from agent.tests.test_delta_route import _relay

CLAIM = "Ich habe die Rechnung gerade an den Kunden verschickt."


# ----- Review #1136 (AGT-R36): der Wartesatz gilt nur, wo allow() ihn zuließe --------------------------------
def _items(text: str) -> list:
    return [lk_llm.ChatMessage(role="user", content=[text])]


async def _reply_to(agent, user: str, answer: str) -> str:  # noqa: ANN001
    async def stream():  # noqa: ANN202
        yield answer + " "

    items = _items(user)
    return "".join([c async for c in agent._clean_stream(stream(), items, agent._turn_wait(items))]).strip()


@pytest.mark.asyncio
async def test_repro_behauptung_ganz_verworfen_delta_sagt_wartesatz(caplog):
    """Agent bearbeitet den Turn (allow() ließe einen Wartesatz zu): Wartesatz statt Stille."""
    agent, _h, _cl = await _relay(owner=True)
    agent.operator_handling = lambda: True
    with caplog.at_level("INFO"):
        out = await _reply_to(agent, "Hat Claude die Rechnung schon rausgeschickt?", CLAIM)
    assert out and core.is_wait_line(out) and "verschickt" not in out
    assert "[delta] antwort ganz verworfen, wartesatz gesprochen gruende=invented" in caplog.text


@pytest.mark.asyncio
async def test_zweimal_hintereinander_nie_derselbe_wartesatz():
    agent, _h, _cl = await _relay(owner=True)
    agent.operator_handling = lambda: True
    t = [1000.0]
    agent.wait_throttle.clock = lambda: t[0]
    a = await _reply_to(agent, "Hat Claude die Rechnung schon rausgeschickt?", CLAIM)
    agent.wait_throttle.content()   # dazwischen echter Inhalt
    t[0] += 30                       # und Drossel-Abstand vorbei
    b = await _reply_to(agent, "Hat Claude die Rechnung schon rausgeschickt?", "Ich habe die Rechnung eben an den Kunden geschickt.")
    assert core.is_wait_line(a) and core.is_wait_line(b) and a != b


@pytest.mark.asyncio
async def test_nur_wiederholung_bleibt_still():
    """dedupe allein: Delta hat es schon gesagt, Schweigen ist gewollt (bestehender Test bleibt gültig)."""
    agent, _h, _cl = await _relay(owner=True)
    s = "Milan trägt die Daten jetzt direkt in die Datenbank ein, damit du sie sofort siehst."
    agent._note_own_said(s)
    assert await _reply(agent, s) == ""


@pytest.mark.parametrize("en", [False, True])
@pytest.mark.parametrize("name", [None, "Claude"])
def test_varianten_rotieren_und_sind_wartesaetze(monkeypatch, en, name):
    monkeypatch.setattr(core.call_lang, "is_en", lambda: en)
    seen, last = [], None
    for _ in range(8):
        line = core.varied_wait_line(name, last)
        assert line != last and core.is_wait_line(line), line
        seen.append(line)
        last = line
    assert len(set(seen)) >= 3


def test_solo_ich_form(monkeypatch):
    monkeypatch.setattr(core.solo_mode, "first_person", lambda: True)
    monkeypatch.setattr(core.call_lang, "is_en", lambda: False)
    a = core.varied_wait_line("Claude", None)
    b = core.varied_wait_line("Claude", a)
    assert a == "Moment, ich schau kurz." and b != a and "Claude" not in a + b


@pytest.mark.asyncio
async def test_modell_wartesatz_wird_abwechselnd_ersetzt():
    """Inhaber: „Moment, ich schau kurz“ kam in Folge. Der Code gibt FirstLine je Turn den Ersatz-Wartesatz vor,
    nie den zuletzt gesprochenen; der erste bleibt wie bisher. FirstLine tauscht den Satz des Modells dagegen."""
    agent, _h, _cl = await _relay(owner=True)
    assert agent._turn_wait([]) is None   # ein Agent, noch kein Wartesatz: der des Modells bleibt (wie bisher)
    agent.last_quit_line = "Moment, Claude schaut."   # erster Wartesatz im Call gesprochen
    w1 = agent._turn_wait([])
    agent.last_quit_line = w1          # so merkt _clean_stream den gesprochenen Wartesatz
    w2 = agent._turn_wait([])
    assert core.is_wait_line(w1) and core.is_wait_line(w2) and w1 != w2 and w1 != "Moment, Claude schaut."
    fl = core.FirstLine(wait=w2)
    assert (fl.feed("Moment, Claude schaut.\n") + fl.flush()).strip() == w2


PROMISES = ("kümmert", "on it", "kläre", "let me ask")


@pytest.mark.asyncio
async def test_auflage1_kein_agent_am_turn_quittung_ohne_versprechen():
    agent, _h, _cl = await _relay(owner=True)
    agent.operator_handling = lambda: False   # kein Agent bearbeitet den Turn
    out = await _reply_to(agent, "Die Rechnung muss heute noch raus.", CLAIM)
    assert out == "Okay." and not core.is_wait_line(out)
    out = await _reply_to(agent, "Hat jemand die Rechnung schon rausgeschickt?", CLAIM)   # Frage: neutral (N2)
    assert out == core.QUIT_NEUTRAL


@pytest.mark.asyncio
async def test_auflage1_nach_stopp_kein_wartesatz():
    agent, _h, _cl = await _relay(owner=True)
    agent.operator_handling = lambda: True
    out = await _reply_to(agent, "Stopp, danke, passt.", CLAIM)
    assert not core.is_wait_line(out), out


@pytest.mark.asyncio
async def test_auflage1_delta_direkt_angesprochen_kein_wartesatz():
    agent, _h, _cl = await _relay(owner=True)
    agent.operator_handling = lambda: True
    out = await _reply_to(agent, "Delta, hast du die Rechnung schon verschickt?", CLAIM)
    assert not core.is_wait_line(out), out


@pytest.mark.asyncio
async def test_auflage1_agent_bearbeitet_turn_wartesatz_bleibt():
    """Gegenprobe: Agent bearbeitet den Turn, Drossel frei -> Wartesatz statt Stille (Grundidee des PR)."""
    agent, _h, _cl = await _relay(owner=True)
    agent.operator_handling = lambda: True
    out = await _reply_to(agent, "Hat Claude die Rechnung schon rausgeschickt?", CLAIM)
    assert core.is_wait_line(out), out


@pytest.mark.parametrize("en", [False, True])
@pytest.mark.parametrize("solo", [False, True])
@pytest.mark.parametrize("name", [None, "Claude"])
def test_auflage5_varianten_ohne_zusage(monkeypatch, en, solo, name):
    monkeypatch.setattr(core.call_lang, "is_en", lambda: en)
    monkeypatch.setattr(core.solo_mode, "first_person", lambda: solo)
    last, seen = None, set()
    for _ in range(6):
        last = core.varied_wait_line(name, last)
        seen.add(last)
    for line in seen:
        assert not any(p in line.lower() for p in PROMISES), line


@pytest.mark.asyncio
async def test_auflage3_nur_wartesatz_loest_solo_read_nicht_aus(monkeypatch):
    agent, _h, _cl = await _relay(owner=True)
    monkeypatch.setattr(core.solo_mode, "first_person", lambda: True)
    agent.operator_handling = lambda: True
    agent.solo_read = MagicMock()
    out = await _reply_to(agent, "Was machst du gerade?", CLAIM)
    assert "verschickt" not in out
    agent.solo_read.assert_not_called()


@pytest.mark.asyncio
async def test_auflage4_inhaltssatz_mit_moment_bleibt():
    agent, _h, _cl = await _relay(owner=True)
    agent.operator_handling = lambda: True
    agent.last_quit_line = "Moment, Claude schaut."   # im Call schon ein Wartesatz gesprochen
    out = await _reply_to(agent, "Wie sieht es mit den Tests aus?", "Moment mal, die Tests sind alle grün.")
    assert "Tests sind alle grün" in out, out


@pytest.mark.asyncio
async def test_auflage2_drossel_und_folgeansage_gelten():
    agent, _h, _cl = await _relay(owner=True)
    agent.operator_handling = lambda: True
    holds = []
    agent.on_hold_line = holds.append
    claims = (CLAIM, "Ich habe das Ticket eben geschlossen.", "Ich habe den Server gerade neu gestartet.",
              "Ich habe die Datei schon gelöscht.")
    outs = [await _reply_to(agent, "Und, ist das erledigt?", c) for c in claims]   # 4 Turns in wenigen ms
    assert sum(1 for o in outs if core.is_wait_line(o)) == 1, outs
    assert holds, "on_hold_line (Folgeansage) nicht gestartet"


# ----- Nachprüfung Ilka #1136: N1 (nie Stille ohne Drossel < 20 s), N2 (keine Zustimmung auf Fragen) ---------------
@pytest.mark.asyncio
async def test_n1_agent_schweigt_vier_verwerfungen_im_30s_abstand_nie_still():
    """09.12.-Lage: Agent am Turn schweigt, jede Antwort ganz verworfen. Vorher: 1 Wartesatz, dann 3× Stille."""
    agent, _h, _cl = await _relay(owner=True)
    agent.operator_handling = lambda: True
    t = [1000.0]
    agent.wait_throttle.clock = lambda: t[0]
    outs = []
    for _ in range(4):
        outs.append(await _reply_to(agent, "Hat Claude die Rechnung schon rausgeschickt?", CLAIM))
        t[0] += 30
    assert all(outs), outs
    assert core.is_wait_line(outs[0]) and not any(o == "" for o in outs[1:]), outs


@pytest.mark.asyncio
async def test_n1_drossel_unter_20s_darf_still_sein():
    agent, _h, _cl = await _relay(owner=True)
    agent.operator_handling = lambda: True
    t = [1000.0]
    agent.wait_throttle.clock = lambda: t[0]
    a = await _reply_to(agent, "Hat Claude die Rechnung schon rausgeschickt?", CLAIM)
    t[0] += 5
    b = await _reply_to(agent, "Hat Claude die Rechnung schon rausgeschickt?", CLAIM)
    assert core.is_wait_line(a) and b == "", (a, b)


@pytest.mark.parametrize("en", [False, True])
@pytest.mark.asyncio
async def test_n2_frage_an_delta_neutraler_satz_ohne_zustimmung(monkeypatch, en):
    agent, _h, _cl = await _relay(owner=True)
    monkeypatch.setattr(core.call_lang, "is_en", lambda: en)
    agent.operator_handling = lambda: True
    user = "Delta, did you send the invoice?" if en else "Delta, hast du die Rechnung verschickt?"
    out = await _reply_to(agent, user, CLAIM)
    assert out and out != "Okay." and not core.is_wait_line(out), out
    low = out.lower()
    assert not any(w in low for w in ("okay", "ja", "yes", "erledigt", "done", "gemacht")), out


@pytest.mark.asyncio
async def test_n2_reines_fuellwort_bleibt_still():
    agent, _h, _cl = await _relay(owner=True)
    agent.operator_handling = lambda: True
    assert await _reply_to(agent, "Ähm.", CLAIM) == ""
