"""Wissen vor Notiz (Karte XXXXXXXX, Live 09.12. vivid-solar-orbit-8EH5): Inhaber fragte "Was ist das letzte
Feature, das auf voicehook implementiert wurde?", Delta sagte ab, ohne wissen_search zu rufen. Das Absage-Netz
(relay.refusal_handoff, Zweig ohne Agent) machte daraus "Ich notiere das für deinen Agenten.", gespeichert wurde
nichts; auf Nachfragen kam derselbe Satz immer wieder (dreimal binnen 14 s).

Soll (Vorgabe Ilka), EINE Entscheidungsstelle ohne Agent (relay._no_agent):
  * erst die Wissenssuche (im Thread); nur mit genau passendem Treffer (wissen.answer_hits) antwortet Delta daraus;
  * sonst der ehrliche Satz (deltaroute.NO_AGENT_LINE) höchstens einmal je Kette, danach geht die Absage des
    Modells unverändert durch; die Ansage („Ich schlag das kurz …“) höchstens einmal je Kette;
  * erfundene Handlung ("Okay, ich habe das notiert."): ehrlicher Handlungssatz, nie "Okay.", nie Stille;
  * Gast: keine Inhalte; mit Agent: Weitergabe wie bisher."""

from __future__ import annotations

import asyncio
import threading
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from agent import deltaroute as _dr
from agent import v5mode
from agent import wissen as _wissen
from agent.claimcheck import EvidenceLog
from agent.deltaroute import NOTE_LINE
from agent.tests.test_delta_weitergeben import _answer, _de, _routed  # noqa: F401  (_de: autouse)

# getattr: am alten Stand (main) fehlen die Sätze; jeder Test soll dort einzeln rot werden, nicht beim Import
NO_AGENT_LINE = getattr(_dr, "NO_AGENT_LINE", "<NO_AGENT_LINE fehlt>")
NO_AGENT_ACT = getattr(_dr, "NO_AGENT_ACT", "<NO_AGENT_ACT fehlt>")

FRAGE = "Was wurde am 08.12.2026 im Repo voicehook-v4 gebaut?"
ABSAGE = "Das weiß ich leider nicht."
ANNOUNCE = _wissen.ANNOUNCE[0]
TIMO = "Gebe ich an Timo weiter."
GUT = {"kennung": "GEB-20261208-voicehook-v4", "typ": "episode", "thema": "Gebaut 08.12.2026",
       "text": "Was wurde am 08.12.2026 im Repo voicehook-v4 gebaut: #1142 feat(wissen): Delta sucht selbst im Wissen",
       "herkunft": "github", "guete": "gut"}
SCHWACH = dict(GUT, guete="schwach")
# 7 Nachfragen ohne Quelle, wie sie das Netz auslösen (Absage bzw. "weiß ich nicht")
SIEBEN = [
    ("Wie ist der Stand beim Release?", "Das weiß ich leider nicht."),
    ("Weiß das nicht.", "Dazu habe ich keine Informationen."),
    ("Weißt du es nicht?", "Nein, das weiß ich nicht."),
    ("Echt nicht?", "Dafür fehlt mir der Zugriff auf deine Unterlagen."),
    ("Wirklich nicht?", "Dafür fehlt mir der Zugriff auf deine Unterlagen."),   # wörtliche Wiederholung
    ("Und jetzt?", "Das weiß ich leider nicht."),                                 # wörtliche Wiederholung
    ("Gar nichts?", "Dazu habe ich keine Informationen."),
]


class Fake:
    """search_fn für WissenRead: feste Treffer, merkt sich Aufrufe und den Thread."""

    def __init__(self, hits: list[dict], block_s: float = 0.0) -> None:
        self.hits = hits
        self.block_s = block_s
        self.calls: list[tuple[str, str]] = []
        self.threads: list[int] = []

    def __call__(self, account: str, query: str, limit: int = 3) -> list[dict]:
        self.calls.append((account, query))
        self.threads.append(threading.get_ident())
        if self.block_s:
            time.sleep(self.block_s)   # blockiert, was ihn ruft: auf der Schleife stünde alles still
        return list(self.hits)


