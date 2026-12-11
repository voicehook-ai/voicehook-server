"""Gründer-Bonus (Produktentscheidung 21.10.2026): +50 % auf die ERSTE Aufladung eines Kontos.

Regeln:
  - Gutschrift im Webhook (db.record_stripe_session), in DERSELBEN Transaktion wie die
    Aufladung: nur die erste gutgeschriebene Stripe-Session eines Kontos, höchstens einmal je
    Konto (founder_bonus.account_id ist Primärschlüssel), ein doppelt zugestellter Webhook
    bucht weder Aufladung noch Bonus ein zweites Mal.
  - Stichtag: zählt die Zeit, zu der WIR die Checkout-Session angelegt haben
    (checkout_sessions.created_at), vor dem Ende des Stichtags in Europe/Berlin
    (Default 31.10.2026 23:59, also vor 01.11.2026 00:00 Berlin).
  - Erstattung/Rückbuchung der ersten Aufladung nimmt den Bonus anteilig mit zurück
    (db.reverse_payment), sonst bliebe der Bonus nach voller Erstattung geschenkt.
  - Manuelle Gutschriften (admin_credit) zählen nicht als Aufladung.

Env:
  VOICEHOOK_FOUNDER_BONUS        an (Default) | 0/off/aus = Bonus aus (kein Bonus, keine Karte,
                                 kein Hinweis von Delta)
  VOICEHOOK_FOUNDER_BONUS_PCT    Prozent, Default 50 (1..100, kaputt -> Default)
  VOICEHOOK_FOUNDER_BONUS_UNTIL  letzter Tag YYYY-MM-DD in Europe/Berlin, Default 2026-10-31
                                 (kaputt -> Default)

Auch die Karte nach dem ersten Agent-Call (GET /api/bonus/offer, billing_routes.py) und
Deltas Hinweis 2 Minuten vor Ende der Gratis-Minuten (worker.LowBalanceWatch) lesen nur hier.
"""

from __future__ import annotations

import os
from datetime import UTC, date, datetime, time, timedelta, timezone

from .. import lang as call_lang

ENV_ON = "VOICEHOOK_FOUNDER_BONUS"
ENV_PCT = "VOICEHOOK_FOUNDER_BONUS_PCT"
ENV_UNTIL = "VOICEHOOK_FOUNDER_BONUS_UNTIL"
DEFAULT_PCT = 50
DEFAULT_UNTIL = date(2026, 10, 31)
TZ_NAME = "Europe/Berlin"
# Delta weist so viele Sekunden vor Ende der Gratis-Minuten auf den Bonus hin (Produktentscheidung 21.10.: 2 Min)
WARN_SECONDS = 120.0
_OFF = {"0", "false", "off", "no", "aus"}


def _tz():  # noqa: ANN202
    try:
        from zoneinfo import ZoneInfo  # noqa: PLC0415

        return ZoneInfo(TZ_NAME)
    except Exception:  # noqa: BLE001  ohne tzdata: Ende Oktober gilt MEZ (+01:00)
        return timezone(timedelta(hours=1))


def enabled() -> bool:
    return os.environ.get(ENV_ON, "").strip().lower() not in _OFF


def pct() -> int:
    try:
        v = int(os.environ.get(ENV_PCT, "") or DEFAULT_PCT)
    except ValueError:
        return DEFAULT_PCT
    return v if 1 <= v <= 100 else DEFAULT_PCT


def last_day() -> date:
    raw = os.environ.get(ENV_UNTIL, "").strip()
    if not raw:
        return DEFAULT_UNTIL
    try:
        return date.fromisoformat(raw)
    except ValueError:
        return DEFAULT_UNTIL


def ends_at_utc() -> datetime:
    """Erster Zeitpunkt OHNE Bonus: Mitternacht nach dem letzten Tag, Europe/Berlin, als UTC."""
    end_local = datetime.combine(last_day() + timedelta(days=1), time(0, 0), tzinfo=_tz())
    return end_local.astimezone(UTC)


def active(now: datetime | None = None) -> bool:
    now = now or datetime.now(UTC)
    return enabled() and now < ends_at_utc()


def terms(now: datetime | None = None) -> tuple[int, str] | None:
    """(Prozent, Ende als UTC-ISO) für db.record_stripe_session, None = Bonus aus.
    Bewusst ohne Stichtagsprüfung hier: maßgeblich ist, wann die Checkout-Session angelegt
    wurde (db vergleicht checkout_sessions.created_at mit dem Ende)."""
    if not enabled():
        return None
    return pct(), ends_at_utc().isoformat()


def bonus_ueur(amount_cents: int, percent: int) -> int:
    return int(amount_cents) * 10_000 * int(percent) // 100


def eligible(account_id: str | None, now: datetime | None = None) -> bool:
    """Bonus gültig UND das Konto hat noch nie per Stripe aufgeladen. Ohne Konto (Gast) gilt
    das Angebot auch (Aufladen braucht ohnehin erst den Login). Lesefehler -> False."""
    if not active(now):
        return False
    if account_id is None:
        return True
    from . import db  # noqa: PLC0415

    try:
        return not db.has_topped_up(account_id)
    except Exception:  # noqa: BLE001
        return False


def example(amounts_eur: list[int], approx_eur_per_hour: float) -> dict:
    """Preisbeispiel aus den echten Preisen: Aufladebetrag (20 EUR, sonst der kleinste
    Vorschlag), Guthaben mit Bonus und ungefähre Gesprächsstunden im Normal-Modus."""
    pay = 20 if 20 in amounts_eur else (amounts_eur[0] if amounts_eur else 10)
    credit = round(pay * (100 + pct()) / 100, 2)
    hours = round(credit / approx_eur_per_hour, 1) if approx_eur_per_hour > 0 else None
    return {"pay_eur": pay, "credit_eur": credit, "approx_hours": hours,
            "approx_eur_per_hour": approx_eur_per_hour}


ANNOUNCEMENT_DE = ("Deine Gratis-Minuten sind in etwa zwei Minuten aufgebraucht. "
                   "Bis zum {day}. Oktober gibt es {pct} Prozent extra auf deine erste Aufladung.")
ANNOUNCEMENT_EN = ("Your free minutes run out in about two minutes. "
                   "Until October {day} you get {pct} percent extra on your first top-up.")


def announcement() -> str:
    """Deltas Hinweis (Call-Sprache). Kurz, ganze Sätze, keine Domain, keine Gedankenstriche."""
    d = last_day()
    if d.month != 10:  # anderer Stichtag per Env: Datum ausgeschrieben statt "Oktober"
        de = (f"Deine Gratis-Minuten sind in etwa zwei Minuten aufgebraucht. Bis zum {d.day}.{d.month}. "
              f"gibt es {pct()} Prozent extra auf deine erste Aufladung.")
        en = (f"Your free minutes run out in about two minutes. Until {d.isoformat()} you get "
              f"{pct()} percent extra on your first top-up.")
        return call_lang.pick(de, en)
    return call_lang.pick(ANNOUNCEMENT_DE.format(day=d.day, pct=pct()),
                          ANNOUNCEMENT_EN.format(day=d.day, pct=pct()))
