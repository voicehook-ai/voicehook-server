"""Delta 2, Block 2: operator.visual (Form/Emotion eines Agenten auf der Seite, ohne Sprache)."""

from __future__ import annotations

import inspect

from agent import visual
from agent.delta2 import worker
from agent.delta2.state import CallState


def _lim(t):  # noqa: ANN001, ANN202
    return visual.ShapeLimiter(clock=lambda: t[0])


def _turn(kind):  # noqa: ANN001, ANN202
    return f"{kind}-1"


SHAPE = visual.normalize_shape("heart") and "heart" or next(iter(visual.SHAPES))
EMO = "happy" if visual.normalize_emotion("happy") else next(iter(visual.EMOTIONS))


def test_form_und_emotion_als_vh_visual_vertrag_v1():
    st, t = CallState(), [0.0]
    vis = worker.visual_packet(st, "claude-1", {"shape": SHAPE, "emotion": EMO}, _lim(t), _turn)
    assert vis == {"v": visual.VISUAL_VERSION, "turn": "o-1", "speaker": "claude-1",
                   "emotion": visual.normalize_emotion(EMO), "shape": visual.normalize_shape(SHAPE)}


def test_zweite_form_innerhalb_2s_verworfen_und_gezaehlt_emotion_bleibt():
    st, t = CallState(), [0.0]
    lim = _lim(t)
    assert worker.visual_packet(st, "claude-1", {"shape": SHAPE}, lim, _turn) is not None
    t[0] = 1.0
    assert worker.visual_packet(st, "claude-1", {"shape": SHAPE}, lim, _turn) is None
    assert st.dropped["operator.visual:rate"] == 1 and st.dropped["operator.visual:leer"] == 1
    vis = worker.visual_packet(st, "claude-1", {"shape": SHAPE, "emotion": EMO}, lim, _turn)
    assert vis is not None and vis["shape"] is None          # Emotion kommt durch, Form nicht
    assert worker.visual_packet(st, "claude-2", {"shape": SHAPE}, lim, _turn) is not None   # je Agent
    t[0] = 2.5
    assert worker.visual_packet(st, "claude-1", {"shape": SHAPE}, lim, _turn) is not None


def test_ungueltig_gezaehlt_nie_still():
    st, t = CallState(), [0.0]
    assert worker.visual_packet(st, "claude-1", {"shape": "gibtsnicht", "emotion": "<script>"}, _lim(t), _turn) is None
    assert st.dropped["operator.visual:leer"] == 1


def test_worker_verdrahtung_nur_agenten_im_raum():
    src = inspect.getsource(worker.entrypoint)
    assert "operator.visual" in worker.KNOWN_TOPICS
    assert src.index("sender not in st.agents") < src.index('topic == "operator.visual"')
    assert "publish(TOPIC_VISUAL, vis)" in src
