"""Delta 2, Block 2: Fragen-Check für Agenten (question_check.py, vh.question_check), wie im alten Worker."""

from __future__ import annotations

import inspect
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

from agent import question_check as qc
from agent.delta2 import board as board_mod

from .test_delta2_board import HUMAN, OP, _board, _Room


def _pkt(room, who, topic, body):  # noqa: ANN001, ANN202
    return SimpleNamespace(topic=topic, participant=room.remote_participants[who], data=json.dumps(body).encode())


def test_agenten_board_und_feed_und_bestaetigung_gehen_an_den_fragen_check():
    room = _Room()
    b = _board(room)
    b.qnet = MagicMock()
    for topic, body in (("operator.status", {"doing": "Soll ich deployen?"}),
                        ("operator.activity", {"lines": ["wartet auf deine Freigabe"]}),
                        (qc.TOPIC_CHECK, {"id": "q1", "no_question": True})):
        b.on_packet(_pkt(room, OP, topic, body))
    seen = [(c.args[0], c.args[1]) for c in b.qnet.on_packet.call_args_list]
    assert seen == [("operator.status", OP), ("operator.activity", OP), (qc.TOPIC_CHECK, OP)]


def test_menschen_pakete_nie_an_den_fragen_check():
    room = _Room()
    b = _board(room)
    b.qnet = MagicMock()
    b.on_packet(_pkt(room, HUMAN, "operator.status", {"doing": "Soll ich deployen?"}))
    b.qnet.on_packet.assert_not_called()


def test_fehler_im_fragen_check_stoert_den_paketweg_nie():
    room = _Room()
    b = _board(room)
    b.qnet = MagicMock()
    b.qnet.on_packet.side_effect = RuntimeError("x")
    b.on_packet(_pkt(room, OP, "operator.status", {"doing": "Soll ich deployen?"}))   # wirft nicht
    assert b.qnet.on_packet.called


def test_aus_ohne_netz():
    room = _Room()
    b = _board(room)
    assert b.qnet is None
    b.on_packet(_pkt(room, OP, "operator.status", {"doing": "Soll ich deployen?"}))


def test_worker_baut_das_netz_wie_der_alte_worker_und_tickt():
    from agent.delta2 import worker

    src = inspect.getsource(worker.entrypoint)
    assert "board.qnet = _build_qnet(room, dec_hub, session, False)" in src
    assert src.index("session = AgentSession(") < src.index("_build_qnet(room")
    assert "board.qnet.tick()" in src
    assert "self.qnet = None" in inspect.getsource(board_mod.Board.__init__)
