"""Telefonminuten buchen und Kostenlog je Konto (Agent ruft mich an, Teil 1 von 5).

Produktentscheidung 18.10.2026:
  - Telefonminuten NUR aus aufgeladenem Guthaben, nie aus dem Gratis-Topf (freetier
    wird hier nie importiert). Reicht das Guthaben nicht für den ganzen Betrag, wird
    nichts gebucht (fail-closed, db.charge_wallet_only), der Wählversuch steht trotzdem
    mit outcome 'insufficient' in phone_calls.
  - Preis = Anbieterkosten x VOICEHOOK_PRICE_FACTOR_PHONE (Default 3) x (1 + MwSt),
    dieselbe Formel wie Normal/Live (pricing.charge_ueur(usd, "phone")).
  - usage-Zeilen mit mode='phone', Telefonkosten zusätzlich in der call_ledger-Zeile
    desselben Calls (ledger.add_phone_cost), damit Agent- und Telefonkosten in EINER
    Zeile stehen.

Es gibt in dieser Phase noch keinen Anbieter-Anschluss: wer wählt und die Mengen misst,
kommt mit der Telefonie-Phase. Datenschutz: nie Inhalte, nie Nummern im Klartext im Log
(mask_phone).
"""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import db, ledger, pricing

logger = logging.getLogger("voicehook.phone")

MODE = "phone"
REASONS = ("done", "blocked", "decision", "scheduled")
OUTCOMES = ("pending", "answered", "no_answer", "busy", "failed", "insufficient", "cancelled",
            "sms_sent", "sms_failed")   # SMS-Hinweis zuerst (notify_me, 19.10.)

COST_LOG_MAX_LIMIT = 100
COST_LOG_DEFAULT_LIMIT = 25


def _now() -> str:
    return datetime.now(UTC).isoformat()


def mask_phone(e164: str | None) -> str | None:
    """+49***34: Land und die letzten zwei Ziffern, mehr nie (Logs, Anzeige vor dem Aufdecken)."""
    if not e164 or len(e164) < 6:
        return None
    return f"{e164[:3]}***{e164[-2:]}"


def can_afford(account_id: str, min_ueur: int = 1) -> bool:
    """Vorbedingung vor dem Wählen: Guthaben >= min_ueur (> 0). Gratis-Rest zählt nie."""
    return db.balance_ueur(account_id) >= max(1, int(min_ueur))


def open_phone_call(account_id: str, *, room: str, reason: str, ring_s: float) -> int:
    """Zeile beim Abheben anlegen (outcome 'answered', talk_s 0, nichts gebucht): so bleibt auch
    bei Prozessende vor dem Auflegen ein Anruf nie ohne Zeile. book_phone_minutes(phone_call_id=)
    aktualisiert sie beim Auflegen."""
    if reason not in REASONS:
        raise ValueError("reason")
    with db._Tx() as conn:
        cur = conn.execute(
            "INSERT INTO phone_calls (account_id, room, reason, started_at, ring_s, talk_s,"
            " provider_usd_est, billed_ueur, outcome) VALUES (?, ?, ?, ?, ?, 0, 0, 0, 'answered')",
            (account_id, room or "", reason, _now(), round(float(ring_s), 1)))
        return int(cur.lastrowid)


