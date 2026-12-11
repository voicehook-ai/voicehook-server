"""Vorstart (Turn-Plan Schritt 2, Produktentscheidung 10.12. „versuch mal an das optimum ranzukommen"): Delta schickt die
LLM-Anfrage schon bei Beginn der Stille, statt erst nach der Mindeststille (deltastream.min_silence_s).

Was gleich bleibt (hart): Commit, feste Befehle, Entscheidung, Weiterleitung und Ton laufen genau zum selben
Zeitpunkt wie bisher. Der Vorstart ist nur eine vorgezogene, im Speicher gepufferte Kopie DER Anfrage, die
llm_node nach der Mindeststille ohnehin schicken würde. llm_node übernimmt sie nur, wenn der fertige Kontext,
die Werkzeuge und tool_choice exakt gleich sind (fingerprint, ohne Element-ids); sonst wird sie verworfen und
llm_node fragt wie bisher selbst. Damit kann der Ton nie früher kommen als bisher, und nichts aus einem
verworfenen Vorstart erreicht den Gesprächskontext, die TTS oder ein Werkzeug (livekit sieht den Strom erst
bei der Übernahme).

Verworfen wird, wenn die Person weiterspricht, ein neues fertiges Stück kommt, der Turn zu geht, der Kontext
bei der Übernahme abweicht oder nach VORSTART_TTL_S niemand übernimmt. Höchstens ein Vorstart je Stille
(deltastream). Kosten sichtbar: jede Zeile `[vorstart] start|verworfen|genutzt`, nur Zahlen und Gründe, nie
Text. Verbrauch (Team 10.12., „bezahlte Dienste: Verbrauch messen“): die genutzt-Zeile trägt
`prompt_tok=N cache_tok=N out_tok=N` aus der usage des Stroms (am Stromende geschrieben; ohne usage `-`). Verworfen heißt
sofort abbrechen (kein Zu-Ende-Lesen: das erzeugte sonst genau die Ausgabe-Kosten, die gemessen werden sollen); die Zeile
trägt daher eine lokale Schätzung `prompt_tok_est=N` (Länge des Kontext-Fingerprints / 4) und `out_chunks=N` (bis zum
Abbruch empfangene Stücke). Auswertung je Raum und Tag: scripts/vorstart_kosten.py.

Kundengeld (Review #1159): Ein Vorstart kostet die Person nie etwas. Seine LLMMetrics tragen den Lauf (ContextVar
_RUN, livekit legt Strom und Metrik-Task im Pump-Task an) und gehen erst bei der Übernahme in die Abrechnung (dann
ersetzen sie den normalen Aufruf); verworfen gehen sie nie auf Freikontingent oder Wallet, sondern nur in die Zeile
`[vorstart] nicht_berechnet grund=.. in=N cache=N out=N abgebrochen=ja|nein` (echte usage, für das Kostenskript).

Nach der Übernahme (Review #1159, Zombie-Strom): Die TTL läuft weiter, bis der Übernehmer das erste Stück liest.
Liest er nie (Turn unterbrochen, während der Strom in _after_operator wartet) oder kommt vorher ein Verwerfen (die
Person spricht wieder), wird die Anfrage abgebrochen (`verworfen grund=.. nach_take=ja`). Liest er danach doch noch,
bekommt er wie bisher eine frische Anfrage (`fresh`), nie einen leeren Strom.

Trefferquote: genutzt- und verworfen-Zeilen tragen `kontext_fehl=N` (Verwerfen, weil der fertige Kontext abwich);
Trefferquote = genutzt / (genutzt + kontext_fehl), das Kostenskript gibt sie je Raum und Tag aus.

Schalter VOICEHOOK_DELTA_VORSTART: Standard AUS (Review #1159, erst nach den Zahlen des ersten Tages an);
1/on/true/yes/an schaltet ein.
VOICEHOOK_DELTA_VORSTART_LEAD_S (Standard 0,8 s): so lange vor der Freigabe startet der Vorstart; ist die
Restwartezeit länger (Denkpause, offener Satz), wartet er bis dahin, damit nicht jede Denkpause einen Aufruf
kostet.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import hashlib
import json
import logging
import os
import time
from collections.abc import AsyncIterator, Callable
from typing import Any

log = logging.getLogger("voicehook.vorstart")

ENV = "VOICEHOOK_DELTA_VORSTART"
ENV_LEAD = "VOICEHOOK_DELTA_VORSTART_LEAD_S"
DEFAULT_LEAD_S = 0.8   # LLM-TTFT p50 ~0,6 s (timing llm0->ttft); kürzere Pausen kosten so keinen Aufruf
VORSTART_TTL_S = 10.0   # nicht übernommen bzw. übernommen und nie gelesen: danach abbrechen

OFFEN, GENOMMEN, VERWORFEN = "offen", "genommen", "verworfen"

# Lauf, zu dem ein LLM-Strom gehört: im Pump-Task gesetzt; livekit legt dort den Strom und seinen Metrik-Task an
# (create_task kopiert den Kontext), deshalb trägt jede LLMMetrics des Vorstarts ihren Lauf (intercept).
_RUN: contextvars.ContextVar[_Run | None] = contextvars.ContextVar("vh_vorstart_run", default=None)


def enabled() -> bool:
    return os.environ.get(ENV, "0").strip().lower() in ("1", "on", "true", "yes", "an")


def lead_s() -> float:
    try:
        v = float(os.environ.get(ENV_LEAD, "").strip() or DEFAULT_LEAD_S)
    except ValueError:
        return DEFAULT_LEAD_S
    return v if 0.0 <= v <= 10.0 else DEFAULT_LEAD_S


def _item_key(i: Any) -> tuple:
    """Wesentliche Felder eines Kontext-Elements ohne id/Zeitstempel (die Nutzer-Nachricht des Commits hat eine
    andere id als die des Vorstarts, Inhalt muss gleich sein)."""
    content = getattr(i, "content", None)
    if isinstance(content, list):
        content = tuple(c if isinstance(c, str) else repr(c) for c in content)
    return (getattr(i, "type", None), getattr(i, "role", None), content,
            getattr(i, "name", None), getattr(i, "call_id", None), getattr(i, "arguments", None),
            getattr(i, "output", None), getattr(i, "is_error", None), getattr(i, "interrupted", None))


def _tool_key(t: Any) -> tuple:
    """Name und Hash des Schemas (Beschreibung, Parameter): gleicher Name mit anderem Schema ist eine andere Anfrage."""
    from livekit.agents.llm import utils as lk_utils  # noqa: PLC0415

    from .delta_tools import tool_name  # noqa: PLC0415

    try:
        schema: Any = lk_utils.build_legacy_openai_schema(t)
    except Exception:  # noqa: BLE001  Roh-Werkzeug oder Test-Attrappe: das Rohschema bzw. die Darstellung
        schema = getattr(getattr(t, "info", None), "raw_schema", None) or repr(t)
    blob = json.dumps(schema, sort_keys=True, default=repr).encode()
    return (str(tool_name(t)), hashlib.sha256(blob).hexdigest()[:16])


def fingerprint(items: list, tools: list, model_settings: Any) -> tuple:
    choice = getattr(model_settings, "tool_choice", None)
    return (tuple(_item_key(i) for i in items), tuple(sorted(_tool_key(t) for t in tools or [])), repr(choice))


def _tokens(m: Any) -> tuple[int, int, int]:
    return (int(getattr(m, "prompt_tokens", 0) or 0), int(getattr(m, "prompt_cached_tokens", 0) or 0),
            int(getattr(m, "completion_tokens", 0) or 0))


def _log_unbilled(m: Any, why: str) -> None:
    tin, cached, out = _tokens(m)
    log.info("[vorstart] nicht_berechnet grund=%s in=%d cache=%d out=%d abgebrochen=%s", why, tin, cached, out,
             "ja" if getattr(m, "cancelled", False) else "nein")


def _book(m: Any, book: Callable[[Any], Any]) -> None:
    """Zurückgehaltene Metrik buchen; ein Fehler bleibt sichtbar (nur Typ, nie Inhalt)."""
    try:
        book(m)
    except Exception as e:  # noqa: BLE001  Buchung nie ein Grund, die Antwort zu verlieren
        log.warning("[vorstart] buchung fehler=%s", type(e).__name__)


def intercept(m: Any, book: Callable[[Any], Any]) -> bool:
    """Abrechnungspfad (worker._on_metrics), VOR jeder Buchung: True = diese Metrik gehört einem Vorstart und wird hier
    behandelt (nicht buchen). Übernommen UND gelesen: wie jeder Aufruf gebucht (False). Offen oder übernommen, aber
    noch nicht gelesen: zurückgehalten, erst beim ersten Lesen über `book` gebucht (Review/Ilka 7120a523: sonst
    gebucht + frische Ersatzanfrage = zwei Buchungen), beim Verwerfen nie. Verworfen: nur nicht_berechnet-Zeile."""
    run = _RUN.get(None)
    if run is None or type(m).__name__ != "LLMMetrics":
        return False
    if run.state == GENOMMEN and run.reading:
        return False
    if run.state in (OFFEN, GENOMMEN):
        run.held.append((m, book))
        return True
    _log_unbilled(m, run.why or "-")
    return True


class _Run:
    def __init__(self, fp: tuple, stream: Any) -> None:
        self.fp, self.stream = fp, stream
        self.t0 = time.monotonic()
        self.first_at: float | None = None
        self.buf: list = []
        self.err: BaseException | None = None
        self.done = False
        self.wake = asyncio.Event()
        self.task: asyncio.Task | None = None
        self.ttl: asyncio.TimerHandle | None = None
        self.usage: Any = None
        self.chunks = 0
        self.state, self.why = OFFEN, ""
        self.reading = False          # Übernehmer hat das erste Stück angefordert
        self.held: list = []          # LLMMetrics vor der Übernahme: (metrik, buchen)
        self.fresh: Callable[[], Any] | None = None   # Ersatz, falls nach take abgebrochen und doch noch gelesen
        # grobe lokale Zählung der Anfrage (≈ 4 Zeichen je Token), nur für verworfene ohne usage
        self.prompt_est = len(repr(fp[0])) // 4 if fp else 0

    def tok(self) -> str:
        """Tokens aus der usage des Stroms, nur Zahlen; ohne usage '-'."""
        u = self.usage
        if u is None:
            return "prompt_tok=- cache_tok=- out_tok=-"
        return (f"prompt_tok={int(getattr(u, 'prompt_tokens', 0) or 0)} "
                f"cache_tok={int(getattr(u, 'prompt_cached_tokens', 0) or 0)} "
                f"out_tok={int(getattr(u, 'completion_tokens', 0) or 0)}")

    async def pump(self) -> None:
        _RUN.set(self)   # nur dieser Task (Kontext-Kopie): Strom und Metrik-Task von livekit erben ihn
        try:
            async for c in self.stream:
                if self.first_at is None:
                    self.first_at = time.monotonic()
                u = getattr(c, "usage", None)
                if u is not None:
                    self.usage = u
                self.chunks += 1
                self.buf.append(c)
                self.wake.set()
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001  Fehler gehen an den Übernehmer, nie verschluckt
            self.err = e
        finally:
            self.done = True
            self.wake.set()
            close = getattr(self.stream, "aclose", None)
            if callable(close):
                with contextlib.suppress(Exception):
                    await close()

    def stop(self) -> None:
        if self.ttl is not None:
            self.ttl.cancel()
            self.ttl = None
        if self.task is not None and not self.task.done():
            self.task.cancel()
        self.buf.clear()

    def discard(self, why: str) -> None:
        """Verworfen: abbrechen, zurückgehaltene Metriken nie buchen (nur nicht_berechnet-Zeile)."""
        self.state, self.why = VERWORFEN, why
        self.stop()
        held, self.held = self.held, []
        for m, _book in held:
            with contextlib.suppress(Exception):
                _log_unbilled(m, why)

    async def replay(self, on_first: Callable[[], bool], on_end: Callable[[], Any] | None = None
                     ) -> AsyncIterator[Any]:
        """Gepufferte Stücke, dann live weiter bis zum Ende; Abbruch von außen beendet die Anfrage. on_first: erstes
        Lesen (beendet die TTL; False = schon abgebrochen -> frische Anfrage). on_end: Logzeile."""
        if not on_first():
            fresh = self.fresh
            log.info("[vorstart] ersatz frisch grund=%s", self.why or "-")
            if fresh is not None:
                async for x in fresh():
                    yield x
            return
        k = 0
        try:
            while True:
                if k < len(self.buf):
                    k += 1
                    yield self.buf[k - 1]
                    continue
                if self.done:
                    if self.err is not None:
                        raise self.err
                    return
                self.wake.clear()
                if k < len(self.buf) or self.done:
                    continue
                await self.wake.wait()
        finally:
            if self.task is not None and not self.task.done():
                self.task.cancel()
            if on_end is not None:
                with contextlib.suppress(Exception):
                    on_end()


class Vorstart:
    """Höchstens ein laufender Vorstart je Call. start() aus deltastream (über den Worker), take() aus llm_node."""

    def __init__(self) -> None:
        self._run: _Run | None = None
        self._taken: _Run | None = None   # übernommen, noch nicht gelesen (TTL läuft, Verwerfen bricht ab)
        self.started = self.used = self.dropped = self.kontext = 0

    @property
    def active(self) -> bool:
        return self._run is not None

    def _counts(self) -> str:
        return (f"gestartet={self.started} genutzt={self.used} verworfen={self.dropped} "
                f"kontext_fehl={self.kontext}")

    def start(self, fp: tuple, make_stream: Callable[[], Any]) -> bool:
        if self._run is not None or self._taken is not None:
            self.drop("neu")
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return False
        try:
            stream = make_stream()
        except Exception as e:  # noqa: BLE001
            log.warning("[vorstart] start fehler=%s", type(e).__name__)
            return False
        run = _Run(fp, stream)
        run.task = loop.create_task(run.pump())
        run.ttl = loop.call_later(VORSTART_TTL_S, self._expire, run)
        self._run = run
        self.started += 1
        log.info("[vorstart] start nr=%d", self.started)
        return True

    def _expire(self, run: _Run) -> None:
        if self._run is run:
            self.drop("ttl")
        elif self._taken is run and not run.reading:
            self._drop_taken("nie_gelesen")

    def _log_drop(self, run: _Run, why: str, taken: bool) -> None:
        log.info("[vorstart] verworfen grund=%s nach_take=%s nach_ms=%d antwort_da=%s prompt_tok_est=%s out_chunks=%d "
                 "%s", why, "ja" if taken else "nein", round((time.monotonic() - run.t0) * 1000),
                 "ja" if run.first_at is not None else "nein", run.prompt_est or "-", run.chunks, self._counts())

    def drop(self, why: str) -> None:
        """Verwerfen: sofort abbrechen, nichts wird je weitergereicht oder der Person berechnet. Trifft auch einen
        übernommenen, noch nicht gelesenen Vorstart (Zombie-Strom: die Person spricht, bevor er gelesen wird)."""
        if self._taken is not None and not self._taken.reading:
            self._drop_taken(why)
        run, self._run = self._run, None
        if run is None:
            return
        self.dropped += 1
        if why == "kontext":
            self.kontext += 1
        run.discard(why)
        self._log_drop(run, why, taken=False)

    def _drop_taken(self, why: str) -> None:
        run, self._taken = self._taken, None
        if run is None:
            return
        self.used -= 1
        self.dropped += 1
        run.discard(why)
        self._log_drop(run, why, taken=True)

    def take(self, fp: tuple, fresh: Callable[[], Any] | None = None) -> AsyncIterator[Any] | None:
        """Gleicher Kontext: der vorgezogene Strom (gepuffert + live); sonst None (verworfen, llm_node fragt selbst).
        fresh: frische Anfrage, falls der Vorstart nach der Übernahme abgebrochen wird, bevor jemand liest."""
        run = self._run
        if run is None:
            return None
        if run.fp != fp:
            self.drop("kontext")
            return None
        if self._taken is not None:
            self._drop_taken("neu")
        self._run, self._taken = None, run
        run.state, run.fresh = GENOMMEN, fresh   # held bleibt: gebucht wird erst beim ersten Lesen (_first)
        self.used += 1
        now = time.monotonic()
        # Gewinn: um so viel früher liegt das erste Stück vor als bei einer frischen Anfrage jetzt
        # (frisch: jetzt + Antwortzeit; vorgezogen: max(jetzt, t0 + Antwortzeit)) = min(vorlauf, Antwortzeit)
        gain = (run.first_at - run.t0) if run.first_at is not None else (now - run.t0)
        gain = min(gain, now - run.t0)
        lead_ms = round((now - run.t0) * 1000)

        def _first() -> bool:   # erstes Lesen: TTL aus; schon abgebrochen -> frische Anfrage
            if run.state != GENOMMEN:
                return False
            run.reading = True
            if self._taken is run:
                self._taken = None
            if run.ttl is not None:
                run.ttl.cancel()
                run.ttl = None
            # jetzt ersetzt der Vorstart den normalen Aufruf: zurückgehaltene Metriken wie jeder Aufruf buchen, aber
            # nicht synchron vor dem ersten Stück (Wallet/settle_cost im llm_node, Nit ein Agent)
            held, run.held = run.held, []
            for m, book in held:
                try:
                    asyncio.get_running_loop().call_soon(_book, m, book)
                except RuntimeError:
                    _book(m, book)
            return True

        def _log() -> None:   # am Stromende: dann ist die usage da
            log.info("[vorstart] genutzt gewinn_ms=%d vorlauf_ms=%d %s %s",
                     round(gain * 1000), lead_ms, run.tok(), self._counts())

        return run.replay(_first, _log)
