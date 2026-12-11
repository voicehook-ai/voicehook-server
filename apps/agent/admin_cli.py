"""vh-admin: Admin-Werkzeug NUR auf der Box (Produktentscheidung 20.10.2026: keine Browser-Admin-Seite).

Inhaber führt es selbst per SSH aus; installiert von deploy/deploy.sh als /usr/local/bin/vh-admin
(Wrapper deploy/vh-admin: .env der Box, Venv und Code des aktiven Release).

  vh-admin credit (--account acc_... | --email adresse) --eur 20 --reason "Willkommensgutschrift"
                  [--request-id ID] [--yes]
  vh-admin funnel-backfill [--apply]   Funnel: Stufe login für ältere Räume nachtragen
                  (agent.funnel_backfill; ohne --apply nur Vorschau mit Anzahlen, idempotent)

Ablauf: Konto suchen, maskierte Vorschau (nie die Adresse im Klartext), Rückfrage y/N, dann
Buchung über den gemeinsamen Kern agent.billing.admin_credit (gleiche Limits, Tagesdeckel,
Idempotenz und append-only admin_credits wie POST /api/admin/credit), danach die
Gutschrift-Mail wie beim Web-Endpunkt (mail_log: höchstens eine Mail je request_id).

request_id: ohne --request-id aus Ziel, Betrag, Grund und UTC-Tag abgeleitet. Derselbe Befehl
am selben Tag noch einmal bucht also nichts und mailt nicht erneut ("bereits gebucht"). Eine
zweite, gewollte Gutschrift am selben Tag braucht einen anderen Grund oder --request-id.
--yes überspringt die Rückfrage (nur für Tests/Automatisierung).

Exit: 0 gebucht oder bereits gebucht, 1 abgebrochen, 2 Aufruf falsch, 3 Konto nicht gefunden,
4 abgelehnt (Limit, Tagesdeckel, Konflikt).
"""

from __future__ import annotations

import argparse
import getpass
import hashlib
import os
import sys
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation

from .billing import account_mail, db
from .billing import admin_credit as core


def _load_env(path: str | None) -> None:
    """KEY=VALUE-Datei der Box (systemd EnvironmentFile) laden, gesetzte Variablen bleiben."""
    if not path:
        return
    try:
        lines = open(path, encoding="utf-8").read().splitlines()  # noqa: SIM115
    except OSError as e:
        raise SystemExit(f"vh-admin: env-Datei nicht lesbar: {path} ({e.strerror})") from None
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip().removeprefix("export ").strip()
        if k:
            os.environ.setdefault(k, v.strip().strip('"').strip("'"))


def _cents(raw: str) -> int:
    """'20', '20.5', '20,50' -> Cent. Höchstens 2 Nachkommastellen, endlich, > 0."""
    try:
        d = Decimal((raw or "").strip().replace(",", "."))
    except InvalidOperation:
        raise ValueError("Betrag ist keine Zahl") from None
    if not d.is_finite() or d <= 0 or d != d.quantize(Decimal("0.01")):
        raise ValueError("Betrag: positive Zahl mit höchstens 2 Nachkommastellen")
    return int(d * 100)


def _eur(cents: int) -> str:
    sign, c = ("-" if cents < 0 else ""), abs(cents)   # Saldo kann negativ sein
    return f"{sign}{c // 100},{c % 100:02d} EUR"


def _mask(email: str | None) -> str:
    from .billing_routes import mask_email  # gleiche Maske wie /api/me und Login
    return mask_email(email or "") or "(keine Adresse)"


def _request_id(target: str, cents: int, reason: str, now: datetime) -> str:
    h = hashlib.sha256(f"{target}|{cents}|{reason}|{now.date().isoformat()}".encode()).hexdigest()
    return f"cli-{h[:40]}"