def book_phone_minutes(account_id: str, *, room: str, reason: str, ring_s: float, talk_s: float,
                       usd_est: float, job: str = "", outcome: str = "answered",
                       phone_call_id: int | None = None) -> dict:
    """Einen Wählversuch protokollieren und seine Kosten vom Guthaben buchen.

    Ergebnis {'status': 'booked'|'insufficient'|'free', 'billed_ueur', 'balance_ueur',
    'phone_call_id'}. 'free' = keine Kosten (usd_est <= 0, z. B. nicht angenommen)."""
    if reason not in REASONS:
        raise ValueError("reason")
    if outcome not in OUTCOMES:
        raise ValueError("outcome")
    ueur = pricing.charge_ueur(float(usd_est), MODE)
    status, billed = "free", 0
    balance = db.balance_ueur(account_id)
    if ueur > 0:
        try:
            balance = db.charge_wallet_only(account_id, ueur, room=room, mode=MODE, usd=float(usd_est))
            status, billed = "booked", ueur
        except db.InsufficientWalletError as e:
            status, balance = "insufficient", e.have_ueur
            outcome = "insufficient"
    with db._Tx() as conn:
        upd = None
        if phone_call_id is not None:   # beim Abheben angelegte Zeile fortschreiben
            upd = conn.execute(
                "UPDATE phone_calls SET ring_s = ?, talk_s = ?, provider_usd_est = ?, billed_ueur = ?,"
                " outcome = ? WHERE id = ? AND account_id = ?",
                (round(float(ring_s), 1), round(float(talk_s), 1), round(float(usd_est), 6), billed,
                 outcome, int(phone_call_id), account_id))
        if upd is not None and upd.rowcount:
            pc_id = int(phone_call_id)
        else:
            cur = conn.execute(
                "INSERT INTO phone_calls (account_id, room, reason, started_at, ring_s, talk_s,"
                " provider_usd_est, billed_ueur, outcome) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (account_id, room or "", reason, _now(), round(float(ring_s), 1),
                 round(float(talk_s), 1), round(float(usd_est), 6), billed, outcome),
            )
            pc_id = int(cur.lastrowid)
    if billed and room:
        try:
            ledger.add_phone_cost(room, job, ring_s=ring_s, talk_s=talk_s, usd_est=usd_est,
                                  billed_ueur=billed)
        except Exception as e:  # noqa: BLE001  Ledger ist Zusatzspur, Buchung steht in usage
            logger.warning("[phone] ledger update room=%s failed: %r", room, e)
    logger.info("[phone] call id=%d reason=%s status=%s billed=%d", pc_id, reason, status, billed)
    return {"status": status, "billed_ueur": billed, "balance_ueur": balance, "phone_call_id": pc_id}


def _eur(ueur: int | None) -> float:
    return pricing.ueur_to_eur(int(ueur or 0))


def cost_log(account_id: str, *, limit: int = COST_LOG_DEFAULT_LIMIT, offset: int = 0) -> dict:
    """Kostenlog des Kontos, neueste zuerst, nur Metadaten (keine Inhalte, keine Raum-
    Slugs, keine Anbieter-Einkaufspreise). Nur Zeilen GENAU dieses Kontos."""
    limit = max(1, min(int(limit), COST_LOG_MAX_LIMIT))
    offset = max(0, int(offset))
    conn = db.connect()
    try:
        calls = conn.execute(
            "SELECT id, mode, started_at, ended_at, duration_s, billed_ueur, charged_free_ueur,"
            " charged_wallet_ueur, sip_ring_s, sip_talk_s, sip_billed_ueur, end_reason, payer_category"
            " FROM call_ledger WHERE account_id = ? ORDER BY started_at DESC, id DESC LIMIT ? OFFSET ?",
            (account_id, limit + 1, offset),
        ).fetchall()
        phone = conn.execute(
            "SELECT id, reason, started_at, ring_s, talk_s, billed_ueur, outcome"
            " FROM phone_calls WHERE account_id = ? ORDER BY started_at DESC, id DESC LIMIT ? OFFSET ?",
            (account_id, limit + 1, offset),
        ).fetchall()
    finally:
        conn.close()
    more = len(calls) > limit or len(phone) > limit
    return {
        "calls": [{
            "id": r["id"], "mode": r["mode"], "started_at": r["started_at"], "ended_at": r["ended_at"],
            "duration_s": r["duration_s"],
            "agent_eur": _eur(r["billed_ueur"]),
            "free_eur": _eur(r["charged_free_ueur"]),
            "wallet_eur": _eur(r["charged_wallet_ueur"]),
            "phone_ring_s": r["sip_ring_s"], "phone_talk_s": r["sip_talk_s"],
            "phone_eur": _eur(r["sip_billed_ueur"]),
            "paid_eur": _eur(int(r["charged_wallet_ueur"] or 0) + int(r["sip_billed_ueur"] or 0)),
            "exempt": r["payer_category"] in FREE_PAYERS,
            "total_eur": _eur(int(r["billed_ueur"] or 0) + int(r["sip_billed_ueur"] or 0)),
            "end_reason": r["end_reason"],
        } for r in calls[:limit]],
        "phone_calls": [{
            "id": r["id"], "reason": r["reason"], "started_at": r["started_at"],
            "ring_s": r["ring_s"], "talk_s": r["talk_s"], "billed_eur": _eur(r["billed_ueur"]),
            "outcome": r["outcome"],
        } for r in phone[:limit]],
        "limit": limit,
        "offset": offset,
        "next_offset": offset + limit if more else None,
    }


