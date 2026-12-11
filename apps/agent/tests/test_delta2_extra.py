"""Delta 2, Block 2: weitere Menschen im Call (eigene Spracherkennung, Mitschrift, Finals an die Agenten)."""

from __future__ import annotations

import asyncio
import inspect
from types import SimpleNamespace

from agent import extrahumans
from agent.delta2 import extra
from agent.delta2.state import CallState


class _Room:
    def __init__(self) -> None:
        self.remote_participants = {
            "gast-oli": SimpleNamespace(identity="gast-oli", name="Inhaber", kind=0, attributes={"vh.owner": "1"},
                                        track_publications={}),
            "gast-anna": SimpleNamespace(identity="gast-anna", name="Anna", kind=0, attributes={},
                                         track_publications={}),
            "claude-1": SimpleNamespace(identity="claude-1", name="Timo", kind=0,
                                        attributes={"vh.role": "agent", "vh.owner_agent": "1", "vh.name": "Timo"},
                                        track_publications={}),
        }
        self.handlers: dict[str, list] = {}

    def on(self, ev, fn):  # noqa: ANN001, ANN201
        self.handlers.setdefault(ev, []).append(fn)


def _st(room):  # noqa: ANN001, ANN202
    st = CallState()
    for p in room.remote_participants.values():
        st.join(p.identity, p.attributes, is_agent=p.attributes.get("vh.role") == "agent", name=p.name)
    return st


def test_final_wie_nutzer_satz_mit_label_und_besitzer_flag_weckt_beim_namen():
    room = _Room()
    seg = extrahumans.Segments(clock=lambda: 100.0)
    inter, only = extra.extra_message(room, _st(room), seg, "gast-anna", "Timo, wie weit", False)
    assert only is True and inter["final"] is False and inter["speaker"] == "Anna" and inter["speaker_owner"] is False
    fin, only = extra.extra_message(room, _st(room), seg, "gast-anna", "Timo, wie weit bist du?", True)
    assert only is False and fin["final"] is True and fin["id"] == inter["id"] and fin["t"] == 100.0
    assert fin["speaker"] == "Anna" and fin["speaker_owner"] is False
    assert fin["addressed_by"] == "name" and fin["addressed_ids"] == ["claude-1"]
    own, _ = extra.extra_message(room, _st(room), seg, "gast-oli", "Weiter so", True)
    assert own["speaker_owner"] is True and own["addressed_ids"] == []


async def test_wire_finals_an_alle_zwischenfassungen_nur_an_menschen():
    room = _Room()
    sent, noted, shut = [], [], []

    async def publish(topic, payload, to=None):  # noqa: ANN001, ANN202
        sent.append((topic, payload, to))
        return True

    session = SimpleNamespace(_room_io=SimpleNamespace(linked_participant=room.remote_participants["gast-oli"]))
    ex = extra.wire_extra_humans(room, session, _st(room), publish=publish,
                                 call_tx=SimpleNamespace(note=noted.append), stt_hook=lambda stt: None,
                                 add_shutdown=shut.append)
    assert {"track_subscribed", "track_unsubscribed", "participant_connected"} <= set(room.handlers)
    assert shut == [ex.aclose] and ex._linked() == "gast-oli"
    ex._on_text("gast-anna", "Timo, wie", False)
    ex._on_text("gast-anna", "Timo, wie weit bist du?", True)
    await asyncio.sleep(0)
    assert sent[0][2] == ["gast-oli", "gast-anna"] and sent[0][1]["final"] is False
    assert sent[1][2] is None and sent[1][1]["final"] is True and len(noted) == 1


