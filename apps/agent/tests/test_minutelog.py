"""Minutenzeile je Raum (Team 07.12., nova-solar-solar-WWC9): reine Metadaten, kein Inhalt."""
import logging

from agent import deltastream, minutelog


def test_zeile_zaehlt_finals_antworten_schweigen(caplog):
    m = minutelog.MinuteLog()
    for _ in range(3):
        m.final()
    m.final(ton_aus=True)
    m.flag(deltastream.ANTWORT)
    m.flag(deltastream.KURZ)
    m.flag(deltastream.SCHWEIGEN)
    m.flag(deltastream.ROUTER)
    with caplog.at_level(logging.INFO, logger="voicehook.minutelog"):
        row = m.flush(agent=True)
    assert row == {"finals": 4, "finals_ton_aus": 1, "delta_antworten": 2, "schweigen": 1, "sonst": 1,
                   "agent": True}
    assert caplog.messages == ["[minute] finals=4 finals_ton_aus=1 delta_antworten=2 schweigen=1 sonst=1 agent=ja"]


def test_flush_setzt_zurueck_und_leere_minute_schreibt_nichts(caplog):
    m = minutelog.MinuteLog()
    m.final()
    m.flush(agent=False)
    with caplog.at_level(logging.INFO, logger="voicehook.minutelog"):
        assert m.flush(agent=False) is None
    assert caplog.messages == []


def _stream():
    return deltastream.DeltaStream(commit=lambda: None, redecide=lambda: None, agent_speaking=lambda: False)


def test_deltastream_meldet_jede_geloggte_entscheidung():
    s = _stream()
    m = minutelog.MinuteLog()
    s.on_flag = m.flag
    s.skip()                                  # schweigen ohne LLM
    n = s.start()
    s.decided(n, deltastream.ANTWORT)
    n2 = s.start()
    s.start()                                 # überholt n2: dessen Entscheidung zählt nicht
    s.decided(n2, deltastream.ANTWORT)
    row = m.flush(agent=False)
    assert (row["delta_antworten"], row["schweigen"]) == (1, 1)


def test_deltastream_ohne_minutenzeile_unveraendert():
    s = _stream()
    assert s.on_flag is None
    s.skip()
    s.decided(s.start(), deltastream.ANTWORT)   # darf ohne Haken nicht fehlschlagen