# Payer, bei denen nichts abgebucht wird (Kundenpreis steht trotzdem in billed_ueur)
FREE_PAYERS = ("owner", "operator", "review")
SUMMARY_DAYS = (("today", 0), ("7d", 7), ("30d", 30))


def cost_summary(account_id: str, *, now: datetime | None = None, tz: str = "Europe/Berlin") -> dict:
    """Kundenpreis ("hätte gekostet") gegen tatsächlich bezahlt, für heute / 7 / 30 Tage.

    hätte gekostet = Gesprächskosten (call_ledger.billed_ueur, auch bei Owner/Gratis berechnet)
                     + SMS/Anrufe (phone_calls.billed_ueur; Telefonkosten in der Ledger-Zeile
                     sind dieselben Beträge und zählen nicht doppelt)
    bezahlt        = vom Guthaben (charged_wallet_ueur + phone_calls.billed_ueur)
    gratis         = aus den Gratis-Minuten (charged_free_ueur)
    "Heute" beginnt um Mitternacht in `tz`; 7/30 Tage sind die letzten 7/30 x 24 h."""
    now = now or datetime.now(UTC)
    try:
        zone = ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError):
        zone = ZoneInfo("Europe/Berlin")
    local = now.astimezone(zone)
    from datetime import timedelta  # noqa: PLC0415

    starts = {k: (datetime(local.year, local.month, local.day, tzinfo=zone).astimezone(UTC) if d == 0
                  else now - timedelta(days=d)) for k, d in SUMMARY_DAYS}
    conn = db.connect()
    try:
        out: dict = {}
        for k, start in starts.items():
            since = start.isoformat()
            c = conn.execute(
                "SELECT COUNT(*) AS n, COALESCE(SUM(duration_s), 0) AS s, COALESCE(SUM(billed_ueur), 0) AS b,"
                " COALESCE(SUM(charged_wallet_ueur), 0) AS w, COALESCE(SUM(charged_free_ueur), 0) AS f,"
                " COALESCE(SUM(CASE WHEN payer_category IN (?, ?, ?) THEN 1 ELSE 0 END), 0) AS x"
                " FROM call_ledger WHERE account_id = ? AND started_at >= ?",
                (*FREE_PAYERS, account_id, since)).fetchone()
            p = conn.execute("SELECT COALESCE(SUM(billed_ueur), 0) FROM phone_calls"
                             " WHERE account_id = ? AND started_at >= ?", (account_id, since)).fetchone()[0]
            out[k] = {"calls": int(c["n"]), "minutes": round(float(c["s"]) / 60, 1),
                      "would_cost_eur": _eur(int(c["b"]) + int(p)),
                      "paid_eur": _eur(int(c["w"]) + int(p)), "free_eur": _eur(int(c["f"])),
                      "exempt_calls": int(c["x"])}
    finally:
        conn.close()
    return out


# ----- Kontoseite (PR B): Nummer, Anrufregeln, Termine ------------------------------

PREF_MODES = ("always", "daily_budget")
MAX_CALLS_CAP = 10
DEFAULT_PREFS = {"mode": "always", "daily_budget_ueur": 0, "max_calls_per_day": 3,
                 "reasons": list(REASONS), "quiet_from": "21:00", "quiet_to": "08:00",
                 "tz": "Europe/Berlin", "enabled": False}
MAX_DAILY_BUDGET_UEUR = 100 * pricing.UEUR_PER_EUR   # 100 EUR/Tag Obergrenze der Eingabe
MAX_PENDING_SCHEDULED = 20
SCHEDULE_MIN_AHEAD_S = 60
SCHEDULE_MAX_AHEAD_DAYS = 366

_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
# Nach +49: Mobil/Festnetz, 7..13 Ziffern, erste Ziffer nie 0. Gesperrt: Mehrwert- und
# Auskunftsnummern 0900, 0137, 118xx (Produktentscheidung 18.10.), Service-Nummern 0180 (Produktentscheidung 19.10.).
_DE_E164 = re.compile(r"^\+49[1-9]\d{6,12}$")
_BLOCKED_PREFIXES = ("+49900", "+49137", "+49118", "+49180")


class PhoneError(ValueError):
    """Eingabe ungültig; str(e) ist der Grund für die API (kein Nummern-Klartext)."""


