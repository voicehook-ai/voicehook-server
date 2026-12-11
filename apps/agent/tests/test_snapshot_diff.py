"""Board-Diff statt Voll-Schnappschuss am Prompt-Ende (Kosten-Hebel 2, Produktentscheidung 22.10.2026).

Befund (Call orbit-prime-brisk-57DM): nur 45 % der Input-Tokens kamen aus Geminis implizitem
Cache. Der Schnappschuss (Board, Protokoll, Helfer, Entscheidungen) stand in JEDEM Aufruf hinten
(tail_layout) und war damit nie Teil des gecachten Präfixes; zugleich war er bis zu 5 Minuten
eingefroren, Delta sah neue Board-Stände erst danach.

Neu (VOICEHOOK_DELTA_SNAPSHOT_DIFF, Default an):
  1. Der Schnappschuss wird an der Stelle im Verlauf festgenagelt, an der er gezogen wurde
     (Block vh-snap hinter dem Anker-Eintrag). Er steht damit in jedem folgenden Aufruf
     wortgleich an derselben Stelle: Teil des festen Präfixes.
  2. Hinten (vh-tail) stehen nur die Änderungen seit dem Schnappschuss, immer gegen den
     AKTUELLEN Stand gerechnet. Schnappschuss + Änderungen = vollständiger aktueller Stand.
  3. Neu festgenagelt wird, wenn er älter als snapshot_max_age_s() ist, der Anker aus dem
     Verlauf fällt (Zusammenfassung), leer/nicht leer wechselt oder die Änderungen zu groß werden.

Delta verliert Wissen: nein. Er kennt den aktuellen Stand sofort (vorher bis zu 5 Minuten alt).
Positivkontrolle: VOICEHOOK_DELTA_SNAPSHOT_DIFF=0 schaltet auf das alte Verhalten zurück.
"""

from __future__ import annotations

import asyncio
import json
import re
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from livekit.agents import Agent, llm
from livekit.agents.llm._provider_format.google import to_chat_ctx

from agent import decisions as dm
from agent import lang as call_lang
from agent import promptleak
from agent.core import compose, core_normal
from agent.relay import (
    DEFAULT_PERSONA,
    DYNAMIC_MARK,
    SNAP_ID,
    SNAPSHOT_BASE_HEAD,
    SNAPSHOT_BASE_HEAD_EN,
    SNAPSHOT_DIFF_HEAD,
    SNAPSHOT_DIFF_HEAD_EN,
    TAIL_ID,
    RelayAgent,
    build_relay_handlers,
    snapshot_diff,
    snapshot_diff_on,
    snapshot_segments,
)

T0 = datetime(2026, 10, 22, 12, 0, tzinfo=UTC)   # 14:00 Uhr Berlin


@pytest.fixture(autouse=True)
def _de(monkeypatch):  # noqa: ANN001
    monkeypatch.setattr(call_lang, "_current", "de")
    monkeypatch.delenv("VOICEHOOK_DELTA_CONTEXT_TOKENS", raising=False)
    monkeypatch.delenv("VOICEHOOK_DELTA_SNAPSHOT_S", raising=False)
    monkeypatch.delenv("VOICEHOOK_DELTA_SNAPSHOT_DIFF", raising=False)


def _instr(status: str) -> str:
    return compose(core_normal("Claude"), "ROLLE", f"VORN\n\n{DYNAMIC_MARK} {status}")


def _spy(monkeypatch) -> list[list]:  # noqa: ANN001
    seen: list[list] = []

    async def fake_llm_node(_agent, c, _tools, _ms):
        seen.append(list(c.items))
        yield "ok"

    monkeypatch.setattr(Agent.default, "llm_node", fake_llm_node)
    return seen