def _reader(fake: Fake, *, n: int = 2759, guest: bool = False) -> _wissen.WissenRead:
    r = _wissen.WissenRead(account=lambda: "acc-1", guest=lambda: guest, search_fn=fake, count_fn=lambda _a: n)
    r.n = n   # wie nach sync() mit eingeschaltetem Schalter
    return r


async def _setup(fake: Fake | None = None, *, agent_in_call: bool = False, live: bool = False, **kw):  # noqa: ANN003, ANN202
    """Relay wie test_delta_weitergeben._relay (ohne Timo-Beleg), plus Session und Wissensleser."""
    from agent.relay import RelayAgent, build_relay_handlers
    from agent.tests.test_status_takt import CL, Clock, TaktSession

    room = MagicMock()
    room.local_participant.publish_data = AsyncMock()
    room.remote_participants = {}
    agent = RelayAgent(instructions="x", speakers=None)
    agent.update_instructions = AsyncMock()
    session = TaktSession()
    session.agent_state = "listening"
    h = build_relay_handlers(session, agent, room=room, say_quiet=0.01, hold_s=30, clock=Clock(), live=live)
    if agent_in_call:
        _join(room, CL)
        await h.on_agent_presence(True, "Timo", operators=[CL])
    agent.claim_evidence = EvidenceLog()
    if fake is not None:
        agent.operator_wissen_reader = _reader(fake, **kw)
    return agent, room, session


def _join(room, cl: str) -> None:  # noqa: ANN001
    attrs = {"vh.role": "agent", "vh.name": "Timo", "vh.owner_agent": "1"}
    room.remote_participants = {cl: SimpleNamespace(identity=cl, name=cl, attributes=attrs)}


async def _turn(agent, user: str, model: str) -> str:  # noqa: ANN001
    agent.user_turn_seq = int(getattr(agent, "user_turn_seq", 0) or 0) + 1   # wie worker.py je fertigem Turn
    return await _answer(agent, model, user=user)


async def _settle(session, n_before: int) -> None:  # noqa: ANN001
    """Suche läuft im Thread: warten, bis danach etwas gesprochen bzw. angewiesen wurde (höchstens 2 s)."""
    for _ in range(200):
        if len(session.handles) > n_before:
            return
        await asyncio.sleep(0.01)


def _after(session, n: int) -> list[str]:  # noqa: ANN001
    return [h.text for h in session.handles[n:]]


# --- Kette ohne Agent (Vorlage test_note_line_schleife aus #1150) -----------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("v5", [True, False], ids=["v5", "normal"])
async def test_sieben_nachfragen_ersatzsatz_hoechstens_einmal_nie_still(v5):  # noqa: ANN001
    """Kein Agent, kein Wissen, 7 Nachfragen: ehrlicher Satz genau einmal, kein Notiz-Satz, nie Stille."""
    v5mode.set_active(v5)
    agent, room, _s = await _setup()
    said = [await _turn(agent, u, m) for u, m in SIEBEN]
    assert said.count(NO_AGENT_LINE) == 1, said
    assert said[0] == NO_AGENT_LINE
    assert said[1:] == [m for _u, m in SIEBEN[1:]], said     # danach unverändert, auch wörtliche Wiederholungen
    assert all(s.strip() for s in said), said                  # nie Stille
    assert NOTE_LINE not in said
    assert _routed(room) == []


@pytest.mark.asyncio
async def test_sieben_nachfragen_mit_schwachem_wissen_eine_ansage():
    """Konto mit Wissen, nur schwache Treffer: Suche bei jeder Absage, Ansage und ehrlicher Satz je einmal."""
    fake = Fake([SCHWACH])
    agent, _room, session = await _setup(fake)
    n0 = len(session.handles)
    said = []
    for u, m in SIEBEN:
        said.append(await _turn(agent, u, m))
        await asyncio.sleep(0.05)
    await _settle(session, n0)
    assert said[0] == ANNOUNCE and said.count(ANNOUNCE) == 1, said
    assert said[1:] == [""] * 6, said   # ab Turn 2 gehalten, bis die Suche fertig ist (Review #1152)
    spoken = _after(session, n0)
    assert spoken == [NO_AGENT_LINE] + [m for _u, m in SIEBEN[1:]], spoken   # danach die gehaltene Absage, nie still
    assert len(fake.calls) == 7   # die Suche darf öfter laufen, die Ansage nicht
    assert session.replies == []