def normalize_phone(raw: str) -> str:
    """'+49 151 2345-678' / '0049…' -> '+491512345678'. Nur Deutschland (+49)."""
    s = re.sub(r"[\s\-/().]", "", str(raw or ""))
    if s.startswith("0049"):
        s = "+49" + s[4:]
    if not s.startswith("+"):
        raise PhoneError("only +49")
    if not s.startswith("+49"):
        raise PhoneError("only +49")
    if not _DE_E164.match(s):
        raise PhoneError("invalid number")
    if s.startswith(_BLOCKED_PREFIXES):
        raise PhoneError("number type not allowed")
    return s


def set_phone(account_id: str, raw: str) -> dict:
    """Nummer speichern (unbestätigt). Neue Nummer -> phone_verified_at = NULL;
    dieselbe Nummer noch einmal lässt die Bestätigung stehen."""
    e164 = normalize_phone(raw)
    with db._Tx() as conn:
        row = conn.execute("SELECT phone_e164 FROM accounts WHERE id = ?", (account_id,)).fetchone()
        if row is None:
            raise PhoneError("no account")
        if row["phone_e164"] != e164:
            conn.execute("UPDATE accounts SET phone_e164 = ?, phone_verified_at = NULL, updated_at = ?"
                         " WHERE id = ?", (e164, _now(), account_id))
    logger.info("[phone] number set %s", mask_phone(e164))
    return phone_state(account_id)


LANGS = ("de", "en")


def set_lang(account_id: str, lang: object) -> None:
    """UI-Sprache der Kontoseite merken (für SMS-Texte); alles andere wird ignoriert."""
    if lang in LANGS:
        with db._Tx() as conn:
            conn.execute("UPDATE accounts SET lang = ? WHERE id = ?", (lang, account_id))


def account_lang(account_id: str | None = None, *, e164: str | None = None) -> str | None:
    """Gemerkte Sprache des Kontos (per ID oder bestätigter Nummer), sonst None."""
    conn = db.connect()
    try:
        if account_id:
            row = conn.execute("SELECT lang FROM accounts WHERE id = ?", (account_id,)).fetchone()
        else:
            row = conn.execute("SELECT lang FROM accounts WHERE phone_e164 = ? ORDER BY updated_at DESC LIMIT 1",
                               (e164,)).fetchone()
    finally:
        conn.close()
    return row["lang"] if row and row["lang"] in LANGS else None


def phone_state(account_id: str) -> dict:
    conn = db.connect()
    try:
        row = conn.execute("SELECT phone_e164, phone_verified_at FROM accounts WHERE id = ?",
                           (account_id,)).fetchone()
    finally:
        conn.close()
    e164 = row["phone_e164"] if row else None
    return {"phone_masked": mask_phone(e164), "has_phone": bool(e164),
            "verified": bool(row and row["phone_verified_at"] and e164)}


def get_prefs(account_id: str) -> dict:
    conn = db.connect()
    try:
        row = conn.execute("SELECT * FROM call_prefs WHERE account_id = ?", (account_id,)).fetchone()
    finally:
        conn.close()
    p = dict(DEFAULT_PREFS)
    if row is not None:
        p.update(mode=row["mode"], daily_budget_ueur=int(row["daily_budget_ueur"]),
                 max_calls_per_day=int(row["max_calls_per_day"]),
                 reasons=[r for r in (row["reasons"] or "").split(",") if r in REASONS],
                 quiet_from=row["quiet_from"], quiet_to=row["quiet_to"], tz=row["tz"],
                 enabled=bool(row["enabled"]))
    return {"enabled": p["enabled"], "mode": p["mode"], "daily_budget_eur": pricing.ueur_to_eur(p["daily_budget_ueur"]),
            "max_calls_per_day": p["max_calls_per_day"], "max_calls_cap": MAX_CALLS_CAP,
            "reasons": p["reasons"], "reasons_all": list(REASONS),
            "quiet_from": p["quiet_from"], "quiet_to": p["quiet_to"], "tz": p["tz"]}