class Call:
    """Ein simulierter Call: EIN Chat-Kontext über alle Turns (wie agent.chat_ctx live)."""

    def __init__(self, monkeypatch, status: str) -> None:  # noqa: ANN001
        self.seen = _spy(monkeypatch)
        self.t = {"now": T0}
        self.agent = RelayAgent(instructions="x", speakers=None, now=lambda: self.t["now"])
        self.ctx = llm.ChatContext.empty()
        self.ctx.add_message(role="system", content=_instr(status))
        self.n = 0

    def status(self, status: str) -> None:
        self.ctx.items[0] = self.ctx.items[0].model_copy(update={"content": [_instr(status)]})

    async def turn(self, user: str | None = None, *, minutes: float = 0.5) -> list:
        self.t["now"] += timedelta(minutes=minutes)
        self.ctx.add_message(role="user", content=user or f"Frage {self.n} " + "wort " * 30)
        [c async for c in self.agent.llm_node(self.ctx, [], None)]
        self.ctx.add_message(role="assistant", content=f"Antwort {self.n} " + "satz " * 30)
        self.n += 1
        return self.seen[-1]


def _text(items: list, id_: str) -> str:
    return next((i.text_content for i in items if i.id == id_), "")


def _request(items: list) -> str:
    """So, wie das google-Plugin den Aufruf an Gemini baut (system_instruction + turns)."""
    turns, extra = to_chat_ctx(llm.ChatContext(items), inject_dummy_user_message=False)
    return json.dumps(extra.system_messages, ensure_ascii=False) + json.dumps(turns, ensure_ascii=False)


def _prefix(a: str, b: str) -> int:
    n = min(len(a), len(b))
    k = 0
    while k < n and a[k] == b[k]:
        k += 1
    return k


# ----- 1. Festgenagelt + Diff hinten --------------------------------------------------------- #
@pytest.mark.asyncio
async def test_snapshot_pinned_in_history_and_change_as_diff_at_tail(monkeypatch):
    call = Call(monkeypatch, "Claude macht gerade: baut Ring-Fix. Offen: Release vorbereiten.")
    a = await call.turn()
    assert "baut Ring-Fix" in _text(a, SNAP_ID) and "Stand 14:00 Uhr" in _text(a, SNAP_ID)
    assert "baut Ring-Fix" not in _text(a, TAIL_ID)
    assert "unverändert" in _text(a, TAIL_ID)
    await call.turn()
    call.status("Claude macht gerade: testet Ring-Fix. Offen: Release vorbereiten.")
    b = await call.turn()
    # Schnappschuss wortgleich an derselben Stelle (hinter demselben Eintrag)
    assert _text(b, SNAP_ID) == _text(a, SNAP_ID)
    ia, ib = [i.id for i in a].index(SNAP_ID), [i.id for i in b].index(SNAP_ID)
    assert ia == ib and a[ia - 1].id == b[ib - 1].id
    tail = _text(b, TAIL_ID)
    assert "testet Ring-Fix" in tail and "Änderungen seit dem Schnappschuss von 14:00 Uhr" in tail
    assert "Release vorbereiten" not in tail          # Unverändertes nicht noch einmal
    assert [i.id for i in b].index(TAIL_ID) == len(b) - 2 and b[-1].role == "user"
    assert DYNAMIC_MARK not in _text(b, TAIL_ID) + _text(b, SNAP_ID) + b[0].text_content


@pytest.mark.asyncio
async def test_positive_control_old_layout_froze_board_for_5_minutes(monkeypatch):
    """Positivkontrolle: mit dem Schalter aus (altes Verhalten) sah Delta die Änderung nicht."""
    monkeypatch.setenv("VOICEHOOK_DELTA_SNAPSHOT_DIFF", "0")
    assert not snapshot_diff_on()
    call = Call(monkeypatch, "Claude macht gerade: baut Ring-Fix.")
    await call.turn()
    call.status("Claude macht gerade: testet Ring-Fix.")
    b = await call.turn()
    assert _text(b, SNAP_ID) == ""
    assert "baut Ring-Fix" in _text(b, TAIL_ID) and "testet Ring-Fix" not in _text(b, TAIL_ID)


# ----- 2. Vollständigkeit: Schnappschuss + Diff = aktueller Stand ---------------------------- #
def _apply(base: str, diff: str, cur: str) -> None:
    """Jeder aktuelle Satz steht im Schnappschuss oder im Diff; jeder weggefallene oder
    ersetzte Satz des Schnappschusses ist im Diff benannt."""
    b, c = snapshot_segments(base), snapshot_segments(cur)
    for s in c:
        assert s in b or s in diff, s
    for s in b:
        if s not in c:
            ref = " ".join(s.split()[:6])
            assert ref in diff, s


