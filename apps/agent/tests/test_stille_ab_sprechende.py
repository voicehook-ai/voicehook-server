"""Schritt 1 (Review #1156): Standard = nur messen, Verhalten wie main. Schritt 2 (Schalter
VOICEHOOK_DELTA_SILENCE_FROM_END=1, Standard aus): Mindeststille ab dem echten Sprechende (Produktentscheidung 10.12., Regel 29.10.: „MINDESTENS 1 Sekunde Stille nach
Inhabers Sprechende“). livekit datiert UserStateChangedEvent.created_at bei "listening" auf das Sprechende zurück
(VAD-Stille + Inferenz); die Restwartezeit zählt ab dort, nicht ab dem Ereignis."""
import asyncio
import time


def _stream(ds, commits, **kw):
    return ds.DeltaStream(commit=lambda: commits.append(1), redecide=lambda: None,
                          agent_speaking=lambda: False, **kw)


async def test_restzeit_zaehlt_ab_echtem_sprechende(monkeypatch):
    from agent import deltastream as ds

    monkeypatch.setenv(ds.ENV_SILENCE_FROM_END, "1")

    monkeypatch.setenv(ds.ENV_MIN_SILENCE, "0.6")
    commits = []
    s = _stream(ds, commits)
    s.on_user_state(speaking=True)
    s.on_transcript(final=True, text="Mach das bitte.")
    s.on_user_state(speaking=False, ended_at=time.time() - 0.4)   # VAD meldet 0,4 s nach dem Sprechende
    await asyncio.sleep(0.1)
    assert commits == []                     # erst 0,5 s seit Sprechende
    await asyncio.sleep(0.2)
    assert commits == [1]                    # 0,6 s nach Sprechende entschieden, nicht 0,6 s nach dem Ereignis


async def test_ohne_ended_at_altes_verhalten(monkeypatch):
    from agent import deltastream as ds

    monkeypatch.setenv(ds.ENV_MIN_SILENCE, "0.3")
    commits = []
    s = _stream(ds, commits)
    s.on_user_state(speaking=True)
    s.on_transcript(final=True, text="Mach das bitte.")
    s.on_user_state(speaking=False)
    await asyncio.sleep(0.2)
    assert commits == []
    await asyncio.sleep(0.2)
    assert commits == [1]


async def test_unplausibler_rueckversatz_wird_ignoriert(monkeypatch):
    from agent import deltastream as ds

    monkeypatch.setenv(ds.ENV_SILENCE_FROM_END, "1")

    monkeypatch.setenv(ds.ENV_MIN_SILENCE, "0.3")
    for ended in (time.time() + 5, time.time() - (ds.MAX_BACKDATE_S + 3)):   # Zukunft bzw. viel zu alt
        commits = []
        s = _stream(ds, commits)
        s.on_user_state(speaking=True)
        s.on_transcript(final=True, text="Mach das bitte.")
        s.on_user_state(speaking=False, ended_at=ended)
        await asyncio.sleep(0.15)
        assert commits == []                 # wie ohne ended_at: volle 0,3 s ab Ereignis
        await asyncio.sleep(0.25)
        assert commits == [1]


async def test_restzeit_nie_negativ_entscheidet_sofort(monkeypatch):
    from agent import deltastream as ds

    monkeypatch.setenv(ds.ENV_SILENCE_FROM_END, "1")

    monkeypatch.setenv(ds.ENV_MIN_SILENCE, "0.3")
    commits = []
    s = _stream(ds, commits)
    s.on_user_state(speaking=True)
    s.on_transcript(final=True, text="Mach das bitte.")
    s.on_user_state(speaking=False, ended_at=time.time() - 0.8)    # Mindeststille schon vorbei
    assert commits == [1]                    # keine negative Wartezeit, sofort genau eine Entscheidung
    await asyncio.sleep(0.1)
    assert commits == [1]


async def test_denkpause_bleibt_ab_sprechende(monkeypatch):
    from agent import deltastream as ds

    monkeypatch.setenv(ds.ENV_SILENCE_FROM_END, "1")

    monkeypatch.setenv(ds.ENV_MIN_SILENCE, "0.2")
    monkeypatch.setenv(ds.ENV_THINK_PAUSE, "0.4")
    commits = []
    s = _stream(ds, commits)
    s.on_user_state(speaking=True)
    s.on_transcript(final=True, text="Ich möchte, dass du als Nächstes")   # Satz offen
    s.on_user_state(speaking=False, ended_at=time.time() - 0.3)
    await asyncio.sleep(0.15)
    assert commits == []                     # 0,45 s seit Sprechende < 0,6 s (Stille + Denkpause)
    await asyncio.sleep(0.15)
    assert commits == [1]