@pytest.mark.asyncio
async def test_folge_turn_mit_treffer_kein_ehrlicher_satz_vor_der_antwort():
    """Review #1152 (1): ab dem 2. Turn der Kette (ohne Ansage) mit Treffer darf vor der Antwort aus dem Wissen
    weder der ehrliche Satz noch die Absage fallen: der Satz wird gehalten, bis die Suche fertig ist."""
    fake = Fake([SCHWACH])
    agent, _room, session = await _setup(fake)
    n0 = len(session.handles)
    assert await _turn(agent, "Wie ist der Stand beim Release?", ABSAGE) == ANNOUNCE
    await _settle(session, n0)
    assert _after(session, n0) == [NO_AGENT_LINE]
    fake.hits = [GUT]
    n1 = len(session.handles)
    said = await _turn(agent, FRAGE, ABSAGE)
    assert said == "", said   # nichts vorab: weder Absage noch ehrlicher Satz
    await _settle(session, n1)
    assert len(session.replies) == 1 and "#1142" in session.replies[0].instructions
    assert _after(session, n1) == [session.replies[0].text]   # nur die Antwort aus dem Wissen


@pytest.mark.asyncio
async def test_folge_turn_ohne_treffer_ehrlicher_satz_wenn_noch_nicht_gefallen():
    """Erster Turn der Kette mit Antwort aus dem Wissen, zweiter ohne Treffer: gehalten, dann der ehrliche Satz (noch
    nicht gefallen in der Kette), nie die Absage davor."""
    fake = Fake([GUT])
    agent, _room, session = await _setup(fake)
    n0 = len(session.handles)
    assert await _turn(agent, FRAGE, ABSAGE) == ANNOUNCE
    await _settle(session, n0)
    fake.hits = []
    n1 = len(session.handles)
    assert await _turn(agent, "Und am Tag davor?", ABSAGE) == ""
    await _settle(session, n1)
    assert _after(session, n1) == [NO_AGENT_LINE]


@pytest.mark.asyncio
async def test_langsame_erste_suche_ueberholt_kein_doppelter_ehrlicher_satz():
    """Messung (schwaches Wissen): die Suche von Turn 1 endet nach der von Turn 2. Der ehrliche Satz fällt trotzdem nur
    einmal; das überholte Ergebnis spricht nichts mehr."""

    class Langsam(Fake):
        def __call__(self, account: str, query: str, limit: int = 3) -> list[dict]:
            self.block_s = 0.2 if not self.calls else 0.0
            return super().__call__(account, query, limit)

    fake = Langsam([SCHWACH])
    agent, _room, session = await _setup(fake)
    n0 = len(session.handles)
    assert await _turn(agent, "Wie ist der Stand?", ABSAGE) == ANNOUNCE
    assert await _turn(agent, "Weiß das nicht.", "Das kann ich nicht nachsehen.") == ""
    await asyncio.sleep(0.4)
    assert _after(session, n0) == [NO_AGENT_LINE], _after(session, n0)


@pytest.mark.asyncio
@pytest.mark.parametrize("v5", [True, False], ids=["v5", "normal"])
async def test_agent_tritt_bei_wiederholte_absage_wird_weitergegeben_einmal_je_turn(v5):  # noqa: ANN001
    """Nachprüfung #1152 (1): ohne Agent ging eine Absage per KEEP durch und steht in Deltas eigenen Sätzen. Kommt ein
    Agent dazu und wiederholt das Modell dieselbe Absage, gibt Delta weiter statt still zu bleiben (vorher 0/3). Review
    Ilka (2) bleibt: je Turn höchstens eine Weitergabe, auch wenn die Absage zweimal in der Antwort steht."""
    from agent.tests.test_status_takt import CL

    v5mode.set_active(v5)
    agent, room, _s = await _setup()
    absage = "Dafür fehlt mir der Zugriff auf deine Unterlagen."
    assert await _turn(agent, "Wie ist der Stand?", ABSAGE) == NO_AGENT_LINE
    assert await _turn(agent, "Echt nicht?", absage) == absage   # ohne Agent unverändert, jetzt eigener Satz
    _join(room, CL)
    said = [await _turn(agent, f"Frage {i}?", absage) for i in range(3)]
    assert said == [TIMO] * 3, said
    assert len(_routed(room)) == 3
    said = await _turn(agent, "Und jetzt?", f"{absage} {absage}")
    assert said == TIMO and len(_routed(room)) == 4   # zweimal in einer Antwort: eine Weitergabe