@pytest.mark.parametrize("cur", [
    "A eins. B zwei! C drei? D vier.",                 # unverändert
    "A eins. B zwei! C drei? D vier. E fünf.",         # neu
    "A eins. C drei? D vier.",                         # entfällt
    "A eins. B zwei geändert! C drei? D vier.",        # ersetzt
    "X ganz anders. Y auch.",                          # alles neu
    "D vier. C drei? B zwei! A eins.",                 # umsortiert
])
def test_diff_complete(cur):
    base = "A eins. B zwei! C drei? D vier."
    d = snapshot_diff(base, cur)
    _apply(base, d, cur)
    assert (d == "") == (cur == base)


def test_diff_names_old_sentence_short_not_in_full():
    old = "Helfer Lumen (zuletzt aktualisiert vor 3 Minuten): baut den großen Umbau der Abrechnung mit vielen Details."
    new = old.replace("vor 3 Minuten", "vor 4 Minuten")
    d = snapshot_diff(f"Kopf. {old}", f"Kopf. {new}")
    assert "Helfer Lumen (zuletzt aktualisiert vor 4 Minuten):" in d and old not in d   # neu ganz, alt nur Verweis
    assert "baut den großen Umbau" not in d          # unveränderter Satzteil nicht noch einmal
    assert "Helfer Lumen (zuletzt aktualisiert vor 3" in d


# ----- 3. Neu festnageln ------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_repin_after_max_age(monkeypatch):
    call = Call(monkeypatch, "Claude macht gerade: alt.")
    a = await call.turn()
    call.status("Claude macht gerade: neu.")
    b = await call.turn(minutes=4.9)
    assert _text(b, SNAP_ID) == _text(a, SNAP_ID) and "neu." in _text(b, TAIL_ID)
    c = await call.turn(minutes=0.2)                    # 5,1 Minuten: neu gezogen
    assert "neu." in _text(c, SNAP_ID) and "alt." not in _text(c, SNAP_ID)
    assert "Stand 14:05 Uhr" in _text(c, SNAP_ID) and "unverändert" in _text(c, TAIL_ID)


@pytest.mark.asyncio
async def test_repin_when_diff_too_big(monkeypatch):
    base = " ".join(f"Satz {k} steht da " + "und ist lang " * 20 + "." for k in range(10))
    call = Call(monkeypatch, base)
    a = await call.turn()
    call.status(" ".join(f"Neuer Satz {k} ist anders " + "und ist lang " * 20 + "." for k in range(10)))
    b = await call.turn()
    assert _text(b, SNAP_ID) != _text(a, SNAP_ID) and "Neuer Satz 3" in _text(b, SNAP_ID)


@pytest.mark.asyncio
async def test_repin_when_anchor_left_history(monkeypatch):
    call = Call(monkeypatch, "Claude macht gerade: alt.")
    await call.turn()
    assert call.agent.snapshot_anchor is None          # noch kein Verlauf: direkt hinter dem Kern
    await call.turn(minutes=6)                          # neu gezogen, jetzt mit Verlauf davor
    anchor = call.agent.snapshot_anchor
    assert anchor is not None
    call.ctx.items[:] = [i for i in call.ctx.items if i.id != anchor]   # z. B. zusammengefasst
    call.status("Claude macht gerade: neu.")
    c = await call.turn()
    assert "neu." in _text(c, SNAP_ID) and call.agent.snapshot_anchor != anchor


@pytest.mark.asyncio
async def test_empty_status_no_block(monkeypatch):
    call = Call(monkeypatch, "Claude macht gerade: läuft.")
    call.status("")
    call.ctx.items[0] = call.ctx.items[0].model_copy(
        update={"content": [compose(core_normal("Claude"), "ROLLE")]})
    a = await call.turn()
    assert _text(a, SNAP_ID) == "" and "Uhr" in _text(a, TAIL_ID)
    call.status("Claude macht gerade: erster Stand.")
    b = await call.turn()
    assert "erster Stand" in _text(b, SNAP_ID)


