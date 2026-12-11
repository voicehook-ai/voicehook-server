"""D1 (Abnahme 09.12. gegen 70833774, Quittung ab Satzende 4,65 s bei Grenze 4,2 s).

Befund: Jeder Commit wartete bis zu VOICEHOOK_V5_COMMIT_TIMEOUT_S (0,6 s) auf ein weiteres Final, obwohl das letzte
Final schon da war und kein Interim offen stand (Worker-Log Turn 2: update 16:20:59,049 -> Kontext 16:20:59,720;
über alle Abnahme-Turns 08./09.12.: update->Kontext 0,60 bis 0,70 s). livekit wartet so, weil das letzte Final älter
als 0,5 s ist (Stille 1,2 s). Jetzt: Steht beim Commit kein Interim offen, ist das Gesagte vollständig, nur kurz
nachwarten. Steht ein Interim offen, bleibt es bei 0,6 s (Review PR 818: spätes Final darf nichts abschneiden).
"""

from __future__ import annotations

import pathlib


def test_ohne_offenes_interim_kurz_nachwarten(monkeypatch):
    from agent import v5mode

    monkeypatch.delenv("VOICEHOOK_V5_COMMIT_TIMEOUT_S", raising=False)
    monkeypatch.delenv("VOICEHOOK_V5_COMMIT_FAST_S", raising=False)
    assert v5mode.commit_timeout_s(interim_pending=False) == v5mode.DEFAULT_COMMIT_FAST_S
    assert v5mode.DEFAULT_COMMIT_FAST_S <= 0.1


def test_mit_offenem_interim_bleibt_es_bei_0_6(monkeypatch):
    from agent import v5mode

    monkeypatch.delenv("VOICEHOOK_V5_COMMIT_TIMEOUT_S", raising=False)
    assert v5mode.commit_timeout_s(interim_pending=True) == 0.6
    assert v5mode.commit_timeout_s() == 0.6   # Standard: vorsichtig, wie bisher


def test_schnellwert_per_umgebung(monkeypatch):
    from agent import v5mode

    monkeypatch.setenv("VOICEHOOK_V5_COMMIT_FAST_S", "0.6")   # Rückweg ohne Deploy des Codes: wie vorher
    assert v5mode.commit_timeout_s(interim_pending=False) == 0.6


def _stream(commits):  # noqa: ANN001, ANN202
    from agent import deltastream as ds

    return ds.DeltaStream(commit=lambda: commits.append(1), redecide=lambda: None,
                          agent_speaking=lambda: False, flush=lambda: False)


def test_commit_merkt_kein_offenes_interim():
    commits: list = []
    s = _stream(commits)
    s.on_user_state(speaking=True)
    s.on_transcript(final=False)
    s.on_transcript(final=True)          # Final kam, danach kein Interim mehr
    s.on_user_state(speaking=False)
    s._act("stille")
    assert commits and s.commit_has_interim is False


def test_commit_merkt_offenes_interim():
    commits: list = []
    s = _stream(commits)
    s.on_user_state(speaking=True)
    s.on_transcript(final=True)
    s.on_transcript(final=False)         # neues Stück noch ohne Final
    s.on_user_state(speaking=False)
    s._act("stille")
    assert commits and s.commit_has_interim is True


def test_worker_reicht_interim_zustand_an_commit():
    src = (pathlib.Path(__file__).resolve().parents[1] / "worker.py").read_text(encoding="utf-8")
    assert "_v5mode.commit_timeout_s(" in src and 'interim_pending=bool(getattr(dstream, "commit_has_interim", True))' in src