def save_prefs(account_id: str, data: dict) -> dict:
    """Ganze Regel ersetzen; jede Eingabe geprüft (PhoneError mit Feldname)."""
    if not isinstance(data, dict):
        raise PhoneError("object expected")
    mode = data.get("mode")
    if mode not in PREF_MODES:
        raise PhoneError("mode")
    try:
        budget = pricing.eur_to_ueur(float(data.get("daily_budget_eur", 0) or 0))
    except (TypeError, ValueError):
        raise PhoneError("daily_budget_eur") from None
    if budget < 0 or budget > MAX_DAILY_BUDGET_UEUR or (mode == "daily_budget" and budget <= 0):
        raise PhoneError("daily_budget_eur")
    n = data.get("max_calls_per_day")
    if isinstance(n, bool) or not isinstance(n, int) or not 1 <= n <= MAX_CALLS_CAP:
        raise PhoneError("max_calls_per_day")
    reasons = data.get("reasons")
    if not isinstance(reasons, list) or any(r not in REASONS for r in reasons):
        raise PhoneError("reasons")
    reasons = [r for r in REASONS if r in reasons]   # Reihenfolge fest, doppelte weg
    qf, qt = data.get("quiet_from"), data.get("quiet_to")
    if not (isinstance(qf, str) and _HHMM.match(qf)) or not (isinstance(qt, str) and _HHMM.match(qt)):
        raise PhoneError("quiet hours")
    enabled = data.get("enabled", False)   # fehlt = aus: nie stillschweigend einschalten
    if not isinstance(enabled, bool):
        raise PhoneError("enabled")
    tz = data.get("tz") or "Europe/Berlin"
    try:
        if not isinstance(tz, str) or len(tz) > 64:
            raise ZoneInfoNotFoundError(tz)
        ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError):
        raise PhoneError("tz") from None
    with db._Tx() as conn:
        conn.execute(
            "INSERT INTO call_prefs (account_id, mode, daily_budget_ueur, max_calls_per_day, reasons,"
            " quiet_from, quiet_to, tz, updated_at, enabled) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(account_id) DO UPDATE SET mode=excluded.mode,"
            " daily_budget_ueur=excluded.daily_budget_ueur, max_calls_per_day=excluded.max_calls_per_day,"
            " reasons=excluded.reasons, quiet_from=excluded.quiet_from, quiet_to=excluded.quiet_to,"
            " tz=excluded.tz, updated_at=excluded.updated_at, enabled=excluded.enabled",
            (account_id, mode, budget, n, ",".join(reasons), qf, qt, tz, _now(), int(enabled)),
        )
    return get_prefs(account_id)


def _parse_at(raw: object, now: datetime | None = None) -> str:
    now = now or datetime.now(UTC)
    if not isinstance(raw, str) or len(raw) > 40:
        raise PhoneError("at")
    try:
        at = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        raise PhoneError("at") from None
    if at.tzinfo is None:
        raise PhoneError("at needs timezone")
    at = at.astimezone(UTC)
    delta = (at - now).total_seconds()
    if delta < SCHEDULE_MIN_AHEAD_S:
        raise PhoneError("at must be in the future")
    if delta > SCHEDULE_MAX_AHEAD_DAYS * 86400:
        raise PhoneError("at too far ahead")
    return at.replace(microsecond=0).isoformat()


def list_scheduled(account_id: str) -> list[dict]:
    """Offene Termine (pending/claimed) des Kontos, früheste zuerst."""
    conn = db.connect()
    try:
        rows = conn.execute(
            "SELECT id, at, reason, status FROM scheduled_calls WHERE account_id = ?"
            " AND status IN ('pending', 'claimed') ORDER BY at ASC, id ASC LIMIT ?",
            (account_id, MAX_PENDING_SCHEDULED),
        ).fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows]


def add_scheduled(account_id: str, at_raw: object, *, now: datetime | None = None) -> dict:
    """Termin nur speichern (gewählt wird erst mit der Telefonie-Phase)."""
    at = _parse_at(at_raw, now)
    ts = _now()
    with db._Tx() as conn:
        n = conn.execute("SELECT COUNT(*) FROM scheduled_calls WHERE account_id = ? AND status = 'pending'",
                         (account_id,)).fetchone()[0]
        if n >= MAX_PENDING_SCHEDULED:
            raise PhoneError("too many scheduled calls")
        cur = conn.execute(
            "INSERT INTO scheduled_calls (account_id, at, reason, status, created_at, updated_at)"
            " VALUES (?, ?, 'scheduled', 'pending', ?, ?)", (account_id, at, ts, ts))
        sid = int(cur.lastrowid)
    return {"id": sid, "at": at, "reason": "scheduled", "status": "pending"}


def cancel_scheduled(account_id: str, sid: int) -> bool:
    """Nur eigene, noch offene Termine. False = unbekannt/fremd/nicht mehr offen."""
    with db._Tx() as conn:
        cur = conn.execute(
            "UPDATE scheduled_calls SET status = 'cancelled', updated_at = ? WHERE id = ?"
            " AND account_id = ? AND status = 'pending'", (_now(), int(sid), account_id))
        return cur.rowcount == 1