@pytest.mark.asyncio
async def test_verfuegbar_wirft_nach_der_suche_rueckfall_nie_still():
    """Nachprüfung #1152 (2): wirft reader.available() im Task, gehen keine Inhalte raus (fail-closed), aber der
    gehaltene Satz bzw. der ehrliche Satz kommt; Delta bleibt nie still."""
    fake = Fake([GUT])
    agent, _room, session = await _setup(fake)
    reader = agent.operator_wissen_reader
    calls = {"n": 0}
    orig = reader.available

    def av() -> bool:
        calls["n"] += 1
        if calls["n"] > 1:
            raise RuntimeError("x")
        return orig()

    reader.available = av
    n0 = len(session.handles)
    assert await _turn(agent, FRAGE, ABSAGE) == ANNOUNCE
    await _settle(session, n0)
    assert session.replies == []
    assert _after(session, n0) == [NO_AGENT_LINE]


@pytest.mark.asyncio
async def test_gehaltener_turn_ohne_satz_kein_zweiter_ehrlicher_satz():
    """Nit Ilka: ist die Suche fertig, bevor ein Satz gehalten wurde, kommt nicht noch einmal der ehrliche Satz; eine
    später im Stream folgende Absage geht unverändert durch."""
    from agent.outfilter import Hold

    fake = Fake([SCHWACH])
    agent, _room, session = await _setup(fake)
    n0 = len(session.handles)
    assert await _turn(agent, "Wie ist der Stand?", ABSAGE) == ANNOUNCE
    await _settle(session, n0)
    agent.user_turn_seq += 1
    n1 = len(session.handles)
    h = agent.refusal_handoff("Weißt du es nicht?")   # gehalten, aber (noch) kein Satz abgelegt
    assert isinstance(h, Hold)
    await asyncio.sleep(0.1)
    assert _after(session, n1) == []   # kein zweiter ehrlicher Satz
    assert h.durch


@pytest.mark.asyncio
async def test_wiederholung_ohne_absage_bleibt_unveraendert():
    """Nach dem ehrlichen Satz: eine Antwort ohne Absage geht unverändert durch, auch wörtlich wiederholt."""
    agent, _room, _s = await _setup()
    assert await _turn(agent, "Wie ist der Stand?", ABSAGE) == NO_AGENT_LINE
    satz = "Es ist gerade kurz nach drei Uhr nachmittags."
    assert await _turn(agent, "Wie spät ist es?", satz) == satz
    assert await _turn(agent, "Wie spät noch mal?", satz) == satz


@pytest.mark.asyncio
async def test_neue_kette_ehrlicher_satz_wieder_nie_als_wiederholung_still():
    """Zwischen zwei Ketten liegt ein Turn ohne Netz: die neue Kette bekommt den ehrlichen Satz wieder; die Eigen-Dedupe
    verwirft ihn nicht als Wiederholung (sonst Stille). Gleiches für den Handlungssatz."""
    agent, _room, _s = await _setup()
    assert await _turn(agent, "Wie ist der Stand?", ABSAGE) == NO_AGENT_LINE
    assert await _turn(agent, "Wie spät ist es?", "Kurz nach drei.") == "Kurz nach drei."
    assert await _turn(agent, "Und das Budget?", ABSAGE) == NO_AGENT_LINE
    assert await _turn(agent, "Notier bitte: A.", "Okay, ich habe das notiert.") == NO_AGENT_ACT
    assert await _turn(agent, "Notier bitte: B.", "Okay, ich habe das notiert.") == NO_AGENT_ACT


