"""Hauptsprecher-Filter: nur die Stimme des Hauptsprechers erreicht das LLM."""

from __future__ import annotations

import logging

import pytest
from livekit.agents import Agent, stt
from livekit.plugins.deepgram.stt import live_transcription_to_speech_data

from agent.relay import RelayAgent
from agent.speaker import DEFAULT_MIN_PRIMARY_S, PrimarySpeakerFilter, diarize_enabled, drop_enabled


@pytest.fixture(autouse=True)
def _enable_drop(monkeypatch):
    # Seit P0 23.10.2026 ist der harte Verwerf-Mechanismus per Default AUS (Diarisierung verwarf
    # Inhabers eigene Saetze). Die Drop-Tests pruefen den Mechanismus selbst, also hier einschalten;
    # der Default-aus-Fall hat eigene Tests, die die Env wieder loeschen.
    monkeypatch.setenv("VOICEHOOK_SPEAKER_DROP", "1")


def _deepgram_final(words: list[tuple[str, float, float, int | None]]) -> dict:
    """Deepgram-Live-Antwort (Results) mit Wörtern (text, start, end, speaker)."""
    ws = []
    for text, start, end, spk in words:
        w = {"word": text, "punctuated_word": text, "start": start, "end": end, "confidence": 0.9}
        if spk is not None:
            w["speaker"] = spk
        ws.append(w)
    return {"channel": {"alternatives": [{"transcript": " ".join(w[0] for w in words), "confidence": 0.9, "words": ws}]}}


def _final(words: list[tuple[str, float, float, int | None]], request_id: str = "r") -> stt.SpeechEvent:
    """Finales Ereignis, gebaut mit der echten Plugin-Umwandlung (kein erfundenes Format)."""
    alts = live_transcription_to_speech_data("de", _deepgram_final(words), is_final=True, start_time_offset=0.0)
    return stt.SpeechEvent(type=stt.SpeechEventType.FINAL_TRANSCRIPT, request_id=request_id, alternatives=alts)


def _seg(text: str, start: float, end: float, spk: int, request_id: str = "r") -> stt.SpeechEvent:
    """Ein finales Segment eines Sprechers (Wörter gleichmäßig über [start, end])."""
    ws = text.split()
    step = (end - start) / len(ws)
    return _final([(w, start + i * step, start + (i + 1) * step, spk) for i, w in enumerate(ws)], request_id)


def _interim(text: str) -> stt.SpeechEvent:
    return stt.SpeechEvent(
        type=stt.SpeechEventType.INTERIM_TRANSCRIPT,
        alternatives=[stt.SpeechData(language="de", text=text)],
    )


async def _run(filt: PrimarySpeakerFilter, events: list[stt.SpeechEvent]) -> list[stt.SpeechEvent]:
    async def src():
        for e in events:
            yield e

    return [e async for e in filt.filter(src())]


def _final_texts(out: list[stt.SpeechEvent]) -> list[str]:
    return [
        e.alternatives[0].text
        for e in out
        if e.type == stt.SpeechEventType.FINAL_TRANSCRIPT and e.alternatives[0].text
    ]


INHABER = [("Hallo", 0.0, 0.5, 0), ("ich", 0.5, 0.8, 0), ("bin", 0.8, 1.2, 0), ("Inhaber", 1.2, 4.0, 0)]
# Längere Fremdsprache (3,5 s >= min_primary_s): belegter Fremdsprecher, wird verworfen
NACHBAR = [("Fick", 5.0, 6.0, 1), ("deine", 6.0, 7.5, 1), ("Eltern", 7.5, 8.5, 1)]


def test_plugin_liefert_speaker_id_nur_final():
    """Beleg aus dem installierten Plugin: final S<n>, interim None."""
    data = _deepgram_final(INHABER)
    final = live_transcription_to_speech_data("de", data, is_final=True, start_time_offset=0.0)
    interim = live_transcription_to_speech_data("de", data, is_final=False, start_time_offset=0.0)
    assert final[0].speaker_id == "S0"
    assert interim[0].speaker_id is None


def test_diarize_schalter_default_an(monkeypatch):
    monkeypatch.delenv("VOICEHOOK_STT_DIARIZE", raising=False)
    assert diarize_enabled() is True
    monkeypatch.setenv("VOICEHOOK_STT_DIARIZE", "0")
    assert diarize_enabled() is False
    monkeypatch.setenv("VOICEHOOK_STT_DIARIZE", "off")
    assert diarize_enabled() is False


