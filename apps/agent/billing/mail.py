"""Mailversand (Magic-Link-Login, Willkommen, Aufladung/Gutschrift) über die Resend-API (ohne SDK).

POST https://api.resend.com/emails, Bearer <Key>, JSON {from, to, subject,
html, text} (https://resend.com/docs/api-reference/emails/send-email).

Env: RESEND_SENDING_API_KEY = Resend-Key mit Recht "Sending access" (nur Senden).
     Auf den Server gehört NUR dieser Key, nie der Full-Access-Key fürs Domain-Management.
     RESEND_API_KEY wird als Fallback weiter gelesen (bestehende .env), sollte aber
     ebenfalls nur ein Sending-Key sein. Ohne Key ist der Login aus (/api/login -> 503).
     MAIL_FROM (Default "voicehook <login@voicehook.ai>", Domain in Resend verifiziert).
Die Empfängeradresse landet nie im Log und nie in einer MailError-Meldung.
"""

from __future__ import annotations

import html
import json
import os
import urllib.error
import urllib.request
from datetime import UTC, datetime

RESEND_API = "https://api.resend.com/emails"
DEFAULT_FROM = "voicehook <login@voicehook.ai>"
# Resend steht hinter Cloudflare, das den urllib-Default-UA mit 403 "error code: 1010"
# abweist (gemessen 02.10.). Ohne eigenen User-Agent geht keine Mail raus.
USER_AGENT = "voicehook-agent/1.0 (+https://voicehook.ai)"


class MailError(RuntimeError):
    pass


KEY_ENVS = ("RESEND_SENDING_API_KEY", "RESEND_API_KEY")


def api_key() -> str:
    for name in KEY_ENVS:
        v = os.environ.get(name, "").strip()
        if v:
            return v
    return ""


def configured() -> bool:
    return bool(api_key())


def sender() -> str:
    return os.environ.get("MAIL_FROM", "").strip() or DEFAULT_FROM


LANGS = ("de", "en")


def norm_lang(raw: object) -> str:
    """'en', 'en-US' -> 'en'; alles andere (auch None) -> 'de' (Default wie bisher)."""
    if isinstance(raw, str) and raw.strip().lower().replace("_", "-").split("-", 1)[0] == "en":
        return "en"
    return "de"


def _base() -> str:
    return os.environ.get("VOICEHOOK_PUBLIC_URL", "https://voicehook.ai").rstrip("/")


# Pflicht-Fuß jeder Konto-Mail (Produktentscheidung 20.10.): Anbieter + Impressum + Datenschutz. Reine
# Service-Mails zum Konto, darum ohne Abmeldelink. Nie Gesprächsinhalte in einer Mail.
_FOOT = {
    "de": ("Service-Mail zu deinem voicehook-Konto.",
           "Oliver Spitzkat, Am Lindenbusch 22, 50354 Hürth, Deutschland",
           ("Impressum", "/impressum"), ("Datenschutz", "/datenschutz")),
    "en": ("Service email about your voicehook account.",
           "Oliver Spitzkat, Am Lindenbusch 22, 50354 Hürth, Germany",
           ("Imprint", "/imprint"), ("Privacy", "/privacy")),
}
_TEAL = "#1f8fa3"


def _render(lang: str, subject: str, paras: list[str], button: tuple[str, str] | None = None,
            after: list[str] | None = None) -> dict:
    """Betreff + Text + HTML mit Marke, optionalem Knopf und Fuß. `paras`/`after` sind
    Klartext (werden für HTML escaped)."""
    why, who, (imp_l, imp_p), (dat_l, dat_p) = _FOOT[lang]
    base = _base()
    after = after or []
    text_parts = list(paras)
    if button:
        text_parts.append(f"{button[0]}: {button[1]}")
    text_parts += after
    text = "\n\n".join(text_parts) + (
        f"\n\n--\nvoicehook.ai · {why}\n{who}\n{imp_l}: {base}{imp_p} · {dat_l}: {base}{dat_p}\n")
    esc = html.escape
    p_style = "margin:0 0 14px;font-size:15px;line-height:1.5;color:#0b0b0f"
    body = [
        '<div style="font-family:-apple-system,BlinkMacSystemFont,Segoe UI,Helvetica,Arial,sans-serif;'
        'max-width:520px;margin:0 auto;padding:24px 20px;background:#ffffff">',
        f'<p style="margin:0 0 20px;font-family:Menlo,monospace;font-size:14px;font-weight:600;'
        f'letter-spacing:.02em;color:{_TEAL}">voicehook</p>',
    ]
    body += [f'<p style="{p_style}">{esc(t)}</p>' for t in paras]
    if button:
        body.append(
            f'<p style="margin:22px 0"><a href="{esc(button[1], quote=True)}" style="display:inline-block;'
            f'background:{_TEAL};color:#ffffff;text-decoration:none;font-size:15px;font-weight:600;'
            f'padding:11px 20px;border-radius:8px">{esc(button[0])}</a></p>')
    body += [f'<p style="{p_style}">{esc(t)}</p>' for t in after]
    body.append(
        '<hr style="border:none;border-top:1px solid #e4e4e8;margin:26px 0 14px">'
        f'<p style="margin:0;font-size:12px;line-height:1.5;color:#5c5c66">voicehook.ai · {esc(why)}<br>'
        f'{esc(who)}<br><a href="{base}{imp_p}" style="color:#5c5c66">{esc(imp_l)}</a> · '
        f'<a href="{base}{dat_p}" style="color:#5c5c66">{esc(dat_l)}</a></p></div>')
    return {"subject": subject, "text": text, "html": "".join(body)}