@pytest.mark.asyncio
async def test_english_heads(monkeypatch):
    monkeypatch.setattr(call_lang, "_current", "en")
    call = Call(monkeypatch, "Claude is doing: old.")
    a = await call.turn()
    call.status("Claude is doing: new.")
    b = await call.turn()
    assert "as of 14:00" in _text(a, SNAP_ID)
    assert "Changes since the snapshot of 14:00" in _text(b, TAIL_ID) and "new." in _text(b, TAIL_ID)


def test_diff_env(monkeypatch):
    assert snapshot_diff_on()
    for off in ("0", "false", "aus", "off"):
        monkeypatch.setenv("VOICEHOOK_DELTA_SNAPSHOT_DIFF", off)
        assert not snapshot_diff_on()


def test_heads_in_prompt_leak_corpus_and_no_dashes():
    corpus = " ".join(promptleak.prompt_corpus())
    assert "Änderungen seit dem Schnappschuss" in corpus and "Changes since the snapshot" in corpus
    assert "Schnappschuss von Board, Protokoll" in corpus
    for t in (SNAPSHOT_BASE_HEAD, SNAPSHOT_BASE_HEAD_EN, SNAPSHOT_DIFF_HEAD, SNAPSHOT_DIFF_HEAD_EN):
        assert not re.search("[–—]", t)


# ----- Ende zu Ende über die Handler: Board und Entscheidung sofort sichtbar ------------------ #
def _pkt(payload, ident="claude-1"):  # noqa: ANN001, ANN202
    return SimpleNamespace(data=json.dumps(payload).encode(),
                           participant=SimpleNamespace(identity=ident, attributes={}))


async def _settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_handlers_board_and_decision_changes_reach_delta_at_once(monkeypatch):
    seen = _spy(monkeypatch)
    session = MagicMock()
    session.agent_state, session.user_state = "listening", "listening"
    t = {"now": T0}
    agent = RelayAgent(instructions=DEFAULT_PERSONA, speakers=None, now=lambda: t["now"])
    agent.update_instructions = AsyncMock()
    h = build_relay_handlers(session, agent, clock=lambda: 1000.0, status_interval_s=0.0,
                             activity_interval=0.0)
    board = dm.Board()
    h.set_decision_board(lambda: board.ordered())
    await h.on_agent_presence(True, "Claude")
    await h.on_status(_pkt({"doing": "baut den Ring-Fix", "open": ["Release vorbereiten"]}))
    await _settle()
    ctx = llm.ChatContext.empty()

    async def turn(minutes: float) -> list:
        t["now"] += timedelta(minutes=minutes)
        instr = agent.update_instructions.await_args.args[0]
        items = [i for i in ctx.items if i.role != "system"]
        ctx.items[:] = [llm.ChatMessage(id="instr", role="system", content=[instr]), *items]
        ctx.add_message(role="user", content="Was ist der Stand?")
        [c async for c in agent.llm_node(ctx, [], None)]
        ctx.add_message(role="assistant", content="ok")
        return seen[-1]

    a = await turn(0)
    assert "baut den Ring-Fix" in _text(a, SNAP_ID) and "Release vorbereiten" in _text(a, SNAP_ID)
    assert "baut den Ring-Fix" not in a[0].text_content
    board.apply("claude-1", "Claude", {"question": "Soll ich heute deployen?"})
    await h.decisions_changed()
    await _settle()
    b = await turn(1)
    assert "Soll ich heute deployen?" in _text(b, TAIL_ID) and _text(b, SNAP_ID) == _text(a, SNAP_ID)
    await h.on_status(_pkt({"doing": "testet den Ring-Fix"}))
    await _settle()
    c = await turn(1)
    # neu gegenüber dem alten Verhalten: reine Board-Änderung sofort, nicht erst nach 5 Minuten
    assert "testet den Ring-Fix" in _text(c, TAIL_ID) and _text(c, SNAP_ID) == _text(a, SNAP_ID)