def test_min_s_env_override(monkeypatch):
    monkeypatch.setenv("VOICEHOOK_SPEAKER_MIN_S", "7.5")
    assert PrimarySpeakerFilter().min_primary_s == 7.5
    monkeypatch.setenv("VOICEHOOK_SPEAKER_MIN_S", "quatsch")
    assert PrimarySpeakerFilter().min_primary_s == DEFAULT_MIN_PRIMARY_S


@pytest.mark.asyncio
async def test_nachbar_wird_verworfen_hauptsprecher_kommt_durch():
    filt = PrimarySpeakerFilter(min_primary_s=3.0)
    out = await _run(filt, [_final(INHABER), _interim("Fick deine"), _final(NACHBAR), _final(INHABER)])
    texts = _final_texts(out)
    # Positivkontrolle: Inhaber kommt beide Male durch
    assert texts == ["Hallo ich bin Inhaber", "Hallo ich bin Inhaber"]
    assert "Fick deine Eltern" not in " ".join(texts)
    assert filt.primary == "S0"
    assert filt.dropped["S1"].words == 3
    assert filt.dropped["S1"].seconds == pytest.approx(3.5)


@pytest.mark.asyncio
async def test_verworfenes_segment_loescht_zwischenergebnis():
    """Statt des Finals: leeres INTERIM (löscht das Zwischenergebnis) + leeres FINAL."""
    filt = PrimarySpeakerFilter(min_primary_s=3.0)
    out = await _run(filt, [_final(INHABER), _final(NACHBAR)])
    tail = out[-2:]
    assert [e.type for e in tail] == [stt.SpeechEventType.INTERIM_TRANSCRIPT, stt.SpeechEventType.FINAL_TRANSCRIPT]
    assert all(e.alternatives[0].text == "" for e in tail)


@pytest.mark.asyncio
async def test_einlernphase_laesst_alles_durch():
    """Unter min_primary_s ist noch kein Hauptsprecher sicher: alles geht durch."""
    filt = PrimarySpeakerFilter(min_primary_s=10.0)
    out = await _run(filt, [_final(INHABER), _final(NACHBAR)])
    assert _final_texts(out) == ["Hallo ich bin Inhaber", "Fick deine Eltern"]
    assert filt.dropped == {}


@pytest.mark.asyncio
async def test_hauptsprecher_wechselt_bei_mehr_sprechzeit():
    """Hauptsprecher = meiste bestätigte Sprechzeit, auch wenn er nicht zuerst spricht."""
    filt = PrimarySpeakerFilter(min_primary_s=0.0)
    kurz = [("Hallo", 0.0, 0.5, 1)]
    lang = [("ich", 1.0, 2.0, 0), ("rede", 2.0, 3.0, 0), ("lange", 3.0, 4.0, 0)]
    out = await _run(filt, [_final(kurz), _final(lang), _final(kurz)])
    assert _final_texts(out) == ["Hallo", "ich rede lange"]
    assert filt.primary == "S0"


@pytest.mark.asyncio
async def test_verworfene_segmente_zaehlen_nicht():
    filt = PrimarySpeakerFilter(min_primary_s=3.0)
    await _run(filt, [_final(INHABER), _final(NACHBAR), _final(NACHBAR)])
    assert "S1" not in filt.heard
    assert filt.dropped["S1"].words == 6


@pytest.mark.asyncio
async def test_fernseher_konstant_im_hintergrund_oliver_bleibt():
    """TV redet dauernd mit (sogar etwas mehr als Inhaber), aber nie doppelt so viel."""
    filt = PrimarySpeakerFilter(min_primary_s=3.0)
    evs = [_seg("ich bin Inhaber und rede", 0.0, 4.0, 0)]
    t = 4.0
    for _ in range(12):  # ~72 s Call
        evs.append(_seg("Tagesschau Nachrichten Wetter", t, t + 3.0, 1))
        evs.append(_seg("und weiter gehts", t + 3.5, t + 5.5, 0))
        t += 6.0
    out = await _run(filt, evs)
    texts = _final_texts(out)
    assert filt.primary == "S0"
    assert texts.count("und weiter gehts") == 12  # Positivkontrolle: Inhaber immer durch
    assert "Tagesschau Nachrichten Wetter" not in texts
    assert filt.dropped["S1"].seconds == pytest.approx(36.0)


def test_drop_schalter_default_aus(monkeypatch):
    monkeypatch.delenv("VOICEHOOK_SPEAKER_DROP", raising=False)
    assert drop_enabled() is False
    monkeypatch.setenv("VOICEHOOK_SPEAKER_DROP", "1")
    assert drop_enabled() is True
    monkeypatch.setenv("VOICEHOOK_SPEAKER_DROP", "0")
    assert drop_enabled() is False