@pytest.mark.asyncio
@pytest.mark.parametrize("v5", [True, False], ids=["v5", "normal"])
async def test_bitte_im_folge_turn_kein_okay_nie_still(v5):  # noqa: ANN001
    """Folge-Turn "Notier bitte: Rechnung prüfen.", das Modell behauptet "Okay, ich habe das notiert.": kein
    "Okay.", keine Stille, sondern der ehrliche Handlungssatz."""
    v5mode.set_active(v5)
    agent, room, _s = await _setup()
    assert await _turn(agent, "Wie ist der Stand?", ABSAGE) == NO_AGENT_LINE
    said = await _turn(agent, "Notier bitte: Rechnung prüfen.", "Okay, ich habe das notiert.")
    assert said == NO_AGENT_ACT, said
    assert _routed(room) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("v5", [True, False], ids=["v5", "normal"])
async def test_mit_agent_jede_nachfrage_weitergegeben_ohne_agent_neue_kette(v5):  # noqa: ANN001
    """Agent im Call: alle 7 Nachfragen gehen an Timo (100 %), keine Wissenssuche. Geht er, beginnt eine neue Kette:
    Wissen bzw. ehrlicher Satz."""
    from agent.tests.test_status_takt import CL

    v5mode.set_active(v5)
    agent, room, _s = await _setup()
    assert await _turn(agent, *SIEBEN[0]) == NO_AGENT_LINE
    fake = Fake([GUT])
    agent2, room2, _s2 = await _setup(fake, agent_in_call=True)
    said = [await _turn(agent2, u, m) for u, m in SIEBEN]
    assert said == [TIMO] * 7, said
    assert len(_routed(room2)) == 7
    assert fake.calls == []   # mit Agent keine Wissenssuche
    room2.remote_participants = {}
    assert await _turn(agent2, *SIEBEN[0]) == ANNOUNCE   # ohne Agent: erst das Wissen
    assert len(fake.calls) <= 1
    await asyncio.sleep(0.05)
    _join(room2, CL)
    assert await _turn(agent2, *SIEBEN[1]) == TIMO


# --- Wissen vor dem ehrlichen Satz -----------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("v5", [True, False], ids=["v5", "normal"])
async def test_ohne_agent_passender_treffer_antwort_aus_dem_wissen(v5):  # noqa: ANN001
    """Kein Agent, passender Treffer: Ansage statt Ersatzsatz, danach antwortet Delta aus dem Treffer."""
    v5mode.set_active(v5)
    fake = Fake([GUT, SCHWACH])
    agent, room, session = await _setup(fake)
    n0 = len(session.handles)
    assert await _turn(agent, FRAGE, ABSAGE) == ANNOUNCE
    await _settle(session, n0)
    assert fake.calls == [("acc-1", FRAGE)]
    assert NO_AGENT_LINE not in _after(session, n0) and NOTE_LINE not in _after(session, n0)
    (reply,) = session.replies
    assert reply.instructions and FRAGE in reply.instructions and "#1142" in reply.instructions
    assert _routed(room) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("hits", [[SCHWACH], []], ids=["schwach", "keine"])
async def test_ohne_agent_schwache_oder_keine_treffer_ehrlicher_satz(hits):  # noqa: ANN001
    """Kein passender Treffer: keine Inhalte, nach der Ansage der ehrliche Satz."""
    fake = Fake(hits)
    agent, _room, session = await _setup(fake)
    n0 = len(session.handles)
    assert await _turn(agent, FRAGE, ABSAGE) == ANNOUNCE
    await _settle(session, n0)
    assert _after(session, n0) == [NO_AGENT_LINE]
    assert session.replies == []


@pytest.mark.asyncio
async def test_gut_aber_nicht_jedes_fragewort_keine_antwort():
    """Messung: "Gehalt von Milan" fand "Gehaltene Mails … Milan" mit Güte gut. Nicht jedes Fragewort steht als Wort im
    Treffer: keine Antwort aus dem Wissen, ehrlicher Satz."""
    hit = dict(GUT, thema="Mail-Texte", text="Gehaltene Mails von Milan lassen sich neu prüfen.")
    fake = Fake([hit])
    agent, _room, session = await _setup(fake)
    n0 = len(session.handles)
    assert await _turn(agent, "Wie hoch ist das Gehalt von Milan?", ABSAGE) == ANNOUNCE
    await _settle(session, n0)
    assert session.replies == []
    assert _after(session, n0) == [NO_AGENT_LINE]