def _actor() -> tuple[str, str]:
    user = os.environ.get("SUDO_USER") or getpass.getuser()
    ssh = (os.environ.get("SSH_CLIENT") or "").split()
    return f"cli:{user}", f"cli:{ssh[0]}" if ssh else "cli:local"


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="vh-admin", description="voicehook Admin-Werkzeug (nur auf der Box).")
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("credit", help="Guthaben gutschreiben (mit Gutschrift-Mail)")
    who = c.add_mutually_exclusive_group(required=True)
    who.add_argument("--account", metavar="ACC_ID", help="Konto-ID, z. B. acc_...")
    who.add_argument("--email", metavar="ADRESSE", help="bestätigte Adresse des Kontos")
    c.add_argument("--eur", required=True, help="Betrag in Euro, z. B. 20 oder 5,50")
    c.add_argument("--reason", required=True, help="Grund (3..200 Zeichen, steht im Audit-Log)")
    c.add_argument("--request-id", help="Idempotenz-Schlüssel (16..64 Zeichen [A-Za-z0-9_-])")
    c.add_argument("--yes", action="store_true", help="ohne Rückfrage buchen (nur Tests/Automatisierung)")
    fb = sub.add_parser("funnel-backfill", help="Funnel: Stufe login für ältere Räume nachtragen (idempotent)")
    fb.add_argument("--apply", action="store_true", help="schreiben (ohne: nur Vorschau)")
    return p


def _credit(a: argparse.Namespace) -> int:
    try:
        cents = core.check_amount(_cents(a.eur))
        reason = core.normalize_reason(a.reason)
        target = core.resolve_target(email=a.email, account_id=a.account)
    except ValueError as e:
        print(f"Abgelehnt: {e}", file=sys.stderr)
        return 2
    except core.Rejected as e:
        print(f"Abgelehnt: {e.detail}", file=sys.stderr)
        return 2
    if target is None:
        print("Konto nicht gefunden (oder Adresse nicht bestätigt). Nichts gebucht.", file=sys.stderr)
        return 3
    now = datetime.now(UTC)
    rid = a.request_id or _request_id(target, cents, reason, now)
    try:
        core.check_request_id(rid)
    except core.Rejected as e:
        print(f"Abgelehnt: {e.detail}", file=sys.stderr)
        return 2
    mt = db.account_mail_target(target)
    bal = db.balance_ueur(target) // 10_000
    print("Gutschrift (Vorschau):")
    print(f"  {_eur(cents)} an {_mask(mt[0] if mt else None)}, {target}")
    print(f"  Grund: {reason}")
    print(f"  Saldo jetzt: {_eur(bal)}, request_id: {rid}")
    print(f"  Limits: höchstens {_eur(core.max_cents())} je Gutschrift, {_eur(core.daily_cents())} je UTC-Tag")
    if not a.yes:
        try:
            ok = input("Buchen und Gutschrift-Mail senden? [y/N] ").strip().lower() == "y"
        except (EOFError, KeyboardInterrupt):
            ok = False
        if not ok:
            print("Abgebrochen, nichts gebucht.")
            return 1
    admin, ip = _actor()
    try:
        credit, new = core.book(rid, admin=admin, target=target, amount_cents=cents, reason=reason, ip=ip)
    except core.Rejected as e:
        print(f"Abgelehnt: {e.code}. Nichts gebucht.", file=sys.stderr)
        return 4
    mailed = account_mail.send_credit(credit)
    saldo = _eur(db.balance_ueur(target) // 10_000)
    if new:
        print(f"Gebucht: {_eur(int(credit['amount_cents']))}, neuer Saldo {saldo}, request_id {rid}")
    else:
        print(f"Bereits gebucht am {credit['created_at']} (request_id {rid}), keine zweite Buchung.")
    if mailed:
        print("Mail: gesendet.")
    elif db.mail_claimed(f"credit:{credit['request_id']}"):
        print("Mail: bereits gesendet.")
    else:
        print("Mail: nicht gesendet (Mail-Versand nicht konfiguriert oder Fehler, siehe Log).")
    return 0


def main(argv: list[str] | None = None) -> int:
    a = _parser().parse_args(argv)
    _load_env(os.environ.get("VH_ENV_FILE"))
    if a.cmd == "credit":
        return _credit(a)
    if a.cmd == "funnel-backfill":
        from . import funnel_backfill  # noqa: PLC0415

        r = funnel_backfill.run(apply=a.apply)
        verb = "geschrieben" if a.apply else "würden geschrieben (Vorschau, --apply schreibt)"
        print(f"Räume mit Konto: {r['rooms']}, ohne login-Stufe: {r['new']} {verb}")
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