def login_message(link: str, minutes: int, *, lang: str = "de", first: bool = False,
                  desk: bool = False) -> dict:
    """Login-Mail (Magic-Link) in der UI-Sprache. Es gibt kein Passwort: derselbe Link ist
    Anmeldung, Bestätigung der Adresse und "Passwort vergessen" zugleich. first=True (zu der
    Adresse gibt es noch kein Konto): Betreff/Text sagen, dass der Klick die Adresse bestätigt
    und das Konto anlegt. desk=True (Handy-Weiche): vom Handy angefordert, der Text sagt,
    dass der Link am Rechner geöffnet wird, wo die KI hinzugefügt wird. Kurz, ohne Tracking."""
    lang = norm_lang(lang)
    if lang == "en":
        if first:
            subject = "Confirm your email for voicehook"
            paras = ["Hi,",
                     "click this link to confirm your email address and create your voicehook account "
                     f"(valid for {minutes} minutes, once):"]
            label = "Confirm email and sign in"
        else:
            subject = "Your voicehook sign-in link"
            paras = ["Hi,", f"use this link to sign in to voicehook (valid for {minutes} minutes, once):"]
            label = "Sign in to voicehook"
        after = ["voicehook has no password: this link is all you need, every time.",
                 "If you did not request this, ignore this email. Nothing happens without a click."]
    else:
        if first:
            subject = "Bestätige deine E-Mail für voicehook"
            paras = ["Hallo,",
                     "mit diesem Link bestätigst du deine E-Mail-Adresse und legst dein voicehook-Konto an "
                     f"(gültig {minutes} Minuten, einmal):"]
            label = "E-Mail bestätigen und anmelden"
        else:
            subject = "Dein Login für voicehook"
            paras = ["Hallo,", f"mit diesem Link meldest du dich bei voicehook an (gültig {minutes} Minuten, einmal):"]
            label = "Bei voicehook anmelden"
        after = ["voicehook hat kein Passwort: dieser Link reicht, jedes Mal.",
                 "Wenn du das nicht angefordert hast, ignoriere diese Mail. Ohne Klick passiert nichts."]
    if desk:
        paras.insert(1, "You asked for this link on your phone. Open it on your computer: that is where "
                        "you add your AI to the call." if lang == "en" else
                        "Du hast diesen Link am Handy angefordert. Öffne ihn am Rechner: dort fügst du "
                        "deine KI zum Call hinzu.")
    return _render(lang, subject, paras, (label, link), after)


def welcome_message(*, lang: str = "de") -> dict:
    """Willkommens-Mail, einmal beim Anlegen des Kontos (erster Login)."""
    lang = norm_lang(lang)
    link = f"{_base()}/"
    if lang == "en":
        return _render("en", "Welcome to voicehook", [
            "Hi,",
            "your voicehook account is ready. Talk with your AI agents by voice: start a call on "
            "voicehook.ai and paste the invite into your agent.",
            "You get a few free minutes every day, no payment needed to try it.",
            f"Balance, costs and settings are on your account page: {_base()}/account",
        ], ("Start a call", link), ["Signing in again works without a password, via email link, Google or GitHub."])
    return _render("de", "Willkommen bei voicehook", [
        "Hallo,",
        "dein voicehook-Konto ist eingerichtet. Sprich mit deinen KI-Agenten: Call auf voicehook.ai "
        "starten und die Einladung deinem Agenten geben.",
        "Jeden Tag sind ein paar Minuten gratis, zum Ausprobieren musst du nichts bezahlen.",
        f"Guthaben, Kosten und Einstellungen findest du auf deiner Kontoseite: {_base()}/account",
    ], ("Call starten", link), ["Anmelden geht weiter ohne Passwort, per E-Mail-Link, Google oder GitHub."])