@pytest.mark.asyncio
async def test_beleg_nur_eng_am_treffer_erfundener_zusatz_verworfen():
    """Antwort aus dem Wissen: ein Satz eng aus dem Treffer gilt als belegt, ein frei erfundener Zusatz nicht."""
    fake = Fake([GUT])
    agent, _room, session = await _setup(fake)
    n0 = len(session.handles)
    eng = "Die Wissenssuche im Repo voicehook ist umgesetzt."
    zusatz = "Die Wissenssuche im Repo voicehook ist umgesetzt und der Login-Bug in der Abrechnung ist behoben."
    assert agent._claim_check(eng)[1] == "unbacked"   # Positivkontrolle: ohne Treffer unbelegt
    assert await _turn(agent, FRAGE, ABSAGE) == ANNOUNCE
    await _settle(session, n0)
    assert agent._claim_check(eng) == (eng, "ok")
    assert agent._claim_check(zusatz)[1] == "unbacked"
    assert agent._claim_check("Der Login-Bug ist behoben.")[1] == "unbacked"
    agent.user_turn_seq += 1   # nächster Turn: der Beleg gilt nicht mehr
    assert agent._claim_check(eng)[1] == "unbacked"


def test_beleg_verneinung_und_zahlen_pflicht():
    """Zweitreview #1152 (A): Verneinung und Zahlen sind Pflicht. "… ist nicht umgesetzt" bzw. "… wurde nie umgesetzt"
    ist aus "Delta sucht selbst im Wissen" nie belegt, ebenso ein anderes Datum oder eine andere PR-Nummer."""
    t = [f"{GUT['thema']} {GUT['text']}"]
    assert _wissen.eng_aus("Die Wissenssuche im Repo voicehook ist umgesetzt.", t)
    assert _wissen.eng_aus("Am 08.12. ist die Wissenssuche im Repo voicehook umgesetzt.", t)
    assert not _wissen.eng_aus("Die Wissenssuche im Repo voicehook ist nicht umgesetzt.", t)
    assert not _wissen.eng_aus("Die Wissenssuche im Repo voicehook wurde nie umgesetzt.", t)
    assert not _wissen.eng_aus("Am 09.12. ist die Wissenssuche im Repo voicehook umgesetzt.", t)
    assert not _wissen.eng_aus("Mit #1199 ist die Wissenssuche im Repo voicehook umgesetzt.", t)
    neg = ["Gebaut 08.12.2026: Delta sucht nicht selbst im Wissen im Repo voicehook"]
    assert not _wissen.eng_aus("Die Wissenssuche im Repo voicehook ist umgesetzt.", neg)   # umgekehrt


def test_fragewoerter_blockieren_nicht():
    """Zweitreview #1152 (D): Frage- und Füllwörter ("heißt", "eigentlich", "nochmal") müssen nicht im Treffer stehen;
    Inhaltswörter weiter schon."""
    hit = dict(GUT, thema="Raik", text="Der Telegram-Bot von Raik ist raik_oman_bot.")
    assert _wissen.exact("Wie heißt der Telegram-Bot von Raik eigentlich nochmal?", hit)
    assert not _wissen.exact("Wie heißt der Hund von Raik?", hit)


@pytest.mark.asyncio
async def test_fuellwort_turn_unterbricht_die_kette_nicht():
    """Zweitreview #1152 (C): "Ähm." zwischen zwei Absagen startet keine neue Kette, der ehrliche Satz fällt nur einmal."""
    agent, _room, _s = await _setup()
    assert await _turn(agent, "Wie ist der Stand?", ABSAGE) == NO_AGENT_LINE
    assert await _turn(agent, "Ähm.", "Ja?") == "Ja?"
    assert await _turn(agent, "Weißt du es nicht?", "Nein, das weiß ich nicht.") == "Nein, das weiß ich nicht."