async def test_fehler_beim_bauen_stoert_den_strom_nie(monkeypatch):
    room = _Room()
    monkeypatch.setattr(extra, "extra_message", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x")))

    async def publish(*_a, **_k):  # noqa: ANN002, ANN003, ANN202
        raise AssertionError("darf nicht senden")

    ex = extra.wire_extra_humans(room, SimpleNamespace(), _st(room), publish=publish,
                                 call_tx=SimpleNamespace(note=lambda m: None), stt_hook=lambda stt: None)
    ex._on_text("gast-anna", "hallo", True)   # wirft nicht


def test_worker_verdrahtet_nach_follow_input():
    from agent.delta2 import worker

    src = inspect.getsource(worker.entrypoint)
    assert src.index("_follow_input()\n") < src.index("wire_extra_humans(room, session, st")


def test_jede_stt_weiterer_menschen_laeuft_durch_den_kostenhaken(monkeypatch):
    """Review #996: jede STT aus der stt_factory von ExtraHumans geht durch billing.stt_hook."""
    from agent import voice

    built = []
    monkeypatch.setattr(voice, "build_stt", lambda **_k: built.append(object()) or built[-1])
    hooked = []

    async def publish(*_a, **_k):  # noqa: ANN002, ANN003, ANN202
        return True

    room = _Room()
    ex = extra.wire_extra_humans(room, SimpleNamespace(), _st(room), publish=publish,
                                 call_tx=SimpleNamespace(note=lambda m: None), stt_hook=hooked.append)
    a, b = ex._factory(), ex._factory()
    assert hooked == built == [a, b]


def test_stt_weiterer_menschen_bucht_wirklich_vom_guthaben(monkeypatch):
    """Ende zu Ende: STT-Instanz eines weiteren Menschen meldet Metriken -> billing.stt_hook -> Session-Ereignis ->
    Billing.on_metrics -> Guthaben sinkt (echte Billing-DB)."""
    from livekit.agents.metrics import STTMetrics

    from agent import voice
    from agent.billing import db
    from agent.delta2 import billing as bl

    from .billing_helpers import paid_account
    from .test_delta2_billing import _ctx, _Pub

    acc = paid_account(1000)[0]
    db.bind_room("d2-r1", acc, "normal")
    b = bl.Billing(_ctx(), publish=_Pub())
    assert b.admit() is None
    listeners: dict = {}

    class _Session:
        def on(self, ev, fn):  # noqa: ANN001, ANN201
            listeners[ev] = fn

        def emit(self, ev, payload):  # noqa: ANN001, ANN201
            listeners[ev](payload)

    session = _Session()
    session.on("metrics_collected", b.on_metrics)
    b.session = session

    class _Stt:
        def __init__(self) -> None:
            self.h: dict = {}

        def on(self, ev, fn):  # noqa: ANN001, ANN201
            self.h[ev] = fn

    monkeypatch.setattr(voice, "build_stt", lambda **_k: _Stt())

    async def publish(*_a, **_k):  # noqa: ANN002, ANN003, ANN202
        return True

    room = _Room()
    ex = extra.wire_extra_humans(room, session, _st(room), publish=publish,
                                 call_tx=SimpleNamespace(note=lambda m: None), stt_hook=b.stt_hook)
    stt = ex._factory()
    before = db.balance_ueur(acc)
    stt.h["metrics_collected"](STTMetrics(label="deepgram", request_id="r", timestamp=0.0, duration=0.0,
                                          audio_duration=60.0, streamed=True))
    assert db.balance_ueur(acc) < before


def test_worker_gibt_den_kostenhaken_mit():
    from agent.delta2 import worker

    src = inspect.getsource(worker.entrypoint)
    assert "stt_hook=billing.stt_hook" in src


def test_ohne_kostenhaken_keine_transkription_des_weiteren_menschen(monkeypatch):
    """fail-closed bis in ExtraHumans: wirft der Haken, startet für den Menschen kein Strom (nicht transkribiert)."""
    from agent import voice

    streams = []
    monkeypatch.setattr(voice, "build_stt", lambda **_k: SimpleNamespace(stream=lambda: streams.append(1)))

    def hook(_stt):  # noqa: ANN001, ANN202
        raise RuntimeError("extra-stt ohne kostenmessung")

    async def publish(*_a, **_k):  # noqa: ANN002, ANN003, ANN202
        return True

    async def run() -> None:
        room = _Room()
        ex = extra.wire_extra_humans(room, SimpleNamespace(), _st(room), publish=publish,
                                     call_tx=SimpleNamespace(note=lambda m: None), stt_hook=hook)
        await ex._run("gast-anna", object())          # wie ExtraHumans.sync es startet
        assert streams == [] and ex._stt is None      # nie eine STT ohne Kostenmessung benutzt

    asyncio.run(run())
