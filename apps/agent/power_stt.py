"""Power-Modus: Hören über das Gateway (power.py). POST {gateway}/v1/audio/transcriptions, multipart
file=WAV -> {"text"} (Parakeet hinter gateway.py, v5-delta f55814e3).

Nicht streamend: livekit stt.FallbackAdapter (power.build_models) legt mit der VAD einen StreamAdapter
darum (ein Request je Äußerung, nur Finals) und fällt bei Fehler auf Deepgram zurück, ohne dass der Call
abbricht. Bearer-Key, Timeout. Kosten: provider PROVIDER, live.metric_cost_usd bucht 0 (Gateway-Zeit
zählt über power.CostClock). Logs nur Status und Dauer, nie Text.
"""

from __future__ import annotations

import logging
import time
from typing import Any

from .power_llm import PROVIDER

log = logging.getLogger("voicehook.power_stt")

MODEL = "power-parakeet"


def _make_class() -> type:
    from livekit import rtc
    from livekit.agents import APIConnectionError, APIStatusError, APITimeoutError, stt, utils
    from livekit.agents.language import LanguageCode
    from livekit.agents.types import NOT_GIVEN

    class _GatewaySTT(stt.STT):
        def __init__(self, *, url: str, key: str = "", timeout: float = 8.0, language: str = "de",
                     guard: bool = False) -> None:
            super().__init__(capabilities=stt.STTCapabilities(streaming=False, interim_results=False))
            self.url = (url or "").rstrip("/")
            self._key = key or ""
            self.timeout = timeout
            self.language = language
            self.guard = guard          # Konto-Adresse: SSRF-Schutz je Verbindung (power_net)
            self._http: Any = None

        @property
        def model(self) -> str:
            return MODEL

        @property
        def provider(self) -> str:
            return PROVIDER

        def http(self) -> Any:
            from . import power_net

            if self._http is None or self._http.closed:
                self._http = power_net.session(self.guard)
            return self._http

        async def aclose(self) -> None:
            if self._http is not None and not self._http.closed:
                await self._http.close()

        async def _recognize_impl(self, buffer: Any, *, language: Any = NOT_GIVEN,
                                  conn_options: Any = None) -> Any:
            import aiohttp

            frame = rtc.combine_audio_frames(buffer)
            form = aiohttp.FormData()
            form.add_field("file", frame.to_wav_bytes(), filename="audio.wav", content_type="audio/wav")
            form.add_field("model", MODEL)
            h = {"Authorization": f"Bearer {self._key}"} if self._key else {}
            t0 = time.monotonic()
            rid = utils.shortuuid("power_stt_")
            try:
                async with self.http().post(f"{self.url}/v1/audio/transcriptions", data=form, headers=h,
                                            timeout=aiohttp.ClientTimeout(total=self.timeout),
                                            allow_redirects=False) as r:
                    if r.status >= 300:
                        log.warning("[power-stt] status=%d ms=%.0f", r.status, (time.monotonic() - t0) * 1000)
                        raise APIStatusError("power stt http error", status_code=r.status, request_id=rid,
                                             body=None, retryable=False)
                    data = await r.json(content_type=None)
            except APIStatusError:
                raise
            except TimeoutError as e:
                log.warning("[power-stt] timeout ms=%.0f", (time.monotonic() - t0) * 1000)
                raise APITimeoutError("power stt timeout", retryable=False) from e
            except Exception as e:  # noqa: BLE001
                log.warning("[power-stt] error=%s", type(e).__name__)
                raise APIConnectionError("power stt connection error", retryable=False) from e
            text = str((data or {}).get("text") or "").strip() if isinstance(data, dict) else ""
            log.info("[power-stt] ok ms=%.0f audio_s=%.2f", (time.monotonic() - t0) * 1000, frame.duration)
            return stt.SpeechEvent(type=stt.SpeechEventType.FINAL_TRANSCRIPT, request_id=rid,
                                   alternatives=[stt.SpeechData(language=LanguageCode(self.language), text=text,
                                                                end_time=frame.duration)])

    return _GatewaySTT


_CLS: list[type] = []


def GatewaySTT(**kw: Any) -> Any:  # noqa: N802  Fabrik, livekit erst bei Bedarf laden
    if not _CLS:
        _CLS.append(_make_class())
    return _CLS[0](**kw)


