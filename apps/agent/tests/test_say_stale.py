"""Kein Verfall nach Zeit (Produktentscheidung 23.10.2026, Raum lucid-vivid-nova-Z3WT: seq 17 vom Inhaber
unterbrochen, 61 s später als "stale" verworfen, nie gesagt). Früher flogen eingereihte, nicht
gesprochene Aussagen nach VOICEHOOK_SAY_STALE_S (60 s) raus. Jetzt verfällt ein say nur
inhaltlich (überholt per overwrite/revise, Board erledigt, Nutzer-Stopp) oder weil er gesagt
wurde; bis dahin wartet er in der Queue bzw. auf der Merkliste und in Deltas Kontext."""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

import pytest

from agent import lang as call_lang
from agent.bridge import revise_event
from agent.relay import STALE, TOPIC_REVISE, say_stale_max_s, say_stale_s
from agent.tests.test_status_takt import CL, _setup
from agent.tests.test_user_stop import _build, _pkt, _pub, _states

LIM = 0.25
FIRST = "Der Fix ist gebaut und getestet. Der Pull Request wartet auf deine Freigabe."
SECOND = "Zweitens: die Tests sind grün und der Deploy läuft."
LINE = "Der Login-Fix ist live und die Tests sind grün, du kannst es jetzt ausprobieren."


@pytest.fixture
def lang(monkeypatch):  # noqa: ANN001, ANN201
    def set_(code: str) -> None:
        monkeypatch.setattr(call_lang, "_current", code)
    set_("de")
    return set_


# ── Env: abgeschafft ─────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("raw", [None, "", "90", "0", "2.5"])
def test_say_stale_s_always_off(monkeypatch, raw) -> None:  # noqa: ANN001
    if raw is None:
        monkeypatch.delenv("VOICEHOOK_SAY_STALE_S", raising=False)
    else:
        monkeypatch.setenv("VOICEHOOK_SAY_STALE_S", raw)
    assert say_stale_s() == 0.0 and say_stale_max_s() == 0.0


# ── Queue: Repro (rot auf main) ──────────────────────────────────────────────────────
@pytest.mark.asyncio
async def test_old_queued_say_is_not_dropped(monkeypatch, lang) -> None:  # noqa: ANN001
    monkeypatch.setenv("VOICEHOOK_SAY_STALE_S", str(LIM))      # wird ignoriert
    session, _agent, room, h = _build()
    await h.on_say(_pkt("claude-1", {"text": FIRST, "seq": 1}))
    await h.on_say(_pkt("claude-1", {"text": SECOND, "seq": 2}))
    await asyncio.sleep(LIM * 2)
    session.handles[0].finish()
    await asyncio.sleep(0.15)
    assert session.said == [FIRST, SECOND]                # alt, aber nicht überholt: gesprochen
    assert not any(r == STALE for _s, _st, r in _states(room))
    assert not _pub(room, TOPIC_REVISE)


@pytest.mark.asyncio
async def test_superseded_queued_say_is_not_spoken(lang) -> None:  # noqa: ANN001
    session, _agent, room, h = _build()
    await h.on_say(_pkt("claude-1", {"text": FIRST, "seq": 1}))
    await h.on_say(_pkt("claude-1", {"text": SECOND, "seq": 2}))
    await h.on_say(_pkt("claude-1", {"text": LINE, "seq": 3, "mode": "overwrite"}))   # überholt seq 2
    session.handles[0].finish()
    await asyncio.sleep(0.15)
    assert SECOND not in session.said and LINE in session.said


# ── Positivkontrollen ────────────────────────────────────────────────────────────────
@pytest.mark.asyncio
async def test_fresh_say_is_spoken(monkeypatch, lang) -> None:  # noqa: ANN001
    monkeypatch.setenv("VOICEHOOK_SAY_STALE_S", "5")
    session, _agent, room, h = _build()
    await h.on_say(_pkt("claude-1", {"text": FIRST, "seq": 1}))
    await h.on_say(_pkt("claude-1", {"text": SECOND, "seq": 2}))
    await asyncio.sleep(LIM * 2)
    session.handles[0].finish()
    await asyncio.sleep(0.15)
    assert session.said == [FIRST, SECOND]
    assert not _pub(room, TOPIC_REVISE)


@pytest.mark.asyncio
async def test_env_zero_disables(monkeypatch, lang) -> None:  # noqa: ANN001
    monkeypatch.setenv("VOICEHOOK_SAY_STALE_S", "0")
    session, _agent, room, h = _build()
    await h.on_say(_pkt("claude-1", {"text": FIRST, "seq": 1}))
    await h.on_say(_pkt("claude-1", {"text": SECOND, "seq": 2}))
    await asyncio.sleep(LIM * 2)
    session.handles[0].finish()
    await asyncio.sleep(0.15)
    assert session.said == [FIRST, SECOND]
    assert not any(r == STALE for _s, _st, r in _states(room))