@pytest.mark.asyncio
async def test_default_aus_fremdsprecher_kommt_durch_wird_nur_gezaehlt(monkeypatch):
    """P0 23.10.: per Default wird NICHT mehr hart verworfen - der Fremdsprecher kommt durch
    (kein Verlust von Inhabers Saetzen bei instabiler Diarisierung), die Telemetrie zaehlt ihn aber."""
    monkeypatch.delenv("VOICEHOOK_SPEAKER_DROP", raising=False)
    filt = PrimarySpeakerFilter(min_primary_s=3.0)
    out = await _run(filt, [_final(INHABER), _final(NACHBAR), _final(INHABER)])
    texts = _final_texts(out)
    assert texts == ["Hallo ich bin Inhaber", "Fick deine Eltern", "Hallo ich bin Inhaber"]
    assert filt.primary == "S0"
    # weiterhin als "wuerde verwerfen" gezaehlt (Diagnose), aber durchgelassen
    assert filt.dropped["S1"].words == 3


@pytest.mark.asyncio
async def test_fernseher_zuerst_dann_oliver_uebernimmt_und_bleibt():
    filt = PrimarySpeakerFilter(min_primary_s=3.0)
    tv_start = [_seg("Guten Abend meine Damen und Herren", 0.0, 4.0, 1)]
    inhaber = [_seg(f"Inhaber redet Satz {i}", 5.0 + 4 * i, 8.0 + 4 * i, 0) for i in range(4)]
    tv_spaeter = [_seg("Werbung", 21.5, 22.5, 1), _seg("mehr Werbung hier", 26.0, 28.0, 1)]
    oliver_spaeter = [_seg("Inhaber nochmal", 23.0, 25.0, 0), _seg("Inhaber zuletzt", 29.0, 31.0, 0)]
    evs = tv_start + inhaber + [tv_spaeter[0], oliver_spaeter[0], tv_spaeter[1], oliver_spaeter[1]]
    out = await _run(filt, evs)
    texts = _final_texts(out)
    assert filt.primary == "S0"
    # TV lief in der Einlernphase durch; Inhabers erste zwei Sätze (3s, 6s < 2x4s)
    # wurden verworfen, ab dem dritten (9s >= 8s) ist Inhaber Hauptsprecher.
    assert texts[0] == "Guten Abend meine Damen und Herren"
    assert "Inhaber redet Satz 0" not in texts and "Inhaber redet Satz 1" not in texts
    assert "Inhaber redet Satz 2" in texts and "Inhaber redet Satz 3" in texts
    assert "Inhaber nochmal" in texts and "Inhaber zuletzt" in texts
    assert "Werbung" not in texts and "mehr Werbung hier" not in texts


# --- Neue STT-Verbindung: Deepgram nummeriert Sprecher neu -----------------------

OLIVER_S1 = [(w, s, e, 1) for w, s, e, _ in INHABER]
TV_S0 = [("Tagesschau", 5.0, 7.0, 0), ("heute", 7.0, 8.5, 0)]  # 3,5 s: belegt


@pytest.mark.asyncio
async def test_neue_request_id_setzt_zurueck_labeltausch():
    """Reconnect (neue request_id): Inhaber ist jetzt S1, TV S0. Inhaber darf nicht verworfen werden."""
    filt = PrimarySpeakerFilter(min_primary_s=3.0)
    evs = [_final(INHABER, "a"), _final(NACHBAR, "a"), _final(OLIVER_S1, "b"), _final(TV_S0, "b")]
    out = await _run(filt, evs)
    texts = _final_texts(out)
    assert texts == ["Hallo ich bin Inhaber", "Hallo ich bin Inhaber"]
    assert filt.primary == "S1"
    assert filt.resets == 2  # Stream-Start + Reconnect


@pytest.mark.asyncio
async def test_ohne_reset_waere_oliver_verworfen():
    """Positivkontrolle: gleiche Folge ohne Verbindungswechsel verwirft Inhaber (der Reset macht den Unterschied)."""
    filt = PrimarySpeakerFilter(min_primary_s=3.0)
    evs = [_final(INHABER, "a"), _final(NACHBAR, "a"), _final(OLIVER_S1, "a")]
    out = await _run(filt, evs)
    assert _final_texts(out) == ["Hallo ich bin Inhaber"]