# ----- Zwischenstände (Produktentscheidung 05.11.: "meine sprache wird extrem verzögert angezeigt und kommt nicht
# gestreamt rein") -------------------------------------------------------------------------------
# Parakeet hinter dem Gateway erkennt nur ganze Stücke. Damit Transkript, Unterbrechen (bargeword) und
# Satzende-Entscheidung nicht bis zum Ende der Äußerung warten: während die VAD Sprache meldet, geht
# alle INTERIM_S das bisher Gesagte an dasselbe Gateway, das Ergebnis kommt als INTERIM_TRANSCRIPT.
# Höchstens ein Zwischenaufruf gleichzeitig; das Final wie bisher am Sprachende (END_OF_SPEECH).
INTERIM_S = 0.8
INTERIM_MIN_S = 0.6       # kürzer ist meist nur ein Laut


def InterimAdapter(*, stt: Any, vad: Any) -> Any:  # noqa: N802  livekit erst bei Bedarf laden
    import asyncio

    from livekit.agents import stt as lk_stt
    from livekit.agents import utils
    from livekit.agents.stt.stream_adapter import StreamAdapter, StreamAdapterWrapper
    from livekit.agents.vad import VADEventType

    SE, SET = lk_stt.SpeechEvent, lk_stt.SpeechEventType

    class _Wrapper(StreamAdapterWrapper):
        async def _run(self) -> None:  # noqa: C901
            vad_stream = self._vad.stream()
            state: dict[str, Any] = {"buf": [], "speaking": False, "busy": False, "last": 0.0, "gen": 0}

            async def _forward_input() -> None:
                async for item in self._input_ch:
                    if isinstance(item, self._FlushSentinel):
                        vad_stream.flush()
                        continue
                    vad_stream.push_frame(item)
                vad_stream.end_input()

            async def _interim(frames: list, gen: int) -> None:
                try:
                    ev = await self._wrapped_stt.recognize(buffer=utils.merge_frames(frames), language=self._language,
                                                           conn_options=self._wrapped_stt_conn_options)
                    text = ev.alternatives[0].text if ev.alternatives else ""
                    if text and state["speaking"] and gen == state["gen"]:
                        self._event_ch.send_nowait(SE(type=SET.INTERIM_TRANSCRIPT, alternatives=[ev.alternatives[0]]))
                except Exception as e:  # noqa: BLE001
                    log.info("[power-stt] interim fehler=%s", type(e).__name__)
                finally:
                    state["busy"] = False

            async def _recognize() -> None:
                loop = asyncio.get_running_loop()
                async for event in vad_stream:
                    if event.type == VADEventType.START_OF_SPEECH:
                        state.update(buf=list(event.frames), speaking=True, last=loop.time())
                        state["gen"] += 1
                        self._event_ch.send_nowait(SE(SET.START_OF_SPEECH))
                    elif event.type == VADEventType.INFERENCE_DONE:
                        if not state["speaking"]:
                            continue
                        state["buf"].extend(event.frames)
                        dur = sum(f.duration for f in state["buf"])
                        if (not state["busy"] and dur >= INTERIM_MIN_S and loop.time() - state["last"] >= INTERIM_S):
                            state["busy"], state["last"] = True, loop.time()
                            loop.create_task(_interim(list(state["buf"]), state["gen"]))
                    elif event.type == VADEventType.END_OF_SPEECH:
                        state["speaking"] = False
                        state["gen"] += 1
                        speech_end_time = time.time() - event.silence_duration - event.inference_duration
                        self._event_ch.send_nowait(SE(type=SET.END_OF_SPEECH, speech_end_time=speech_end_time))
                        t_event = await self._wrapped_stt.recognize(
                            buffer=utils.merge_frames(event.frames), language=self._language,
                            conn_options=self._wrapped_stt_conn_options)
                        if not t_event.alternatives or not t_event.alternatives[0].text:
                            continue
                        self._event_ch.send_nowait(SE(type=SET.FINAL_TRANSCRIPT, alternatives=[t_event.alternatives[0]],
                                                      speech_end_time=t_event.speech_end_time or speech_end_time))

            tasks = [asyncio.create_task(_forward_input()), asyncio.create_task(_recognize())]
            try:
                await asyncio.gather(*tasks)
            finally:
                await utils.aio.cancel_and_wait(*tasks)
                await vad_stream.aclose()

    class _Interim(StreamAdapter):
        def __init__(self, *, stt: Any, vad: Any) -> None:
            super().__init__(stt=stt, vad=vad)
            import dataclasses

            self._capabilities = dataclasses.replace(self._capabilities, interim_results=True)

        def stream(self, *, language: Any = None, conn_options: Any = None) -> Any:
            from livekit.agents.types import DEFAULT_API_CONNECT_OPTIONS, NOT_GIVEN

            return _Wrapper(self, vad=self._vad, wrapped_stt=self._stt,
                            language=NOT_GIVEN if language is None else language,
                            conn_options=conn_options or DEFAULT_API_CONNECT_OPTIONS)

    return _Interim(stt=stt, vad=vad)