@pytest.mark.asyncio
async def test_say_cut_three_times_by_human_is_not_stale(monkeypatch, lang) -> None:  # noqa: ANN001
    """Repro onyx-calm-lumen-G3AW (21.10.): die say kommt dran, der Mensch spricht hinein,
    Abbruch, Rest wartet auf seine Pause, wieder Abbruch ... Gesamtzeit über der Schwelle.
    Bisher erbte der Rest das Alter ab erstem Einreihen und flog als VERALTET raus. Jetzt:
    Uhr steht, solange auf den Menschen gewartet wird, und beginnt nach jedem Sprechversuch
    neu; der Rest kommt in der nächsten Lücke."""
    lim = 0.4
    monkeypatch.setenv("VOICEHOOK_SAY_STALE_S", str(lim))
    monkeypatch.delenv("VOICEHOOK_SAY_STALE_MAX_S", raising=False)   # Default 3 x lim
    session, _agent, room, h = _build()
    t0 = asyncio.get_running_loop().time()
    await h.on_say(_pkt("claude-1", {"text": FIRST, "seq": 1}))
    for i in range(3):
        await asyncio.sleep(lim * 0.15)                  # say läuft
        session.user("speaking")                         # Mensch spricht hinein
        session.handles[-1].finish("Der Fix ist gebaut und getestet." if i == 0 else "",
                                   interrupted=True)
        await asyncio.sleep(lim * 0.3)                   # Rest wartet: Mensch spricht weiter
        session.user("listening")
        # Lücke: Rest beginnt; warten statt fester 0,15 s (CI-Last 21.10.: Rest kam später)
        for _ in range(100):
            if len(session.handles) == i + 2:
                break
            await asyncio.sleep(0.02)
        assert len(session.handles) == i + 2, i
    assert asyncio.get_running_loop().time() - t0 > lim * 1.5   # Gesamtzeit über der Schwelle
    session.handles[-1].finish()
    await asyncio.sleep(0.1)
    st = _states(room)
    assert not any(r == STALE for _s, _st, r in st)
    assert session.said[-1] == "Der Pull Request wartet auf deine Freigabe."
    assert (1, "spoken", None) in st
    assert not _pub(room, TOPIC_REVISE)


# ── Merkliste: nichts Altes zurückholen ──────────────────────────────────────────────
@pytest.mark.asyncio
async def test_merkliste_old_entry_recalled_not_dropped(lang) -> None:  # noqa: ANN001
    _agent, session, h, clock = await _setup(mode=None)
    h.unsaid_note(LINE, "operator", CL, seq=7)
    clock.t += 300
    h.status_takt_tick()
    await asyncio.sleep(0)
    assert sum(LINE in x and "Themenbezug" in x for x in session.said) == 1
    assert not any(d.get("stale") for d, _to in _pub(h_room(h), TOPIC_REVISE))


@pytest.mark.asyncio
async def test_merkliste_age_counts_from_cut_not_first_enqueue(monkeypatch, lang) -> None:  # noqa: ANN001
    """Repro onyx-calm-lumen-G3AW, zweiter Weg: echter barge_in (Nutzerwörter) beendet die say,
    der Rest kommt auf die Merkliste. Bisher erbte er das Alter ab erstem Einreihen und lief
    kurz danach als VERALTET ab (operator.revise stale). Jetzt zählt das Alter ab dem Abbruch."""
    from types import SimpleNamespace

    from agent.tests.test_status_takt import _pkt as _tpkt

    monkeypatch.delenv("VOICEHOOK_SAY_STALE_S", raising=False)        # Default 60 s
    monkeypatch.delenv("VOICEHOOK_SAY_STALE_MAX_S", raising=False)    # Default 180 s
    _agent, session, h, clock = await _setup(mode=None)
    await h.on_say(_tpkt({"text": FIRST, "seq": 1}))
    assert session.said[-1] == FIRST
    clock.t += 50                                    # lange say, Mensch hört zu
    h.on_user_transcript(SimpleNamespace(transcript="Moment warte mal kurz", is_final=True,
                                         speaker_id=None))
    session.handles[-1].finish("Der Fix ist gebaut und getestet.", interrupted=True)
    await asyncio.sleep(0)
    clock.t += 20                                    # 70 s seit erstem Einreihen
    h.status_takt_tick()
    await asyncio.sleep(0)
    assert "Der Pull Request" in session.said[-1] and "Themenbezug" in session.said[-1]
    assert not any(d.get("stale") for d, _to in _pub(h_room(h), TOPIC_REVISE))


def h_room(h):  # noqa: ANN001, ANN201
    for cell in h.takt_publish.__closure__ or ():
        if isinstance(cell.cell_contents, MagicMock):
            return cell.cell_contents
    raise AssertionError("room")


# ── Bridge: Event an MCP/CLI-Agenten ─────────────────────────────────────────────────
def test_revise_event_carries_stale_fields() -> None:
    ev = revise_event({"unspoken": ["a"], "new": "", "reason": "stale", "text": "t", "stale": True,
                       "items": [{"seq": 3, "text": "a"}], "age_s": 61.0})
    assert ev["type"] == "revise" and ev["stale"] is True
    assert ev["items"] == [{"seq": 3, "text": "a"}] and ev["age_s"] == 61.0


# ── Takt-Fallback: kein frischer Stand älter als die Schwelle ────────────────────────
def test_fresh_update_max_age() -> None:
    from agent.statustakt import StatusTakt

    t = [1000.0]
    tk = StatusTakt(lambda: t[0])
    tk.on_activity(["Build läuft durch"], op=CL)
    t[0] += 90
    assert tk.fresh_update(CL, name="Claude", max_age=60, consume=False) is None
    assert tk.fresh_update(CL, name="Claude", consume=False) is not None   # ohne Grenze wie bisher
