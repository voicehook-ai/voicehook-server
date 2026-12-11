"""Unterbrechungsmarker für Deltas eigene Aufzählungen (Produktentscheidung 10.12.2026, ownmark.py).

Szenario: Delta zählt 3 Punkte auf, der Nutzer wirft kurz nach Punkt 1, 2 oder 3 etwas ein,
einmal 0,6 s („Ja, das!“, bricht nicht ab: barge_min_s 1,0 s), einmal 1,4 s (bricht ~1,1 s nach
seinem Sprechbeginn ab). Erwartet: der Marker im NÄCHSTEN Delta-Turn nennt den Punkt, der beim
VAD-Start zuletzt vollständig gesagt war; genau einmal; ohne Aufzählung nichts.
Deterministisch: Uhr und Zeitachse kommen aus livekits Standardrate (3,83 Silben/s).
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from livekit.agents import Agent, llm

from agent import ownmark
from agent.ownmark import OWN_MARK_ID, STANDARD_SPEECH_RATE, punkte, silben
from agent.relay import RelayAgent, build_relay_handlers
from agent.tests.test_say_queue import QUIET, FakeSession, _room

LISTE = ("Drei Möglichkeiten. Erstens räumen wir das Kanban auf. Zweitens fahren wir die Abnahme. "
         "Drittens veröffentlichen wir die CLI.")
OHNE = "Der Fix ist gebaut und getestet. Der Pull Request wartet auf deine Freigabe."
VAD_LATENZ_S = 0.1     # Schätzung: VAD-Start bis Abbruch zusätzlich zur Mindestdauer
BARGE_MIN_S = 1.0


def _ende_punkt(text: str, nr: int) -> float:
    """Sekunde, zu der Punkt `nr` in `text` fertig gesprochen ist (Standardrate)."""
    p = punkte(text)[nr - 1]
    return silben(text[:p.end]) / STANDARD_SPEECH_RATE


def _gesprochen_bis(text: str, t: float) -> str:
    return text[:ownmark.pos_nach_silben(text, t * STANDARD_SPEECH_RATE)].strip()


# ── 1. reine Funktionen ────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("text,n", [
    (LISTE, 3),
    ("Drei Dinge: 1. Kanban aufräumen. 2. Abnahme fahren. 3. CLI veröffentlichen.", 3),
    ("Optionen:\n- Kanban\n- Abnahme\n- CLI", 3),
    ("Zwei Wege: A) sofort deployen, B) erst die Abnahme.", 2),
    ("First, clean the board. Second, run the check. Third, ship.", 3),
    (OHNE, 0),
    ("Ich habe 2. Dezember gesagt, nicht 3. Dezember.", 0),
])
def test_punkte_erkennt_aufzaehlungen(text, n):
    assert len(punkte(text)) == n


def test_ohne_aufzaehlung_kein_marker():
    assert ownmark.own_marker_for(full=OHNE, spoken=OHNE, cut=False, start=0.0, end=5.0, vad=2.0) is None


def test_marker_nennt_punkt_und_quelle():
    t = _ende_punkt(LISTE, 2) + 0.2
    m = ownmark.own_marker_for(full=LISTE, spoken=LISTE, cut=False, start=0.0,
                               end=silben(LISTE) / STANDARD_SPEECH_RATE, vad=t)
    assert "zuletzt vollständig gesagt: Punkt 2 «Zweitens fahren wir die Abnahme.»" in m
    assert "meist Punkt 2." in m and "gemessene Ausgabedauer" in m and "frag kurz nach" not in m


def test_marker_englisch():
    text = "First, clean the board. Second, run the check. Third, ship."
    t = _ende_punkt(text, 1) + 0.2
    m = ownmark.own_marker_for(full=text, spoken=text, cut=False, start=0.0, end=None, vad=t, en=True)
    assert "Last point fully said by then: 1" in m and "estimate at 3.83 syllables/s" in m
    assert "usually point 1" in m or "Point 1 or 2?" in m


# ── 2. Verdrahtung über die Relay-Handler (Fake-Session, injizierte Uhr) ────────────────
class _Uhr:
    def __init__(self) -> None:
        self.t = 100.0

    def __call__(self) -> float:
        return self.t


def _build():  # noqa: ANN202
    uhr = _Uhr()
    session, agent = FakeSession(), RelayAgent(instructions="x")
    session.current_speech = object()      # Deltas eigene Ausgabe (kein operator_handle)
    h = build_relay_handlers(session, agent, room=_room(), live=False, say_quiet=QUIET, hold_s=30, clock=uhr)
    return session, agent, h, uhr


def _agent_state(session, old: str, new: str) -> None:  # noqa: ANN001
    session.listeners["agent_state_changed"](SimpleNamespace(old_state=old, new_state=new))


def _item(session, text: str, interrupted: bool) -> None:  # noqa: ANN001
    session.listeners["conversation_item_added"](
        SimpleNamespace(item=SimpleNamespace(role="assistant", text_content=text, interrupted=interrupted)))


async def _delta_turn(agent, monkeypatch, user_text: str):  # noqa: ANN001, ANN202
    seen: dict = {}

    async def fake_llm_node(_agent, ctx, _tools, _ms):  # noqa: ANN001, ANN202
        seen["items"] = list(ctx.items)
        yield "ok"

    monkeypatch.setattr(Agent.default, "llm_node", fake_llm_node)
    ctx = llm.ChatContext.empty()
    ctx.add_message(role="user", content=user_text)
    [c async for c in agent.llm_node(ctx, [], None)]
    return next((i.text_content for i in seen.get("items", []) if getattr(i, "id", None) == OWN_MARK_ID), None)


async def _szenario(monkeypatch, text: str, nach_punkt: int | None, einwurf_s: float, vad_bei: float | None = None):  # noqa: ANN001, ANN202
    """Delta spricht `text`; der Nutzer setzt 0,2 s nach Punkt `nach_punkt` ein (oder bei `vad_bei` s)
    und spricht `einwurf_s`. Ab BARGE_MIN_S + VAD_LATENZ_S bricht Delta ab (wie livekit/bargeword)."""
    session, agent, h, uhr = _build()
    agent.last_reply_parts = [text]
    dauer = silben(text) / STANDARD_SPEECH_RATE
    vad = vad_bei if vad_bei is not None else _ende_punkt(text, nach_punkt) + 0.2
    t0 = uhr.t
    _agent_state(session, "thinking", "speaking")
    uhr.t = t0 + vad
    session.user("speaking")
    cut_at = vad + BARGE_MIN_S + VAD_LATENZ_S
    if einwurf_s >= BARGE_MIN_S and cut_at < dauer:
        uhr.t = t0 + cut_at
        _agent_state(session, "speaking", "listening")
        _item(session, _gesprochen_bis(text, cut_at), interrupted=True)
        vorher = _gesprochen_bis(text, cut_at)              # das sieht das LLM ohne Marker
    else:
        uhr.t = t0 + dauer
        _agent_state(session, "speaking", "listening")
        _item(session, text, interrupted=False)
        vorher = text
    uhr.t = t0 + max(vad + einwurf_s, dauer) + 0.5
    session.user("listening")
    await asyncio.sleep(0)
    hint = await _delta_turn(agent, monkeypatch, "Ja, das!")
    return agent, hint, vorher


def _letzter_voll(text: str) -> int | None:
    pts = punkte(LISTE)
    nr = None
    for p in pts:
        if LISTE[p.start:p.end] in text:
            nr = p.nr
    return nr


@pytest.mark.asyncio
@pytest.mark.parametrize("nach_punkt", [1, 2, 3])
@pytest.mark.parametrize("einwurf_s", [0.6, 1.4])
async def test_einwurf_nach_punkt_marker_trifft(monkeypatch, nach_punkt, einwurf_s):
    agent, hint, _vorher = await _szenario(monkeypatch, LISTE, nach_punkt, einwurf_s)
    assert hint is not None, "kein Unterbrechungsmarker im nächsten Delta-Turn"
    assert f"zuletzt vollständig gesagt: Punkt {nach_punkt} " in hint
    if einwurf_s < BARGE_MIN_S or nach_punkt == 3:
        # zu Ende gesprochen: Stelle aus der gemessenen Ausgabedauer -> eindeutig
        assert f"meist Punkt {nach_punkt}." in hint and "frag kurz nach" not in hint
    else:
        # abgebrochen: Stelle geschätzt (±20 %): entweder eindeutig N oder Nachfrage, die N enthält; nie ein
        # anderer Punkt als „meist“
        import re
        m = re.search(r"„Punkt (\d) oder (\d)\?“", hint)
        assert (f"meist Punkt {nach_punkt}." in hint) or (m and str(nach_punkt) in m.groups())
    # genau einmal: der Turn danach trägt nichts mehr
    assert await _delta_turn(agent, monkeypatch, "und weiter?") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("einwurf_s", [0.6, 1.4])
async def test_einwurf_ohne_aufzaehlung_aendert_nichts(monkeypatch, einwurf_s):
    _agent, hint, _vorher = await _szenario(monkeypatch, OHNE, None, einwurf_s, vad_bei=1.5)
    assert hint is None


@pytest.mark.asyncio
async def test_ohne_einwurf_kein_marker(monkeypatch):
    session, agent, h, uhr = _build()
    agent.last_reply_parts = [LISTE]
    _agent_state(session, "thinking", "speaking")
    uhr.t += 7.0
    _agent_state(session, "speaking", "listening")
    _item(session, LISTE, interrupted=False)
    assert await _delta_turn(agent, monkeypatch, "Ja, das!") is None


@pytest.mark.asyncio
async def test_marker_verfaellt(monkeypatch):
    session, agent, h, uhr = _build()
    agent.last_reply_parts = [LISTE]
    _agent_state(session, "thinking", "speaking")
    uhr.t += 2.0
    session.user("speaking")
    uhr.t += 5.0
    _agent_state(session, "speaking", "listening")
    _item(session, LISTE, interrupted=False)
    uhr.t += ownmark.OWN_MARK_MAX_AGE_S + 1
    assert await _delta_turn(agent, monkeypatch, "Ja, das!") is None


# ── 3. Review #1155: mitten im Punkt -> nachfragen, fast fertig -> meist N ─────────────
def _mitten(text: str, nr: int, anteil: float) -> float:
    p = punkte(text)[nr - 1]
    a, e = silben(text[:p.start]), silben(text[:p.end])
    return (a + anteil * (e - a)) / STANDARD_SPEECH_RATE


def test_mitten_im_punkt_fragt_nach():
    dauer = silben(LISTE) / STANDARD_SPEECH_RATE
    m = ownmark.own_marker_for(full=LISTE, spoken=LISTE, cut=False, start=0.0, end=dauer,
                               vad=_mitten(LISTE, 3, 0.5))
    assert "Angefangen: Punkt 3 «Drittens" in m
    assert "frag kurz nach („Punkt 2 oder 3?“)" in m and "meist Punkt" not in m


def test_fast_fertig_meist_dieser_punkt():
    dauer = silben(LISTE) / STANDARD_SPEECH_RATE
    m = ownmark.own_marker_for(full=LISTE, spoken=LISTE, cut=False, start=0.0, end=dauer,
                               vad=_mitten(LISTE, 2, 0.85))
    assert "meist Punkt 2." in m and "frag kurz nach" not in m


def test_schaetzung_unsicher_an_der_grenze_fragt_nach():
    # Delta spricht noch (kein Ende bekannt): Standardrate ±20 % -> Grenze 1|2 im Fenster
    m = ownmark.own_marker_for(full=LISTE, spoken=None, cut=False, start=0.0, end=None,
                               vad=_ende_punkt(LISTE, 1) + 0.2)
    assert "Schätzung über 3,83 Silben/s, ±20 %" in m
    assert "„Punkt 1 oder 2?“" in m


def test_deutung_audio_eindeutig_in_der_pause():
    p = punkte(LISTE)[1]
    assert ownmark.deutung(LISTE, silben(LISTE[:p.end]) + 0.5) == (2,)


# ── 4. Kalibrierung der Sprechrate je Call (Review #1155) ─────────────────────────────
SAETZE = ("Guten Morgen, ich habe die Lage gelesen und das Kanban ist aktuell.",
          "Die Abnahme lief zweimal grün, die Serie steht bei eins.",
          "Bodo hat das Sicherheits-OK für den Wissens-PR gegeben.",
          "Kurz zum Ablauf: erst die Tests, dann der Deploy, dann die Abnahme.")


def test_sprechrate_startwert_ohne_probe():
    sr = ownmark.Sprechrate()
    assert sr.rate() == STANDARD_SPEECH_RATE and sr.fehler() == ownmark.SCHAETZ_FEHLER


def test_sprechrate_konvergiert_und_fenster_schrumpft():
    sr = ownmark.Sprechrate()
    fehler = []
    for text, j in zip(SAETZE, (1.04, 0.96, 1.02, 0.98), strict=True):
        assert sr.probe(text, silben(text) / 3.2 / j)
        fehler.append(sr.fehler())
    assert abs(sr.rate() - 3.2) / 3.2 < 0.03
    assert fehler == sorted(fehler, reverse=True) and fehler[-1] < ownmark.SCHAETZ_FEHLER


def test_sprechrate_verwirft_ausreisser_und_kurze_proben():
    sr = ownmark.Sprechrate()
    for text in SAETZE[:3]:
        sr.probe(text, silben(text) / 4.0)
    assert not sr.probe(SAETZE[3], silben(SAETZE[3]) / 4.0 / 0.55)   # Hänger: 45 % zu langsam
    assert not sr.probe("Ja.", 0.3)                                    # zu kurz
    assert not sr.probe(SAETZE[0], 60.0)                               # Stille: unter 2 Silben/s
    assert len(sr.proben) == 3 and sr.verworfen == 2 and abs(sr.rate() - 4.0) < 0.01


def test_kalibrierte_rate_im_marker_und_kleineres_fenster():
    sr = ownmark.Sprechrate()
    for text in SAETZE:
        sr.probe(text, silben(text) / 4.5)
    vad = silben(LISTE[:punkte(LISTE)[1].end]) / 4.5 + 0.2   # echte Rate 4,5, Pause nach Punkt 2, Delta spricht noch
    m = ownmark.own_marker_for(full=LISTE, spoken=None, cut=False, start=0.0, end=None, vad=vad, sprechrate=sr)
    assert "Schätzung über 4,50 Silben/s, ±5 % (gemessen in diesem Call)" in m
    assert "meist Punkt 2." in m
    ohne = ownmark.own_marker_for(full=LISTE, spoken=None, cut=False, start=0.0, end=None, vad=vad)
    assert "3,83 Silben/s, ±20 %" in ohne


@pytest.mark.asyncio
async def test_relay_kalibriert_aus_eigener_antwort(monkeypatch):
    """Eine zu Ende gesprochene eigene Antwort wird Probe; der nächste Marker nennt die gemessene Rate."""
    session, agent, h, uhr = _build()
    satz = SAETZE[0]
    agent.last_reply_parts = [satz]
    _agent_state(session, "thinking", "speaking")
    uhr.t += silben(satz) / 3.2
    _agent_state(session, "speaking", "listening")
    _item(session, satz, interrupted=False)
    session.current_speech = object()                  # nächste eigene Ausgabe: die Liste
    agent.last_reply_parts = [LISTE]
    _agent_state(session, "listening", "speaking")
    uhr.t += silben(LISTE[:punkte(LISTE)[0].end]) / 3.2 + 0.2
    session.user("speaking")
    hint = await _delta_turn(agent, monkeypatch, "Ja, das!")
    assert hint is not None and "3,20 Silben/s" in hint and "gemessen in diesem Call" in hint


# ── 5. Review #1155 (598af201): Probe unabhängig von der Ereignis-Reihenfolge, Log nur Enums ──
def _probe_lauf(session, agent, uhr, satz: str, item_zuerst: bool) -> None:  # noqa: ANN001
    session.current_speech = object()
    agent.last_reply_parts = [satz]
    _agent_state(session, "listening", "speaking")
    uhr.t += silben(satz) / 3.2
    if item_zuerst:
        _item(session, satz, interrupted=False)
        _agent_state(session, "speaking", "listening")
    else:
        _agent_state(session, "speaking", "listening")
        _item(session, satz, interrupted=False)


@pytest.mark.asyncio
@pytest.mark.parametrize("item_zuerst", [True, False])
async def test_probe_beide_reihenfolgen_genau_eine_je_antwort(monkeypatch, item_zuerst, caplog):
    session, agent, h, uhr = _build()
    caplog.set_level("INFO", logger="voicehook.relay")
    for satz in SAETZE[:3]:
        _probe_lauf(session, agent, uhr, satz, item_zuerst)
    raten = [r.getMessage() for r in caplog.records if r.getMessage().startswith("[own-mark] rate=")]
    assert len(raten) == 3, raten            # genau eine Probe je Antwort, nie doppelt
    assert raten[-1].endswith("proben=3")
    # dieselbe Antwort meldet sich nochmal (Ereignis doppelt): keine zweite Probe
    _agent_state(session, "listening", "listening")
    _item(session, SAETZE[2], interrupted=False)
    assert len([r for r in caplog.records if r.getMessage().startswith("[own-mark] rate=")]) == 3


@pytest.mark.asyncio
async def test_log_nur_enums_kein_text(monkeypatch, caplog):
    session, agent, h, uhr = _build()
    caplog.set_level("INFO", logger="voicehook.relay")
    agent.last_reply_parts = [LISTE]
    _agent_state(session, "thinking", "speaking")
    uhr.t += _ende_punkt(LISTE, 2) + 0.2
    session.user("speaking")
    uhr.t += 2.0
    _agent_state(session, "speaking", "listening")
    _item(session, LISTE, interrupted=False)
    assert await _delta_turn(agent, monkeypatch, "Ja, das!") is not None
    zeile = next(r.getMessage() for r in caplog.records if r.getMessage().startswith("[own-mark] vad_s="))
    import re
    assert re.fullmatch(r"\[own-mark\] vad_s=\d+\.\d\d cut=(True|False) zeichen=\d+ deutung=(meist|frage|keine) "
                        r"quelle=(audio|schaetzung|kalibriert) proben=\d+", zeile), zeile
    assert "Kanban" not in zeile and "Abnahme" not in zeile