@pytest.mark.asyncio
async def test_nach_reset_wieder_einlernphase():
    filt = PrimarySpeakerFilter(min_primary_s=3.0)
    evs = [_final(INHABER, "a"), _final(NACHBAR, "b")]  # nach Reconnect: Nachbar kommt in Einlernphase durch
    out = await _run(filt, evs)
    assert _final_texts(out) == ["Hallo ich bin Inhaber", "Fick deine Eltern"]
    assert filt.dropped == {} and filt.heard["S1"].seconds == pytest.approx(3.5)  # neu gelernt


@pytest.mark.asyncio
async def test_filter_neustart_setzt_zurueck():
    """Pump-Neuaufbau: filter() startet neu, auch bei gleicher request_id wird neu gelernt."""
    filt = PrimarySpeakerFilter(min_primary_s=3.0)
    await _run(filt, [_final(INHABER), _final(INHABER), _final(NACHBAR)])
    assert filt.primary == "S0"
    out = await _run(filt, [_final(OLIVER_S1), _final(TV_S0)])
    assert _final_texts(out) == ["Hallo ich bin Inhaber"]
    assert filt.primary == "S1"


@pytest.mark.asyncio
async def test_usage_ereignis_mit_alter_request_id_setzt_nicht_zurueck():
    """RECOGNITION_USAGE trägt die zuletzt gesehene request_id, zählt nicht als Verbindungswechsel."""
    filt = PrimarySpeakerFilter(min_primary_s=3.0)
    usage = stt.SpeechEvent(
        type=stt.SpeechEventType.RECOGNITION_USAGE, request_id="alt",
        recognition_usage=stt.RecognitionUsage(audio_duration=1.0),
    )
    out = await _run(filt, [_final(INHABER), usage, _final(NACHBAR)])
    assert _final_texts(out) == ["Hallo ich bin Inhaber"]


@pytest.mark.asyncio
async def test_ohne_sprecher_info_fail_open_und_einmal_geloggt(caplog):
    filt = PrimarySpeakerFilter(min_primary_s=0.0)
    ohne = [("was", 0.0, 1.0, None), ("geht", 1.0, 2.0, None)]
    with caplog.at_level(logging.WARNING, logger="voicehook.speaker"):
        out = await _run(filt, [_final(ohne), _final(ohne), _final(ohne)])
    assert _final_texts(out) == ["was geht"] * 3
    warns = [r for r in caplog.records if "keine Sprecher-Info" in r.getMessage()]
    assert len(warns) == 1


@pytest.mark.asyncio
async def test_andere_ereignisse_unveraendert():
    filt = PrimarySpeakerFilter(min_primary_s=0.0)
    evs = [
        stt.SpeechEvent(type=stt.SpeechEventType.START_OF_SPEECH),
        _interim("Hallo"),
        stt.SpeechEvent(type=stt.SpeechEventType.END_OF_SPEECH),
    ]
    out = await _run(filt, evs)
    assert out == evs


@pytest.mark.asyncio
async def test_log_pro_call_nennt_verworfene_sekunden_und_woerter(caplog):
    filt = PrimarySpeakerFilter(min_primary_s=3.0)
    with caplog.at_level(logging.INFO, logger="voicehook.speaker"):
        await _run(filt, [_final(INHABER), _final(NACHBAR)])
    msgs = [r.getMessage() for r in caplog.records]
    assert any("primary=S0 verworfen: S1 3.5s/3 Wörter" in m for m in msgs)


# --- Verdrahtung im RelayAgent -------------------------------------------------


def test_relay_agent_hat_filter_per_default(monkeypatch):
    monkeypatch.delenv("VOICEHOOK_STT_DIARIZE", raising=False)
    assert isinstance(RelayAgent(instructions="x").speakers, PrimarySpeakerFilter)
    monkeypatch.setenv("VOICEHOOK_STT_DIARIZE", "0")
    assert RelayAgent(instructions="x").speakers is None


@pytest.mark.asyncio
async def test_relay_stt_node_filtert_default_ausgabe(monkeypatch):
    seen_audio = []

    async def fake_default(agent, audio, model_settings):
        async for f in audio:
            seen_audio.append(f)
        for e in [_final(INHABER), _final(NACHBAR)]:
            yield e

    monkeypatch.setattr(Agent.default, "stt_node", staticmethod(fake_default))

    class Gate:
        async def filter(self, audio):
            async for f in audio:
                yield f + "-gated"

    async def audio():
        yield "frame"

    agent = RelayAgent(instructions="x", gate=Gate(), speakers=PrimarySpeakerFilter(min_primary_s=3.0))
    out = [e async for e in agent.stt_node(audio(), None)]
    assert seen_audio == ["frame-gated"]  # Audio-Gate bleibt erhalten
    assert _final_texts(out) == ["Hallo ich bin Inhaber"]


