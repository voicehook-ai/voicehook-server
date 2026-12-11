"""Agent ruft mich an (Teil 3 von 5): Regeln prüfen, wählen lassen, Kosten buchen.

Inhaber 18./19.10.2026. Ohne angeschlossenen Anbieter wird nie gewählt: der Wähler ist
steckbar (set_provider), bis zur Telefonie-Phase ist keiner gesetzt und jeder Versuch
endet mit why='not_available'. Zusätzlich aus, solange VOICEHOOK_PHONE_CALLS nicht an ist.

Wer angerufen wird: nur der Mensch, dem der Raum gehört (aktive Raum-Bindung -> Konto),
und nur seine eigene, bestätigte Nummer. Die Nummer kommt nie vom Agenten.

Reihenfolge der Regeln (erste, die greift, ist der Grund):
  disabled        Schalter VOICEHOOK_PHONE_CALLS aus (Default)
  not_available   kein Anbieter angeschlossen
  no_account      Raum gehört keinem Konto (z. B. Gratis-Call ohne Anmeldung)
  not_enabled     Konto hat Anrufe nicht ausdrücklich erlaubt (call_prefs.enabled, Default aus)
  no_phone        keine bestätigte Nummer
  reason          Anlass in den Anrufregeln abgewählt
  quiet_hours     Ruhezeit des Kontos (in seiner Zeitzone); gilt nicht für 'scheduled'
                  (den Termin hat der Mensch selbst gelegt, call_scheduler.py)
  cooldown        letzter Versuch vor weniger als COOLDOWN_S
  daily_limit     max_calls_per_day erreicht (zählt jeden Versuch seit Mitternacht lokal)
  daily_budget    Modus Tagesbudget: heute gebucht + Schätzung > Budget
  insufficient    Guthaben reicht nicht für die Mindestdauer (Gratis-Minuten zählen nie)

Kosten: nach dem Auflegen mit phone.book_phone_minutes (nur Guthaben, fail-closed). Damit
ein Gespräch das Guthaben nicht überzieht, bekommt der Wähler max_talk_s aus Guthaben,
Tagesbudget und MAX_TALK_S. Datenschutz: keine Nummern im Klartext, keine Nachricht im Log.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time as _time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, time
from typing import Protocol
from zoneinfo import ZoneInfo

from . import db, phone, pricing

logger = logging.getLogger("voicehook.call_me")

FLAG_ENV = "VOICEHOOK_PHONE_CALLS"
AGENT_REASONS = ("done", "blocked", "decision")   # 'scheduled' nur über den Termin-Wähler
MESSAGE_MAX = 200
COOLDOWN_S = 300            # höchstens ein Versuch je 5 min und Konto
MIN_TALK_S = 60             # so viel Guthaben muss mindestens da sein
MAX_TALK_S = 600            # ein Anruf dauert höchstens 10 min
DIAL_TIMEOUT_S = MAX_TALK_S + 90
# Schätzung des Einkaufspreises je Minute (USD) für Vorab-Prüfungen; gebucht wird später
# der gemessene Wert des Anbieters. Mit dem Anbieter-Anschluss aus dessen Preisliste setzen.
EST_USD_PER_MIN_ENV = "VOICEHOOK_PHONE_EST_USD_PER_MIN"
DEFAULT_EST_USD_PER_MIN = 0.05
DIAL_OUTCOMES = ("answered", "no_answer", "busy", "failed")

_ON = ("1", "true", "on", "yes")


def flag_on() -> bool:
    return os.environ.get(FLAG_ENV, "").strip().lower() in _ON


def est_usd_per_min() -> float:
    try:
        v = float(os.environ.get(EST_USD_PER_MIN_ENV, "") or DEFAULT_EST_USD_PER_MIN)
    except ValueError:
        return DEFAULT_EST_USD_PER_MIN
    return v if v > 0 else DEFAULT_EST_USD_PER_MIN


@dataclass(frozen=True)
class DialRequest:
    e164: str
    room: str
    reason: str
    message: str
    max_talk_s: int
    name: str = ""      # Anzeigename des Kontos: Teilnehmername des Telefons (Sprecher-Zeile)
    agent: str = ""     # Name des rufenden Agenten (vh.call_from), falls bekannt
    # Der Wähler ruft das einmal mit ring_s, sobald abgehoben ist (dial läuft danach bis zum
    # Auflegen weiter). Ohne Aufruf kehrt call_me erst nach dial() zurück (alter Weg).
    on_answered: Callable[[float], None] | None = None


@dataclass(frozen=True)
class DialResult:
    outcome: str            # answered | no_answer | busy | failed
    ring_s: float = 0.0
    talk_s: float = 0.0
    usd: float = 0.0        # Einkaufspreis laut Anbieter (Schätzung oder CDR)


class Provider(Protocol):
    async def dial(self, req: DialRequest) -> DialResult: ...


_provider: Provider | None = None
_locks: dict[str, asyncio.Lock] = {}


def set_provider(p: Provider | None) -> None:
    """Telefonie-Phase: echten Wähler einsetzen. Tests: Fake. None = nicht verfügbar."""
    global _provider
    _provider = p


def provider_available() -> bool:
    return _provider is not None


def _ueur_per_s() -> float:
    return pricing.charge_ueur(est_usd_per_min(), phone.MODE) / 60.0


def _prefs_row(account_id: str) -> dict:
    p = phone.get_prefs(account_id)
    p["daily_budget_ueur"] = pricing.eur_to_ueur(float(p.get("daily_budget_eur") or 0))
    return p


def in_quiet_hours(prefs: dict, now: datetime) -> bool:
    try:
        local = now.astimezone(ZoneInfo(prefs.get("tz") or "Europe/Berlin"))
    except Exception:  # noqa: BLE001  unbekannte Zone: lieber still als falsch
        return True
    qf, qt = prefs.get("quiet_from") or "21:00", prefs.get("quiet_to") or "08:00"
    t = local.strftime("%H:%M")
    if qf == qt:
        return False
    return (qf <= t or t < qt) if qf > qt else (qf <= t < qt)


def _local_midnight_utc(prefs: dict, now: datetime) -> str:
    try:
        tz = ZoneInfo(prefs.get("tz") or "Europe/Berlin")
    except Exception:  # noqa: BLE001
        tz = ZoneInfo("Europe/Berlin")
    local = now.astimezone(tz)
    start = datetime.combine(local.date(), time(0, 0), tzinfo=tz)
    return start.astimezone(UTC).isoformat()


# Eine Zeile in phone_calls ist eine SMS, wenn ein Call-Link auf sie zeigt (notify_me legt zu jeder SMS genau
# einen an, auch wenn sie scheitert oder am Guthaben hängt); alles andere ist ein Anruf. Kein eigenes Feld nötig.
_IS_CALL_SQL = "id NOT IN (SELECT phone_call_id FROM call_links WHERE phone_call_id IS NOT NULL)"


def _today(account_id: str, prefs: dict, now: datetime) -> tuple[int, int, str | None]:
    """(ANRUFE heute, heute gebuchte µEUR aus Anrufen UND SMS, letzter Kontakt ISO).

    Sinngemäß, Produktentscheidung 07.12. über Remo und Timo (kein wörtliches Zitat): höchstens 2 SMS am Tag je Konto; ein
    Anruf frühestens 10 Minuten nach der letzten SMS; die Link-SMS nach der Ansage zählt extra. Das geht nur
    auf, wenn SMS und Anrufe getrennt zählen: das
    Tageslimit des Kontos (max_calls_per_day) zählt nur Anrufe, der SMS-Deckel (notify_me.SMS_PER_DAY) nur SMS.
    Vorher zählte hier jede Zeile, auch jede SMS; live 07.12. lehnte das eine SMS mit daily_limit ab. Abstand
    (letzter Kontakt) und Budget (gebuchte Summe) gelten weiter über beides."""
    since = _local_midnight_utc(prefs, now)
    conn = db.connect()
    try:
        row = conn.execute(
            f"SELECT COALESCE(SUM(CASE WHEN {_IS_CALL_SQL} THEN 1 ELSE 0 END), 0) AS n,"  # noqa: S608  feste Zeichenkette
            " COALESCE(SUM(billed_ueur), 0) AS b FROM phone_calls"
            " WHERE account_id = ? AND started_at >= ?", (account_id, since)).fetchone()
        last = conn.execute("SELECT MAX(started_at) FROM phone_calls WHERE account_id = ?",
                            (account_id,)).fetchone()[0]
    finally:
        conn.close()
    return int(row["n"]), int(row["b"]), last


def account_rules(account_id: str | None, reason: str, now: datetime, *,
                  followup: bool = False, sms: bool = False) -> tuple[str | None, dict, int]:
    """Regeln des Kontos (ohne Schalter/Anbieter/Kosten): (Grund oder None, prefs, heute gebucht).
    followup=True: Anruf als Nachfass einer SMS (notify_me). Vom Mindestabstand ausgenommen, vom Tageslimit
    der Anrufe NICHT (er zählt wie jeder Anruf).
    sms=True: es geht um eine SMS. Dann gilt das Tageslimit der ANRUFE nicht (die SMS hat ihren eigenen
    Deckel in notify_me.check); alle anderen Regeln gelten gleich, auch der Abstand."""
    if not account_id:
        return "no_account", {}, 0
    prefs = _prefs_row(account_id)
    if not prefs.get("enabled"):
        return "not_enabled", prefs, 0
    if not phone.phone_state(account_id).get("verified"):
        return "no_phone", prefs, 0
    if reason not in (prefs.get("reasons") or []):
        return "reason", prefs, 0
    if reason != "scheduled" and in_quiet_hours(prefs, now):
        return "quiet_hours", prefs, 0
    n, spent, last = _today(account_id, prefs, now)
    if not followup and last:   # der Nachfass folgt planmäßig 10 Minuten nach seiner SMS: vom Abstand ausgenommen
        try:
            if (now - datetime.fromisoformat(last)).total_seconds() < COOLDOWN_S:
                return "cooldown", prefs, spent
        except ValueError:
            pass
    # Das Tageslimit der Anrufe gilt auch für den Nachfass (Sicherheitsblick ein Agent #1070, Karte XXXXXXXX): er
    # IST ein Anruf. Vorher übersprang er es; seit SMS und Anrufe getrennt zählen, hing sonst an jeder nicht
    # eingelösten oder gescheiterten SMS ein Anruf ohne Tagesgrenze. Nur die SMS selbst ist ausgenommen.
    if not sms and n >= int(prefs.get("max_calls_per_day") or 1):
        return "daily_limit", prefs, spent
    return None, prefs, spent


def check(account_id: str | None, reason: str, *, now: datetime | None = None,
          followup: bool = False) -> tuple[str | None, int]:
    """(Grund der Ablehnung oder None, max_talk_s). Liest nur, bucht nichts."""
    now = now or datetime.now(UTC)
    if not flag_on():
        return "disabled", 0
    if _provider is None:
        return "not_available", 0
    why, prefs, spent = account_rules(account_id, reason, now, followup=followup)
    if why is not None:
        return why, 0
    per_s = max(_ueur_per_s(), 1e-9)
    cap_ueur = db.balance_ueur(account_id)
    if prefs.get("mode") == "daily_budget":
        left = int(prefs["daily_budget_ueur"]) - spent
        if left < per_s * MIN_TALK_S:
            return "daily_budget", 0
        cap_ueur = min(cap_ueur, left)
    if not phone.can_afford(account_id, int(per_s * MIN_TALK_S) + 1):
        return "insufficient", 0
    return None, int(min(MAX_TALK_S, cap_ueur / per_s))


def _clean_message(message: str | None) -> str:
    m = " ".join(str(message or "").split())
    if len(m) > MESSAGE_MAX:
        raise ValueError("message too long")
    return m


_bg_tasks: set[asyncio.Task] = set()   # Referenz halten, sonst räumt der GC laufende Tasks ab


async def _dial_checked(provider: Provider, req: DialRequest) -> DialResult:
    try:
        res = await asyncio.wait_for(provider.dial(req), timeout=DIAL_TIMEOUT_S)
        if res.outcome not in DIAL_OUTCOMES:
            raise ValueError("outcome")
        return res
    except Exception as e:  # noqa: BLE001  Anbieterfehler: Versuch steht trotzdem im Log
        logger.warning("[call_me] dial failed: %s", type(e).__name__)
        return DialResult(outcome="failed")


def _book(account_id: str, room: str, reason: str, job: str, res: DialResult,
          phone_call_id: int | None) -> dict:
    return phone.book_phone_minutes(
        account_id, room=room, reason=reason, ring_s=res.ring_s,
        talk_s=min(res.talk_s, float(MAX_TALK_S) + 60), usd_est=max(0.0, res.usd), job=job,
        outcome=res.outcome, phone_call_id=phone_call_id)


async def _finish_after_answer(task: asyncio.Task, account_id: str, room: str, reason: str,
                               job: str, phone_call_id: int, ring_s: float) -> None:
    """Hintergrund: bis zum Auflegen warten, dann Zeile fortschreiben und Minuten buchen.
    Hängt nicht an der HTTP-Anfrage; nur Metadaten im Log."""
    t0 = _time.monotonic()
    try:
        res = await task
    except asyncio.CancelledError:
        # Prozess/Loop wird beendet: mit gemessener Dauer buchen, solange es noch geht
        talk = min(_time.monotonic() - t0, float(MAX_TALK_S) + 60)
        res = DialResult(outcome="answered", ring_s=ring_s, talk_s=talk,
                         usd=talk / 60.0 * est_usd_per_min())
        try:
            _book(account_id, room, reason, job, res, phone_call_id)
        except Exception as e:  # noqa: BLE001
            logger.warning("[call_me] booking on cancel failed id=%d: %s", phone_call_id,
                           type(e).__name__)
        raise
    except Exception as e:  # noqa: BLE001
        logger.warning("[call_me] dial task failed id=%d: %s", phone_call_id, type(e).__name__)
        return
    if res.outcome != "answered":   # Fehler nach dem Abheben: Zeile bleibt 'answered', Dauer gemessen
        talk = min(_time.monotonic() - t0, float(MAX_TALK_S) + 60)
        res = DialResult(outcome="answered", ring_s=ring_s, talk_s=talk,
                         usd=talk / 60.0 * est_usd_per_min())
    try:
        booked = _book(account_id, room, reason, job, res, phone_call_id)
        logger.info("[call_me] hung up id=%d talk_s=%.1f status=%s", phone_call_id, res.talk_s,
                    booked["status"])
    except Exception as e:  # noqa: BLE001
        logger.error("[call_me] booking failed id=%d: %s", phone_call_id, type(e).__name__)


async def _book_late(task: asyncio.Task, account_id: str, room: str, reason: str,
                     job: str) -> None:
    """Anfrage wurde vor dem Abheben abgebrochen: Ergebnis des laufenden Anrufs trotzdem buchen."""
    try:
        res = await asyncio.shield(task)
        _book(account_id, room, reason, job, res, None)
    except Exception as e:  # noqa: BLE001
        logger.warning("[call_me] late booking failed: %s", type(e).__name__)


async def call_me(account_id: str | None, *, room: str, reason: str, message: str | None = None,
                  job: str = "", followup: bool = False, agent: str = "") -> dict:
    """Einen Anruf beim Konto-Inhaber versuchen. Kehrt zurück, sobald abgehoben ist (oder der
    Versuch endet); Auflegen und Abbuchung laufen danach im Hintergrund.

    -> {'status': 'refused', 'why': <Grund>} oder
       {'status': <no_answer|busy|failed|insufficient>, 'phone_call_id', 'billed_eur'} oder
       {'status': 'answered', 'answered': True, 'phone_call_id', 'billed_eur': 0.0}
       (abgehoben, Gespräch läuft; gebucht wird beim Auflegen)."""
    if reason not in phone.REASONS:
        raise ValueError("reason")
    msg = _clean_message(message)
    lock = _locks.setdefault(account_id or "", asyncio.Lock())
    async with lock:   # je Konto nie zwei Anrufe gleichzeitig (Tageszähler, Cooldown)
        why, max_talk_s = check(account_id, reason, followup=followup)
        if why is not None:
            logger.info("[call_me] refused reason=%s why=%s", reason, why)
            return {"status": "refused", "why": why}
        e164 = _own_number(account_id)
        provider = _provider
        if e164 is None or provider is None:
            return {"status": "refused", "why": "no_phone" if e164 is None else "not_available"}
        answered: asyncio.Future[float] = asyncio.get_running_loop().create_future()

        def _on_answered(ring_s: float) -> None:
            if not answered.done():
                answered.set_result(float(ring_s))

        req = DialRequest(e164=e164, room=room, reason=reason, message=msg, max_talk_s=max_talk_s,
                          name=db.display_name(account_id) or "", agent=agent,
                          on_answered=_on_answered)
        # Eigener Task: ein Abbruch der Anfrage (Neustart, Client weg) bricht den Anruf
        # nicht ab und verhindert die Abbuchung nicht.
        task = asyncio.create_task(_dial_checked(provider, req))
        _bg_tasks.add(task)
        task.add_done_callback(_bg_tasks.discard)
        try:
            await asyncio.wait({task, answered}, return_when=asyncio.FIRST_COMPLETED)
        except asyncio.CancelledError:   # Anfrage abgebrochen: der Anruf läuft weiter, Buchung folgt
            late = asyncio.create_task(_book_late(task, account_id, room, reason, job))
            _bg_tasks.add(late)
            late.add_done_callback(_bg_tasks.discard)
            raise
        if answered.done() and not task.done():
            ring_s = answered.result()
            pc_id = phone.open_phone_call(account_id, room=room, reason=reason, ring_s=ring_s)
            fin = asyncio.create_task(_finish_after_answer(task, account_id, room, reason, job,
                                                           pc_id, ring_s))
            _bg_tasks.add(fin)
            fin.add_done_callback(_bg_tasks.discard)
            return {"status": "answered", "ok": True, "answered": True, "phone_call_id": pc_id,
                    "billed_eur": 0.0}
        res = task.result()
        booked = _book(account_id, room, reason, job, res, None)
    status = "insufficient" if booked["status"] == "insufficient" else res.outcome
    return {"status": status, "phone_call_id": booked["phone_call_id"],
            "billed_eur": pricing.ueur_to_eur(booked["billed_ueur"])}


def _own_number(account_id: str) -> str | None:
    conn = db.connect()
    try:
        row = conn.execute("SELECT phone_e164, phone_verified_at FROM accounts WHERE id = ?",
                           (account_id,)).fetchone()
    finally:
        conn.close()
    if not row or not row["phone_e164"] or not row["phone_verified_at"]:
        return None
    return row["phone_e164"]


def account_for_room(room: str) -> str | None:
    """Konto, dem der Raum gerade gehört (aktive Bindung), sonst None."""
    b = db.room_wallet(room)
    return b[0] if b else None


__all__ = ["DialRequest", "DialResult", "Provider", "set_provider", "provider_available", "check",
           "call_me", "account_for_room", "flag_on", "in_quiet_hours"]