@pytest.mark.asyncio
async def test_konto_ohne_wissen_keine_suche_ehrlicher_satz():
    """Konto ohne Einträge (n = 0): keine Suche, ehrlicher Satz sofort (kein Notiz-Satz)."""
    fake = Fake([GUT])
    agent, _room, _s = await _setup(fake, n=0)
    assert await _turn(agent, FRAGE, ABSAGE) == NO_AGENT_LINE
    assert fake.calls == []


@pytest.mark.asyncio
async def test_gast_im_raum_keine_suche_keine_inhalte():
    """Gast hört mit: keine Suche, keine Inhalte, ehrlicher Satz."""
    fake = Fake([GUT])
    agent, _room, session = await _setup(fake, guest=True)
    n0 = len(session.handles)
    assert await _turn(agent, FRAGE, ABSAGE) == NO_AGENT_LINE
    await asyncio.sleep(0.05)
    assert fake.calls == []
    assert session.replies == []
    assert not any("#1142" in (t or "") for t in _after(session, n0))


@pytest.mark.asyncio
async def test_gast_kommt_waehrend_der_suche_keine_inhalte():
    """Gast kommt, während die Suche im Thread läuft: keine Inhalte, ehrlicher Satz."""
    fake = Fake([GUT], block_s=0.1)
    agent, _room, session = await _setup(fake)
    n0 = len(session.handles)
    assert await _turn(agent, FRAGE, ABSAGE) == ANNOUNCE
    agent.operator_wissen_reader.guest = lambda: True
    await _settle(session, n0)
    assert session.replies == []
    assert _after(session, n0) == [NO_AGENT_LINE]


@pytest.mark.asyncio
async def test_suche_nicht_auf_der_schleife():
    """Die Suche läuft in einem Thread: die Ansage kommt sofort, die Schleife bleibt frei (SQLite 0,3 s)."""
    fake = Fake([GUT], block_s=0.3)
    agent, _room, session = await _setup(fake)
    n0 = len(session.handles)
    t0 = time.monotonic()
    assert await _turn(agent, FRAGE, ABSAGE) == ANNOUNCE
    assert time.monotonic() - t0 < 0.2
    ticks = 0
    while len(session.handles) == n0 and ticks < 200:
        await asyncio.sleep(0.005)
        ticks += 1
    assert ticks >= 10, ticks   # die Schleife lief weiter, während der Thread suchte
    assert fake.threads and all(t != threading.get_ident() for t in fake.threads)
    assert len(session.replies) == 1


@pytest.mark.asyncio
async def test_absage_auch_aus_dem_wissen_einmal_je_turn():
    """Sagt Delta auch nach der Wissens-Antwort ab (gleicher Turn): keine zweite Suche, ehrlicher Satz."""
    fake = Fake([GUT])
    agent, _room, session = await _setup(fake)
    n0 = len(session.handles)
    assert await _turn(agent, FRAGE, ABSAGE) == ANNOUNCE
    await _settle(session, n0)
    assert await _answer(agent, ABSAGE, user=FRAGE) == NO_AGENT_LINE   # derselbe Turn (user_turn_seq unverändert)
    assert len(fake.calls) == 1


# --- Gemini-Live-Modus -----------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_live_antwort_aus_dem_wissen_als_system_turn():
    """Live (Realtime): Antwort aus dem Wissen als [System]-User-Turn, nie instructions=; ohne Treffer der ehrliche
    Satz als Systemansage."""
    fake = Fake([GUT])
    agent, _room, session = await _setup(fake, live=True)
    agent.user_turn_seq = 1
    n0 = len(session.handles)
    assert agent.refusal_handoff(FRAGE) == ANNOUNCE
    await _settle(session, n0)
    (reply,) = session.replies
    assert reply.instructions is None
    assert reply.text.startswith("[System]") and "#1142" in reply.text and FRAGE in reply.text

    fake2 = Fake([SCHWACH])
    agent2, _room2, session2 = await _setup(fake2, live=True)
    agent2.user_turn_seq = 1
    n1 = len(session2.handles)
    assert agent2.refusal_handoff(FRAGE) == ANNOUNCE
    await _settle(session2, n1)
    (r2,) = session2.replies
    assert r2.text.startswith("[System]") and NO_AGENT_LINE in r2.text and "#1142" not in r2.text