@pytest.mark.asyncio
async def test_relay_stt_node_ohne_filter_unveraendert(monkeypatch):
    """Positivkontrolle: ohne Filter kommt der Nachbar durch (der Filter macht den Unterschied)."""

    async def fake_default(agent, audio, model_settings):
        for e in [_final(INHABER), _final(NACHBAR)]:
            yield e

    monkeypatch.setattr(Agent.default, "stt_node", staticmethod(fake_default))

    async def audio():
        yield "frame"

    agent = RelayAgent(instructions="x", speakers=None)
    out = [e async for e in agent.stt_node(audio(), None)]
    assert _final_texts(out) == ["Hallo ich bin Inhaber", "Fick deine Eltern"]


# --- P1 23.10. (lucid-vivid-nova-Z3WT): kurze Antworten nie verwerfen ------------------
# Beleg Selfhost (nur Metadaten): fünf Finals mit je 1 Wort von S0, Hauptsprecher S1,
# alle verworfen ("[speaker] verwerfe S0 (Hauptsprecher S1): 1 Wörter").

OLIVER_ALS_S1 = [(w, s, e, 1) for w, s, e, _ in INHABER]


@pytest.mark.asyncio
@pytest.mark.parametrize("wort", ["Ja", "Ja,", "Nein.", "Okay", "genau", "passt", "yes"])
async def test_kurze_antwort_vom_falsch_zugeordneten_sprecher_kommt_durch(wort):
    filt = PrimarySpeakerFilter(min_primary_s=3.0)
    out = await _run(filt, [_final(OLIVER_ALS_S1), _seg(wort, 5.0, 5.3, 0)])
    assert filt.primary == "S1"
    assert _final_texts(out) == ["Hallo ich bin Inhaber", wort]   # alter Code: verworfen
    assert filt.dropped == {}


@pytest.mark.asyncio
async def test_unbelegter_zweiter_sprecher_kurzes_wort_kommt_durch():
    """Ein Mensch, Deepgram nummeriert ein kurzes Wort anders: nie taub."""
    filt = PrimarySpeakerFilter(min_primary_s=3.0)
    out = await _run(filt, [_final(OLIVER_ALS_S1), _seg("Dem", 5.0, 5.4, 0)])
    assert _final_texts(out) == ["Hallo ich bin Inhaber", "Dem"]


@pytest.mark.asyncio
async def test_belegter_fremdsprecher_kurzes_wort_verworfen_kurze_antwort_nicht():
    """Positivkontrolle: nach längerer Fremdsprache wird S0 verworfen, außer "Ja"/Stopp."""
    filt = PrimarySpeakerFilter(min_primary_s=3.0)
    evs = [_final(OLIVER_ALS_S1), _seg("Tagesschau Nachrichten Wetter heute", 5.0, 9.0, 0),
           _seg("Dem", 10.0, 10.4, 0), _seg("Ja", 11.0, 11.3, 0)]
    out = await _run(filt, evs)
    texts = _final_texts(out)
    assert "Tagesschau Nachrichten Wetter heute" not in texts and "Dem" not in texts
    assert texts == ["Hallo ich bin Inhaber", "Ja"]
    assert filt.dropped["S0"].words == 5


async def test_foreign_short_answer_passes_but_counts_for_decision_question():
    # Live 27.10. bold-pulse-onyx-YD5F 12:03: "Ja." von S2 (Hauptsprecher S0) ging als kurze Antwort
    # durch und entschied Karte 11 still; dropped_n blieb 0 (Drop AUS), die Rückfrage griff nie.
    filt = PrimarySpeakerFilter()
    out = await _run(filt, [_seg("Ich teste heute die Spracherkennung mit vielen Wörtern hier", 0.0, 6.0, 0),
                            _seg("Ja.", 8.0, 8.4, 2)])
    assert _final_texts(out)[-1] == "Ja."      # kurze Antwort geht weiter durch (#658)
    assert filt.foreign_n == 1 and filt.dropped_n == 0


async def test_primary_speaker_does_not_count_as_foreign():   # Positivkontrolle
    filt = PrimarySpeakerFilter()
    await _run(filt, [_seg("Ich teste heute die Spracherkennung mit vielen Wörtern hier", 0.0, 6.0, 0),
                      _seg("Ja.", 8.0, 8.4, 0)])
    assert filt.foreign_n == 0


def test_worker_feeds_background_from_foreign_n():
    import inspect

    from agent import worker

    assert 'getattr(agent, "speakers", None), "foreign_n", 0)' in inspect.getsource(worker)
