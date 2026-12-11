"""Status-Takt im EN- und Mehr-Agenten-Call (FHQL 10.10.2026) und Agenten beim Label.

Befund FHQL (Worker-Log, nur Metadaten): 13 Ansagen begonnen, 4 davon im selben Moment per
barge_in abgebrochen, bevor ein Ton kam (agent_state thinking, Nutzer-VAD sprang an), und
nie wiederholt; bei "alle 5 Min" war jede Info am Takt älter als 60 s ("veraltet"); mit zwei
Agenten überschrieb das Board von A das von B, genannt wurde immer der zuletzt beigetretene
Agent bzw. "your agent". Regeln (Produktentscheidung 10.10.): Delta nennt Agenten immer beim Label.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from agent import lang as call_lang
from agent.activity import activity_block
from agent.alive import unreachable_sentence
from agent.board import board_block, status_sentence
from agent.core import core_normal, persona_block
from agent.guide import wait_lines
from agent.relay import RelayAgent, agent_role, board_stale_note, build_relay_handlers
from agent.stalestand import stale_sentence
from agent.statustakt import TAKT_MARK, say_instruction
from agent.tests.test_status_takt import Clock, TaktSession, _poll, _takt

GENERIC = ("your agent", "your ai", "dein agent", "deinen agenten", "deinem agenten", "deine ki")
A, B = "dev2-bridge-0ad4", "promo-cli-77aa"
BOARD = {"doing": "baut den Login-Fix", "open": ["Tests"], "done": ["Review"], "faq": []}

@pytest.fixture(autouse=True)
def _takt_frage_alt(monkeypatch):
    """Alte Takt-Frage (Default aus + einmalige Frage) bleibt per Env schaltbar und getestet;
    der neue Default (1 Min, keine Frage) steht in test_takt_minute_default.py."""
    monkeypatch.setenv("VOICEHOOK_STATUS_TAKT_ASK", "1")



def _generic(text: str) -> list[str]:
    t = text.lower()
    return [g for g in GENERIC if g in t]


# ── 1. Templates: mit Label nie generisch, DE und EN ─────────────────────────────────
@pytest.mark.parametrize("en", [False, True])
def test_templates_name_the_label_never_generic(monkeypatch, en: bool) -> None:  # noqa: ANN001
    monkeypatch.setattr(call_lang, "is_en", lambda: en)
    label = "dev2"
    texts = [
        say_instruction("doing", "baut den Login-Fix", label),
        say_instruction("activity", "Running tests", label),
        *wait_lines(label), unreachable_sentence(label), stale_sentence(label, 3),
        status_sentence(BOARD, label) or "", board_block(BOARD, label),
        activity_block(["17:00:00 Bash: Running tests"], label), agent_role(label),
        core_normal(label, "Inhaber"), persona_block("Wissen über das Projekt.", label),
        board_stale_note(label, 3),
    ]
    for t in texts:
        assert not _generic(t), (t[:200], _generic(t))
    assert label in say_instruction("doing", "x", label)


# ── 2. Logik: je Operator eigener Stand, Label an der Info ──────────────────────────
def test_two_operators_keep_their_own_board_and_label() -> None:
    t, c = _takt("ereignis")
    t.on_board({"doing": "baut den Login-Fix", "done": []}, op=A, who="dev2")
    a = t.poll(pause=True, name="Promo-Agent")
    assert a.kind == "update" and "dev2" in a.text and "Promo-Agent" not in a.text
    c.t += 61
    t.on_board({"doing": "wartet auf Freigabe", "done": []}, op=B, who="Promo-Agent")
    c.t += 1
    b = t.poll(pause=True, name="dev2")
    assert b.kind == "update" and "Promo-Agent" in b.text and "wartet auf Freigabe" in b.text
    # B schickt dasselbe Board erneut: kein neues Ereignis, A bleibt unberührt
    t.on_board({"doing": "wartet auf Freigabe", "done": []}, op=B, who="Promo-Agent")
    assert t.event is None and t._doing[A].text == "baut den Login-Fix"


def test_operator_leaves_info_forgotten() -> None:
    t, c = _takt("minute")
    t.on_board({"doing": "baut A", "done": []}, op=A, who="dev2")
    t.forget(A)
    c.t += 60
    assert _poll(t) is None


def test_abort_before_audio_requeued_once() -> None:
    t, c = _takt("ereignis")
    t.on_board({"doing": "baut den Login-Fix", "done": []}, op=A, who="dev2")
    assert _poll(t) == ("update", ("doing", "baut den Login-Fix"))
    assert t.aborted_before_audio() is True        # Barge-in, bevor ein Ton kam
    c.t += 3
    assert _poll(t) == ("update", ("doing", "baut den Login-Fix"))
    assert t.aborted_before_audio() is False       # nur einmal je Info
    c.t += 3
    assert _poll(t) is None


# ── 3. Relay: zwei Agenten, EN, Label je Ansage, Instructions mit beiden ─────────────
async def _two_agents(en: bool, monkeypatch):  # noqa: ANN001, ANN202
    monkeypatch.setattr(call_lang, "_current", "en" if en else "de")
    room = MagicMock()
    room.local_participant.publish_data = AsyncMock()
    room.remote_participants = {
        A: SimpleNamespace(identity=A, name="", attributes={"vh.role": "agent", "vh.name": "dev2"}),
        B: SimpleNamespace(identity=B, name="", attributes={"vh.role": "agent", "vh.name": "Promo-Agent"}),
        "user-x": SimpleNamespace(identity="user-x", name="Inhaber", attributes={}),
    }
    agent = RelayAgent(instructions="x", speakers=None)
    agent.update_instructions = AsyncMock()
    clock = Clock()
    session = TaktSession()
    session.agent_state = "listening"
    h = build_relay_handlers(session, agent, room=room, say_quiet=0.01, hold_s=30, clock=clock,
                             status_interval_s=0.0)
    await h.on_agent_presence(True, "Promo-Agent", operators=[A, B])
    h.status_takt_tick()
    return agent, session, h, clock


def _pkt(who: str, payload: dict):  # noqa: ANN202
    return SimpleNamespace(data=json.dumps(payload).encode(), participant=SimpleNamespace(identity=who))


def _instr(agent) -> str:  # noqa: ANN001
    return agent.update_instructions.await_args_list[-1].args[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("en", [False, True])
async def test_relay_two_agents_labels_in_takt_and_instructions(monkeypatch, en: bool) -> None:  # noqa: ANN001
    agent, session, h, clock = await _two_agents(en, monkeypatch)
    await h.on_takt(SimpleNamespace(data=b'{"stage": "live"}', participant=SimpleNamespace(identity="user-x")))
    await h.on_status(_pkt(A, {"doing": "builds the login fix", "open": [], "done": []}))
    clock.t += 3
    await h.on_status(_pkt(B, {"doing": "waits for approval", "open": [], "done": []}))
    ins = _instr(agent)
    assert "dev2" in ins and "Promo-Agent" in ins and "builds the login fix" in ins and "waits for approval" in ins
    status = ins[ins.index("builds the login fix") - 300:]
    assert not _generic(status), _generic(status)
    for name, doing in (("dev2", "builds the login fix"), ("Promo-Agent", "waits for approval")):
        seg = ins[ins.index(doing) - 300: ins.index(doing)]
        assert name in seg, (name, seg)
    # Takt: Ansage über die neueste Info, mit dem Label ihres Absenders
    clock.t += 3
    h.status_takt_tick()
    upd = [r.instructions for r in session.replies if (r.instructions or "").startswith("[Status-Takt")]
    # beide frisch und neu: eine Ansage mit zwei Punkten, jeder mit seinem Label (Produktentscheidung 10.10.)
    last = upd[-1]
    assert last.startswith("[Status-Takt 2]"), last[:40]
    assert last.index("Promo-Agent") < last.index("waits for approval") and last.index("dev2") < last.index("builds the login fix")
    assert last.index("Promo-Agent") < last.index("dev2")   # der neueste Punkt zuerst


@pytest.mark.asyncio
async def test_relay_agent_leaves_board_pruned(monkeypatch) -> None:  # noqa: ANN001
    agent, _s, h, clock = await _two_agents(False, monkeypatch)
    await h.on_status(_pkt(A, {"doing": "baut den Login-Fix", "open": [], "done": []}))
    clock.t += 3
    await h.on_status(_pkt(B, {"doing": "wartet auf Freigabe", "open": [], "done": []}))
    await h.on_agent_presence(True, "Promo-Agent", operators=[B])   # dev2 ist gegangen
    clock.t += 3
    await h.on_status(_pkt(B, {"doing": "wartet weiter", "open": [], "done": []}))
    ins = _instr(agent)
    assert "dev2" not in ins and "baut den Login-Fix" not in ins and "wartet weiter" in ins


@pytest.mark.asyncio
async def test_relay_barge_in_while_thinking_requeues(monkeypatch) -> None:  # noqa: ANN001
    agent, session, h, clock = await _two_agents(False, monkeypatch)
    await h.on_takt(SimpleNamespace(data=b'{"stage": "live"}', participant=SimpleNamespace(identity="user-x")))
    await h.on_status(_pkt(A, {"doing": "baut den Login-Fix", "open": [], "done": []}))
    clock.t += 3
    h.status_takt_tick()
    n = len([r for r in session.replies if (r.instructions or "").startswith(TAKT_MARK)])
    assert n == 1
    session.agent_state = "thinking"                    # Delta denkt noch, kein Ton
    h.on_user_state(SimpleNamespace(old_state="listening", new_state="speaking"))
    h.on_user_state(SimpleNamespace(old_state="speaking", new_state="listening"))
    session.agent_state = "listening"
    clock.t += 8
    h.status_takt_tick()
    upd = [r.instructions for r in session.replies if (r.instructions or "").startswith(TAKT_MARK)]
    assert len(upd) == 2 and "baut den Login-Fix" in upd[-1] and "dev2" in upd[-1]


# ── 4. Takt-Frage nennt alle Agenten (Produktentscheidung 10.10.) ─────────────────────────────────
@pytest.mark.parametrize(("names", "de", "en"), [
    (["dev2"], "was dev2 im Hintergrund macht", "what dev2 is doing"),
    (["dev2", "Promo-Agent"], "was dev2 und Promo-Agent im Hintergrund machen",
     "what dev2 and Promo-Agent are doing"),
    (["dev2", "Promo-Agent", "opencode"], "was dev2, Promo-Agent und opencode im Hintergrund machen",
     "what dev2, Promo-Agent and opencode are doing"),
    (["a1", "a2", "a3", "a4", "a5"], "was deine 5 Agenten im Hintergrund machen", "what your 5 agents are doing"),
])
def test_question_names_all_agents(monkeypatch, names, de: str, en: str) -> None:  # noqa: ANN001
    from agent.statustakt import question

    monkeypatch.setattr(call_lang, "_current", "de")
    assert de in question(names)
    monkeypatch.setattr(call_lang, "_current", "en")
    assert en in question(names)


@pytest.mark.asyncio
async def test_relay_question_names_both_and_no_reask_on_join(monkeypatch) -> None:  # noqa: ANN001
    agent, session, h, clock = await _two_agents(False, monkeypatch)
    clock.t += 10
    h.status_takt_tick()
    asked = [t for t in session.said if t.startswith("Wie oft soll ich dir sagen")]
    assert asked == ["Wie oft soll ich dir sagen, was dev2 und Promo-Agent im Hintergrund machen: alle 15 Sekunden, jede Minute, "
                     "alle fünf Minuten, nur wenn etwas passiert, oder gar nicht?"], session.said
    session.handles[-1].finish()
    await h.on_agent_presence(True, "opencode", operators=[A, B, "oc-1"])   # dritter kommt danach
    clock.t += 120
    h.status_takt_tick()
    assert len([t for t in session.said if t.startswith("Wie oft")]) == 1
