"""Abnahme-Konto für die SMS-Prüfung R1 des Regressions-Gates vorbereiten (Entscheidung Team 08.12., Weg B).

R1 prüft vor jedem Deploy den echten Weg "SMS ohne Call" mit dem Abnahme-Konto (Mail @voicehook.invalid).
Dafür braucht das Konto eine eigene, bestätigte Nummer und die SMS-Freigabe in den Kontoregeln. Gesendet wird
nie: billing/notify_me.py VOICEHOOK_SMS_TEST_ACCOUNTS nimmt nur dieses Konto, und es hat kein Guthaben.

Die Nummer ist fest und KEIN Argument: +491713920000, aus dem Mobilfunk-Block "(0)171 39200 00 bis 99", den die
Bundesnetzagentur für Medienproduktionen "dauerhaft keinem Teilnehmer" zuteilt
(https://bundesnetzagentur.de/DE/Fachthemen/Telekommunikation/Nummerierung/DramaNumbers/artikel.html; an der
Quelle gegengeprüft von Team 08.12.).

Aufruf nur über `voicehook-release abnahme-konto setzen|zurueck` (Regel Bodo: eigene Programme auf der Box nur
aus dem Release). Auflagen Prod-DB-Write: Sicherung der Datenbank vorher, genau EIN Konto (sonst Abbruch ohne
Schreiben), Zurücklesen, Rückweg `zurueck`. Ausgabe nur ja/nein je Feld, nie Nummer, Konto oder Mail.
Exit: 0 ok, 1 Zurücklesen falsch, 2 kein oder mehr als ein Abnahme-Konto / falscher Aufruf.
"""

from __future__ import annotations

import sqlite3
import sys
from datetime import UTC, datetime
from pathlib import Path

from .billing import db, phone

TEST_DOMAIN = "@voicehook.invalid"
NUMMER = "+491713920000"   # BNetzA "Drama Numbers", Mobilfunk-Block (0)171 39200 00 bis 99, nie zugeteilt
PREFS = {"enabled": True, "mode": "always", "daily_budget_eur": 0, "max_calls_per_day": 1,
         "reasons": ["done", "blocked", "decision"], "quiet_from": "00:00", "quiet_to": "00:00",
         "tz": "Europe/Berlin"}


def _konto(conn: sqlite3.Connection) -> str | None:
    rows = conn.execute("SELECT id FROM accounts WHERE lower(trim(email)) LIKE ?", ("%" + TEST_DOMAIN,)).fetchall()
    return rows[0][0] if len(rows) == 1 else None


def _anzahl(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT COUNT(*) FROM accounts WHERE lower(trim(email)) LIKE ?",
                        ("%" + TEST_DOMAIN,)).fetchone()[0]


def sicherung(stamp: str | None = None) -> Path:
    """Kopie der Kontendatenbank neben dem Original (Online-Backup von SQLite, konsistent bei laufendem
    Server), Rechte 600. Rückgabe: Pfad der Kopie."""
    src = db.db_path()
    stamp = stamp or datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    dst = src.with_name(f"{src.stem}.vor-abnahme-konto-{stamp}{src.suffix}")
    a, b = sqlite3.connect(str(src)), sqlite3.connect(str(dst))
    try:
        a.backup(b)
    finally:
        a.close()
        b.close()
    dst.chmod(0o600)
    return dst


def stand(acc: str) -> dict[str, bool]:
    st, pr = phone.phone_state(acc), phone.get_prefs(acc)
    return {"nummer": st["has_phone"], "bestaetigt": st["verified"], "sms_frei": bool(pr["enabled"]),
            "nummer_ist_bnetza": _nummer(acc) == NUMMER}


def _nummer(acc: str) -> str | None:
    conn = db.connect()
    try:
        row = conn.execute("SELECT phone_e164 FROM accounts WHERE id = ?", (acc,)).fetchone()
    finally:
        conn.close()
    return row[0] if row else None


def setzen() -> int:
    conn = db.connect()
    try:
        n = _anzahl(conn)
        acc = _konto(conn)
    finally:
        conn.close()
    if acc is None:
        print(f"!! abnahme-konto: {n} Konten mit {TEST_DOMAIN}, erwartet genau 1; nichts geschrieben", file=sys.stderr)
        return 2
    kopie = sicherung()
    print(f"sicherung: {kopie.name}")
    phone.set_phone(acc, NUMMER)
    with db._Tx() as c:
        cur = c.execute("UPDATE accounts SET phone_verified_at = ?, updated_at = ? WHERE id = ? AND phone_e164 = ?",
                        (datetime.now(UTC).isoformat(), datetime.now(UTC).isoformat(), acc, NUMMER))
        if cur.rowcount != 1:
            raise RuntimeError(f"abnahme-konto: {cur.rowcount} Zeilen statt 1, zurückgerollt")
    phone.save_prefs(acc, PREFS)
    s = stand(acc)
    print("stand: " + " ".join(f"{k}={'ja' if v else 'nein'}" for k, v in s.items()))
    return 0 if all(s.values()) else 1


def zurueck() -> int:
    """Rückweg: Nummer und Bestätigung leeren, SMS-Freigabe aus. Die Sicherung von `setzen` bleibt liegen."""
    conn = db.connect()
    try:
        n = _anzahl(conn)
        acc = _konto(conn)
    finally:
        conn.close()
    if acc is None:
        print(f"!! abnahme-konto: {n} Konten mit {TEST_DOMAIN}, erwartet genau 1; nichts geschrieben", file=sys.stderr)
        return 2
    print(f"sicherung: {sicherung().name}")
    with db._Tx() as c:
        cur = c.execute("UPDATE accounts SET phone_e164 = NULL, phone_verified_at = NULL, updated_at = ? WHERE id = ?",
                        (datetime.now(UTC).isoformat(), acc))
        if cur.rowcount != 1:
            raise RuntimeError(f"abnahme-konto: {cur.rowcount} Zeilen statt 1, zurückgerollt")
    phone.save_prefs(acc, {**PREFS, "enabled": False})
    s = stand(acc)
    print("stand: " + " ".join(f"{k}={'ja' if v else 'nein'}" for k, v in s.items()))
    return 0 if not (s["nummer"] or s["bestaetigt"] or s["sms_frei"]) else 1


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv == ["setzen"]:
        return setzen()
    if argv == ["zurueck"]:
        return zurueck()
    print("usage: python -m agent.abnahme_konto setzen|zurueck", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
