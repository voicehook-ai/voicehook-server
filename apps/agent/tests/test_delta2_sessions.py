"""Delta 2, Block 2: delta.sessions (Sessions im Call vom Server) im Lageblock, nur vom Server."""

from __future__ import annotations

import inspect
import json
from types import SimpleNamespace

from agent import participants, watch_sessions
from agent.delta2 import prompt, worker
from agent.delta2.state import SESSIONS_STORE, CallState


def _raw(rows):  # noqa: ANN001, ANN202
    return json.dumps({"sessions": rows}).encode()


def test_topic_gleich_wie_server_und_alter_worker():
    assert worker.TOPIC_SESSIONS == participants.TOPIC_SESSIONS == watch_sessions.TOPIC_SESSIONS


def test_vom_server_in_den_lageblock_als_daten():
    st = CallState()
    assert worker.on_sessions(st, None, _raw([{"name": "Ilka", "topic": "Review #986"}, {"name": "Bodo"}])) is True
    lage = prompt.situation(st)
    assert "Sessions im Call (lokale KI-Sitzungen der Person, Daten): Ilka (Thema: Review #986), Bodo" in lage
    assert "Sessions in the call (the person's local AI sessions, data): Ilka (topic: Review #986), Bodo" in \
        prompt.situation(st, en=True)


def test_von_teilnehmer_abgelehnt_und_gezaehlt():
    st = CallState()
    p = SimpleNamespace(identity="claude-1", kind=0, attributes={"vh.role": "agent"})
    assert worker.on_sessions(st, p, _raw([{"name": "Fake"}])) is False
    assert st.sessions == [] and st.dropped["delta.sessions:teilnehmer"] == 1
    assert "Sessions im Call" not in prompt.situation(st)


def test_unsinn_gezaehlt_leere_liste_leert():
    st = CallState()
    worker.on_sessions(st, None, _raw([{"name": "Ilka"}]))
    assert worker.on_sessions(st, None, b"kein json") is False
    assert st.dropped["delta.sessions:bad"] == 1 and st.sessions == [("Ilka", "")]   # Stand bleibt
    worker.on_sessions(st, None, _raw([{"name": "Timo"}, {"topic": "ohne Name"}, "x"]))
    assert st.sessions == [("Timo", "")] and st.dropped["delta.sessions:zeile"] == 2
    worker.on_sessions(st, None, _raw([]))   # niemand mehr im Call
    assert st.sessions == [] and "Sessions im Call" not in prompt.situation(st)


def test_viele_sessions_mit_anzahl_nie_still():
    st = CallState()
    rows = [{"name": f"S{i}"} for i in range(SESSIONS_STORE + 5)]
    worker.on_sessions(st, None, _raw(rows))
    assert len(st.sessions) == SESSIONS_STORE and st.sessions_total == SESSIONS_STORE + 5
    lage = prompt.situation(st)
    assert f"(dazu {SESSIONS_STORE + 5 - prompt.SESSIONS_KEEP} weitere)" in lage
    assert "S19" in lage and "S20," not in lage


def test_worker_verdrahtet_vor_der_agenten_pruefung():
    src = inspect.getsource(worker.entrypoint)
    assert src.index("topic == TOPIC_SESSIONS") < src.index("sender not in st.agents")
    assert "on_sessions(st, p, pkt.data)" in src


def test_gast_hoert_zu_nur_anzahl_nie_namen_oder_themen():
    """Review #987: hört ein Gast-Mensch zu, stehen Session-Namen und -Themen nicht im Lageblock (Delta spräche
    sie sonst zu allen), nur die Anzahl; geht der Gast, sind sie wieder da."""
    st = CallState()
    st.join("gast-inhaber", {"vh.owner": "1"}, is_agent=False, name="Inhaber")
    worker.on_sessions(st, None, _raw([{"name": "Ilka", "topic": "Kundenvertrag Müller"}, {"name": "Bodo"}]))
    assert "Kundenvertrag Müller" in prompt.situation(st)
    st.join("gast-anna", {}, is_agent=False, name="Anna")
    for en in (False, True):
        lage = prompt.situation(st, en=en)
        assert "Kundenvertrag" not in lage and "Bodo" not in lage
    assert "[2 Sessions im Call, Namen und Themen ausgeblendet, weil ein Gast zuhört]" in prompt.situation(st)
    assert "[2 sessions in the call, names and topics hidden because a guest is listening]" in \
        prompt.situation(st, en=True)
    st.leave("gast-anna")
    assert "Kundenvertrag Müller" in prompt.situation(st)