async def test_weiterreden_bricht_zurueckdatierte_wartezeit_ab(monkeypatch):
    from agent import deltastream as ds

    monkeypatch.setenv(ds.ENV_SILENCE_FROM_END, "1")

    monkeypatch.setenv(ds.ENV_MIN_SILENCE, "0.5")
    commits = []
    s = _stream(ds, commits)
    s.on_user_state(speaking=True)
    s.on_transcript(final=True, text="Mach das")
    s.on_user_state(speaking=False, ended_at=time.time() - 0.3)
    await asyncio.sleep(0.1)
    s.on_user_state(speaking=True)           # spricht weiter
    await asyncio.sleep(0.2)
    assert commits == []


async def test_finalize_fallback_wartet_ab_sprechende(monkeypatch):
    from agent import deltastream as ds

    monkeypatch.setenv(ds.ENV_SILENCE_FROM_END, "1")

    monkeypatch.setenv(ds.ENV_MIN_SILENCE, "0.8")
    commits = []
    s = _stream(ds, commits, flush=lambda: True)
    s.on_user_state(speaking=True)
    s.on_transcript(final=False)
    s.on_user_state(speaking=False, ended_at=time.time() - 0.4)    # Finalize angefragt, nichts kommt
    assert s.await_final
    await asyncio.sleep(0.3)
    assert commits == []                     # 0,7 s seit Sprechende
    await asyncio.sleep(0.2)
    assert commits == [1]                    # 0,8 s ab Sprechende (statt 0,8 s ab Ereignis = 1,2 s)


async def test_v5_und_eigene_stt_ohne_rueckdatierung(monkeypatch):
    from agent import deltastream as ds

    monkeypatch.setenv(ds.ENV_SILENCE_FROM_END, "1")
    from agent import v5mode

    monkeypatch.setenv(ds.ENV_MIN_SILENCE, "0.3")
    monkeypatch.setenv("VOICEHOOK_V5_MIN_SILENCE_S", "0.3")
    v5mode.set_active(True)
    try:
        commits = []
        s = _stream(ds, commits)
        s.on_user_state(speaking=True)
        s.on_transcript(final=True, text="Mach das bitte.")
        s.on_user_state(speaking=False, ended_at=time.time() - 0.25)
        await asyncio.sleep(0.15)
        assert commits == []                 # v5: abgestimmter Wert zählt ab Ereignis wie bisher
        await asyncio.sleep(0.25)
        assert commits == [1]
    finally:
        v5mode.set_active(False)


def test_weiterreden_loggt_nur_pausenzahl(caplog, monkeypatch):
    import logging

    from agent import deltastream as ds

    monkeypatch.delenv(ds.ENV_SILENCE_FROM_END, raising=False)   # Standard: Messzeilen auch ohne Schritt 2
    commits = []
    s = _stream(ds, commits, flush=lambda: True)
    s.on_user_state(speaking=True)
    s.on_transcript(final=False, text="geheimer Inhalt")
    with caplog.at_level(logging.INFO):
        s.on_user_state(speaking=False, ended_at=time.time() - 0.5)
        s.on_user_state(speaking=True)
    lines = [r.getMessage() for r in caplog.records if "weiter nach" in r.getMessage()]
    assert len(lines) == 1 and "pause_ms=" in lines[0] and "geheim" not in lines[0]
    assert int(lines[0].split("pause_ms=")[1]) >= 450      # ab Sprechende gezählt, nicht ab Ereignis



async def test_standard_aus_verhalten_wie_main(monkeypatch):
    """Schritt 1: ohne Schalter zählt die Mindeststille weiter ab dem Ereignis (Mutationsprobe gegen
    versehentliche Verschiebung von silent_since)."""
    from agent import deltastream as ds

    monkeypatch.delenv(ds.ENV_SILENCE_FROM_END, raising=False)
    monkeypatch.setenv(ds.ENV_MIN_SILENCE, "0.3")
    commits = []
    s = _stream(ds, commits)
    s.on_user_state(speaking=True)
    s.on_transcript(final=True, text="Mach das bitte.")
    before = time.monotonic()
    s.on_user_state(speaking=False, ended_at=time.time() - 0.8)   # mit Schalter wäre sofort entschieden
    assert commits == [] and s.silent_since >= before
    await asyncio.sleep(0.2)
    assert commits == []
    await asyncio.sleep(0.2)
    assert commits == [1]                    # volle 0,3 s ab Ereignis wie auf main


def test_vor_ms_wird_immer_geloggt(caplog, monkeypatch):
    import logging

    from agent import deltastream as ds

    monkeypatch.delenv(ds.ENV_SILENCE_FROM_END, raising=False)
    s = _stream(ds, [], flush=lambda: True)
    s.on_user_state(speaking=True)
    s.on_transcript(final=False)
    with caplog.at_level(logging.INFO):
        s.on_user_state(speaking=False, ended_at=time.time() - 0.55)
    lines = [r.getMessage() for r in caplog.records if "vor_ms=" in r.getMessage()]
    assert len(lines) == 1 and 500 <= int(lines[0].split("vor_ms=")[1]) <= 700