# ----- 4. Messung: Präfix-Stabilität im simulierten Call ----------------------------------- #
# Größen wie im Call orbit-prime-brisk-57DM (Ø Kontext ~11.000 Tokens, Schnappschuss ~16.000
# Zeichen: Helfer-Budget 5.000, Hintergrund 4.000, Entscheidungen 4.000, Board und Protokoll).
def _status(step: int) -> str:
    """Schnappschuss: Board, Protokoll, 6 Helfer mit Alter, 4 Entscheidungen mit Hintergrund.
    Alle 3 Turns ändert sich etwas (doing, neue Protokollzeile, Helfer-Alter, ein Helfer-doing)."""
    doing = f"baut Schritt {step // 3} am Abrechnungsmodul"
    log = "; ".join(f"Zeile {k} des Protokolls: Tests für Modul {k} grün, Review angefragt"
                    for k in range(max(0, step // 3 - 10), step // 3 + 1))
    helpers = " ".join(
        f"Helfer H{h} (zuletzt aktualisiert vor {(step // 3 + h) % 7} Minuten): macht gerade "
        f"Aufgabe {h}.{step // (6 + h)} im Teilprojekt {h}; offen: " + ", ".join(
            f"Teil {c} von Projekt {h} mit Abstimmung" for c in "ABC") + "; erledigt: "
        + ", ".join(f"Vorarbeit {h}.{k} mit ausführlicher Beschreibung des Ergebnisses" for k in range(8)) + "."
        for h in range(6))
    meta = " ".join(f"Hintergrund zu Eintrag {k}: " + "Erläuterung mit Begründung und Folgen. " * 6
                    for k in range(16))
    decisions = " ".join(f"Entscheidung {k}: Soll ich Variante {k} nehmen? Optionen: ja, nein. Hintergrund: "
                         + "Abwägung zu Kosten und Risiko. " * 20 for k in range(6))
    rules = " Regeltext des Boards, der immer gleich bleibt und lang ist. " * 10
    return (f"Status von Claude: macht gerade: {doing}; offen: Release. {rules} Zuletzt hat Claude: {log}. "
            f"{meta} Stand der Helfer: {helpers} {decisions}")


async def _simulate(monkeypatch, turns: int = 60) -> dict:  # noqa: ANN001
    """60 Nutzer-Turns im Abstand von 40 s (Ø 0,7 Delta-Aufrufe je Minute wie im Call),
    davor 20 Wechsel Verlauf. Präfix = gleicher Anfang wie der vorige Aufruf (impliziter Cache)."""
    call = Call(monkeypatch, _status(0))
    for k in range(20):
        call.ctx.add_message(role="user", content=f"Vorher {k} " + "wort " * 25)
        call.ctx.add_message(role="assistant", content=f"Vorher-Antwort {k} " + "satz " * 50)
    prev, hits, total = None, 0, 0
    for step in range(turns):
        if step % 3 == 0:
            call.status(_status(step))
        req = _request(await call.turn(minutes=2 / 3))
        if prev is not None:
            hits += _prefix(prev, req)
            total += len(req)
        prev = req
    return {"anteil": hits / total, "ungecacht": (total - hits) / (turns - 1), "schnitt": total / (turns - 1),
            "aufrufe": len(call.seen)}


@pytest.mark.asyncio
async def test_measure_prefix_share_old_vs_new(monkeypatch, capsys):
    monkeypatch.setenv("VOICEHOOK_DELTA_SNAPSHOT_DIFF", "0")
    old = await _simulate(monkeypatch)
    monkeypatch.setenv("VOICEHOOK_DELTA_SNAPSHOT_DIFF", "1")
    new = await _simulate(monkeypatch)
    with capsys.disabled():
        print(f"\n[messung] präfix-anteil alt={old['anteil']:.1%} neu={new['anteil']:.1%} "
              f"ungecacht/aufruf alt={old['ungecacht']:.0f} neu={new['ungecacht']:.0f} zeichen "
              f"(Ø aufruf alt={old['schnitt']:.0f} neu={new['schnitt']:.0f}) "
              f"aufrufe alt={old['aufrufe']} neu={new['aufrufe']}")
    assert old["aufrufe"] == new["aufrufe"]          # gleiche Zahl Aufrufe, nur billiger
    # Positivkontrolle: das alte Layout verliert in der Sim deutlich (live gemessen 45 %; die Sim
    # kennt keine Zusammenfassungs- und Kopf-Wechsel, liegt deshalb höher)
    assert old["anteil"] < 0.7
    assert new["anteil"] >= 0.80
    assert new["ungecacht"] < 0.4 * old["ungecacht"]
