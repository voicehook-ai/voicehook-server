"""Eindeutige Stimme je Agent, im join-Ergebnis gemeldet (Bug Produktentscheidung 23.10.2026).

Zwei Agenten im selben Call hatten dieselbe Stimme (Router + DeepSeek beide --voice Charon).
Die Vergabe (opvoice.OperatorVoices) dedupliziert zwar, aber das join-Ergebnis meldete nie,
welche Stimme der Agent wirklich bekam, so blieb die Kollision unsichtbar. Jetzt gibt der
Server die zugewiesene Stimme zurück (bridge/MCP/CLI), samt Hinweis bei Abweichung vom Wunsch.

- plan_voice: dieselbe deterministische Vergabe wie der Worker, ohne den Call anzufassen.
- assigned_voice: baut das Stimm-Feld fürs join-Ergebnis aus den Operatoren im Raum.
Jeder Test hat eine Positivkontrolle (freier Wunsch bleibt erhalten).
"""

from __future__ import annotations

from types import SimpleNamespace

from agent.bridge_routes import assigned_voice
from agent.opvoice import OperatorVoices, plan_voice, voice_short

DELTA = "de-DE-Chirp3-HD-Charon"      # Deltas Session-Stimme (voice.DEFAULT_TTS_VOICE)
V = "de-DE-Chirp3-HD-{}".format


def _room(*ops: tuple[str, str | None]) -> SimpleNamespace:
    """Raum wie livekit.rtc.Room: Operatoren (vh.role=agent, vh.voice=Wunsch) plus der
    voice-ai-Worker (kind 4), den assigned_voice überspringen muss."""
    parts = {}
    for ident, wish in ops:
        attrs = {"vh.role": "agent"}
        if wish is not None:
            attrs["vh.voice"] = wish
        parts[ident] = SimpleNamespace(identity=ident, kind=0, attributes=attrs)
    parts["voice-ai"] = SimpleNamespace(identity="voice-ai", kind=4, attributes={})
    return SimpleNamespace(remote_participants=parts)


# ── plan_voice: eindeutige Vergabe, Vorhersage deckt sich mit dem Worker ─────────────
def test_second_agent_wishing_charon_gets_a_different_free_voice():
    """Router hat (reassigned) Leda, der zweite Agent wünscht ebenfalls Charon -> NICHT Leda,
    sondern die nächste freie (Zephyr); Charon ist Deltas Stimme, geht an keinen."""
    voice, want, reassigned = plan_voice([("router", "Charon")], "deepseek", "Charon", delta=DELTA)
    assert voice == V("Zephyr")                         # nicht Deltas Charon, nicht Leda
    assert want == V("Charon") and reassigned is True
    # deckt sich mit der echten Worker-Vergabe (OperatorVoices.sync, gleiche Reihenfolge)
    vo = OperatorVoices(warm=False, delta=DELTA, tts_factory=lambda _v: None)
    vo.sync({"router": "Charon", "deepseek": "Charon"})
    assert vo.voice_for("deepseek") == voice
    assert vo.voice_for("router") != vo.voice_for("deepseek")   # nie dieselbe Stimme


def test_first_agent_wishing_delta_voice_is_reassigned():
    """Allein im Raum, Wunsch = Deltas Stimme (Charon): ausgewichen auf Leda, als Abweichung
    gemeldet."""
    voice, want, reassigned = plan_voice([], "router", "Charon", delta=DELTA)
    assert voice == V("Leda") and want == V("Charon") and reassigned is True


def test_positive_control_free_wish_is_kept():
    """Positivkontrolle: ein Agent mit freiem Wunsch behält ihn, keine Abweichung gemeldet."""
    voice, want, reassigned = plan_voice([("router", "Puck")], "deepseek", "Orus", delta=DELTA)
    assert voice == V("Orus") and want == V("Orus") and reassigned is False


def test_no_wish_gets_next_favorite_no_reassign_flag():
    """Ohne Wunsch: nächste freie Favoritenstimme, kein Wunsch -> kein reassigned."""
    voice, want, reassigned = plan_voice([("router", None)], "deepseek", None, delta=DELTA)
    assert voice == V("Zephyr") and want is None and reassigned is False


def test_voice_short_roundtrip():
    assert voice_short(V("Charon")) == "Charon" and voice_short("Leda") == "Leda"
    assert voice_short("bogus") is None and voice_short("") is None


# ── assigned_voice: Stimm-Feld fürs join-Ergebnis ────────────────────────────────────
def test_join_result_reports_reassigned_voice_for_second_charon(monkeypatch):
    """Router steht schon mit Wunsch Charon im Raum; der zweite Agent (DeepSeek) wünscht auch
    Charon -> join-Ergebnis meldet eine andere freie Stimme plus Abweichungshinweis. Der
    voice-ai-Worker (kind 4) wird übersprungen."""
    monkeypatch.delenv("VOICEHOOK_TTS_VOICE", raising=False)   # Delta = Charon
    room = _room(("router", "Charon"))
    out = assigned_voice(room, "deepseek", "Charon", solo=False)
    assert out == {"voice": "Zephyr", "voice_wish": "Charon", "voice_reassigned": True}


def test_join_result_free_wish_only_voice_field(monkeypatch):
    """Positivkontrolle: freier Wunsch -> nur voice, kein Abweichungshinweis."""
    monkeypatch.delenv("VOICEHOOK_TTS_VOICE", raising=False)
    room = _room(("router", "Leda"))
    out = assigned_voice(room, "deepseek", "Puck", solo=False)
    assert out == {"voice": "Puck"}
    assert "voice_reassigned" not in out and "voice_wish" not in out


def test_join_result_no_wish_reports_assigned_voice(monkeypatch):
    """Ohne Wunsch meldet das Ergebnis trotzdem die zugewiesene Stimme (erster Agent: Leda)."""
    monkeypatch.delenv("VOICEHOOK_TTS_VOICE", raising=False)
    out = assigned_voice(_room(), "router", None, solo=False)
    assert out == {"voice": "Leda"}
