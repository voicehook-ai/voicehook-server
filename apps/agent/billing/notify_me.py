"""Agent meldet sich: erst SMS mit Einmal-Link, Anruf nur als Nachfass (Produktentscheidung 19.10.2026).

Ablauf notify_me(account, room, reason, message):
  1. Dieselben Konto-Regeln wie call_me (Freigabe, bestätigte Nummer, Anlass, Ruhezeit,
     Cooldown, Anrufe/Tag zählen auch SMS, Tagesbudget, nur Guthaben).
  2. SMS vom Absender VOICEHOOK_SMS_SENDER_ID (Default 'voicehookAI', max 11 Zeichen) an die
     eigene, bestätigte Nummer: Anlass, Nachricht, Link /account?l=<token>, 4-stellige PIN.
  3. Link: einmal einlösbar, LINK_TTL_S (10 min) gültig, nur per POST aus der Seite (Link-
     Vorschauen von Messengern lösen ihn nicht ein), nur angemeldet als dieses Konto ODER mit
     der PIN (5 Versuche, dann verbrannt), nur solange der Call noch läuft.
  4. Nicht eingelöst nach FALLBACK_S (10 min): Anruf über call_me (followup: vom Mindestabstand ausgenommen,
     zählt aber gegen das Tageslimit der Anrufe), höchstens FALLBACK_PER_DAY (1) je Konto und Tag; ohne
     angeschlossenen Wähler endet der still mit not_available.

SMS-Versand steckbar (set_sms_sender); ohne Sender why='not_available'. Datenschutz: Nummer,
PIN, Token und Nachricht nie im Log; Token und PIN nur als Hash in call_links.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import logging
import os
import re
import secrets
import time
from datetime import UTC, datetime
from typing import Protocol

from . import call_me, db, phone, pricing

logger = logging.getLogger("voicehook.notify_me")

LINK_TTL_S = 600
# Entscheidung Team 08.12. (Karte XXXXXXXX), nach Inhabers Vorgabe vom 07.12. (sinngemäß: Anruf frühestens 10
# Minuten nach der letzten SMS): der Rückfall-Anruf kommt nach 10 Minuten, nicht nach 2, und höchstens EINMAL
# je Konto und Tag (Ortszeit des Kontos). Vorher hing an jeder nicht eingelösten oder gescheiterten SMS ein
# Anruf, am Tageslimit vorbei (Sicherheitsblick ein Agent #1070).
FALLBACK_S = 600
FALLBACK_PER_DAY = 1
PIN_ATTEMPTS = 5
MESSAGE_MAX = 120          # SMS bleibt kurz (eine bis zwei Teile)
# Produktentscheidung 07.12. (im Call, über ein Agent und ein Agent): "maximal 2 SMS PRO TAG insgesamt (nicht pro Vorgang) ...
# sonst schickt ein Agent 30 SMS am Tag, zu teuer". Fest im Code, je Konto und Tag in der Ortszeit des
# Kontos, unabhängig von max_calls_per_day. Danach ist der Anruf dran, keine weitere SMS.
SMS_PER_DAY = 2
SMS_LIMIT_WHY = "sms_daily_limit"
# Sicherheitsblick ein Agent #1069 (07.12.): seit SMS und Anrufe getrennt zählen, zählt eine GESCHEITERTE SMS nirgends
# mehr; nur Abstand und Budget bremsen. Deshalb ein eigener Deckel für Versuche, gesendet oder gescheitert.
# Fest im Code wie SMS_PER_DAY, je Konto und Tag in der Ortszeit des Kontos, Ablehnung mit Grund und Zeitpunkt.
SMS_ATTEMPTS_PER_DAY = 5
SMS_ATTEMPTS_WHY = "sms_attempt_limit"
SENDER_ID_ENV = "VOICEHOOK_SMS_SENDER_ID"
DEFAULT_SENDER_ID = "voicehookAI"
SMS_EST_USD_ENV = "VOICEHOOK_SMS_EST_USD"
DEFAULT_SMS_EST_USD = 0.10
REASON_TEXT = {"de": {"done": "Aufgabe fertig", "blocked": "hängt fest", "decision": "Entscheidung nötig"},
               "en": {"done": "task done", "blocked": "stuck", "decision": "decision needed"}}


class SmsSender(Protocol):
    async def send(self, e164: str, text: str, sender_id: str) -> float:
        """Versenden; Rückgabe = Einkaufspreis in USD (Schätzung reicht). Fehler -> Exception."""
        ...


_sms: SmsSender | None = None
_fallbacks: dict[int, asyncio.Task] = {}


# Test-Konten für das Regressions-Gate vor dem Deploy (Auftrag Inhaber über ein Agent, Plan Team 08.12.): Für genau
# diese Konto-IDs (Komma-Liste, exakter Vergleich) wird die SMS NICHT an den Anbieter gegeben und NICHT
# gebucht; die Antwort ist sms_sent mit test: true. Alles davor läuft echt: Grund, Text-Prüfung, Kontoregeln
# (check), eigene Nummer, Einmal-Link. Kein Nachfass-Anruf. Leer oder ungesetzt: niemand, Verhalten wie immer.
SMS_TEST_ACCOUNTS_ENV = "VOICEHOOK_SMS_TEST_ACCOUNTS"


def _test_accounts() -> set[str]:
    return {a.strip() for a in os.environ.get(SMS_TEST_ACCOUNTS_ENV, "").split(",") if a.strip()}


# Auflage #1120: die Variable darf in die Prod-.env (das Gate läuft dort), deshalb zählt ein eingetragenes
# Konto NUR, wenn seine Mail auf diese Test-Domain endet. Ein Tippfehler oder ein echtes Konto in der Liste
# bekommt weiter echte SMS; das wird laut geloggt, ohne ID.
TEST_MAIL_DOMAIN = "@voicehook.invalid"


def is_test_account(account_id: str | None) -> bool:
    if not account_id or account_id not in _test_accounts():
        return False
    try:
        row = db.account(account_id)
        mail = str((row["email"] if row is not None else "") or "").strip().lower()
    except Exception as e:  # noqa: BLE001  im Zweifel echtes Konto: echte SMS, nie stilles Schlucken
        logger.warning("[notify] test-konto: prüfung fehlgeschlagen (%s), behandelt als echtes konto", type(e).__name__)
        return False
    if mail.endswith(TEST_MAIL_DOMAIN):
        return True
    logger.warning("[notify] test-konto: eingetragenes konto ist kein test-konto (mail nicht %s), ignoriert",
                   TEST_MAIL_DOMAIN)
    return False


def test_mode() -> bool:
    """Ist auf dieser Instanz überhaupt ein Test-Konto eingetragen? Für GET /api/version (sms_test), damit
    das Gate VOR dem ersten Aufruf weiß, ob es die SMS-Prüfung fahren darf. Nie eine Konto-ID."""
    return bool(_test_accounts())


def set_sms_sender(s: SmsSender | None) -> None:
    global _sms
    _sms = s


def sms_available() -> bool:
    return _sms is not None


def sender_id() -> str:
    v = (os.environ.get(SENDER_ID_ENV) or DEFAULT_SENDER_ID).strip()
    return v if 1 <= len(v) <= 11 and v.replace(" ", "").isalnum() else DEFAULT_SENDER_ID


def sms_est_usd() -> float:
    try:
        v = float(os.environ.get(SMS_EST_USD_ENV, "") or DEFAULT_SMS_EST_USD)
    except ValueError:
        return DEFAULT_SMS_EST_USD
    return v if v > 0 else DEFAULT_SMS_EST_USD


def _h(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


def _base() -> str:
    return os.environ.get("VOICEHOOK_PUBLIC_URL", "https://voicehook.ai").rstrip("/")


def check(account_id: str | None, reason: str, *, now: datetime | None = None) -> str | None:
    now = now or datetime.now(UTC)
    if not call_me.flag_on():
        return "disabled"
    test = is_test_account(account_id)
    if _sms is None and not test:
        return "not_available"
    why, prefs, spent = call_me.account_rules(account_id, reason, now, sms=True)   # Tageslimit der Anrufe gilt hier nicht
    if why is not None:
        return why
    if test:   # Gate-Konto: nichts wird gesendet oder gebucht, also zählen weder Tagesdeckel noch Guthaben
        return None
    if sms_today(account_id, prefs, now) >= SMS_PER_DAY:
        return SMS_LIMIT_WHY
    if sms_attempts_today(account_id, prefs, now) >= SMS_ATTEMPTS_PER_DAY:
        return SMS_ATTEMPTS_WHY
    est = pricing.charge_ueur(sms_est_usd(), phone.MODE)
    if prefs.get("mode") == "daily_budget" and int(prefs["daily_budget_ueur"]) - spent < est:
        return "daily_budget"
    if not phone.can_afford(account_id, est + 1):
        return "insufficient"
    return None


def sms_today(account_id: str, prefs: dict, now: datetime) -> int:
    """Vom Agenten ausgelöste, gesendete SMS dieses Kontos seit Mitternacht in der Ortszeit des Kontos."""
    since = call_me._local_midnight_utc(prefs, now)
    conn = db.connect()
    try:
        return int(conn.execute(
            "SELECT COUNT(*) FROM phone_calls WHERE account_id = ? AND started_at >= ? AND outcome = 'sms_sent'",
            (account_id, since)).fetchone()[0])
    finally:
        conn.close()


def sms_attempts_today(account_id: str, prefs: dict, now: datetime) -> int:
    """Alle SMS-Versuche dieses Kontos seit Mitternacht in der Ortszeit des Kontos, gesendet oder gescheitert.

    Gezählt werden die Call-Links nach ihrer Anlagezeit (Sicherheitsblick Bodo #1070, Hinweis 2). Der Link
    entsteht VOR dem Versand, die Abrechnungszeile erst danach. Vorher zählte nur, wer eine nachgetragene
    Abrechnungszeile hatte: stürzte der Prozess zwischen Versand und Buchung ab oder warf die Buchung, war
    die SMS draußen und zählte nicht. Links von heute sind immer noch da (_new_link löscht erst, was länger
    als einen Tag abgelaufen ist)."""
    since = datetime.fromisoformat(call_me._local_midnight_utc(prefs, now)).timestamp()
    conn = db.connect()
    try:
        return int(conn.execute("SELECT COUNT(*) FROM call_links WHERE account_id = ? AND created_at >= ?",
                                (account_id, since)).fetchone()[0])
    finally:
        conn.close()


def refusal(account_id: str | None, why: str, *, now: datetime | None = None) -> dict:
    """Antwort einer Ablehnung. Beim Tagesdeckel für SMS mit dem nächsten erlaubten Zeitpunkt (Beginn des
    nächsten Tages in der Zeitzone des Kontos, mit Offset) und dem Hinweis, dass jetzt der Anruf dran ist:
    der Agent soll wissen, wann und wie es weitergeht, nichts passiert still."""
    out = {"status": "refused", "why": why}
    if why == SMS_LIMIT_WHY and account_id:
        from datetime import timedelta  # noqa: PLC0415
        from zoneinfo import ZoneInfo  # noqa: PLC0415

        now = now or datetime.now(UTC)
        prefs = call_me._prefs_row(account_id)
        try:
            tz = ZoneInfo(prefs.get("tz") or "Europe/Berlin")
        except Exception:  # noqa: BLE001
            tz = ZoneInfo("Europe/Berlin")
        nxt = datetime.fromisoformat(call_me._local_midnight_utc(prefs, now)).astimezone(tz) + timedelta(days=1)
        out.update({"retry_at": nxt.isoformat(), "sms_per_day": SMS_PER_DAY,
                    "hint": "No more SMS today for this account. If the person is still needed, a phone "
                            "call is the next step, not another SMS."})
    elif why == SMS_ATTEMPTS_WHY and account_id:
        from datetime import timedelta  # noqa: PLC0415
        from zoneinfo import ZoneInfo  # noqa: PLC0415

        now = now or datetime.now(UTC)
        prefs = call_me._prefs_row(account_id)
        try:
            tz = ZoneInfo(prefs.get("tz") or "Europe/Berlin")
        except Exception:  # noqa: BLE001
            tz = ZoneInfo("Europe/Berlin")
        nxt = datetime.fromisoformat(call_me._local_midnight_utc(prefs, now)).astimezone(tz) + timedelta(days=1)
        # Review #1070: nichts behaupten, was nicht gezählt ist. Gezählt sind alle Versuche und die
        # gesendeten; die Differenz ist die Zahl der nicht gesendeten (gescheitert oder am Guthaben gehängt).
        attempts, sent = sms_attempts_today(account_id, prefs, now), sms_today(account_id, prefs, now)
        out.update({"retry_at": nxt.isoformat(), "sms_attempts_per_day": SMS_ATTEMPTS_PER_DAY,
                    "attempts_today": attempts, "sent_today": sent, "not_sent_today": max(0, attempts - sent),
                    "hint": "The daily limit of SMS attempts for this account is reached (sent and not sent "
                            "count together). Another attempt today is refused; tell the person another way "
                            "or wait until retry_at."})
    elif why in ("daily_limit", "cooldown") and account_id:
        # Live 07.12. (ein Agent): die Antwort war {refused, daily_limit} ohne Zeitpunkt; der Agent erfuhr nicht, wann
        # es wieder geht. Das Tageslimit des Kontos zählt nur Anrufe (call_me._today); eine SMS trifft es nicht
        # mehr, der Zweig bleibt für den Anruf-Weg und als Auskunft, falls er doch greift.
        from datetime import timedelta  # noqa: PLC0415
        from zoneinfo import ZoneInfo  # noqa: PLC0415

        now = now or datetime.now(UTC)
        prefs = call_me._prefs_row(account_id)
        if why == "daily_limit":
            try:
                tz = ZoneInfo(prefs.get("tz") or "Europe/Berlin")
            except Exception:  # noqa: BLE001
                tz = ZoneInfo("Europe/Berlin")
            nxt = datetime.fromisoformat(call_me._local_midnight_utc(prefs, now)).astimezone(tz) + timedelta(days=1)
            out.update({"retry_at": nxt.isoformat(), "calls_per_day": int(prefs.get("max_calls_per_day") or 1),
                        "hint": "The account's daily limit of phone calls is reached. The owner sets this limit "
                                "on the account page. SMS have their own limit."})
        else:
            _n, _spent, last = call_me._today(account_id, prefs, now)
            with contextlib.suppress(TypeError, ValueError):
                out.update({"retry_at": (datetime.fromisoformat(last)
                                         + timedelta(seconds=call_me.COOLDOWN_S)).isoformat(),
                            "hint": f"At most one contact every {call_me.COOLDOWN_S // 60} minutes per account."})
    return out


# Sicherheitsblick ein Agent (H3, 07.12.): die SMS kann jetzt ohne laufenden Call ausgelöst werden. Ein über
# fremden Text manipulierter Agent soll den Inhaber nicht per SMS auf eine fremde Seite oder Nummer lenken.
# Der einzige Link in der SMS ist unser eigener. Abgelehnt mit Grund, nie still gekürzt.
# Adresse: http(s), www, wort.tld; dazu verschleiert mit Klammern um den Punkt ("beispiel[.]de",
# "beispiel(.)com") und mit Leerraum um den Punkt, dann aber nur vor einer gängigen, klein geschriebenen
# Endung ("beispiel . de"): ein normaler Satzanfang nach einem Punkt ("Fertig. Es bleibt ...") ist keine Adresse.
_TLD = r"(?:de|com|net|org|io|ai|eu|at|ch|info|app|dev|me|co|ru|cn|xyz|link|to|ly|uk|us|fr|nl|pl)"
_LINK_RX = re.compile(
    r"\b(?:[Hh][Tt][Tt][Pp][Ss]?://|[Ww][Ww][Ww]\.)"
    r"|\b[\w-]+\.[A-Za-z]{2,}\b"
    r"|\b[\w-]+\s*[\[(]\.[\])]\s*[A-Za-z]{2,}\b"
    r"|\b[\w-]+\s+\.\s*" + _TLD + r"\b|\b[\w-]+\s*\.\s+" + _TLD + r"\b")
# 5 und mehr Ziffern, auch mit bis zu drei Trennzeichen dazwischen: Leerraum . / - _ + ( ) und Gedankenstriche
_DIGITS_RX = re.compile(r"\d(?:[\s./\-_+()\u2013\u2014]{0,3}\d){4,}")


def _clean(message: str | None) -> str:
    m = " ".join(str(message or "").split())
    if len(m) > MESSAGE_MAX:
        raise ValueError("message too long")
    # Der Grund nennt das getroffene Stück und sagt, wie es geht (Review #1055: bei "relay.py" riet der
    # Agent sonst). Das Stück steht nur in der Antwort an den Agenten, nie im Log.
    hit = _LINK_RX.search(m)
    if hit:
        raise ValueError(
            f"message must not contain a link, web address or file name with a dot: found \"{hit.group(0).strip()}\". "
            "Write it without the dot (\"relay py\", \"the report\") or leave it out; the SMS already carries "
            "the link into the call.")
    hit = _DIGITS_RX.search(m)
    if hit:
        raise ValueError(
            f"message must not contain 5 or more digits in a row: found \"{hit.group(0).strip()}\". Write long "
            "numbers in words (\"ten thousand lines\") or leave them out; no phone numbers or codes in the SMS text.")
    return m


def sms_lang(account_id: str | None, room: str = "") -> str:
    """Konto-Sprache (Kontoseite), sonst Sprache des Calls, sonst en (19.10.)."""
    from .. import agent_call  # noqa: PLC0415

    return phone.account_lang(account_id) or (agent_call.room_lang(room) if room else None) or "en"


def sms_text(reason: str, message: str, token: str, pin: str, lang: str = "de") -> str:
    body = f" {message}" if message else ""
    url = f"{_base()}/account?l={token}"
    if lang == "en":
        return f"voicehook: Your agent needs you ({REASON_TEXT['en'].get(reason, reason)}).{body} {url} PIN {pin}, valid 10 min."
    return f"voicehook: Dein Agent meldet sich ({REASON_TEXT['de'].get(reason, reason)}).{body} {url} PIN {pin}, 10 min gültig."


def _new_link(account_id: str, room: str, now: float) -> tuple[int, str, str]:
    token, pin = secrets.token_urlsafe(18), f"{secrets.randbelow(10000):04d}"
    with db._Tx() as conn:
        conn.execute("DELETE FROM call_links WHERE expires_at < ?", (now - 86400,))
        cur = conn.execute(
            "INSERT INTO call_links (token_hash, account_id, room, pin_hash, created_at, expires_at)"
            " VALUES (?, ?, ?, ?, ?, ?)", (_h(token), account_id, room, _h(pin), now, now + LINK_TTL_S))
        return int(cur.lastrowid), token, pin


async def notify_me(account_id: str | None, *, room: str, reason: str, message: str | None = None,
                    fallback: bool = True) -> dict:
    """-> {'status': 'refused', 'why'} | {'status': 'sms_sent'|'sms_failed'|'insufficient',
    'phone_call_id', 'billed_eur', 'link_valid_s', 'fallback_call_in_s'}."""
    if reason not in call_me.AGENT_REASONS:
        raise ValueError("reason")
    msg = _clean(message)
    lock = call_me._locks.setdefault(account_id or "", asyncio.Lock())
    async with lock:
        why = check(account_id, reason)
        if why is not None:
            logger.info("[notify] refused reason=%s why=%s", reason, why)
            return refusal(account_id, why)
        e164 = call_me._own_number(account_id)
        sender = _sms
        test = is_test_account(account_id)
        if e164 is None or (sender is None and not test):
            return {"status": "refused", "why": "no_phone" if e164 is None else "not_available"}
        link_id, token, pin = _new_link(account_id, room, time.time())
        if test:   # Gate-Konto: Text wird gebaut (Fehler dort fallen auf), aber nie gesendet und nie gebucht
            sms_text(reason, msg, token, pin, sms_lang(account_id, room))
            logger.info("[notify] test-konto: sms nicht gesendet, nicht gebucht reason=%s", reason)
            return {"status": "sms_sent", "test": True, "phone_call_id": None, "billed_eur": 0.0,
                    "link_valid_s": LINK_TTL_S}
        try:
            usd = float(await asyncio.wait_for(sender.send(e164, sms_text(reason, msg, token, pin, sms_lang(account_id, room)), sender_id()),
                                               timeout=30))
            outcome = "sms_sent"
        except Exception as e:  # noqa: BLE001
            logger.warning("[notify] sms failed: %s", type(e).__name__)
            usd, outcome = 0.0, "sms_failed"
        booked = phone.book_phone_minutes(account_id, room=room, reason=reason, ring_s=0, talk_s=0,
                                          usd_est=max(0.0, usd), outcome=outcome)
        with db._Tx() as conn:
            conn.execute("UPDATE call_links SET phone_call_id = ? WHERE id = ?", (booked["phone_call_id"], link_id))
    status = "insufficient" if booked["status"] == "insufficient" else outcome
    out = {"status": status, "phone_call_id": booked["phone_call_id"],
           "billed_eur": pricing.ueur_to_eur(booked["billed_ueur"]), "link_valid_s": LINK_TTL_S}
    if status != "sms_sent":
        _burn(link_id)
    if fallback:   # auch nach fehlgeschlagener SMS: dann ist der Anruf der einzige Weg
        out["fallback_call_in_s"] = FALLBACK_S
        _fallbacks[link_id] = asyncio.get_running_loop().create_task(
            _fallback(link_id, account_id, room, reason, msg))
        logger.info("[notify] fallback geplant link=%d in_s=%d wartend=%d", link_id, int(FALLBACK_S),
                    pending_fallbacks())
    return out


async def _fallback(link_id: int, account_id: str, room: str, reason: str, msg: str) -> None:
    try:
        await asyncio.sleep(FALLBACK_S)
        if _redeemed(link_id):
            return
        if not _claim_fallback(link_id, account_id):
            logger.info("[notify] fallback nicht ausgelöst grund=rueckfall_tageslimit link=%d je_tag=%d", link_id,
                        FALLBACK_PER_DAY)
            return
        res = await call_me.call_me(account_id, room=room, reason=reason, message=msg, followup=True)
        logger.info("[notify] fallback call link=%d status=%s", link_id, res.get("status"))
    except asyncio.CancelledError:
        pass
    except Exception as e:  # noqa: BLE001
        logger.warning("[notify] fallback failed: %s", type(e).__name__)
    finally:
        _fallbacks.pop(link_id, None)


def pending_fallbacks() -> int:
    """Zahl der Rückfall-Anrufe, die gerade warten (nur im Speicher dieses Prozesses). Für den Deploy: ein
    Neustart lässt sie ausfallen, also vorher nachsehen (Team 08.12., wie bei der Leiter)."""
    return sum(1 for t in _fallbacks.values() if not t.done())


def _claim_fallback(link_id: int, account_id: str, *, now: datetime | None = None) -> bool:
    """Den einen Rückfall-Anruf des Tages für dieses Konto beanspruchen. In einer Transaktion: zählen, wie viele
    Links dieses Kontos seit lokaler Mitternacht schon einen Rückfall ausgelöst haben, und nur darunter diesen
    Link markieren. Steht in der Datenbank, übersteht also einen Neustart. True = dieser Link darf anrufen."""
    now = now or datetime.now(UTC)
    since = datetime.fromisoformat(call_me._local_midnight_utc(call_me._prefs_row(account_id), now)).timestamp()
    with db._Tx() as conn:
        n = conn.execute("SELECT COUNT(*) FROM call_links WHERE account_id = ? AND fallback_at >= ?",
                         (account_id, since)).fetchone()[0]
        if int(n) >= FALLBACK_PER_DAY:
            return False
        conn.execute("UPDATE call_links SET fallback_at = ? WHERE id = ?", (now.timestamp(), link_id))
        return True


def _redeemed(link_id: int) -> bool:
    conn = db.connect()
    try:
        row = conn.execute("SELECT used_at, attempts FROM call_links WHERE id = ?", (link_id,)).fetchone()
    finally:
        conn.close()
    return bool(row and row["used_at"] and row["attempts"] < PIN_ATTEMPTS)


def _burn(link_id: int) -> None:
    with db._Tx() as conn:
        conn.execute("UPDATE call_links SET used_at = ?, attempts = ? WHERE id = ? AND used_at IS NULL",
                     (time.time(), PIN_ATTEMPTS, link_id))


class LinkError(Exception):
    """str(e) = Grund für die API: expired | wrong_pin | pin_required | call_ended."""


def redeem(token: str, *, account_id: str | None, pin: str | None, now: float | None = None) -> str:
    """Link einlösen -> Beitritts-URL des Calls. Einmalig; danach expired."""
    now = time.time() if now is None else now
    if not isinstance(token, str) or not 10 <= len(token) <= 64:
        raise LinkError("expired")
    err, link_id, room = None, 0, ""
    with db._Tx() as conn:   # Fehler erst nach COMMIT werfen: Fehlversuche müssen zählen
        row = conn.execute("SELECT * FROM call_links WHERE token_hash = ?", (_h(token),)).fetchone()
        if row is None or row["used_at"] or float(row["expires_at"]) <= now:
            err = "expired"
        elif account_id != row["account_id"] and not pin:
            err = "pin_required"
        elif account_id != row["account_id"] and not hmac.compare_digest(_h(str(pin)), row["pin_hash"]):
            n = int(row["attempts"]) + 1
            conn.execute("UPDATE call_links SET attempts = ?, used_at = CASE WHEN ? >= ? THEN ? END"
                         " WHERE id = ?", (n, n, PIN_ATTEMPTS, now, row["id"]))
            err = "expired" if n >= PIN_ATTEMPTS else "wrong_pin"
        elif not db.room_wallet(row["room"]) and not _unopened_own(row["room"], row["account_id"], now):
            err = "call_ended"
        else:
            cur = conn.execute("UPDATE call_links SET used_at = ? WHERE id = ? AND used_at IS NULL",
                               (now, row["id"]))
            err = None if cur.rowcount == 1 else "expired"
            link_id, room = int(row["id"]), row["room"]
    if err:
        raise LinkError(err)
    task = _fallbacks.pop(link_id, None)
    if task is not None:
        task.cancel()
    logger.info("[notify] link redeemed id=%d", link_id)
    return join_url(room)


def _unopened_own(room: str, account_id: str, now: float) -> bool:
    """SMS vor dem Beitritt (Produktentscheidung 07.12.): der Link führt in einen create_call-Raum, den noch
    niemand geöffnet hat. Gültig nur, solange der Raum nicht verfallen ist und dem Konto des
    Links gehört; das Öffnen selbst läuft danach wie bei jedem create_call-Link (Zahler aus der
    Anfrage des Öffnenden, agent_call.before_human_join)."""
    from .. import agent_call  # noqa: PLC0415

    st = agent_call.creator_state(room, now=now)
    return st is not None and st == (account_id, "not_opened")


def join_url(room: str) -> str:
    from .. import agent_call  # noqa: PLC0415
    from ..tokens import mint_invite  # noqa: PLC0415

    if agent_call.is_agent_call(room):
        return agent_call.link(room, "de", "h")
    return f"{_base()}/r/{room}?invite={mint_invite(room, 3600)}"


__all__ = ["notify_me", "redeem", "LinkError", "set_sms_sender", "sms_available", "sms_text", "check"]