def eur_text(cents: int, lang: str) -> str:
    """1234 -> '12,34 €' (de) bzw. '€12.34' (en)."""
    cents = int(cents)
    sign = "-" if cents < 0 else ""
    whole, rest = divmod(abs(cents), 100)
    if norm_lang(lang) == "en":
        return f"{sign}€{whole:,}.{rest:02d}"
    return f"{sign}{whole:,}".replace(",", ".") + f",{rest:02d} €"


def _when_text(ts: datetime, lang: str) -> str:
    try:
        from zoneinfo import ZoneInfo  # noqa: PLC0415

        local = ts.astimezone(ZoneInfo("Europe/Berlin"))
    except Exception:  # noqa: BLE001  ohne tzdata: UTC
        local = ts.astimezone(UTC)
    if norm_lang(lang) == "en":
        return local.strftime("%d %b %Y, %H:%M ") + ("(Berlin time)" if local.tzinfo != UTC else "UTC")
    return local.strftime("%d.%m.%Y, %H:%M Uhr")


def credit_message(*, kind: str, amount_cents: int, balance_cents: int, when: datetime,
                   lang: str = "de", receipt_url: str | None = None) -> dict:
    """Bestätigung einer Gutschrift aufs Guthaben. kind 'topup' (Stripe-Aufladung) oder
    'credit' (manuelle Gutschrift durch den Betreiber). Nur Beträge, Datum, ggf. Beleg-Link."""
    lang = norm_lang(lang)
    amt, bal, at = eur_text(amount_cents, lang), eur_text(balance_cents, lang), _when_text(when, lang)
    link = f"{_base()}/account"
    btn = ("Open my account", link) if lang == "en" else ("Zu meinem Konto", link)
    if lang == "en":
        if kind == "credit":
            subject = f"voicehook: {amt} credited to your balance"
            paras = ["Hi,", f"we credited {amt} to your voicehook balance."]
        else:
            subject = f"voicehook: top-up of {amt} received"
            paras = ["Hi,", f"thanks for your top-up. {amt} has been added to your voicehook balance."]
        paras += [f"Amount: {amt}", f"New balance: {bal}", f"Date: {at}"]
        after = [f"Receipt / invoice: {receipt_url}"] if receipt_url else []
    else:
        if kind == "credit":
            subject = f"voicehook: Gutschrift über {amt}"
            paras = ["Hallo,", f"wir haben deinem voicehook-Guthaben {amt} gutgeschrieben."]
        else:
            subject = f"voicehook: Aufladung über {amt} eingegangen"
            paras = ["Hallo,", f"danke für deine Aufladung. {amt} sind auf deinem voicehook-Guthaben."]
        paras += [f"Betrag: {amt}", f"Neues Guthaben: {bal}", f"Datum: {at}"]
        after = [f"Beleg / Rechnung: {receipt_url}"] if receipt_url else []
    return _render(lang, subject, paras, btn, after)


def send(to: str, message: dict, *, timeout: float = 10.0, idempotency_key: str | None = None) -> None:
    """Mail verschicken; MailError bei fehlendem Key oder Fehler des Anbieters.
    idempotency_key -> Header Idempotency-Key: Resend verschickt dieselbe Mail auch bei einem
    Wiederholversuch nach Timeout nur einmal (24 h)."""
    from .. import abnahme_role  # noqa: PLC0415

    if abnahme_role.blocked("mail"):   # Abnahme läuft auf einer Kopie mit echten Adressen: nie eine echte Mail
        raise MailError("blocked in role abnahme")
    key = api_key()
    if not key:
        raise MailError("RESEND_SENDING_API_KEY not configured")
    payload = {"from": sender(), "to": [to], **message}
    req = urllib.request.Request(
        RESEND_API,
        method="POST",
        data=json.dumps(payload).encode(),
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
            **({"Idempotency-Key": idempotency_key[:256]} if idempotency_key else {}),
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            r.read()
    except urllib.error.HTTPError as e:
        raise MailError(f"resend {e.code}") from e
    except (urllib.error.URLError, TimeoutError) as e:
        raise MailError(f"resend unreachable: {e}") from e
